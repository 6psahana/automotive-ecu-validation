"""Phase 4 demo: BMS node + VCU rest-bus + observer on one virtual CAN bus, in real time.

Run:  python examples/phase4_can_network.py
"""
import logging
import time
from itertools import pairwise

from bms_sim.ecu import BmsNode, ModeRequest
from bms_sim.restbus import VcuSimulator
from bms_sim.testkit import CanObserver

logging.basicConfig(level=logging.ERROR, format="           %(levelname)s %(name)s: %(message)s")


def status(obs: CanObserver) -> str:
    s = obs.latest("BMS_Status") or {}
    return (f"State={s.get('BMS_State')}  Contactor={s.get('BMS_ContactorState')}  "
            f"I={s.get('BMS_PackCurrent')} A  SOC={s.get('BMS_SOC')} %  Alive={s.get('BMS_AliveCounter')}")


def step(title: str, seconds: float, obs: CanObserver) -> None:
    time.sleep(seconds)
    print(f"[{title:<34}] {status(obs)}")


with CanObserver() as obs, BmsNode() as bms, VcuSimulator() as vcu:
    t0 = time.time()
    time.sleep(0.35)
    print("=== Trace: first 350 ms (like a CANoe Trace window) ===")
    for f in obs.frames()[:10]:
        print(f.trace_line())

    print("\n=== Scenario ===")
    step("power-up, VCU sends OFF", 0.2, obs)
    vcu.request(ModeRequest.DRIVE, close=True)
    bms.set_load(150.0)
    step("VCU: DRIVE + close contactors", 0.6, obs)

    vcu.transmitting = False
    t_loss = time.time()
    step("VCU silent for 300 ms", 0.3, obs)
    fault = obs.wait_for("BMS_Status", lambda s: s["BMS_State"] == "Fault", timeout=1.0, since=t_loss)
    last_vcu = obs.frames("VCU_Command", since=t0)[-1]
    print(f"[{'VCU lost -> FAULT on bus':<34}] {(fault.timestamp - last_vcu.timestamp) * 1000:.0f} ms after last "
          f"VCU frame (expected 500..610 ms = timeout + task 10 ms + TX cycle 100 ms)")

    vcu.transmitting = True
    step("VCU back, still requesting DRIVE", 0.5, obs)
    vcu.request(ModeRequest.OFF, close=False)
    step("VCU sends OFF (key cycle)", 0.3, obs)

    vcu.freeze_counter = True
    step("VCU alive counter frozen for 700 ms", 0.7, obs)
    vcu.freeze_counter = False

    print(f"\nBMS RX stats: {bms.stats}")
    sts = obs.frames("BMS_Status", since=t0)
    gaps = [b.timestamp - a.timestamp for a, b in pairwise(sts)]
    print(f"BMS_Status: {len(sts)} frames, cycle mean {sum(gaps) / len(gaps) * 1000:.1f} ms "
          f"(min {min(gaps) * 1000:.1f}, max {max(gaps) * 1000:.1f})")
