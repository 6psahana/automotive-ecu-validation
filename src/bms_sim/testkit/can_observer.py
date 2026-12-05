"""Passive bus monitor: records and decodes every frame in the background (like a CANoe Trace window).

Tests never call bus.recv() themselves. They ask the observer questions:
  observer.wait_for("BMS_Status", lambda s: s["BMS_State"] == "Drive", timeout=1.0)
  observer.frames("BMS_Status")   -> list of ObservedFrame for timing / counter analysis
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

import can

from bms_sim.can_layer import CanConfig, create_bus
from bms_sim.dbc import DbcCodec, InvalidFrameError


@dataclass(frozen=True)
class ObservedFrame:
    timestamp: float
    can_id: int
    data: bytes
    name: str | None          # None = could not be decoded
    signals: dict

    def trace_line(self) -> str:
        sig = ", ".join(f"{k}={v}" for k, v in self.signals.items())
        return f"{self.timestamp:14.3f}  {self.can_id:03X}  [{len(self.data)}] {self.data.hex(' ').upper():<23}  {self.name or '??'}: {sig}"


class CanObserver:
    def __init__(self, can_config: CanConfig | None = None, codec: DbcCodec | None = None, maxlen: int = 20_000):
        self.codec = codec or DbcCodec()
        self.bus = create_bus(can_config)
        self._frames: deque[ObservedFrame] = deque(maxlen=maxlen)
        self._cv = threading.Condition()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="observer", daemon=True)

    def start(self) -> "CanObserver":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self.bus.shutdown()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def _run(self) -> None:
        while not self._stop.is_set():
            msg = self.bus.recv(timeout=0.05)
            if msg is None:
                continue
            try:
                name = self.codec.message(msg.arbitration_id).name
                signals = self.codec.decode(msg)
                signals = {k: (str(v) if not isinstance(v, (int, float)) else v) for k, v in signals.items()}
            except (InvalidFrameError, KeyError):
                name, signals = None, {}
            with self._cv:
                self._frames.append(ObservedFrame(msg.timestamp, msg.arbitration_id, bytes(msg.data), name, signals))
                self._cv.notify_all()

    # ---------------- queries ----------------
    def frames(self, name: str | None = None, since: float = 0.0) -> list[ObservedFrame]:
        with self._cv:
            return [f for f in self._frames if (name is None or f.name == name) and f.timestamp >= since]

    def latest(self, name: str) -> dict | None:
        found = self.frames(name)
        return found[-1].signals if found else None

    def wait_for_id(self, can_id: int, since: float, timeout: float = 1.0) -> ObservedFrame | None:
        """First frame with this CAN ID at/after `since` (works for non-DBC frames such as 0x7E8).
        Needed because the observer is an independent receiver: another node may already have a frame
        that the observer thread has not recorded yet."""
        deadline = time.monotonic() + timeout
        with self._cv:
            while True:
                for f in self._frames:
                    if f.can_id == can_id and f.timestamp >= since:
                        return f
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cv.wait(remaining)

    def wait_for(self, name: str, predicate: Callable[[dict], bool] = lambda s: True,
                 timeout: float = 1.0, since: float | None = None) -> ObservedFrame | None:
        """First frame (received after `since`, default: now) that satisfies predicate, or None on timeout."""
        since = time.time() if since is None else since
        deadline = time.monotonic() + timeout
        with self._cv:
            while True:
                for f in self._frames:
                    if f.name == name and f.timestamp >= since and predicate(f.signals):
                        return f
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cv.wait(remaining)
