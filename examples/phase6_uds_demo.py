"""Phase 6 demo: a realistic diagnostic session against the simulated BMS.

Run:  python examples/phase6_uds_demo.py      (takes ~10 s because it demonstrates the 5 s S3 timeout)
"""
import logging
import time
from itertools import pairwise

from bms_sim.ecu import BmsNode, ModeRequest
from bms_sim.restbus import VcuSimulator
from bms_sim.testkit import CanObserver, UdsTester
from bms_sim.uds import Nrc, compute_key

logging.basicConfig(level=logging.ERROR)


def explain(resp: bytes | None) -> str:
    if resp is None:
        return "(no response)"
    if resp[0] == 0x7F:
        return f"NEGATIVE  NRC 0x{resp[2]:02X} {Nrc(resp[2]).name}"
    return "POSITIVE"


def call(t: UdsTester, title: str, request: str) -> bytes | None:
    resp, dt = t.raw_timed(request)
    shown = resp.hex(" ").upper() if resp else "-"
    if resp and len(resp) > 12:
        shown = shown[:36] + f"... ({len(resp)} bytes)"
    print(f"  {title:<38} {request:<26} -> {shown:<44} {explain(resp)}  [{dt * 1000:.0f} ms]")
    return resp


with CanObserver() as obs, BmsNode() as bms, VcuSimulator() as vcu, UdsTester() as t:
    time.sleep(0.3)
    print("=== Default session ===")
    vin = call(t, "Read VIN (multi-frame response)", "22 F1 90")
    print(f"  {'':38} VIN = {vin[3:].decode()!r}")
    call(t, "Read 3 live DIDs in one request", "22 01 01 01 02 01 03")
    call(t, "Read unsupported DID", "22 99 99")
    call(t, "Write in default session", "2E 02 03 6E")
    call(t, "Unsupported service 0x85", "85 01")
    call(t, "Session 0x02 programming", "10 02")

    print("\n=== Extended session + security ===")
    call(t, "Enter extended session", "10 03")
    call(t, "Write without security", "2E 02 03 6E")
    call(t, "sendKey before requestSeed", "27 02 00 00 00 00")
    seed = call(t, "requestSeed level 1", "27 01")[2:]
    call(t, "sendKey WRONG", "27 02 DE AD BE EF")
    seed = call(t, "requestSeed again", "27 01")[2:]
    call(t, "sendKey correct", "27 02 " + compute_key(seed).hex(" ").upper())

    print("\n=== Write calibration (OverTempThreshold, 1 byte, 0.5 degC/bit) ===")
    call(t, "Write 55.0 degC (raw 110 = 0x6E)", "2E 02 03 6E")
    call(t, "Read back", "22 02 03")
    call(t, "Write 75.0 degC (above max 70)", "2E 02 03 96")
    call(t, "Write with 2 data bytes (expects 1)", "2E 02 03 00 6E")
    call(t, "Write read-only SwVersion", "2E F1 95 30 32 2E 30 30 2E 30 30")
    call(t, "Write VIN with letter 'O'", "2E F1 90 " + b"WBMSSIM00000000O1".hex(" ").upper())

    print("\n=== Conditions: vehicle in DRIVE ===")
    vcu.request(ModeRequest.DRIVE, close=True)
    obs.wait_for("BMS_Status", lambda s: s["BMS_State"] == "Drive", timeout=1.5)
    call(t, "Write while contactors closed", "2E 02 03 6E")
    call(t, "ECU reset while contactors closed", "11 01")
    vcu.request(ModeRequest.OFF, close=False)
    obs.wait_for("BMS_Status", lambda s: s["BMS_State"] == "Standby", timeout=1.0)

    print("\n=== ECU reset ===")
    t_reset = time.time()
    call(t, "Hard reset", "11 01")
    time.sleep(0.5)
    st = obs.frames("BMS_Status", since=t_reset - 0.15)      # include the last frame BEFORE the reset
    gaps = [b.timestamp - a.timestamp for a, b in pairwise(st)]
    print(f"  BMS_Status silent for {max(gaps) * 1000:.0f} ms during reboot; alive counters around reset: "
          f"{[f.signals['BMS_AliveCounter'] for f in st][:6]}")
    call(t, "Write after reset (session?)", "2E 02 03 6E")
    call(t, "Read calibration after reset (NVM)", "22 02 03")

    print("\n=== S3 session timeout and TesterPresent ===")
    call(t, "Enter extended session", "10 03")
    for _ in range(3):
        time.sleep(2.0)
        call(t, "TesterPresent (every 2 s)", "3E 00")
    call(t, "6 s later: still extended?", "27 01")
    time.sleep(5.5)
    call(t, "5.5 s silence: still extended?", "27 01")

    print("\n=== Functional addressing (0x7DF) ===")
    r = t.functional("3E 80")
    print(f"  {'TesterPresent, suppress bit':<38} {'7DF: 3E 80':<26} -> {explain(r)}")
    r = t.functional("85 01")
    print(f"  {'Unsupported service (functional)':<38} {'7DF: 85 01':<26} -> {explain(r)} (NRC 0x11 suppressed)")
    r = t.functional("22 F1 95")
    print(f"  {'Read SW version (functional)':<38} {'7DF: 22 F1 95':<26} -> {r.hex(' ').upper() if r else '-'}")
