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
