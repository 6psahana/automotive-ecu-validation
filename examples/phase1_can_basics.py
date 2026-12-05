"""Phase 1 demo: three nodes on one virtual CAN bus.

  VCU node     -> sends VCU_Command (0x100) every 50 ms
  BMS node     -> sends BMS_Status  (0x3C0) every 100 ms
  Tester node  -> filters for 0x3C0 only and decodes the bytes by hand

Signal decoding is done by hand here on purpose. In Phase 2 the DBC file + cantools
replaces this manual byte work.

Run:  python examples/phase1_can_basics.py
"""
import struct
import time

import can

from bms_sim.can_layer import create_bus

VCU_COMMAND_ID = 0x100   # lower ID = higher priority: VCU requests beat BMS status
BMS_STATUS_ID = 0x3C0


def encode_bms_status(soc_pct: float, pack_v: float, current_a: float, temp_c: int, state: int) -> bytes:
    """Manual encoding (little-endian / Intel byte order).

    Byte 0     SOC          raw = phys / 0.5            unsigned 8 bit
    Byte 1-2   PackVoltage  raw = phys / 0.1            unsigned 16 bit
    Byte 3-4   PackCurrent  raw = phys / 0.1            SIGNED   16 bit (+ discharge, - charge)
    Byte 5     MaxCellTemp  raw = phys + 40             unsigned 8 bit (offset -40)
    Byte 6     BmsState     0=Standby 1=Precharge 2=Drive 3=Charge 4=Fault
    Byte 7     reserved (alive counter later)
    """
    return struct.pack(
        "<BHhBBB",
        round(soc_pct / 0.5),
        round(pack_v / 0.1),
        round(current_a / 0.1),
        temp_c + 40,
        state,
        0,
    )


def decode_bms_status(data: bytes) -> dict:
    soc, volt, curr, temp, state, _ = struct.unpack("<BHhBBB", data)
    return {
        "SOC_%": soc * 0.5,
        "PackVoltage_V": round(volt * 0.1, 1),
        "PackCurrent_A": round(curr * 0.1, 1),
        "MaxCellTemp_C": temp - 40,
        "BmsState": state,
    }


def main() -> None:
    vcu = create_bus()
    bms = create_bus()
    # Acceptance filter: the tester only sees BMS_Status, VCU traffic is dropped.
    tester = create_bus(can_filters=[{"can_id": BMS_STATUS_ID, "can_mask": 0x7FF}])

    vcu_msg = can.Message(arbitration_id=VCU_COMMAND_ID, is_extended_id=False,
                          data=[0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])  # byte0: 2 = drive request
    bms_msg = can.Message(arbitration_id=BMS_STATUS_ID, is_extended_id=False,
                          data=encode_bms_status(85.0, 400.0, -12.5, 25, 2))

    print(f"BMS_Status payload: {bms_msg.data.hex(' ').upper()}")

    vcu_task = vcu.send_periodic(vcu_msg, period=0.050)
    bms_task = bms.send_periodic(bms_msg, period=0.100)

    try:
        start = time.monotonic()
        while time.monotonic() - start < 1.0:
            msg = tester.recv(timeout=0.5)          # timeout prevents blocking forever
            if msg is None:
                print("TIMEOUT: no BMS_Status within 500 ms")
                continue
            print(f"{msg.timestamp:.3f}  ID=0x{msg.arbitration_id:03X}  DLC={msg.dlc}  "
                  f"DATA={msg.data.hex(' ').upper()}  -> {decode_bms_status(msg.data)}")

        # Missing periodic message: stop the BMS and watch the tester detect it.
        print("\n--- Stopping BMS periodic task (simulating a lost node) ---")
        bms_task.stop()
        msg = tester.recv(timeout=0.3)
        print("Detected timeout: BMS_Status missing" if msg is None else f"Unexpected frame {msg}")
    finally:
        vcu_task.stop()
        for bus in (vcu, bms, tester):
            bus.shutdown()


if __name__ == "__main__":
    main()
