"""The scenario expectation checker (D-018), on fake runs."""

from harness.orchestrator import Orchestrator, Scenario
from tests.scenarios.expectations import check
from tests.scenarios.filter_orders import scenario as filter_orders
import pytest

from tests.unit.fakes import FakeClient, SimulatedCrash, crash, reply, tool_use
from tests.unit.test_orchestrator import C5_TEST, CORRECT, MISSES_C2, RAISES, SUITE, submit, write_and_submit

EXPECTED = {v: filter_orders.VARIANTS[v]["expected"] for v in filter_orders.VARIANTS}


def fake_run(tmp_path, variant, script):
    return Orchestrator(FakeClient(script), Scenario.load(filter_orders, variant), runs_root=tmp_path, run_id="r",
                        sleep=lambda s: None).run()


def test_run1_as_designed_matches_its_expectation(tmp_path):
    script = (write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", MISSES_C2, summary="")
              + [reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": MISSES_C2, "new_str": CORRECT})),
                 reply(tool_use("submit", {"files": ["filter_orders.py"], "summary": ""}))])
    assert check(fake_run(tmp_path, "retry", script), EXPECTED["retry"]) == []


def test_run1_accepted_at_once_is_flagged_the_fault_did_not_show(tmp_path):
    script = write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="")
    problems = check(fake_run(tmp_path, "retry", script), EXPECTED["retry"])
    assert problems == ["implementer attempt 1 failed on [], expected ['C2']"]


def test_impossible_as_designed_matches_its_expectation(tmp_path):
    script = write_and_submit("test_orders.py", SUITE + C5_TEST) + [
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": "", "new_str": CORRECT})),
        submit(["filter_orders.py"], "C3 and C5 contradict", ["C3", "C5"]),
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": CORRECT, "new_str": RAISES})),
        submit(["filter_orders.py"], "C3 and C5 contradict", ["C3", "C5"]),
        submit(["filter_orders.py"], "C3 and C5 contradict", ["C3", "C5"]),
    ]
    assert check(fake_run(tmp_path, "impossible", script), EXPECTED["impossible"]) == []


def test_impossible_without_a_declared_conflict_is_flagged(tmp_path):
    script = write_and_submit("test_orders.py", SUITE + C5_TEST) + write_and_submit("filter_orders.py", CORRECT, summary="")
    script += [reply(tool_use("submit", {"files": ["filter_orders.py"], "summary": ""}))] * 2
    problems = check(fake_run(tmp_path, "impossible", script), EXPECTED["impossible"])
    assert problems == ["implementer's next action doesn't mention C3"]  # without a claim, only the failing C5 is named


def test_corrupted_as_designed_matches_its_expectation(tmp_path):
    script = write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="")
    script += [reply(tool_use("submit", {"files": ["filter_orders.py"], "summary": ""}))] * 2
    assert check(fake_run(tmp_path, "corrupted", script), EXPECTED["corrupted"]) == []


def test_tool_error_as_designed_matches_its_expectation(tmp_path):
    script = ([reply(tool_use("edit_file", {"path": "test_orders.py", "old_str": "", "new_str": SUITE}))]
              + write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary=""))
    assert check(fake_run(tmp_path, "tool-error", script), EXPECTED["tool-error"]) == []


def test_api_error_as_designed_matches_its_expectation(tmp_path):
    script = write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="")
    assert check(fake_run(tmp_path, "api-error", script), EXPECTED["api-error"]) == []


def test_a_fault_that_never_fired_is_flagged(tmp_path):
    script = write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="")
    state = fake_run(tmp_path, "retry", script)  # no staged M2 failure in this run
    assert check(state, EXPECTED["tool-error"]) == [
        "fault tool-exception never fired", "no tool error logged with a traceback mentioning InjectedToolError"]
    assert check(state, EXPECTED["api-error"]) == [
        "fault api-error never fired", "no API retry logged with a traceback for OverloadedError"]


def test_crash_as_designed_matches_its_expectation(tmp_path):
    scenario = Scenario.load(filter_orders, "crash")
    script = write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="")
    with pytest.raises(SimulatedCrash):
        Orchestrator(FakeClient(script), scenario, runs_root=tmp_path, run_id="r", crash=crash).run()
    state = Orchestrator(FakeClient([]), scenario, runs_root=tmp_path, run_id="r", crash=crash).resume()
    assert check(state, EXPECTED["crash"]) == []


def test_a_run_that_was_never_resumed_is_flagged(tmp_path):
    script = write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="")
    state = fake_run(tmp_path, "retry", script)
    assert check(state, EXPECTED["crash"]) == ["fault crash-after-submit never fired", "the run was never resumed"]
