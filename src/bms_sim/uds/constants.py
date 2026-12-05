"""UDS (ISO 14229-1) service IDs, sessions and negative response codes used by this ECU."""
from enum import IntEnum

POSITIVE_RESPONSE_OFFSET = 0x40     # positive response SID = request SID + 0x40
NEGATIVE_RESPONSE_SID = 0x7F        # 7F <request SID> <NRC>
SUPPRESS_POS_RSP_BIT = 0x80         # bit 7 of the sub-function byte


class Sid(IntEnum):
    DIAGNOSTIC_SESSION_CONTROL = 0x10
    ECU_RESET = 0x11
    CLEAR_DIAGNOSTIC_INFORMATION = 0x14
    READ_DTC_INFORMATION = 0x19
    READ_DATA_BY_IDENTIFIER = 0x22
    SECURITY_ACCESS = 0x27
    WRITE_DATA_BY_IDENTIFIER = 0x2E
    TESTER_PRESENT = 0x3E


class Session(IntEnum):
    DEFAULT = 0x01
    PROGRAMMING = 0x02
    EXTENDED = 0x03


class Nrc(IntEnum):
    GENERAL_REJECT = 0x10
    SERVICE_NOT_SUPPORTED = 0x11
    SUB_FUNCTION_NOT_SUPPORTED = 0x12
    INCORRECT_MESSAGE_LENGTH_OR_INVALID_FORMAT = 0x13
    CONDITIONS_NOT_CORRECT = 0x22
    REQUEST_SEQUENCE_ERROR = 0x24
    REQUEST_OUT_OF_RANGE = 0x31
    SECURITY_ACCESS_DENIED = 0x33
    INVALID_KEY = 0x35
    EXCEEDED_NUMBER_OF_ATTEMPTS = 0x36
    REQUIRED_TIME_DELAY_NOT_EXPIRED = 0x37
    RESPONSE_PENDING = 0x78
    SUB_FUNCTION_NOT_SUPPORTED_IN_ACTIVE_SESSION = 0x7E
    SERVICE_NOT_SUPPORTED_IN_ACTIVE_SESSION = 0x7F


# NRCs that must NOT be sent in response to a functionally addressed request (ISO 14229-1)
SUPPRESSED_FOR_FUNCTIONAL = {Nrc.SERVICE_NOT_SUPPORTED, Nrc.SUB_FUNCTION_NOT_SUPPORTED, Nrc.REQUEST_OUT_OF_RANGE,
                             Nrc.SUB_FUNCTION_NOT_SUPPORTED_IN_ACTIVE_SESSION, Nrc.SERVICE_NOT_SUPPORTED_IN_ACTIVE_SESSION}

# Timing advertised in the 0x10 positive response
P2_SERVER_MAX_MS = 50               # max time to first response
P2_STAR_SERVER_MAX_MS = 5000        # max time after a 0x78 response pending
S3_SERVER_S = 5.0                   # non-default session times out without requests / TesterPresent
