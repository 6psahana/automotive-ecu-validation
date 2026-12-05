"""UDS 0x19 ReadDTCInformation and 0x14 ClearDiagnosticInformation.

Supported 0x19 sub-functions:
  0x01 reportNumberOfDTCByStatusMask      19 01 <mask>             -> 59 01 <avail> <fmt=01> <count hi lo>
  0x02 reportDTCByStatusMask              19 02 <mask>             -> 59 02 <avail> {DTC(3) status}*
  0x04 reportDTCSnapshotRecordByDTCNumber 19 04 <DTC(3)> <rec>     -> 59 04 DTC(3) status {rec n (DID data)*}
  0x0A reportSupportedDTC                 19 0A                    -> 59 0A <avail> {DTC(3) status}*
0x14: 14 <group(3)>  FF FF FF = all DTCs, or one DTC number          -> 54
"""
from __future__ import annotations

from collections.abc import Callable

from bms_sim.ecu.fault_manager import AVAILABILITY_MASK, SNAPSHOT_PARAMS, FaultManager
from bms_sim.ecu.parameters import ParameterStore

from .constants import Nrc
from .did_codec import encode_did
from .server import NrcError

DTC_FORMAT_ISO14229_1 = 0x01
SNAPSHOT_RECORD = 0x01


def make_dtc_services(get_fm: Callable[[], FaultManager], params: ParameterStore) -> dict:
    """get_fm is a callable because the node keeps one FaultManager across application restarts."""

    def read_dtc_information(req: bytes, now: float) -> bytes:
        if len(req) < 2:
            raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
        fm, sub = get_fm(), req[1] & 0x7F
        if sub in (0x01, 0x02):
            if len(req) != 3:
                raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
            found = fm.matching(req[2])
            if sub == 0x01:
                return bytes([0x59, 0x01, AVAILABILITY_MASK, DTC_FORMAT_ISO14229_1]) + len(found).to_bytes(2, "big")
            return bytes([0x59, 0x02, AVAILABILITY_MASK]) + b"".join(_dtc_record(e) for e in found)
        if sub == 0x0A:
            if len(req) != 2:
                raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
            return bytes([0x59, 0x0A, AVAILABILITY_MASK]) + b"".join(_dtc_record(e) for e in fm.entries.values())
        if sub == 0x04:
            if len(req) != 6:
                raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
            entry = fm.by_code(int.from_bytes(req[2:5], "big"))
            if entry is None or req[5] not in (SNAPSHOT_RECORD, 0xFF):
                raise NrcError(Nrc.REQUEST_OUT_OF_RANGE)
            out = bytes([0x59, 0x04]) + _dtc_record(entry)
            if entry.snapshot:
                out += bytes([SNAPSHOT_RECORD, len(SNAPSHOT_PARAMS)])
                for name in SNAPSHOT_PARAMS:
                    d = params.definition(name)
                    out += d.did.to_bytes(2, "big") + encode_did(d, entry.snapshot[name])
            return out
        raise NrcError(Nrc.SUB_FUNCTION_NOT_SUPPORTED)

    def clear_diagnostic_information(req: bytes, now: float) -> bytes:
        if len(req) != 4:
            raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
        if not get_fm().clear(int.from_bytes(req[1:4], "big")):
            raise NrcError(Nrc.REQUEST_OUT_OF_RANGE, "unknown DTC group")
        return bytes([0x54])

    return {0x19: read_dtc_information, 0x14: clear_diagnostic_information}


def _dtc_record(entry) -> bytes:
    return entry.d.code.to_bytes(3, "big") + bytes([entry.status & AVAILABILITY_MASK])
