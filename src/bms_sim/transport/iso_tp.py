"""ISO-TP endpoint (ISO 15765-2 concepts), classical CAN, normal 11-bit addressing.

"Sans-IO" design: the endpoint never touches a bus and never reads a clock.
  on_frame(data, now)  <- feed it every received CAN payload for its rx_id
  poll(now) -> [bytes] <- call it every task cycle; returns CAN payloads to transmit
  send(payload, now)   <- queue an upper-layer message (e.g. a UDS request/response)
  received / errors    <- completed messages and N_Result error events
Benefits: deterministic unit tests with simulated time, and the same object runs inside the
10 ms ECU task (BmsNode) or a tester thread.

Frame formats (first byte = PCI, Protocol Control Information):
  Single Frame       0x0L  data...                  L = 1..7 bytes
  First Frame        0x1L LL data(6)                 12-bit total length 8..4095
  Consecutive Frame  0x2N data(7)                    N = sequence number 1..15, 0, 1, ...
  Flow Control       0x3S BS STmin                   S: 0=ContinueToSend 1=Wait 2=Overflow

Simplified vs the standard: no CAN FD / escape sequences (> 4095 bytes), no extended or mixed
addressing, N_As/N_Ar (CAN TX confirmation) and N_Cs not modelled, max one block-size per FC.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum, IntEnum


class PciType(IntEnum):
    SINGLE = 0x0
    FIRST = 0x1
    CONSECUTIVE = 0x2
    FLOW_CONTROL = 0x3


class FlowStatus(IntEnum):
    CTS = 0       # ContinueToSend
    WAIT = 1
    OVERFLOW = 2


class NResult(Enum):
    """Error results, named as in ISO 15765-2."""
    N_TIMEOUT_BS = "no Flow Control received in time (sender)"
    N_TIMEOUT_CR = "no Consecutive Frame received in time (receiver)"
    N_WRONG_SN = "unexpected sequence number"
    N_INVALID_FS = "invalid flow status"
    N_UNEXP_PDU = "unexpected PDU (new message interrupted reception)"
    N_BUFFER_OVERFLOW = "receiver signalled overflow / message too long"
    N_WFT_OVRN = "too many Flow Control WAIT frames"


@dataclass
class IsoTpParams:
    block_size: int = 8           # CFs the peer may send before waiting for our next FC (0 = unlimited)
    st_min_ms: int = 0            # min gap we ask the peer to leave between its CFs
    n_bs_s: float = 1.0           # sender: max wait for FC
    n_cr_s: float = 1.0           # receiver: max wait for next CF
    max_rx_len: int = 4095        # our receive buffer
    max_wft: int = 5              # max FC.WAIT frames accepted in a row
    padding: int | None = 0xCC    # pad frames to 8 bytes (None = optimized DLC)


def decode_st_min(raw: int) -> float:
    """STmin byte -> seconds. 0x00-0x7F = ms, 0xF1-0xF9 = 100-900 us, reserved -> 127 ms."""
    if raw <= 0x7F:
        return raw / 1000.0
    if 0xF1 <= raw <= 0xF9:
        return (raw - 0xF0) / 10_000.0
    return 0.127


class IsoTpEndpoint:
    def __init__(self, params: IsoTpParams | None = None):
        self.p = params or IsoTpParams()
        self.received: deque[bytes] = deque()
        self.errors: list[NResult] = []
        self._out: list[bytes] = []
        # receiver state
        self._rx_buf: bytearray | None = None
        self._rx_len = 0
        self._rx_sn = 0
        self._rx_block_count = 0
        self._rx_deadline = 0.0
        # sender state
        self._tx_data = b""
        self._tx_pos = 0
        self._tx_sn = 0
        self._tx_state = "IDLE"     # IDLE / WAIT_FC / SENDING
        self._tx_deadline = 0.0
        self._tx_bs_left = 0
        self._tx_st_min = 0.0
        self._tx_next_cf = 0.0
        self._wft_count = 0

    # ================================================================ public API
    @property
    def tx_busy(self) -> bool:
        return self._tx_state != "IDLE"

    def send(self, payload: bytes, now: float) -> None:
        if self.tx_busy:
            raise RuntimeError("ISO-TP sender busy (one message at a time)")
        if not 1 <= len(payload) <= 4095:
            raise ValueError(f"payload length {len(payload)} not in 1..4095")
        if len(payload) <= 7:
            self._emit(bytes([len(payload)]) + payload)
            return
        self._tx_data, self._tx_pos, self._tx_sn = bytes(payload), 6, 1
        self._emit(bytes([0x10 | (len(payload) >> 8), len(payload) & 0xFF]) + payload[:6])
        self._tx_state, self._tx_deadline, self._wft_count = "WAIT_FC", now + self.p.n_bs_s, 0

    def on_frame(self, data: bytes, now: float) -> None:
        if not data:
            return
        pci = data[0] >> 4
        if pci == PciType.SINGLE:
            self._rx_single(data)
        elif pci == PciType.FIRST:
            self._rx_first(data, now)
        elif pci == PciType.CONSECUTIVE:
            self._rx_consecutive(data, now)
        elif pci == PciType.FLOW_CONTROL:
            self._rx_flow_control(data, now)
        # PCI 4..F: reserved -> ignored, as the standard requires

    def poll(self, now: float) -> list[bytes]:
        self._check_timeouts(now)
        while self._tx_state == "SENDING" and now >= self._tx_next_cf:
            self._send_next_cf(now)
            if self._tx_st_min > 0:
                break                      # paced: at most one CF per poll when STmin > 0
        out, self._out = self._out, []
        return out

    # ================================================================ receiver side
    def _rx_single(self, data: bytes) -> None:
        length = data[0] & 0x0F
        if length == 0 or length > 7 or len(data) < 1 + length:
            return                                          # invalid SF -> ignore
        if self._rx_buf is not None:
            self.errors.append(NResult.N_UNEXP_PDU)         # abort ongoing reception, accept new SF
            self._rx_buf = None
        self.received.append(bytes(data[1:1 + length]))

    def _rx_first(self, data: bytes, now: float) -> None:
        if len(data) < 8:
            return
        length = ((data[0] & 0x0F) << 8) | data[1]
        if length < 8:
            return                                          # FF_DL below 8 is invalid -> ignore
        if self._rx_buf is not None:
            self.errors.append(NResult.N_UNEXP_PDU)
        if length > self.p.max_rx_len:
            self._emit(bytes([0x30 | FlowStatus.OVERFLOW, 0, 0]))
            self.errors.append(NResult.N_BUFFER_OVERFLOW)
            self._rx_buf = None
            return
        self._rx_buf, self._rx_len, self._rx_sn = bytearray(data[2:8]), length, 1
        self._send_fc_cts(now)

    def _rx_consecutive(self, data: bytes, now: float) -> None:
        if self._rx_buf is None:
            return                                          # CF without FF -> ignore
        sn = data[0] & 0x0F
        if sn != self._rx_sn:
            self.errors.append(NResult.N_WRONG_SN)
            self._rx_buf = None
            return
        self._rx_buf += data[1:1 + min(7, self._rx_len - len(self._rx_buf))]
        self._rx_sn = (self._rx_sn + 1) % 16
        if len(self._rx_buf) >= self._rx_len:
            self.received.append(bytes(self._rx_buf))
            self._rx_buf = None
            return
        self._rx_block_count += 1
        if self.p.block_size and self._rx_block_count >= self.p.block_size:
            self._send_fc_cts(now)
        else:
            self._rx_deadline = now + self.p.n_cr_s

    def _send_fc_cts(self, now: float) -> None:
        self._emit(bytes([0x30 | FlowStatus.CTS, self.p.block_size, self.p.st_min_ms]))
        self._rx_block_count = 0
        self._rx_deadline = now + self.p.n_cr_s

    # ================================================================ sender side
    def _rx_flow_control(self, data: bytes, now: float) -> None:
        if self._tx_state != "WAIT_FC" or len(data) < 3:
            return                                          # unexpected FC -> ignore
        fs = data[0] & 0x0F
        if fs == FlowStatus.CTS:
            self._tx_bs_left = data[1] or -1                # 0 = no more FCs needed
            self._tx_st_min = decode_st_min(data[2])
            self._tx_state, self._tx_next_cf, self._wft_count = "SENDING", now, 0
        elif fs == FlowStatus.WAIT:
            self._wft_count += 1
            if self._wft_count > self.p.max_wft:
                self._abort_tx(NResult.N_WFT_OVRN)
            else:
                self._tx_deadline = now + self.p.n_bs_s
        elif fs == FlowStatus.OVERFLOW:
            self._abort_tx(NResult.N_BUFFER_OVERFLOW)
        else:
            self._abort_tx(NResult.N_INVALID_FS)

    def _send_next_cf(self, now: float) -> None:
        chunk = self._tx_data[self._tx_pos:self._tx_pos + 7]
        self._emit(bytes([0x20 | self._tx_sn]) + chunk)
        self._tx_pos += len(chunk)
        self._tx_sn = (self._tx_sn + 1) % 16
        self._tx_next_cf = now + self._tx_st_min
        if self._tx_pos >= len(self._tx_data):
            self._tx_state = "IDLE"
            return
        if self._tx_bs_left > 0:
            self._tx_bs_left -= 1
            if self._tx_bs_left == 0:
                self._tx_state, self._tx_deadline = "WAIT_FC", now + self.p.n_bs_s

    def _abort_tx(self, result: NResult) -> None:
        self.errors.append(result)
        self._tx_state = "IDLE"

    # ================================================================ common
    def _check_timeouts(self, now: float) -> None:
        if self._tx_state == "WAIT_FC" and now > self._tx_deadline:
            self._abort_tx(NResult.N_TIMEOUT_BS)
        if self._rx_buf is not None and now > self._rx_deadline:
            self.errors.append(NResult.N_TIMEOUT_CR)
            self._rx_buf = None

    def _emit(self, frame: bytes) -> None:
        if self.p.padding is not None:
            frame = frame + bytes([self.p.padding]) * (8 - len(frame))
        self._out.append(frame)
