"""Test bench abstraction: the same test code runs against a simulated or a real DUT.

  Bench
   ├── observer : CanObserver   (bus trace; on HIL fed by the real interface)
   ├── vcu      : VcuSimulator  (rest-bus; on HIL usually the HIL's restbus model)
   ├── tester   : UdsTester     (diagnostics over ISO-TP)
   └── dut      : SimulatedDut  | HardwareDut
                    inject(), clear_injections(), set_load(), power_cycle()

Only the DUT adapter knows HOW a fault is created: SimulatedDut manipulates the SensorInterface,
a HardwareDut would command a fault insertion unit, an electronic load and a lab power supply.
"""
from __future__ import annotations

import tempfile
import time
import uuid
from pathlib import Path

import yaml

from bms_sim.can_layer import CanConfig
from bms_sim.ecu import BatteryPack, BmsApplication, BmsNode, Injection, ParameterStore
from bms_sim.restbus import VcuSimulator
from bms_sim.testkit import BusRecorder, CanObserver, UdsTester

PROFILE_DIR = Path(__file__).resolve().parents[3] / "config" / "profiles"


def load_profile(name: str) -> dict:
    candidates = [PROFILE_DIR / f"{name}.yaml", Path(name)]
    for p in candidates:
        if p.exists():
            return yaml.safe_load(p.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"profile {name!r} not found in {PROFILE_DIR}")


def can_config_for(profile: dict, isolate: bool = True) -> CanConfig:
    """Virtual bus: a unique channel per test (no cross-talk). Real hardware: the profile's channel."""
    can = profile["can"]
    channel = can["channel"]
    if can["interface"] == "virtual" and isolate:
        channel = f"{channel}_{uuid.uuid4().hex[:8]}"
    return CanConfig(interface=can["interface"], channel=channel, bitrate=can.get("bitrate", 500_000))


class SimulatedDut:
    def __init__(self, cfg: CanConfig, nvm_path: Path, initial_soc: float = 80.0):
        app = BmsApplication(ParameterStore(nvm_path=nvm_path), BatteryPack(initial_soc=initial_soc))
        self.node = BmsNode(cfg, app)

    def start(self):
        self.node.start()

    def stop(self):
        self.node.stop()

    def inject(self, channel: str, kind: str | Injection, value: float | None = None) -> None:
        self.node.inject(channel, Injection(kind) if isinstance(kind, str) else kind, value)

    def clear_injections(self) -> None:
        self.node.clear_injections()

    def set_load(self, load_a: float = 0.0, charge_a: float = 0.0) -> None:
        self.node.set_load(load_a, charge_a)


class HardwareDut:
    """Placeholder for a HIL bench: documents the interface, refuses to pretend."""
    def __init__(self, profile: dict):
        self.profile = profile

    def start(self):
        raise NotImplementedError("HIL DUT adapter needs power supply / FIU / e-load drivers (see profile template)")

    stop = inject = clear_injections = set_load = start


class Bench:
    def __init__(self, profile: dict, nvm_dir: Path | None = None, settle_s: float = 0.5,
                 trace_path: Path | None = None):
        self.profile = profile
        self.recorder = None
        self.cfg = can_config_for(profile)
        self.tolerance_s = profile.get("timing_tolerance_s", 0.03)
        self._tmp = None
        if nvm_dir is None:
            self._tmp = tempfile.TemporaryDirectory()
            nvm_dir = Path(self._tmp.name)
        self.dut = SimulatedDut(self.cfg, nvm_dir / "nvm.json") if profile["dut"] == "simulated" else HardwareDut(profile)
        self.settle_s = settle_s
        self.trace_path = trace_path

    def __enter__(self) -> "Bench":
        if self.trace_path:                     # first on, last off: the trace contains the whole test
            self.recorder = BusRecorder(self.cfg, self.trace_path).start()
        self.observer = CanObserver(self.cfg).start()
        self.dut.start()
        self.vcu = VcuSimulator(self.cfg).start()
        self.tester = UdsTester(self.cfg).__enter__()
        time.sleep(self.settle_s)              # DUT boot + pre-close checks
        return self

    def __exit__(self, *exc) -> None:
        self.tester.__exit__(None, None, None)
        self.vcu.stop()
        self.dut.stop()
        self.observer.stop()
        if self.recorder:
            self.recorder.stop()
        if self._tmp:
            self._tmp.cleanup()
