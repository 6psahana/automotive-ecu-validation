"""Offline analysis of recorded CAN traces: decoding, bus-level checks, replay and an HTML dashboard."""
from .dashboard import build_data, write_dashboard
from .replay import Replayer, ReplayResult
from .trace import CycleStats, DecodedFrame, Trace

__all__ = ["Trace", "DecodedFrame", "CycleStats", "Replayer", "ReplayResult", "build_data", "write_dashboard"]
