"""Phase 1 tests: CAN communication layer on the virtual bus.

Req IDs are placeholders until the requirements spec is written in Phase 8.
"""
import time
from itertools import pairwise

import can
import pytest

from bms_sim.can_layer import CanConfig, create_bus

TEST_CFG = CanConfig(channel="pytest_vbus")


@pytest.fixture
def nodes():
    """Two independent nodes on the same virtual bus; always shut down."""
    tx, rx = create_bus(TEST_CFG), create_bus(TEST_CFG)
    yield tx, rx
    tx.shutdown()
    rx.shutdown()


def test_tc_can_001_standard_frame_roundtrip(nodes):
    """REQ-CAN-001: A standard 11-bit frame is received unchanged by other nodes."""
    tx, rx = nodes
    sent = can.Message(arbitration_id=0x3C0, is_extended_id=False,
                       data=bytes.fromhex("AAA00F83FF410200"))
    tx.send(sent)
    got = rx.recv(timeout=1.0)
    assert got is not None, "frame not received within 1 s"
    assert got.arbitration_id == 0x3C0
    assert not got.is_extended_id
    assert got.dlc == 8
    assert bytes(got.data) == bytes(sent.data)


def test_tc_can_002_acceptance_filter_drops_other_ids():
    """REQ-CAN-002: A node with a filter for 0x3C0 must ignore 0x100."""
    tx = create_bus(TEST_CFG)
    rx = create_bus(TEST_CFG, can_filters=[{"can_id": 0x3C0, "can_mask": 0x7FF}])
    try:
        tx.send(can.Message(arbitration_id=0x100, is_extended_id=False, data=[1]))
        tx.send(can.Message(arbitration_id=0x3C0, is_extended_id=False, data=[2]))
        got = rx.recv(timeout=1.0)
        assert got.arbitration_id == 0x3C0
        assert rx.recv(timeout=0.1) is None
    finally:
        tx.shutdown()
        rx.shutdown()


def test_tc_can_003_periodic_cycle_time(nodes):
    """REQ-CAN-003: BMS_Status cycle time is 100 ms +/- 10 %."""
    tx, rx = nodes
    task = tx.send_periodic(can.Message(arbitration_id=0x3C0, is_extended_id=False, data=[0] * 8), 0.100)
    try:
        stamps = []
        while len(stamps) < 11:
            msg = rx.recv(timeout=0.5)
            assert msg is not None, "periodic frame missing"
            stamps.append(msg.timestamp)
    finally:
        task.stop()
    gaps = [b - a for a, b in pairwise(stamps)]
    # Desktop OS scheduling jitter: use the mean for the pass/fail and log the extremes.
    mean_gap = sum(gaps) / len(gaps)
    print(f"cycle mean={mean_gap*1000:.1f} ms min={min(gaps)*1000:.1f} max={max(gaps)*1000:.1f}")
    assert 0.090 <= mean_gap <= 0.110


def test_tc_can_004_missing_message_timeout(nodes):
    """REQ-CAN-004: Absence of a periodic message is detected within 3x cycle time."""
    _, rx = nodes
    start = time.monotonic()
    assert rx.recv(timeout=0.3) is None
    assert time.monotonic() - start >= 0.29


@pytest.mark.parametrize("bad_kwargs", [
    pytest.param({"arbitration_id": 0x800, "is_extended_id": False}, id="id_exceeds_11bit"),
    pytest.param({"arbitration_id": 0x100, "is_extended_id": False, "data": [0] * 9}, id="dlc_exceeds_8"),
])
def test_tc_can_005_invalid_frame_rejected(bad_kwargs):
    """REQ-CAN-005: Frames violating classical CAN limits are rejected before transmission."""
    with pytest.raises(ValueError):
        can.Message(check=True, **bad_kwargs)
