"""Phase 9 demo: record a drive session -> offline analysis + dashboard -> replay the VCU into a fresh BMS.

Run:  python examples/phase9_logging_replay.py
Out:  logs/phase9_session.blf + .asc, logs/phase9_replay.blf, reports/phase9_dashboard.html
"""
import logging
import tempfile
import time
import uuid
from pathlib import Path

from bms_sim.analysis import Replayer, Trace, write_dashboard
from bms_sim.can_layer import CanConfig
from bms_sim.ecu import BatteryPack, BmsApplication, BmsNode, Injection, ModeRequest, ParameterStore
from bms_sim.restbus import VcuSimulator
from bms_sim.testkit import BusRecorder, UdsTester

logging.basicConfig(level=logging.ERROR)
ROOT = Path(__file__).resolve().parents[1]
LOGS, REPORTS = ROOT / "logs", ROOT / "reports"
NVM = Path(tempfile.mkdtemp())


def cfg() -> CanConfig:
    return CanConfig(interface="virtual", channel=f"p9demo_{uuid.uuid4().hex[:6]}", bitrate=500_000)


def new_bms(c: CanConfig, nvm: str) -> BmsNode:
    return BmsNode(c, BmsApplication(ParameterStore(nvm_path=NVM / nvm), BatteryPack(initial_soc=80)))


def step(t0: float, text: str) -> None:
    print(f"  t={time.monotonic() - t0:5.2f} s  {text}")


def record_session() -> Path:
    c = cfg()
    bms = new_bms(c, "a.json")
    print("1) Recording a drive session (BLF + ASC in parallel)")
    with BusRecorder(c, LOGS / "phase9_session.blf"), BusRecorder(c, LOGS / "phase9_session.asc"):
        t0 = time.monotonic()
        bms.start()
        vcu = VcuSimulator(c).start()
        with UdsTester(c) as tester:
            time.sleep(0.6)
            vcu.request(ModeRequest.DRIVE, True)
            step(t0, "VCU: DRIVE + close contactors")
            time.sleep(0.8)
            bms.set_load(120.0)
            step(t0, "load 120 A (plant side)")
            time.sleep(1.5)
            bms.inject("cell:5", Injection.OFFSET, 0.5)
            step(t0, "fault injection: cell 5 sensor +0.5 V (inside the ECU, not on the bus)")
            time.sleep(0.8)
            bms.set_load(0.0)
            bms.clear_injections()
            vcu.request(ModeRequest.OFF, False)
            step(t0, "repair + VCU: OFF")
            time.sleep(0.6)
            resp = tester.raw("14 FF FF FF")
            step(t0, f"UDS 14 FF FF FF -> {resp.hex(' ').upper() if resp else None}")
            time.sleep(0.5)
        vcu.stop()
        bms.stop()
    return LOGS / "phase9_session.blf"


def analyse(path: Path) -> Trace:
    tr = Trace.from_file(path)
    print(f"\n2) Offline analysis of {path.name}: {len(tr.frames)} frames, {tr.duration:.2f} s")
    for r in tr.id_summary():
        print(f"     0x{r['id']:03X} {r['name']:<24} {r['count']:>5} frames")
    for c in tr.cycle_stats():
        print(f"     {c.verdict:<5} {c.name:<14} nominal {c.nominal_ms:4.0f} ms  mean {c.mean_ms:6.2f}  "
              f"min {c.min_ms:6.2f}  max {c.max_ms:6.2f}  violations {len(c.violations)}")
    print(f"     alive counter errors: BMS {len(tr.alive_counter_errors('BMS_Status', 'BMS_AliveCounter'))}, "
          f"VCU {len(tr.alive_counter_errors('VCU_Command', 'VCU_AliveCounter'))}")
    for t, a, b in tr.transitions("BMS_Status", "BMS_State"):
        print(f"     t={t:6.3f} s  BMS_State {a} -> {b}")
    print("   dashboard:", write_dashboard(tr, REPORTS / "phase9_dashboard.html", title="Phase 9 drive session"))
    return tr


def replay(path: Path, original: Trace) -> None:
    c = cfg()
    bms = new_bms(c, "b.json")
    print("\n3) Replaying only VCU_Command (0x100) into a fresh BMS")
    with BusRecorder(c, LOGS / "phase9_replay.blf") as rec:
        bms.start()
        result = Replayer(c, path, ids={0x100}).run()
        bms.stop()
    print(f"   sent {result.sent} frames, skipped {result.skipped}, max lateness {result.max_lateness_ms:.1f} ms")
    replayed = Trace.from_file(rec.path)
    end = result.duration_s - 0.05
    orig = [b for _, _, b in original.transitions("BMS_Status", "BMS_State")]
    repl = [b for t, _, b in replayed.transitions("BMS_Status", "BMS_State") if t < end]
    print(f"   original : {' -> '.join(['Standby'] + orig)}")
    print(f"   replayed : {' -> '.join(['Standby'] + repl)}")
    print("   The FAULT is missing in the replay: the sensor fault was inside the ECU, so it is not in the bus log.\n"
          "   Bus replay reproduces bus stimuli only; internal/plant stimuli need measurement data (e.g. MDF4 via XCP).")


if __name__ == "__main__":
    session = record_session()
    trace = analyse(session)
    replay(session, trace)
