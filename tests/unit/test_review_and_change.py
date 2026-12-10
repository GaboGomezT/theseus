"""M6 on the harness side (D-056): the PRD gate waits for the user, the user's decisions travel in
every later brief and sweep, and a change request re-enters the flow at its phase."""

import pytest

from harness import events as ev
from harness.orchestrator import NotResumable, Orchestrator, Scenario
from tests.scenarios.expectations import check
from tests.scenarios.filter_orders import scenario as filter_orders
from tests.unit.fakes import FakeClient, SimulatedCrash
from tests.unit.test_m3_flow import ANALYST_WITH_RESEARCH, FULL, PRD, UNITS, spec, swept


def orchestrator(tmp_path, script, reviewer=None, on_event=None):
    return Orchestrator(FakeClient(script), Scenario.load(filter_orders, "end-to-end"), runs_root=tmp_path,
                        run_id="r1", sleep=lambda s: None, reviewer=reviewer, on_event=on_event)


class Reviewer:
    """Answers each review request in turn, and keeps what it was asked."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def __call__(self, request):
        self.asked.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def test_the_run_waits_for_the_users_review_and_logs_their_words(tmp_path):
    reviewer = Reviewer(("approved", "Looks right, P is paid."))
    state = orchestrator(tmp_path, FULL, reviewer).run()
    assert state.status == "completed", state.reason
    [asked] = reviewer.asked
    assert (asked.task_id, asked.attempt, asked.to_confirm) == ("T1", 1, ["Q1: Does P mean paid? → resolved: Yes"])
    [review] = state.reviews
    assert (review.by, review.decision, review.reason, review.attempt) == ("user", "approved", "Looks right, P is paid.", 1)
    assert state.awaiting_review is None


def test_a_correction_at_the_review_sends_the_prd_back_with_the_users_words(tmp_path):
    reviewer = Reviewer(("changes_requested", "Also exclude refunded orders from 'paid'."), ("approved", "ok"))
    script = ANALYST_WITH_RESEARCH + swept(PRD) + swept(spec()) + UNITS
    orch = orchestrator(tmp_path, script, reviewer)
    state = orch.run()
    assert state.status == "completed", state.reason
    t1 = state.tasks["T1"]
    assert [a.n for a in t1.attempts] == [1, 2] and t1.reopens[0].by == "review of T1 attempt 1"
    assert "Decisions by the user (they override the task where they differ):\n- At the PRD review (T1 attempt 1): " \
           "Also exclude refunded orders from 'paid'." in t1.attempts[1].brief
    assert "Also exclude refunded orders" in state.tasks["T2"].attempts[0].brief
    assert [a.attempt for a in reviewer.asked] == [1, 2]
    sweep_brief = state.tasks["T2.A1"].attempts[0].brief
    assert '"user_decisions"' in sweep_brief


def test_a_pending_review_is_not_auto_approved_by_a_plain_resume(tmp_path):
    with pytest.raises(SimulatedCrash):  # the process dies while the run waits for the user
        orchestrator(tmp_path, FULL, Reviewer(SimulatedCrash())).run()
    state = orchestrator(tmp_path, []).resume()
    assert state.status == "interrupted" and "awaiting the user's review" in state.reason
    assert "main.py chat --run" in state.next_action
    assert state.awaiting_review.attempt == 1 and state.reviews == []

    reviewer = Reviewer(("approved", "fine"))
    state = orchestrator(tmp_path, swept(spec()) + UNITS, reviewer).resume()
    assert state.status == "completed", state.reason
    requests = [e for e in orchestrator(tmp_path, []).log.read() if isinstance(e, ev.ReviewRequested)]
    assert len(requests) == 1  # the same request, answered; not asked twice


def test_a_change_request_reenters_at_its_phase_and_rebuilds_only_what_follows(tmp_path):
    orch = orchestrator(tmp_path, FULL + swept(spec()) + UNITS)
    assert orch.run().status == "completed"
    state = orch.change("spec", "Results must be sorted by id.")
    assert state.status == "completed", state.reason
    assert [c.change_id for c in state.changes] == ["CR1"]
    assert len(state.tasks["T1"].attempts) == 1          # upstream of the change: untouched
    assert [t.status for t in (state.tasks["T3"], state.tasks["T4"])] == ["superseded", "superseded"]
    assert state.tasks["T6"].status == "accepted" and state.tasks["T6"].folder == "U1.2/workspace"
    t2 = state.tasks["T2"]
    assert t2.reopens[0].by == "CR1" and "Change request CR1 (spec): Results must be sorted by id." in t2.attempts[1].brief
    assert check(state, filter_orders.VARIANTS["end-to-end"]["expected"], tmp_path / "r1") == []


def test_a_change_is_refused_while_the_run_is_working(tmp_path):
    orch = orchestrator(tmp_path, [])
    orch.emit(ev.RunStarted, scenario="filter_orders:end-to-end", max_attempts=3, max_turns=30, timeout_s=300,
              faults=[])
    with pytest.raises(NotResumable, match="still working"):
        orch.change("prd", "x")


def test_the_listener_hears_every_event_once_it_is_on_disk(tmp_path):
    heard = []
    orchestrator(tmp_path, FULL, on_event=heard.append).run()
    on_disk = orchestrator(tmp_path, []).log.read()
    assert [e.seq for e in heard] == [e.seq for e in on_disk]
