"""Phase 2 tests: DBC signal encoding/decoding.

Techniques: known-answer tests, boundary values, equivalence classes, negative tests.
"""
import can
import pytest

from bms_sim.dbc import DbcCodec, InvalidFrameError, SignalRangeError

BASE_STATUS = {
    "BMS_SOC": 85.0, "BMS_PackVoltage": 400.0, "BMS_PackCurrent": -12.5,
    "BMS_MaxCellTemp": 25, "BMS_State": "Drive", "BMS_ContactorState": "Closed",
    "BMS_AliveCounter": 3,
}


@pytest.fixture(scope="module")
def codec():
    return DbcCodec()


def frame(can_id: int, hex_data: str) -> can.Message:
    return can.Message(arbitration_id=can_id, is_extended_id=False, data=bytes.fromhex(hex_data))


def test_tc_dbc_001_database_structure(codec):
    """REQ-DBC-001: DBC defines the expected messages, IDs, DLC and cycle times."""
    expected = {"VCU_Command": (0x100, 8, 50), "BMS_Status": (0x3C0, 8, 100), "BMS_CellStats": (0x3C1, 8, 100)}
    for name, (can_id, dlc, cycle) in expected.items():
        msg = codec.message(name)
        assert (msg.frame_id, msg.length, msg.cycle_time) == (can_id, dlc, cycle), name


def test_tc_dbc_002_known_answer_encode(codec):
    """REQ-DBC-002: BMS_Status encodes to the reference byte pattern (Intel)."""
    assert codec.encode("BMS_Status", BASE_STATUS).data.hex().upper() == "AAA00F83FF412230"


def test_tc_dbc_003_known_answer_decode_motorola(codec):
    """REQ-DBC-003: Big-endian cell voltages decode correctly."""
    values = codec.decode(frame(0x3C1, "104A1018115201 00".replace(" ", "")))
    assert values["BMS_MaxCellVoltage"] == pytest.approx(4.170)
    assert values["BMS_MinCellVoltage"] == pytest.approx(4.120)
    assert values["BMS_MaxCellVoltageId"] == 17
    assert values["BMS_MinCellVoltageId"] == 82
    assert values["BMS_BalancingActive"] == 1


@pytest.mark.parametrize("current_a, expected_bytes", [
    pytest.param(-500.0, "78EC", id="min_boundary"),
    pytest.param(-12.5, "83FF", id="charge"),
    pytest.param(0.0, "0000", id="zero"),
    pytest.param(150.0, "DC05", id="discharge"),
    pytest.param(500.0, "8813", id="max_boundary"),
])
def test_tc_dbc_004_signed_current_encoding(codec, current_a, expected_bytes):
    """REQ-DBC-004: PackCurrent is signed 16 bit, 0.1 A/bit, bytes 3-4 little-endian."""
    data = codec.encode("BMS_Status", {**BASE_STATUS, "BMS_PackCurrent": current_a}).data
    assert data[3:5].hex().upper() == expected_bytes


@pytest.mark.parametrize("signal, value", [
    pytest.param("BMS_SOC", 100.5, id="soc_above_max"),
    pytest.param("BMS_SOC", -0.5, id="soc_below_min"),
    pytest.param("BMS_PackCurrent", 500.1, id="current_above_max"),
    pytest.param("BMS_PackCurrent", -4000, id="current_impossible"),
    pytest.param("BMS_MaxCellTemp", -41, id="temp_below_min"),
    pytest.param("BMS_MaxCellTemp", 126, id="temp_above_max"),
])
def test_tc_dbc_005_encode_rejects_out_of_range(codec, signal, value):
    """REQ-DBC-005: Values outside DBC [min|max] must not be transmitted."""
    with pytest.raises(SignalRangeError):
        codec.encode("BMS_Status", {**BASE_STATUS, signal: value})


@pytest.mark.parametrize("phys", [-40, 0, 25, 125])
def test_tc_dbc_006_offset_roundtrip(codec, phys):
    """REQ-DBC-006: Temperature with offset -40 survives encode/decode unchanged."""
    f = codec.encode("BMS_Status", {**BASE_STATUS, "BMS_MaxCellTemp": phys})
    assert f.data[5] == phys + 40
    assert codec.decode(f)["BMS_MaxCellTemp"] == phys


def test_tc_dbc_007_value_tables(codec):
    """REQ-DBC-007: Enumerated signals decode to their DBC text values."""
    values = codec.decode(codec.encode("BMS_Status", {**BASE_STATUS, "BMS_State": "Fault"}))
    assert str(values["BMS_State"]) == "Fault"
    assert str(values["BMS_ContactorState"]) == "Closed"


def test_tc_dbc_008_plausibility_detects_implausible_value(codec):
    """REQ-DBC-008: Receiver flags a valid frame whose value violates DBC range."""
    assert codec.out_of_range(frame(0x3C0, "AAA00F0080412000")) == {"BMS_PackCurrent": -3276.8}
    assert codec.out_of_range(frame(0x3C0, "AAA00F83FF412230")) == {}


@pytest.mark.parametrize("bad_frame, reason", [
    pytest.param(frame(0x3C0, "AAA0"), "DLC", id="short_dlc"),
    pytest.param(frame(0x555, "00" * 8), "Unknown", id="unknown_id"),
])
def test_tc_dbc_009_invalid_frames_rejected(codec, bad_frame, reason):
    """REQ-DBC-009: Frames with unknown ID or wrong DLC raise InvalidFrameError."""
    with pytest.raises(InvalidFrameError, match=reason):
        codec.decode(bad_frame)
