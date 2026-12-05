"""Phase 6 unit tests: UDS server logic on simulated time (no bus).

Every request/response is written as hex exactly as it appears in a trace, so each test is
also a readable specification of the ECU's diagnostic behaviour.
"""
import random

import pytest

from bms_sim.ecu import ParameterStore
from bms_sim.uds import UdsServer, compute_key


class Ctx:
    """Server under test + controllable application condition (contactors open/closed)."""
    def __init__(self, tmp_path):
        self.contactors_open = True
        self.params = ParameterStore(nvm_path=tmp_path / "nvm.json")
        self.server = UdsServer(self.params, conditions_ok=lambda: self.contactors_open, rng=random.Random(7))

    def rq(self, hex_req: str, now: float = 0.0, functional: bool = False) -> str | None:
        resp = self.server.handle(bytes.fromhex(hex_req.replace(" ", "")), functional, now)
        return None if resp is None else resp.hex(" ").upper()

    def unlock(self, now: float = 0.0) -> None:
        assert self.rq("10 03", now).startswith("50 03")
        seed = bytes.fromhex(self.rq("27 01", now)[6:].replace(" ", ""))
        assert self.rq("27 02 " + compute_key(seed).hex(), now) == "67 02"


@pytest.fixture
def ctx(tmp_path):
    return Ctx(tmp_path)


# ======================================================================= 0x10 session control
class TestSessionControl:
    @pytest.mark.parametrize("req, resp", [("10 01", "50 01 00 32 01 F4"), ("10 03", "50 03 00 32 01 F4")])
    def test_tc_uds_001_session_positive(self, ctx, req, resp):
        """REQ-UDS-001: Default/extended session; response carries P2=50 ms (0x0032), P2*=5000 ms (0x01F4 x 10 ms)."""
        assert ctx.rq(req) == resp

    def test_tc_uds_002_suppress_positive_response(self, ctx):
        """REQ-UDS-002: Sub-function bit 7 set -> session changes, but no positive response."""
        assert ctx.rq("10 83") is None
        assert ctx.server.session == 0x03

    @pytest.mark.parametrize("req, nrc", [("10", "13"), ("10 03 00", "13"), ("10 02", "12"), ("10 04", "12")],
                             ids=["too_short", "too_long", "programming_unsupported", "unknown_session"])
    def test_tc_uds_003_session_negative(self, ctx, req, nrc):
        """REQ-UDS-003: Malformed or unsupported session requests are rejected."""
        assert ctx.rq(req) == f"7F 10 {nrc}"

    def test_tc_uds_004_s3_timeout(self, ctx):
        """REQ-UDS-004: Extended session falls back to default 5 s after the last request (S3)."""
        ctx.rq("10 03", now=0.0)
        ctx.server.tick(4.9)
        assert ctx.server.session == 0x03
        ctx.rq("3E 80", now=4.0)                              # TesterPresent restarts S3
        ctx.server.tick(8.9)
        assert ctx.server.session == 0x03
        ctx.server.tick(9.1)
        assert ctx.server.session == 0x01

    def test_tc_uds_005_session_change_relocks_security(self, ctx):
        """REQ-UDS-005: Any session transition re-locks security access."""
        ctx.unlock()
        ctx.rq("10 03")
        assert ctx.rq("2E 02 03 6E") == "7F 2E 33"


# ======================================================================= 0x22 read data by identifier
class TestReadDid:
    def test_tc_uds_010_read_vin(self, ctx):
        """REQ-UDS-010: DID F190 returns the 17-character VIN as ASCII."""
        assert ctx.rq("22 F1 90") == "62 F1 90 " + b"WBMSSIM0000000001".hex(" ").upper()

    def test_tc_uds_011_read_multiple_dids(self, ctx):
        """REQ-UDS-011: Several DIDs in one request; unsupported ones are skipped."""
        ctx.params.write("PackCurrent", -12.5, internal=True)
        assert ctx.rq("22 02 05 99 99 01 02") == "62 02 05 05 DC 01 02 FF 83"   # 150.0 A, then -12.5 A (signed)

    @pytest.mark.parametrize("req, nrc", [("22", "13"), ("22 F1", "13"), ("22 F1 90 01", "13"), ("22 99 99", "31"),
                                          ("22 99 99 88 88", "31")],
                             ids=["no_did", "half_did", "odd_length", "unknown_did", "all_unknown"])
    def test_tc_uds_012_read_negative(self, ctx, req, nrc):
        """REQ-UDS-012: Length errors -> 0x13; no supported DID at all -> 0x31."""
        assert ctx.rq(req) == f"7F 22 {nrc}"


# ======================================================================= 0x27 security access
class TestSecurityAccess:
    def test_tc_uds_020_seed_key_unlock(self, ctx):
        """REQ-UDS-020: requestSeed returns a 4-byte non-zero seed; the correct key unlocks; then seed = 0."""
        ctx.rq("10 03")
        seed_resp = ctx.rq("27 01")
        assert seed_resp.startswith("67 01") and seed_resp != "67 01 00 00 00 00" and len(seed_resp.split()) == 6
        seed = bytes.fromhex(seed_resp[6:].replace(" ", ""))
        assert ctx.rq("27 02 " + compute_key(seed).hex()) == "67 02"
        assert ctx.rq("27 01") == "67 01 00 00 00 00"

    def test_tc_uds_021_attempt_counter_and_delay(self, ctx):
        """REQ-UDS-021: 3rd invalid key -> 0x36; requestSeed refused (0x37) for 10 s, then allowed."""
        ctx.rq("10 03")
        for attempt, expected in ((1, "35"), (2, "35"), (3, "36")):
            ctx.rq("27 01", now=attempt)
            assert ctx.rq("27 02 00 00 00 00", now=attempt) == f"7F 27 {expected}"
        assert ctx.rq("27 01", now=3.0 + 9.9) == "7F 27 37"   # boundary: 9.9 s into the delay
        assert ctx.rq("27 01", now=3.0 + 10.0).startswith("67 01")

    def test_tc_uds_022_seed_is_single_use(self, ctx):
        """REQ-UDS-022: After a sendKey (right or wrong) a new requestSeed is needed (else 0x24)."""
        ctx.rq("10 03")
        ctx.rq("27 01")
        ctx.rq("27 02 00 00 00 00")
        assert ctx.rq("27 02 00 00 00 00") == "7F 27 24"

    @pytest.mark.parametrize("req, nrc", [("27", "13"), ("27 01 00", "13"), ("27 02 00", "13"), ("27 03", "12"),
                                          ("27 02 00 00 00 00", "24")],
                             ids=["no_subfunction", "seed_too_long", "key_too_short", "level_2_unsupported",
                                  "key_without_seed"])
    def test_tc_uds_023_security_negative(self, ctx, req, nrc):
        """REQ-UDS-023: Malformed security requests."""
        ctx.rq("10 03")
        assert ctx.rq(req) == f"7F 27 {nrc}"

    def test_tc_uds_024_security_not_in_default_session(self, ctx):
        """REQ-UDS-024: SecurityAccess is only available in the extended session."""
        assert ctx.rq("27 01") == "7F 27 7F"


# ======================================================================= 0x2E write data by identifier
class TestWriteDid:
    def test_tc_uds_030_write_and_read_back(self, ctx, tmp_path):
        """REQ-UDS-030: Valid calibration write -> 6E + DID, value readable, persisted in NVM."""
        ctx.unlock()
        assert ctx.rq("2E 02 03 6E") == "6E 02 03"            # 0x6E = 110 x 0.5 = 55.0 degC
        assert ctx.rq("22 02 03") == "62 02 03 6E"
        assert ParameterStore(nvm_path=tmp_path / "nvm.json").read("OverTempThreshold") == 55.0

    @pytest.mark.parametrize("req, nrc", [
        pytest.param("2E 02", "13", id="no_data"),
        pytest.param("2E 02 03", "13", id="did_without_value"),
        pytest.param("2E 99 99 01", "31", id="unknown_did"),
        pytest.param("2E F1 95 30 32 2E 30 30 2E 30 30", "31", id="read_only_did"),
        pytest.param("2E 02 03 00 6E", "13", id="value_too_long"),
        pytest.param("2E 02 03 96", "31", id="above_max_75degC"),
        pytest.param("2E 02 03 4F", "31", id="below_min_39_5degC"),
        pytest.param("2E 02 06 02", "31", id="bool_value_2"),
        pytest.param("2E F1 90 " + b"WBMSSIM00000000O1".hex(), "31", id="vin_letter_O"),
        pytest.param("2E F1 90 " + b"WBMSSIM000000001".hex(), "13", id="vin_16_chars"),
    ])
    def test_tc_uds_031_write_negative(self, ctx, req, nrc):
        """REQ-UDS-031: Invalid writes are rejected with the specified NRC and do not change memory."""
        ctx.unlock()
        before = ctx.params.snapshot()
        assert ctx.rq(req) == f"7F 2E {nrc}"
        assert ctx.params.snapshot() == before

    @pytest.mark.parametrize("raw, value", [("50", 40.0), ("8C", 70.0)], ids=["min_40", "max_70"])
    def test_tc_uds_032_write_boundaries(self, ctx, raw, value):
        """REQ-UDS-032: Calibration limits are inclusive."""
        ctx.unlock()
        assert ctx.rq(f"2E 02 03 {raw}") == "6E 02 03"
        assert ctx.params.read("OverTempThreshold") == value

    def test_tc_uds_033_write_requires_extended_session(self, ctx):
        """REQ-UDS-033: WriteDataByIdentifier is not available in the default session."""
        assert ctx.rq("2E 02 03 6E") == "7F 2E 7F"

    def test_tc_uds_034_write_requires_security(self, ctx):
        """REQ-UDS-034: WriteDataByIdentifier requires security access."""
        ctx.rq("10 03")
        assert ctx.rq("2E 02 03 6E") == "7F 2E 33"

    def test_tc_uds_035_write_blocked_while_contactors_closed(self, ctx):
        """REQ-UDS-035: Calibration may not change while the HV system is active (0x22)."""
        ctx.unlock()
        ctx.contactors_open = False
        assert ctx.rq("2E 02 03 6E") == "7F 2E 22"

    @pytest.mark.parametrize("req, nrc, why", [
        ("2E 02 03 00 6E", "13", "length is checked before conditions"),
        ("2E F1 95 30", "31", "non-writable DID is checked before conditions"),
    ])
    def test_tc_uds_036_nrc_priority(self, ctx, req, nrc, why):
        """REQ-UDS-036: With several errors at once, the NRC follows the defined evaluation order."""
        ctx.unlock()
        ctx.contactors_open = False
        assert ctx.rq(req) == f"7F 2E {nrc}", why


# ======================================================================= 0x11 reset, 0x3E tester present, generic
class TestResetTesterPresentGeneric:
    @pytest.mark.parametrize("req, resp, kind", [("11 01", "51 01", 1), ("11 03", "51 03", 3), ("11 81", None, 1)])
    def test_tc_uds_040_ecu_reset(self, ctx, req, resp, kind):
        """REQ-UDS-040: Hard/soft reset acknowledged, then requested from the node (suppress bit honoured)."""
        assert ctx.rq(req) == resp
        assert ctx.server.reset_requested == kind

    @pytest.mark.parametrize("req, nrc, open_", [("11 02", "12", True), ("11", "13", True), ("11 01", "22", False)],
                             ids=["key_off_on_unsupported", "too_short", "contactors_closed"])
    def test_tc_uds_041_ecu_reset_negative(self, ctx, req, nrc, open_):
        """REQ-UDS-041: Unsupported reset type, wrong length and closed contactors are refused."""
        ctx.contactors_open = open_
        assert ctx.rq(req) == f"7F 11 {nrc}"
        assert ctx.server.reset_requested is None

    @pytest.mark.parametrize("req, resp", [("3E 00", "7E 00"), ("3E 80", None), ("3E 01", "7F 3E 12"), ("3E", "7F 3E 13")])
    def test_tc_uds_050_tester_present(self, ctx, req, resp):
        """REQ-UDS-050: TesterPresent positive, suppressed and negative cases."""
        assert ctx.rq(req) == resp

    def test_tc_uds_060_unsupported_service(self, ctx):
        """REQ-UDS-060: Unsupported service -> NRC 0x11."""
        assert ctx.rq("85 01") == "7F 85 11"

    def test_tc_uds_061_session_check_before_length_check(self, ctx):
        """REQ-UDS-061: 0x7F (service not in session) is reported before message-length errors."""
        assert ctx.rq("2E") == "7F 2E 7F"

    @pytest.mark.parametrize("req, resp", [
        pytest.param("85 01", None, id="0x11_suppressed"),
        pytest.param("22 99 99", None, id="0x31_suppressed"),
        pytest.param("2E 02 03 6E", None, id="0x7F_suppressed"),
        pytest.param("3E 01", None, id="0x12_suppressed"),
        pytest.param("10 03 00", "7F 10 13", id="0x13_NOT_suppressed"),
        pytest.param("3E 00", "7E 00", id="positive_still_sent"),
    ])
    def test_tc_uds_062_functional_nrc_suppression(self, ctx, req, resp):
        """REQ-UDS-062: Functional requests: NRC 11/12/31/7E/7F are suppressed, others are not."""
        assert ctx.rq(req, functional=True) == resp
