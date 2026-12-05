"""Phase 2 demo: DBC-driven encode/decode, Intel vs Motorola, range checks.

Run:  python examples/phase2_dbc_demo.py
"""
import can

from bms_sim.dbc import DbcCodec, InvalidFrameError, SignalRangeError

codec = DbcCodec()


def show(title: str, frame: can.Message) -> None:
    print(f"\n== {title}")
    print(f"   ID=0x{frame.arbitration_id:03X}  DATA={frame.data.hex(' ').upper()}")
    for name, value in codec.decode(frame).items():
        sig = codec.message(frame.arbitration_id).get_signal_by_name(name)
        print(f"   {name:<22} = {value} {sig.unit or ''}")


# 1. Physical -> bytes -> physical (the same values as Phase 1, now DBC-driven)
status = codec.encode("BMS_Status", {
    "BMS_SOC": 85.0, "BMS_PackVoltage": 400.0, "BMS_PackCurrent": -12.5,
    "BMS_MaxCellTemp": 25, "BMS_State": "Drive", "BMS_ContactorState": "Closed",
    "BMS_AliveCounter": 3,
})
show("BMS_Status (Intel / little-endian)", status)

# 2. Motorola (big-endian) signals: compare the byte order with BMS_Status
cells = codec.encode("BMS_CellStats", {
    "BMS_MaxCellVoltage": 4.170, "BMS_MinCellVoltage": 4.120,
    "BMS_MaxCellVoltageId": 17, "BMS_MinCellVoltageId": 82, "BMS_BalancingActive": 1,
})
show("BMS_CellStats (Motorola / big-endian)", cells)

# 3. Decoding a raw frame captured from a bus trace
raw = can.Message(arbitration_id=0x3C0, is_extended_id=False,
                  data=bytes.fromhex("3CE00DDC05510400"))
show("Raw trace frame 3C0#3CE00DDC05510400", raw)

# 4. Sender-side protection: -4000 A is rejected before it ever reaches the bus
print("\n== Encode PackCurrent = -4000 A")
try:
    codec.encode("BMS_Status", {
        "BMS_SOC": 85.0, "BMS_PackVoltage": 400.0, "BMS_PackCurrent": -4000,
        "BMS_MaxCellTemp": 25, "BMS_State": 2, "BMS_ContactorState": 2, "BMS_AliveCounter": 0})
except SignalRangeError as e:
    print(f"   REJECTED: {e}")

# 5. Receiver-side plausibility: a valid CAN frame carrying an implausible value
#    PackCurrent raw 0x8000 = -32768 -> -3276.8 A (outside [-500, 500])
implausible = can.Message(arbitration_id=0x3C0, is_extended_id=False,
                          data=bytes.fromhex("AAA00F0080412000"))
print(f"\n== Plausibility check on 3C0#{implausible.data.hex().upper()}")
print(f"   out of range: {codec.out_of_range(implausible)}")

# 6. Invalid frames
for bad in (can.Message(arbitration_id=0x3C0, is_extended_id=False, data=[0xAA, 0xA0]),
            can.Message(arbitration_id=0x555, is_extended_id=False, data=[0] * 8)):
    try:
        codec.decode(bad)
    except InvalidFrameError as e:
        print(f"\n== INVALID FRAME: {e}")
