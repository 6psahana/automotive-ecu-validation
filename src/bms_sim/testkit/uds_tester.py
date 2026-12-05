"""Diagnostic tester for tests and demos: udsoncan client + raw access, over ISO-TP on 0x7E0/0x7E8.

The udsoncan DID codecs are generated from config/bms_parameters.yaml, the same table the ECU
uses. In a real project both sides would be generated from the ODX/CDD file.

  with UdsTester(cfg) as t:
      t.client.change_session(3)
      t.client.unlock_security_access(1)
      t.client.write_data_by_identifier(0x0203, 55.0)
      t.raw("22 F1 90")          -> bytes of the response (or None on timeout)
"""
from __future__ import annotations

import time

import can
import isotp
import udsoncan
from udsoncan.client import Client
from udsoncan.connections import PythonIsoTpConnection

from bms_sim.can_layer import CanConfig, create_bus
from bms_sim.ecu.parameters import ParamDef, load_param_defs
from bms_sim.uds.did_codec import decode_did, encode_did
from bms_sim.uds.security import compute_key


class ParamDidCodec(udsoncan.DidCodec):
    def __init__(self, d: ParamDef):
        self.d = d

    def encode(self, value) -> bytes:
        return encode_did(self.d, value)

    def decode(self, payload: bytes):
        return decode_did(self.d, payload)

    def __len__(self) -> int:
        return self.d.length


def _security_algo(level: int, seed: bytes, params=None) -> bytes:
    return compute_key(seed, level)


def client_config(defs: list[ParamDef] | None = None) -> dict:
    cfg = dict(udsoncan.configs.default_client_config)
    cfg["data_identifiers"] = {d.did: ParamDidCodec(d) for d in (defs or load_param_defs())}
    cfg["security_algo"] = _security_algo
    cfg["p2_timeout"] = 1.0
    cfg["request_timeout"] = 3.0
    return cfg


class UdsTester:
    def __init__(self, can_config: CanConfig | None = None, tx_id: int = 0x7E0, rx_id: int = 0x7E8):
        self.bus = create_bus(can_config)
        self.stack = isotp.CanStack(self.bus, address=isotp.Address(isotp.AddressingMode.Normal_11bits,
                                                                    txid=tx_id, rxid=rx_id),
                                    params={"tx_padding": 0xCC, "blocksize": 8, "stmin": 0})
        self.conn = PythonIsoTpConnection(self.stack)
        self.client = Client(self.conn, config=client_config())

    def __enter__(self) -> "UdsTester":
        self.client.open()
        return self

    def __exit__(self, *exc) -> None:
        self.client.close()
        self.bus.shutdown()

    def raw(self, request: str | bytes, timeout: float = 1.0) -> bytes | None:
        """Send any bytes (also malformed ones a normal client refuses to build) and wait for the answer."""
        payload = bytes.fromhex(request.replace(" ", "")) if isinstance(request, str) else request
        self.conn.empty_rxqueue()
        self.conn.send(payload)
        return self.conn.wait_frame(timeout=timeout, exception=False)

    def raw_timed(self, request: str | bytes, timeout: float = 1.0) -> tuple[bytes | None, float]:
        start = time.perf_counter()
        resp = self.raw(request, timeout)
        return resp, time.perf_counter() - start

    def functional(self, request: str, wait: float = 0.3) -> bytes | None:
        """Single-frame request to the functional address 0x7DF; returns a response if any arrives."""
        payload = bytes.fromhex(request.replace(" ", ""))
        self.conn.empty_rxqueue()
        frame = bytes([len(payload)]) + payload
        self.bus.send(can.Message(arbitration_id=0x7DF, is_extended_id=False, data=frame.ljust(8, b"\xCC")))
        return self.conn.wait_frame(timeout=wait, exception=False)
