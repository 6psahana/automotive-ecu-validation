"""Phase 7 unit tests: DTC manager, fault injection, fault reactions, UDS 0x19 / 0x14 (simulated time).

DTC status values used below (ISO 14229-1 status bits):
  0x50 = TNCSLC|TNCTOC          never tested since clear / this cycle
  0x2F = TF|TFTOC|PDTC|CDTC|TFSLC  failing now (qualified), confirmed
  0x2E = 0x2F without TF           failed earlier this cycle, passing now
  0x6C = next cycle, not yet tested (TNCTOC), still pending + confirmed
  0x68 = cycle after a fully passed cycle: pending cleared, confirmed kept
"""
import random

import pytest

from bms_sim.ecu import (BatteryPack, BmsApplication, BmsState, FaultManager, FaultReason, Injection, ModeRequest,
                         ParameterStore)
from bms_sim.ecu.fault_manager import load_dtc_defs
from bms_sim.uds import UdsServer
from bms_sim.uds.dtc_services import make_dtc_services

OV = FaultReason.OVER_VOLTAGE
OV_DTC = 0x1A0017


def status(app_or_fm, fault: FaultReason) -> int:
    fm = app_or_fm.fault_manager if hasattr(app_or_fm, "fault_manager") else app_or_fm
    return fm.entries[fault].status


@pytest.fixture
def app(tmp_path):
    return BmsApplication(ParameterStore(nvm_path=tmp_path / "nvm.json"), BatteryPack(initial_soc=80.0))


def drive(app, load=100.0):
    app.mode_request, app.contactor_close_req, app.load_current_a = ModeRequest.DRIVE, True, load
    app.run(1.0)                     # 350 ms pre-close checks + 300 ms precharge
    assert app.state == BmsState.DRIVE


# ======================================================================= DTC manager (pure)
class TestFaultManager:
    def test_tc_dtc_001_table_and_initial_status(self):
        """REQ-DTC-001: All DTCs from the table exist, start at 0x50 and display in SAE format."""
        fm = FaultManager()
        assert len(fm.entries) == len(load_dtc_defs()) == 6
        assert all(e.status == 0x50 for e in fm.entries.values())
        displays = {e.d.name: e.d.display for e in fm.entries.values()}
        assert displays["CELL_OVER_VOLTAGE"] == "P1A00-17"
        assert displays["VCU_LOST_COMMUNICATION"] == "U1100-87"

    def test_tc_dtc_002_debounce_boundary_and_status(self):
        """REQ-DTC-002: Failure qualified after exactly fail_s (100 ms), not at 90 ms."""
        fm = FaultManager()
        for _ in range(9):
            fm.report(OV, True, 0.01)
        assert status(fm, OV) == 0x50                    # 90 ms: not yet
        fm.report(OV, True, 0.01)
        assert status(fm, OV) == 0x2F                    # 100 ms: TF|TFTOC|PDTC|CDTC|TFSLC
        for _ in range(10):
            fm.report(OV, False, 0.01)
        assert status(fm, OV) == 0x2E                    # passing again: TF cleared, rest kept

    def test_tc_dtc_003_counter_jumps_to_zero_on_direction_change(self):
        """REQ-DTC-003: 50 ms fail, 10 ms pass, then a full 100 ms of failing is needed again."""
        fm = FaultManager()
        for result, n in ((True, 5), (False, 1), (True, 9)):
            for _ in range(n):
                fm.report(OV, result, 0.01)
        assert status(fm, OV) == 0x50
        fm.report(OV, True, 0.01)
        assert status(fm, OV) & 0x01

    def test_tc_dtc_004_operation_cycles_pending_and_confirmed(self):
        """REQ-DTC-004: Pending is cleared after a fully passed cycle; confirmed stays."""
        fm = FaultManager()
        fm.report(OV, True, 0.2)
        fm.report(OV, False, 0.2)
        assert status(fm, OV) == 0x2E
        fm.new_operation_cycle()
        assert status(fm, OV) == 0x6C                    # TFTOC cleared, TNCTOC set, still pending
        fm.report(OV, False, 0.2)
        assert status(fm, OV) == 0x2C
        fm.new_operation_cycle()
        assert status(fm, OV) == 0x68                    # pending gone, confirmed kept (no aging modelled)

    def test_tc_dtc_005_not_tested_leaves_status_unchanged(self):
        """REQ-DTC-005: 'Not tested' results do not change the status."""
        fm = FaultManager()
        fm.report(OV, None, 5.0)
        assert status(fm, OV) == 0x50

    def test_tc_dtc_006_snapshot_once_occurrences_counted(self):
        """REQ-DTC-006: Freeze frame captured at the first failure only; each new failure is counted."""
        values = iter(range(100))
        fm = FaultManager(snapshot_provider=lambda: {"n": next(values)})
        for _ in range(3):
            fm.report(OV, True, 0.2)
            fm.report(OV, False, 0.2)
        e = fm.entries[OV]
        assert e.occurrences == 3 and e.snapshot == {"n": 0}

    def test_tc_dtc_007_clear(self):
        """REQ-DTC-007: Clear all / one DTC restores 0x50 and drops the snapshot; unknown group refused."""
        fm = FaultManager()
        fm.report(OV, True, 0.2)
        fm.report(FaultReason.UNDER_VOLTAGE, True, 0.2)
        assert fm.clear(OV_DTC)
        assert status(fm, OV) == 0x50 and fm.entries[OV].snapshot is None
        assert status(fm, FaultReason.UNDER_VOLTAGE) == 0x2F
        assert fm.clear()
        assert status(fm, FaultReason.UNDER_VOLTAGE) == 0x50
        assert not fm.clear(0x123456)


# ======================================================================= fault injection -> detection -> reaction
class TestFaultInjection:
    def test_tc_fi_001_cell_sensor_offset_causes_ov_dtc_and_fault(self, app):
        """REQ-FI-001: +0.4 V offset on cell 17 -> measured 4.35 V > 4.25 V -> OV DTC, FAULT.
        The plant (true cell) is unchanged: the ECU reacts to what it measures."""
        app.sensors.inject("cell:17", Injection.OFFSET, 0.40)
        app.run(0.09)
        assert app.state == BmsState.STANDBY             # still debouncing
        app.run(0.02)
        assert app.state == BmsState.FAULT
        assert status(app, OV) == 0x2F
        assert app.params.read("MaxCellVoltage") == pytest.approx(4.35, abs=0.001)
        assert app.pack.cell_voltages[16] == pytest.approx(3.95, abs=0.001)

    @pytest.mark.parametrize("glitch_s, expect_dtc", [(0.05, False), (0.09, False), (0.10, True)])
    def test_tc_fi_002_debounce_rejects_short_glitches(self, app, glitch_s, expect_dtc):
        """REQ-FI-002: An OV condition shorter than 100 ms does not set a DTC or trip the contactors."""
        drive(app)                                              # 100 A -> I*R drop 0.1 V -> 3.85 V
        app.sensors.inject("cell:5", Injection.OFFSET, 0.50)    # measured 4.35 V > 4.25 V
        app.run(glitch_s)
        app.sensors.clear()
        app.run(0.5)
        assert bool(status(app, OV) & 0x08) is expect_dtc
        assert (app.state == BmsState.FAULT) is expect_dtc     # latched while VCU still requests DRIVE

    def test_tc_fi_003_temp_sensor_open_circuit_derates(self, app):
        """REQ-FI-003: Open-circuit NTC (-60 degC) -> TEMP_SENSOR DTC, current limited to 50 %,
        vehicle keeps driving (limp home), over-temperature test NOT run (no false OT)."""
        drive(app, load=400.0)
        assert app.pack.current_a == 300.0
        app.sensors.inject("temperature", Injection.VALUE, -60.0)
        app.run(0.3)
        assert app.state == BmsState.DRIVE
        assert app.derated and app.pack.current_a == 150.0
        assert status(app, FaultReason.TEMP_SENSOR) == 0x2F
        assert FaultReason.OVER_TEMPERATURE not in app.faults      # dependent test suspended, no false OT

    def test_tc_fi_004_shorted_temp_sensor_masks_over_temperature(self, app):
        """REQ-FI-004: A shorted sensor reading 150 degC is a SENSOR fault, not an over-temperature."""
        app.sensors.inject("temperature", Injection.VALUE, 150.0)
        app.run(1.0)
        assert FaultReason.TEMP_SENSOR in app.faults
        assert FaultReason.OVER_TEMPERATURE not in app.faults

    def test_tc_fi_005_current_sensor_plausibility(self, app):
        """REQ-FI-005: 20 A measured with contactors open -> CURRENT_SENSOR DTC -> FAULT, no precharge."""
        app.sensors.inject("current", Injection.OFFSET, 20.0)
        app.mode_request, app.contactor_close_req = ModeRequest.DRIVE, True
        app.run(0.5)
        assert app.state == BmsState.FAULT
        assert FaultReason.CURRENT_SENSOR in app.latched_faults

    def test_tc_fi_006_current_check_not_run_while_driving(self, app):
        """REQ-FI-006: Enable condition: the plausibility test only runs with contactors open."""
        drive(app)
        app.sensors.inject("current", Injection.OFFSET, 20.0)
        app.run(2.0)
        assert app.state == BmsState.DRIVE
        assert status(app, FaultReason.CURRENT_SENSOR) == 0x50 or not status(app, FaultReason.CURRENT_SENSOR) & 0x01

    def test_tc_fi_007_recovery_after_fault_removed(self, app):
        """REQ-FI-007: Injection removed -> testFailed clears after pass debounce, DTC stays confirmed,
        FAULT stays latched while DRIVE is requested, released by mode OFF."""
        drive(app)
        app.sensors.inject("cell:17", Injection.OFFSET, 0.50)    # 0.40 would only reach 4.25 V under load
        app.run(0.2)
        app.sensors.clear()
        app.run(0.2)
        assert status(app, OV) == 0x2E and app.state == BmsState.FAULT
        app.mode_request = ModeRequest.OFF
        app.step(0.01)
        assert app.state == BmsState.STANDBY

    def test_tc_fi_009_no_contactor_close_before_pre_close_checks(self, app):
        """REQ-SM-006: Precharge starts only after the current-sensor plausibility test passed this cycle
        (regression test for the design gap found by TC-FI-005)."""
        app.mode_request, app.contactor_close_req = ModeRequest.DRIVE, True
        app.run(0.33)                    # check enabled at 50 ms (settle), passes 300 ms later incl. that cycle
        assert app.state == BmsState.STANDBY and not app.pre_close_checks_passed()
        app.step(0.01)                   # 340 ms
        assert app.pre_close_checks_passed() and app.state == BmsState.PRECHARGE

    @pytest.mark.no_requirement("fault-injection tool verification (test environment)")
    def test_tc_fi_008_stuck_sensor_freezes_value(self, app):
        """Fault model check: STUCK keeps reporting the value at injection time while the plant changes."""
        app.sensors.inject("cell:1", Injection.STUCK)
        frozen = app.readings.cell_voltages[0]
        drive(app, load=300.0)
        app.run(60.0, dt=0.1)
        assert app.readings.cell_voltages[0] == frozen
        assert app.pack.cell_voltages[0] < frozen - 0.2


# ======================================================================= UDS 0x19 / 0x14
class Diag:
    def __init__(self, app):
        self.app = app
        self.server = UdsServer(app.params, rng=random.Random(1))
        self.server.extra_services.update(make_dtc_services(lambda: app.fault_manager, app.params))

    def rq(self, hex_req: str, functional: bool = False) -> str | None:
        r = self.server.handle(bytes.fromhex(hex_req.replace(" ", "")), functional, 0.0)
        return None if r is None else r.hex(" ").upper()


@pytest.fixture
def diag(app):
    return Diag(app)


class TestReadClearDtc:
    def test_tc_uds_080_supported_dtcs(self, diag):
        """REQ-UDS-080: 19 0A lists all supported DTCs with status (availability mask 0x7F)."""
        assert diag.rq("19 0A") == ("59 0A 7F 1A 00 17 50 1A 01 16 50 1A 02 4B 50 1A 03 1C 50 "
                                    "1A 04 64 50 D1 00 87 50")

    def test_tc_uds_081_count_and_list_by_mask(self, diag, app):
        """REQ-UDS-081: Count (19 01) and list (19 02) of confirmed DTCs before/after a fault."""
        assert diag.rq("19 01 08") == "59 01 7F 01 00 00"
        app.sensors.inject("cell:17", Injection.OFFSET, 0.40)
        app.run(0.2)
        assert diag.rq("19 01 08") == "59 01 7F 01 00 01"
        assert diag.rq("19 02 08") == "59 02 7F 1A 00 17 2F"
        assert diag.rq("19 02 01") == "59 02 7F 1A 00 17 2F"      # testFailed mask
        assert diag.rq("19 02 80") == "59 02 7F"                   # WIR not supported -> nothing

    def test_tc_uds_082_snapshot_record(self, diag, app):
        """REQ-UDS-082: 19 04 returns the freeze frame: values BEFORE the reaction (state Standby, 4.35 V)."""
        app.sensors.inject("cell:17", Injection.OFFSET, 0.40)
        app.run(0.2)
        resp = diag.rq("19 04 1A 00 17 01")
        assert resp.startswith("59 04 1A 00 17 2F 01 07")         # DTC, status, record #1, 7 DIDs
        assert "01 05 10 FE" in resp                               # MaxCellVoltage 4350 mV
        assert "01 07 00" in resp                                  # BmsState = Standby at capture time

    def test_tc_uds_083_snapshot_without_failure_has_no_record(self, diag):
        """REQ-UDS-083: Snapshot request for a never-failed DTC has no record."""
        assert diag.rq("19 04 1A 00 17 01") == "59 04 1A 00 17 50"

    @pytest.mark.parametrize("req, nrc", [
        pytest.param("19", "13", id="no_subfunction"),
        pytest.param("19 02", "13", id="mask_missing"),
        pytest.param("19 01 08 00", "13", id="too_long"),
        pytest.param("19 04 1A 00 17", "13", id="record_missing"),
        pytest.param("19 04 12 34 56 01", "31", id="unknown_dtc"),
        pytest.param("19 04 1A 00 17 02", "31", id="unknown_record"),
        pytest.param("19 03", "12", id="unsupported_subfunction"),
    ])
    def test_tc_uds_084_read_dtc_negative(self, diag, req, nrc):
        """REQ-UDS-084: Malformed / unsupported 0x19 requests."""
        assert diag.rq(req) == f"7F 19 {nrc}"

    def test_tc_uds_085_clear_and_redetect(self, diag, app):
        """REQ-UDS-085: 14 FF FF FF clears; a fault that is still present is detected again after debounce."""
        app.sensors.inject("cell:17", Injection.OFFSET, 0.40)
        app.run(0.2)
        assert diag.rq("14 FF FF FF") == "54"
        assert diag.rq("19 02 08") == "59 02 7F"
        app.run(0.2)
        assert diag.rq("19 02 08") == "59 02 7F 1A 00 17 2F"

    @pytest.mark.parametrize("req, resp", [("14 1A 00 17", "54"), ("14 12 34 56", "7F 14 31"),
                                           ("14 FF FF", "7F 14 13")])
    def test_tc_uds_086_clear_single_and_negative(self, diag, req, resp):
        """REQ-UDS-086: Clear one DTC; unknown group 0x31; wrong length 0x13."""
        assert diag.rq(req) == resp

    def test_tc_uds_087_dtc_services_in_default_session_and_functional(self, diag):
        """REQ-UDS-087: 0x19 / 0x14 work in the default session and via functional addressing."""
        assert diag.rq("19 01 08", functional=True) == "59 01 7F 01 00 00"
        assert diag.rq("14 FF FF FF", functional=True) == "54"
