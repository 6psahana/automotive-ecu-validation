"""Phase 7 demo: fault injection -> detection -> reaction -> DTC -> freeze frame -> clear.

Run:  python examples/phase7_fault_demo.py
"""
import logging
import time

from bms_sim.ecu import BmsNode, Injection, ModeRequest
from bms_sim.ecu.fault_manager import load_dtc_defs
from bms_sim.restbus import VcuSimulator
from bms_sim.testkit import CanObserver, UdsTester

logging.basicConfig(level=logging.ERROR)
NAMES = {d.code: f"{d.display} {d.name}" for d in load_dtc_defs()}
BITS = ["TF", "TFTOC", "PDTC", "CDTC", "TNCSLC", "TFSLC", "TNCTOC", "WIR"]


def bits(status: int) -> str:
    return "|".join(b for i, b in enumerate(BITS) if status >> i & 1) or "-"


def show_dtcs(t: UdsTester, title: str) -> None:
    resp = t.raw("19 02 2F")       # TF | TFTOC | PDTC | CDTC | TFSLC
    print(f"  {title}:  19 02 2F -> {resp.hex(' ').upper()}")
    for i in range(3, len(resp), 4):
        code, st = int.from_bytes(resp[i:i + 3], "big"), resp[i + 3]
        print(f"      {NAMES[code]:<34} status 0x{st:02X} = {bits(st)}")


def status_line(obs: CanObserver) -> str:
    s = obs.latest("BMS_Status")
    return f"State={s['BMS_State']:<7} Contactor={s['BMS_ContactorState']:<6} I={s['BMS_PackCurrent']:6.1f} A"


with CanObserver() as obs, BmsNode() as bms, VcuSimulator() as vcu, UdsTester() as t:
    time.sleep(0.5)
    print("=== 1. Cell voltage sensor drift (+0.5 V on cell 17) while driving ===")
    vcu.request(ModeRequest.DRIVE, close=True)
    bms.set_load(100.0)
    obs.wait_for("BMS_Status", lambda s: s["BMS_State"] == "Drive", timeout=2)
    print(f"  before : {status_line(obs)}")
    t0 = time.time()
    bms.inject("cell:17", Injection.OFFSET, 0.50)
    f = obs.wait_for("BMS_Status", lambda s: s["BMS_State"] == "Fault", timeout=1, since=t0)
    print(f"  after  : {status_line(obs)}   (FAULT on CAN {(f.timestamp - t0) * 1000:.0f} ms after injection;"
          f" debounce 100 ms + task + TX cycle)")
    cs = obs.latest("BMS_CellStats")
    print(f"  CellStats: max cell #{cs['BMS_MaxCellVoltageId']} = {cs['BMS_MaxCellVoltage']} V")
    show_dtcs(t, "DTCs")
    snap = t.raw("19 04 1A 00 17 01")
    print(f"  freeze frame: 19 04 1A 00 17 01 -> {snap.hex(' ').upper()}")
    print("      (DID 0107 = 02 -> BMS was in DRIVE; DID 0102 = 03 E8 -> 100.0 A when it failed)")

    print("\n=== 2. Repair, clear DTCs, key cycle ===")
    bms.clear_injections()
    time.sleep(0.3)
    show_dtcs(t, "after repair (TF gone, history kept)")
    print(f"  14 FF FF FF -> {t.raw('14 FF FF FF').hex(' ').upper()}")
    show_dtcs(t, "after clear")
    print(f"  still latched: {status_line(obs)}")
    vcu.request(ModeRequest.OFF, close=False)
    time.sleep(0.3)
    print(f"  after key-off: {status_line(obs)}")

    print("\n=== 3. Temperature sensor open circuit (-60 degC) while driving at 400 A demand ===")
    vcu.request(ModeRequest.DRIVE, close=True)
    bms.set_load(400.0)
    obs.wait_for("BMS_Status", lambda s: s["BMS_PackCurrent"] == 300.0, timeout=2)
    print(f"  before : {status_line(obs)}  (limited by MaxDischargeCurrent = 300 A)")
    bms.inject("temperature", Injection.VALUE, -60.0)
    time.sleep(0.5)
    print(f"  after  : {status_line(obs)}  <- limp home: derated to 50 %, no stop")
    show_dtcs(t, "DTCs")
    bms.clear_injections()
    vcu.request(ModeRequest.OFF, close=False)
    time.sleep(0.4)

    print("\n=== 4. Current sensor offset (+20 A) with contactors open ===")
    t.raw("14 FF FF FF")
    bms.inject("current", Injection.OFFSET, 20.0)
    time.sleep(0.5)
    vcu.request(ModeRequest.DRIVE, close=True)
    time.sleep(0.8)
    print(f"  VCU requests DRIVE: {status_line(obs)}  <- contactors never close")
    show_dtcs(t, "DTCs")
    bms.clear_injections()
    vcu.request(ModeRequest.OFF, close=False)

    print("\n=== 5. VCU communication lost ===")
    time.sleep(0.5)
    t.raw("14 FF FF FF")
    vcu.transmitting = False
    time.sleep(0.8)
    print(f"  {status_line(obs)}")
    show_dtcs(t, "DTCs")
