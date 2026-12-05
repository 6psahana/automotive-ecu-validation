"""Cyclic task runner: the simulator's stand-in for an RTOS task (e.g. an AUTOSAR OS 10 ms task).

Deadline-based scheduling: the next wake-up is computed from the previous *deadline*, not from
"now", so timing errors do not accumulate (no drift). Jitter still exists because Windows/Linux
desktops are not real-time operating systems.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)


class CyclicTask:
    def __init__(self, name: str, period_s: float, body: Callable[[float], None]):
        self.name, self.period_s, self._body = name, period_s, body
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.overruns = 0

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=self.name, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        deadline = time.monotonic()
        while not self._stop.is_set():
            try:
                self._body(time.monotonic())
            except Exception:                      # a crashing task must be visible, not silent
                log.exception("task %s raised", self.name)
            deadline += self.period_s
            delay = deadline - time.monotonic()
            if delay < 0:                          # overrun: we are late; resync instead of bursting
                self.overruns += 1
                deadline = time.monotonic()
                continue
            self._stop.wait(delay)
