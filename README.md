<div align="center">

# BMS ECU Simulator and Validation Framework

**A Software-in-the-Loop Battery Management System ECU with CAN, DBC, ISO-TP and UDS,<br/>
validated by a requirement-driven pytest framework with traceability, bus logging and CI.**

[![CI](https://github.com/6psahana/automotive-ecu-validation/actions/workflows/ci.yml/badge.svg)](https://github.com/6psahana/automotive-ecu-validation/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.13-blue)
![Tests](https://img.shields.io/badge/tests-277-informational)
![Requirements](https://img.shields.io/badge/requirement%20coverage-100%25%20(119%2F119)-success)
![Hardware](https://img.shields.io/badge/hardware-not%20required-lightgrey)

</div>

---

## Table of contents

1. [Overview](#1-overview)
2. [Highlights](#2-highlights)
3. [Quick start](#3-quick-start)
4. [System architecture](#4-system-architecture)
5. [The simulated ECU](#5-the-simulated-ecu)
6. [CAN communication matrix](#6-can-communication-matrix)
7. [Diagnostics (ISO-TP and UDS)](#7-diagnostics-iso-tp-and-uds)
8. [Fault management and DTCs](#8-fault-management-and-dtcs)
9. [Test framework](#9-test-framework)
10. [Bus logging, trace analysis and replay](#10-bus-logging-trace-analysis-and-replay)
11. [Continuous integration](#11-continuous-integration)
12. [V-model and XiL mapping](#12-v-model-and-xil-mapping)
13. [What testing found](#13-what-testing-found)
14. [Simulation vs. real hardware](#14-simulation-vs-real-hardware)
15. [Repository layout](#15-repository-layout)
16. [Documentation](#16-documentation)
17. [Limitations and roadmap](#17-limitations-and-roadmap)

---

## 1. Overview

This project simulates the **Battery Management System (BMS)** of an electric vehicle at **Software-in-the-Loop (SIL)** level and validates it the way an automotive test team would. Every test is linked to a requirement, and every run produces evidence.

| Part | What it is |
|---|---|
| **ECU under test** | A BMS application (state machine, protection, current limits, cell balancing) on a 96-cell battery plant model, with a CAN interface defined by a DBC file and a UDS diagnostic server over ISO-TP |
| **Environment** | A VCU rest-bus simulation, a UDS tester (`udsoncan`), a bus observer and a bus recorder, all on a `python-can` virtual bus |
| **Test system** | A pytest plugin for requirement linkage, traceability reports, test suites, SIL/HIL bench profiles and keyword-driven YAML test cases, plus offline trace analysis and replay |

Everything runs on one PC. **No CAN hardware is required.** The same commands run on Windows and Linux, locally and in GitHub Actions.

> [!NOTE]
> This is a learning and portfolio project. ISO 11898, ISO 15765-2, ISO 14229 and ISO 26262 are followed **conceptually**. **No compliance is claimed.** Every simplification against a real ECU is listed in [section 14](#14-simulation-vs-real-hardware).

---

## 2. Highlights

| Area | Content |
|---|---|
| **ECU behaviour** | 5-state machine with latched faults, precharge, pre-close plausibility checks, current derating, cell balancing, VCU timeout with substitute values |
| **CAN and DBC** | 3 messages (Intel and Motorola byte order, signed signals, value tables), cyclic transmission, alive counters, RX validation (DLC, range, frozen counter) |
| **Diagnostics** | ISO-TP (SF/FF/CF/FC, block size, STmin, N_Bs/N_Cr timeouts) and UDS services `0x10 0x11 0x14 0x19 0x22 0x27 0x2E 0x3E` with sessions, S3 timeout, security access, NRC ordering and functional addressing |
| **Fault management** | Debounced monitors, 7 DTC status bits, freeze frames, operation cycles, fault reactions, sensor fault injection (offset / stuck / value) |
| **Test framework** | 277 tests, 121 requirements (29 safety-tagged), traceability matrix, orphan detection, suites, profiles, data-driven YAML cases, enforced unit/real-time split |
| **Tools** | Bus recorder (ASC / BLF / CSV), trace analyzer (cycle times, alive counters, state timeline), replay with ID filters, self-contained HTML trace dashboard, CLI usable as a CI gate |
| **Evidence** | `traceability.html/csv`, step-level `test_case_report.html`, `pytest-html` report with Test ID and Requirement columns, a BLF bus log for every failed test |
| **CI** | Lint, then a unit matrix (Linux/Windows × Python 3.11/3.13), then full regression on Linux and Windows with a traceability summary, then all demos |

---

## 3. Quick start

### Prerequisites

- Python **3.11 or newer**
- Git
- Nothing else: the virtual CAN bus is part of `python-can`

### Install

```bash
git clone https://github.com/6psahana/automotive-ecu-validation.git
cd automotive-ecu-validation

python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate

pip install -e ".[dev]"
```

### Run the tests

| Command | What runs | Duration |
|---|---|---|
| `pytest -m unit` | 225 deterministic tests in simulated time | ~15 s |
| `pytest -m realtime` | 52 tests on the real-time virtual bus | ~90 s |
| `pytest` | Full regression (277 tests) + traceability reports | ~2 min |
| `pytest --suite smoke` | 20 representative tests ([config/test_suites.yaml](config/test_suites.yaml)) | ~15 s |
| `pytest --suite safety` | All tests linked to safety-tagged requirements | ~1 min |
| `pytest --html=reports/report.html --self-contained-html` | Full run + pytest-html report | ~2 min |

At the end of every run the terminal shows the traceability verdict:

```text
================================ traceability =================================
requirements: 121 (119 implemented) | covered: 119 (100.0 %) | passed: 119 | failed: 0 | not covered: 2 | orphan tests: 0
  NOT COVERED  REQ-DTC-008 (planned)  A confirmed DTC shall be cleared after 40 consecutive passed operation cycles
  NOT COVERED  REQ-SEC-001 (planned)  The SecurityAccess delay after 3 invalid keys shall also be active after an ECU reset
277 passed
```

The two planned requirements show up as gaps **on purpose**. A known gap has to stay visible.

### Run the demos

Each development phase has a runnable demo in [examples/](examples/):

```bash
python examples/phase1_can_basics.py        # frames, filters, periodic TX on the virtual bus
python examples/phase2_dbc_demo.py          # DBC encode/decode, byte order, scaling
python examples/phase3_bms_application.py   # state machine and plant in simulated time
python examples/phase4_can_network.py       # BMS node + VCU rest-bus, timeout handling
python examples/phase5_isotp_demo.py        # ISO-TP segmentation and flow control
python examples/phase6_uds_demo.py          # sessions, security access, read/write, ECU reset
python examples/phase7_fault_demo.py        # fault injection -> DTC -> freeze frame -> clear
python examples/phase9_logging_replay.py    # record -> analyze -> dashboard -> replay
```

---

## 4. System architecture

```mermaid
flowchart LR
    subgraph SIL["Software-in-the-Loop: one process, virtual CAN bus"]
        VCU["VCU rest-bus<br/>VcuSimulator"]
        BMS["BMS ECU<br/>BmsNode"]
        TST["UDS tester<br/>udsoncan"]
        OBS["Observer / recorder"]
    end
    BUS(("virtual CAN<br/>bus"))
    VCU -- "VCU_Command 0x100 · 50 ms" --> BUS
    BMS <--> BUS
    TST -- "0x7E0 physical · 0x7DF functional" --> BUS
    BUS -- "0x3C0 · 0x3C1 · 0x7E8" --> OBS
    BUS --> TST
    PY["pytest framework"] --> VCU & TST & OBS
    PY -. "fault injection, plant load<br/>(HIL: FIU, e-load)" .-> BMS
```

### Inside the BMS node

```mermaid
flowchart TB
    subgraph Node["BmsNode · 10 ms cyclic task"]
        RX["CAN RX<br/>filter · validation · timeout"]
        TP["ISO-TP"]
        UDS["UDS server"]
        APP["BMS application<br/>state machine · limits · balancing · monitors"]
        FM["Fault manager<br/>debounce · DTC status · freeze frame"]
        PAR["Parameter store<br/>RAM / NVM · DIDs"]
        SEN["Sensor interface<br/>measured = truth + injected fault"]
        TX["CAN TX<br/>DBC encode · alive counter"]
    end
    PLANT["Battery plant model<br/>96 cells · OCV + IR · thermal"]
    RX --> APP
    TP <--> UDS
    UDS --> PAR & FM & APP
    PLANT --> SEN --> APP --> FM
    APP --> PLANT
    APP --> TX
```

| Package | Responsibility | AUTOSAR counterpart |
|---|---|---|
| `can_layer` | Bus creation from configuration | CAN driver / CanIf |
| `dbc` | Physical ⇄ raw signal coding | COM |
| `transport` | ISO 15765-2 transport protocol | CanTp |
| `uds` | Diagnostic services | DCM |
| `ecu.fault_manager` | Event debouncing, DTC memory | DEM |
| `ecu.parameters` | Identification and calibration data | NvM + calibration |
| `ecu.bms_logic` | Application | SWCs |
| `ecu.plant`, `ecu.sensors` | Physics and measurement path | Battery, AFE / ADC |
| `restbus` | The rest of the vehicle | Rest-bus simulation |

More detail, including sequence diagrams, the threading model and design decisions, is in **[docs/architecture.md](docs/architecture.md)**.

---

## 5. The simulated ECU

### State machine

```mermaid
stateDiagram-v2
    [*] --> Standby
    Standby --> Precharge: VCU requests DRIVE/CHARGE + close<br/>and pre-close checks passed
    Precharge --> Drive: 300 ms elapsed (DRIVE)
    Precharge --> Charge: 300 ms elapsed (CHARGE)
    Drive --> Standby: VCU requests OFF
    Charge --> Standby: VCU requests OFF
    Standby --> Fault: fault with reaction "open contactors"
    Precharge --> Fault: fault
    Drive --> Fault: fault
    Charge --> Fault: fault
    Fault --> Standby: fault gone AND VCU requests OFF
```

| Behaviour | Implementation |
|---|---|
| **Fault latching** | FAULT is left only when the condition is gone **and** the VCU requests OFF, so the contactors never re-close by themselves |
| **Pre-close checks** | Precharge starts only after the current-sensor plausibility test has completed and passed (added after a fault-injection test found the gap) |
| **Derating** | A temperature-sensor fault halves the current limits but keeps the vehicle driving (limp home) |
| **VCU timeout** | No valid `VCU_Command` for 500 ms → substitute values (mode OFF, open) → FAULT with U-code |
| **Cell balancing** | Passive balancing of cells above min + threshold (20 mV, calibratable) |
| **Plant model** | 96 cells in series, 100 Ah, OCV table + internal resistance, coulomb counting, lumped thermal model |
| **ECU reset** | 200 ms offline, RAM parameters lost, NVM and DTC memory kept, new operation cycle; the battery is not reset |

### Parameters and DIDs ([config/bms_parameters.yaml](config/bms_parameters.yaml))

| DID | Name | Access | Storage | Range / default |
|---|---|---|---|---|
| `0xF190` | VIN | RW | NVM | 17 ASCII characters |
| `0xF18C` | EcuSerialNumber | RO | NVM | `BMS-SIM-000123` |
| `0xF195` | SwVersion | RO | NVM | `01.00.00` |
| `0x0101`–`0x0108` | Pack voltage, current, SOC, max temperature, max/min cell voltage, BMS state, contactor state | RO | RAM | live data |
| `0x0201` | OverVoltageThreshold | RW | NVM | 4.00 – 4.35 V, default 4.25 V |
| `0x0202` | UnderVoltageThreshold | RW | NVM | 2.50 – 3.20 V, default 2.80 V |
| `0x0203` | OverTempThreshold | RW | NVM | 40 – 70 °C, default 60 °C |
| `0x0204` / `0x0205` | Max discharge / charge current | RW | NVM | 0 – 500 A / 0 – 250 A |
| `0x0206` / `0x0207` | Balancing enable / threshold | RW | NVM | bool / 5 – 100 mV |

---

## 6. CAN communication matrix

Defined in [dbc/bms.dbc](dbc/bms.dbc). The nodes are BMS, VCU and TESTER.

| ID | Message | Sender | Cycle | Signals |
|---|---|---|---|---|
| `0x100` | VCU_Command | VCU | 50 ms | ModeRequest (Off / Drive / Charge), ContactorCloseReq, AliveCounter |
| `0x3C0` | BMS_Status | BMS | 100 ms | SOC (0.5 %), PackVoltage (0.1 V), PackCurrent (0.1 A, signed), MaxCellTemp (1 °C, offset −40), State, ContactorState, AliveCounter |
| `0x3C1` | BMS_CellStats | BMS | 100 ms | Max/MinCellVoltage (1 mV, **Motorola**), Max/MinCellVoltageId, BalancingActive |
| `0x7E0` / `0x7E8` | Diagnostic request / response | Tester / BMS | on request | ISO-TP, padding `0xCC` |
| `0x7DF` | Functional request | Tester | on request | Single frame only |

**Example:** BMS in DRIVE, SOC 85 %, 400.0 V, −400.0 A, 25 °C:

```text
0x3C0  [8]  AA A0 0F 60 F0 41 22 x0      (byte 6: State=2 | ContactorState=2 << 4; x = alive counter)
```

---

## 7. Diagnostics (ISO-TP and UDS)

### Services

| SID | Service | Sessions | Notes |
|---|---|---|---|
| `0x10` | DiagnosticSessionControl | all | Default `01`, extended `03`; returns P2 = 50 ms, P2* = 5000 ms; suppress bit supported |
| `0x11` | ECUReset | all | Hard `01`, soft `03`; positive response first, then reset; refused while contactors are closed (`0x22`) |
| `0x14` | ClearDiagnosticInformation | all | `FFFFFF` = all groups, or a single DTC |
| `0x19` | ReadDTCInformation | all | Sub-functions `01` (count), `02` (by status mask), `04` (snapshot), `0A` (supported DTCs) |
| `0x22` | ReadDataByIdentifier | all | Several DIDs per request; unsupported DIDs skipped |
| `0x27` | SecurityAccess | extended | Level 1 seed/key; 3 invalid keys → `0x36` + 10 s delay (`0x37`) |
| `0x2E` | WriteDataByIdentifier | extended | Requires security; range-checked; refused while contactors are closed |
| `0x3E` | TesterPresent | all | Keeps the non-default session alive (S3 = 5 s) |

### Negative responses

| NRC | Meaning | Example trigger |
|---|---|---|
| `0x11` | serviceNotSupported | `85 02` (ControlDTCSetting is not implemented) |
| `0x12` | subFunctionNotSupported | `10 05` |
| `0x13` | incorrectMessageLength | `22 F1` |
| `0x22` | conditionsNotCorrect | `11 01` while driving |
| `0x24` | requestSequenceError | Sending a key without a seed |
| `0x31` | requestOutOfRange | Unknown DID, or a write value outside its calibration limits |
| `0x33` | securityAccessDenied | `2E` without unlocking |
| `0x35` / `0x36` / `0x37` | invalidKey / exceededAttempts / timeDelayNotExpired | Brute-force protection |
| `0x7F` | serviceNotSupportedInActiveSession | `2E` in the default session |

The NRCs follow the evaluation order *session → length → DID → security → conditions → value*. For functional requests (`0x7DF`), the NRCs `0x11 / 0x12 / 0x31 / 0x7E / 0x7F` are suppressed.

### Example session

```text
10 03                        -> 50 03 00 32 01 F4          extended session, P2 50 ms, P2* 5000 ms
27 01                        -> 67 01 <4-byte seed>
27 02 <key>                  -> 67 02                      unlocked
2E 02 01 10 68               -> 6E 02 01                   OverVoltageThreshold = 4.200 V
22 02 01                     -> 62 02 01 10 68
19 02 2F                     -> 59 02 7F 1A 00 17 2F       P1A00-17 active and confirmed
14 FF FF FF                  -> 54
```

> [!WARNING]
> The seed/key algorithm is a **demo** (XOR/rotate with a constant in the source code). It shows the protocol, not real security.

---

## 8. Fault management and DTCs

Defined in [config/dtc_table.yaml](config/dtc_table.yaml).

| DTC | Code | Fault | Debounce (fail / pass) | Reaction |
|---|---|---|---|---|
| P1A00-17 | `0x1A0017` | Cell over-voltage | 100 / 100 ms | Open contactors |
| P1A01-16 | `0x1A0116` | Cell under-voltage | 100 / 100 ms | Open contactors |
| P1A02-4B | `0x1A024B` | Pack over-temperature | 200 / 200 ms | Open contactors |
| P1A03-1C | `0x1A031C` | Temperature sensor out of range | 200 / 200 ms | Derate to 50 % |
| P1A04-64 | `0x1A0464` | Current sensor implausible (current with open contactors) | 300 / 300 ms | Open contactors |
| U1100-87 | `0xD10087` | Lost communication with VCU | immediate (the timeout already debounces) | Open contactors |

**How the fault manager works:**
- Time-based debouncing with **jump-to-zero** when the direction changes.
- **Enable conditions:** the current-plausibility test runs only with the contactors open for at least 50 ms.
- **Dependencies:** an invalid temperature sensor suppresses the over-temperature monitor.
- **Status byte:** TF, TFTOC, PDTC, CDTC, TNCSLC, TFSLC, TNCTOC (availability mask `0x7F`). The status after a clear is `0x50`.
- **Freeze frame** captured at the first failure (SOC, pack voltage, pack current, max temperature, max/min cell voltage, BMS state).
- **Operation cycles:** pending is cleared after a fully passed cycle; confirmed is kept across ECU reset.

**Fault injection** works on the measurement path, like a fault insertion unit on a HIL bench. The application logic itself is never modified:

```python
node.inject("cell:5", Injection.OFFSET, 0.5)    # cell 5 sensor reads +0.5 V
node.inject("temperature", Injection.VALUE, 150) # open-circuit NTC
node.inject("current", Injection.STUCK)         # current sensor frozen at its present value
```

---

## 9. Test framework

### Requirement-based testing

Requirements live in [requirements/bms_requirements.yaml](requirements/bms_requirements.yaml): 121 requirements in 14 groups, 29 of them tagged safety-relevant. Tests reference them in their docstring:

```python
def test_tc_uds_034_write_requires_security(self, ctx):
    """REQ-UDS-034: WriteDataByIdentifier requires security access."""
    ctx.rq("10 03")                                   # extended session, but not unlocked
    assert ctx.rq("2E 02 03 6E") == "7F 2E 33"        # NRC 0x33 securityAccessDenied
```

The pytest plugin ([src/bms_sim/framework/pytest_plugin.py](src/bms_sim/framework/pytest_plugin.py)) checks the linkage on every run:

| Check | Result |
|---|---|
| A test references an unknown requirement | **The run fails** at collection |
| A test has no requirement and no justification | Reported as an **orphan** (policy: 0) |
| `@pytest.mark.no_requirement("reason")` | Allowed for tests of the test environment; the reason is mandatory and listed in the report |
| A requirement has no test | **NOT COVERED** (planned requirements are expected here) |

### Test design techniques

| Technique | Example |
|---|---|
| Equivalence classes | Valid / invalid sessions, DIDs, sub-functions |
| Boundary values | Calibration limits inclusive (4.35 V passes, 4.351 V fails); debounce at exactly 100 ms vs. one cycle earlier |
| State transitions | All BMS state transitions, including invalid ones and latching |
| Negative testing | Malformed UDS frames, wrong DLC, frozen alive counter, ISO-TP timeouts |
| Fault injection | Sensor offset / stuck / value on cells, temperature and current |
| Parametrized and data-driven | `pytest.mark.parametrize`, YAML test cases |
| Regression | Full suite on every push, weekly scheduled run |

### Keyword-driven test cases

Test cases can be written without Python, in [testcases/](testcases/):

```yaml
- id: TC-YAML-010
  title: Cell over-voltage in DRIVE - end-to-end reaction and DTC
  requirements: [REQ-FI-001, REQ-PROT-001]
  preconditions:
    - {vcu: {mode: drive, close: true}}
    - {expect_can: {message: BMS_Status, signal: BMS_State, equals: Drive, within: 1.0}}
  steps:
    - {inject: {channel: "cell:5", kind: offset, value: 0.5}}
    - {expect_can: {message: BMS_Status, signal: BMS_State, equals: Fault, within: 0.3}}
    - {expect_dtc: {code: "1A0017", status: 0x2F}}
```

The available keywords are `uds`, `functional`, `unlock`, `vcu`, `vcu_transmitting`, `load`, `charge`, `inject`, `clear_injections`, `wait`, `expect_can` and `expect_dtc`.

### Bench abstraction (SIL → HIL)

```text
Bench(profile) ── observer   bus trace
               ├─ vcu        rest-bus
               ├─ tester     UDS over ISO-TP
               └─ dut        SimulatedDut | HardwareDut
```

The test cases talk to the `Bench`, never to the simulator directly. Switching from SIL to HIL means a different profile (`--profile`) and DUT adapter, not new tests. [config/profiles/hil_vector_template.yaml](config/profiles/hil_vector_template.yaml) documents what a HIL bench would need. The HIL adapter deliberately raises `NotImplementedError` instead of pretending to work.

### Test classes

| Marker | Count | Rule |
|---|---|---|
| `unit` | 225 | Pure logic in simulated time. **Enforced:** a unit test that opens a CAN bus fails |
| `realtime` | 52 | Virtual bus, threads, wall-clock timing, tolerances from the profile |

### Reports

| File | Content |
|---|---|
| `reports/traceability.html` / `.csv` | Requirement → tests → verdict matrix, broken links, orphans, justified exemptions |
| `reports/test_case_report.html` | Every YAML case with preconditions and steps: action, expected, actual, result |
| `reports/report.html` | pytest-html with **Test ID** and **Requirements** columns |
| `reports/summary.md` | Short summary, published on the GitHub Actions job page |
| `reports/bus_logs/*.blf` | Complete bus log of every **failed** bench test (all with `--keep-bus-logs`) |
| `logs/pytest.log` | Full DEBUG log of the run |

---

## 10. Bus logging, trace analysis and replay

```text
live bus ──> BusRecorder ──> .blf / .asc ──> Trace (DBC decode) ──> checks ──> CLI exit code / dashboard
                                   └──> Replayer (ID filter) ──> fresh ECU ──> compare reactions
```

| Tool | What it does |
|---|---|
| **BusRecorder** | Records every frame to ASC, BLF, CSV or `.log`. Raises an error if the log is incomplete: a logger that fails silently is worse than none |
| **Trace analyzer** | Cycle time statistics per DBC message (mean / min / max / std, every violation, MISSING), alive-counter check, state transitions and timeline, reaction-time queries |
| **Replayer** | Replays a log with the original timing, include/exclude ID filters, reports its own lateness |
| **Dashboard** | One offline HTML file: KPI tiles, state and contactor timeline, signal charts with a synced crosshair, cycle-time table, data table, light/dark mode |

```bash
python -m bms_sim.analysis logs/phase9_session.blf --html reports/dashboard.html
```

```text
cycle times (tolerance +/-10 %):
  PASS    BMS_Status     nominal   100 ms  n=50    mean 100.06  min  94.68  max 108.37  violations=0
  PASS    BMS_CellStats  nominal   100 ms  n=50    mean 100.06  min  94.64  max 108.43  violations=0
  t=   0.708 s  BMS_State Standby -> Precharge
  t=   1.009 s  BMS_State Precharge -> Drive
  t=   3.103 s  BMS_State Drive -> Fault
```

The CLI exits with code `1` when a check fails, so it can gate a CI pipeline on recorded logs.

> [!IMPORTANT]
> **Replay only reproduces what is on the bus.** A sensor fault injected inside the ECU is not in the CAN log, so a replayed session reaches DRIVE but never FAULT. The tests demonstrate this deliberately (TC-RPL-003). Reproducing internal stimuli needs measurement data, such as MDF4 recorded via XCP.

---

## 11. Continuous integration

[.github/workflows/ci.yml](.github/workflows/ci.yml)

```mermaid
flowchart LR
    S["static<br/>ruff · data files load ·<br/>requirement links"] --> U["unit<br/>Linux/Windows ×<br/>Python 3.11/3.13"]
    U --> R["full regression<br/>Linux + Windows<br/>traceability summary"]
    U --> E["examples<br/>all demos +<br/>trace dashboard"]
```

| Job | Purpose |
|---|---|
| **static** | Lint, then load the DBC, parameter, DTC and profile files, then collect all tests (fails on unknown requirement IDs or duplicate YAML case IDs) |
| **unit** | Deterministic tests on 4 OS / Python combinations |
| **regression** | All 277 tests per OS; uploads HTML reports, JUnit XML, logs and the bus logs of failed tests; posts the traceability summary on the job page |
| **examples** | Runs every demo so the documentation stays executable; uploads the demo trace and dashboard |

**Policies:**
- No automatic reruns: a flaky test is treated as a finding.
- A weekly scheduled run catches dependency drift.
- Workflow permissions are read-only.

---

## 12. V-model and XiL mapping

| XiL level | This project | Typical industrial setup |
|---|---|---|
| MIL | Application and plant stepped in simulated time | Simulink model tests |
| **SIL** | **ECU software on a PC against a virtual CAN bus** | vECU with CANoe / Silver |
| PIL | Not covered | Code on the target processor |
| HIL | Profile template + `HardwareDut` interface (not functional) | Real ECU, HIL simulator, fault insertion unit, e-load |

| V-model level (ASPICE) | Tests here |
|---|---|
| SWE.4 Software unit verification | `pytest -m unit`: state machine, debouncing, ISO-TP, codecs |
| SWE.5 Software integration test | `pytest -m realtime`: node + tester + rest-bus on the bus |
| SWE.6 / SYS.5 Qualification test | Requirement-based black-box tests, including the YAML cases |

### Requirement groups

| Group | Count | Covers |
|---|---|---|
| CAN, DBC | 5 + 9 | Frames, filters, signal coding, byte order, scaling, ranges |
| MEM | 5 | Parameter access, validation, NVM persistence |
| SM, LIM, PROT, BAL | 6 + 2 + 5 + 4 | State machine, current limits, protection, balancing |
| COM | 9 | Cycle times, alive counter, VCU timeout, RX validation |
| TP | 16 | ISO-TP segmentation, flow control, timeouts, errors |
| UDS | 35 | All services, sessions, security, NRCs, timing |
| DTC, FI | 8 + 7 | DTC status handling, fault injection end to end |
| SEC | 1 | Planned: security delay across reset |
| TOOL | 9 | Recorder, analyzer, replayer, dashboard, CLI (test tools are verified too) |

---

## 13. What testing found

Real findings from developing this project. Each one led to a fix and a test that now guards against it.

| Finding | Found by | Fix |
|---|---|---|
| Contactors could close while the current sensor was implausible | Fault injection test (TC-FI-005) | Pre-close checks gate precharge |
| The 10 ms ECU task actually ran on ~15.6 ms Windows timer ticks (`Event.wait`), so each frame jittered by ±15 % | Per-frame trace analysis; the mean-only cycle test had passed | `time.sleep`-based scheduler; per-period assertion in TC-COM-001; overruns dropped from ~600 to ~15 per 20 s |
| The BLF log writer silently dropped all frames for certain channel names | Tool tests on the recorder | Fixed logical log channel; the recorder raises on incomplete logs |
| Two balancing tests passed vacuously (17 mV imbalance was below the 20 mV threshold) | Review of test preconditions | Corrected stimulus + guard test TC-BAL-000 |
| A replay test compared lists of unequal length (correct only by accident) | Static analysis (`zip()` without `strict=`) | Strict comparisons everywhere |
| A P2 timing test measured the PC round trip instead of bus timing | Intermittent failure analysis | Measure on bus timestamps (request's last frame → response's first frame) |

---

## 14. Simulation vs. real hardware

| Aspect | This simulator | Real ECU / bench |
|---|---|---|
| CAN physical layer | None (in-process queues) | Transceiver, bit timing, arbitration, error frames, bus-off |
| Timestamps | PC clock (ms) | Interface hardware (µs) |
| Scheduling | Python threads on a desktop OS; occasional 20–200 ms host stalls | RTOS (e.g. AUTOSAR OS), deterministic |
| NVM | JSON file, written immediately | EEPROM / flash emulation, write cycles, power-loss handling |
| Security | Demo algorithm, secret in the source code | HSM-protected keys, OEM algorithm |
| Cell measurement | Model values + injected faults | AFE chips, isoSPI daisy chain, ADC noise, wire breaks |
| Contactors | Instant state + 300 ms precharge timer | Relays, welding detection, precharge voltage check |
| Standards | Followed conceptually | Compliance requires a certified process and validation |

Timing-related test design on a non-real-time OS is described in [docs/test_strategy.md §6](docs/test_strategy.md).

---

## 15. Repository layout

```text
automotive-ecu-validation/
├── dbc/bms.dbc                     CAN database
├── config/
│   ├── can_config.yaml             bus settings
│   ├── bms_parameters.yaml         parameters and DIDs
│   ├── dtc_table.yaml              DTCs, debounce times, reactions
│   ├── profiles/                   bench profiles (sil, hil_vector_template)
│   └── test_suites.yaml            smoke / diagnostics / safety suites
├── requirements/
│   └── bms_requirements.yaml       requirement baseline (incl. test-tool requirements)
├── src/bms_sim/
│   ├── can_layer/                  bus factory
│   ├── dbc/                        DBC codec
│   ├── transport/                  ISO-TP
│   ├── uds/                        UDS server, DID codec, security, DTC services
│   ├── ecu/                        application, plant, sensors, fault manager, parameters, CAN node
│   ├── restbus/                    VCU simulation
│   ├── testkit/                    observer, UDS tester, bus recorder
│   ├── framework/                  pytest plugin, traceability, bench, keyword runner
│   ├── analysis/                   trace analyzer, replay, dashboard, CLI
│   └── runtime.py                  cyclic task scheduler
├── tests/                          277 tests, one file per phase
├── testcases/                      keyword-driven YAML test cases
├── examples/                       runnable demo per phase
├── docs/                           architecture, test strategy, exercises and interview questions
└── .github/workflows/ci.yml        CI pipeline
```

### Tests per area

| File | Tests | Area |
|---|---|---|
| `test_phase1_can_layer.py` | 6 | CAN frames, filters, periodic TX |
| `test_phase2_dbc.py` | 22 | Signal encoding, byte order, ranges |
| `test_phase3_bms_application.py` | 36 | State machine, protection, limits, balancing, NVM |
| `test_phase4_can_network.py` | 11 | Cyclic TX, alive counter, VCU timeout, RX validation |
| `test_phase5_isotp.py` | 66 | ISO-TP framing, flow control, timeouts, interop with `can-isotp` |
| `test_phase6_uds_server.py` / `_integration.py` | 61 + 9 | UDS services, NRCs, sessions, security, P2 timing, ECU reset |
| `test_phase7_faults.py` / `_fault_integration.py` | 34 + 4 | Debouncing, DTC status, freeze frames, end-to-end fault loops |
| `test_phase8_yaml_cases.py` | 10 | Keyword-driven cases |
| `test_phase9_logging_replay.py` | 18 | Recorder, analyzer, replay, dashboard, CLI |

---

## 16. Documentation

| Document | Content |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Layers, data flows, ISO-TP sequence, threading and timing model, design decisions, simulation vs. real |
| [docs/test_strategy.md](docs/test_strategy.md) | Scope, test levels, design techniques, traceability, timing on a non-RT OS, entry/exit criteria, known limitations |
| [docs/exercises_and_interview_questions.md](docs/exercises_and_interview_questions.md) | Exercises and interview questions per phase |

---

## 17. Limitations and roadmap

**Known limitations**
- No physical CAN layer and no real-time OS. µs timing and electrical tests belong on a HIL.
- Rare host stalls can affect real-time tests on busy machines or shared CI runners. Tests attach their timing data instead of retrying.
- The security algorithm is a demonstration only.
- Configuration files are resolved relative to the repository, so use the editable install (`pip install -e .`).

**Planned**
- [ ] DTC aging after 40 passed operation cycles (REQ-DTC-008)
- [ ] Security-access delay that survives an ECU reset, stored in NVM (REQ-SEC-001)
- [ ] MDF4 measurement logging of ECU-internal signals, so internal stimuli can be replayed
- [ ] A HIL adapter for a real CAN interface (Vector / PEAK) behind the existing `Bench` interface
