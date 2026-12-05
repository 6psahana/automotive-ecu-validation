"""Phase 9: bus logging, offline trace analysis, replay and the trace dashboard.

Analysis checks run on synthetic traces with exactly known defects (deterministic oracles).
Recording and replay run on the real-time virtual bus.
"""
import json
import re
import time

import can
import pytest

from bms_sim.analysis import Replayer, Trace, write_dashboard
from bms_sim.analysis.__main__ import main as analyzer_cli
from bms_sim.can_layer import CanConfig, create_bus
from bms_sim.dbc import DbcCodec
from bms_sim.ecu import BatteryPack, BmsApplication, BmsNode, ModeRequest, ParameterStore
from bms_sim.restbus import VcuSimulator
from bms_sim.testkit import BusRecorder
from bms_sim.testkit.bus_recorder import RecorderError

CODEC = DbcCodec()


# ---------------------------------------------------------------------------- synthetic traces
def _status(t, k, state="Standby", contactor="Open", soc=80.0, current=0.0):
    m = CODEC.encode("BMS_Status", {"BMS_SOC": soc, "BMS_PackVoltage": 380.0, "BMS_PackCurrent": current,
                                    "BMS_MaxCellTemp": 25, "BMS_State": state, "BMS_ContactorState": contactor,
                                    "BMS_AliveCounter": k % 16})
    m.timestamp = t
    return m


def _cells(t):
    m = CODEC.encode("BMS_CellStats", {"BMS_MaxCellVoltage": 3.95, "BMS_MinCellVoltage": 3.90, "BMS_MaxCellVoltageId": 5,
                                       "BMS_MinCellVoltageId": 17, "BMS_BalancingActive": 0})
    m.timestamp = t
    return m


def _vcu(t, k):
    m = CODEC.encode("VCU_Command", {"VCU_ModeRequest": 0, "VCU_ContactorCloseReq": 0, "VCU_AliveCounter": k % 16})
    m.timestamp = t
    return m


def perfect_trace(seconds=2.0, t0=1000.0):
    msgs = [_status(t0 + k * 0.1, k) for k in range(int(seconds / 0.1) + 1)]
    msgs += [_cells(t0 + 0.005 + k * 0.1) for k in range(int(seconds / 0.1) + 1)]
    msgs += [_vcu(t0 + 0.002 + k * 0.05, k) for k in range(int(seconds / 0.05) + 1)]
    return msgs


def _write(msgs, path):
    writer = can.Logger(str(path))
    for m in sorted(msgs, key=lambda m: m.timestamp):
        writer.on_message_received(m)
    writer.stop()
    return path


@pytest.fixture
def vcfg(request):
    return CanConfig(interface="virtual", channel=f"p9_{request.node.name}_{time.time_ns()}", bitrate=500_000)


# ---------------------------------------------------------------------------- recording
@pytest.mark.parametrize("ext", ["asc", "blf", "csv", "log"])
def test_tc_log_001_recorder_round_trip(vcfg, tmp_path, ext):
    """REQ-TOOL-001: every frame (ID, DLC, data) is stored loss-free, and each timestamp equals the one a live
    receiver saw (within 10 us, the coarsest resolution of the formats)."""
    sent = [can.Message(arbitration_id=0x100 + (i % 5), is_extended_id=False,
                        data=bytes([i % 256, (i * 7) % 256, 0xCC][: 1 + i % 3])) for i in range(60)]
    live = []
    with create_bus(vcfg) as rx:
        notifier = can.Notifier(rx, [live.append])
        with BusRecorder(vcfg, tmp_path / f"t.{ext}") as rec, create_bus(vcfg) as bus:
            for m in sent:
                bus.send(m)
                time.sleep(0.003)
            time.sleep(0.2)
        notifier.stop()
    assert rec.frames == len(sent) == len(live)
    with can.LogReader(str(rec.path)) as reader:
        back = list(reader)
    assert [(m.arbitration_id, m.dlc, bytes(m.data)) for m in back] ==            [(m.arbitration_id, m.dlc, bytes(m.data)) for m in sent]
    # ASC stores times relative to the start of the log: compare relative times
    rel = lambda ms: [m.timestamp - ms[0].timestamp for m in ms]                   # noqa: E731
    assert max(abs(a - b) for a, b in zip(rel(back), rel(live), strict=True)) < 1e-5


def test_tc_log_008_recorder_failure_is_loud(vcfg, tmp_path):
    """REQ-TOOL-001: if the writer fails, stop() raises instead of leaving an incomplete log behind silently."""
    rec = BusRecorder(vcfg, tmp_path / "t.asc").start()

    def broken(_msg):
        raise OSError("disk full")
    rec._writer.on_message_received = broken
    with create_bus(vcfg) as bus:
        bus.send(can.Message(arbitration_id=0x123, is_extended_id=False, data=b""))
        time.sleep(0.2)
    with pytest.raises(RecorderError, match="disk full"):
        rec.stop()


# ---------------------------------------------------------------------------- analysis (synthetic oracles)
def test_tc_log_002_cycle_stats_perfect_trace():
    """REQ-TOOL-002: a trace with exact periods passes every cycle-time check."""
    stats = {c.name: c for c in Trace(perfect_trace()).cycle_stats()}
    assert {n: s.verdict for n, s in stats.items()} == {"VCU_Command": "PASS", "BMS_Status": "PASS", "BMS_CellStats": "PASS"}
    assert stats["BMS_Status"].mean_ms == pytest.approx(100.0, abs=1e-6)
    assert stats["VCU_Command"].count == 41


def test_tc_log_003_cycle_stats_detect_missing_and_late_frames():
    """REQ-TOOL-002: a dropped frame and an 11 % late frame are flagged at the right time; absent messages are MISSING."""
    msgs = [m for m in perfect_trace() if m.arbitration_id == 0x3C0]
    del msgs[10]                                    # frame at t=1.0 s lost -> one 200 ms period at t=1.1
    msgs[4].timestamp += 0.011                      # frame at t=0.4 s 11 ms late -> 111 ms then 89 ms
    stats = {c.name: c for c in Trace(msgs).cycle_stats(tolerance_pct=10)}
    st = stats["BMS_Status"]
    assert st.verdict == "FAIL"
    assert [(round(t, 3), round(p, 1)) for t, p in st.violations] == [(0.411, 111.0), (0.5, 89.0), (1.1, 200.0)]
    assert stats["VCU_Command"].verdict == stats["BMS_CellStats"].verdict == "MISSING"


def test_tc_log_004_cycle_tolerance_boundary():
    """REQ-TOOL-002: the tolerance is inclusive (110.0 ms passes at +/-10 %, 110.5 ms fails)."""
    for late_ms, verdict in ((10.0, "PASS"), (10.5, "FAIL")):
        msgs = [m for m in perfect_trace() if m.arbitration_id == 0x3C0]
        for m in msgs[5:]:
            m.timestamp += late_ms / 1000           # shift the rest: exactly one long period
        st = next(c for c in Trace(msgs).cycle_stats(10) if c.name == "BMS_Status")
        assert st.verdict == verdict, (late_ms, st.violations)


@pytest.mark.parametrize("defect, expected", [
    ("none", []),
    ("repeat", [(0.6, 5, 5)]),          # frozen counter (same value twice)
    ("skip", [(0.6, 5, 7)]),            # a frame lost on the bus
])
def test_tc_log_005_alive_counter_check(defect, expected):
    """REQ-TOOL-003: repeated and skipped counter values are detected; 15 -> 0 is a valid wrap."""
    counters = {"none": list(range(40)),
                "repeat": list(range(6)) + [5] + list(range(6, 39)),      # ... 4 5 5 6 7 ...
                "skip": list(range(6)) + list(range(7, 41))}[defect]     # ... 4 5 7 8 ...
    msgs = [_status(k * 0.1, c) for k, c in enumerate(counters)]       # 40 frames: wraps 15 -> 0 twice
    errors = Trace(msgs).alive_counter_errors("BMS_Status", "BMS_AliveCounter")
    assert [(round(t, 3), p, c) for t, p, c in errors] == expected


def test_tc_log_006_transitions_and_timeline():
    """REQ-TOOL-004: state transitions and timeline segments carry the right timestamps."""
    states = ["Standby"] * 5 + ["Precharge"] * 3 + ["Drive"] * 6 + ["Fault"] * 4
    msgs = [_status(k * 0.1, k, state=s) for k, s in enumerate(states)]
    tr = Trace(msgs)
    assert [(round(t, 3), a, b) for t, a, b in tr.transitions("BMS_Status", "BMS_State")] == \
           [(0.5, "Standby", "Precharge"), (0.8, "Precharge", "Drive"), (1.4, "Drive", "Fault")]
    assert [(round(a, 3), round(b, 3), s) for a, b, s in tr.timeline("BMS_Status", "BMS_State")] == \
           [(0.0, 0.5, "Standby"), (0.5, 0.8, "Precharge"), (0.8, 1.4, "Drive"), (1.4, 1.7, "Fault")]
    assert tr.first("BMS_Status", lambda s: str(s["BMS_State"]) == "Fault") == pytest.approx(1.4)
    assert tr.first("BMS_Status", lambda s: str(s["BMS_State"]) == "Charge") is None


def test_tc_log_007_unknown_and_diagnostic_frames():
    """REQ-TOOL-005: unknown IDs and wrong-DLC frames are counted, diagnostic IDs classified, nothing aborts."""
    msgs = perfect_trace(0.5)
    extra = [can.Message(timestamp=1000.01, arbitration_id=0x7E0, data=b"\x02\x10\x03"),
             can.Message(timestamp=1000.02, arbitration_id=0x7E8, data=b"\x06\x50\x03\x00\x32\x01\xF4"),
             can.Message(timestamp=1000.03, arbitration_id=0x555, data=b"\x01"),
             can.Message(timestamp=1000.04, arbitration_id=0x3C0, data=b"\x01\x02")]        # BMS_Status with DLC 2
    tr = Trace(msgs + extra)
    assert dict(tr.undecodable) == {0x555: 1, 0x3C0: 1}
    names = {r["id"]: r["name"] for r in tr.id_summary()}
    assert names[0x7E0] == "UDS request" and names[0x7E8] == "UDS response" and names[0x555] == "unknown"
    assert len(tr.frames_of("BMS_Status")) == 6               # the malformed frame is not decoded


# ---------------------------------------------------------------------------- replay
def test_tc_rpl_001_replay_timing_and_filters(vcfg):
    """REQ-TOOL-006: relative timing within 5 ms; include and exclude filters."""
    src = [can.Message(timestamp=50.0 + k * 0.02, arbitration_id=0x200, data=bytes([k])) for k in range(50)]
    src += [can.Message(timestamp=50.001 + k * 0.1, arbitration_id=0x300, data=b"\x00") for k in range(10)]
    got = []
    with create_bus(vcfg) as rx:
        notifier = can.Notifier(rx, [got.append])
        result = Replayer(vcfg, src, exclude_ids={0x300}).run()
        time.sleep(0.1)
        notifier.stop()
    assert {m.arbitration_id for m in got} == {0x200} and result.sent == 50 and result.skipped == 10
    assert [m.data[0] for m in got] == list(range(50))                  # order is exact
    expected = [m for m in src if m.arbitration_id == 0x200]           # compare like with like (strict zip)
    errors = [abs((g.timestamp - got[0].timestamp) - (e.timestamp - 50.0)) * 1000
              for g, e in zip(got, expected, strict=True)]
    # Non-RT host: timing is a statistical property. >= 90 % of frames within 5 ms (HIL: 100 % within 0.1 ms) ...
    assert sum(e < 5.0 for e in errors) >= 0.9 * len(errors), [round(e, 1) for e in errors]
    # ... and the tool's self-diagnosis is honest: it never reports less lateness than it caused (+1 ms receive path)
    assert result.max_lateness_ms + 1.0 >= max(errors) - errors[0], (result.max_lateness_ms, max(errors))


def _record_drive_session(cfg, path, nvm, inject_ov=False):
    node = BmsNode(cfg, BmsApplication(ParameterStore(nvm_path=nvm), BatteryPack(initial_soc=80)))
    with BusRecorder(cfg, path):
        node.start()
        vcu = VcuSimulator(cfg).start()
        time.sleep(0.6)                                   # pre-close checks need a settled current monitor
        vcu.request(ModeRequest.DRIVE, True)
        time.sleep(0.8)
        if inject_ov:
            node.inject("cell:5", "offset", 0.5)
            time.sleep(0.4)
        vcu.stop()
        node.stop()
    return Trace.from_file(path)


def _replay_into_fresh_bms(cfg, path, nvm):
    node = BmsNode(cfg, BmsApplication(ParameterStore(nvm_path=nvm), BatteryPack(initial_soc=80)))
    with BusRecorder(cfg, path.with_name("replayed.blf")) as rec:
        node.start()
        result = Replayer(cfg, path, ids={0x100}).run()   # only the VCU: the BMS under test answers live
        node.stop()
    return Trace.from_file(rec.path), result


def test_tc_rpl_002_replayed_vcu_traffic_reproduces_bms_reaction(vcfg, tmp_path):
    """REQ-TOOL-007, REQ-COM-005: recorded VCU traffic replayed into a fresh BMS gives the same state sequence.
    Precharge is checked in the safety-relevant direction only (never shorter than 300 ms): a host stall
    can lengthen it, never shorten it, so this check cannot become flaky."""
    original = _record_drive_session(vcfg, tmp_path / "drive.blf", tmp_path / "a.json")
    cfg2 = CanConfig(interface="virtual", channel=vcfg.channel + "_replay", bitrate=500_000)
    replayed, result = _replay_into_fresh_bms(cfg2, tmp_path / "drive.blf", tmp_path / "b.json")
    end = result.duration_s - 0.05                       # after the replay the VCU is silent -> comm loss later

    def sequence(tr, until=None):
        return [(t, b) for t, _, b in tr.transitions("BMS_Status", "BMS_State") if until is None or t < until]
    seq_o, seq_r = sequence(original), sequence(replayed, end)
    assert [s for _, s in seq_o] == [s for _, s in seq_r] == ["Precharge", "Drive"], (seq_o, seq_r)
    for seq in (seq_o, seq_r):
        assert seq[1][0] - seq[0][0] >= 0.29, (seq_o, seq_r)          # 300 ms - one 10 ms task cycle


def test_tc_rpl_003_replay_cannot_reproduce_internal_stimuli(vcfg, tmp_path):
    """REQ-TOOL-007 (scope): an OV sensor fault is injected inside the ECU, so it is not in the bus log.
    The replayed session therefore reaches DRIVE but never FAULT: bus replay reproduces bus stimuli only."""
    original = _record_drive_session(vcfg, tmp_path / "ov.blf", tmp_path / "a.json", inject_ov=True)
    assert original.first("BMS_Status", lambda s: str(s["BMS_State"]) == "Fault") is not None
    cfg2 = CanConfig(interface="virtual", channel=vcfg.channel + "_replay", bitrate=500_000)
    replayed, result = _replay_into_fresh_bms(cfg2, tmp_path / "ov.blf", tmp_path / "b.json")
    states = [b for t, _, b in replayed.transitions("BMS_Status", "BMS_State") if t < result.duration_s - 0.05]
    assert "Drive" in states and "Fault" not in states, states


# ---------------------------------------------------------------------------- dashboard and CLI
def _embedded(html_text):
    m = re.search(r'<script type="application/json" id="data">(.*?)</script>', html_text, re.S)
    return json.loads(m.group(1))


def test_tc_dash_001_dashboard_self_contained(tmp_path):
    """REQ-TOOL-008: one HTML file, no external resources, with charts, state bands, checks and data."""
    states = ["Standby"] * 5 + ["Precharge"] * 3 + ["Drive"] * 12
    msgs = [_status(k * 0.1, k, state=s, current=0 if s != "Drive" else 100.0) for k, s in enumerate(states)]
    msgs += [_cells(0.005 + k * 0.1) for k in range(20)]
    page = write_dashboard(Trace(msgs, source="synthetic"), tmp_path / "d.html", title="<b>T</b>").read_text(encoding="utf-8")
    assert not re.search(r'(src|href)\s*=\s*"(https?:)?//', page), "external resource referenced"
    assert "<title>&lt;b&gt;T&lt;/b&gt;</title>" in page
    data = _embedded(page)
    assert [c["title"] for c in data["charts"]] == ["Pack current", "Pack voltage", "State of charge",
                                                    "Cell voltage extremes", "Max cell temperature"]
    assert [s[2] for s in data["bands"][0]["segs"]] == ["Standby", "Precharge", "Drive"]
    assert {c["name"]: c["verdict"] for c in data["cycles"]} == \
           {"VCU_Command": "MISSING", "BMS_Status": "PASS", "BMS_CellStats": "PASS"}
    assert 'id="datatable"' in page


def test_tc_dash_002_cli_exit_code_is_a_ci_gate(tmp_path, capsys):
    """REQ-TOOL-009: exit code 0 for a clean trace, 1 when a cycle-time or alive-counter check fails."""
    good = _write(perfect_trace(), tmp_path / "good.asc")
    bad_msgs = perfect_trace()
    bad_msgs.remove(next(m for m in bad_msgs if m.arbitration_id == 0x3C0 and abs(m.timestamp - 1001.0) < 1e-6))
    bad = _write(bad_msgs, tmp_path / "bad.blf")
    assert analyzer_cli([str(good)]) == 0
    assert analyzer_cli([str(bad), "--html", str(tmp_path / "bad.html")]) == 1
    out = capsys.readouterr().out
    assert "FAIL    BMS_Status" in out and (tmp_path / "bad.html").exists()
