"""The orchestrator agent you chat with (D-056), with a scripted fake model for the chat and another
for the run. The run works in a background thread; every wait here has a timeout."""

import threading
import time

from harness import events as ev
from harness.orchestrator import Orchestrator, Scenario
from harness.session import Session, progress_line
from tests.scenarios.filter_orders import scenario as filter_orders
from tests.unit.fakes import FakeClient, api_error, reply, text_reply, tool_use
from tests.unit.test_m3_flow import ANSWER, FULL, UNITS, spec, submit, swept


def session(tmp_path, chat, run=()):
    out = []
    s = Session(FakeClient(chat), filter_orders, runs_root=tmp_path, run_client=lambda: FakeClient(run),
                out=out.append, sleep=lambda s: None)
    return s, out


def until(condition, timeout=10.0):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def call(name, **inp):
    return reply(tool_use(name, inp, id=name))


def test_a_run_from_the_chat_waits_for_the_users_review_then_completes_and_is_accepted(tmp_path):
    chat = [call("start_run", task=""), text_reply("Started."),
            call("review", decision="approved", corrections=""), text_reply("Please confirm Q1."),  # a notice turn
            call("review", decision="approved", corrections=""), text_reply("Sent."),
            call("accept_result"), text_reply("Accepted.")]
    s, out = session(tmp_path, chat, FULL)
    s.respond("Build the filter, please", from_user=True)
    until(lambda: s.orch.state().awaiting_review is not None)
    kind, notice = s.inbox.get(timeout=5)
    assert kind == "notice" and "Q1: Does P mean paid? → resolved: Yes" in notice
    prd = s.orch.run_dir / "prd.md"
    threading.Thread(target=s.print_progress, daemon=True).start()  # as serve() does
    until(lambda: "----- end of PRD -----" in "".join(out))  # printed for the user, in full
    assert prd.read_text().rstrip() in "".join(out)
    assert "The full PRD, at " in notice and f"{prd.parent.name}/prd.md:" in notice and prd.read_text()[:200] in notice

    s.respond(notice, from_user=False)  # the agent can't approve on its own
    refused = s.messages[-2]["content"][0]
    assert refused["is_error"] and "Only the user can decide a review" in refused["content"]

    s.respond("Yes, P is paid. Confirmed.", from_user=True)
    s.thread.join(timeout=10)
    state = s.orch.state()
    assert state.status == "completed", state.reason
    [review] = state.reviews
    assert (review.by, review.decision, review.reason) == ("user", "approved", "Yes, P is paid. Confirmed.")

    s.respond("Looks good, I accept it.", from_user=True)
    result = s.orch.state().reviews[-1]
    assert (result.gate, result.task_id, result.by) == ("result", "T4", "user")
    assert "Started." in "".join(out)


def test_a_correction_in_the_chat_reaches_the_analyst_in_the_users_words(tmp_path):
    chat = [call("start_run", task="only paid orders matter"), text_reply("Started."),
            call("review", decision="changes_requested", corrections="Q1: P is not paid"), text_reply("Sent."),
            call("review", decision="approved", corrections=""), text_reply("Sent.")]
    run = FULL[:4] + FULL[2:]  # the analyst's PRD and its sweep, twice, then the rest
    s, _ = session(tmp_path, chat, run)
    s.respond("Build it", from_user=True)
    assert "The user's request: only paid orders matter" in s.orch.scenario.goal
    until(lambda: s.orch.state().awaiting_review is not None)
    s.respond("No, P is not paid.", from_user=True)
    until(lambda: (r := s.orch.state().awaiting_review) is not None and r.attempt == 2)
    s.respond("Now it's right.", from_user=True)
    s.thread.join(timeout=10)
    state = s.orch.state()
    assert state.status == "completed", state.reason
    assert "Q1: P is not paid (the user said: 'No, P is not paid.')" in state.tasks["T1"].attempts[1].brief


def test_research_from_the_chat_runs_in_the_sessions_own_record(tmp_path):
    chat = [call("research", question="What statuses exist?"), *submit(ANSWER), text_reply("P and paid.")]
    s, _ = session(tmp_path, chat)
    s.respond("What statuses are in the data?", from_user=True)
    result = s.messages[-2]["content"][0]
    assert not result["is_error"] and '"research": "Q.R1"' in result["content"]
    q = s.questions.state()
    assert q.tasks["Q.R1"].status == "accepted" and q.tasks["Q.R1"].parent == "Q"
    assert q.tasks["Q.R1"].attempts[0].brief.startswith("The user asks:\nWhat statuses exist?")
    assert s.orch is None  # no run was started or written to


def test_research_reads_what_the_run_has_built(tmp_path):
    orch = Orchestrator(FakeClient(FULL), Scenario.load(filter_orders, "end-to-end"), runs_root=tmp_path, run_id="r1",
                        sleep=lambda s: None)
    orch.run()
    chat = [call("research", question="How is P handled in the code?"), *submit(ANSWER), text_reply("ok")]
    s, _ = session(tmp_path, chat)
    s.orch = orch
    s.respond("How does the code handle P?", from_user=True)
    folder = s.questions.run_dir / "research" / "Q.R1"
    assert (folder / "U1" / "workspace" / "filter_orders.py").exists() and (folder / "prd.md").exists()
    assert not (folder / "audit").exists()


def test_a_change_request_from_the_chat_reenters_the_finished_run(tmp_path):
    orch = Orchestrator(FakeClient(FULL + swept(spec()) + UNITS), Scenario.load(filter_orders, "end-to-end"),
                        runs_root=tmp_path, run_id="r1", sleep=lambda s: None)
    orch.run()
    chat = [call("request_change", phase="spec", change="sort by id"), text_reply("Sent to the spec.")]
    s, _ = session(tmp_path, chat)
    s.orch = orch
    s.respond("Please sort the results by id.", from_user=True)
    s.thread.join(timeout=10)
    state = orch.state()
    assert state.status == "completed", state.reason
    [cr] = state.changes
    assert cr.phase == "spec" and cr.text == "sort by id (the user said: 'Please sort the results by id.')"
    assert state.tasks["T6"].status == "accepted"


def test_actions_that_need_the_user_or_a_finished_run_are_refused(tmp_path):
    s, _ = session(tmp_path, [])
    assert s.call("review", {"decision": "approved", "corrections": ""}) == ("No review is pending.", True)
    assert s.call("request_change", {"phase": "prd", "change": "x"}) == ("No run yet.", True)
    assert s.call("accept_result", {}) == ("There's no completed run to accept.", True)
    assert s.call("show", {"what": "prd", "detail": ""}) == ("No run yet.", True)


def test_a_failed_chat_turn_leaves_the_session_working(tmp_path):
    s, out = session(tmp_path, [api_error(529), text_reply("Hello.")])
    s.respond("hi", from_user=True)
    assert s.messages == [] and "the model call failed: OverloadedError" in "".join(out)
    s.respond("hi again", from_user=True)
    assert [m["role"] for m in s.messages] == ["user", "assistant"]


def test_serve_answers_each_line_and_ends_on_exit(tmp_path):
    s, out = session(tmp_path, [text_reply("Hello! Describe a task.")])
    s.serve(["hi\n", "exit\n", "never read\n"])
    assert "Hello! Describe a task." in "".join(out)
    assert len(s.messages) == 2


def test_progress_lines_name_the_task_and_what_happened():
    assert progress_line(ev.TaskAccepted(run_id="r", task_id="T2", attempt=2, reason="accepted on attempt 2/3")) \
        == "T2 accepted (accepted on attempt 2/3)"
    assert progress_line(ev.ModelTurn(run_id="r", task_id="T2", attempt=1, turn=1, text="", stop_reason=None,
                                      input_tokens=1, output_tokens=1, duration_s=0.1)) is None


def test_reopening_a_run_that_waits_for_a_review_tells_the_agent_and_takes_the_answer(tmp_path):
    first, _ = session(tmp_path, [call("start_run", task=""), text_reply("Started.")], FULL)
    first.respond("Build it", from_user=True)
    until(lambda: first.orch.state().awaiting_review is not None)  # then this session goes away

    chat = [call("review", decision="approved", corrections=""), text_reply("Sent.")]
    s, _ = session(tmp_path, chat, FULL[4:])  # the rest of the run, after the PRD
    assert s.attach(first.orch.run_dir).endswith("running")
    kind, notice = s.inbox.get(timeout=5)
    assert kind == "notice" and "waiting for the user's review of the PRD (T1 attempt 1)" in notice
    s.respond("Confirmed.", from_user=True)
    s.thread.join(timeout=10)
    state = s.orch.state()
    assert state.status == "completed", state.reason
    assert len([e for e in s.orch.log.read() if isinstance(e, ev.ReviewRequested)]) == 1


def test_missing_credentials_say_what_to_do_instead_of_crashing(tmp_path):
    import anthropic
    s, out = session(tmp_path, [anthropic.CredentialsError("Credentials file not found")])
    s.respond("hi", from_user=True)
    assert "set ANTHROPIC_API_KEY" in "".join(out) and s.messages == []
