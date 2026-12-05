"""Phase 3 tests: ECU memory, plant model and BMS application logic (simulated time)."""
import pytest

from bms_sim.ecu import (
    BatteryPack,
    BmsApplication,
    BmsState,
    ContactorState,
    FaultReason,
    ModeRequest,
    ParamError,
    ParamErrorCode,
    ParameterStore,
)
from bms_sim.ecu.plant import ocv


# ---------------------------------------------------------------- fixtures
@pytest.fixture
def params(tmp_path):
    return ParameterStore(nvm_path=tmp_path / "nvm.json")


def make_app(params, soc=80.0, **pack_kwargs) -> BmsApplication:
    return BmsApplication(params, BatteryPack(initial_soc=soc, **pack_kwargs))


def request(app, mode: ModeRequest, close=True, load=0.0, charge=0.0):
    app.mode_request, app.contactor_close_req = mode, close
    app.load_current_a, app.charge_current_req_a = load, charge


# ================================================================ ECU memory
class TestParameters:
    def test_tc_mem_001_read_defaults(self, params):
        """REQ-MEM-001: Identification and calibration parameters have their specified defaults."""
        assert params.read("VIN") == "WBMSSIM0000000001"
        assert params.read(0xF195) == "01.00.00"          # access by DID works too
        assert params.read("OverVoltageThreshold") == 4.25

    @pytest.mark.parametrize("value", [40.0, 55.5, 70.0], ids=["min", "nominal", "max"])
    def test_tc_mem_002_write_valid_boundaries(self, params, value):
        """REQ-MEM-002: Calibration writes inside [min, max] (inclusive) are accepted."""
        params.write("OverTempThreshold", value)
        assert params.read("OverTempThreshold") == value

    @pytest.mark.parametrize("target, value, code", [
        pytest.param("OverTempThreshold", 39.9, ParamErrorCode.OUT_OF_RANGE, id="below_min"),
        pytest.param("OverTempThreshold", 70.1, ParamErrorCode.OUT_OF_RANGE, id="above_max"),
        pytest.param("SwVersion", "9.9", ParamErrorCode.READ_ONLY, id="read_only"),
        pytest.param("PackVoltage", 400.0, ParamErrorCode.READ_ONLY, id="live_data_read_only"),
        pytest.param("BalancingEnable", 1, ParamErrorCode.WRONG_TYPE, id="int_for_bool"),
        pytest.param("MaxChargeCurrent", True, ParamErrorCode.WRONG_TYPE, id="bool_for_float"),
        pytest.param("VIN", "WBMSSIM000000001", ParamErrorCode.OUT_OF_RANGE, id="vin_16_chars"),
        pytest.param("VIN", "WBMSSIM0000000O1", ParamErrorCode.OUT_OF_RANGE, id="vin_letter_O"),
        pytest.param(0x9999, 1, ParamErrorCode.UNKNOWN, id="unknown_did"),
    ])
    def test_tc_mem_003_invalid_writes_rejected(self, params, target, value, code):
        """REQ-MEM-003: Invalid writes are rejected with a reason and leave memory unchanged."""
        before = params.snapshot()
        with pytest.raises(ParamError) as exc:
            params.write(target, value)
        assert exc.value.code is code
        assert params.snapshot() == before

    def test_tc_mem_004_nvm_survives_power_cycle(self, tmp_path):
        """REQ-MEM-004: Calibration written to NVM is retained after power cycle; RAM is not."""
        nvm = tmp_path / "nvm.json"
        first = ParameterStore(nvm_path=nvm)
        first.write("MaxChargeCurrent", 120.0)
        first.write("PackVoltage", 399.9, internal=True)   # RAM value
        second = ParameterStore(nvm_path=nvm)              # "power cycle"
        assert second.read("MaxChargeCurrent") == 120.0
        assert second.read("PackVoltage") == 0.0

    def test_tc_mem_005_reset_clears_ram_only(self, params):
        """REQ-MEM-005: ECU reset restores RAM defaults and keeps NVM values."""
        params.write("OverTempThreshold", 50.0)
        params.write("SOC", 55.0, internal=True)
        params.reset_ram()
        assert params.read("SOC") == 0.0
        assert params.read("OverTempThreshold") == 50.0


# ================================================================ plant model
class TestPlant:
    @pytest.mark.no_requirement("plant model verification (test environment, not ECU)")
    def test_tc_plant_001_coulomb_counting(self):
        """100 Ah pack, 100 A for 36 s = 1 Ah = 1 % SOC."""
        pack = BatteryPack(initial_soc=50.0)
        for _ in range(3600):
            pack.step(0.01, 100.0)
        assert pack.soc == pytest.approx(49.0, abs=1e-6)

    @pytest.mark.no_requirement("plant model verification (test environment, not ECU)")
    def test_tc_plant_002_ocv_and_ir_drop(self):
        """Cell voltage = OCV(SOC) - I*R. At 50 % OCV = 3.70 V; 200 A * 1 mOhm = 0.2 V drop."""
        assert ocv(50) == pytest.approx(3.70)
        assert ocv(85) == pytest.approx(4.00)               # interpolated between 80 % and 90 %
        pack = BatteryPack(initial_soc=50.0)
        pack.step(0.0, 200.0)
        assert pack.cell_voltages[0] == pytest.approx(3.50)


# ================================================================ state machine
class TestStateMachine:
    def test_tc_sm_001_standby_at_power_up(self, params):
        """REQ-SM-001: After power-up the BMS is in STANDBY with contactors open."""
        app = make_app(params)
        app.run(1.0)
        assert (app.state, app.contactor) == (BmsState.STANDBY, ContactorState.OPEN)

    def test_tc_sm_002_precharge_timing(self, params):
        """REQ-SM-002: Main contactor closes 300 ms after precharge starts, not earlier."""
        app = make_app(params)
        app.run(0.5)                                      # pre-close checks complete (Phase 7, REQ-SM-006)
        request(app, ModeRequest.DRIVE, load=100.0)
        app.step(0.01)
        assert app.state == BmsState.PRECHARGE and app.contactor == ContactorState.PRECHARGE
        app.run(0.29)                                     # 290 ms in precharge
        assert app.state == BmsState.PRECHARGE and app.pack.current_a == 0.0
        app.run(0.01)                                     # 300 ms
        assert app.state == BmsState.DRIVE and app.contactor == ContactorState.CLOSED

    def test_tc_sm_003_no_close_without_request(self, params):
        """REQ-SM-003: Mode DRIVE without contactor close request keeps contactors open."""
        app = make_app(params)
        request(app, ModeRequest.DRIVE, close=False, load=100.0)
        app.run(2.0)
        assert app.state == BmsState.STANDBY and app.pack.current_a == 0.0

    def test_tc_sm_004_key_off_opens_contactors(self, params):
        """REQ-SM-004: VCU mode OFF opens contactors within one task cycle."""
        app = make_app(params)
        request(app, ModeRequest.DRIVE, load=100.0)
        app.run(1.0)
        request(app, ModeRequest.OFF, close=False)
        app.step(0.01)
        assert (app.state, app.contactor) == (BmsState.STANDBY, ContactorState.OPEN)

    def test_tc_sm_005_mode_switch_requires_new_precharge(self, params):
        """REQ-SM-005: Switching DRIVE -> CHARGE passes through STANDBY and PRECHARGE."""
        app = make_app(params)
        request(app, ModeRequest.DRIVE, load=50.0)
        app.run(1.0)
        request(app, ModeRequest.CHARGE, charge=50.0)
        states = []
        for _ in range(50):
            app.step(0.01)
            states.append(app.state)
        assert states[0] == BmsState.STANDBY
        assert BmsState.PRECHARGE in states
        assert states[-1] == BmsState.CHARGE


# ================================================================ current limits (calibration affects behaviour)
class TestCurrentLimits:
    @pytest.mark.parametrize("demand, limit, expected", [(100, 300, 100), (400, 300, 300), (400, 250, 250)])
    def test_tc_lim_001_discharge_limited(self, params, demand, limit, expected):
        """REQ-LIM-001: Discharge current never exceeds calibrated MaxDischargeCurrent."""
        params.write("MaxDischargeCurrent", float(limit))
        app = make_app(params)
        request(app, ModeRequest.DRIVE, load=demand)
        app.run(1.0)
        assert app.pack.current_a == expected

    def test_tc_lim_002_charge_current_negative_and_limited(self, params):
        """REQ-LIM-002: Charge current is negative and limited to MaxChargeCurrent."""
        app = make_app(params, soc=50.0)
        request(app, ModeRequest.CHARGE, charge=200.0)
        app.run(1.0)
        assert app.pack.current_a == -150.0
        assert params.read("PackCurrent") == -150.0


# ================================================================ protection / fault handling
class TestProtection:
    def test_tc_prot_001_over_voltage_during_charge(self, params):
        """REQ-PROT-001: Cell over-voltage -> FAULT, contactors open, current 0."""
        app = make_app(params, soc=93.0)
        request(app, ModeRequest.CHARGE, charge=150.0)
        app.run(30.0)
        assert app.state == BmsState.FAULT
        assert app.contactor == ContactorState.OPEN
        assert app.pack.current_a == 0.0
        assert FaultReason.OVER_VOLTAGE in app.latched_faults

    def test_tc_prot_002_under_voltage_during_drive(self, params):
        """REQ-PROT-002: Cell under-voltage under load -> FAULT."""
        app = make_app(params, soc=5.0)                   # OCV ~3.23 V, 300 A * 1 mOhm -> ~2.93 V
        params.write("UnderVoltageThreshold", 3.0)
        request(app, ModeRequest.DRIVE, load=300.0)
        app.run(1.0)
        assert app.state == BmsState.FAULT
        assert FaultReason.UNDER_VOLTAGE in app.latched_faults

    def test_tc_prot_003_over_temperature_uses_calibration(self, params):
        """REQ-PROT-003: Over-temperature threshold is taken from calibration (written value applies)."""
        params.write("OverTempThreshold", 40.0)
        app = make_app(params, soc=80.0)
        app.pack.temp_c = 40.5                            # pre-heated pack
        request(app, ModeRequest.DRIVE, load=50.0)
        app.run(0.5)
        assert app.state == BmsState.FAULT
        assert FaultReason.OVER_TEMPERATURE in app.latched_faults

    def test_tc_prot_004_fault_is_latched(self, params):
        """REQ-PROT-004: FAULT stays latched after the condition clears, while VCU still requests active mode."""
        app = make_app(params, soc=93.0)
        request(app, ModeRequest.CHARGE, charge=150.0)
        app.run(30.0)
        assert app.faults == set()                        # condition gone (voltage relaxed)
        app.run(10.0)
        assert app.state == BmsState.FAULT                # but still latched

    def test_tc_prot_005_recovery_after_key_cycle(self, params):
        """REQ-PROT-005: FAULT -> STANDBY only when condition is gone AND mode is OFF."""
        app = make_app(params, soc=93.0)
        request(app, ModeRequest.CHARGE, charge=150.0)
        app.run(30.0)
        request(app, ModeRequest.OFF, close=False)
        app.step(0.01)
        assert app.state == BmsState.STANDBY
        assert app.latched_faults == set()


# ================================================================ balancing (actuator)
class TestBalancing:
    @pytest.mark.no_requirement("precondition guard for REQ-BAL-002/003")
    def test_tc_bal_000_precondition_imbalance_exceeds_threshold(self, params):
        """Guard: the test pack really is imbalanced beyond the threshold.
        Without this, TC-BAL-002/003 would pass even if balancing were completely broken."""
        app = make_app(params, soc=60.0, cell_soc_offsets={17: 5.0})
        v = app.pack.cell_voltages
        assert (max(v) - min(v)) * 1000 > params.read("BalancingThresholdMv")

    def test_tc_bal_001_high_cell_is_balanced(self, params):
        """REQ-BAL-001: Cells > threshold above the lowest cell are bled when enabled."""
        app = make_app(params, soc=60.0, cell_soc_offsets={17: 5.0})
        app.step(0.01)
        assert app.balancing_cells == frozenset({17})

    def test_tc_bal_002_disabled_by_calibration(self, params):
        """REQ-BAL-002: BalancingEnable = false disables balancing."""
        params.write("BalancingEnable", False)
        app = make_app(params, soc=60.0, cell_soc_offsets={17: 5.0})
        app.step(0.01)
        assert app.balancing_cells == frozenset()

    def test_tc_bal_003_no_balancing_while_driving(self, params):
        """REQ-BAL-003: No balancing in DRIVE."""
        app = make_app(params, soc=60.0, cell_soc_offsets={17: 5.0})
        request(app, ModeRequest.DRIVE, load=50.0)
        app.run(1.0)
        assert app.balancing_cells == frozenset()

    def test_tc_bal_004_balancing_reduces_imbalance(self, params):
        """REQ-BAL-004: Balancing reduces the SOC spread over time (simulated 1 h in < 1 s)."""
        app = make_app(params, soc=60.0, cell_soc_offsets={17: 5.0})
        spread_before = max(app.pack.cell_soc) - min(app.pack.cell_soc)
        app.run(3600.0, dt=1.0)
        spread_after = max(app.pack.cell_soc) - min(app.pack.cell_soc)
        assert spread_after < spread_before
