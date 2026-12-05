"""Record every frame on the bus to a log file (Vector ASC / BLF, or python-can CSV / .log).

Real-world equivalent: the CANoe/CANalyzer "Logging block", a Vector GL logger in a test car,
or the trace recording of a HIL bench. The file format is chosen by the extension:

  .asc  Vector ASCII     human-readable, diff-able, large
  .blf  Vector binary    compact, the de-facto exchange format with OEMs and suppliers
  .csv / .log            python-can formats (scripts, quick inspection)

Simplification: on the virtual bus the recorder is just another receiver. A real logger timestamps
in hardware (us accuracy) and also records error frames, bus load and the bus-off state.
"""
from __future__ import annotations

import logging
from pathlib import Path

import can

from bms_sim.can_layer import CanConfig, create_bus

log = logging.getLogger(__name__)


class RecorderError(RuntimeError):
    """The log writer failed: the log is incomplete and must not be used as evidence."""


class BusRecorder:
    def __init__(self, can_config: CanConfig, path: Path | str, log_channel: int = 1):
        self.cfg = can_config
        self.path = Path(path)
        self.log_channel = log_channel            # logical channel in the file ("CAN 1"), like a Vector logger
        self._bus = self._notifier = self._writer = None
        self.frames = 0
        self.dropped = 0
        self._error: Exception | None = None

    def start(self) -> "BusRecorder":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._bus = create_bus(self.cfg)
        self._writer = can.Logger(str(self.path))
        self._notifier = can.Notifier(self._bus, [self._on_frame])
        log.info("recording %s -> %s", self.cfg.channel, self.path)
        return self

    def _on_frame(self, msg: can.Message) -> None:
        # The bus channel name (e.g. "bms_vbus_1a2b") is not a valid channel number for ASC/BLF;
        # python-can would derive one from trailing digits and the BLF writer then fails.
        msg.channel = self.log_channel
        try:
            self._writer.on_message_received(msg)
            self.frames += 1
        except Exception as exc:                  # keep the bus thread alive, but remember: the log is broken
            self._error = self._error or exc
            self.dropped += 1

    def stop(self) -> Path:
        if self._notifier:
            self._notifier.stop()
            self._writer.stop()            # flushes and closes the file (BLF writes its header here)
            self._bus.shutdown()
            error, self._notifier = self._error or self._notifier.exception, None
            if error is not None:          # a logger that fails silently is worse than no logger
                raise RecorderError(f"recording to {self.path} incomplete: {self.frames} frames written, "
                                    f"{self.dropped} dropped, first error {error!r}") from error
            log.info("recorded %d frames to %s", self.frames, self.path)
        return self.path

    def __enter__(self) -> "BusRecorder":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
