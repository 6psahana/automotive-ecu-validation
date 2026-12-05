"""UDS diagnostic server (ISO 14229-1 concepts) for the simulated BMS.

Pure logic like the ISO-TP endpoint: handle(request, functional, now) -> response bytes or None.
No bus, no clock -> unit-testable on simulated time; BmsNode calls it from its 10 ms task.

Generic NRC evaluation order (simplified from ISO 14229-1, figure "general server response behaviour"):
  1. SID supported?                          else 0x11 serviceNotSupported
  2. SID supported in active session?        else 0x7F serviceNotSupportedInActiveSession
  3. service-specific checks: length 0x13, sub-function 0x12, security 0x33, conditions 0x22, range 0x31 ...
Functional requests: NRCs 0x11 / 0x12 / 0x31 / 0x7E / 0x7F are suppressed (no response at all).
"""
from __future__ import annotations

import random
from collections.abc import Callable

from bms_sim.ecu.parameters import Access, ParamError, ParameterStore

from .constants import (
    NEGATIVE_RESPONSE_SID,
    P2_SERVER_MAX_MS,
    P2_STAR_SERVER_MAX_MS,
    POSITIVE_RESPONSE_OFFSET,
    S3_SERVER_S,
    SUPPRESS_POS_RSP_BIT,
    SUPPRESSED_FOR_FUNCTIONAL,
    Nrc,
    Session,
    Sid,
)
from .did_codec import DidLengthError, DidValueError, decode_did, encode_did
from .security import compute_key

MAX_FAILED_KEY_ATTEMPTS = 3
SECURITY_DELAY_S = 10.0

ALL = {Session.DEFAULT, Session.EXTENDED}
SESSION_TABLE = {                     # which services are available in which session
    Sid.DIAGNOSTIC_SESSION_CONTROL: ALL,
    Sid.ECU_RESET: ALL,
    Sid.READ_DATA_BY_IDENTIFIER: ALL,
    Sid.TESTER_PRESENT: ALL,
    Sid.SECURITY_ACCESS: {Session.EXTENDED},
    Sid.WRITE_DATA_BY_IDENTIFIER: {Session.EXTENDED},
}


class NrcError(Exception):
    def __init__(self, nrc: Nrc, reason: str = ""):
        super().__init__(f"NRC 0x{nrc:02X} {nrc.name}: {reason}")
        self.nrc = nrc


class UdsServer:
    def __init__(self, params: ParameterStore, *, conditions_ok: Callable[[], bool] = lambda: True,
                 rng: random.Random | None = None):
        """conditions_ok: application says whether write/reset is safe now (e.g. contactors open)."""
        self.params = params
        self.conditions_ok = conditions_ok
        self.rng = rng or random.Random()
        self.reset_requested: int | None = None      # sub-function of a pending 0x11, executed by the node
        self.extra_services: dict[int, Callable[[bytes, float], bytes | None]] = {}   # Phase 7 adds 0x14 / 0x19
        self._failed_attempts = 0
        self._delay_until = 0.0
        self.power_on(0.0)

    # ================================================================ lifecycle
    def power_on(self, now: float) -> None:
        """State after power-up / ECU reset."""
        self.session = Session.DEFAULT
        self.security_unlocked = False
        self._seed: bytes | None = None
        self._last_activity = now

    def tick(self, now: float) -> None:
        """S3 timer: leave a non-default session after 5 s without any request."""
        if self.session != Session.DEFAULT and now - self._last_activity > S3_SERVER_S:
            self._change_session(Session.DEFAULT)

    def _change_session(self, session: Session) -> None:
        self.session = session
        self.security_unlocked = False               # every session transition re-locks the ECU
        self._seed = None

    # ================================================================ dispatcher
    def handle(self, request: bytes, functional: bool = False, now: float = 0.0) -> bytes | None:
        if not request:
            return None
        self._last_activity = now
        sid = request[0]
        services = {
            Sid.DIAGNOSTIC_SESSION_CONTROL: self._session_control,
            Sid.ECU_RESET: self._ecu_reset,
            Sid.READ_DATA_BY_IDENTIFIER: self._read_did,
            Sid.SECURITY_ACCESS: self._security_access,
            Sid.WRITE_DATA_BY_IDENTIFIER: self._write_did,
            Sid.TESTER_PRESENT: self._tester_present,
            **self.extra_services,
        }
        try:
            if sid not in services:
                raise NrcError(Nrc.SERVICE_NOT_SUPPORTED)
            if self.session not in SESSION_TABLE.get(sid, ALL):
                raise NrcError(Nrc.SERVICE_NOT_SUPPORTED_IN_ACTIVE_SESSION, f"session 0x{self.session:02X}")
            return services[sid](request, now)
        except NrcError as e:
            if functional and e.nrc in SUPPRESSED_FOR_FUNCTIONAL:
                return None
            return bytes([NEGATIVE_RESPONSE_SID, sid, e.nrc])

    @staticmethod
    def _positive(request: bytes, payload: bytes = b"") -> bytes:
        return bytes([request[0] + POSITIVE_RESPONSE_OFFSET]) + payload

    @staticmethod
    def _sub_function(request: bytes) -> tuple[int, bool]:
        return request[1] & 0x7F, bool(request[1] & SUPPRESS_POS_RSP_BIT)

    # ================================================================ 0x10 DiagnosticSessionControl
    def _session_control(self, req: bytes, now: float) -> bytes | None:
        if len(req) != 2:
            raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
        sub, suppress = self._sub_function(req)
        if sub not in (Session.DEFAULT, Session.EXTENDED):       # 0x02 programming: no bootloader simulated
            raise NrcError(Nrc.SUB_FUNCTION_NOT_SUPPORTED)
        self._change_session(Session(sub))
        timing = P2_SERVER_MAX_MS.to_bytes(2, "big") + (P2_STAR_SERVER_MAX_MS // 10).to_bytes(2, "big")
        return None if suppress else self._positive(req, bytes([sub]) + timing)

    # ================================================================ 0x11 ECUReset
    def _ecu_reset(self, req: bytes, now: float) -> bytes | None:
        if len(req) != 2:
            raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
        sub, suppress = self._sub_function(req)
        if sub not in (0x01, 0x03):                              # hardReset, softReset
            raise NrcError(Nrc.SUB_FUNCTION_NOT_SUPPORTED)
        if not self.conditions_ok():
            raise NrcError(Nrc.CONDITIONS_NOT_CORRECT, "contactors closed")
        self.reset_requested = sub                               # executed after the response is sent
        return None if suppress else self._positive(req, bytes([sub]))

    # ================================================================ 0x22 ReadDataByIdentifier
    def _read_did(self, req: bytes, now: float) -> bytes:
        n = len(req) - 1
        if n == 0 or n % 2:
            raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
        payload = b""
        for i in range(1, len(req), 2):
            did = int.from_bytes(req[i:i + 2], "big")
            try:
                d = self.params.definition(did)
            except ParamError:
                continue                                         # unsupported DIDs are skipped ...
            payload += req[i:i + 2] + encode_did(d, self.params.read(d.name))
        if not payload:
            raise NrcError(Nrc.REQUEST_OUT_OF_RANGE, "no supported DID")   # ... unless none is supported
        return self._positive(req, payload)

    # ================================================================ 0x27 SecurityAccess
    def _security_access(self, req: bytes, now: float) -> bytes:
        if len(req) < 2:
            raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
        sub, _ = self._sub_function(req)
        if sub == 0x01:                                          # requestSeed, level 1
            if len(req) != 2:
                raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
            if now < self._delay_until:
                raise NrcError(Nrc.REQUIRED_TIME_DELAY_NOT_EXPIRED)
            if self.security_unlocked:
                return self._positive(req, b"\x01\x00\x00\x00\x00")   # already unlocked: zero seed
            self._seed = self.rng.randint(1, 0xFFFFFFFF).to_bytes(4, "big")
            return self._positive(req, b"\x01" + self._seed)
        if sub == 0x02:                                          # sendKey, level 1
            if len(req) != 6:
                raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
            if self._seed is None:
                raise NrcError(Nrc.REQUEST_SEQUENCE_ERROR, "sendKey without requestSeed")
            expected, self._seed = compute_key(self._seed, 1), None   # a seed is valid for one attempt
            if req[2:] != expected:
                self._failed_attempts += 1
                if self._failed_attempts >= MAX_FAILED_KEY_ATTEMPTS:
                    self._failed_attempts = 0
                    self._delay_until = now + SECURITY_DELAY_S
                    raise NrcError(Nrc.EXCEEDED_NUMBER_OF_ATTEMPTS)
                raise NrcError(Nrc.INVALID_KEY)
            self._failed_attempts = 0
            self.security_unlocked = True
            return self._positive(req, b"\x02")
        raise NrcError(Nrc.SUB_FUNCTION_NOT_SUPPORTED)

    # ================================================================ 0x2E WriteDataByIdentifier
    def _write_did(self, req: bytes, now: float) -> bytes:
        if len(req) < 4:
            raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
        did = int.from_bytes(req[1:3], "big")
        try:
            d = self.params.definition(did)
        except ParamError:
            raise NrcError(Nrc.REQUEST_OUT_OF_RANGE, "unknown DID") from None
        if d.access is not Access.RW:
            raise NrcError(Nrc.REQUEST_OUT_OF_RANGE, "DID not writable")
        if not self.security_unlocked:
            raise NrcError(Nrc.SECURITY_ACCESS_DENIED)
        try:
            value = decode_did(d, req[3:])
        except DidLengthError as e:
            raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT, str(e)) from None
        except DidValueError as e:
            raise NrcError(Nrc.REQUEST_OUT_OF_RANGE, str(e)) from None
        if not self.conditions_ok():
            raise NrcError(Nrc.CONDITIONS_NOT_CORRECT, "contactors closed")
        try:
            self.params.write(d.name, value)
        except ParamError as e:
            raise NrcError(Nrc.REQUEST_OUT_OF_RANGE, str(e)) from None
        return self._positive(req, req[1:3])

    # ================================================================ 0x3E TesterPresent
    def _tester_present(self, req: bytes, now: float) -> bytes | None:
        if len(req) != 2:
            raise NrcError(Nrc.INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT)
        sub, suppress = self._sub_function(req)
        if sub != 0x00:
            raise NrcError(Nrc.SUB_FUNCTION_NOT_SUPPORTED)
        return None if suppress else self._positive(req, b"\x00")
