"""BMS ECU as a CAN node: wraps BmsApplication with a COM layer (RX, TX, timeout monitoring).

Every 10 ms task cycle:
  1. RX      : drain bus, validate VCU_Command (DLC, range, alive counter), update app inputs
  2. Monitor : VCU_Command timeout (500 ms) -> substitute safe values + VCU_COMM_LOSS fault
  3. App     : BmsApplication.step(10 ms)
  4. TX      : BMS_Status / BMS_CellStats when their DBC cycle time is due, alive counter ++
  5. Diag    : ISO-TP on 0x7E0/0x7DF -> UDS server -> response on 0x7E8; S3 timer; ECU reset

Real-ECU counterpart: AUTOSAR COM + PduR + CanIf, with reception deadline monitoring and
substitute values. Here it is one small class.
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass
from typing import Callable

import can

from bms_sim.can_layer import CanConfig, create_bus
from bms_sim.dbc import DbcCodec, InvalidFrameError
from bms_sim.runtime import CyclicTask
from bms_sim.transport import IsoTpEndpoint, IsoTpParams

from .bms_logic import BmsApplication, ContactorState, ModeRequest
from .parameters import ParameterStore
from .plant import BatteryPack

log = logging.getLogger("bms.node")

TASK_PERIOD_S = 0.010
VCU_COMMAND_ID = 0x100
VCU_TIMEOUT_S = 0.500          # 10 x the 50 ms cycle
TX_MESSAGES = ("BMS_Status", "BMS_CellStats")
DIAG_REQ_PHYS_ID = 0x7E0       # tester -> this BMS (physical addressing)
DIAG_REQ_FUNC_ID = 0x7DF       # tester -> all ECUs (functional addressing, single frame only)
DIAG_RESP_ID = 0x7E8           # this BMS -> tester
ECU_BOOT_TIME_S = 0.200        # after 0x11 ECUReset the node is silent this long ("rebooting")

DiagHandler = Callable[[bytes, bool], "bytes | None"]   # (request, functional) -> response or None


def service_not_supported(request: bytes, functional: bool) -> bytes | None:
    """Placeholder until the UDS server exists (Phase 6): NRC 0x11 serviceNotSupported."""
    return None if functional else bytes([0x7F, request[0], 0x11])


@dataclass
class RxStats:
    ok: int = 0
    invalid_frame: int = 0         # wrong DLC (unknown IDs never pass the acceptance filter)
    out_of_range: int = 0          # valid frame, implausible signal value
    alive_counter_error: int = 0   # sender frozen (same counter twice)
    timeouts: int = 0              # number of times the VCU was declared lost


class BmsNode:
    def __init__(self, can_config: CanConfig | None = None, app: BmsApplication | None = None,
                 codec: DbcCodec | None = None, diag_handler: DiagHandler | None = None,
                 isotp_params: IsoTpParams | None = None):
        self.codec = codec or DbcCodec()
        self.app = app or BmsApplication(ParameterStore(), BatteryPack())
        rx_ids = (VCU_COMMAND_ID, DIAG_REQ_PHYS_ID, DIAG_REQ_FUNC_ID)
        self.bus = create_bus(can_config, can_filters=[{"can_id": i, "can_mask": 0x7FF} for i in rx_ids])
        self.stats = RxStats()
        self.lock = threading.RLock()  # tests/dashboard touch app state from other threads
        self._period = {n: self.codec.message(n).cycle_time / 1000.0 for n in TX_MESSAGES}
        self._next_tx: dict[str, float] = {}
        self._alive = {n: 0 for n in TX_MESSAGES}
        self._last_vcu_rx: float | None = None
        self._last_vcu_counter: int | None = None
        from bms_sim.uds import UdsServer          # local imports avoid an import cycle uds <-> ecu
        from bms_sim.uds.dtc_services import make_dtc_services
        self.diag_handler = diag_handler           # test double; None = real UDS server
        self.uds = UdsServer(self.app.params, conditions_ok=lambda: self.app.contactor == ContactorState.OPEN)
        self.uds.extra_services.update(make_dtc_services(lambda: self.app.fault_manager, self.app.params))
        self._offline_until = 0.0
        self.resets = 0
        self.isotp = IsoTpEndpoint(isotp_params)          # physical channel 0x7E0 / 0x7E8
        self._func_rx = IsoTpEndpoint(isotp_params)       # functional 0x7DF: receive-only, SF only
        self._pending_responses: deque[bytes] = deque()
        self._task = CyclicTask("bms_10ms", TASK_PERIOD_S, self._cycle)

    # ---------------- lifecycle ----------------
    def start(self) -> "BmsNode":
        self._task.start()
        return self

    def stop(self) -> None:
        self._task.stop()
        self.bus.shutdown()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    # ---------------- fault injection (in HIL: fault insertion unit / plant-model manipulation) ----------------
    def inject(self, channel: str, kind, value: float | None = None) -> None:
        with self.lock:
            self.app.sensors.inject(channel, kind, value)

    def clear_injections(self) -> None:
        with self.lock:
            self.app.sensors.clear()

    # ---------------- plant-side inputs (in HIL these are electrical loads, not CAN) ----------------
    def set_load(self, load_current_a: float = 0.0, charge_current_req_a: float = 0.0) -> None:
        with self.lock:
            self.app.load_current_a = load_current_a
            self.app.charge_current_req_a = charge_current_req_a

    # ---------------- task body ----------------
    def _cycle(self, now: float) -> None:
        with self.lock:
            if now < self._offline_until:           # rebooting: no RX processing, no TX
                while self.bus.recv(timeout=0) is not None:
                    pass
                return
            self._receive(now)
            self._monitor_vcu_timeout(now)
            self.app.step(TASK_PERIOD_S)
            self._transmit(now)
            self._diagnostics(now)

    def _receive(self, now: float) -> None:
        while (frame := self.bus.recv(timeout=0)) is not None:
            if frame.arbitration_id == VCU_COMMAND_ID:
                self._handle_vcu_command(frame, now)
            elif frame.arbitration_id == DIAG_REQ_PHYS_ID:
                self.isotp.on_frame(bytes(frame.data), now)
            elif frame.arbitration_id == DIAG_REQ_FUNC_ID and frame.data and frame.data[0] >> 4 == 0:
                self._func_rx.on_frame(bytes(frame.data), now)   # functional: only Single Frames

    def _handle_vcu_command(self, frame: can.Message, now: float) -> None:
        try:
            values = self.codec.decode(frame, decode_choices=False)
        except InvalidFrameError as e:
            self.stats.invalid_frame += 1
            log.warning("RX invalid frame ignored: %s", e)
            return
        if bad := self.codec.out_of_range(frame):
            self.stats.out_of_range += 1
            log.warning("RX VCU_Command ignored, implausible values %s", bad)
            return
        counter = values["VCU_AliveCounter"]
        if counter == self._last_vcu_counter:
            self.stats.alive_counter_error += 1
            log.warning("RX VCU_Command ignored, alive counter frozen at %d", counter)
            return
        # Frame accepted: only now does it refresh the timeout monitor
        self._last_vcu_counter = counter
        self._last_vcu_rx = now
        self.stats.ok += 1
        self.app.mode_request = ModeRequest(int(values["VCU_ModeRequest"]))
        self.app.contactor_close_req = bool(values["VCU_ContactorCloseReq"])

    def _monitor_vcu_timeout(self, now: float) -> None:
        if self._last_vcu_rx is None:
            return  # not monitored before first reception (ECU may wake before the VCU)
        lost = now - self._last_vcu_rx > VCU_TIMEOUT_S
        if lost and not self.app.vcu_comm_lost:
            self.stats.timeouts += 1
            log.error("VCU_Command timeout (> %.0f ms): substituting OFF, opening contactors", VCU_TIMEOUT_S * 1000)
        elif not lost and self.app.vcu_comm_lost:
            log.info("VCU_Command reception recovered")
        self.app.vcu_comm_lost = lost
        if lost:  # substitute values = the safe state
            self.app.mode_request = ModeRequest.OFF
            self.app.contactor_close_req = False

    def _transmit(self, now: float) -> None:
        for name in TX_MESSAGES:
            due = self._next_tx.get(name, now)
            if now < due:
                continue
            self._next_tx[name] = due + self._period[name] if due + self._period[name] > now else now + self._period[name]
            frame = self.codec.encode(name, self._signals(name), saturate=True)
            self._alive[name] = (self._alive[name] + 1) % 16
            try:
                self.bus.send(frame)
            except can.CanError as e:
                log.error("TX %s failed: %s", name, e)

    def _signals(self, name: str) -> dict:
        p = self.app.params
        if name == "BMS_Status":
            return {
                "BMS_SOC": p.read("SOC"), "BMS_PackVoltage": p.read("PackVoltage"),
                "BMS_PackCurrent": p.read("PackCurrent"), "BMS_MaxCellTemp": p.read("MaxCellTemp"),
                "BMS_State": int(self.app.state), "BMS_ContactorState": int(self.app.contactor),
                "BMS_AliveCounter": self._alive[name],
            }
        v = list(self.app.readings.cell_voltages)  # measured values (incl. injected sensor faults)
        return {
            "BMS_MaxCellVoltage": max(v), "BMS_MinCellVoltage": min(v),
            "BMS_MaxCellVoltageId": v.index(max(v)) + 1, "BMS_MinCellVoltageId": v.index(min(v)) + 1,
            "BMS_BalancingActive": int(bool(self.app.balancing_cells)),
        }

    def _diagnostics(self, now: float) -> None:
        for endpoint, functional in ((self.isotp, False), (self._func_rx, True)):
            while endpoint.received:
                request = endpoint.received.popleft()
                log.info("DIAG RX %s %s", "func" if functional else "phys", request.hex(" ").upper())
                if self.diag_handler:
                    response = self.diag_handler(request, functional)
                else:
                    response = self.uds.handle(request, functional, now)
                if response:
                    self._pending_responses.append(response)
            for err in endpoint.errors:
                log.warning("ISO-TP error: %s (%s)", err.name, err.value)
            endpoint.errors.clear()
        if self._pending_responses and not self.isotp.tx_busy:
            response = self._pending_responses.popleft()
            log.info("DIAG TX %s", response.hex(" ").upper())
            self.isotp.send(response, now)
        for data in self.isotp.poll(now):
            self.bus.send(can.Message(arbitration_id=DIAG_RESP_ID, is_extended_id=False, data=data))
        self.uds.tick(now)
        if self.uds.reset_requested and not self.isotp.tx_busy and not self._pending_responses:
            self._perform_reset(now)

    def _perform_reset(self, now: float) -> None:
        """ECU reset: RAM lost, NVM kept, software restarts. The battery (plant) is not reset."""
        kind = {1: "hard", 3: "soft"}.get(self.uds.reset_requested, "?")
        log.warning("ECU %s reset: offline for %.0f ms", kind, ECU_BOOT_TIME_S * 1000)
        params, pack, fm = self.app.params, self.app.pack, self.app.fault_manager
        params.reset_ram()
        fm.new_operation_cycle()                   # DTC memory survives the reset (it is "NVM")
        self.app = BmsApplication(params, pack, fm)
        self.uds.reset_requested = None
        self.uds.power_on(now)
        self.isotp = IsoTpEndpoint(self.isotp.p)
        self._func_rx = IsoTpEndpoint(self._func_rx.p)
        self._pending_responses.clear()
        self._alive = {n: 0 for n in TX_MESSAGES}
        self._next_tx = {}
        self._last_vcu_rx = self._last_vcu_counter = None
        self._offline_until = now + ECU_BOOT_TIME_S
        self.resets += 1
