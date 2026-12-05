"""VCU rest-bus simulation: sends VCU_Command every 50 ms, with switches for communication faults.

In a real test bench this is what CANoe's rest-bus simulation (IG blocks / CAPL nodes) or the
HIL's restbus model does for every ECU that is not physically present.
"""
from __future__ import annotations

import threading

import can

from bms_sim.can_layer import CanConfig, create_bus
from bms_sim.dbc import DbcCodec
from bms_sim.ecu.bms_logic import ModeRequest
from bms_sim.runtime import CyclicTask


class VcuSimulator:
    def __init__(self, can_config: CanConfig | None = None, codec: DbcCodec | None = None):
        self.codec = codec or DbcCodec()
        # TX-only node: filter on an ID nobody sends, and drain the queue every cycle
        self.bus = create_bus(can_config, can_filters=[{"can_id": 0x7FF, "can_mask": 0x7FF}])
        self.mode = ModeRequest.OFF
        self.close_req = False
        # ---- fault injection switches ----
        self.transmitting = True      # False = VCU silent (unplugged / bus-off / asleep)
        self.freeze_counter = False   # True = alive counter stuck (frozen software)
        self.mode_raw_override: int | None = None   # e.g. 3 = value outside DBC range
        self.truncate_dlc: int | None = None        # e.g. 4 = send a short frame
        self._counter = 0
        self.sent = 0
        self._lock = threading.Lock()
        self._task = CyclicTask("vcu_50ms", self.codec.message("VCU_Command").cycle_time / 1000.0, self._cycle)

    def start(self) -> "VcuSimulator":
        self._task.start()
        return self

    def stop(self) -> None:
        self._task.stop()
        self.bus.shutdown()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def request(self, mode: ModeRequest, close: bool) -> None:
        with self._lock:
            self.mode, self.close_req = mode, close

    def _cycle(self, _now: float) -> None:
        while self.bus.recv(timeout=0) is not None:
            pass
        with self._lock:
            if not self.transmitting:
                return
            if not self.freeze_counter:
                self._counter = (self._counter + 1) % 16
            frame = self.codec.encode("VCU_Command", {
                "VCU_ModeRequest": int(self.mode), "VCU_ContactorCloseReq": int(self.close_req),
                "VCU_AliveCounter": self._counter})
            data = bytearray(frame.data)
            if self.mode_raw_override is not None:          # bypass the DBC range check on purpose
                data[0] = (data[0] & ~0x03) | (self.mode_raw_override & 0x03)
            if self.truncate_dlc is not None:
                data = data[: self.truncate_dlc]
        self.bus.send(can.Message(arbitration_id=frame.arbitration_id, is_extended_id=False, data=data))
        self.sent += 1
