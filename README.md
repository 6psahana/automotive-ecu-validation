# BMS ECU Simulator and Validation Framework

<!-- CI badge: replace OWNER/REPO after the first push
[![CI](https://github.com/OWNER/REPO/actions/workflows/ci.yml/badge.svg)](https://github.com/OWNER/REPO/actions/workflows/ci.yml) -->

A **Software-in-the-Loop (SIL)** simulation of an electric-vehicle **Battery Management System ECU**, plus the **test automation framework** that validates it. The ECU communicates over CAN (DBC-defined signals) and offers UDS diagnostics over ISO-TP. The framework links every test to a requirement and produces traceability reports.

Everything runs on a virtual CAN bus. **No hardware is needed.**

> **Scope note.** This is a learning and portfolio project. ISO 11898, ISO 15765-2, ISO 14229 and ISO 26262 are followed **conceptually**. No compliance is claimed. Every simplification against a real ECU is documented in [docs/architecture.md §7](docs/architecture.md#7-simulated-vs-real-hardware).

## At a glance

| | |
|---|---|
| ECU behaviour | State machine (Standby / Precharge / Drive / Charge / Fault), protection, current limits, cell balancing, VCU timeout with substitute values |
| CAN | 3 DBC messages (Intel + Motorola, signed signals, value tables), cyclic TX, alive counters, RX validation |
| Diagnostics | ISO-TP (SF/FF/CF/FC, BS, STmin, timeouts). UDS 0x10, 0x11, 0x14, 0x19, 0x22, 0x27, 0x2E, 0x3E with sessions, S3, security access, NRC ordering |
| Fault management | Debounced monitors, DTC status bits, freeze frames, operation cycles, fault reactions. Sensor fault injection (offset / stuck / value) |
| Test framework | pytest plugin: requirement links, orphan detection, suites, SIL/HIL profiles, keyword-driven YAML test cases, enforced unit/real-time split |
| Evidence | Traceability matrix (HTML/CSV), step-level test case report, pytest-html report, BLF bus log for every failed test |
| Tools | Bus recorder (ASC/BLF), offline trace analyzer (cycle times, alive counters, state timeline), replay with ID filters, HTML trace dashboard |
| Status | **277 tests**, **121 requirements** (119 implemented, 100 % covered, 0 orphans). 2 planned requirements shown as gaps on purpose |

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate               # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"

pytest -m unit                       # 225 deterministic tests, ~15 s
pytest                               # full regression incl. real-time bus tests, ~2 min
pytest --suite smoke                 # quick suite (config/test_suites.yaml)
pytest --html=reports/report.html --self-contained-html

python examples/phase7_fault_demo.py        # fault injection -> DTC -> freeze frame -> clear
python examples/phase9_logging_replay.py    # record, analyze, dashboard, replay
python -m bms_sim.analysis logs/phase9_session.blf --html reports/dashboard.html
```

The reports are written to `reports/`: `traceability.html`, `test_case_report.html`, `report.html`, `summary.md` and `bus_logs/`.

## Architecture

```mermaid
flowchart LR
    VCU["VCU rest-bus"] -- "0x100 / 50 ms" --> BUS(("virtual CAN"))
    BUS <--> BMS["BMS ECU<br/>app · DEM · DCM · CanTp · NvM"]
    BMS --- PLANT["battery plant<br/>+ sensor path"]
    TST["UDS tester"] -- "0x7E0 / 0x7DF" --> BUS
    BUS -- "0x3C0 · 0x3C1 · 0x7E8" --> OBS["observer · recorder"]
    PY["pytest framework"] --> VCU & TST & OBS
```

Details, data flows, threading and design decisions: [docs/architecture.md](docs/architecture.md).

## Where this sits in the V-model / XiL

| Level | In this project | On a real program |
|---|---|---|
| MIL | Plant and application logic stepped in simulated time | Simulink model tests |
| **SIL** | **This project: the ECU software runs on a PC against a virtual bus** | vECU / SIL with CANoe, Silver |
| PIL | Not covered | Code on the target processor |
| HIL | `config/profiles/hil_vector_template.yaml` + `HardwareDut` interface (template only) | Real ECU, HIL simulator, fault insertion, e-load |

| V-model (ASPICE) | Tests here |
|---|---|
| SWE.4 Unit verification | `-m unit`: state machine, debounce, ISO-TP, codecs (simulated time) |
| SWE.5 Integration test | `-m realtime`: node + tester + rest-bus on the bus |
| SWE.6 / SYS.5 Qualification | Requirement-based black-box cases, incl. `testcases/*.yaml` |

## Repository layout

```
dbc/bms.dbc                      CAN database
config/                          bus config, parameters/DIDs, DTC table, bench profiles, test suites
requirements/                    requirement baseline (YAML), incl. test-tool requirements
src/bms_sim/
  can_layer/ dbc/ transport/ uds/        communication + diagnostic stack
  ecu/                           application, plant, sensors, fault manager, parameters, CAN node
  restbus/                       VCU simulation
  testkit/                       observer, UDS tester, bus recorder
  framework/                     pytest plugin, traceability, bench/DUT abstraction, keyword runner
  analysis/                      trace analyzer, replay, dashboard, CLI
tests/                           pytest tests per phase
testcases/                       keyword-driven YAML test cases
examples/                        runnable demos per phase
docs/                            architecture, test strategy, exercises and interview questions
.github/workflows/ci.yml         lint -> unit matrix -> full regression (Linux + Windows) -> examples
```

## CI pipeline

```mermaid
flowchart LR
    S["static<br/>ruff · data files load ·<br/>requirement links"] --> U["unit<br/>Linux/Windows × py3.11/3.13"]
    U --> R["full regression<br/>Linux + Windows<br/>traceability summary + artifacts"]
    U --> E["examples<br/>all demos + trace dashboard"]
```

There are no automatic reruns: a flaky test is treated as a finding. Reports, logs and the bus logs of failed tests are uploaded as artifacts.

## What testing found (selected)

| Finding | How it was found |
|---|---|
| Contactors could close while the current sensor was implausible | Fault injection test, which led to a pre-close check gating precharge |
| The 10 ms ECU task really ran at ~15.6 ms ticks on Windows (`Event.wait`) | Per-frame trace analysis. The mean-only cycle test had passed |
| The BLF writer silently dropped all frames for some channel names | Tool tests on the recorder. The recorder now raises on incomplete logs |
| Two balancing tests passed vacuously (injected 17 mV imbalance was below the 20 mV threshold) | Review of test preconditions, which led to guard test TC-BAL-000 |

## Documentation

- [Architecture](docs/architecture.md): layers, data flows, timing model, design decisions, simulated vs. real.
- [Test strategy](docs/test_strategy.md): scope, levels, techniques, traceability, timing on a non-RT OS, entry/exit criteria.
- [Exercises and interview questions](docs/exercises_and_interview_questions.md): per phase.

## Known limitations

- No physical CAN layer, no real-time OS. Strict timing (µs) and electrical tests belong on a HIL.
- The security-access algorithm is a demo; never use it for real access control.
- Planned and not implemented: DTC aging (REQ-DTC-008), a security delay that survives reset (REQ-SEC-001).
- Config files are resolved relative to the repository, so use an editable install (`pip install -e .`).
