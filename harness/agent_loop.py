"""One expert attempt: the model ↔ tools loop, bounded and fully logged.

Hand-written loop (D-001), same shape as the original main.py: call the model, run the
tools it asks for, send the results back, repeat. What's new:

- Ends only on `submit` (D-017), the turn limit, the timeout (D-004), or an error.
- A reply without any tool call gets a logged nudge back (D-021): this model can't be forced to use tools.
- Every model turn and every tool call is appended to the event log as it happens (D-005).
- No human in the loop: it never prompts for input (D-014).

The orchestrator logs attempt_started/attempt_ended around this; this module only logs
the steps inside the attempt and returns how it ended.
"""

import time
import traceback
from dataclasses import dataclass
from typing import Literal

import anthropic

from harness.events import EventLog, ModelTurn, NudgeSent, ToolCall
from harness.tools import Toolbox

MODEL = "claude-sonnet-5-5"  # chosen by the owner
MAX_TOKENS = 16_000
SUBMIT = "submit"
NUDGE = "You haven't called submit. Continue your work with the tools, or call submit if you are done."


@dataclass
class AttemptResult:
    ended_by: Literal["submitted", "turn_limit", "timeout", "error"]
    turns_used: int
    elapsed_s: float
    submission: dict | None = None  # the submit tool's input, when ended_by == "submitted"
    error: str | None = None        # traceback, when ended_by == "error"


@dataclass
class Limits:
    max_turns: int = 30       # D-004
    timeout_s: float = 300.0  # D-004


@dataclass
class AttemptContext:
    """Who is doing what: used to label every step event."""

    log: EventLog
    run_id: str
    task_id: str
    attempt: int


@dataclass
class ExpertConfig:
    system_prompt: str
    submit_definition: dict       # the submit tool's definition: its input schema is the hand-in shape


def run_attempt(
    client: anthropic.Anthropic,
    ctx: AttemptContext,
    expert: ExpertConfig,
    toolbox: Toolbox,
    brief: str,
    limits: Limits,
) -> AttemptResult:
    start = time.monotonic()
    conversation = [{"role": "user", "content": brief}]
    tools = toolbox.definitions() + [expert.submit_definition]
    turn = 0

    def elapsed() -> float:
        return time.monotonic() - start

    try:
        while True:
            if turn >= limits.max_turns:
                return AttemptResult("turn_limit", turn, elapsed())
            remaining = limits.timeout_s - elapsed()
            if remaining <= 0:
                return AttemptResult("timeout", turn, elapsed())

            turn += 1
            t0 = time.monotonic()
            try:
                # The request itself may not outlive the attempt's time budget.
                response = client.with_options(timeout=remaining).messages.create(
                    model=MODEL,
                    max_tokens=MAX_TOKENS,
                    system=expert.system_prompt,
                    tools=tools,
                    tool_choice={"type": "auto"},  # "any"/"tool" are rejected by this model (D-021)
                    messages=conversation,
                )
            except anthropic.APITimeoutError:
                return AttemptResult("timeout", turn, elapsed())

            ctx.log.append(ModelTurn(
                run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn,
                text="".join(b.text for b in response.content if b.type == "text"),
                stop_reason=response.stop_reason,
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                duration_s=time.monotonic() - t0,
            ))
            conversation.append({"role": "assistant", "content": response.content})

            tool_results = []
            submission = None
            for block in response.content:
                if block.type != "tool_use":
                    continue
                t1 = time.monotonic()
                if block.name == SUBMIT:
                    submission = block.input
                    result, is_error = "Submission received.", False
                else:
                    result, is_error = toolbox.execute(block.name, block.input)
                ctx.log.append(ToolCall(
                    run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn,
                    tool=block.name, input=block.input, result=result, is_error=is_error,
                    duration_s=time.monotonic() - t1,
                ))
                tool_results.append({
                    "type": "tool_result", "tool_use_id": block.id, "content": result, "is_error": is_error,
                })

            if submission is not None:
                # Other tool calls in the same turn ran first, so the submission reflects them.
                return AttemptResult("submitted", turn, elapsed(), submission=submission)

            if not tool_results:
                # Plain-text reply: send it back to work (D-021). The turn limit bounds how often.
                ctx.log.append(NudgeSent(
                    run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn, message=NUDGE,
                ))
                conversation.append({"role": "user", "content": NUDGE})
            else:
                conversation.append({"role": "user", "content": tool_results})

    except Exception:
        # M1: any unexpected failure (API error, bug) ends the attempt as "error" with its traceback.
        # Which errors deserve an automatic retry by code is M2's decision.
        return AttemptResult("error", turn, elapsed(), error=traceback.format_exc())
