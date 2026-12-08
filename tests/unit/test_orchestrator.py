"""Whole M1 runs with scripted fake experts: real audits (pytest), no model (D-023)."""

from harness.agent_loop import Limits
from harness.orchestrator import Orchestrator, Scenario
from tests.scenarios.filter_orders import scenario as filter_orders
from tests.unit.fakes import FakeClient, reply, text_reply, tool_use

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
    orch = Orchestrator(client, Scenario.load(filter_orders, variant), runs_root=tmp_path, run_id="r1", **kwargs)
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


def test_a_conflict_is_proven_when_the_failure_moves_between_the_declared_criteria(tmp_path):
    script = write_and_submit("test_orders.py", SUITE + C5_TEST) + [
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": "", "new_str": CORRECT})),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),                                     # meets C3, fails C5
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": CORRECT, "new_str": RAISES})),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),                                     # meets C5, fails C3
    ]
    state, _ = run(tmp_path, "impossible", script)

    t2 = state.tasks["T2"]
    assert [a.audit.failed_criteria for a in t2.attempts] == [["C5"], ["C3"]]
    assert t2.status == "stopped"
    assert "conflict between C3, C5 proven by the audits on attempt 2/3" in t2.final_reason
    assert "attempt 1 met C3 but not C5; attempt 2 met C5 but not C3" in t2.final_reason
    assert "Resolve the conflict between C3, C5" in t2.next_action


def test_a_conflict_claim_without_moving_failures_runs_to_the_limit_and_stays_on_record(tmp_path):
    """The real run 2 behaviour: the expert holds C3 and resubmits; the conflict is never shown."""
    script = write_and_submit("test_orders.py", SUITE + C5_TEST) + [
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": "", "new_str": CORRECT})),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),
    ]
    state, _ = run(tmp_path, "impossible", script)

    t2 = state.tasks["T2"]
    assert len(t2.attempts) == 3
    assert "3/3 attempts without acceptance" in t2.final_reason
    assert "expert reports a C3/C5 conflict, not confirmed by the audits" in t2.final_reason
    assert "Expert's note: C3 and C5 contradict" in t2.next_action


def test_failures_outside_the_claim_never_prove_a_conflict(tmp_path):
    script = write_and_submit("test_orders.py", SUITE + C5_TEST) + [
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": "", "new_str": MISSES_C2})),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),                                     # fails C2 and C5
        reply(tool_use("edit_file", {"path": "filter_orders.py", "old_str": MISSES_C2, "new_str": RAISES})),
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),                                     # fails C3
        submit(["filter_orders.py"], NOTE, ["C3", "C5"]),                                     # fails C3
    ]
    state, _ = run(tmp_path, "impossible", script)
    t2 = state.tasks["T2"]
    # Attempt 2 proves it: C3 met in 1 / failed in 2, C5 failed in 1 / met in 2, never both met.
    assert [a.audit.failed_criteria for a in t2.attempts] == [["C2", "C5"], ["C3"]]
    assert "proven by the audits on attempt 2/3" in t2.final_reason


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
