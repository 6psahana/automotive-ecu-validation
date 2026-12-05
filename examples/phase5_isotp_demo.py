"""Phase 5 demo: ISO-TP segmentation, flow control and errors.

Part 1: simulated wire, the 20-byte VIN response (FF / FC / CF) and a block-size example
Part 2: error case, wrong sequence number
Part 3: real virtual bus, can-isotp library tester <-> BMS node (echo handler), raw trace

Run:  python examples/phase5_isotp_demo.py
"""
import time

import isotp

from bms_sim.can_layer import create_bus
from bms_sim.ecu import BmsNode
from bms_sim.testkit import CanObserver
from bms_sim.transport import IsoTpEndpoint, IsoTpParams

PCI = {0: "SF", 1: "FF", 2: "CF", 3: "FC"}


def show(trace):
    for direction, t, f in trace:
        print(f"   {t * 1000:6.1f} ms  {direction}  {PCI.get(f[0] >> 4, '??')}  {f.hex(' ').upper()}")


def wire(sender, receiver, payload, dt=0.001):
    now, trace = 0.0, []
    sender.send(payload, now)
    while now < 5:
        for f in sender.poll(now):
            trace.append(("ECU>Tester", now, f))
            receiver.on_frame(f, now)
        for f in receiver.poll(now):
            trace.append(("Tester>ECU", now, f))
            sender.on_frame(f, now)
        if (receiver.received or receiver.errors) and not sender.tx_busy:
            break
        now += dt
    return trace


print("=== 1a. VIN response 62 F1 90 + 17 chars = 20 bytes (receiver BS=8, STmin=0) ===")
show(wire(IsoTpEndpoint(), IsoTpEndpoint(), bytes.fromhex("62F190") + b"WBMSSIM0000000001"))

print("\n=== 1b. 40 bytes, receiver asks BS=2, STmin=10 ms ===")
show(wire(IsoTpEndpoint(), IsoTpEndpoint(IsoTpParams(block_size=2, st_min_ms=10)), bytes(range(40))))

print("\n=== 2. Wrong sequence number injected ===")
rx = IsoTpEndpoint()
for frame in ("10 14 62 F1 90 57 42 4D", "22 30 30 30 30 30 30 31"):
    rx.on_frame(bytes.fromhex(frame.replace(" ", "")), 0)
    print(f"   Tester>ECU  {frame}")
print(f"   -> receiver errors: {[e.name for e in rx.errors]}, messages delivered: {len(rx.received)}")

print("\n=== 3. Real bus: can-isotp library (tester) <-> BmsNode (echo handler) ===")
with CanObserver() as obs, BmsNode(diag_handler=lambda req, func: b"\xEE" + req):
    bus = create_bus()
    stack = isotp.CanStack(bus, address=isotp.Address(isotp.AddressingMode.Normal_11bits, txid=0x7E0, rxid=0x7E8),
                           params={"tx_padding": 0xCC, "blocksize": 2})
    stack.start()
    t = time.time()
    stack.send(bytes(range(0x10, 0x10 + 16)))
    print(f"   response: {stack.recv(block=True, timeout=3).hex(' ').upper()}")
    for f in obs.frames(since=t):
        if f.can_id in (0x7E0, 0x7E8):
            print(f"   {(f.timestamp - t) * 1000:6.1f} ms  {f.can_id:03X}  {PCI.get(f.data[0] >> 4)}  {f.data.hex(' ').upper()}")
    stack.stop()
    bus.shutdown()
