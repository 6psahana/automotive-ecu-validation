"""Fault / DTC manager: debouncing, ISO 14229 DTC status byte, freeze frames, operation cycles.

Real-ECU counterpart: the AUTOSAR Diagnostic Event Manager (DEM). Monitors report a raw result
every cycle; the manager debounces it into a *qualified* result and maintains the DTC status.

DTC status byte (ISO 14229-1, D.2):
  bit 0  TF     testFailed                           qualified failed right now
  bit 1  TFTOC  testFailedThisOperationCycle
  bit 2  PDTC   pendingDTC                           failed this or last cycle
  bit 3  CDTC   confirmedDTC                         stored "for the workshop"
  bit 4  TNCSLC testNotCompletedSinceLastClear
  bit 5  TFSLC  testFailedSinceLastClear
  bit 6  TNCTOC testNotCompletedThisOperationCycle
  bit 7  WIR    warningIndicatorRequested            (not supported here -> availability mask 0x7F)

Simplifications: confirmation after the first qualified failure (confirmation threshold 1),
no aging/displacement, one snapshot record (#1, captured at the first failure), DTC memory is
kept in RAM of the node object across ECU resets (stands in for NVM).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path

import yaml

DEFAULT_DTC_FILE = Path(__file__).resolve().parents[3] / "config" / "dtc_table.yaml"

TF, TFTOC, PDTC, CDTC, TNCSLC, TFSLC, TNCTOC, WIR = (1 << i for i in range(8))
AVAILABILITY_MASK = 0x7F
STATUS_AFTER_CLEAR = TNCSLC | TNCTOC        # 0x50
SNAPSHOT_PARAMS = ("SOC", "PackVoltage", "PackCurrent", "MaxCellTemp", "MaxCellVoltage", "MinCellVoltage", "BmsState")


class FaultReason(IntEnum):
    OVER_VOLTAGE = 1
    UNDER_VOLTAGE = 2
    OVER_TEMPERATURE = 3
    VCU_COMM_LOSS = 4
    TEMP_SENSOR = 5
    CURRENT_SENSOR = 6


OPEN_CONTACTORS = "open_contactors"      # reaction: BMS goes to FAULT, contactors open
DERATE_50 = "derate_50"                  # reaction: current limits halved


@dataclass(frozen=True)
class DtcDef:
    name: str
    code: int
    fault: FaultReason
    fail_s: float
    pass_s: float
    reaction: str
    text: str = ""

    @property
    def display(self) -> str:
        """0x1A0017 -> 'P1A00-17' (SAE J2012 letter from the top two bits)."""
        hi = self.code >> 8
        letter = "PCBU"[hi >> 14]
        return f"{letter}{(hi >> 12) & 0x3:X}{hi & 0xFFF:03X}-{self.code & 0xFF:02X}"


@dataclass
class DtcEntry:
    d: DtcDef
    status: int = STATUS_AFTER_CLEAR
    counter: float = 0.0                       # debounce counter in seconds (+ failing, - passing)
    occurrences: int = 0
    snapshot: dict | None = None


def load_dtc_defs(path: Path | str = DEFAULT_DTC_FILE) -> list[DtcDef]:
    with open(path, encoding="utf-8") as f:
        return [DtcDef(**{**e, "fault": FaultReason[e["fault"]]}) for e in yaml.safe_load(f)]


class FaultManager:
    def __init__(self, defs: list[DtcDef] | None = None, snapshot_provider: Callable[[], dict] = dict):
        self.entries = {d.fault: DtcEntry(d) for d in (defs or load_dtc_defs())}
        self.snapshot_provider = snapshot_provider

    # ---------------------------------------------------------------- monitor interface
    def report(self, fault: FaultReason, failed: bool | None, dt: float) -> None:
        """failed=None means 'not tested this cycle' (enable conditions not met)."""
        if failed is None:
            return
        e = self.entries[fault]
        if failed:
            e.counter = max(e.counter, 0.0) + dt                # jump to 0 on direction change
            if e.counter >= e.d.fail_s - 1e-9:
                e.counter = e.d.fail_s
                self._qualified_failed(e)
        else:
            e.counter = min(e.counter, 0.0) - dt
            if e.counter <= -e.d.pass_s + 1e-9:
                e.counter = -e.d.pass_s
                self._qualified_passed(e)

    def _qualified_failed(self, e: DtcEntry) -> None:
        if not e.status & TF:
            e.occurrences += 1
            if e.snapshot is None:
                e.snapshot = self.snapshot_provider()
        e.status |= TF | TFTOC | PDTC | CDTC | TFSLC
        e.status &= ~(TNCSLC | TNCTOC)

    def _qualified_passed(self, e: DtcEntry) -> None:
        e.status &= ~(TF | TNCSLC | TNCTOC)

    # ---------------------------------------------------------------- queries
    def failed(self, reaction: str | None = None) -> set[FaultReason]:
        return {f for f, e in self.entries.items() if e.status & TF and (reaction is None or e.d.reaction == reaction)}

    def by_code(self, code: int) -> DtcEntry | None:
        return next((e for e in self.entries.values() if e.d.code == code), None)

    def matching(self, mask: int) -> list[DtcEntry]:
        return [e for e in self.entries.values() if e.status & mask & AVAILABILITY_MASK]

    # ---------------------------------------------------------------- lifecycle
    def new_operation_cycle(self) -> None:
        """Called at power-up / ECU reset (one 'operation cycle' = one ignition/drive cycle)."""
        for e in self.entries.values():
            if not e.status & TFTOC and not e.status & TNCTOC:
                e.status &= ~PDTC                              # tested and passed whole cycle -> not pending
            e.status = (e.status & ~TFTOC) | TNCTOC
            e.counter = 0.0

    def clear(self, group: int = 0xFFFFFF) -> bool:
        """UDS 0x14. Returns False for an unknown group (-> NRC 0x31)."""
        targets = list(self.entries.values()) if group == 0xFFFFFF else [e for e in self.entries.values() if e.d.code == group]
        if not targets:
            return False
        for e in targets:
            e.status, e.counter, e.occurrences, e.snapshot = STATUS_AFTER_CLEAR, 0.0, 0, None
        return True
