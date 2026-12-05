# Architecture: BMS ECU Simulator and Validation Framework

This document describes how the simulator and its test framework are built, why, and where they differ from a real ECU and a real test bench.

## 1. Context

```mermaid
flowchart LR
    subgraph SIL["Software-in-the-Loop (one Python process, virtual CAN bus)"]
        VCU["VCU rest-bus<br/>VcuSimulator"]
        BMS["BMS ECU<br/>BmsNode"]
        TST["Diagnostic tester<br/>UdsTester (udsoncan)"]
        OBS["Bus observer / recorder<br/>CanObserver, BusRecorder"]
    end
    BUS(("python-can<br/>virtual bus<br/>500 kbit/s nominal"))
    VCU -- "VCU_Command 0x100 / 50 ms" --> BUS
    BUS -- "BMS_Status 0x3C0, BMS_CellStats 0x3C1 / 100 ms" --> OBS
    BMS <--> BUS
    TST -- "UDS over ISO-TP 0x7E0 / 0x7DF" --> BUS
    BUS -- "0x7E8" --> TST
    PY["pytest + framework plugin"] --> VCU & TST & OBS
    PY -. "fault injection / plant load<br/>(HIL: FIU, e-load)" .-> BMS
```

## 2. Layers inside the BMS node

```mermaid
flowchart TB
    subgraph Node["BmsNode: 10 ms CyclicTask (stand-in for an OS task)"]
        RX["RX: acceptance filter, DLC / range / alive-counter validation,<br/>500 ms VCU timeout with substitute values"]
        TP["ISO-TP endpoints (sans-IO): physical 0x7E0, functional 0x7DF"]
        UDS["UDS server: 0x10 0x11 0x14 0x19 0x22 0x27 0x2E 0x3E<br/>sessions, S3, security, NRC order"]
        APP["BmsApplication: state machine, limits, balancing,<br/>monitors, pre-close checks"]
        FM["FaultManager (DEM-like): debounce, DTC status bits,<br/>freeze frames, operation cycles, reactions"]
        PAR["ParameterStore: RAM / NVM (JSON), DIDs, validation"]
        SEN["SensorInterface: measured = truth + injected fault"]
        TX["TX: DBC encode (saturating), alive counter, cycle scheduling"]
    end
    PLANT["BatteryPack plant model: 96 cells, OCV + IR, coulomb counting, lumped thermal"]
    RX --> APP
    TP <--> UDS
    UDS --> PAR & FM & APP
    PLANT --> SEN --> APP
    APP --> FM
    APP --> PLANT
    APP --> TX
```

| Package | Responsibility | Real-ECU counterpart |
|---|---|---|
| `can_layer` | Bus creation from config | CAN driver / CanIf |
| `dbc` | Physical ⇄ raw signal coding | COM stack generated from the DBC |
| `transport` | ISO 15765-2 segmentation and flow control | CanTp |
| `uds` | Diagnostic services | DCM |
| `ecu.fault_manager` | Event debouncing, DTC status, snapshots | DEM |
| `ecu.parameters` | Calibration / identification data, NVM | NvM + calibration memory |
| `ecu.bms_logic` | Application software | SWCs |
| `ecu.plant`, `ecu.sensors` | Physics and measurement path | The battery + ADC / sensor hardware |
| `restbus` | The rest of the vehicle | Rest-bus simulation in CANoe / HIL |
| `testkit`, `framework`, `analysis` | Test tools | CANoe, ECU-TEST, logger, analysis scripts |

## 3. Key data flows

**Periodic communication.** Every 10 ms: RX → application step (simulated `dt`) → TX if a message is due. BMS_Status and BMS_CellStats are sent every 100 ms, with deadline scheduling (no drift).

**Diagnostic request** (multi-frame, e.g. 0x19 0A):

```mermaid
sequenceDiagram
    participant T as Tester (udsoncan)
    participant B as Bus
    participant N as BmsNode ISO-TP
    participant U as UDS server
    T->>B: 0x7E0 SF 02 19 0A (padded CC)
    B->>N: frame (filter accepts 0x7E0)
    N->>U: complete request 19 0A
    U-->>N: 59 0A 7F + 6 DTC records (27 bytes)
    N->>B: 0x7E8 FF 10 1B 59 0A 7F ...
    B->>T: First Frame
    T->>B: 0x7E0 FC 30 BS STmin (ContinueToSend)
    N->>B: 0x7E8 CF 21 ..., CF 22 ..., CF 23 ...
```

**Fault path** (e.g. over-voltage): the sensor reading is above the threshold → the monitor reports *failed* every cycle → the debounce reaches 100 ms → DTC P1A00-17 gets testFailed, confirmed and a freeze frame → reaction `open_contactors` → state FAULT (latched) → BMS_Status shows Fault and Open → the tester reads `19 0A` and sees status 0x2F.

## 4. Threading and timing model

| Thread | Period | Notes |
|---|---|---|
| `bms_10ms` CyclicTask | 10 ms | Deadline scheduling. Sleeps with `time.sleep` slices: `Event.wait` follows the ~15.6 ms Windows timer tick (found in Phase 9) |
| VCU rest-bus | 50 ms | Same CyclicTask class |
| python-can notifier threads | event driven | Observer, recorder |
| Test thread | – | pytest, tester (blocking UDS calls) |

- **Simulated time vs. wall-clock time.** The application and plant run on `step(dt)`. Unit tests call `step()` directly, so they are deterministic and fast. Real-time tests use the virtual bus and wall-clock time.
- **The split is enforced.** A test classified `unit` fails if it opens a CAN bus.
- **Not real time.** The host OS can stall the process for 20–200 ms. Timing assertions are designed for that (see [test_strategy.md](test_strategy.md) §6), and strict timing belongs on a HIL.

## 5. Test framework

```mermaid
flowchart LR
    REQ["requirements/*.yaml"] --> PLG
    TC["tests/*.py<br/>REQ-IDs in docstrings"] --> PLG
    YC["testcases/*.yaml<br/>keyword-driven"] --> KR["KeywordRunner"] --> BEN
    PLG["pytest plugin<br/>links, suites, profiles,<br/>unit/realtime split"] --> BEN["Bench(profile)<br/>observer · vcu · tester · dut"]
    BEN --> DUT["SimulatedDut | HardwareDut (template)"]
    PLG --> OUT["traceability.html/csv · summary.md<br/>test_case_report.html · report.html<br/>bus_logs/*.blf (failed tests)"]
```

## 6. Design decisions

| # | Decision | Why | Trade-off |
|---|---|---|---|
| D1 | Virtual python-can bus, no vcan | Runs on Windows and in CI without hardware | No physical layer: no arbitration loss, error frames or bus-off |
| D2 | Own sans-IO ISO-TP, cross-checked against `can-isotp` | Shows the protocol; testable without threads | Two implementations to keep consistent; the interop test guards that |
| D3 | Own UDS server, `udsoncan` as the tester | The server is the test object; the tester should be an independent reference | Only the services required by the project |
| D4 | Plant and sensor path separated | Fault injection at the sensor (like a FIU), not by editing the application state | More code than a "set fault flag" shortcut, but faults go through the real detection path |
| D5 | Simulated time inside, wall-clock outside | Deterministic unit tests + realistic integration tests | Two test classes to maintain (enforced split) |
| D6 | Requirements in YAML, links in docstrings | Diff-able, reviewable in PRs, no tool licence | No workflow / baselining as in Polarion or DOORS |
| D7 | Bench / DUT abstraction with profiles | Same test cases for SIL and HIL | The HIL adapter is only a documented template |
| D8 | Test tools have their own requirements (REQ-TOOL-*) | A wrong analyzer hides ECU defects | Extra tests on synthetic oracles |
| D9 | No automatic reruns | A rerun hides real defects (Phase 9 found a scheduler defect behind "flaky" timing) | CI can turn red because of a slow host; the evidence is attached |

## 7. Simulated vs. real hardware

| Aspect | Here | Real ECU / bench |
|---|---|---|
| CAN physical layer | None (in-process queues) | Transceiver, bit timing, arbitration, error confinement |
| Timestamps | PC clock, ±ms | Interface hardware, µs |
| Scheduling | Python threads on a desktop OS | RTOS (e.g. AUTOSAR OS), deterministic |
| NVM | JSON file, written immediately | EEPROM / flash emulation, write cycles, power-loss handling |
| Security access | XOR/rotate demo algorithm, secret in source | HSM-backed keys, OEM algorithm |
| Cell measurement | Model values + injected faults | AFE chips (isoSPI daisy chain), ADC noise, wire breaks |
| Contactors | Instant state + 300 ms precharge timer | Relays with welding detection, precharge voltage check |
| Standards | ISO 11898 / 15765-2 / 14229 / 26262 followed **conceptually** | Compliance requires a certified process and validation; **none is claimed here** |
