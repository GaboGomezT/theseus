"""One expert attempt (D-004, D-017, D-021), driven by a fake model: no API calls."""

import anthropic
import pytest

from harness.agent_loop import (REMOVE_WEB_SEARCH, TOOL_CHANGES_BETA, AttemptContext, ExpertConfig, Limits,
                                 run_attempt)
from harness.events import EventLog
from harness.tools import Toolbox
from tests.unit.fakes import (FakeClient, api_error, connection_error, paused, reply, search_failed, searched,
                              text_reply, tool_use)

SUBMIT = {"name": "submit", "description": "hand in", "input_schema": {"type": "object"}}


@pytest.fixture
def attempt(tmp_path):
    """Run one attempt against a fake model; returns (result, events, client)."""
    (tmp_path / "workspace").mkdir()

    def go(script, limits=Limits(), search_cap=0):
        client = FakeClient(script)
        log = EventLog(tmp_path / "run", "r1")
        expert = ExpertConfig(system_prompt="sys", submit_definition=SUBMIT, web_search_cap=search_cap)
        toolbox = Toolbox(tmp_path / "workspace", ["edit_file", "run_python", "read_file"])
        client.slept = []  # waits between API retries, recorded instead of slept
        result = run_attempt(client, AttemptContext(log, "r1", "T2", 1), expert, toolbox, "the brief", limits,
                             sleep=client.slept.append)
        return result, log.read(), client

    return go


def test_submit_ends_the_attempt_with_its_input_as_the_hand_in(attempt):
    result, events, _ = attempt([
        reply(tool_use("edit_file", {"path": "a.py", "old_str": "", "new_str": "print(1)"})),
        reply(tool_use("submit", {"files": ["a.py"]})),
    ])
    assert result.ended_by == "submitted"
    assert result.submission == {"files": ["a.py"]}
    assert result.turns_used == 2
    assert [e.type for e in events] == ["model_turn", "tool_started", "tool_call", "model_turn", "tool_call"]
    assert [e.tool for e in events if e.type == "tool_call"] == ["edit_file", "submit"]


def test_other_tools_in_the_submitting_turn_run_first(attempt, tmp_path):
    result, _, _ = attempt([
        reply(tool_use("edit_file", {"path": "a.py", "old_str": "", "new_str": "x"}, id="t1"),
              tool_use("submit", {"files": ["a.py"]}, id="t2")),
    ])
    assert result.ended_by == "submitted"
    assert (tmp_path / "workspace" / "a.py").read_text() == "x"


def test_turn_limit_ends_the_attempt(attempt):
    script = [reply(tool_use("run_python", {"path": "missing.py"}, id=f"t{i}")) for i in range(10)]
    result, events, _ = attempt(script, Limits(max_turns=3))
    assert result.ended_by == "turn_limit"
    assert result.turns_used == 3
    assert sum(e.type == "model_turn" for e in events) == 3


def test_timeout_ends_the_attempt_before_calling_the_model(attempt):
    result, events, client = attempt([], Limits(timeout_s=0))
    assert result.ended_by == "timeout"
    assert client.requests == []
    assert events == []


def test_api_timeout_counts_as_timeout(attempt):
    result, _, _ = attempt([anthropic.APITimeoutError(request=None)])
    assert result.ended_by == "timeout"


# ---------- Failure policy (D-028) ----------


def test_a_bug_is_raised_to_the_orchestrator_not_blamed_on_the_expert(attempt):
    with pytest.raises(RuntimeError, match="harness bug"):
        attempt([RuntimeError("harness bug")])


def test_the_sdks_own_retries_are_off(attempt):
    _, _, client = attempt([reply(tool_use("submit", {}))])
    assert client.options[0]["max_retries"] == 0


def test_an_overloaded_api_is_retried_by_our_code_and_each_retry_is_logged(attempt):
    result, events, client = attempt([api_error(529), api_error(529), reply(tool_use("submit", {}))])
    assert result.ended_by == "submitted"
    assert result.turns_used == 1  # retries don't use up turns
    assert [e.type for e in events] == ["api_retry", "api_retry", "model_turn", "tool_call"]
    first, second = events[:2]
    assert (first.turn, first.retry, first.wait_s) == (1, 1, 2)
    assert (second.retry, second.wait_s) == (2, 4)
    assert first.error.startswith("OverloadedError")
    assert first.traceback.startswith("Traceback") and "OverloadedError" in first.traceback  # D-032
    assert client.slept == [2, 4]


@pytest.mark.parametrize("error", [api_error(429), api_error(500), connection_error()],
                         ids=["rate-limited", "server-error", "network"])
def test_other_brief_problems_are_retried_too(attempt, error):
    result, events, _ = attempt([error, reply(tool_use("submit", {}))])
    assert result.ended_by == "submitted"
    assert events[0].type == "api_retry"


def test_when_retries_run_out_the_attempt_ends_as_api_unavailable(attempt):
    result, events, client = attempt([api_error(529)] * 5)
    assert result.ended_by == "api_unavailable"
    assert result.error.startswith("OverloadedError")
    assert "Traceback" in result.traceback
    assert client.slept == [2, 4, 8, 16]
    assert [e.type for e in events] == ["api_retry"] * 4


@pytest.mark.parametrize("status", [401, 400])
def test_a_refused_request_ends_the_attempt_at_once(attempt, status):
    result, events, client = attempt([api_error(status)])
    assert result.ended_by == "api_rejected"
    assert f"HTTP {status}" in result.error
    assert "Traceback" in result.traceback
    assert events == [] and client.slept == []


def test_a_retry_wait_that_would_outlast_the_budget_ends_as_timeout(attempt):
    result, events, client = attempt([api_error(529)], Limits(timeout_s=1))
    assert result.ended_by == "timeout"
    assert events == [] and client.slept == []


def test_a_tool_exception_is_logged_with_its_traceback(attempt):
    _, events, client = attempt([
        reply(tool_use("read_file", {"path": "missing.py"})),
        reply(tool_use("submit", {})),
    ])
    call = next(e for e in events if e.type == "tool_call")
    assert call.is_error and call.traceback.startswith("Traceback")
    sent_back = client.requests[1]["messages"][-1]["content"][0]["content"]
    assert sent_back.startswith("FileNotFoundError") and "Traceback" not in sent_back


def test_tool_errors_go_back_to_the_model_and_are_logged(attempt):
    result, events, client = attempt([
        reply(tool_use("run_python", {"path": "../escape.py"})),
        reply(tool_use("submit", {})),
    ])
    call = next(e for e in events if e.type == "tool_call")
    assert call.is_error
    assert "outside your workspace" in call.result
    sent_back = client.requests[1]["messages"][-1]["content"][0]
    assert sent_back["is_error"] is True


def test_tool_choice_is_auto_and_submit_is_offered(attempt):
    _, _, client = attempt([reply(tool_use("submit", {}))])
    request = client.requests[0]
    assert request["tool_choice"] == {"type": "auto"}  # "any" is rejected by the model (D-021)
    assert "submit" in [t["name"] for t in request["tools"]]
    assert request["messages"][0] == {"role": "user", "content": "the brief"}


def test_plain_text_reply_is_nudged_back_to_work_and_logged(attempt):
    result, events, client = attempt([text_reply(), reply(tool_use("submit", {"files": []}))])
    assert result.ended_by == "submitted"
    assert result.turns_used == 2
    assert [e.type for e in events] == ["model_turn", "nudge_sent", "model_turn", "tool_call"]
    assert "call submit" in client.requests[1]["messages"][-1]["content"]


def test_nudges_are_bounded_by_the_turn_limit(attempt):
    result, events, _ = attempt([text_reply() for _ in range(10)], Limits(max_turns=4))
    assert result.ended_by == "turn_limit"
    assert sum(e.type == "nudge_sent" for e in events) == 4


# ---------- Write-ahead intent for edits (D-035) ----------


def test_an_edits_intent_is_logged_before_the_file_is_written(attempt, tmp_path):
    (tmp_path / "workspace" / "a.py").write_text("x = 1\n")
    _, events, _ = attempt([
        reply(tool_use("edit_file", {"path": "a.py", "old_str": "x = 1", "new_str": "x = 2"})),
        reply(tool_use("edit_file", {"path": "b.py", "old_str": "", "new_str": "new"})),
        reply(tool_use("edit_file", {"path": "a.py", "old_str": "missing", "new_str": "y"})),  # fails validation
        reply(tool_use("submit", {})),
    ])
    started = [e for e in events if e.type == "tool_started"]
    assert [(e.path, e.before) for e in started] == [("a.py", "x = 1\n"), ("b.py", None)]  # none for the failed edit
    from harness.tools import sha256
    assert started[0].after_sha256 == sha256("x = 2\n")
    assert [e.type for e in events[:3]] == ["model_turn", "tool_started", "tool_call"]


def test_a_fetched_page_is_logged_before_its_tool_call(tmp_path, monkeypatch):
    """D-040: the log names every page a web finding may quote. The fetch itself is tested in test_tools."""
    (tmp_path / "research").mkdir()

    def fake_fetch(self, input, fetched=None):
        fetched(input["url"], "abc123", tmp_path / "web" / "abc123.txt")
        return "page text"

    monkeypatch.setattr(Toolbox, "fetch_url", fake_fetch)
    log = EventLog(tmp_path / "run", "r1")
    toolbox = Toolbox(tmp_path / "research", ["fetch_url"], web_dir=tmp_path / "web")
    client = FakeClient([reply(tool_use("fetch_url", {"url": "https://example.com"})), reply(tool_use("submit", {}))])
    run_attempt(client, AttemptContext(log, "r1", "T1", 1), ExpertConfig("sys", SUBMIT), toolbox, "brief", Limits())

    events = log.read()
    assert [e.type for e in events[:3]] == ["model_turn", "web_fetched", "tool_call"]
    assert (events[1].url, events[1].sha256, events[1].task_id) == ("https://example.com", "abc123", "T1")


# ---------- Web search, capped per attempt (D-044) ----------


def test_without_a_cap_there_is_no_web_search_and_no_beta(attempt):
    _, _, client = attempt([reply(tool_use("submit", {}))])
    assert "web_search" not in [t["name"] for t in client.requests[0]["tools"]]
    assert "betas" not in client.requests[0]


def test_search_is_declared_once_with_the_cap_as_the_providers_limit(attempt):
    _, _, client = attempt([reply(*searched("q1")), reply(tool_use("submit", {}))], search_cap=5)
    search = [t for t in client.requests[0]["tools"] if t["name"] == "web_search"]
    assert search == [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]
    assert client.requests[0]["betas"] == [TOOL_CHANGES_BETA]
    assert client.requests[0]["tools"] == client.requests[1]["tools"]


def test_each_search_is_logged_with_its_query_and_result_urls(attempt):
    _, events, _ = attempt([reply(*searched("order codes", urls=("https://a.io", "https://b.io"))),
                            reply(tool_use("submit", {}))], search_cap=5)
    search = next(e for e in events if e.type == "tool_call" and e.tool == "web_search")
    assert search.input == {"query": "order codes"}
    assert search.result == "2 results: https://a.io, https://b.io"
    assert not search.is_error


def test_reaching_the_cap_removes_search_with_an_appended_message_not_a_tools_edit(attempt):
    script = [reply(*searched("q1", id="s1"), tool_use("read_file", {"path": "x"}, id="t1")),
              reply(*searched("q2", id="s2"), tool_use("read_file", {"path": "x"}, id="t2")),
              reply(tool_use("read_file", {"path": "x"}, id="t3")),
              reply(tool_use("submit", {}))]
    _, events, client = attempt(script, search_cap=2)
    after_cap = client.requests[2]["messages"]
    assert after_cap[-1] == REMOVE_WEB_SEARCH            # last, so it sits right before the next reply
    assert REMOVE_WEB_SEARCH not in client.requests[1]["messages"]
    assert client.requests[3]["messages"].count(REMOVE_WEB_SEARCH) == 1  # appended once
    assert all(r["tools"] == client.requests[0]["tools"] for r in client.requests)
    removed = [e for e in events if e.type == "tool_removed"]
    assert len(removed) == 1 and removed[0].turn == 2 and "2/2" in removed[0].reason


def test_a_failed_search_is_logged_as_an_error_and_not_counted(attempt):
    script = [reply(*search_failed("q1"), tool_use("read_file", {"path": "x"})),
              reply(tool_use("submit", {}))]
    _, events, client = attempt(script, search_cap=1)
    search = next(e for e in events if e.type == "tool_call" and e.tool == "web_search")
    assert search.is_error and "max_uses_exceeded" in search.result
    assert REMOVE_WEB_SEARCH not in client.requests[1]["messages"]
    assert not any(e.type == "tool_removed" for e in events)


def test_a_paused_turn_is_sent_back_as_is_without_a_nudge(attempt):
    _, events, client = attempt([paused(*searched("q1")), reply(tool_use("submit", {}))], search_cap=5)
    resumed = client.requests[1]["messages"]
    assert resumed[-1]["role"] == "assistant"            # no user message added after the pause
    assert not any(e.type == "nudge_sent" for e in events)


def test_search_is_not_removed_while_the_server_is_paused(attempt):
    script = [paused(*searched("q1")), reply(tool_use("read_file", {"path": "x"})), reply(tool_use("submit", {}))]
    _, events, client = attempt(script, search_cap=1)
    assert REMOVE_WEB_SEARCH not in client.requests[1]["messages"]
    assert client.requests[2]["messages"][-1] == REMOVE_WEB_SEARCH
    assert [e.turn for e in events if e.type == "tool_removed"] == [2]


def test_a_search_result_after_a_pause_is_logged_with_its_query(attempt):
    call, result = searched("order codes")
    _, events, _ = attempt([paused(call), reply(result, tool_use("submit", {}))], search_cap=5)
    search = next(e for e in events if e.type == "tool_call" and e.tool == "web_search")
    assert search.input == {"query": "order codes"} and search.turn == 2


def test_after_a_nudge_our_count_still_removes_search_at_the_cap(attempt):
    # A nudge is a plain user message, which resets the provider's own count: only ours holds.
    script = [reply(*searched("q1", id="s1"), tool_use("read_file", {"path": "x"})),
              text_reply("thinking out loud"),
              reply(*searched("q2", id="s2"), tool_use("read_file", {"path": "x"})),
              reply(tool_use("submit", {}))]
    _, events, client = attempt(script, search_cap=2)
    assert client.requests[2]["messages"][-1]["content"].startswith("You haven't called submit")
    assert client.requests[3]["messages"][-1] == REMOVE_WEB_SEARCH
    assert [e.turn for e in events if e.type == "tool_removed"] == [3]


# ---------- Delegated tools (D-051) ----------

RESEARCH_DEF = {"name": "research", "description": "ask", "input_schema": {"type": "object"}}


def test_a_delegated_tool_is_offered_handled_by_its_handler_and_logged(tmp_path):
    import time as clock
    (tmp_path / "ws").mkdir()
    client = FakeClient([reply(tool_use("research", {"question": "q"}, id="r")), reply(tool_use("submit", {}))])
    log = EventLog(tmp_path / "run", "r1")
    asked = []

    def handler(inp):
        asked.append(inp["question"])
        clock.sleep(0.3)  # a slow sub-task: its own limits apply, not the caller's
        return '{"answer": "a"}', False

    result = run_attempt(client, AttemptContext(log, "r1", "T1", 1), ExpertConfig("sys", SUBMIT),
                         Toolbox(tmp_path / "ws", []), "brief", Limits(timeout_s=0.2),
                         delegated={"research": (RESEARCH_DEF, handler)})
    assert result.ended_by == "submitted"  # the 0.3 s inside research didn't use up the 0.2 s budget
    assert asked == ["q"]
    assert "research" in [t["name"] for t in client.requests[0]["tools"]]
    call = next(e for e in log.read() if e.type == "tool_call" and e.tool == "research")
    assert call.result == '{"answer": "a"}' and not call.is_error
