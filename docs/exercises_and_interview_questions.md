# Exercises and Interview Questions

Collected per phase, to work through at the end of the project.
Status: ☐ open · ☑ answered and reviewed

---

## Phase 1: CAN basics on a virtual bus

### Exercises
- ☐ **1.1 Hand encoding:** encode SOC 30 %, 355.2 V, +150.0 A, 41 °C, state Fault (4) into the 8 bytes of BMS_Status. *(Check against the decode in `examples/phase2_dbc_demo.py`, section 3.)*
- ☐ **1.2 Mask design:** one filter that accepts all IDs 0x3C0–0x3CF. Give the mask in binary and hex. Does 0x3D0 pass? Prove it with `id & mask == can_id & mask`.
- ☐ **1.3 New test:** `test_tc_can_006`, VCU_Command (0x100) cycle 50 ms ±10 % (45–55 ms).
- ☑ **1.4 Overflow:** why `encode_bms_status(85, 400, -4000, 25, 2)` fails *(answered in Phase 2)*.

### Interview questions
- ☑ 1. Arbitration between 0x1A0 and 0x1A8 *(reviewed: add the bit-level proof and "delayed, not lost")*
- ☑ 2. Why CAN frames have no destination address *(reviewed)*
- ☐ 3. Error frame vs application timeout. **Rework:** say clearly what the SIL simulator *cannot* show.
- ☐ 4. Cycle time testing on a real bench. **Rework:** the mean-vs-every-gap trap, hardware timestamps.
- ☑ 5. SIL → real adapter → HIL *(reviewed)*
- ☐ 6. Signed current. **Rework:** give the calculation −125 → 0xFF83 → `83 FF`, without hedging.

---

## Phase 2: DBC design with cantools

### Exercises
- ☐ **2.1 Motorola by hand:** decode `3C1# 0F A0 0F 3C 05 5F 00 00`.
- ☐ **2.2 Extend the DBC:** add `VCU_MaxCurrentLimit` (10 bits, start bit 8, Intel, unsigned, 0–1000 A). Boundary test at 0 / 1000 / 1001 A.
- ☐ **2.3 Design decision:** signed vs unsigned-with-offset `(0.1, -3276.8)` for current. What raw value does −12.5 A get? Which would you choose?
- ☐ **2.4 SNA values:** how should a receiver treat "Signal Not Available" differently from out-of-range? Write one requirement sentence.

### Interview questions
1. ☐ Decode `3C0# 3C E0 0D DC 05 51 04 00` given the PackVoltage DBC line.
2. ☐ Intel vs Motorola. How do you spot each in a raw trace?
3. ☐ A value is inside its bit range but outside the DBC min/max. Is that a CAN error? What should the ECU do?
4. ☐ Who owns the DBC in a real project? How do you test supplier ECU conformance?
5. ☐ Why are cycle times stored in the DBC instead of in the tests?
6. ☐ What is the alive counter for? What does AUTOSAR E2E add?

---

## Phase 3: BMS application, ECU memory and plant

### Exercises
- ☐ **3.1 Trace the state machine:** DRIVE → VCU requests CHARGE (close request kept). States and contactor states over the next 400 ms?
- ☐ **3.2 New requirement:** REQ-PROT-006, no charging below −20 °C. Add `ChargeMinTemp` (DID 0x0208, −30…0 °C), implement it, and write positive, negative and boundary tests.
- ☐ **3.3 Find the gap:** current sensor reports +1000 A while the contactors are open. Is a requirement missing?
- ☐ **3.4 Equivalence classes:** all valid and invalid classes for the VIN. Which are not covered by TC-MEM-003?

### Interview questions
1. ☐ RAM vs NVM parameters. What happens on reset, and how did you test it?
2. ☐ Why precharge? How did you test the timing? What's the real exit condition?
3. ☐ The OV fault cleared itself after the contactors opened. Why is that dangerous, and what do real ECUs do?
4. ☐ How does the simulator map to MIL/SIL/HIL? What changes on a HIL bench?
5. ☐ Why simulated time? What *can't* you test that way?
6. ☐ Tell me about a test that passed but was wrong (balancing precondition, TC-BAL-000).

---

## Phase 4: BMS as a CAN node, periodic TX and timeout monitoring

### Exercises
- ☐ **4.1 Reaction-time budget:** the VCU cycle becomes 20 ms and the BMS_Status cycle becomes 50 ms. Recalculate the worst-case time from the last VCU frame to FAULT visible on the bus. Update TC-COM-006's limits.
- ☐ **4.2 Alive counter rule:** today only a *frozen* counter is rejected. Write a requirement and a test for "counter jumps by more than 2 = frames lost". Should one jump cause a fault, or only N jumps within a time window? Justify it.
- ☐ **4.3 Startup behavior:** TC-COM-004 accepts "no VCU ever" as Standby forever. Is that safe? Propose a "first timeout" requirement (for example 2 s after power-up) and the test for it.
- ☐ **4.4 Trace reading:** in the Phase 4 trace, frames 0x3C0 and 0x3C1 share the same timestamp. On a real bus could they ever have *identical* timestamps? Which one goes first, and why?

### Interview questions
1. ☐ What is rest-bus simulation, and why does an ECU on a test bench need it?
2. ☐ How does an ECU detect that another ECU is gone? Which design choices matter (timeout value, first timeout, substitute values)?
3. ☐ Your FAULT appeared 552 ms after the VCU stopped, but the timeout is 500 ms. Is that a bug? Break the time down.
4. ☐ Why must an invalid frame (wrong DLC, frozen counter, implausible value) *not* refresh the timeout monitor?
5. ☐ How did you make real-time CAN tests stable on a non-real-time OS? (isolated channels, observer, tolerances, repeated runs)
6. ☐ What is the difference between a substitute value and a latched fault?

---

## Phase 5: ISO-TP (ISO 15765-2)

### Exercises
- ☐ **5.1 Frame counting:** a 1000-byte response with BS=4. How many FFs, CFs and FCs are there? What's the last SN? Check your answer with `test_tc_tp_011`.
- ☐ **5.2 Hand decoding:** a trace shows `10 2A ...`, then `30 00 14`. What's the total length, the block size and the STmin? What's the minimum transfer time for the CFs?
- ☐ **5.3 Latency:** in Part 3 of the demo, the ECU's FC arrived about 7 ms after the FF. Where does that come from? What would change with a 1 ms ISO-TP task?
- ☐ **5.4 New negative test:** the tester sends CFs *faster* than the ECU's STmin (the ECU requested 20 ms and gets 0 ms). What should happen, according to the standard and in our code? Write the test.

### Interview questions
1. ☐ Why does UDS need ISO-TP? What are the four frame types?
2. ☐ Walk me through reading a 20-byte VIN: every frame, who sends it, and what each byte means.
3. ☐ What are block size and STmin? Why would a *receiver* want to slow the sender down?
4. ☐ Name the ISO-TP timeouts (N_Bs, N_Cr). Which side runs each one? What happens when it expires?
5. ☐ Functional vs physical addressing. Why are functional requests limited to single frames?
6. ☐ You wrote your own ISO-TP. How did you prove it's correct? (known-answer tests, error injection, interop with an independent implementation)

---

## Phase 6: UDS diagnostic server (ISO 14229)

### Exercises
- ☐ **6.1 Build the request by hand:** write MaxChargeCurrent = 120.0 A (DID 0x0205, 2 bytes, 0.1 A/bit). Give the full request bytes, the positive response, and the ISO-TP frames. Is it a single frame?
- ☐ **6.2 NRC order:** in extended session, *locked*, with contactors *closed*, the tester sends `2E 02 03 00 6E` (wrong length). Which NRC comes back, and why? Then check it with a unit test.
- ☐ **6.3 Response pending (0x78):** NVM writes on real ECUs can take longer than P2 (50 ms). Design the behavior: when does the ECU send `7F 2E 78`, and what timer does the tester switch to? Sketch the change in `UdsServer` and `BmsNode`.
- ☐ **6.4 Missing requirement:** after 3 wrong keys the 10 s delay starts. What happens if the tester then resets the ECU? Should the delay survive a reset? Write the requirement and the test. (Hint: think like an attacker.)
- ☐ **6.5 Investigate:** `test_tc_udsi_006` failed once under heavy load (1 in about 20 runs, not reproduced). The assertion now prints stats and overruns. If it happens again, explain the root cause and decide whether it's an ECU bug or a test-environment issue.

### Interview questions
1. ☐ Explain the UDS positive and negative response format. What does `7F 2E 33` mean?
2. ☐ Why do diagnostic sessions exist? What happens to session and security on S3 timeout and on ECU reset?
3. ☐ Walk me through SecurityAccess seed/key. How do real OEMs protect the algorithm? What is 0x29?
4. ☐ What are P2 and P2*? How did you test response timing, and what are the limits of measuring it on a PC?
5. ☐ Why must a functionally addressed request not trigger NRC 0x11 or 0x31 from every ECU?
6. ☐ Give an example of a diagnostic write that changed ECU behavior in your project, and how you tested it end to end.
7. ☐ Which conditions should block a calibration write or an ECU reset in a BMS, and why? (NRC 0x22)
8. ☐ What's an ODX/CDD file? How did your project avoid having ECU and tester disagree on DID encoding?

---

## Phase 7: Fault management, DTCs and fault injection

### Exercises
- ☐ **7.1 Status byte by hand:** a DTC is 0x2F. The fault disappears, the ECU is reset twice, and the test passes in both cycles. Write the status after each event, then check your answer with `test_tc_dtc_004`.
- ☐ **7.2 Stuck sensor hazard:** cell 17 is 5 % above the others. Its voltage sensor gets stuck (`Injection.STUCK`) and the pack is then charged. What does the BMS see? When does it trip, compared with a healthy sensor? Write a monitor that detects a stuck cell voltage (hint: during charging, every cell must rise), with its DTC and a test.
- ☐ **7.3 Confirmation threshold:** today one failure confirms a DTC. Change it so that a DTC is confirmed only after failing in 2 operation cycles, and keep it pending in between. Which existing tests must change, and why?
- ☐ **7.4 Aging:** add "confirmed DTC is cleared after 40 consecutive passed cycles". What test do you write without running 40 real drive cycles?
- ☐ **7.5 Debounce design:** the OV debounce is 100 ms. Argue for and against 10 ms and 1 s, in terms of safety (cell damage) versus robustness (false trips from CAN/ADC noise).
- ☐ **7.6 Freeze frame:** the snapshot showed 4.35 V, but CellStats on CAN later showed 4.45 V. Explain the difference. Which value would a workshop technician need, and why?

### Interview questions
1. ☐ Walk through the life of a DTC from first detection to clearing. Name the status bits that change.
2. ☐ What is debouncing? Counter-based vs time-based. Why did you use "jump to zero" on direction change?
3. ☐ Difference between testFailed, pending and confirmed. Why does a workshop care about confirmed?
4. ☐ What is a freeze frame? Why is it captured at first failure and not at every occurrence?
5. ☐ How do you validate a DTC on a HIL bench? (inject → detect → reaction → DTC → snapshot → heal → clear)
6. ☐ Why must a shorted temperature sensor *not* set an over-temperature DTC? What is fault masking or dependency?
7. ☐ Give an example where fault-injection testing found a design flaw in your project. (TC-FI-005: no pre-close check)
8. ☐ Why does clearing DTCs with 0x14 not bring the BMS out of the FAULT state?
9. ☐ What is the difference between a CAN error, a UDS negative response and an application fault/DTC? (Asked in the original brief.)

---

## Phase 8: Test automation framework, traceability and data-driven cases

**Exercises**
- ☐ **8.1** Add a YAML case `TC-YAML-014` for REQ-UDS-035: unlock, go to DRIVE, then write a calibration and expect NRC 0x22. Run it with `pytest -k TC-YAML-014` and open `reports/test_case_report.html`.
- ☐ **8.2** Add a requirement to the YAML without a test, then reference `REQ-XYZ-999` from a test. Observe both review findings: NOT COVERED, and the run failing on a broken link.
- ☐ **8.3** Remove the `no_requirement` marker from TC-PLANT-001 and confirm it appears as an orphan. Discuss whether a plant-model test should trace to a requirement.
- ☐ **8.4** Create a `regression_dtc` suite in `config/test_suites.yaml` using a glob pattern, and run it with `--suite`.
- ☐ **8.5** Write a test for REQ-SEC-001. It will pass in the simulator. Explain why that pass is worthless (see test_strategy.md section 9), and change the simulator so the test becomes meaningful.
- ☐ **8.6** Add a `expect_param` keyword that reads a DID via 0x22 and compares the decoded physical value with a tolerance (use `decode_did`).
- ☐ **8.7** Run `pytest --profile hil_vector_template -k TC-YAML-001` and explain the error. List what a real `HardwareDut` would need (power supply, FIU, e-load drivers, interface licence).

**Interview questions**
- ☐ How do you guarantee bidirectional traceability between requirements and tests? What is an orphan test, and when is a test allowed to have no requirement?
- ☐ Your traceability report shows 100 % coverage. Does that mean the requirements are verified? (Coverage is not adequacy: one weak test can cover a requirement. You need reviews, boundary/negative cases and pass criteria.)
- ☐ Keyword-driven vs. code-based tests: when would you give a test designer YAML/Excel test cases, and what do you lose? (Expressiveness and debugging; you gain reviewability and non-programmer authoring.)
- ☐ How do you make the same test cases run on SIL and HIL? (A bench / DUT abstraction, profiles, and tolerances that come from configuration.)
- ☐ What belongs in a test strategy document? (Scope, levels, techniques, environment, entry/exit criteria, traceability, risks and limitations.)
- ☐ Why should the test framework fail the run on a broken requirement link instead of just warning?
- ☐ Smoke vs. regression vs. safety suite: how do you select them, and when does each run in CI?
- ☐ How do you map these tests to ASPICE SWE.4, SWE.5 and SWE.6?

## Phase 9: Bus logging, offline trace analysis, replay and dashboard

**Exercises**
- ☐ **9.1** Run `python examples/phase9_logging_replay.py`. Open `logs/phase9_session.asc` in a text editor and find the frame where `BMS_State` changes to Fault (byte 6, low nibble = 4). Decode it by hand.
- ☐ **9.2** Run `python -m bms_sim.analysis logs/phase9_session.blf --tolerance 5`. Which messages fail now, and is that a product defect or a test-environment limit?
- ☐ **9.3** Add an analyzer check: the reaction time from the first `BMS_MaxCellVoltage` > 4.25 V to `BMS_State = Fault`. Which signal limits the accuracy of this measurement (hint: the cycle time)?
- ☐ **9.4** Make a YAML case fail on purpose and find its BLF in `reports/bus_logs/`. Analyze it with the CLI.
- ☐ **9.5** Replay the session with `exclude_ids={0x100}` into an analysis script instead of a BMS. What is this kind of replay good for?
- ☐ **9.6** Revert `runtime.py` to `Event.wait` and run TC-COM-001 and the CLI on a recording. Explain in your own words why the mean-period test passed while each frame jittered by ±15 %.
- ☐ **9.7** Design (on paper) how you would make the Phase 7 OV fault reproducible by replay. What would you have to log, and in which format (MDF4 / XCP)?

**Interview questions**
- ☐ ASC vs. BLF vs. MDF4: when do you use which? (ASC: readable and diff-able. BLF: compact, Vector exchange format. MDF4: ASAM standard for measurement data incl. ECU internals via XCP.)
- ☐ What can a bus replay reproduce, and what can it not? How do you test a defect that was found in a test-drive log?
- ☐ A test checks the mean cycle time and passes, but per-frame analysis shows ±15 % jitter. Which test was wrong: the test, the requirement, or both? (The oracle was too weak, and the requirement was ambiguous about mean vs. per frame. Clarify it with the requirement owner.)
- ☐ How do you verify your own test tools? What is tool qualification / tool confidence (ISO 26262-8 clause 11, TCL)?
- ☐ Your timing test fails 1 in 15 runs because the host stalls. What are your options? (Statistical criteria, one-directional checks, an INCONCLUSIVE verdict, or moving the timing test to HIL. Never a blind retry.)
- ☐ Why should a test framework keep the bus log of a failing test automatically?
- ☐ What do you look at first when you open a CAN trace from a failed test drive?

## Phase 10: CI pipeline, packaging and documentation

**Exercises**
- ☐ **10.1** Push the repository to GitHub and watch the pipeline. Open the job summary of the regression job and download the `test-reports-*` artifact.
- ☐ **10.2** Break a requirement link on a branch (cite `REQ-UDS-999` in a docstring) and open a pull request. Which job fails, and how fast?
- ☐ **10.3** Remove `REALTIME_NAMES` matching for `create_bus` in the plugin and run `pytest -m unit`. Explain the error you get and why this guard matters for CI.
- ☐ **10.4** Add a nightly job that runs the real-time tests 10 times (`for i in 1..10`) and uploads the bus logs. What would you do with the results?
- ☐ **10.5** Draw your own version of the architecture diagram from memory, then compare it with docs/architecture.md.
- ☐ **10.6** Present the README to a friend in 3 minutes. Which questions did they ask?

**Interview questions**
- ☐ Describe your CI pipeline. Why does it run the unit tests on 4 OS/Python combinations but the real-time tests only once per OS?
- ☐ How do you handle flaky tests in CI? (Classify, instrument, never auto-retry, quarantine only with a ticket.)
- ☐ What belongs in the CI artifacts of an automotive test run? (Reports, logs, bus traces, traceability, the exact SW/config versions.)
- ☐ How would this pipeline change for a HIL bench? (Self-hosted runner at the bench, bench reservation, flashing step, hardware health checks, nightly instead of per-commit.)
- ☐ How do you guarantee that unit tests stay deterministic as the code base grows? (Enforced classification: here a unit test that opens a bus fails.)
- ☐ Why is static analysis (lint) part of a test engineer's pipeline? Give an example where lint found a real test bug. (Here: a `zip()` over lists of unequal length that hid a wrong comparison.)
- ☐ What does a reviewer look for in an architecture document?

## Phase 11: Interview readiness

**Practice tasks**
- ☐ **11.1** Give the 5-minute project pitch with a timer: context → what you built → how you validated it → what testing found → transfer to a real program. Record it once and listen back.
- ☐ **11.2** Draw the system architecture from memory in under 2 minutes, then explain where faults are injected and why.
- ☐ **11.3** Trace REQ-FI-001 forward (requirement → tests → verdict → evidence), backward (test → requirement) and as a change impact (debounce 100 → 150 ms).
- ☐ **11.4** Map each XiL level (MIL, SIL, PIL, HIL) to what it can find, and name three things this SIL cannot find.
- ☐ **11.5** Prepare three STAR stories from the project findings that match a real job advert.
- ☐ **11.6** Run the 8-minute live demo end to end, including the fallback if a real-time test fails.

**Interview questions**
- ☐ Walk me through your project in five minutes.
- ☐ What was the hardest defect you found, and how did you prove the root cause?
- ☐ What would change if this ran on a HIL bench tomorrow?
- ☐ What would you do differently if you started again?
- ☐ Where does this project fall short of a real ECU, and why did you accept that?

## Cross-cutting lesson: testing timing on a non-real-time OS (Phases 4–7)

Three different timing tests each failed once in about 25 full-suite runs. The analysis showed one systemic cause and two test-design errors:
- **Measuring the wrong thing:** the P2 test timed the tester's PC round trip, not P2 as defined on the bus. It was fixed by measuring bus timestamps (TC-UDSI-004).
- **Racing receivers:** the observer can lag behind the tester, so tests must *wait for* a frame, not assume it's already recorded (`wait_for_id`).
- **Unexplained one-off failures:** these get **instrumented, not retried blindly** (TC-UDSI-006 prints stats and overruns).
- ☐ **Interview question:** "Your timing test fails 1 in 25 runs. What do you do?" (Never just add a retry: classify it as a product bug, a test bug or an environment limit. On a PC, measure on the bus with tolerances, and run strict timing on HIL with hardware timestamps.)
