"""The auditor agent's sweep after each phase (D-054), with scripted fake experts.

Every PRD, spec and test suite that passes its rules is swept by an auditor sub-task (T2.A1, ...).
Its verdict is checked by V9, then decides the attempt: a problem in the swept phase rejects it,
and the retry gets the auditor's feedback and the rejected hand-in.
"""

import json

import pytest

from harness.artifacts import SweepVerdict, audit_sweep
from harness.orchestrator import Orchestrator, Scenario
from harness.report import render_board, render_run
from tests.scenarios.expectations import check
from tests.scenarios.filter_orders import scenario as filter_orders
from tests.unit.fakes import FakeClient, SimulatedCrash
from tests.unit.test_m3_flow import ANALYST_WITH_RESEARCH, PASS, PRD, UNITS, spec, submit, swept


def fail(phase="spec", ids=("C2",), problem="C2 doesn't check what R1 demands.", fix="Make C2 check R1."):
    return submit({"verdict": "fail", "problems": [{"phase": phase, "ids": list(ids), "problem": problem, "fix": fix}],
                   "summary": "a criterion doesn't test its requirement"})


def run(tmp_path, script, variant="end-to-end"):
    client = FakeClient(script)
    orch = Orchestrator(client, Scenario.load(filter_orders, variant), runs_root=tmp_path, run_id="r1",
                        sleep=lambda s: None)
    return orch.run(), client


def first_briefs(client):
    return [r["messages"][0]["content"] for r in client.requests if len(r["messages"]) == 1]


def test_a_failed_sweep_rejects_the_phase_and_the_retry_gets_the_auditors_feedback(tmp_path):
    script = ANALYST_WITH_RESEARCH + submit(spec()) + fail() + swept(spec()) + UNITS
    state, client = run(tmp_path, script)
    assert state.status == "completed", state.reason
    t2 = state.tasks["T2"]
    assert [a.audit.verdict for a in t2.attempts] == ["reject", "accept"]
    assert [(t, state.tasks[t].parent_attempt) for t in ("T2.A1", "T2.A2")] == [("T2.A1", 1), ("T2.A2", 2)]
    first = t2.attempts[0].audit
    assert "FAIL sweep T2.A1: a criterion doesn't test its requirement" in first.evidence
    retry = first_briefs(client)[5]  # analyst, researcher, T1.A1, architect, T2.A1, architect again
    assert "The auditor (T2.A1) found problems in your spec:\n- [C2] (spec) C2 doesn't check what R1 demands. " \
           "Fix: Make C2 check R1." in retry
    assert json.loads(retry.split("Your previous spec:\n", 1)[1]) == spec()


def test_the_auditor_sees_what_the_phase_builds_on_and_has_no_tools(tmp_path):
    state, client = run(tmp_path, ANALYST_WITH_RESEARCH + swept(spec()) + UNITS)
    briefs = first_briefs(client)
    prd_sweep, spec_sweep, tests_sweep = briefs[2], briefs[4], briefs[6]
    assert prd_sweep.startswith("Sweep the prd that was just handed in. Phases you may blame: prd.")
    assert '"findings_it_cites"' in prd_sweep and '"excerpt": "\\"status\\": \\"P\\""' in prd_sweep
    assert "Phases you may blame: prd, spec." in spec_sweep and '"spec"' in spec_sweep
    assert "Phases you may blame: prd, spec, tests." in tests_sweep and "def test_C2" in tests_sweep
    assert "| ↳ T2.A1 | auditor |" in render_board(state) and "**pass**" in render_board(state)
    assert "T2.A1 · auditor · sweeps T2 (attempt 1)" in render_run(state)


def test_v9_an_unusable_verdict_is_retried_before_anyone_acts_on_it(tmp_path):
    script = ANALYST_WITH_RESEARCH + submit(spec()) + fail(ids=["C99"]) + PASS + UNITS
    state, _ = run(tmp_path, script)
    assert state.status == "completed", state.reason
    sweep = state.tasks["T2.A1"]
    assert [a.audit.verdict for a in sweep.attempts] == ["reject", "accept"]
    assert "V9: problem 1 names C99, which aren't in what you reviewed" in sweep.attempts[0].audit.evidence
    assert [a.audit.verdict for a in state.tasks["T2"].attempts] == ["accept"]


@pytest.mark.parametrize("verdict, problem", [
    ({"verdict": "fail", "problems": [], "summary": "s"}, "V9: a fail verdict names no problem"),
    ({"verdict": "pass", "problems": [{"phase": "spec", "ids": ["C1"], "problem": "p", "fix": "f"}], "summary": "s"},
     "V9: a pass verdict lists problems"),
    ({"verdict": "fail", "problems": [{"phase": "tests", "ids": ["C1"], "problem": "p", "fix": "f"}], "summary": "s"},
     "V9: problem 1 blames 'tests', which this sweep can't"),
])
def test_v9_rules(verdict, problem):
    result = audit_sweep(SweepVerdict.model_validate(verdict), ["prd", "spec"], {"C1", "R1"})
    assert result.verdict == "reject" and any(e.startswith(problem) for e in result.evidence)


def test_a_phase_the_auditor_fails_three_times_stops(tmp_path):
    script = ANALYST_WITH_RESEARCH + (submit(spec()) + fail()) * 3
    state, _ = run(tmp_path, script)
    assert state.status == "stopped"
    t2 = state.tasks["T2"]
    assert t2.status == "stopped" and t2.final_reason == "3/3 auditor sweeps failed (T2.A1, T2.A2, T2.A3)"
    assert "show --expert auditor" in t2.next_action


def test_a_crash_during_the_sweep_is_finished_on_resume_without_a_second_sweep(tmp_path):
    with pytest.raises(SimulatedCrash):
        run(tmp_path, ANALYST_WITH_RESEARCH + submit(spec()) + [SimulatedCrash()])
    orch = Orchestrator(FakeClient(PASS + UNITS), Scenario.load(filter_orders, "end-to-end"), runs_root=tmp_path,
                        run_id="r1", sleep=lambda s: None)
    state = orch.resume()
    assert state.status == "completed", state.reason
    assert [t for t in state.tasks if t.startswith("T2.A")] == ["T2.A1"]
    assert [a.ended_by for a in state.tasks["T2.A1"].attempts] == ["interrupted", "submitted"]
    assert len(state.tasks["T2"].attempts) == 1


# ---------- The staged case: the spec's date criteria test something else ----------

DATED_PRD = {**PRD, "requirements": PRD["requirements"] + [
    {"id": "R2", "text": "Only orders created between the given dates are returned", "cites": ["S1"],
     "rationale": "the task"}]}


def dated_spec():
    s = spec()
    s["units"][0]["criteria"][3]["cites"] = ["R2"]  # C4 checks the date range
    s["units"][0]["criteria"][3]["text"] = "filter_orders('paid', '2025-11-02', '2026-04-22') returns orders 2 and 10"
    return s


def test_the_weakened_spec_passes_every_rule_and_is_caught_by_the_sweep(tmp_path):
    script = (ANALYST_WITH_RESEARCH[:2] + swept(DATED_PRD)
              + submit(dated_spec()) + fail(ids=["C4", "R2"]) + swept(dated_spec()) + UNITS)
    state, client = run(tmp_path, script, "dropped-requirement")
    assert state.status == "completed", state.reason
    first = state.tasks["T2"].attempts[0]
    [fault] = first.faults
    assert fault.fault == "weaken-criterion" and fault.detail.startswith("C4 (citing R2) rewritten")
    assert first.submission["units"][0]["criteria"][3]["text"] == \
        "filter_orders can be called with only its first argument and returns a list."
    assert "OK spec: every rule passes" in first.audit.evidence  # the rules can't see it
    assert '"text": "filter_orders can be called with only its first argument' in first_briefs(client)[4]
    second = state.tasks["T2"].attempts[1]
    assert not second.faults and second.submission == dated_spec()  # fired once
    problems = check(state, filter_orders.VARIANTS["dropped-requirement"]["expected"], tmp_path / "r1")
    assert [p for p in problems if not p.startswith("query:")] == []


# ---------- Blaming an earlier phase: reopen it and rebuild what was built on it (D-054 (4)) ----------


def test_a_spec_sweep_that_blames_the_prd_reopens_it_then_the_spec(tmp_path):
    blame = fail(phase="prd", ids=["R1"], problem="R1 contradicts F1.", fix="Make R1 follow F1.")
    script = ANALYST_WITH_RESEARCH + submit(spec()) + blame + swept(PRD) + swept(spec()) + UNITS
    state, client = run(tmp_path, script)
    assert state.status == "completed", state.reason
    t1, t2 = state.tasks["T1"], state.tasks["T2"]
    assert [(a.n, a.audit.verdict) for a in t1.attempts] == [(1, "accept"), (2, "accept")]
    assert [(a.n, a.audit.verdict) for a in t2.attempts] == [(1, "reject"), (2, "accept")]
    assert [(r.by, r.blamed, r.after_attempt) for r in t1.reopens + t2.reopens] == [("T2.A1", True, 1), ("T2.A1", False, 1)]
    assert "The fault is in the prd, which is reopened." in t2.attempts[0].audit.evidence[1]
    analyst_again = t1.attempts[1].brief
    assert "[R1] (prd) R1 contradicts F1. Fix: Make R1 follow F1." in analyst_again
    assert json.loads(analyst_again.split("Your previous PRD:\n", 1)[1]) == PRD
    assert "Your previous spec" not in t2.attempts[1].brief  # rebuilt on the new PRD, not sent back
    assert len(state.reviews) == 2  # the revised PRD goes through the gate again
    assert "T4" in state.tasks and "T5" not in state.tasks  # no units existed yet, so none were rebuilt
    assert "REOPENED by T2.A1 (sent back)" in render_run(state)


def test_a_tests_sweep_that_blames_the_spec_supersedes_the_unit_and_rebuilds_it(tmp_path):
    blame = fail(phase="spec", ids=["C2"], problem="C2 can't be tested as written.", fix="Restate C2.")
    script = (ANALYST_WITH_RESEARCH + swept(spec()) + UNITS[:2] + blame  # T3's suite, then its sweep blames the spec
              + swept(spec()) + UNITS)
    state, _ = run(tmp_path, script)
    assert state.status == "completed", state.reason
    assert {t: state.tasks[t].status for t in ("T1", "T2", "T3", "T4", "T5", "T6")} == {
        "T1": "accepted", "T2": "accepted", "T3": "superseded", "T4": "superseded", "T5": "accepted", "T6": "accepted"}
    assert len(state.tasks["T1"].attempts) == 1  # upstream of the fault: untouched
    assert state.tasks["T4"].attempts == []      # never started: its suite was sent back first
    assert (state.tasks["T5"].folder, state.tasks["T6"].folder) == ("U1.2/tests", "U1.2/workspace")
    assert "[C2] (spec) C2 can't be tested as written." in state.tasks["T2"].attempts[1].brief
    assert check(state, filter_orders.VARIANTS["end-to-end"]["expected"], tmp_path / "r1") == []
    board = render_board(state)
    assert "| T3 | test_writer | T2 | superseded |" in board and "| T5 | test_writer | T2 | accepted |" in board


def test_a_reopen_is_logged_once_even_if_the_run_resumes_after_it(tmp_path):
    blame = fail(phase="prd", ids=["R1"])
    run(tmp_path, ANALYST_WITH_RESEARCH + submit(spec()) + blame)  # the script ends during T1's second attempt
    orch = Orchestrator(FakeClient(swept(PRD) + swept(spec()) + UNITS), Scenario.load(filter_orders, "end-to-end"),
                        runs_root=tmp_path, run_id="r1", sleep=lambda s: None)
    state = orch.resume()
    assert state.status == "completed", state.reason
    assert [r.by for r in state.tasks["T1"].reopens] == ["T2.A1"]


def test_a_phase_sent_back_too_often_stops_the_run_instead_of_looping(tmp_path):  # D-063
    blame = fail(phase="spec", ids=["C2"], problem="C2 can't be tested as written.", fix="Restate C2.")
    suite_then_blame = UNITS[:2] + blame
    script = ANALYST_WITH_RESEARCH + swept(spec()) + (suite_then_blame + swept(spec())) * 3 + suite_then_blame
    state, _ = run(tmp_path, script)
    assert state.status == "stopped"
    assert "the auditor sent the spec (T2) back 4 times" in state.reason and "keep disagreeing" in state.reason
    assert [r.by for r in state.tasks["T2"].reopens if r.blamed] == ["T3.A1", "T5.A1", "T7.A1"]  # the 4th wasn't sent
