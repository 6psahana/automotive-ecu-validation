"""Replay a recorded trace onto a bus with the original timing.

Typical uses in vehicle validation:
  * rest-bus replay   replay only the VCU frames (ID filter) to stimulate the DUT with "field" traffic
  * regression        replay the same stimulus against a new software version and compare reactions
  * tool test         replay a known trace into an analysis script to verify the script itself

A test tool must report its own error: Replayer measures how late each frame was sent
(max_lateness_ms). On Windows this is typically 1-3 ms; a hardware interface replays with us accuracy.

Limitation (important): a bus replay reproduces only what is ON the bus. A sensor fault inside the
ECU (Phase 7 injection) is not in the trace, so replay cannot reproduce it; that needs plant/sensor
data logging (MDF4 via XCP on a real ECU) or the HIL's own stimulus recording.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import can

from bms_sim.can_layer import CanConfig, create_bus


@dataclass
class ReplayResult:
    sent: int = 0
    skipped: int = 0
    max_lateness_ms: float = 0.0
    duration_s: float = 0.0


class Replayer:
    def __init__(self, can_config: CanConfig, source: Path | str | Iterable[can.Message],
                 ids: set[int] | None = None, exclude_ids: set[int] | None = None, speed: float = 1.0):
        if isinstance(source, (str, Path)):
            with can.LogReader(str(source)) as reader:
                source = list(reader)
        self.messages = sorted((m for m in source if not m.is_error_frame), key=lambda m: m.timestamp)
        self.cfg, self.ids, self.exclude_ids, self.speed = can_config, ids, exclude_ids or set(), speed
        self.result = ReplayResult()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def _selected(self, m: can.Message) -> bool:
        return (self.ids is None or m.arbitration_id in self.ids) and m.arbitration_id not in self.exclude_ids

    def run(self) -> ReplayResult:
        """Blocking replay. Timing is relative to the first frame of the trace (not the first selected one)."""
        if not self.messages:
            return self.result
        t0 = self.messages[0].timestamp
        with create_bus(self.cfg) as bus:
            start = time.perf_counter()
            for m in self.messages:
                if self._stop.is_set():
                    break
                if not self._selected(m):
                    self.result.skipped += 1
                    continue
                target = (m.timestamp - t0) / self.speed
                delay = target - (time.perf_counter() - start)
                if delay > 0:
                    time.sleep(delay)
                lateness = (time.perf_counter() - start - target) * 1000
                self.result.max_lateness_ms = max(self.result.max_lateness_ms, lateness)
                bus.send(can.Message(arbitration_id=m.arbitration_id, is_extended_id=m.is_extended_id,
                                     data=bytes(m.data), dlc=m.dlc))
                self.result.sent += 1
            self.result.duration_s = time.perf_counter() - start
        return self.result

    # ------------------------------------------------------------ background
    def start(self) -> Replayer:
        self._thread = threading.Thread(target=self.run, name="replayer", daemon=True)
        self._thread.start()
        return self

    def wait(self, timeout: float | None = None) -> ReplayResult:
        if self._thread:
            self._thread.join(timeout)
        return self.result

    def stop(self) -> None:
        self._stop.set()
        self.wait(2.0)
