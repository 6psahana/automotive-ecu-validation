"""BMS application software: state machine, protection, current limiting, balancing.

Executed as a fixed-step task: step(dt) is what a real ECU's 10 ms / 100 ms OS task does.
No threads, no sleep, no CAN here -> every test is deterministic and runs in milliseconds
(10 simulated minutes take well under a second). CAN is attached in Phase 4.

      VCU mode OFF / close req dropped (from any active state)
   ┌─────────────────────────────────────────────────────────────┐
   ▼                                                             │
STANDBY ──(mode DRIVE/CHARGE + close req)──► PRECHARGE ──(300 ms)──► DRIVE / CHARGE
   ▲                                                             │
   │        any protection fault (from every state)              ▼
   └──(fault gone AND mode OFF)────────────────────────────── FAULT  (contactors open, latched)
"""
from __future__ import annotations

from enum import IntEnum

from .parameters import ParameterStore
from .plant import BatteryPack

PRECHARGE_TIME_S = 0.300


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


class FaultReason(IntEnum):
    OVER_VOLTAGE = 1
    UNDER_VOLTAGE = 2
    OVER_TEMPERATURE = 3
    VCU_COMM_LOSS = 4


class BmsApplication:
    def __init__(self, params: ParameterStore, pack: BatteryPack):
        self.params = params
        self.pack = pack
        # ---- inputs (from VCU over CAN in Phase 4; set directly by tests now) ----
        self.mode_request = ModeRequest.OFF
        self.contactor_close_req = False
        self.load_current_a = 0.0        # what the drivetrain would draw
        self.charge_current_req_a = 0.0  # what the charger offers
        self.vcu_comm_lost = False       # set by the CAN node's timeout monitor (Phase 4)
        # ---- internal state / outputs ----
        self.state = BmsState.STANDBY
        self.contactor = ContactorState.OPEN
        self.faults: set[FaultReason] = set()          # conditions present right now
        self.latched_faults: set[FaultReason] = set()  # why we are in FAULT (kept after condition clears)
        self.balancing_cells: frozenset[int] = frozenset()
        self._precharge_timer = 0.0
        self.time_s = 0.0
        self._publish_live_data()

    # ================= main task =================
    def step(self, dt: float) -> None:
        self.time_s += dt
        self.faults = self._check_protection()
        if self.state == BmsState.FAULT or self.faults:
            self.latched_faults |= self.faults
        self._run_state_machine(dt)
        current = self._actual_current()
        self.balancing_cells = self._select_balancing_cells()
        self.pack.step(dt, current, self.balancing_cells)
        self._publish_live_data()

    def run(self, duration_s: float, dt: float = 0.01) -> None:
        for _ in range(round(duration_s / dt)):
            self.step(dt)

    # ================= protection =================
    def _check_protection(self) -> set[FaultReason]:
        """Immediate threshold checks. Phase 7 adds debounce, DTCs and fault injection."""
        v = self.pack.cell_voltages
        faults = set()
        if max(v) > self.params.read("OverVoltageThreshold"):
            faults.add(FaultReason.OVER_VOLTAGE)
        if min(v) < self.params.read("UnderVoltageThreshold"):
            faults.add(FaultReason.UNDER_VOLTAGE)
        if self.pack.temp_c > self.params.read("OverTempThreshold"):
            faults.add(FaultReason.OVER_TEMPERATURE)
        if self.vcu_comm_lost:
            faults.add(FaultReason.VCU_COMM_LOSS)
        return faults

    # ================= state machine =================
    def _run_state_machine(self, dt: float) -> None:
        wants_active = self.mode_request != ModeRequest.OFF and self.contactor_close_req

        if self.faults and self.state != BmsState.FAULT:
            self._enter(BmsState.FAULT, ContactorState.OPEN)
            return

        if self.state == BmsState.STANDBY:
            if wants_active:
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
                # Mode change drive<->charge goes through STANDBY and a fresh precharge
                self._enter(BmsState.STANDBY, ContactorState.OPEN)

        elif self.state == BmsState.FAULT:
            # Latched: needs the fault to disappear AND the VCU to request OFF (key cycle)
            if not self.faults and self.mode_request == ModeRequest.OFF:
                self.latched_faults.clear()
                self._enter(BmsState.STANDBY, ContactorState.OPEN)

    def _enter(self, state: BmsState, contactor: ContactorState) -> None:
        self.state, self.contactor = state, contactor

    # ================= actuators =================
    def _actual_current(self) -> float:
        """Current that flows given contactor state and BMS limits.
        Simplification: we assume the VCU/charger obey the BMS limits exactly."""
        if self.contactor != ContactorState.CLOSED:
            return 0.0
        if self.state == BmsState.DRIVE:
            return min(self.load_current_a, self.params.read("MaxDischargeCurrent"))
        if self.state == BmsState.CHARGE:
            return -min(self.charge_current_req_a, self.params.read("MaxChargeCurrent"))
        return 0.0

    def _select_balancing_cells(self) -> frozenset[int]:
        """Passive balancing: bleed every cell more than the threshold above the lowest cell.
        Only when not driving (real BMSs usually balance at rest or during charge)."""
        if not self.params.read("BalancingEnable") or self.state in (BmsState.DRIVE, BmsState.FAULT):
            return frozenset()
        v = self.pack.cell_voltages
        limit = min(v) + self.params.read("BalancingThresholdMv") / 1000.0
        return frozenset(i + 1 for i, cell_v in enumerate(v) if cell_v > limit)

    # ================= outputs to memory =================
    def _publish_live_data(self) -> None:
        v = self.pack.cell_voltages
        w = self.params.write
        w("PackVoltage", round(self.pack.pack_voltage, 1), internal=True)
        w("PackCurrent", round(self.pack.current_a, 1), internal=True)
        w("SOC", round(self.pack.soc, 1), internal=True)
        w("MaxCellTemp", round(self.pack.temp_c, 1), internal=True)
        w("MaxCellVoltage", round(max(v), 3), internal=True)
        w("MinCellVoltage", round(min(v), 3), internal=True)
        w("BmsState", int(self.state), internal=True)
        w("ContactorState", int(self.contactor), internal=True)
