"""Phase 3 demo: the BMS application running on simulated time (no CAN yet).

Scenario A: power-up -> precharge -> drive at 200 A for 60 s -> key off
Scenario B: charge a nearly full pack at 150 A until over-voltage protection trips
Scenario C: read/write ECU parameters (valid, read-only, out of range)

Run:  python examples/phase3_bms_application.py
"""
from bms_sim.dbc import DbcCodec
from bms_sim.ecu import (BatteryPack, BmsApplication, BmsState, ContactorState, ModeRequest,
                         ParamError, ParameterStore)

codec = DbcCodec()


def status_frame(app: BmsApplication) -> str:
    """What BMS_Status would look like on the bus at this moment (sent for real in Phase 4)."""
    p = app.params
    frame = codec.encode("BMS_Status", {
        "BMS_SOC": round(p.read("SOC") * 2) / 2, "BMS_PackVoltage": p.read("PackVoltage"),
        "BMS_PackCurrent": p.read("PackCurrent"), "BMS_MaxCellTemp": round(p.read("MaxCellTemp")),
        "BMS_State": p.read("BmsState"), "BMS_ContactorState": p.read("ContactorState"),
        "BMS_AliveCounter": 0})
    return frame.data.hex(" ").upper()


def row(app: BmsApplication, note: str = "") -> None:
    p = app.params
    print(f"{app.time_s:7.2f}s  {app.state.name:<9} {app.contactor.name:<9} "
          f"I={p.read('PackCurrent'):7.1f}A  SOC={p.read('SOC'):5.1f}%  V={p.read('PackVoltage'):6.1f}V  "
          f"Vmax={p.read('MaxCellVoltage'):.3f}  T={p.read('MaxCellTemp'):5.1f}C  "
          f"active={[f.name for f in app.faults]} latched={[f.name for f in app.latched_faults]} {note}")


def scenario_a() -> None:
    print("\n=== A: drive cycle ===")
    app = BmsApplication(ParameterStore(), BatteryPack(initial_soc=80.0))
    row(app, "power-up")
    app.mode_request, app.contactor_close_req, app.load_current_a = ModeRequest.DRIVE, True, 200.0
    for _ in range(4):
        app.run(0.1)
        row(app)
    for _ in range(6):
        app.run(10.0)
        row(app)
    print(f"         BMS_Status bytes: {status_frame(app)}")
    app.mode_request, app.contactor_close_req = ModeRequest.OFF, False
    app.run(0.1)
    row(app, "key off")


def scenario_b() -> None:
    print("\n=== B: charge until over-voltage ===")
    app = BmsApplication(ParameterStore(), BatteryPack(initial_soc=93.0))
    app.mode_request, app.contactor_close_req, app.charge_current_req_a = ModeRequest.CHARGE, True, 150.0
    app.run(0.5)
    row(app)
    while app.state != BmsState.FAULT and app.time_s < 600:
        app.run(1.0)
        row(app)
    row(app, "<- protection reaction: contactors open, current 0")
    print(f"         BMS_Status bytes: {status_frame(app)}")
    app.run(5.0)
    row(app, "<- voltage relaxed, condition gone, but FAULT stays latched")
    app.mode_request, app.contactor_close_req = ModeRequest.OFF, False
    app.run(0.1)
    row(app, "<- VCU OFF (key cycle): recovery to STANDBY")


def scenario_c() -> None:
    print("\n=== C: parameter read/write ===")
    params = ParameterStore()
    for name in ("VIN", "SwVersion", "OverTempThreshold", "MaxChargeCurrent"):
        d = params.definition(name)
        print(f"   READ  0x{d.did:04X} {name:<18} = {params.read(name)!r} {d.unit} [{d.access.value}/{d.storage.value}]")
    requests = [("OverTempThreshold", 55.0), ("OverTempThreshold", 70.1), ("SwVersion", "02.00.00"),
                ("VIN", "WBMSSIM00000000O1"), ("MaxChargeCurrent", True), (0x9999, 1)]
    for target, value in requests:
        try:
            params.write(target, value)
            print(f"   WRITE {target} = {value!r:<22} OK")
        except ParamError as e:
            print(f"   WRITE {target} = {value!r:<22} REJECTED ({e.code.name}): {e}")


if __name__ == "__main__":
    scenario_a()
    scenario_b()
    scenario_c()
