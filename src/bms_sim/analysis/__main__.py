"""Command line trace analyzer.

  python -m bms_sim.analysis logs/drive.blf                   summary + checks on the console
  python -m bms_sim.analysis logs/drive.blf --html out.html   + dashboard
Exit code 1 if a cycle-time or alive-counter check fails (usable as a CI gate on recorded logs).
"""
from __future__ import annotations

import argparse
import sys

from .dashboard import write_dashboard
from .trace import Trace


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bms_sim.analysis", description=__doc__.splitlines()[0])
    ap.add_argument("trace", help="log file (.asc, .blf, .csv, .log)")
    ap.add_argument("--html", help="write a dashboard to this file")
    ap.add_argument("--tolerance", type=float, default=10.0, help="cycle-time tolerance in percent (default 10)")
    a = ap.parse_args(argv)

    tr = Trace.from_file(a.trace)
    print(f"{a.trace}: {len(tr.frames)} frames, {tr.duration:.3f} s")
    for r in tr.id_summary():
        print(f"  0x{r['id']:03X} {r['name']:<24} {r['count']:>6}")
    failed = False
    print(f"cycle times (tolerance +/-{a.tolerance:g} %):")
    for c in tr.cycle_stats(a.tolerance):
        stats = f"mean {c.mean_ms:6.2f}  min {c.min_ms:6.2f}  max {c.max_ms:6.2f}" if c.mean_ms is not None else ""
        print(f"  {c.verdict:<7} {c.name:<14} nominal {c.nominal_ms:5.0f} ms  n={c.count:<5} {stats}  violations={len(c.violations)}")
        failed |= c.verdict == "FAIL"
    for msg, sig in (("BMS_Status", "BMS_AliveCounter"), ("VCU_Command", "VCU_AliveCounter")):
        if tr.frames_of(msg):
            errs = tr.alive_counter_errors(msg, sig)
            print(f"  {'PASS' if not errs else 'FAIL':<7} {sig}: {len(errs)} errors")
            failed |= bool(errs)
    for t, a_, b in tr.transitions("BMS_Status", "BMS_State"):
        print(f"  t={t:8.3f} s  BMS_State {a_} -> {b}")
    if a.html:
        print("dashboard:", write_dashboard(tr, a.html, tolerance_pct=a.tolerance))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
