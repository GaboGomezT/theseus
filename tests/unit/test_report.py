"""Readable run report (chunk 4): shows what M1's record must show."""

from harness.events import replay
import pytest

from harness.report import render_run, render_trail
from harness import events as ev
from tests.unit.test_events import R, run1_events


def test_report_shows_brief_evidence_feedback_and_reasons():
    text = render_run(replay(run1_events()))
    assert "Run r1 · filter_orders · COMPLETED: all tasks accepted" in text
    assert "T2 · implementer · after T1 · ACCEPTED: accepted on attempt 2/3" in text
    assert "⚠ FAULT INJECTED: drop-criterion: C2 removed" in text
    assert "| brief without C2" in text                  # the brief
    assert "Audit: REJECT · failed: C2" in text
    assert "evidence: returned 3, expected 5" in text     # the auditor's evidence
    assert "feedback sent to retry:" in text              # the feedback injected into the retry
    assert "| brief + You missed C2" in text              # ... visible inside attempt 2's brief
    assert "Tests written: 2 in test_filter_orders.py · covers C1, C2" in text


def test_report_summarizes_steps_by_default_and_lists_them_on_request():
    run = replay(run1_events())
    assert "Steps: 1 model turn; tools: edit_file×1; nudges: 1" in render_run(run)
    detailed = render_run(run, show_steps=True)
    assert "[turn 1] tool edit_file" in detailed
    assert "[turn 2] NUDGE" in detailed


def test_report_shows_run_next_action_harness_errors_retries_and_tool_tracebacks():  # D-028
    events = run1_events()[:12] + [  # T2 attempt 1 is running, after an edit_file call
        ev.ToolCall(run_id=R, task_id="T2", attempt=1, turn=2, tool="read_file", input={}, result="FileNotFoundError: x",
                    is_error=True, duration_s=0.1, traceback="Traceback (most recent call last):\nFileNotFoundError: x"),
        ev.ApiRetry(run_id=R, task_id="T2", attempt=1, turn=3, retry=1, error="OverloadedError: 529", wait_s=2,
                    traceback="Traceback (most recent call last):\nanthropic.OverloadedError: 529"),
        ev.HarnessError(run_id=R, task_id="T2", attempt=1, traceback="Traceback (most recent call last):\nKeyError: 'x'"),
        ev.RunEnded(run_id=R, status="stopped", reason="harness error", next_action="Fix the bug, then resume."),
    ]
    run = replay(events)
    text = render_run(run)
    assert "NEXT ACTION: Fix the bug, then resume." in text
    assert "HARNESS ERROR in T2 attempt 1:" in text and "  ! KeyError: 'x'" in text
    assert "a bug in the harness cut this attempt short" in text
    assert "tool errors: 1" in text and "API retries: 1" in text
    detailed = render_run(run, show_steps=True)
    assert "[turn 3] API RETRY 1 after OverloadedError: 529; waited 2s" in detailed
    assert "      ! FileNotFoundError: x" in detailed
    assert "      ! anthropic.OverloadedError: 529" in detailed


def test_report_shows_resumes_and_attempts_that_dont_count():  # D-029, D-034
    events = run1_events()[:9] + [
        ev.AttemptEnded(run_id=R, task_id="T2", attempt=1, ended_by="api_unavailable", turns_used=1, elapsed_s=1,
                        error="OverloadedError: 529"),
        ev.RunEnded(run_id=R, status="interrupted", reason="api down", next_action="resume"),
        ev.RunResumed(run_id=R, found="the run had ended interrupted: api down"),
    ]
    text = render_run(replay(events))
    assert "RESUMED: the run had ended interrupted: api down" in text
    assert "Attempt 1/3 · implementer · api_unavailable · not counted" in text


def test_report_shows_an_unfinished_attempt_by_what_its_steps_say():  # D-029
    events = run1_events()[:12] + [  # T2 attempt 1: one model turn, one edit, then the process died
        ev.ToolCall(run_id=R, task_id="T2", attempt=1, turn=1, tool="submit", input={"files": ["a.py"]},
                    result="Submission received.", is_error=False, duration_s=0),
    ]
    text = render_run(replay(events))
    assert "Attempt 1/3 · implementer · UNFINISHED (submit logged) · 1 turn so far" in text


# ---------- Per-expert log trail (D-031) ----------


def numbered(events):
    return [e.model_copy(update={"seq": i}) for i, e in enumerate(events, 1)]


def test_trail_keeps_only_that_experts_events_in_order_each_labelled():
    events = numbered(run1_events())
    trail = render_trail(events, "implementer").splitlines()
    assert trail[0] == "Log trail · implementer · run r1 (filter_orders) · tasks T2"
    body = [line.split(maxsplit=2)[2] for line in trail[1:]]  # drop "#seq time"
    assert body[0].startswith("T2/a1       attempt started")
    assert body[1].startswith("T2/a1       ⚠ FAULT drop-criterion: C2 removed")
    assert body[2].startswith("T2/a1/t1    model (tool_use")
    assert body[3].startswith("T2/a1/t1    tool edit_file ok")
    assert "T2/a1       audit: reject, failed C2" in body
    assert body[-2] == "T2/a2       task accepted: accepted on attempt 2/3"
    assert body[-1] == "run         run ended completed: all tasks accepted"
    assert not any("T1" in line for line in body)


def test_trail_prints_tracebacks_under_their_lines():
    events = numbered(run1_events()[:12] + [
        ev.ToolCall(run_id=R, task_id="T2", attempt=1, turn=2, tool="read_file", input={}, result="FileNotFoundError: x",
                    is_error=True, duration_s=0.1, traceback="Traceback (most recent call last):\nFileNotFoundError: x"),
        ev.ApiRetry(run_id=R, task_id="T2", attempt=1, turn=3, retry=1, error="OverloadedError: 529", wait_s=2,
                    traceback="Traceback (most recent call last):\nanthropic.OverloadedError: 529"),
        ev.HarnessError(run_id=R, task_id="T2", attempt=1, traceback="Traceback (most recent call last):\nKeyError: 'x'"),
    ])
    trail = render_trail(events, "implementer")
    assert "tool read_file ERROR" in trail and "      ! FileNotFoundError: x" in trail
    assert "API retry 1 after OverloadedError: 529; waiting 2s" in trail
    assert "      ! anthropic.OverloadedError: 529" in trail
    assert "HARNESS ERROR" in trail and "      ! KeyError: 'x'" in trail


def test_trail_rejects_an_unknown_role():
    with pytest.raises(ValueError, match="choose from implementer, test_writer"):
        render_trail(numbered(run1_events()), "planner")


def test_report_and_trail_show_when_web_search_was_removed():  # D-044
    events = run1_events()[:12] + [
        ev.ToolCall(run_id=R, task_id="T2", attempt=1, turn=2, tool="web_search", input={"query": "q"},
                    result="1 results: https://a.io", is_error=False, duration_s=0.0),
        ev.ToolRemoved(run_id=R, task_id="T2", attempt=1, turn=2, tool="web_search",
                       reason="search cap reached: 5/5 searches this attempt"),
    ]
    run = replay(events)
    detailed = render_run(run, show_steps=True)
    assert "[turn 2] tool web_search" in detailed
    assert "[turn 2] web_search REMOVED: search cap reached: 5/5" in detailed
    assert "web_search removed: search cap reached" in render_trail(numbered(events), "implementer")
