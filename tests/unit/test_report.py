"""Readable run report (chunk 4): shows what M1's record must show."""

from harness.events import replay
from harness.report import render_run
from tests.unit.test_events import run1_events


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
