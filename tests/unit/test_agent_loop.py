"""One expert attempt (D-004, D-017, D-021), driven by a fake model: no API calls."""

from types import SimpleNamespace as NS

import anthropic
import pytest

from harness.agent_loop import AttemptContext, ExpertConfig, Limits, run_attempt
from harness.events import EventLog
from harness.tools import Toolbox

SUBMIT = {"name": "submit", "description": "hand in", "input_schema": {"type": "object"}}


def tool_use(name, input, id="tu"):
    return NS(type="tool_use", name=name, input=input, id=id)


def reply(*blocks):
    return NS(content=list(blocks), stop_reason="tool_use", usage=NS(input_tokens=10, output_tokens=5))


class FakeClient:
    """Plays back scripted replies (or raises scripted exceptions) and records each request."""

    def __init__(self, script):
        self.script = iter(script)
        self.requests = []
        self.messages = self

    def with_options(self, **kwargs):
        return self

    def create(self, **kwargs):
        # Snapshot: the loop keeps appending to the same conversation list after this call.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        item = next(self.script)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def attempt(tmp_path):
    """Run one attempt against a fake model; returns (result, events, client)."""
    (tmp_path / "workspace").mkdir()

    def go(script, limits=Limits()):
        client = FakeClient(script)
        log = EventLog(tmp_path / "run", "r1")
        expert = ExpertConfig(system_prompt="sys", submit_definition=SUBMIT)
        toolbox = Toolbox(tmp_path / "workspace", ["edit_file", "run_python"])
        result = run_attempt(client, AttemptContext(log, "r1", "T2", 1), expert, toolbox, "the brief", limits)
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
    assert [e.type for e in events] == ["model_turn", "tool_call", "model_turn", "tool_call"]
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


def test_unexpected_exception_ends_as_error_with_traceback(attempt):
    result, _, _ = attempt([RuntimeError("API exploded")])
    assert result.ended_by == "error"
    assert "Traceback" in result.error
    assert "RuntimeError: API exploded" in result.error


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


def text_reply(text="I'm done"):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=NS(input_tokens=1, output_tokens=1))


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
