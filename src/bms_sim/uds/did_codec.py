"""Physical value <-> DID bytes, driven by the parameter table (shared by ECU and tester).

UDS data is big-endian by convention. physical = raw * resolution + offset.
"""
from __future__ import annotations

from typing import Any

from bms_sim.ecu.parameters import ParamDef


class DidLengthError(ValueError):
    """Wrong number of data bytes -> NRC 0x13."""


class DidValueError(ValueError):
    """Bytes cannot represent a valid value -> NRC 0x31."""


def encode_did(d: ParamDef, value: Any) -> bytes:
    if d.type == "str":
        raw = str(value).encode("ascii")
        if len(raw) > d.length:
            raise DidValueError(f"{d.name}: {len(raw)} chars > {d.length}")
        return raw.ljust(d.length, b" ")
    if d.type == "bool":
        return bytes([1 if value else 0])
    raw_int = round((value - d.offset) / d.resolution)
    try:
        return raw_int.to_bytes(d.length, "big", signed=d.signed)
    except OverflowError:
        raise DidValueError(f"{d.name}={value} does not fit in {d.length} byte(s)") from None


def decode_did(d: ParamDef, data: bytes) -> Any:
    if len(data) != d.length:
        raise DidLengthError(f"{d.name}: expected {d.length} byte(s), got {len(data)}")
    if d.type == "str":
        try:
            return data.decode("ascii").rstrip(" ")
        except UnicodeDecodeError:
            raise DidValueError(f"{d.name}: not ASCII") from None
    if d.type == "bool":
        if data[0] not in (0, 1):
            raise DidValueError(f"{d.name}: 0x{data[0]:02X} is not 0/1")
        return bool(data[0])
    physical = int.from_bytes(data, "big", signed=d.signed) * d.resolution + d.offset
    return int(round(physical)) if d.type == "int" else round(physical, 6)
