"""Thin wrapper around cantools so the rest of the project never handles raw bytes.

Physical value  --encode-->  raw integer  --pack-->  CAN payload bytes
     raw = (physical - offset) / factor        physical = raw * factor + offset
"""
from __future__ import annotations

from pathlib import Path

import can
import cantools
from cantools.database.can import Database, Message

DEFAULT_DBC = Path(__file__).resolve().parents[3] / "dbc" / "bms.dbc"


class SignalRangeError(ValueError):
    """A physical value is outside the DBC [min|max] range."""


class InvalidFrameError(ValueError):
    """A received frame cannot be decoded (unknown ID or wrong length)."""


class DbcCodec:
    def __init__(self, dbc_path: Path | str = DEFAULT_DBC):
        self.db: Database = cantools.database.load_file(str(dbc_path))

    def message(self, name_or_id: str | int) -> Message:
        if isinstance(name_or_id, int):
            return self.db.get_message_by_frame_id(name_or_id)
        return self.db.get_message_by_name(name_or_id)

    # ---------- transmit side ----------
    def encode(self, message_name: str, signals: dict, saturate: bool = False) -> can.Message:
        """Physical values -> can.Message.

        saturate=False (default): out-of-range values raise SignalRangeError (catches software bugs).
        saturate=True: values are clamped to [min, max] (what a running ECU does so that one
        implausible internal value never stops its whole transmission).
        """
        msg = self.message(message_name)
        signals = dict(signals)
        for sig in msg.signals:
            value = signals.get(sig.name)
            if isinstance(value, (int, float)) and sig.minimum is not None and sig.maximum is not None:
                if saturate:
                    signals[sig.name] = min(max(value, sig.minimum), sig.maximum)
                elif not sig.minimum <= value <= sig.maximum:
                    raise SignalRangeError(
                        f"{sig.name}={value} outside [{sig.minimum}, {sig.maximum}] {sig.unit or ''}".strip())
        data = msg.encode(signals, scaling=True, strict=True)
        return can.Message(arbitration_id=msg.frame_id, is_extended_id=False, data=data)

    # ---------- receive side ----------
    def decode(self, frame: can.Message, decode_choices: bool = True) -> dict:
        """can.Message -> {signal: physical value}. Raises InvalidFrameError for bad frames."""
        try:
            msg = self.db.get_message_by_frame_id(frame.arbitration_id)
        except KeyError:
            raise InvalidFrameError(f"Unknown CAN ID 0x{frame.arbitration_id:03X}") from None
        if len(frame.data) != msg.length:
            raise InvalidFrameError(
                f"{msg.name}: DLC {len(frame.data)} != expected {msg.length}")
        return msg.decode(bytes(frame.data), decode_choices=decode_choices, scaling=True)

    def out_of_range(self, frame: can.Message) -> dict:
        """Receiver-side plausibility check: signals whose decoded value violates DBC min/max.

        A frame can be perfectly valid CAN (good CRC, right DLC) and still carry an
        implausible value -- e.g. a faulty sensor. That is an application-level fault.
        """
        values = self.decode(frame, decode_choices=False)
        msg = self.message(frame.arbitration_id)
        bad = {}
        for sig in msg.signals:
            v = values[sig.name]
            if sig.minimum is not None and v < sig.minimum or sig.maximum is not None and v > sig.maximum:
                bad[sig.name] = v
        return bad
