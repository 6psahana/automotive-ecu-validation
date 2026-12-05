"""pytest plugin: requirement linkage, suites, profiles, traceability + report generation.

Activated from tests/conftest.py (pytest_plugins = ["bms_sim.framework.pytest_plugin"]).

  pytest                              all tests, SIL profile
  pytest --suite smoke                test IDs listed in config/test_suites.yaml
  pytest --suite safety               tests linked to safety-relevant requirements
  pytest --profile hil_vector_template  (shows how a HIL run would be selected)
  pytest --html=reports/report.html --self-contained-html     (pytest-html, + Test ID / Requirement columns)
Always written: reports/traceability.html, reports/traceability.csv, reports/test_case_report.html
"""
from __future__ import annotations

import fnmatch
import html
import inspect
import re
from pathlib import Path

import pytest
import yaml

from .bench import Bench, load_profile
from .traceability import REQ_PATTERN, ROOT, TestRecord, TraceRecorder, load_requirements, now_str, test_id_from_name

SUITE_FILE = ROOT / "config" / "test_suites.yaml"
# A test is "realtime" if it uses the virtual CAN bus (threads, wall-clock timing); otherwise "unit"
# (pure logic on simulated time: deterministic, fast). The guard fixture below enforces the split.
REALTIME_FIXTURES = {"nodes", "net", "rig", "diag_net", "bench", "vcfg"}
REALTIME_NAMES = re.compile(r"\b(create_bus|can\.Bus|can\.interface\.Bus|BmsNode|CanObserver|VcuSimulator|UdsTester|"
                            r"Bench|BusRecorder|Replayer|_record_drive_session|_replay_into_fresh_bms)\b")
_recorder_key = pytest.StashKey[TraceRecorder]()


def pytest_addoption(parser):
    g = parser.getgroup("bms", "BMS test framework")
    g.addoption("--profile", default="sil", help="bench profile from config/profiles (default: sil)")
    g.addoption("--suite", default=None, help="run only a suite from config/test_suites.yaml")
    g.addoption("--trace-dir", default=str(ROOT / "reports"), help="output directory for traceability reports")
    g.addoption("--keep-bus-logs", action="store_true",
                help="keep the bus log (.blf) of every bench test, not only of failed ones")


def pytest_configure(config):
    for marker in (
        "no_requirement(reason): test verifies the test environment, not a requirement (reason required)",
        "requirement(*ids): link a test to requirement IDs (alternative to REQ-IDs in the docstring)",
        "test_id(id): explicit test case ID (data-driven cases)",
        "realtime: uses the real-time virtual bus (auto-applied)",
        "unit: pure logic on simulated time (auto-applied)",
    ):
        config.addinivalue_line("markers", marker)
    config.stash[_recorder_key] = TraceRecorder(load_requirements())
    config._bms_profile = load_profile(config.getoption("--profile"))


# ---------------------------------------------------------------------------- collection
def _requirements_of(item) -> list[str]:
    ids = []
    for m in item.iter_markers("requirement"):
        ids.extend(m.args)
    doc = getattr(item, "function", None).__doc__ if hasattr(item, "function") else None
    ids.extend(REQ_PATTERN.findall(doc or ""))
    return sorted(set(ids))


def _test_id_of(item) -> str:
    m = item.get_closest_marker("test_id")
    return m.args[0] if m else test_id_from_name(item.name)


def pytest_collection_modifyitems(session, config, items):
    recorder = config.stash[_recorder_key]
    suite = config.getoption("--suite")
    patterns = None
    if suite:
        suites = yaml.safe_load(SUITE_FILE.read_text(encoding="utf-8"))
        if suite not in suites:
            raise pytest.UsageError(f"unknown suite {suite!r}; available: {', '.join(suites)}")
        patterns = suites[suite]

    selected, deselected = [], []
    for item in items:
        reqs = _requirements_of(item)
        test_id = _test_id_of(item)
        nr = item.get_closest_marker("no_requirement")
        if nr is not None and not nr.args:
            raise pytest.UsageError(f"{item.nodeid}: no_requirement needs a reason")
        item.user_properties.extend([("test_id", test_id), ("requirements", " ".join(reqs))])
        if item.get_closest_marker("realtime") is None:
            item.add_marker(pytest.mark.realtime if _uses_bus(item) else pytest.mark.unit)

        if patterns is not None and not _in_suite(test_id, reqs, patterns, recorder):
            deselected.append(item)
            continue
        selected.append(item)
        recorder.add(TestRecord(item.nodeid, test_id, reqs, no_requirement=nr.args[0] if nr else None))

    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected

    unknown = recorder.unknown_references()
    if unknown:
        raise pytest.UsageError("tests reference unknown requirements: " +
                                "; ".join(f"{k} <- {', '.join(v)}" for k, v in unknown.items()))


def _uses_bus(item) -> bool:
    if REALTIME_FIXTURES & set(item.fixturenames):
        return True
    try:
        return bool(REALTIME_NAMES.search(inspect.getsource(item.function)))
    except (AttributeError, OSError, TypeError):
        return False


def _in_suite(test_id, reqs, patterns, recorder) -> bool:
    for p in patterns:
        if p == "@safety":
            if any(recorder.requirements[r].safety for r in reqs if r in recorder.requirements):
                return True
        elif fnmatch.fnmatch(test_id, p):
            return True
    return False


# ---------------------------------------------------------------------------- fixtures
@pytest.fixture(scope="session")
def profile(pytestconfig) -> dict:
    return pytestconfig._bms_profile


@pytest.fixture(autouse=True)
def _unit_tests_stay_off_the_bus(request, monkeypatch):
    """Enforces the classification: a test marked 'unit' that opens a CAN bus fails immediately."""
    if request.node.get_closest_marker("unit") is not None:
        from can.interfaces.virtual import VirtualBus

        def refuse(*_a, **_k):
            raise RuntimeError(f"{request.node.nodeid} is classified 'unit' but opened a CAN bus; "
                               "mark it @pytest.mark.realtime")
        monkeypatch.setattr(VirtualBus, "__init__", refuse)
    yield


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    setattr(item, f"rep_{report.when}", report)     # lets fixtures see the test outcome at teardown
    return report


@pytest.fixture
def bench(profile, request):
    """A started Bench. The whole bus is logged; the log is kept only if the test fails
    (like a logger 'trigger on error'), so a failure always comes with its evidence."""
    name = _test_id_of(request.node).replace("/", "_")
    log_path = Path(request.config.getoption("--trace-dir")) / "bus_logs" / f"{name}.blf"
    with Bench(profile, trace_path=log_path) as b:
        yield b
    rep = getattr(request.node, "rep_call", None)
    failed = rep is None or rep.failed
    if failed or request.config.getoption("--keep-bus-logs"):
        request.node.user_properties.append(("bus_log", str(log_path)))
    else:
        log_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------- results
def pytest_runtest_logreport(report):
    config = _config_holder.get("config")
    if config is None:
        return
    recorder = config.stash[_recorder_key]
    rec = recorder.records.get(report.nodeid)
    if rec is None:
        return
    props = dict(report.user_properties)
    if "steps" in props:
        rec.steps, rec.case = props["steps"], props.get("case")
    if "bus_log" in props:
        rec.bus_log = props["bus_log"]
    if report.when == "call" or report.outcome != "passed":
        outcome = report.outcome if report.when == "call" else ("error" if report.failed else report.outcome)
        recorder.set_result(report.nodeid, outcome, report.duration,
                            str(report.longrepr).splitlines()[-1] if report.failed and report.longrepr else "")


_config_holder: dict = {}


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    _config_holder["config"] = session.config


def pytest_sessionfinish(session, exitstatus):
    config = session.config
    recorder = config.stash[_recorder_key]
    if not recorder.records:
        return
    out = Path(config.getoption("--trace-dir"))
    info = {"time": now_str(), "profile": config._bms_profile["name"], "suite": config.getoption("--suite") or "all"}
    config._bms_trace_files = recorder.write(out, info)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    recorder = config.stash[_recorder_key]
    if not recorder.records:
        return
    s = recorder.summary()
    tr = terminalreporter
    tr.section("traceability")
    tr.write_line(f"requirements: {s['requirements']} ({s['implemented']} implemented) | covered: {s['covered']} "
                  f"({s['coverage_pct']} %) | passed: {s['passed']} | failed: {s['failed']} | "
                  f"not covered: {s['not_covered']} | orphan tests: {s['orphans']}")
    rows = recorder.matrix()
    failed = [r for r in rows if r["verdict"] == "FAILED"]
    gaps = [r for r in rows if r["verdict"] == "NOT COVERED"]
    if len(gaps) > 10:          # partial run (-k, single file, --suite): the gap list is not meaningful
        tr.write_line(f"  {len(gaps)} requirements not covered by this selection (partial run?) -> see traceability.html")
        gaps = []
    for row in failed + gaps:
        r = row["req"]
        tr.write_line(f"  {row['verdict']:<12} {r.id}{' (planned)' if r.status == 'planned' else ''}  {r.text[:80]}")
    for rec in recorder.records.values():
        if rec.bus_log and rec.outcome in ("failed", "error"):
            tr.write_line(f"  bus log of failed {rec.test_id}: {rec.bus_log}")
    for o in recorder.orphans():
        tr.write_line(f"  ORPHAN       {o.nodeid}")
    for f in getattr(config, "_bms_trace_files", []):
        tr.write_line(f"report: {f}")


# ---------------------------------------------------------------------------- pytest-html columns
@pytest.hookimpl(optionalhook=True)
def pytest_html_results_table_header(cells):
    cells.insert(1, "<th>Test ID</th>")
    cells.insert(2, "<th>Requirements</th>")


@pytest.hookimpl(optionalhook=True)
def pytest_html_results_table_row(report, cells):
    props = dict(report.user_properties)
    cells.insert(1, f"<td>{html.escape(props.get('test_id', ''))}</td>")
    cells.insert(2, f"<td>{html.escape(props.get('requirements', ''))}</td>")
