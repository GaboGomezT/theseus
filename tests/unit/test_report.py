"""Readable run report (chunk 4): shows what M1's record must show."""

from harness.events import replay
from harness.report import render_run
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
