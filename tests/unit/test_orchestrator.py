"""Whole M1 runs with scripted fake experts: real audits (pytest), no model (D-023)."""

from harness.agent_loop import Limits
from harness.orchestrator import Orchestrator, Scenario
from tests.scenarios.filter_orders import scenario as filter_orders
from harness import orchestrator as orchestrator_module
from tests.unit.fakes import FakeClient, api_error, reply, text_reply, tool_use

SUITE = '''import json, pathlib
import pytest
from filter_orders import filter_orders

def ids(orders):
    return [o["id"] for o in orders]

def test_C1_shipped():
    assert ids(filter_orders("shipped")) == [3, 6, 7]

def test_C2_paid_includes_legacy_P():
    assert ids(filter_orders("paid")) == [1, 2, 4, 9, 10]

def test_C3_unknown_is_empty():
    assert filter_orders("lost") == []

def test_C4_sorted_by_id():
    assert ids(filter_orders("pending")) == [5, 11]
'''
C5_TEST = '''
def test_C5_unknown_raises():
    with pytest.raises(ValueError):
        filter_orders("lost")
'''
LOADER = 'import json, pathlib\nORDERS = json.loads((pathlib.Path(__file__).parent / "orders.json").read_text())\n'
CORRECT = LOADER + '''def filter_orders(status):
    want = {"paid", "P"} if status == "paid" else {status}
    return sorted((o for o in ORDERS if o["status"] in want), key=lambda o: o["id"])
'''
MISSES_C2 = LOADER + '''def filter_orders(status):
    return sorted((o for o in ORDERS if o["status"] == status), key=lambda o: o["id"])
'''


def write_and_submit(path, content, **submit_extra):
    """The two replies of a minimal expert attempt: create a file, then submit it."""
    return [
        reply(tool_use("edit_file", {"path": path, "old_str": "", "new_str": content})),
        reply(tool_use("submit", {"files": [path], **submit_extra})),
    ]


def run(tmp_path, variant, script, **kwargs):
    client = FakeClient(script)
    orch = Orchestrator(client, Scenario.load(filter_orders, variant), runs_root=tmp_path, run_id="r1",
                        sleep=lambda s: None, **kwargs)
    return orch.run(), client


def briefs_sent(client):
    return [r["messages"][0]["content"] for r in client.requests if len(r["messages"]) == 1]


def test_run1_dropped_criterion_is_caught_and_fixed_through_feedback_only(tmp_path):
    impl_v1 = MISSES_C2
    script = (
        write_and_submit("test_orders.py", SUITE)                                         # T1 attempt 1
        + write_and_submit("filter_orders.py", impl_v1, summary="done")                   # T2 attempt 1
        + [reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": impl_v1, "new_str": CORRECT})),
           reply(tool_use("submit", {"files": ["filter_orders.py"], "summary": "added P"}))]  # T2 attempt 2
    )
    state, client = run(tmp_path, "retry", script)

    assert state.status == "completed"
    t1, t2 = state.tasks["T1"], state.tasks["T2"]
    assert t1.status == "accepted" and len(t1.attempts) == 1
    assert [t.criterion for t in t1.attempts[0].tests.tests] == ["C1", "C2", "C3", "C4"]

    assert t2.status == "accepted"
    assert t2.final_reason == "accepted on attempt 2/3"
    first, second = t2.attempts
    assert first.audit.failed_criteria == ["C2"]
    assert [f.detail for f in first.faults] == ["C2 removed from the implementer brief"]
    assert [f.detail for f in second.faults] == ["C2 removed from the implementer brief"]  # D-023 (b)

    test_writer_brief, impl_brief_1, impl_brief_2 = briefs_sent(client)
    assert "- C2:" in test_writer_brief                  # the test writer always sees every criterion
    assert "C2" not in impl_brief_1                        # the fault
    assert "- C2:" not in impl_brief_2.split("FEEDBACK")[0]  # still dropped from the criteria list...
    assert 'C2: Status "paid" also matches' in impl_brief_2  # ...and back only through the feedback
    assert "test_" not in impl_brief_2                     # the tests stay hidden (D-011)


def test_undeclared_contradiction_stops_at_the_limit_with_reason_and_next_action(tmp_path):
    note = "C3 and C5 contradict: unknown status can't both return [] and raise"
    script = write_and_submit("test_orders.py", SUITE + C5_TEST) + write_and_submit("filter_orders.py", CORRECT, summary=note)
    for _ in range(2):  # retries: the code is still in the workspace (D-020); the expert re-submits it
        script.append(reply(tool_use("submit", {"files": ["filter_orders.py"], "summary": note})))
    state, _ = run(tmp_path, "impossible", script)

    assert state.status == "stopped"
    assert state.reason == "T2 stopped"
    t2 = state.tasks["T2"]
    assert t2.status == "stopped"
    assert len(t2.attempts) == 3
    assert "3/3 attempts without acceptance" in t2.final_reason
    assert "C3 and C5 contradict" in t2.final_reason       # the implementer's own explanation
    assert [a.audit.failed_criteria for a in t2.attempts] == [["C5"]] * 3
    assert "C5" in t2.next_action
    assert "Expert's note: C3 and C5 contradict" in t2.next_action  # D-025 (A)
    assert "Suspected conflict" not in t2.next_action                # no claim was made in this run


def test_a_stopped_dependency_means_the_next_task_never_starts(tmp_path):
    useless_suite = "from filter_orders import filter_orders\n\ndef test_C1_exists():\n    assert callable(filter_orders)\n"
    script = []
    for n in range(3):
        script += write_and_submit(f"test_v{n}.py", useless_suite)
    state, _ = run(tmp_path, "retry", script)

    assert state.status == "stopped"
    assert state.reason == "T1 stopped; T2 not started"
    assert state.tasks["T1"].status == "stopped"
    assert state.tasks["T2"].status == "pending"
    assert state.tasks["T2"].attempts == []


def test_an_attempt_that_never_submits_is_retried_with_a_note(tmp_path):
    script = (
        [text_reply(), text_reply()]                       # T1 attempt 1: turn limit (2) via nudges
        + write_and_submit("test_orders.py", SUITE)        # T1 attempt 2
    )
    state, _ = run(tmp_path, "retry", script, limits=Limits(max_turns=2))
    t1 = state.tasks["T1"]  # (T2 then fails: the script has no replies left for it, which is fine here)
    assert t1.attempts[0].ended_by == "turn_limit"
    assert t1.attempts[0].audit is None                    # no audit without a submission (D-004)
    assert "ran out of turns" in t1.attempts[1].brief
    assert t1.status == "accepted"


def test_each_expert_works_in_its_own_folder_with_its_own_inputs(tmp_path):
    script = write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="ok")
    state, _ = run(tmp_path, "retry", script)
    assert state.status == "completed"
    run_dir = tmp_path / "r1"
    assert {p.name for p in (run_dir / "tests").iterdir()} == {"orders.json", "test_orders.py"}
    assert {p.name for p in (run_dir / "workspace").iterdir()} == {"orders.json", "filter_orders.py"}
    assert (run_dir / "audit" / "T1-attempt-1").is_dir() and (run_dir / "audit" / "T2-attempt-1").is_dir()


# ---------- D-025: early stop on a confirmed conflict, and the corrupt-output fault ----------

NOTE = "C3 and C5 contradict: unknown status can't both return [] and raise"


RAISES = LOADER + '''def filter_orders(status):
    want = {"paid", "P"} if status == "paid" else {status}
    found = sorted((o for o in ORDERS if o["status"] in want), key=lambda o: o["id"])
    if not found:
        raise ValueError(status)
    return found
'''


def submit(files, summary="", conflicting=()):
    return reply(tool_use("submit", {"files": files, "summary": summary, "conflicting_criteria": list(conflicting)}))


def test_an_unproven_conflict_claim_does_not_stop_a_solvable_task(tmp_path):
    """Regression (D-026): the expert omits P and blames a C1/C2 conflict; the audit fails only C2.
    That's what a bug looks like, so the task must retry with the C2 feedback and then pass."""
    script = write_and_submit("test_orders.py", SUITE) + [
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": "", "new_str": MISSES_C2})),
        submit(["filter_orders.py"], "C1 and C2 conflict", ["C1", "C2"]),                     # attempt 1
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": MISSES_C2, "new_str": CORRECT})),
        submit(["filter_orders.py"], "added P"),                                                # attempt 2
    ]
    state, client = run(tmp_path, "retry", script)

    t2 = state.tasks["T2"]
    assert t2.attempts[0].audit.failed_criteria == ["C2"]
    assert t2.status == "accepted"
    assert t2.final_reason == "accepted on attempt 2/3"
    assert 'C2: Status "paid" also matches' in t2.attempts[1].brief          # the C2 feedback went in
    claim = next(st for st in t2.attempts[0].steps if st.type == "tool_call" and st.tool == "submit")
    assert claim.input["conflicting_criteria"] == ["C1", "C2"]               # the concern stays on record


BREAKS_C1 = LOADER + '''def filter_orders(status):
    if status == "shipped":
        return []
    want = {"paid", "P"} if status == "paid" else {status}
    return sorted((o for o in ORDERS if o["status"] in want), key=lambda o: o["id"])
'''


def test_a_regression_while_fixing_is_not_a_conflict_and_attempt_three_runs(tmp_path):
    """Regression (D-027): fixing C2 breaks C1, so failures alternate C2 → C1 under a C1/C2 conflict
    claim. That's a regression, not a conflict: attempt 3 must run, told what to keep and repair."""
    script = write_and_submit("test_orders.py", SUITE) + [
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": "", "new_str": MISSES_C2})),
        submit(["filter_orders.py"], "C1 and C2 conflict", ["C1", "C2"]),                     # fails C2
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": MISSES_C2, "new_str": BREAKS_C1})),
        submit(["filter_orders.py"], "C1 and C2 conflict", ["C1", "C2"]),                     # fails C1
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": BREAKS_C1, "new_str": CORRECT})),
        submit(["filter_orders.py"], "fixed shipped"),                                          # all pass
    ]
    state, _ = run(tmp_path, "retry", script)

    t2 = state.tasks["T2"]
    assert [a.audit.failed_criteria for a in t2.attempts[:2]] == [["C2"], ["C1"]]
    assert t2.status == "accepted"
    assert t2.final_reason == "accepted on attempt 3/3"
    third_brief = t2.attempts[2].brief
    assert "Keep passing: C2, C3, C4." in third_brief
    assert "Regressed: C1 passed in attempt 1 but fails now." in third_brief
    claims = [st.input["conflicting_criteria"] for a in t2.attempts[:2] for st in a.steps
              if st.type == "tool_call" and st.tool == "submit"]
    assert claims == [["C1", "C2"], ["C1", "C2"]]                           # both claims stay on record


def test_retry_feedback_says_what_to_keep(tmp_path):
    script = write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", MISSES_C2, summary="") + [
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": MISSES_C2, "new_str": CORRECT})),
        submit(["filter_orders.py"]),
    ]
    state, _ = run(tmp_path, "retry", script)
    second_brief = state.tasks["T2"].attempts[1].brief
    assert "Keep passing: C1, C3, C4." in second_brief
    assert "Regressed" not in second_brief                                   # C2 never passed: nothing regressed
    assert "test_" not in second_brief                                       # still criteria only (D-011)


def test_a_real_conflict_runs_to_the_limit_and_is_flagged_as_suspected(tmp_path):
    """C3/C5: failures alternate, which is consistent with a conflict but can't prove one (D-027)."""
    script = write_and_submit("test_orders.py", SUITE + C5_TEST) + [
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": "", "new_str": CORRECT})),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),                                     # fails C5
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": CORRECT, "new_str": RAISES})),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),                                     # fails C3
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),                                     # fails C3
    ]
    state, _ = run(tmp_path, "impossible", script)

    t2 = state.tasks["T2"]
    assert [a.audit.failed_criteria for a in t2.attempts] == [["C5"], ["C3"], ["C3"]]
    assert t2.status == "stopped"
    assert "3/3 attempts without acceptance" in t2.final_reason
    assert "failures alternated between them, consistent with a conflict but not proof" in t2.final_reason
    assert t2.next_action.startswith("Suspected conflict between C3, C5")


def test_a_conflict_claim_without_moving_failures_is_flagged_as_unsupported(tmp_path):
    """The first real run 2: the expert holds C3 and resubmits; the claim stays on record."""
    script = write_and_submit("test_orders.py", SUITE + C5_TEST) + [
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": "", "new_str": CORRECT})),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),
    ]
    state, _ = run(tmp_path, "impossible", script)

    t2 = state.tasks["T2"]
    assert len(t2.attempts) == 3
    assert "expert reports a C3/C5 conflict; not shown by the audits" in t2.final_reason
    assert "Expert's note: C3 and C5 contradict" in t2.next_action


def test_unknown_criterion_ids_in_a_conflict_claim_are_ignored(tmp_path):
    script = write_and_submit("test_orders.py", SUITE + C5_TEST) + write_and_submit(
        "filter_orders.py", CORRECT, summary=NOTE, conflicting_criteria=["C9"])
    script += [reply(tool_use("submit", {"files": ["filter_orders.py"], "summary": NOTE,
                                          "conflicting_criteria": ["C9"]}))] * 2
    state, _ = run(tmp_path, "impossible", script)
    assert len(state.tasks["T2"].attempts) == 3


def test_corrupt_output_breaks_every_audit_copy_but_never_the_workspace(tmp_path):
    script = write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="")
    script += [reply(tool_use("submit", {"files": ["filter_orders.py"], "summary": ""}))] * 2
    state, _ = run(tmp_path, "corrupted", script)

    t2 = state.tasks["T2"]
    assert t2.status == "stopped"
    assert len(t2.attempts) == 3
    assert all(a.audit.verdict == "reject" for a in t2.attempts)
    assert all([f.fault for f in a.faults] == ["corrupt-output"] for a in t2.attempts)
    assert (tmp_path / "r1" / "workspace" / "filter_orders.py").read_text() == CORRECT
    assert "return []" in (tmp_path / "r1" / "audit" / "T2-attempt-3" / "filter_orders.py").read_text()


# ---------- Failure policy (D-028) ----------


def test_an_api_outage_interrupts_the_run_without_using_up_attempts(tmp_path):
    script = write_and_submit("test_orders.py", SUITE) + [api_error(529)] * 5   # T2's first call never succeeds
    state, client = run(tmp_path, "retry", script)

    assert state.status == "interrupted"
    assert "T2 attempt 1: api_unavailable (OverloadedError" in state.reason
    assert "Resume the run" in state.next_action
    t2 = state.tasks["T2"]
    assert t2.status == "running"                  # not stopped: nothing was decided about the task
    assert [a.ended_by for a in t2.attempts] == ["api_unavailable"]
    assert sum(s.type == "api_retry" for s in t2.attempts[0].steps) == 4
    assert len(client.requests) == 2 + 5           # T1's two turns; T2's one call, tried 5 times; no attempt 2


def test_a_refused_api_request_stops_the_run_with_what_to_check(tmp_path):
    state, _ = run(tmp_path, "retry", [api_error(401)])

    assert state.status == "stopped"
    assert "T1 attempt 1: api_rejected (AuthenticationError: HTTP 401)" in state.reason
    assert "Check the API key" in state.next_action
    assert [a.ended_by for a in state.tasks["T1"].attempts] == ["api_rejected"]
    assert "AuthenticationError" in state.tasks["T1"].attempts[0].traceback   # D-032
    assert state.tasks["T2"].attempts == []


def test_a_harness_bug_during_an_attempt_stops_the_run_and_is_not_blamed_on_the_expert(tmp_path):
    state, _ = run(tmp_path, "retry", [RuntimeError("bug in our code")])

    assert state.status == "stopped"
    assert state.reason == "harness error in T1 attempt 1: RuntimeError: bug in our code"
    assert "Fix the bug shown in the traceback" in state.next_action
    [err] = state.harness_errors
    assert (err.task_id, err.attempt) == ("T1", 1)
    assert "Traceback" in err.traceback and "RuntimeError: bug in our code" in err.traceback
    a = state.tasks["T1"].attempts[0]
    assert a.ended_by == "harness_error" and a.audit is None
    assert state.tasks["T1"].status == "running"   # no verdict on the expert's work


def test_a_harness_bug_in_the_auditor_is_logged_after_the_attempt_ended(tmp_path, monkeypatch):
    def broken_audit(*args, **kwargs):
        raise KeyError("missing field")

    monkeypatch.setattr(orchestrator_module, "audit_test_suite", broken_audit)
    state, _ = run(tmp_path, "retry", write_and_submit("test_orders.py", SUITE))

    assert state.status == "stopped"
    assert state.reason.startswith("harness error in T1 attempt 1: KeyError")
    assert state.tasks["T1"].attempts[0].ended_by == "submitted"   # the expert did hand in
    assert "broken_audit" in state.harness_errors[0].traceback


# ---------- Staged M2 failures (D-030) ----------


def test_tool_exception_fault_fails_the_first_edit_once_and_the_model_recovers(tmp_path):
    script = (
        [reply(tool_use("edit_file", {"path": "test_orders.py", "old_str": "", "new_str": SUITE}))]  # fails
        + write_and_submit("test_orders.py", SUITE)                                                # T1 retries
        + write_and_submit("filter_orders.py", CORRECT, summary="")                                # T2: no fault
    )
    state, _ = run(tmp_path, "tool-error", script)

    assert state.status == "completed"
    a = state.tasks["T1"].attempts[0]
    assert [(f.fault, f.detail) for f in a.faults] == [
        ("tool-exception", "first edit_file call (test_orders.py) raised before doing anything")]
    failed = [s for s in a.steps if s.type == "tool_call" and s.is_error]
    assert len(failed) == 1
    assert failed[0].result.startswith("InjectedToolError: injected fault")
    assert "Traceback" in failed[0].traceback
    assert state.tasks["T2"].attempts[0].faults == []   # fired once per run


def test_api_error_fault_fails_the_first_call_once_and_code_retries_it(tmp_path):
    script = write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="")
    client = FakeClient(script)
    slept = []
    orch = Orchestrator(client, Scenario.load(filter_orders, "api-error"), runs_root=tmp_path, run_id="r1",
                        sleep=slept.append)
    state = orch.run()

    assert state.status == "completed"
    a = state.tasks["T1"].attempts[0]
    assert [(f.fault, f.detail) for f in a.faults] == [("api-error", "model call failed with HTTP 529")]
    assert [s.type for s in a.steps[:2]] == ["api_retry", "model_turn"]
    assert a.steps[0].error.startswith("OverloadedError")
    assert slept == [2]
    assert len(client.requests) == 4          # the faulty call never reached the model
