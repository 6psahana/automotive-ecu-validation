"""Battery pack plant model: the 'physical world' the BMS measures.

Deliberately simple (good enough for validation scenarios, NOT for battery engineering):
  * SOC per cell by coulomb counting:  dSOC = -I * dt / capacity
  * Cell voltage = OCV(SOC) - I * R_internal   (no RC dynamics, no hysteresis)
  * One lumped pack temperature: Joule heating in, linear cooling to ambient out
  * Balancing = a fixed bleed current from selected cells
Sign convention: current > 0 = discharge, < 0 = charge (matches BMS_PackCurrent in the DBC).
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass

# Simplified NMC open-circuit-voltage curve: (SOC %, volts)
OCV_TABLE = [(0, 3.00), (10, 3.45), (20, 3.55), (50, 3.70), (80, 3.95), (90, 4.05), (100, 4.20)]
_OCV_SOCS = [s for s, _ in OCV_TABLE]


def ocv(soc: float) -> float:
    """Linear interpolation in OCV_TABLE, clamped to the table ends."""
    soc = min(max(soc, _OCV_SOCS[0]), _OCV_SOCS[-1])
    i = max(bisect_left(_OCV_SOCS, soc), 1)
    (s0, v0), (s1, v1) = OCV_TABLE[i - 1], OCV_TABLE[i]
    return v0 + (v1 - v0) * (soc - s0) / (s1 - s0)


@dataclass
class PackConfig:
    n_cells: int = 96                 # 96s -> ~355 V nominal
    capacity_ah: float = 100.0
    r_cell_ohm: float = 0.001
    ambient_c: float = 25.0
    heat_capacity_j_per_k: float = 400_000.0
    cooling_w_per_k: float = 600.0
    balance_current_a: float = 0.5


class BatteryPack:
    def __init__(self, cfg: PackConfig | None = None, initial_soc: float = 80.0,
                 cell_soc_offsets: dict[int, float] | None = None):
        self.cfg = cfg or PackConfig()
        offsets = cell_soc_offsets or {}
        # Cells are numbered 1..n like on a real wiring diagram
        self.cell_soc = [initial_soc + offsets.get(i, 0.0) for i in range(1, self.cfg.n_cells + 1)]
        self.temp_c = self.cfg.ambient_c
        self.current_a = 0.0

    def step(self, dt: float, current_a: float, balancing_cells: frozenset[int] = frozenset()) -> None:
        self.current_a = current_a
        ah_per_pct = self.cfg.capacity_ah / 100.0
        for idx in range(self.cfg.n_cells):
            cell_current = current_a + (self.cfg.balance_current_a if idx + 1 in balancing_cells else 0.0)
            self.cell_soc[idx] -= cell_current * dt / 3600.0 / ah_per_pct
            self.cell_soc[idx] = min(max(self.cell_soc[idx], 0.0), 100.0)
        heat_w = current_a ** 2 * self.cfg.r_cell_ohm * self.cfg.n_cells
        cool_w = (self.temp_c - self.cfg.ambient_c) * self.cfg.cooling_w_per_k
        self.temp_c += (heat_w - cool_w) * dt / self.cfg.heat_capacity_j_per_k

    # ---------- "sensor" outputs ----------
    @property
    def cell_voltages(self) -> list[float]:
        return [ocv(s) - self.current_a * self.cfg.r_cell_ohm for s in self.cell_soc]

    @property
    def pack_voltage(self) -> float:
        return sum(self.cell_voltages)

    @property
    def soc(self) -> float:
        return sum(self.cell_soc) / len(self.cell_soc)
