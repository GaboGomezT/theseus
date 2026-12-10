"""The terminal view (D-058): the board the user follows is rebuilt from events alone."""

from harness import events as ev
from harness.orchestrator import Orchestrator, Scenario
from harness.ui import Board, PlainView, markdown_blocks
from tests.scenarios.filter_orders import scenario as filter_orders
from tests.unit.fakes import FakeClient
from tests.unit.test_m3_flow import FULL, UNITS, spec, swept


def board_after(events, upto=None):
    b, lines = Board(), []
    for e in events:
        lines += b.apply(e)
        if upto and upto(e):
            break
    return b, lines


def run_events(tmp_path, script, change=None):
    orch = Orchestrator(FakeClient(script), Scenario.load(filter_orders, "end-to-end"), runs_root=tmp_path,
                        run_id="r1", sleep=lambda s: None)
    orch.run()
    if change:
        orch.change(*change)
    return orch.log.read()


def bar(b):
    return " ▸ ".join(f"{label}:{state}" for label, state in b.bar())


def test_the_phase_bar_follows_the_flow_to_done(tmp_path):
    events = run_events(tmp_path, FULL)
    b, _ = board_after(events, upto=lambda e: isinstance(e, ev.AttemptStarted) and e.expert == "architect")
    assert bar(b) == "PRD:done ▸ Review:done ▸ Spec:active ▸ Build:pending ▸ Done:pending"
    b, _ = board_after(events, upto=lambda e: isinstance(e, ev.AttemptStarted) and e.expert == "test_writer")
    assert bar(b) == "PRD:done ▸ Review:done ▸ Spec:done ▸ Build 0/1:active ▸ Done:pending"
    b, lines = board_after(events)
    assert bar(b) == "PRD:done ▸ Review:done ▸ Spec:done ▸ Build 1/1:done ▸ Done:done"
    assert b.status() is None


def test_each_outcome_is_one_line_with_sub_tasks_indented_under_their_caller(tmp_path):
    _, lines = board_after(run_events(tmp_path, FULL))
    shown = [(l.kind, l.indent, l.text.split(" · ")[0]) for l in lines]
    assert shown[:3] == [("dim", 1, "↳ research: What statuses exist?"), ("dim", 1, "↳ audit sweep: passed"),
                         ("ok", 0, "PRD (T1)")]
    assert ("ok", 0, "Spec (T2)") in shown and ("ok", 0, "Tests U1 (T3)") in shown and ("ok", 0, "Code U1 (T4)") in shown
    assert shown[-1] == ("ok", 0, "run completed")


def test_a_change_steps_the_bar_back_and_drops_superseded_units(tmp_path):
    events = run_events(tmp_path, FULL + swept(spec()) + UNITS, change=("spec", "sort by id"))
    b, _ = board_after(events, upto=lambda e: isinstance(e, ev.TaskSuperseded))
    assert bar(b).startswith("PRD:done ▸ Review:done ▸ Spec:active ▸ Build")
    b, lines = board_after(events)
    assert bar(b) == "PRD:done ▸ Review:done ▸ Spec:done ▸ Build 1/1:done ▸ Done:done"   # U1 counted once
    assert any(l.kind == "retry" and l.text.startswith("change CR1 → spec") for l in lines)
    assert any(l.kind == "retry" and l.text.startswith("Spec (T2) reopened by CR1") for l in lines)


def test_the_running_task_shows_in_the_status_with_its_caller(tmp_path):
    events = run_events(tmp_path, FULL)
    b, _ = board_after(events, upto=lambda e: isinstance(e, ev.AttemptStarted) and e.task_id == "T1.R1")
    assert b.status().startswith("research for PRD · researcher · attempt 1 · 0:0")


def test_streamed_markdown_prints_whole_blocks_and_never_splits_a_code_fence():
    assert markdown_blocks("One.\n\nTwo") == ("One.\n\n", "Two")
    assert markdown_blocks("```py\nx = 1\n\ny = 2") == ("", "```py\nx = 1\n\ny = 2")
    assert markdown_blocks("```py\nx = 1\n\ny = 2\n```\n\nAfter") == ("```py\nx = 1\n\ny = 2\n```\n\n", "After")


def test_the_plain_view_prints_what_it_always_did():
    out = []
    v = PlainView(out.append)
    v.event(ev.TaskAccepted(run_id="r", task_id="T1", attempt=1, reason="accepted on attempt 1/3"))
    v.event(ev.ResultWritten(run_id="r", files=["a.py"], by="auto"))
    assert "".join(out) == "  · T1 accepted (accepted on attempt 1/3)\n  · wrote a.py\n"


def test_a_rejection_shows_its_first_problem_not_the_feedback_heading():
    b = Board()
    [line] = b.apply(ev.AuditCompleted(run_id="r", task_id="T1", attempt=1, verdict="reject", evidence=[],
                                       feedback="The auditor (T1.A1) found problems in your prd:\n- R2 cites F1, which says nothing about digits"))
    assert line.text == "T1 attempt 1 rejected: R2 cites F1, which says nothing about digits"
