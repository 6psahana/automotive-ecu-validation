"""Requirements <-> test cases <-> results traceability.

Inputs : requirements/bms_requirements.yaml + what the pytest plugin records for every test.
Outputs: reports/traceability.html / .csv  and reports/test_case_report.html (data-driven cases).

Checks performed (each one is a real review finding in an ASPICE SWE.6 / SYS.5 assessment):
  * requirement without any test            -> "NOT COVERED"   (planned requirements are expected here)
  * test referencing an unknown requirement -> broken link     (fails the run)
  * test without requirement and without a justified no_requirement marker -> orphan
"""
from __future__ import annotations

import csv
import html
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_REQUIREMENTS = ROOT / "requirements" / "bms_requirements.yaml"
REQ_PATTERN = re.compile(r"REQ-[A-Z]+-\d+")


@dataclass(frozen=True)
class Requirement:
    id: str
    text: str
    group: str
    safety: bool = False
    status: str = "implemented"


def load_requirements(path: Path | str = DEFAULT_REQUIREMENTS) -> dict[str, Requirement]:
    with open(path, encoding="utf-8") as f:
        groups = yaml.safe_load(f)
    reqs = {}
    for group, entries in groups.items():
        for e in entries:
            if e["id"] in reqs:
                raise ValueError(f"duplicate requirement {e['id']}")
            reqs[e["id"]] = Requirement(group=group, **e)
    return reqs


def test_id_from_name(name: str) -> str:
    """test_tc_uds_031_write_negative[above_max] -> TC-UDS-031"""
    m = re.match(r"test_tc_([a-z]+)_(\d+)", name)
    return f"TC-{m.group(1).upper()}-{m.group(2)}" if m else name.split("[")[0]


@dataclass
class TestRecord:
    nodeid: str
    test_id: str
    requirements: list[str]
    outcome: str = "not run"          # passed / failed / skipped / error
    duration: float = 0.0
    no_requirement: str | None = None
    message: str = ""
    steps: list[dict] = field(default_factory=list)       # data-driven cases only
    case: dict | None = None
    bus_log: str = ""                                    # kept bus log (failed tests / --keep-bus-logs)


class TraceRecorder:
    def __init__(self, requirements: dict[str, Requirement]):
        self.requirements = requirements
        self.records: dict[str, TestRecord] = {}

    # ------------------------------------------------------------ recording
    def add(self, rec: TestRecord) -> None:
        self.records[rec.nodeid] = rec

    def set_result(self, nodeid: str, outcome: str, duration: float, message: str = "") -> None:
        rec = self.records.get(nodeid)
        if rec is None:
            return
        # a failure in setup/teardown must not be hidden by a passing call phase
        if rec.outcome in ("failed", "error") and outcome == "passed":
            return
        rec.outcome, rec.duration = outcome, rec.duration + duration
        if message:
            rec.message = message

    # ------------------------------------------------------------ analysis
    def unknown_references(self) -> dict[str, list[str]]:
        bad = defaultdict(list)
        for r in self.records.values():
            for req in r.requirements:
                if req not in self.requirements:
                    bad[req].append(r.test_id)
        return dict(bad)

    def orphans(self) -> list[TestRecord]:
        return [r for r in self.records.values() if not r.requirements and not r.no_requirement]

    def matrix(self) -> list[dict]:
        by_req = defaultdict(list)
        for r in self.records.values():
            for req in r.requirements:
                by_req[req].append(r)
        rows = []
        for req in self.requirements.values():
            tests = by_req.get(req.id, [])
            outcomes = {t.outcome for t in tests}
            if not tests:
                verdict = "NOT COVERED"
            elif outcomes & {"failed", "error"}:
                verdict = "FAILED"
            elif outcomes == {"passed"}:
                verdict = "PASSED"
            elif "passed" in outcomes:
                verdict = "PARTIAL"            # some skipped / not run
            else:
                verdict = "NOT RUN"
            test_ids = sorted({t.test_id for t in tests})
            rows.append({"req": req, "verdict": verdict, "test_ids": test_ids, "n_cases": len(tests)})
        return rows

    def summary(self) -> dict:
        rows = self.matrix()
        count = lambda v: sum(1 for r in rows if r["verdict"] == v)          # noqa: E731
        implemented = [r for r in rows if r["req"].status == "implemented"]
        covered = [r for r in implemented if r["verdict"] != "NOT COVERED"]
        return {
            "requirements": len(rows), "implemented": len(implemented),
            "covered": len(covered), "passed": count("PASSED"), "failed": count("FAILED"),
            "not_covered": count("NOT COVERED"), "partial_or_not_run": count("PARTIAL") + count("NOT RUN"),
            "coverage_pct": round(100 * len(covered) / max(len(implemented), 1), 1),
            "tests": len(self.records), "orphans": len(self.orphans()),
            "unknown_refs": len(self.unknown_references()),
        }

    # ------------------------------------------------------------ outputs
    def write(self, out_dir: Path, run_info: dict) -> list[Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        files = [self._write_csv(out_dir / "traceability.csv"), self._write_html(out_dir / "traceability.html", run_info),
                 self._write_markdown(out_dir / "summary.md", run_info)]
        if any(r.case for r in self.records.values()):
            files.append(self._write_case_report(out_dir / "test_case_report.html", run_info))
        return files

    def _write_markdown(self, path: Path, run_info: dict) -> Path:
        """Short summary for CI job pages (GitHub: cat summary.md >> $GITHUB_STEP_SUMMARY)."""
        s = self.summary()
        outcomes = defaultdict(int)
        for r in self.records.values():
            outcomes[r.outcome] += 1
        ok = s["failed"] == 0 and s["orphans"] == 0 and s["unknown_refs"] == 0 and s["coverage_pct"] == 100.0
        scope = f"{run_info.get('profile', '')}, suite {run_info.get('suite', 'all')}"
        lines = [f"## {'✅' if ok else '❌'} Requirements traceability ({scope})",
                 "",
                 "| Implemented reqs covered | Reqs passed | Reqs failed | Not covered | Orphan tests | Test cases |",
                 "|---|---|---|---|---|---|",
                 f"| {s['coverage_pct']} % ({s['covered']}/{s['implemented']}) | {s['passed']} | {s['failed']} | "
                 f"{s['not_covered']} | {s['orphans']} | {s['tests']} ({', '.join(f'{v} {k}' for k, v in sorted(outcomes.items()))}) |",
                 ""]
        flagged = [row for row in self.matrix() if row["verdict"] in ("FAILED", "NOT COVERED")]
        if flagged:
            lines += ["| Requirement | Verdict | Status | Text |", "|---|---|---|---|"]
            lines += [f"| {r['req'].id} | {r['verdict']} | {r['req'].status} | {r['req'].text} |" for r in flagged]
        failed = [r for r in self.records.values() if r.outcome in ("failed", "error")]
        if failed:
            lines += ["", "**Failed tests**", ""] + [f"- `{r.test_id}`: {r.message[:200]}" for r in failed]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def _write_csv(self, path: Path) -> Path:
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Requirement", "Group", "Safety", "Status", "Text", "Verdict", "Test IDs", "Test cases run"])
            for row in self.matrix():
                r = row["req"]
                w.writerow([r.id, r.group, "yes" if r.safety else "", r.status, r.text, row["verdict"],
                            " ".join(row["test_ids"]), row["n_cases"]])
        return path

    def _write_html(self, path: Path, run_info: dict) -> Path:
        s = self.summary()
        colors = {"PASSED": "#1a7f37", "FAILED": "#cf222e", "NOT COVERED": "#9a6700", "PARTIAL": "#8250df", "NOT RUN": "#57606a"}
        rows = []
        for row in self.matrix():
            r = row["req"]
            badge = f'<span class="b" style="background:{colors[row["verdict"]]}">{row["verdict"]}</span>'
            rows.append(f"<tr><td><b>{r.id}</b>{' &#9888;' if r.safety else ''}</td><td>{html.escape(r.text)}"
                        f"{' <i>(planned)</i>' if r.status == 'planned' else ''}</td><td>{badge}</td>"
                        f"<td>{', '.join(row['test_ids']) or '&ndash;'}</td><td>{row['n_cases']}</td></tr>")
        orphan_rows = "".join(f"<li>{o.test_id} <code>{html.escape(o.nodeid)}</code></li>" for o in self.orphans())
        exempt = [r for r in self.records.values() if r.no_requirement]
        exempt_rows = "".join(f"<li>{e.test_id}: {html.escape(e.no_requirement)}</li>"
                              for e in {e.test_id: e for e in exempt}.values())
        unknown = "".join(f"<li>{k} referenced by {', '.join(v)}</li>" for k, v in self.unknown_references().items())
        path.write_text(f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>BMS Traceability Matrix</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px;color:#1f2328}}table{{border-collapse:collapse;width:100%}}
td,th{{border:1px solid #d0d7de;padding:6px 8px;text-align:left;vertical-align:top}}th{{background:#f6f8fa}}
.b{{color:#fff;padding:2px 8px;border-radius:10px;font-size:12px;white-space:nowrap}}
.k{{display:inline-block;margin-right:24px}}.k b{{font-size:22px;display:block}}</style></head><body>
<h1>Requirements Traceability Matrix: BMS ECU Simulator</h1>
<p>Run: {html.escape(run_info.get('time', ''))} &middot; profile <b>{html.escape(run_info.get('profile', ''))}</b>
&middot; suite <b>{html.escape(run_info.get('suite', 'all'))}</b> &middot; &#9888; = safety-relevant (conceptual tag)</p>
<div><span class="k"><b>{s['coverage_pct']} %</b>implemented reqs covered</span>
<span class="k"><b>{s['passed']}</b>reqs passed</span><span class="k"><b>{s['failed']}</b>reqs failed</span>
<span class="k"><b>{s['not_covered']}</b>not covered</span><span class="k"><b>{s['tests']}</b>test cases</span>
<span class="k"><b>{s['orphans']}</b>orphan tests</span></div>
<h2>Matrix</h2><table><tr><th>Requirement</th><th>Text</th><th>Verdict</th><th>Test IDs</th><th>Cases</th></tr>
{''.join(rows)}</table>
<h2>Review findings</h2>
<h3>Tests referencing unknown requirements (broken links)</h3><ul>{unknown or '<li>none</li>'}</ul>
<h3>Orphan tests (no requirement, no justification)</h3><ul>{orphan_rows or '<li>none</li>'}</ul>
<h3>Tests exempt from requirement linkage (justified)</h3><ul>{exempt_rows or '<li>none</li>'}</ul>
</body></html>""", encoding="utf-8")
        return path

    def _write_case_report(self, path: Path, run_info: dict) -> Path:
        blocks = []
        for r in sorted((r for r in self.records.values() if r.case), key=lambda r: r.test_id):
            c = r.case
            color = "#1a7f37" if r.outcome == "passed" else "#cf222e"
            def table(steps):
                return "".join(
                    f"<tr><td>{s['no']}</td><td>{html.escape(s['action'])}</td><td><code>{html.escape(s['expected'])}</code></td>"
                    f"<td><code>{html.escape(s['actual'])}</code></td><td>{'PASS' if s['ok'] else '<b>FAIL</b>'}</td></tr>"
                    for s in steps)
            pre = [s for s in r.steps if s["phase"] == "pre"]
            body = [s for s in r.steps if s["phase"] == "step"]
            blocks.append(f"""<h2>{html.escape(c['id'])}: {html.escape(c['title'])}
<span class="b" style="background:{color}">{r.outcome.upper()}</span></h2>
<p><b>Requirements:</b> {', '.join(c.get('requirements', []))} &middot; <b>Duration:</b> {r.duration:.2f} s</p>
<p><b>Objective:</b> {html.escape(c.get('objective', ''))}</p>
<h3>Preconditions</h3><table><tr><th>#</th><th>Action</th><th>Expected</th><th>Actual</th><th>Result</th></tr>{table(pre)}</table>
<h3>Test steps</h3><table><tr><th>#</th><th>Action</th><th>Expected</th><th>Actual</th><th>Result</th></tr>{table(body)}</table>
{f'<p style="color:#cf222e"><b>Failure:</b> {html.escape(r.message[:500])}</p>' if r.message else ''}
{f'<p><b>Bus log:</b> <code>{html.escape(r.bus_log)}</code></p>' if r.bus_log else ''}""")
        path.write_text(f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>BMS Test Case Report</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px;color:#1f2328}}table{{border-collapse:collapse;width:100%;margin-bottom:12px}}
td,th{{border:1px solid #d0d7de;padding:5px 8px;text-align:left;vertical-align:top}}th{{background:#f6f8fa}}
code{{font-size:12px}}.b{{color:#fff;padding:2px 8px;border-radius:10px;font-size:12px;margin-left:8px}}</style></head><body>
<h1>Test Case Report: data-driven cases</h1><p>Run: {html.escape(run_info.get('time', ''))} &middot;
profile <b>{html.escape(run_info.get('profile', ''))}</b></p>{''.join(blocks)}</body></html>""", encoding="utf-8")
        return path


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
