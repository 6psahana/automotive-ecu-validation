"""Phase 7 integration tests: fault injection -> detection -> reaction on CAN -> DTC over UDS -> clear.

This is the complete validation loop a HIL test runs for every DTC in an OEM's DTC list.
"""
import time
import uuid

import pytest

from bms_sim.can_layer import CanConfig
from bms_sim.ecu import BatteryPack, BmsApplication, BmsNode, Injection, ModeRequest, ParameterStore
from bms_sim.ecu.bms_node import ECU_BOOT_TIME_S
from bms_sim.restbus import VcuSimulator
from bms_sim.testkit import CanObserver, UdsTester

is_state = lambda name: (lambda s: s["BMS_State"] == name)   # noqa: E731


@pytest.fixture
def rig(tmp_path):
    cfg = CanConfig(channel=f"t_{uuid.uuid4().hex[:8]}")
    app = BmsApplication(ParameterStore(nvm_path=tmp_path / "nvm.json"), BatteryPack(initial_soc=80.0))
    obs = CanObserver(cfg).start()
    bms = BmsNode(cfg, app).start()
    vcu = VcuSimulator(cfg).start()
    tester = UdsTester(cfg).__enter__()
    time.sleep(0.5)                              # pre-close checks complete
    yield obs, bms, vcu, tester
    tester.__exit__(None, None, None)
    vcu.stop()
    bms.stop()
    obs.stop()


def go_drive(obs, bms, vcu, load=100.0):
    vcu.request(ModeRequest.DRIVE, close=True)
    bms.set_load(load)
    assert obs.wait_for("BMS_Status", is_state("Drive"), timeout=1.5)


def dtc_status(t: UdsTester, dtc_hex: str) -> int | None:
    """Status byte of one DTC from 19 0A, or None if not listed."""
    resp = t.raw("19 0A")
    assert resp[:3] == bytes.fromhex("590A7F")
    records = {resp[i:i + 3].hex().upper(): resp[i + 3] for i in range(3, len(resp), 4)}
    return records.get(dtc_hex)


def test_tc_fii_001_full_fault_loop_cell_overvoltage(rig):
    """REQ-FI-001 + REQ-UDS-081/082/085 end-to-end:
    inject cell 17 sensor +0.5 V while driving -> FAULT on CAN, CellStats shows cell 17 / 4.25+ V,
    DTC P1A00-17 confirmed (0x2F), freeze frame shows DRIVE + current at the moment of failure,
    remove fault + clear DTCs -> 0x50, key cycle -> Standby."""
    obs, bms, vcu, t = rig
    go_drive(obs, bms, vcu)
    t0 = time.time()
    bms.inject("cell:17", Injection.OFFSET, 0.50)
    fault = obs.wait_for("BMS_Status", is_state("Fault"), timeout=1.0, since=t0)
    assert fault and fault.signals["BMS_ContactorState"] == "Open"
    cells = obs.wait_for("BMS_CellStats", lambda s: s["BMS_MaxCellVoltageId"] == 17, timeout=0.5, since=t0)
    assert cells and cells.signals["BMS_MaxCellVoltage"] > 4.25
    assert dtc_status(t, "1A0017") == 0x2F

    snap = t.raw("19 04 1A 00 17 01")
    assert snap[:8] == bytes.fromhex("5904 1A0017 2F 01 07".replace(" ", ""))
    assert bytes.fromhex("0107 02") in snap              # BmsState = DRIVE when the fault qualified
    assert bytes.fromhex("0102 03E8") in snap            # PackCurrent = 100.0 A at that moment

    bms.clear_injections()
    time.sleep(0.3)
    assert t.raw("14 FF FF FF") == b"\x54"
    assert dtc_status(t, "1A0017") == 0x50
    assert obs.latest("BMS_Status")["BMS_State"] == "Fault"       # clearing DTCs does not un-latch
    vcu.request(ModeRequest.OFF, close=False)
    assert obs.wait_for("BMS_Status", is_state("Standby"), timeout=0.5)


def test_tc_fii_002_comm_loss_sets_u_code(rig):
    """REQ-COM-006 + REQ-DTC: VCU silent -> U1100-87 (D1 00 87) confirmed and readable via 19 02."""
    obs, bms, vcu, t = rig
    go_drive(obs, bms, vcu)
    vcu.transmitting = False
    assert obs.wait_for("BMS_Status", is_state("Fault"), timeout=1.5)
    assert t.raw("19 02 08") == bytes.fromhex("59027F D10087 2F".replace(" ", ""))


def test_tc_fii_003_temp_sensor_fault_derates_without_stopping(rig):
    """REQ-FI-003 end-to-end: open-circuit temperature sensor while driving at 400 A demand ->
    vehicle keeps driving, current limited to 150 A on CAN, DTC P1A03-1C confirmed."""
    obs, bms, vcu, t = rig
    go_drive(obs, bms, vcu, load=400.0)
    assert obs.wait_for("BMS_Status", lambda s: s["BMS_PackCurrent"] == 300.0, timeout=0.5)
    t0 = time.time()
    bms.inject("temperature", Injection.VALUE, -60.0)
    derated = obs.wait_for("BMS_Status", lambda s: s["BMS_PackCurrent"] == 150.0, timeout=1.0, since=t0)
    assert derated and derated.signals["BMS_State"] == "Drive"
    assert derated.signals["BMS_MaxCellTemp"] == -40             # -60 saturated to the DBC minimum on CAN
    assert dtc_status(t, "1A031C") == 0x2F


def test_tc_fii_004_dtc_memory_survives_ecu_reset(rig):
    """REQ-DTC-004 end-to-end: confirmed DTC survives an ECU reset; the reset starts a new operation
    cycle. 0x2E -> (0x6C for the first ~100 ms: TFTOC cleared, TNCTOC set) -> 0x2C once the OV monitor
    has run and passed again in the new cycle. Pending (bit 2) only clears at the NEXT cycle start."""
    obs, bms, vcu, t = rig
    bms.inject("cell:3", Injection.OFFSET, 0.40)
    time.sleep(0.4)
    bms.clear_injections()
    time.sleep(0.4)
    assert dtc_status(t, "1A0017") == 0x2E
    assert t.raw("11 01") == bytes.fromhex("5101")
    time.sleep(ECU_BOOT_TIME_S + 0.1)
    assert dtc_status(t, "1A0017") == 0x2C          # confirmed + pending kept, TFTOC cleared, re-tested OK
    assert bms.resets == 1
