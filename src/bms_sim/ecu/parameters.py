"""Simulated ECU memory: a typed, validated parameter store with RAM and NVM areas.

Real ECU                          This simulation
--------------------------------  ---------------------------------------------
RAM variables (live data)         dict values, restored to defaults on reset
EEPROM / data flash (NVM)         JSON file, survives a new ParameterStore
Calibration area + limits         min/max/pattern in config/bms_parameters.yaml
Access protection                 RO/RW flag (security access added in Phase 6)
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

DEFAULT_PARAM_FILE = Path(__file__).resolve().parents[3] / "config" / "bms_parameters.yaml"
_TYPES = {"float": float, "int": int, "bool": bool, "str": str}


class Access(Enum):
    RO = "RO"
    RW = "RW"


class Storage(Enum):
    RAM = "RAM"
    NVM = "NVM"


class ParamErrorCode(Enum):
    """Why a request failed. Phase 6 maps these to UDS negative response codes."""
    UNKNOWN = "unknown parameter"
    READ_ONLY = "parameter is read-only"
    WRONG_TYPE = "wrong data type"
    OUT_OF_RANGE = "value out of range"


class ParamError(Exception):
    def __init__(self, code: ParamErrorCode, detail: str):
        super().__init__(f"{code.value}: {detail}")
        self.code = code


@dataclass(frozen=True)
class ParamDef:
    name: str
    did: int
    type: str
    access: Access
    storage: Storage
    default: Any
    unit: str = ""
    min: float | None = None
    max: float | None = None
    pattern: str | None = None
    description: str = ""
    # diagnostic (UDS) encoding: physical = raw * resolution + offset, big-endian
    length: int = 1
    resolution: float = 1.0
    offset: float = 0.0
    signed: bool = False


def load_param_defs(path: Path | str = DEFAULT_PARAM_FILE) -> list[ParamDef]:
    with open(path, encoding="utf-8") as f:
        groups = yaml.safe_load(f)
    defs = []
    for entries in groups.values():
        for e in entries:
            defs.append(ParamDef(**{**e, "access": Access(e["access"]), "storage": Storage(e["storage"])}))
    return defs


class ParameterStore:
    def __init__(self, defs: list[ParamDef] | None = None, nvm_path: Path | str | None = None):
        self._defs = {d.name: d for d in (defs or load_param_defs())}
        self._by_did = {d.did: d for d in self._defs.values()}
        self._nvm_path = Path(nvm_path) if nvm_path else None
        self._values = {name: d.default for name, d in self._defs.items()}
        self._load_nvm()

    # ---------- lookup ----------
    def definition(self, name_or_did: str | int) -> ParamDef:
        table = self._by_did if isinstance(name_or_did, int) else self._defs
        try:
            return table[name_or_did]
        except KeyError:
            shown = f"0x{name_or_did:04X}" if isinstance(name_or_did, int) else name_or_did
            raise ParamError(ParamErrorCode.UNKNOWN, shown) from None

    def read(self, name_or_did: str | int) -> Any:
        return self._values[self.definition(name_or_did).name]

    # ---------- write ----------
    def write(self, name_or_did: str | int, value: Any, *, internal: bool = False) -> None:
        """External writes (tester) are fully validated.
        internal=True is the ECU application updating its own live data, which skips the RO check."""
        d = self.definition(name_or_did)
        if d.access is Access.RO and not internal:
            raise ParamError(ParamErrorCode.READ_ONLY, d.name)
        value = self._validate(d, value)
        self._values[d.name] = value
        if d.storage is Storage.NVM and not internal:
            self._save_nvm()

    def _validate(self, d: ParamDef, value: Any) -> Any:
        py_type = _TYPES[d.type]
        # bool is a subclass of int in Python: reject True for an int/float parameter and 1 for a bool one
        if (py_type is bool) != isinstance(value, bool):
            raise ParamError(ParamErrorCode.WRONG_TYPE, f"{d.name} expects {d.type}, got {type(value).__name__}")
        if py_type is float and isinstance(value, int):
            value = float(value)
        if not isinstance(value, py_type):
            raise ParamError(ParamErrorCode.WRONG_TYPE, f"{d.name} expects {d.type}, got {type(value).__name__}")
        if d.min is not None and value < d.min or d.max is not None and value > d.max:
            raise ParamError(ParamErrorCode.OUT_OF_RANGE, f"{d.name}={value} not in [{d.min}, {d.max}] {d.unit}".rstrip())
        if d.pattern and not re.fullmatch(d.pattern, value):
            raise ParamError(ParamErrorCode.OUT_OF_RANGE, f"{d.name}={value!r} does not match {d.pattern}")
        return value

    # ---------- reset / persistence ----------
    def reset_ram(self) -> None:
        """What an ECU reset does to memory: RAM back to defaults, NVM untouched."""
        for d in self._defs.values():
            if d.storage is Storage.RAM:
                self._values[d.name] = d.default

    def _save_nvm(self) -> None:
        if self._nvm_path:
            nvm = {n: v for n, v in self._values.items() if self._defs[n].storage is Storage.NVM}
            self._nvm_path.write_text(json.dumps(nvm, indent=2), encoding="utf-8")

    def _load_nvm(self) -> None:
        if self._nvm_path and self._nvm_path.exists():
            for name, value in json.loads(self._nvm_path.read_text(encoding="utf-8")).items():
                if name in self._defs:
                    self._values[name] = value

    def snapshot(self) -> dict[str, Any]:
        return dict(self._values)
