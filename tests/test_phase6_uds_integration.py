"""Phase 6 integration tests: udsoncan tester -> ISO-TP -> BMS node -> UDS server, on the virtual bus.

These prove the end-to-end chain and the effects diagnostics have on the running ECU
(calibration changes behaviour, reset interrupts communication, sessions time out).
"""
import time
import uuid
from itertools import pairwise

import pytest
from udsoncan.exceptions import NegativeResponseException

from bms_sim.can_layer import CanConfig
from bms_sim.ecu import BatteryPack, BmsApplication, BmsNode, ParameterStore
from bms_sim.ecu.bms_node import ECU_BOOT_TIME_S
from bms_sim.restbus import VcuSimulator
from bms_sim.testkit import CanObserver, UdsTester
from bms_sim.uds.constants import P2_SERVER_MAX_MS


@pytest.fixture
def rig(tmp_path):
    cfg = CanConfig(channel=f"t_{uuid.uuid4().hex[:8]}")
    app = BmsApplication(ParameterStore(nvm_path=tmp_path / "nvm.json"), BatteryPack(initial_soc=60.0))
    obs = CanObserver(cfg).start()
    bms = BmsNode(cfg, app).start()
    vcu = VcuSimulator(cfg).start()
    tester = UdsTester(cfg).__enter__()
    time.sleep(0.15)
    yield obs, bms, vcu, tester
    tester.__exit__(None, None, None)
    vcu.stop()
    bms.stop()
    obs.stop()


def test_tc_udsi_001_read_identification_and_live_data(rig):
    """REQ-UDS-010/011 end-to-end: typed values via udsoncan (DID codecs generated from the parameter table)."""
    _, bms, _, t = rig
    vin = t.client.read_data_by_identifier(0xF190).service_data.values[0xF190]
    assert vin == "WBMSSIM0000000001"
    values = t.client.read_data_by_identifier([0x0103, 0x0107, 0x0201]).service_data.values
    assert values[0x0103] == pytest.approx(bms.app.params.read("SOC"), abs=0.1)
    assert values[0x0107] == 0                                  # Standby
    assert values[0x0201] == 4.25


def test_tc_udsi_002_calibration_write_changes_ecu_behaviour(rig):
    """REQ-UDS-030 + REQ-PROT-003: OverTempThreshold written over UDS is used by the protection logic.
    Pack at 50 degC: no fault with the default 60 degC; FAULT after writing 45 degC."""
    obs, bms, _, t = rig
    with bms.lock:
        bms.app.pack.temp_c = 50.0
    time.sleep(0.3)
    assert obs.latest("BMS_Status")["BMS_State"] == "Standby"
    t.client.change_session(3)
    t.client.unlock_security_access(1)
    t.client.write_data_by_identifier(0x0203, 45.0)
    assert obs.wait_for("BMS_Status", lambda s: s["BMS_State"] == "Fault", timeout=0.5)


@pytest.mark.parametrize("steps, nrc", [
    pytest.param([], 0x7F, id="default_session"),
    pytest.param(["session"], 0x33, id="locked"),
])
def test_tc_udsi_003_negative_response_via_client(rig, steps, nrc):
    """REQ-UDS-033/034 end-to-end: the client sees the NRC as an exception with the right code."""
    *_, t = rig
    if "session" in steps:
        t.client.change_session(3)
    with pytest.raises(NegativeResponseException) as exc:
        t.client.write_data_by_identifier(0x0203, 55.0)
    assert exc.value.response.code == nrc


def test_tc_udsi_004_response_time_within_p2(rig):
    """REQ-UDS-070: P2server (last request frame -> first response frame, measured ON THE BUS) < 50 ms.

    History: the first version measured the tester's round trip on the PC (send() .. recv()), which also
    contains the tester's own ISO-TP thread latency and Windows scheduling. It failed once at 52 ms while the
    ECU itself answered in ~10-20 ms. P2 is defined on the bus, so it is measured there now."""
    obs, *_, t = rig
    p2 = []
    for req in ["22 F1 90", "22 01 01", "10 01", "3E 00", "22 99 99"] * 4:
        start = time.time()
        assert t.raw(req) is not None, req
        first_resp = obs.wait_for_id(0x7E8, since=start)          # observer may lag the tester slightly
        assert first_resp is not None, f"observer saw no response to {req}"
        last_req = [f for f in obs.frames(since=start) if f.can_id == 0x7E0 and f.timestamp <= first_resp.timestamp][-1]
        p2.append(first_resp.timestamp - last_req.timestamp)
    assert max(p2) < P2_SERVER_MAX_MS / 1000, [round(x * 1000, 1) for x in p2]


def test_tc_udsi_005_ecu_reset_effects(rig):
    """REQ-UDS-040/041: Hard reset -> positive response, then BMS_Status silent for >= boot time,
    alive counter restarts at 0, session back to default, NVM calibration kept."""
    obs, bms, _, t = rig
    t.client.change_session(3)
    t.client.unlock_security_access(1)
    t.client.write_data_by_identifier(0x0203, 55.0)
    t_reset = time.time()
    assert t.raw("11 01") == bytes.fromhex("5101")
    time.sleep(ECU_BOOT_TIME_S + 0.3)
    frames = obs.frames("BMS_Status", since=t_reset - 0.15)
    gaps = [b.timestamp - a.timestamp for a, b in pairwise(frames)]
    assert max(gaps) >= ECU_BOOT_TIME_S
    i = gaps.index(max(gaps)) + 1
    assert frames[i].signals["BMS_AliveCounter"] == 0
    assert bms.resets == 1
    assert t.raw("2E 02 03 6E") == bytes.fromhex("7F2E7F")       # back in default session
    assert t.client.read_data_by_identifier(0x0203).service_data.values[0x0203] == 55.0


def test_tc_udsi_006_reset_refused_while_driving(rig):
    """REQ-UDS-041: No ECU reset while contactors are closed (NRC 0x22), communication continues."""
    obs, bms, vcu, t = rig
    from bms_sim.ecu import ModeRequest
    vcu.request(ModeRequest.DRIVE, close=True)
    assert obs.wait_for("BMS_Status", lambda s: s["BMS_State"] == "Drive", timeout=1.5)
    resp = t.raw("11 01")
    assert resp == bytes.fromhex("7F1122"), f"response {resp!r}"
    time.sleep(0.4)
    # Diagnostic context in the message: one unexplained failure was seen under heavy machine load
    # (suspected VCU thread starvation > 500 ms -> legitimate comm-loss FAULT). If it recurs, this says why.
    context = f"stats={bms.stats}, resets={bms.resets}, vcu_overruns={vcu._task.overruns}"
    assert bms.resets == 0, context
    assert obs.latest("BMS_Status")["BMS_State"] == "Drive", context


@pytest.mark.slow
def test_tc_udsi_007_tester_present_keeps_session_s3_ends_it(rig):
    """REQ-UDS-004 end-to-end (real time, ~12 s): TesterPresent every 2 s holds the extended session
    beyond S3; 5.5 s of silence returns the ECU to the default session."""
    *_, t = rig
    t.client.change_session(3)
    for _ in range(3):
        time.sleep(2.0)
        assert t.raw("3E 80", timeout=0.1) is None               # suppressed positive response
    assert t.raw("27 01")[:2] == bytes.fromhex("6701")          # still extended after 6 s
    time.sleep(5.5)
    assert t.raw("27 01") == bytes.fromhex("7F277F")


def test_tc_udsi_008_functional_addressing(rig):
    """REQ-UDS-062 end-to-end: functional TesterPresent with suppress bit and unsupported service: silence;
    functional read: answered on the physical response ID."""
    *_, t = rig
    assert t.functional("3E 80") is None
    assert t.functional("85 01") is None
    assert t.functional("22 F1 95") == bytes.fromhex("62F195") + b"01.00.00"
