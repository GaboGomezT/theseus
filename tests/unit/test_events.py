"""Event vocabulary, EventLog and replay (D-005)."""

import pytest

from harness import events as ev  # module import: pytest would try to collect classes named Test* (TestsWritten)

R = "r1"
CRITERIA = [ev.Criterion(id="C1", text="matches status"), ev.Criterion(id="C2", text='"paid" matches "P"')]


def run1_events() -> list:
    """What a run of the "retry" variant would log: attempt 1 rejected on C2, attempt 2 accepted."""
    return [
        ev.RunStarted(run_id=R, scenario="filter_orders", max_attempts=3, max_turns=30, timeout_s=300,
                      faults=["drop-criterion:C2"]),
        ev.TaskCreated(run_id=R, task_id="T1", expert="test_writer", goal="write tests", criteria=CRITERIA),
        ev.AttemptStarted(run_id=R, task_id="T1", attempt=1, expert="test_writer", brief="tests brief"),
        ev.TestsWritten(run_id=R, task_id="T1", attempt=1, files=["test_filter_orders.py"],
                        tests=[ev.TestCase(name="test_C1_x", criterion="C1"), ev.TestCase(name="test_C2_x", criterion="C2")]),
        ev.AttemptEnded(run_id=R, task_id="T1", attempt=1, ended_by="submitted", turns_used=2, elapsed_s=5),
        ev.AuditCompleted(run_id=R, task_id="T1", attempt=1, verdict="accept", evidence=["every criterion has a test"]),
        ev.TaskAccepted(run_id=R, task_id="T1", attempt=1, reason="accepted on attempt 1/3"),
        ev.TaskCreated(run_id=R, task_id="T2", expert="implementer", goal="implement", criteria=CRITERIA,
                       depends_on=["T1"]),
        ev.AttemptStarted(run_id=R, task_id="T2", attempt=1, expert="implementer", brief="brief without C2"),
        ev.FaultInjected(run_id=R, task_id="T2", attempt=1, fault="drop-criterion", detail="C2 removed"),
        ev.ModelTurn(run_id=R, task_id="T2", attempt=1, turn=1, text="", stop_reason="tool_use",
                     input_tokens=1, output_tokens=1, duration_s=1),
        ev.ToolCall(run_id=R, task_id="T2", attempt=1, turn=1, tool="edit_file", input={}, result="OK",
                    is_error=False, duration_s=0.1),
        ev.NudgeSent(run_id=R, task_id="T2", attempt=1, turn=2, message="call submit"),
        ev.AttemptEnded(run_id=R, task_id="T2", attempt=1, ended_by="submitted", turns_used=1, elapsed_s=3),
        ev.AuditCompleted(run_id=R, task_id="T2", attempt=1, verdict="reject", evidence=["returned 3, expected 5"],
                          failed_criteria=["C2"], feedback="You missed C2"),
        ev.AttemptStarted(run_id=R, task_id="T2", attempt=2, expert="implementer", brief="brief + You missed C2"),
        ev.AttemptEnded(run_id=R, task_id="T2", attempt=2, ended_by="submitted", turns_used=1, elapsed_s=2),
        ev.AuditCompleted(run_id=R, task_id="T2", attempt=2, verdict="accept", evidence=["4/4 passed"]),
        ev.TaskAccepted(run_id=R, task_id="T2", attempt=2, reason="accepted on attempt 2/3"),
        ev.RunEnded(run_id=R, status="completed", reason="all tasks accepted"),
    ]


# ---------- Serialization ----------


M2_EVENTS = [  # D-028
    ev.ApiRetry(run_id=R, task_id="T2", attempt=1, turn=1, retry=1, error="OverloadedError: 529", wait_s=2),
    ev.HarnessError(run_id=R, task_id="T2", attempt=1, traceback="Traceback ...\nKeyError: 'x'"),
    ev.RunEnded(run_id=R, status="interrupted", reason="api down", next_action="resume when it is back"),
    ev.ToolCall(run_id=R, task_id="T2", attempt=1, turn=1, tool="read_file", input={}, result="FileNotFoundError: x",
                is_error=True, duration_s=0.1, traceback="Traceback ...\nFileNotFoundError: x"),
]


@pytest.mark.parametrize("event", run1_events() + M2_EVENTS, ids=lambda e: e.type)
def test_every_event_round_trips_through_json_as_its_own_class(event):
    back = ev.parse_event(event.model_dump_json())
    assert type(back) is type(event)
    assert back == event


# ---------- EventLog ----------


def test_log_numbers_events_from_one(tmp_path):
    log = ev.EventLog(tmp_path, R)
    for e in run1_events()[:3]:
        log.append(e)
    assert [e.seq for e in log.read()] == [1, 2, 3]


def test_reopened_log_continues_numbering(tmp_path):
    first, second, third = run1_events()[:3]
    log = ev.EventLog(tmp_path, R)
    log.append(first)
    log.append(second)
    reopened = ev.EventLog(tmp_path, R)  # e.g. after a restart
    reopened.append(third)
    assert [e.seq for e in reopened.read()] == [1, 2, 3]


def test_log_rejects_events_from_another_run(tmp_path):
    log = ev.EventLog(tmp_path, R)
    with pytest.raises(ValueError, match="appended to log of run"):
        log.append(ev.RunEnded(run_id="other", status="completed", reason="x"))


def test_append_returns_numbered_copy_and_leaves_original_untouched(tmp_path):
    event = run1_events()[0]
    numbered = ev.EventLog(tmp_path, R).append(event)
    assert numbered.seq == 1
    assert event.seq is None


def test_reading_a_missing_log_gives_no_events(tmp_path):
    assert ev.EventLog(tmp_path / "new", R).read() == []


# ---------- Replay ----------


def test_replay_rebuilds_run1():
    run = ev.replay(run1_events())
    assert run.status == "completed"
    assert list(run.tasks) == ["T1", "T2"]

    t2 = run.tasks["T2"]
    assert t2.status == "accepted"
    assert t2.final_reason == "accepted on attempt 2/3"
    assert t2.depends_on == ["T1"]

    first, second = t2.attempts
    assert [f.detail for f in first.faults] == ["C2 removed"]
    assert [s.type for s in first.steps] == ["model_turn", "tool_call", "nudge_sent"]
    assert first.audit.verdict == "reject"
    assert first.audit.failed_criteria == ["C2"]
    assert "You missed C2" in second.brief
    assert second.faults == []
    assert second.audit.verdict == "accept"


def test_replay_attaches_tests_written_to_the_test_writer_attempt():
    t1 = ev.replay(run1_events()).tasks["T1"]
    assert [t.criterion for t in t1.attempts[0].tests.tests] == ["C1", "C2"]


def test_replay_of_unfinished_run_shows_it_running():
    run = ev.replay(run1_events()[:9])  # stops right after T2's first attempt started
    assert run.status == "running"
    assert run.tasks["T2"].status == "running"
    assert run.tasks["T2"].attempts[0].ended_by is None


def test_replay_records_stop_reason_and_next_action():
    events = run1_events()[:8] + [
        ev.TaskStopped(run_id=R, task_id="T2", reason="3/3 attempts rejected", next_action="user must resolve C3/C5"),
    ]
    t2 = ev.replay(events).tasks["T2"]
    assert t2.status == "stopped"
    assert t2.next_action == "user must resolve C3/C5"


@pytest.mark.parametrize(
    "events, message",
    [
        ([], "must start with run_started"),
        (run1_events()[1:], "must start with run_started"),
        (run1_events()[:1] * 2, "appears twice"),
        (run1_events()[:2] * 2, "appears twice"),
        (run1_events()[:1] + [ev.AuditCompleted(run_id=R, task_id="T9", attempt=1, verdict="accept", evidence=[])],
         "unknown task"),
        (run1_events()[:3] + [ev.AttemptEnded(run_id=R, task_id="T1", attempt=2, ended_by="submitted",
                                              turns_used=1, elapsed_s=1)],
         "isn't the current attempt"),
    ],
    ids=["empty", "no-start", "double-start", "double-start-later", "unknown-task", "wrong-attempt"],
)
def test_replay_fails_loudly_on_a_log_that_makes_no_sense(events, message):
    with pytest.raises(ev.ReplayError, match=message):
        ev.replay(events)


def test_task_created_twice_is_rejected():
    events = run1_events()[:2] + [run1_events()[1]]
    with pytest.raises(ev.ReplayError, match="created twice"):
        ev.replay(events)


# ---------- Failure policy (D-028) ----------


def test_replay_marks_an_attempt_cut_short_by_a_harness_bug_without_blaming_the_expert():
    events = run1_events()[:9] + [  # T2 attempt 1 is running
        ev.HarnessError(run_id=R, task_id="T2", attempt=1, traceback="Traceback ...\nKeyError: 'x'"),
        ev.RunEnded(run_id=R, status="stopped", reason="harness error", next_action="fix the bug"),
    ]
    run = ev.replay(events)
    assert run.status == "stopped" and run.next_action == "fix the bug"
    assert [e.traceback for e in run.harness_errors] == ["Traceback ...\nKeyError: 'x'"]
    a = run.tasks["T2"].attempts[0]
    assert a.ended_by == "harness_error" and "KeyError" in a.error


def test_replay_keeps_how_an_attempt_ended_when_the_bug_comes_after_it():
    events = run1_events()[:14] + [  # T2 attempt 1 has ended (submitted)
        ev.HarnessError(run_id=R, task_id="T2", attempt=1, traceback="Traceback ..."),
    ]
    a = ev.replay(events).tasks["T2"].attempts[0]
    assert a.ended_by == "submitted" and a.error is None


def test_replay_puts_api_retries_among_the_attempts_steps():
    events = run1_events()[:9] + [M2_EVENTS[0]]
    assert ev.replay(events).tasks["T2"].attempts[0].steps[-1].type == "api_retry"


# ---------- Resume (D-029, D-033, D-034) ----------


def test_a_resume_sets_the_run_back_to_running():
    events = run1_events()[:9] + [
        ev.RunEnded(run_id=R, status="interrupted", reason="api down", next_action="resume"),
        ev.RunResumed(run_id=R, found="the run had ended interrupted: api down"),
    ]
    run = ev.replay(events)
    assert (run.status, run.reason, run.next_action) == ("running", None, None)
    assert [r.found for r in run.resumes] == ["the run had ended interrupted: api down"]
    assert ev.parse_event(events[-1].model_dump_json()) == events[-1]


def test_an_attempt_knows_its_submission_and_whether_it_counts():
    events = run1_events()[:9] + [
        ev.ToolCall(run_id=R, task_id="T2", attempt=1, turn=1, tool="submit", input={"files": ["a.py"]},
                    result="Submission received.", is_error=False, duration_s=0),
    ]
    a = ev.replay(events).tasks["T2"].attempts[0]
    assert a.submission == {"files": ["a.py"]}
    assert a.charged and a.started_at is not None
    for ended_by, charged in [("interrupted", True), ("api_unavailable", False), ("api_rejected", False)]:
        done = ev.replay(events + [ev.AttemptEnded(run_id=R, task_id="T2", attempt=1, ended_by=ended_by,
                                                   turns_used=1, elapsed_s=1)])
        assert done.tasks["T2"].attempts[0].charged is charged
