"""Phase 8: data-driven (keyword) test cases from testcases/*.yaml.

Each YAML case becomes one pytest test with its own test ID and requirement links,
so it appears in the traceability matrix exactly like a hand-written test.
The step-by-step record (action / expected / actual / result) is attached as a user property
and rendered by the framework in reports/test_case_report.html.
"""
import pytest

from bms_sim.framework import Bench, KeywordRunner, load_cases

CASES = load_cases()


def _param(case):
    return pytest.param(case, id=case["id"],
                        marks=[pytest.mark.test_id(case["id"]), pytest.mark.requirement(*case["requirements"])])


@pytest.fixture
def bench(profile):
    with Bench(profile) as b:
        yield b


@pytest.mark.parametrize("case", [_param(c) for c in CASES])
def test_yaml_case(case, bench, record_property):
    steps: list[dict] = []
    record_property("case", {k: v for k, v in case.items() if not k.startswith("_")})
    record_property("steps", steps)            # same list object: filled while the case runs
    KeywordRunner(bench, steps).run_case(case)


@pytest.mark.no_requirement("validates test data (YAML cases), not DUT behaviour")
def test_tc_fw_001_yaml_cases_are_well_formed():
    """Every YAML case has an ID, title, requirements and at least one step."""
    for c in CASES:
        assert c["id"].startswith("TC-YAML-"), c
        assert c.get("title") and c.get("requirements") and c.get("steps"), c["id"]
