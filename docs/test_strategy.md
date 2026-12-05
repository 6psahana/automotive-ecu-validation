# Test Strategy: BMS ECU Simulator (SIL)

| Item | Value |
|---|---|
| Test object | BMS ECU simulator: application model, CAN node, ISO-TP, UDS server, fault management |
| Test level | Software-in-the-Loop (SIL) on a virtual CAN bus; the HIL profile is a documented template only |
| Requirement baseline | `requirements/bms_requirements.yaml` (112 requirements, 2 planned) |
| Standards | ISO 11898 / 15765-2 / 14229 / 26262 are followed **conceptually**. No compliance is claimed. |

## 1. Scope

**In scope:**
- CAN frame timing and content (DBC).
- BMS state machine, protection and limits.
- VCU timeout handling.
- ISO-TP segmentation and flow control.
- UDS services 0x10, 0x11, 0x14, 0x19, 0x22, 0x27, 0x2E, 0x3E.
- DTC status handling.
- Fault injection and the ECU's reactions.

**Out of scope:**
- Electrical layer (bit timing, error frames, bus-off). The virtual bus has no physical layer.
- Real-time guarantees. Windows is not an RTOS, so timing tests carry tolerances (see section 6).
- Cybersecurity. The seed/key algorithm is a demo.
- AUTOSAR conformance.
- Production calibration data.

## 2. Test levels and the V-Model

| V-Model level (ASPICE) | In this project | Example |
|---|---|---|
| SWE.4 Unit verification | Pure-logic tests on simulated time (`step(dt)`), marker `unit` | Debounce counter, ISO-TP state machine, DID codecs |
| SWE.5 Integration test | Node on the virtual bus with a tester and rest-bus, marker `realtime` | UDS over ISO-TP, VCU timeout, ECU reset |
| SWE.6 / SYS.5 Qualification | Requirement-based black-box cases, including data-driven YAML cases | `TC-YAML-010` OV fault end-to-end |

**Unit tests** run in simulated time, which makes them deterministic and fast: 1 s of ECU time costs about 1 ms. **Real-time tests** prove that the same logic works when it is scheduled by the OS and observed on the bus.

## 3. Test design techniques

| Technique | Where it is used |
|---|---|
| Equivalence classes | Valid and invalid DID / session / sub-function classes (TC-UDS-031) |
| Boundary values | Calibration min/max inclusive (TC-UDS-032), debounce exactly at `fail_s` and one cycle earlier (TC-DTC-002, TC-FII-009) |
| State transition | STANDBY → PRECHARGE → DRIVE → FAULT, including invalid transitions and latching (TC-SM-\*, TC-PROT-004/005) |
| Error guessing / negative tests | Malformed UDS frames, wrong DLC, frozen alive counter, ISO-TP timeouts |
| Fault injection | Sensor offset / stuck / value via `SensorInterface` (HIL: fault insertion unit) |
| Regression | Full suite on every commit; smoke suite (< 15 s) for quick feedback |
| Data-driven / keyword-driven | `testcases/*.yaml`, executed by the `KeywordRunner` |

## 4. Traceability

- **Linking a test to a requirement.** A test names its requirements in its docstring (`REQ-UDS-030`) or with `@pytest.mark.requirement(...)`. A YAML case lists them under `requirements:`.
- **Test-ID convention.** The ID is derived from the test name (`test_tc_uds_031_*` becomes `TC-UDS-031`) or set explicitly (`test_id`).
- **Checks on every run, by the plugin:**
  - **Broken link** (a test references an unknown requirement): the run fails at collection.
  - **Orphan test** (no requirement and no justification): reported. The policy is 0 orphans.
  - **Justified exemption**: `@pytest.mark.no_requirement("reason")` is allowed for tests of the test environment, such as plant-model sanity checks or test-data validation. A reason is mandatory.
  - **Requirement without a test**: reported as `NOT COVERED`. Planned requirements are expected to show up here.
- **Outputs:** `reports/traceability.html|csv`, and `reports/test_case_report.html` with the step-level expected vs. actual of each YAML case.

## 5. Test environment (bench abstraction)

```
test case ──> Bench ──┬─ observer (CanObserver)   bus trace
                      ├─ vcu      (VcuSimulator)  rest-bus
                      ├─ tester   (UdsTester)     diagnostics
                      └─ dut      SimulatedDut | HardwareDut
```

- The profile is selected with `--profile` (`config/profiles/*.yaml`).
- Only the DUT adapter knows how a fault is created. On SIL it manipulates sensor values. On HIL it would drive a fault insertion unit, an e-load and a power supply.
- Test cases do not change between SIL and HIL. Only the profile and the adapter do.
- The HIL adapter raises `NotImplementedError` on purpose. It documents the interface and never pretends to be a HIL.

## 6. Timing verification on a non-real-time OS

- **Measure on the bus.** Use the timestamps of the request's last frame and the response's first frame, not the PC round trip (TC-UDS-070).
- **Use explicit tolerances.** `timing_tolerance_s` lives in the profile: 30 ms on SIL, tighter on HIL.
- **Instrument instead of retrying.** Flaky tests print the scheduler overruns and RX statistics. There is no automatic rerun, because a rerun hides real defects.
- **Check every period, not only the mean.** In Phase 9, per-frame trace analysis found that the 10 ms ECU task never really ran every 10 ms. `threading.Event.wait()` on Windows follows the ~15.6 ms timer tick, so frames jittered by ±15 %. The Phase 4 test passed anyway because it only checked the mean period. After the fix (`time.sleep` slices), task overruns dropped from about 600 to about 15 per 20 s. TC-COM-001 now also checks each period: at least 90 % must be inside ±10 % (HIL: 100 %).
- **Robust oracles under host stalls.** The host occasionally stalls the process for 20–200 ms (seen in plain scripts too, with both schedulers). Timing assertions in SIL therefore use (a) statistical criteria or (b) the direction a stall cannot produce. For example, precharge may never be *shorter* than 300 ms, and a stall can only make it longer. Functional assertions (state sequence, order, content) stay exact.
- **Bus logs as evidence.** Every bench test records the whole bus to BLF. The log is kept when the test fails (or with `--keep-bus-logs`) and can be analyzed offline with `python -m bms_sim.analysis <log> --html <out>`.

## 7. Entry and exit criteria

- **Entry criteria:**
  - The requirement baseline is reviewed.
  - The DBC and the parameter / DTC tables are versioned.
  - The smoke suite passes.
- **Exit criteria:**
  - 100 % of implemented requirements are covered.
  - 0 failed tests.
  - 0 orphan tests.
  - 0 broken links.
  - Every `no_requirement` exemption is reviewed.
  - Open items are documented (see section 9).

## 8. Suites and execution

```
pytest                                   # full regression, SIL
pytest --suite smoke                     # ~15 s, every commit
pytest --suite diagnostics               # UDS + DTC
pytest --suite safety                    # all tests linked to safety-tagged requirements
pytest --html=reports/report.html --self-contained-html   # + Test ID / Requirements columns
```

The full DEBUG log of each run is written to `logs/pytest.log`.

## 9. Known limitations and open items

| Item | Status |
|---|---|
| REQ-DTC-008 DTC aging | Planned, not implemented. Shown as NOT COVERED. |
| REQ-SEC-001 security delay across reset | Planned. Caution: in the simulator the attempt counter and the delay live in the UDS server object, which survives the simulated reset. A test would pass **by accident**. A real ECU loses RAM on reset, so the counter must be stored in NVM. This is a simulation artefact, not a feature. |
| One unexplained single failure of TC-UDSI-006 | Instrumented, not reproduced (exercise 6.5). Likely explained by the Phase 9 scheduler finding and host stalls. |
| Host stalls of 20–200 ms on a busy Windows PC | Environmental. TC-COM-001 failed once in 14 isolated runs with a "skipped frame". The diagnostics are attached to the assertion. Strict timing belongs on HIL. |
| Test tools (analyzer, replayer, recorder) | Verified against REQ-TOOL-001…009 with synthetic oracles. This is a conceptual tool-confidence argument, not an ISO 26262-8 tool qualification. |
| Safety tags | Conceptual. They mark requirements that would be derived from a safety goal. There is no ASIL decomposition. |
