"""Phase 4 tests: BMS node on the CAN bus (real time, virtual bus).

Each test gets its own virtual channel, so tests can never see each other's traffic.
Timing assertions carry explicit tolerances because a desktop OS is not real-time.
"""
import time
import uuid
from itertools import pairwise

import pytest

from bms_sim.can_layer import CanConfig
from bms_sim.dbc import DbcCodec
from bms_sim.ecu import BatteryPack, BmsApplication, BmsNode, ModeRequest, ParameterStore
from bms_sim.ecu.bms_node import VCU_TIMEOUT_S
from bms_sim.restbus import VcuSimulator
from bms_sim.testkit import CanObserver

TASK_S, TX_CYCLE_S, VCU_CYCLE_S = 0.010, 0.100, 0.050
is_state = lambda name: (lambda s: s["BMS_State"] == name)   # noqa: E731


@pytest.fixture
def net(tmp_path):
    """Observer + BMS node + VCU rest-bus on an isolated virtual channel."""
    cfg = CanConfig(channel=f"t_{uuid.uuid4().hex[:8]}")
    codec = DbcCodec()
    app = BmsApplication(ParameterStore(nvm_path=tmp_path / "nvm.json"),
                         BatteryPack(initial_soc=60.0, cell_soc_offsets={17: 5.0, 82: -3.0}))
    obs = CanObserver(cfg, codec).start()
    bms = BmsNode(cfg, app, codec).start()
    vcu = VcuSimulator(cfg, codec).start()
    yield obs, bms, vcu
    vcu.stop()
    bms.stop()
    obs.stop()


def go_drive(obs, bms, vcu, load=100.0):
    vcu.request(ModeRequest.DRIVE, close=True)
    bms.set_load(load)
    assert obs.wait_for("BMS_Status", is_state("Drive"), timeout=1.5), "BMS did not reach Drive"


# ---------------------------------------------------------------- transmission
def test_tc_com_001_bms_status_cycle_time(net):
    """REQ-COM-001: BMS_Status is sent with its DBC cycle time (100 ms) +/- 10 % without skipped frames.

    Acceptance on a non-real-time OS (see docs/test_strategy.md section 6):
      mean period inside +/-10 %, no gap >= 2 cycles, and >= 90 % of the individual periods inside +/-10 %.
    The per-period check was added in Phase 9: the mean alone hid a +/-15 ms scheduler defect.
    A HIL with a real-time ECU would require 100 % of the periods inside the tolerance.
    """
    obs, bms, _ = net
    start, overruns0 = time.time(), bms._task.overruns
    time.sleep(3.0)
    frames = obs.frames("BMS_Status", since=start)
    gaps = [b.timestamp - a.timestamp for a, b in pairwise(frames)]
    expected = DbcCodec().message("BMS_Status").cycle_time / 1000
    diag = f"periods ms={[round(g * 1000, 1) for g in gaps]} task overruns={bms._task.overruns - overruns0}"
    assert len(frames) >= 28, diag
    assert max(gaps) < expected * 2, "a frame was skipped: " + diag
    assert expected * 0.9 <= sum(gaps) / len(gaps) <= expected * 1.1, diag
    inside = sum(expected * 0.9 <= g <= expected * 1.1 for g in gaps)
    assert inside >= 0.9 * len(gaps), diag


def test_tc_com_002_alive_counter_increments(net):
    """REQ-COM-002: BMS_AliveCounter increments by 1 per frame and wraps 15 -> 0."""
    obs, *_ = net
    start = time.time()
    time.sleep(2.0)
    counters = [f.signals["BMS_AliveCounter"] for f in obs.frames("BMS_Status", since=start)]
    assert len(counters) >= 17, "need > 16 frames to see the wrap-around"
    assert all(b == (a + 1) % 16 for a, b in pairwise(counters)), counters


def test_tc_com_003_cell_stats_reflect_plant(net):
    """REQ-COM-003: BMS_CellStats reports the IDs of the highest and lowest cell."""
    obs, *_ = net
    f = obs.wait_for("BMS_CellStats", timeout=0.5)
    assert f.signals["BMS_MaxCellVoltageId"] == 17
    assert f.signals["BMS_MinCellVoltageId"] == 82
    assert f.signals["BMS_BalancingActive"] == 1


# ---------------------------------------------------------------- reception / requests over CAN
def test_tc_com_004_no_timeout_before_first_reception(tmp_path):
    """REQ-COM-004: Without any VCU frame since power-up the BMS stays in Standby (no comm-loss fault)."""
    cfg = CanConfig(channel=f"t_{uuid.uuid4().hex[:8]}")
    with CanObserver(cfg) as obs, BmsNode(cfg):
        time.sleep(1.0)
        assert obs.latest("BMS_Status")["BMS_State"] == "Standby"


def test_tc_com_005_drive_request_over_can(net):
    """REQ-COM-005: VCU DRIVE + close request over CAN -> Drive/Closed and current on the bus."""
    obs, bms, vcu = net
    go_drive(obs, bms, vcu, load=120.0)
    f = obs.wait_for("BMS_Status", lambda s: s["BMS_PackCurrent"] == 120.0, timeout=0.5)
    assert f and f.signals["BMS_ContactorState"] == "Closed"


# ---------------------------------------------------------------- timeout monitoring
def test_tc_com_006_vcu_timeout_reaction_time(net):
    """REQ-COM-006: Loss of VCU_Command is detected 500 ms after the last valid frame;
    the FAULT is visible on the bus within timeout + task cycle + TX cycle (+ OS tolerance)."""
    obs, bms, vcu = net
    go_drive(obs, bms, vcu)
    vcu.transmitting = False
    t_stop = time.time()
    fault = obs.wait_for("BMS_Status", is_state("Fault"), timeout=1.5, since=t_stop)
    assert fault, "no FAULT after VCU loss"
    last_vcu = obs.frames("VCU_Command")[-1]
    reaction = fault.timestamp - last_vcu.timestamp
    assert VCU_TIMEOUT_S <= reaction <= VCU_TIMEOUT_S + TASK_S + TX_CYCLE_S + 0.030, f"{reaction * 1000:.0f} ms"
    assert fault.signals["BMS_ContactorState"] == "Open" and fault.signals["BMS_PackCurrent"] == 0.0
    assert bms.stats.timeouts == 1


def test_tc_com_007_short_dropout_tolerated(net):
    """REQ-COM-007: A dropout shorter than the timeout (300 ms) does not cause a fault."""
    obs, bms, vcu = net
    go_drive(obs, bms, vcu)
    vcu.transmitting = False
    time.sleep(0.300)
    vcu.transmitting = True
    t = time.time()
    time.sleep(0.8)
    assert not [f for f in obs.frames("BMS_Status", since=t) if f.signals["BMS_State"] != "Drive"]
    assert bms.stats.timeouts == 0


def test_tc_com_008_recovery_needs_key_cycle(net):
    """REQ-COM-008: After VCU returns, BMS stays FAULT while VCU requests DRIVE; OFF -> Standby."""
    obs, bms, vcu = net
    go_drive(obs, bms, vcu)
    vcu.transmitting = False
    assert obs.wait_for("BMS_Status", is_state("Fault"), timeout=1.5)
    vcu.transmitting = True
    time.sleep(0.6)
    assert obs.latest("BMS_Status")["BMS_State"] == "Fault"
    vcu.request(ModeRequest.OFF, close=False)
    assert obs.wait_for("BMS_Status", is_state("Standby"), timeout=0.5)


# ---------------------------------------------------------------- invalid frames (E2E-lite)
@pytest.mark.parametrize("fault, stat", [
    pytest.param("freeze_counter", "alive_counter_error", id="frozen_alive_counter"),
    pytest.param("truncate_dlc", "invalid_frame", id="short_dlc"),
    pytest.param("mode_raw_override", "out_of_range", id="mode_value_3"),
])
def test_tc_com_009_invalid_frames_do_not_refresh_timeout(net, fault, stat):
    """REQ-COM-009: Invalid VCU frames are discarded and counted; if only invalid frames
    arrive, the BMS reacts exactly as to a lost VCU (comm-loss FAULT)."""
    obs, bms, vcu = net
    go_drive(obs, bms, vcu)
    setattr(vcu, fault, {"freeze_counter": True, "truncate_dlc": 4, "mode_raw_override": 3}[fault])
    t = time.time()
    assert obs.wait_for("BMS_Status", is_state("Fault"), timeout=1.5, since=t)
    assert getattr(bms.stats, stat) >= 5
