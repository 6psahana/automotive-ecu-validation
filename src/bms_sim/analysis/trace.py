"""Offline trace analysis: load a recorded log, decode it with the DBC and run bus-level checks.

This is the "offline mode" of CANoe / CANalyzer, or a post-processing script on a test-drive log.
Most evaluation in vehicle validation happens offline, on logs, not on the live bus.

Checks:
  cycle_stats()           every DBC message with a GenMsgCycleTime: count, mean/min/max/std of the period,
                          violations outside +/-tolerance, MISSING if the message never appears
  alive_counter_errors()  counter does not increment by exactly 1 (lost or repeated frames)
  transitions()/timeline() state changes of an enum signal (e.g. BMS_State) with timestamps
  first()                 time of the first frame matching a predicate (reaction-time measurement)
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

import can

from bms_sim.dbc import DbcCodec, InvalidFrameError

DIAG_IDS = {0x7DF: "UDS functional request", 0x7E0: "UDS request", 0x7E8: "UDS response"}


@dataclass
class DecodedFrame:
    t: float                  # seconds since the first frame of the trace
    can_id: int
    name: str | None          # None = not in the DBC (diagnostic or unknown)
    signals: dict
    data: bytes


@dataclass
class CycleStats:
    name: str
    can_id: int
    nominal_ms: float
    tolerance_pct: float
    count: int
    mean_ms: float | None = None
    min_ms: float | None = None
    max_ms: float | None = None
    std_ms: float | None = None
    violations: list[tuple[float, float]] = field(default_factory=list)     # (t, period_ms)

    @property
    def verdict(self) -> str:
        if self.count == 0:
            return "MISSING"
        return "FAIL" if self.violations else "PASS"


def numeric(value) -> float:
    """cantools returns NamedSignalValue for enum signals; plots need the raw number."""
    return float(getattr(value, "value", value))


class Trace:
    def __init__(self, messages: Iterable[can.Message], codec: DbcCodec | None = None, source: str = ""):
        self.codec = codec or DbcCodec()
        self.source = source
        msgs = sorted((m for m in messages if not m.is_error_frame), key=lambda m: m.timestamp)
        self.t0 = msgs[0].timestamp if msgs else 0.0
        self.frames: list[DecodedFrame] = []
        self.undecodable: Counter = Counter()
        for m in msgs:
            try:
                name, signals = self.codec.message(m.arbitration_id).name, self.codec.decode(m)
            except (KeyError, InvalidFrameError):
                name, signals = None, {}
                if m.arbitration_id not in DIAG_IDS:
                    self.undecodable[m.arbitration_id] += 1
            self.frames.append(DecodedFrame(m.timestamp - self.t0, m.arbitration_id, name, signals, bytes(m.data)))
        self._by_name: dict[str, list[DecodedFrame]] = defaultdict(list)
        for f in self.frames:
            if f.name:
                self._by_name[f.name].append(f)

    @classmethod
    def from_file(cls, path: Path | str, codec: DbcCodec | None = None) -> Trace:
        with can.LogReader(str(path)) as reader:
            return cls(list(reader), codec, source=str(path))

    # ------------------------------------------------------------ overview
    @property
    def duration(self) -> float:
        return self.frames[-1].t if self.frames else 0.0

    def id_summary(self) -> list[dict]:
        counts = Counter(f.can_id for f in self.frames)
        names = {f.can_id: f.name for f in self.frames}
        return [{"id": i, "name": names[i] or DIAG_IDS.get(i, "unknown"), "count": n} for i, n in sorted(counts.items())]

    def frames_of(self, name: str) -> list[DecodedFrame]:
        return self._by_name.get(name, [])

    # ------------------------------------------------------------ checks
    def cycle_stats(self, tolerance_pct: float = 10.0) -> list[CycleStats]:
        out = []
        for msg in self.codec.db.messages:
            if not msg.cycle_time:
                continue
            frames = self.frames_of(msg.name)
            st = CycleStats(msg.name, msg.frame_id, float(msg.cycle_time), tolerance_pct, len(frames))
            periods = [(b.t, (b.t - a.t) * 1000) for a, b in pairwise(frames)]
            if periods:
                values = [p for _, p in periods]
                st.mean_ms, st.min_ms, st.max_ms = statistics.fmean(values), min(values), max(values)
                st.std_ms = statistics.pstdev(values)
                # inclusive limits; 1e-6 ms absorbs float rounding of the timestamps (110.00000000001 is 110.0)
                lo = st.nominal_ms * (1 - tolerance_pct / 100) - 1e-6
                hi = st.nominal_ms * (1 + tolerance_pct / 100) + 1e-6
                st.violations = [(t, p) for t, p in periods if not lo <= p <= hi]
            out.append(st)
        return out

    def alive_counter_errors(self, message: str, signal: str, modulo: int = 16) -> list[tuple[float, int, int]]:
        frames = self.frames_of(message)
        errors = []
        for a, b in pairwise(frames):
            prev, cur = int(numeric(a.signals[signal])), int(numeric(b.signals[signal]))
            if cur != (prev + 1) % modulo:
                errors.append((b.t, prev, cur))
        return errors

    def series(self, message: str, signal: str) -> tuple[list[float], list[float]]:
        frames = self.frames_of(message)
        return [f.t for f in frames], [numeric(f.signals[signal]) for f in frames]

    def transitions(self, message: str, signal: str) -> list[tuple[float, str, str]]:
        out, prev = [], None
        for f in self.frames_of(message):
            cur = str(f.signals[signal])
            if prev is not None and cur != prev:
                out.append((f.t, prev, cur))
            prev = cur
        return out

    def timeline(self, message: str, signal: str) -> list[tuple[float, float, str]]:
        """[(t_start, t_end, label)] - contiguous segments of an enum signal."""
        frames = self.frames_of(message)
        if not frames:
            return []
        segs, start, label = [], frames[0].t, str(frames[0].signals[signal])
        for t, _, new in self.transitions(message, signal):
            segs.append((start, t, label))
            start, label = t, new
        segs.append((start, frames[-1].t, label))
        return segs

    def first(self, message: str, predicate: Callable[[dict], bool], after: float = 0.0) -> float | None:
        return next((f.t for f in self.frames_of(message) if f.t >= after and predicate(f.signals)), None)
