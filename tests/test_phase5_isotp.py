"""Phase 5 tests: ISO-TP transport layer.

Part A: unit tests of the sans-IO endpoint on simulated time (fast, deterministic).
Part B: interoperability against an independent implementation (can-isotp library) through
        the real BMS node on the virtual bus.
"""
import time
import uuid
from itertools import pairwise

import isotp
import pytest

from bms_sim.can_layer import CanConfig, create_bus
from bms_sim.ecu import BatteryPack, BmsApplication, BmsNode, ParameterStore
from bms_sim.ecu.bms_node import service_not_supported
from bms_sim.testkit import CanObserver
from bms_sim.transport import IsoTpEndpoint, IsoTpParams, NResult
from bms_sim.transport.iso_tp import decode_st_min

VIN_RESPONSE = bytes([0x62, 0xF1, 0x90]) + b"WBMSSIM0000000001"     # 20 bytes: UDS 0x22 F190 response


def exchange(sender: IsoTpEndpoint, receiver: IsoTpEndpoint, payload: bytes,
             dt: float = 0.001, max_t: float = 30.0):
    """Connect two endpoints with a simulated wire. Returns the frame transcript."""
    now, trace = 0.0, []
    sender.send(payload, now)
    while now < max_t:
        for f in sender.poll(now):
            trace.append(("S>R", round(now, 4), f))
            receiver.on_frame(f, now)
        for f in receiver.poll(now):
            trace.append(("R>S", round(now, 4), f))
            sender.on_frame(f, now)
        if receiver.received and not sender.tx_busy:
            break
        now += dt
    return trace


def h(hex_str: str) -> bytes:
    return bytes.fromhex(hex_str.replace(" ", ""))


# ======================================================================= A. unit tests
class TestFrameFormat:
    def test_tc_tp_001_single_frame_encoding(self):
        """REQ-TP-001: <= 7 bytes go as one Single Frame: PCI 0x0L, padded to 8 bytes with 0xCC."""
        ep = IsoTpEndpoint()
        ep.send(h("22 F1 90"), 0)
        assert ep.poll(0) == [h("03 22 F1 90 CC CC CC CC")]

    def test_tc_tp_002_seven_bytes_is_still_single_frame(self):
        """REQ-TP-001 boundary: 7 bytes = SF, 8 bytes = First Frame."""
        ep = IsoTpEndpoint()
        ep.send(bytes(range(7)), 0)
        assert ep.poll(0)[0][0] == 0x07
        ep2 = IsoTpEndpoint()
        ep2.send(bytes(range(8)), 0)
        assert ep2.poll(0)[0][:2] == h("10 08")

    def test_tc_tp_003_multi_frame_known_answer(self):
        """REQ-TP-002: 20-byte VIN response = FF + FC + 2 CF with the reference bytes."""
        trace = exchange(IsoTpEndpoint(), IsoTpEndpoint(), VIN_RESPONSE)
        frames = [(d, f.hex(" ").upper()) for d, _, f in trace]
        assert frames == [
            ("S>R", "10 14 62 F1 90 57 42 4D"),   # FF: length 0x014 = 20, first 6 data bytes
            ("R>S", "30 08 00 CC CC CC CC CC"),   # FC: CTS, BS=8, STmin=0
            ("S>R", "21 53 53 49 4D 30 30 30"),   # CF SN=1: 7 bytes
            ("S>R", "22 30 30 30 30 30 30 31"),   # CF SN=2: last 7 bytes
        ]

    @pytest.mark.parametrize("raw, seconds", [(0x00, 0.0), (0x14, 0.020), (0x7F, 0.127),
                                              (0xF1, 0.0001), (0xF9, 0.0009), (0x80, 0.127), (0xFA, 0.127)])
    def test_tc_tp_004_st_min_decoding(self, raw, seconds):
        """REQ-TP-003: STmin 0x00-0x7F = ms, 0xF1-0xF9 = 100-900 us, reserved -> 127 ms."""
        assert decode_st_min(raw) == pytest.approx(seconds)


class TestSegmentation:
    @pytest.mark.parametrize("size", [1, 7, 8, 13, 20, 62, 111, 112, 500, 4095])
    @pytest.mark.parametrize("bs", [0, 1, 8])
    def test_tc_tp_010_roundtrip_sizes_and_block_sizes(self, size, bs):
        """REQ-TP-010: Any length 1..4095 arrives intact for any block size (incl. SN wrap 15->0)."""
        payload = bytes(i % 251 for i in range(size))
        rx = IsoTpEndpoint(IsoTpParams(block_size=bs))
        exchange(IsoTpEndpoint(), rx, payload)
        assert list(rx.received) == [payload]

    @pytest.mark.parametrize("size, bs", [(20, 8), (62, 2), (62, 0), (500, 4)])
    def test_tc_tp_011_flow_control_count(self, size, bs):
        """REQ-TP-011: Receiver sends one FC after the FF and one after every BS consecutive frames."""
        trace = exchange(IsoTpEndpoint(), IsoTpEndpoint(IsoTpParams(block_size=bs)), bytes(size))
        n_cf = sum(1 for d, _, f in trace if d == "S>R" and f[0] >> 4 == 2)
        n_fc = sum(1 for d, _, f in trace if d == "R>S")
        assert n_cf == -(-(size - 6) // 7)
        assert n_fc == 1 + ((n_cf - 1) // bs if bs else 0)

    def test_tc_tp_012_sender_respects_st_min(self):
        """REQ-TP-012: Sender leaves at least STmin (20 ms) between consecutive frames."""
        trace = exchange(IsoTpEndpoint(), IsoTpEndpoint(IsoTpParams(st_min_ms=20)), bytes(62))
        cf_times = [t for d, t, f in trace if d == "S>R" and f[0] >> 4 == 2]
        assert len(cf_times) == 8
        assert min(b - a for a, b in pairwise(cf_times)) >= 0.020 - 1e-9


class TestErrorHandling:
    def test_tc_tp_020_timeout_bs_no_flow_control(self):
        """REQ-TP-020: Sender aborts with N_TIMEOUT_BS when no FC arrives within N_Bs (1 s)."""
        tx = IsoTpEndpoint()
        tx.send(bytes(20), 0.0)
        tx.poll(0.0)
        tx.poll(0.99)
        assert tx.tx_busy and not tx.errors                     # boundary: still waiting at 990 ms
        tx.poll(1.01)
        assert tx.errors == [NResult.N_TIMEOUT_BS] and not tx.tx_busy

    def test_tc_tp_021_timeout_cr_missing_consecutive_frame(self):
        """REQ-TP-021: Receiver aborts with N_TIMEOUT_CR when the next CF does not arrive in N_Cr."""
        rx = IsoTpEndpoint()
        rx.on_frame(h("10 14 62 F1 90 57 42 4D"), 0.0)
        assert rx.poll(0.0) == [h("30 08 00 CC CC CC CC CC")]
        rx.on_frame(h("21 53 53 49 4D 30 30 30"), 0.1)
        rx.poll(1.05)
        assert not rx.errors                                      # deadline restarts with each CF
        rx.poll(1.11)
        assert rx.errors == [NResult.N_TIMEOUT_CR] and not rx.received

    def test_tc_tp_022_wrong_sequence_number(self):
        """REQ-TP-022: CF with unexpected SN aborts reception with N_WRONG_SN."""
        rx = IsoTpEndpoint()
        rx.on_frame(h("10 14 62 F1 90 57 42 4D"), 0)
        rx.on_frame(h("22 30 30 30 30 30 30 31"), 0)            # SN 2, expected 1
        assert rx.errors == [NResult.N_WRONG_SN] and not rx.received

    def test_tc_tp_023_receiver_overflow(self):
        """REQ-TP-023: FF longer than the receive buffer -> FC Overflow (0x32), sender aborts."""
        tx, rx = IsoTpEndpoint(), IsoTpEndpoint(IsoTpParams(max_rx_len=100))
        trace = exchange(tx, rx, bytes(200), max_t=0.01)
        assert ("R>S", 0.0, h("32 00 00 CC CC CC CC CC")) in trace
        assert rx.errors == [NResult.N_BUFFER_OVERFLOW]
        assert tx.errors == [NResult.N_BUFFER_OVERFLOW] and not tx.tx_busy

    def test_tc_tp_024_invalid_flow_status(self):
        """REQ-TP-024: FC with reserved flow status (5) aborts with N_INVALID_FS."""
        tx = IsoTpEndpoint()
        tx.send(bytes(20), 0)
        tx.poll(0)
        tx.on_frame(h("35 00 00"), 0)
        assert tx.errors == [NResult.N_INVALID_FS]

    def test_tc_tp_025_flow_control_wait(self):
        """REQ-TP-025: FC.WAIT restarts N_Bs; more than max_wft WAITs aborts with N_WFT_OVRN."""
        tx = IsoTpEndpoint(IsoTpParams(max_wft=5))
        tx.send(bytes(20), 0)
        tx.poll(0)
        for i in range(1, 6):                                     # 5 WAITs, each 0.9 s apart
            tx.on_frame(h("31 00 00"), i * 0.9)
            tx.poll(i * 0.9 + 0.5)
        assert not tx.errors and tx.tx_busy                       # WAIT kept the transfer alive
        tx.on_frame(h("31 00 00"), 5.0)                           # 6th WAIT
        assert tx.errors == [NResult.N_WFT_OVRN]

    def test_tc_tp_026_unexpected_pdu_interrupts_reception(self):
        """REQ-TP-026: A new SF during multi-frame reception aborts the old one (N_UNEXP_PDU), keeps the new."""
        rx = IsoTpEndpoint()
        rx.on_frame(h("10 14 62 F1 90 57 42 4D"), 0)
        rx.on_frame(h("02 3E 00"), 0)
        assert rx.errors == [NResult.N_UNEXP_PDU]
        assert list(rx.received) == [h("3E 00")]

    @pytest.mark.parametrize("frame", [
        pytest.param("00 11 22", id="sf_length_0"),
        pytest.param("08 01 02 03 04 05 06 07", id="sf_length_8_classic_can"),
        pytest.param("03 22 F1", id="sf_shorter_than_length"),
        pytest.param("21 00 00 00 00 00 00 00", id="cf_without_ff"),
        pytest.param("10 05 01 02 03 04 05 CC", id="ff_length_below_8"),
        pytest.param("30 08 00", id="fc_while_not_sending"),
        pytest.param("40 01 02 03", id="reserved_pci_4"),
    ])
    def test_tc_tp_027_invalid_frames_ignored(self, frame):
        """REQ-TP-027: Malformed or unexpected frames are ignored: no message, no response, no crash."""
        ep = IsoTpEndpoint()
        ep.on_frame(h(frame), 0)
        assert not ep.received and ep.poll(0) == [] and not ep.tx_busy


# ======================================================================= B. interop through the BMS node
def echo_handler(request: bytes, functional: bool) -> bytes | None:
    return None if functional else b"\xEE" + request    # test double: proves both directions work


@pytest.fixture
def diag_net(tmp_path):
    cfg = CanConfig(channel=f"t_{uuid.uuid4().hex[:8]}")
    app = BmsApplication(ParameterStore(nvm_path=tmp_path / "nvm.json"), BatteryPack())
    obs = CanObserver(cfg).start()
    bms = BmsNode(cfg, app, diag_handler=echo_handler).start()
    tester_bus = create_bus(cfg)
    stack = isotp.CanStack(tester_bus, address=isotp.Address(isotp.AddressingMode.Normal_11bits, txid=0x7E0, rxid=0x7E8),
                           params={"tx_padding": 0x55, "blocksize": 4, "stmin": 2, "rx_flowcontrol_timeout": 2000,
                                   "rx_consecutive_frame_timeout": 2000})
    stack.start()
    yield obs, bms, stack
    stack.stop()
    tester_bus.shutdown()
    bms.stop()
    obs.stop()


@pytest.mark.parametrize("size", [3, 7, 8, 20, 300, 1000])
def test_tc_tp_030_interop_with_reference_library(diag_net, size):
    """REQ-TP-030: Our ISO-TP interoperates with an independent implementation in both directions."""
    _, _, stack = diag_net
    request = bytes((i * 7) % 256 for i in range(size))
    stack.send(request)
    response = stack.recv(block=True, timeout=5.0)
    assert response == b"\xEE" + request


def test_tc_tp_031_default_handler_nrc_service_not_supported(tmp_path):
    """REQ-TP-031: Without a UDS server, the ECU answers every physical request with 7F <SID> 11."""
    cfg = CanConfig(channel=f"t_{uuid.uuid4().hex[:8]}")
    with CanObserver(cfg) as obs, BmsNode(cfg, BmsApplication(ParameterStore(), BatteryPack()),
                                          diag_handler=service_not_supported):
        bus = create_bus(cfg)
        try:
            import can
            t = time.time()
            bus.send(can.Message(arbitration_id=0x7E0, is_extended_id=False, data=h("02 10 03 CC CC CC CC CC")))
            time.sleep(0.2)
            resp = [f for f in obs.frames(since=t) if f.can_id == 0x7E8]
            assert [f.data for f in resp] == [h("03 7F 10 11 CC CC CC CC")]
            # functional request: no response at all
            t = time.time()
            bus.send(can.Message(arbitration_id=0x7DF, is_extended_id=False, data=h("02 10 03 CC CC CC CC CC")))
            time.sleep(0.2)
            assert not [f for f in obs.frames(since=t) if f.can_id == 0x7E8]
        finally:
            bus.shutdown()
