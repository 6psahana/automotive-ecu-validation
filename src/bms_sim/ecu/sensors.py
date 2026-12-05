"""Sensor interface between plant and BMS software, with fault injection.

Real ECU: cell-monitoring ICs, current shunt / Hall sensor, NTC thermistors -> ADC -> software.
Here:     the plant's true values -> optional injected fault -> the values the software "measures".

In a HIL rig, the same faults are produced by the fault insertion unit (open/short circuits) or by
manipulating the plant model's sensor outputs. Channels:
  "cell:<n>"     cell n voltage (1..96)
  "temperature"  pack temperature sensor
  "current"      pack current sensor
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .plant import BatteryPack


class Injection(Enum):
    OFFSET = "offset"     # measured = real + value      (drifted / mis-calibrated sensor)
    STUCK = "stuck"       # measured frozen at the value at injection time (frozen ADC, dead IC)
    VALUE = "value"       # measured = value             (open / short circuit -> rail value)


@dataclass
class SensorFault:
    kind: Injection
    value: float | None = None


@dataclass(frozen=True)
class Readings:
    cell_voltages: tuple[float, ...]
    temp_c: float
    current_a: float


class SensorInterface:
    def __init__(self, pack: BatteryPack):
        self.pack = pack
        self.faults: dict[str, SensorFault] = {}

    def inject(self, channel: str, kind: Injection, value: float | None = None) -> None:
        if kind is Injection.STUCK and value is None:
            value = self._real(channel)
        self.faults[channel] = SensorFault(kind, value)

    def clear(self, channel: str | None = None) -> None:
        if channel is None:
            self.faults.clear()
        else:
            self.faults.pop(channel, None)

    def read(self) -> Readings:
        cells = tuple(self._apply(f"cell:{i}", v) for i, v in enumerate(self.pack.cell_voltages, start=1))
        return Readings(cells, self._apply("temperature", self.pack.temp_c), self._apply("current", self.pack.current_a))

    def _real(self, channel: str) -> float:
        if channel.startswith("cell:"):
            return self.pack.cell_voltages[int(channel[5:]) - 1]
        return {"temperature": self.pack.temp_c, "current": self.pack.current_a}[channel]

    def _apply(self, channel: str, real: float) -> float:
        f = self.faults.get(channel)
        if f is None:
            return real
        if f.kind is Injection.OFFSET:
            return real + f.value
        return f.value    # STUCK and VALUE both report a fixed number
