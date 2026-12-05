"""BMS application software: monitors, state machine, current limiting, balancing.

Executed as a fixed-step task: step(dt) is what a real ECU's 10 ms OS task does.
No threads, no sleep, no CAN here -> deterministic tests on simulated time.

One step:
  1. read sensors          (SensorInterface: plant values + injected faults)
  2. run monitors          -> raw pass/fail/not-tested per FaultReason
  3. FaultManager          -> debounce, DTC status, freeze frame          (Phase 7)
  4. state machine         <- qualified faults with reaction "open_contactors"
  5. current limits        <- derating for faults with reaction "derate_50"
  6. balancing, plant step, publish live data (measured values)

      VCU mode OFF / close req dropped (from any active state)
   ┌─────────────────────────────────────────────────────────────┐
   ▼                                                             │
STANDBY ──(mode DRIVE/CHARGE + close req)──► PRECHARGE ──(300 ms)──► DRIVE / CHARGE
   ▲                                                             │
   │        qualified "open_contactors" fault (from every state) ▼
   └──(no such fault AND mode OFF)─────────────────────────── FAULT  (contactors open, latched)
"""
from __future__ import annotations

from enum import IntEnum

from .fault_manager import DERATE_50, OPEN_CONTACTORS, SNAPSHOT_PARAMS, FaultManager, FaultReason
from .parameters import ParameterStore
from .plant import BatteryPack
from .sensors import Readings, SensorInterface

__all__ = ["BmsApplication", "BmsState", "ContactorState", "ModeRequest", "FaultReason", "PRECHARGE_TIME_S"]

PRECHARGE_TIME_S = 0.300
TEMP_SENSOR_RANGE_C = (-40.0, 120.0)     # NTC electrical range; outside = open/short circuit
CURRENT_PLAUSIBILITY_A = 5.0             # max |current| believable while contactors are open
CONTACTOR_SETTLE_S = 0.05                # contactors must be open this long before the check is enabled


class BmsState(IntEnum):        # values match VAL_ 960 BMS_State in bms.dbc
    STANDBY = 0
    PRECHARGE = 1
    DRIVE = 2
    CHARGE = 3
    FAULT = 4


class ContactorState(IntEnum):  # values match VAL_ 960 BMS_ContactorState
    OPEN = 0
    PRECHARGE = 1
    CLOSED = 2


class ModeRequest(IntEnum):     # values match VAL_ 256 VCU_ModeRequest
    OFF = 0
    DRIVE = 1
    CHARGE = 2


class BmsApplication:
    def __init__(self, params: ParameterStore, pack: BatteryPack, fault_manager: FaultManager | None = None):
        self.params = params
        self.pack = pack
        self.sensors = SensorInterface(pack)
        self.fault_manager = fault_manager or FaultManager()
        self.fault_manager.snapshot_provider = lambda: {n: self.params.read(n) for n in SNAPSHOT_PARAMS}
        # ---- inputs (VCU over CAN via BmsNode; set directly by unit tests) ----
        self.mode_request = ModeRequest.OFF
        self.contactor_close_req = False
        self.load_current_a = 0.0        # what the drivetrain would draw
        self.charge_current_req_a = 0.0  # what the charger offers
        self.vcu_comm_lost = False       # set by the CAN node's timeout monitor
        # ---- internal state / outputs ----
        self.state = BmsState.STANDBY
        self.contactor = ContactorState.OPEN
        self.faults: set[FaultReason] = set()          # qualified failed right now (any reaction)
        self.latched_faults: set[FaultReason] = set()  # why we are in FAULT (kept after condition clears)
        self.derated = False
        self.balancing_cells: frozenset[int] = frozenset()
        self.readings: Readings = self.sensors.read()
        self._precharge_timer = 0.0
        self._open_for_s = 0.0
        self.time_s = 0.0
        self._publish_live_data()

    # ================= main task =================
    def step(self, dt: float) -> None:
        self.time_s += dt
        self._open_for_s = self._open_for_s + dt if self.contactor == ContactorState.OPEN else 0.0
        self.readings = self.sensors.read()
        for fault, result in self._run_monitors().items():
            self.fault_manager.report(fault, result, dt)
        self.faults = self.fault_manager.failed()
        trip = self.fault_manager.failed(OPEN_CONTACTORS)
        self.derated = bool(self.fault_manager.failed(DERATE_50))
        if self.state == BmsState.FAULT or trip:
            self.latched_faults |= trip
        self._run_state_machine(dt, trip)
        current = self._actual_current()
        self.balancing_cells = self._select_balancing_cells()
        self.pack.step(dt, current, self.balancing_cells)
        self.readings = self.sensors.read()
        self._publish_live_data()

    def run(self, duration_s: float, dt: float = 0.01) -> None:
        for _ in range(round(duration_s / dt)):
            self.step(dt)

    # ================= monitors (raw results; debouncing is the FaultManager's job) =================
    def _run_monitors(self) -> dict[FaultReason, bool | None]:
        r = self.readings
        temp_valid = TEMP_SENSOR_RANGE_C[0] <= r.temp_c <= TEMP_SENSOR_RANGE_C[1]
        return {
            FaultReason.OVER_VOLTAGE: max(r.cell_voltages) > self.params.read("OverVoltageThreshold"),
            FaultReason.UNDER_VOLTAGE: min(r.cell_voltages) < self.params.read("UnderVoltageThreshold"),
            FaultReason.TEMP_SENSOR: not temp_valid,
            # Dependency: an implausible sensor must not also raise a (false) over-temperature
            FaultReason.OVER_TEMPERATURE: r.temp_c > self.params.read("OverTempThreshold") if temp_valid else None,
            # Enable condition: only testable while no current can flow
            # (ECU logic may only use what it measures/commands, never plant truth like pack.current_a)
            FaultReason.CURRENT_SENSOR: abs(r.current_a) > CURRENT_PLAUSIBILITY_A
            if self._open_for_s >= CONTACTOR_SETTLE_S else None,
            FaultReason.VCU_COMM_LOSS: self.vcu_comm_lost,
        }

    # ================= state machine =================
    def _run_state_machine(self, dt: float, trip: set[FaultReason]) -> None:
        wants_active = self.mode_request != ModeRequest.OFF and self.contactor_close_req

        if trip and self.state != BmsState.FAULT:
            self._enter(BmsState.FAULT, ContactorState.OPEN)
            return

        if self.state == BmsState.STANDBY:
            if wants_active and self.pre_close_checks_passed():
                self._precharge_timer = 0.0
                self._enter(BmsState.PRECHARGE, ContactorState.PRECHARGE)

        elif self.state == BmsState.PRECHARGE:
            if not wants_active:
                self._enter(BmsState.STANDBY, ContactorState.OPEN)
                return
            self._precharge_timer += dt
            if self._precharge_timer >= PRECHARGE_TIME_S - 1e-9:
                target = BmsState.DRIVE if self.mode_request == ModeRequest.DRIVE else BmsState.CHARGE
                self._enter(target, ContactorState.CLOSED)

        elif self.state in (BmsState.DRIVE, BmsState.CHARGE):
            expected = ModeRequest.DRIVE if self.state == BmsState.DRIVE else ModeRequest.CHARGE
            if not wants_active or self.mode_request != expected:
                self._enter(BmsState.STANDBY, ContactorState.OPEN)

        elif self.state == BmsState.FAULT:
            # Latched: needs the qualified fault to be gone AND the VCU to request OFF (key cycle)
            if not trip and self.mode_request == ModeRequest.OFF:
                self.latched_faults.clear()
                self._enter(BmsState.STANDBY, ContactorState.OPEN)

    def pre_close_checks_passed(self) -> bool:
        """Contactors may only close after tests that are impossible once current flows have
        completed and passed in this operation cycle. Found by fault-injection test TC-FI-005:
        without this gate, a DRIVE request at power-up closed the contactors before the current
        sensor plausibility check had ever run."""
        e = self.fault_manager.entries[FaultReason.CURRENT_SENSOR]
        return not e.status & 0x40 and not e.status & 0x01      # tested this cycle (TNCTOC=0), not failed

    def _enter(self, state: BmsState, contactor: ContactorState) -> None:
        self.state, self.contactor = state, contactor

    # ================= actuators =================
    def current_limits(self) -> tuple[float, float]:
        """(max discharge, max charge) in A, after derating."""
        factor = 0.5 if self.derated else 1.0
        return (self.params.read("MaxDischargeCurrent") * factor, self.params.read("MaxChargeCurrent") * factor)

    def _actual_current(self) -> float:
        """Current that flows given contactor state and BMS limits.
        Simplification: we assume the VCU/charger obey the BMS limits exactly."""
        if self.contactor != ContactorState.CLOSED:
            return 0.0
        max_dis, max_chg = self.current_limits()
        if self.state == BmsState.DRIVE:
            return min(self.load_current_a, max_dis)
        if self.state == BmsState.CHARGE:
            return -min(self.charge_current_req_a, max_chg)
        return 0.0

    def _select_balancing_cells(self) -> frozenset[int]:
        """Passive balancing on MEASURED voltages: bleed every cell more than the threshold above
        the lowest cell. Only when not driving / not in fault."""
        if not self.params.read("BalancingEnable") or self.state in (BmsState.DRIVE, BmsState.FAULT):
            return frozenset()
        v = self.readings.cell_voltages
        limit = min(v) + self.params.read("BalancingThresholdMv") / 1000.0
        return frozenset(i + 1 for i, cell_v in enumerate(v) if cell_v > limit)

    # ================= outputs to memory (what the ECU measured, not the plant truth) =================
    def _publish_live_data(self) -> None:
        r = self.readings
        w = self.params.write
        w("PackVoltage", round(sum(r.cell_voltages), 1), internal=True)
        w("PackCurrent", round(r.current_a, 1), internal=True)
        w("SOC", round(self.pack.soc, 1), internal=True)
        w("MaxCellTemp", round(r.temp_c, 1), internal=True)
        w("MaxCellVoltage", round(max(r.cell_voltages), 3), internal=True)
        w("MinCellVoltage", round(min(r.cell_voltages), 3), internal=True)
        w("BmsState", int(self.state), internal=True)
        w("ContactorState", int(self.contactor), internal=True)
