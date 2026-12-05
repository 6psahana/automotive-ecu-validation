"""Keyword-driven execution of YAML test cases against a Bench.

A test case (testcases/*.yaml):
  - id: TC-YAML-002
    title: Write calibration with security access
    requirements: [REQ-UDS-030]
    objective: ...
    preconditions: [ {unlock: 1} ]
    steps:
      - {uds: "2E 02 03 6E", expect: "6E 02 03"}
      - {expect_can: {message: BMS_Status, signal: BMS_State, equals: Fault, within: 1.0}}

Keywords (one per step; 'description' is optional free text for the report):
  uds: <hex>             + expect | expect_prefix | expect_nrc | expect_no_response: true
  functional: <hex>      same expectations, sent to 0x7DF
  unlock: <level>        extended session + seed/key
  vcu: {mode, close}     VCU rest-bus request          vcu_transmitting: <bool>
  load: <A>  charge: <A> plant-side load (HIL: electronic load / charger)
  inject: {channel, kind, value}     clear_injections: true     (HIL: fault insertion unit)
  wait: <s>
  expect_can: {message, signal, equals | min | max, within}
  expect_dtc: {code, status}         status byte from 19 0A
"""
from __future__ import annotations

import time
from pathlib import Path

import yaml

from bms_sim.ecu import ModeRequest
from bms_sim.uds import Nrc, compute_key

CASE_DIR = Path(__file__).resolve().parents[3] / "testcases"


class StepFailed(AssertionError):
    pass


def load_cases(directory: Path = CASE_DIR) -> list[dict]:
    cases = []
    for f in sorted(directory.glob("*.yaml")):
        for c in yaml.safe_load(f.read_text(encoding="utf-8")) or []:
            c["_file"] = f.name
            cases.append(c)
    ids = [c["id"] for c in cases]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate test case IDs: {dupes}")
    return cases


def _hex(b: bytes | None) -> str:
    return "<no response>" if b is None else b.hex(" ").upper()


def _norm(h: str) -> str:
    return bytes.fromhex(h.replace(" ", "")).hex(" ").upper()


class KeywordRunner:
    def __init__(self, bench, results: list[dict]):
        self.b = bench
        self.results = results

    def run_case(self, case: dict) -> None:
        for phase, key in (("pre", "preconditions"), ("step", "steps")):
            for step in case.get(key, []) or []:
                self.run_step(step, phase)

    def run_step(self, step: dict, phase: str) -> None:
        keyword = next(k for k in step if k not in ("description",) and not k.startswith("expect") or k in ("expect_can", "expect_dtc"))
        handler = getattr(self, f"_kw_{keyword}", None)
        if handler is None:
            raise ValueError(f"unknown keyword {keyword!r} in step {step}")
        action = step.get("description") or f"{keyword}: {step[keyword]}"
        record = {"no": len([r for r in self.results if r["phase"] == phase]) + 1, "phase": phase,
                  "action": action, "expected": "", "actual": "", "ok": False}
        self.results.append(record)
        expected, actual, ok = handler(step)
        record.update(expected=expected, actual=actual, ok=ok)
        if not ok:
            raise StepFailed(f"{phase} {record['no']} '{action}': expected {expected}, got {actual}")

    # ------------------------------------------------------------ diagnostics
    def _check_response(self, step: dict, resp: bytes | None) -> tuple[str, str, bool]:
        actual = _hex(resp)
        if "expect" in step:
            exp = _norm(step["expect"])
            return exp, actual, actual == exp
        if "expect_prefix" in step:
            exp = _norm(step["expect_prefix"])
            return exp + " ...", actual, actual.startswith(exp)
        if "expect_nrc" in step:
            nrc = int(str(step["expect_nrc"]), 16) if isinstance(step["expect_nrc"], str) else step["expect_nrc"]
            sid = bytes.fromhex(str(step.get("uds") or step.get("functional")).replace(" ", ""))[0]
            exp = f"7F {sid:02X} {nrc:02X}"
            return f"{exp} ({Nrc(nrc).name})", actual, actual == exp
        if step.get("expect_no_response"):
            return "<no response>", actual, resp is None
        return "<any response>", actual, resp is not None

    def _kw_uds(self, step):
        wait = 0.3 if step.get("expect_no_response") else 1.0
        return self._check_response(step, self.b.tester.raw(step["uds"], timeout=wait))

    def _kw_functional(self, step):
        return self._check_response(step, self.b.tester.functional(step["functional"]))

    def _kw_unlock(self, step):
        t = self.b.tester
        s = t.raw("10 03")
        seed = t.raw(f"27 {2 * step['unlock'] - 1:02X}")
        if not s or not seed or seed[0] != 0x67:
            return "67 ...", _hex(seed), False
        key = t.raw(bytes([0x27, 2 * step["unlock"]]) + compute_key(seed[2:], step["unlock"]))
        return "67 02", _hex(key), key == bytes([0x67, 2 * step["unlock"]])

    # ------------------------------------------------------------ stimulation
    def _kw_vcu(self, step):
        v = step["vcu"]
        self.b.vcu.request(ModeRequest[v["mode"].upper()], bool(v.get("close", False)))
        return "request sent", "sent", True

    def _kw_vcu_transmitting(self, step):
        self.b.vcu.transmitting = bool(step["vcu_transmitting"])
        return "ok", "ok", True

    def _kw_load(self, step):
        self.b.dut.set_load(float(step["load"]), float(step.get("charge", 0.0)))
        return "ok", "ok", True

    def _kw_charge(self, step):
        self.b.dut.set_load(0.0, float(step["charge"]))
        return "ok", "ok", True

    def _kw_inject(self, step):
        i = step["inject"]
        self.b.dut.inject(i["channel"], i["kind"], i.get("value"))
        return "injected", "injected", True

    def _kw_clear_injections(self, step):
        self.b.dut.clear_injections()
        return "cleared", "cleared", True

    def _kw_wait(self, step):
        time.sleep(float(step["wait"]))
        return f"{step['wait']} s", f"{step['wait']} s", True

    # ------------------------------------------------------------ observation
    def _kw_expect_can(self, step):
        e = step["expect_can"]
        sig = e["signal"]
        if "equals" in e:
            pred = lambda s: str(s[sig]) == str(e["equals"]) or s[sig] == e["equals"]       # noqa: E731
            expected = f"{e['message']}.{sig} == {e['equals']}"
        else:
            lo, hi = e.get("min", float("-inf")), e.get("max", float("inf"))
            pred = lambda s: lo <= s[sig] <= hi                                              # noqa: E731
            expected = f"{lo} <= {e['message']}.{sig} <= {hi}"
        within = float(e.get("within", 1.0))
        frame = self.b.observer.wait_for(e["message"], pred, timeout=within + self.b.tolerance_s, since=time.time() - 0.15)
        latest = self.b.observer.latest(e["message"]) or {}
        actual = f"{sig} = {frame.signals[sig] if frame else latest.get(sig)}"
        return f"{expected} within {within} s", actual, frame is not None

    def _kw_expect_dtc(self, step):
        e = step["expect_dtc"]
        resp = self.b.tester.raw("19 0A")
        records = {resp[i:i + 3].hex().upper(): resp[i + 3] for i in range(3, len(resp), 4)} if resp else {}
        code = e["code"].replace(" ", "").upper()
        want = int(str(e["status"]), 16) if isinstance(e["status"], str) else e["status"]
        got = records.get(code)
        return f"DTC {code} status 0x{want:02X}", f"0x{got:02X}" if got is not None else "not listed", got == want
