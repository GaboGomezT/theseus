"""One expert attempt: the model ↔ tools loop, bounded and fully logged.

Hand-written loop (D-001), same shape as the original main.py: call the model, run the
tools it asks for, send the results back, repeat. What's new:

- Ends only on `submit` (D-017), the turn limit, the timeout (D-004), or an API failure (D-028).
- A reply without any tool call gets a logged nudge back (D-021): this model can't be forced to use tools.
- An expert with a search cap also gets the provider's web search (D-044), declared once with
  `max_uses` = the cap. The provider counts searches only until the next plain user message (a nudge
  resets it), so our code also counts across the attempt and, at the cap, appends the provider's
  tool-removal message instead of editing `tools` (which would break the conversation).
  A `pause_turn` from the server is resumed as is, without a nudge.
- Delegated tools (D-051: `research`) are handled by the orchestrator, not the toolbox: the call
  runs a whole sub-task and its accepted result comes back as the tool result.
- Every model turn and every tool call is appended to the event log as it happens (D-005).
- No human in the loop: it never prompts for input (D-014).
- Failure policy (D-028): tool errors go back to the model; brief API problems are retried here,
  by our code, and logged; a refused request ends the attempt at once. Anything else is a bug in
  the harness and is raised to the orchestrator, so it is never blamed on the expert.

The orchestrator logs attempt_started/attempt_ended around this; this module only logs
the steps inside the attempt and returns how it ended.
"""

import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import anthropic

from harness.events import ApiRetry, EventLog, ModelTurn, NudgeSent, ToolCall, ToolRemoved, ToolStarted, WebFetched
from harness.tools import Toolbox, sha256

MODEL = "claude-sonnet-5-5"  # chosen by the owner
MAX_TOKENS = 16_000
SUBMIT = "submit"
NUDGE = "You haven't called submit. Continue your work with the tools, or call submit if you are done."
API_RETRY_WAITS_S = (2, 4, 8, 16)  # D-028: one wait per retry; when they run out, the run is interrupted
RETRYABLE_STATUS = {408, 409, 429}  # plus every 5xx (529 = overloaded)

# D-044: the provider's web search. Its `max_uses` counts until the next plain user message, not per
# request (measured against the API); our own count covers the whole attempt.
WEB_SEARCH = "web_search"


def web_search_tool(cap: int) -> dict:
    return {"type": "web_search_20250305", "name": WEB_SEARCH, "max_uses": cap}


TOOL_CHANGES_BETA = "mid-conversation-tool-changes-2026-07-01"
REMOVE_WEB_SEARCH = {"role": "system", "content": [
    {"type": "tool_removal", "tool": {"type": "tool_reference", "name": WEB_SEARCH}},
]}


@dataclass
class AttemptResult:
    ended_by: Literal["submitted", "turn_limit", "timeout", "api_unavailable", "api_rejected"]
    turns_used: int
    elapsed_s: float
    submission: dict | None = None  # the submit tool's input, when ended_by == "submitted"
    error: str | None = None        # the API error, when ended_by is api_*
    traceback: str | None = None    # its traceback (D-032)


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
    web_search_cap: int = 0       # D-044: web searches per attempt; 0 = no web search


def is_retryable(e: anthropic.APIError) -> bool:
    """D-028: brief problems that time may fix: network errors, 408/409/429 and every 5xx."""
    if isinstance(e, anthropic.APIConnectionError):
        return True
    return isinstance(e, anthropic.APIStatusError) and (e.status_code in RETRYABLE_STATUS or e.status_code >= 500)


def describe(e: Exception) -> str:
    return f"{type(e).__name__}: {e}"


def _log_searches(ctx: AttemptContext, turn: int, content: list, queries: dict) -> int:
    """Log each web search the server ran in this response as a tool call; return how many succeeded.
    `queries` spans the attempt: after a pause, a result can arrive one response after its query."""
    queries.update({b.id: b.input for b in content if b.type == "server_tool_use" and b.name == WEB_SEARCH})
    succeeded = 0
    for b in content:
        if b.type != "web_search_tool_result":
            continue
        if isinstance(b.content, list):
            succeeded += 1
            result = f"{len(b.content)} results: " + ", ".join(r.url for r in b.content)
            is_error = False
        else:  # an error object, e.g. max_uses_exceeded: the API reports it in the block, not as an exception
            result, is_error = f"search failed: {b.content.error_code}", True
        ctx.log.append(ToolCall(
            run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn, tool=WEB_SEARCH,
            input=queries.get(b.tool_use_id, {}), result=result, is_error=is_error, duration_s=0.0,
        ))
    return succeeded


def run_attempt(
    client: anthropic.Anthropic,
    ctx: AttemptContext,
    expert: ExpertConfig,
    toolbox: Toolbox,
    brief: str,
    limits: Limits,
    sleep: Callable[[float], None] = time.sleep,
    delegated: dict[str, tuple[dict, Callable[[dict], tuple[str, bool]]]] | None = None,
) -> AttemptResult:
    """`delegated` maps a tool name to (its definition, a handler returning (result, is_error))."""
    start = time.monotonic()
    delegated = delegated or {}
    conversation = [{"role": "user", "content": brief}]
    tools = toolbox.definitions() + [d for d, _ in delegated.values()] + [expert.submit_definition]
    searchable = expert.web_search_cap > 0
    if searchable:
        tools.append(web_search_tool(expert.web_search_cap))  # declared once; `tools` never changes during the attempt
    searches = 0
    search_queries: dict[str, dict] = {}
    search_removed = not searchable
    turn = 0
    delegated_s = 0.0  # time spent in delegated sub-tasks: they have their own limits, so it's not the caller's

    def elapsed() -> float:
        return time.monotonic() - start - delegated_s

    while True:
        if turn >= limits.max_turns:
            return AttemptResult("turn_limit", turn, elapsed())
        if limits.timeout_s - elapsed() <= 0:
            return AttemptResult("timeout", turn, elapsed())

        turn += 1
        retry = 0
        while True:  # one model call, retried by our code on brief API problems (D-028)
            remaining = limits.timeout_s - elapsed()
            t0 = time.monotonic()
            try:
                # The request may not outlive the attempt's time budget; the SDK's own retries are
                # off, so every retry is ours and is logged.
                api = client.with_options(timeout=remaining, max_retries=0)
                request = dict(
                    model=MODEL,
                    max_tokens=MAX_TOKENS,
                    system=expert.system_prompt,
                    tools=tools,
                    tool_choice={"type": "auto"},  # "any"/"tool" are rejected by this model (D-021)
                    messages=conversation,
                )
                if searchable:  # the tool-removal message is a beta (D-044)
                    response = api.beta.messages.create(**request, betas=[TOOL_CHANGES_BETA])
                else:
                    response = api.messages.create(**request)
                break
            except anthropic.APITimeoutError:
                return AttemptResult("timeout", turn, elapsed())
            except anthropic.APIError as e:
                tb = traceback.format_exc()  # D-032: API failures are logged with their traceback too
                if not is_retryable(e):
                    return AttemptResult("api_rejected", turn, elapsed(), error=describe(e), traceback=tb)
                if retry == len(API_RETRY_WAITS_S):
                    return AttemptResult("api_unavailable", turn, elapsed(), error=describe(e), traceback=tb)
                wait = API_RETRY_WAITS_S[retry]
                if elapsed() + wait >= limits.timeout_s:
                    return AttemptResult("timeout", turn, elapsed())
                retry += 1
                ctx.log.append(ApiRetry(
                    run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn,
                    retry=retry, error=describe(e), wait_s=wait, traceback=tb,
                ))
                sleep(wait)

        ctx.log.append(ModelTurn(
            run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn,
            text="".join(b.text for b in response.content if b.type == "text"),
            stop_reason=response.stop_reason,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            duration_s=time.monotonic() - t0,
        ))
        conversation.append({"role": "assistant", "content": response.content})
        if searchable:
            searches += _log_searches(ctx, turn, response.content, search_queries)

        tool_results = []
        submission = None
        for block in response.content:
            if block.type != "tool_use":
                continue
            t1 = time.monotonic()
            if block.name == SUBMIT:
                submission = block.input
                result, is_error, tb = "Submission received.", False, None
            elif block.name in delegated:  # D-051: runs a sub-task; its events are logged in between
                result, is_error = delegated[block.name][1](block.input)
                tb = None
                delegated_s += time.monotonic() - t1
            else:
                def journal(path, before, after, tool=block.name):  # D-035: the intent, before the write
                    ctx.log.append(ToolStarted(
                        run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn,
                        tool=tool, path=path, before=before, after_sha256=sha256(after),
                    ))
                def fetched(url, digest, _snapshot):  # D-040: which page text a web finding may quote
                    ctx.log.append(WebFetched(
                        run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn,
                        url=url, sha256=digest,
                    ))
                result, is_error, tb = toolbox.execute(block.name, block.input, journal=journal, fetched=fetched)
            ctx.log.append(ToolCall(
                run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn,
                tool=block.name, input=block.input, result=result, is_error=is_error,
                duration_s=time.monotonic() - t1, traceback=tb,
            ))
            tool_results.append({
                "type": "tool_result", "tool_use_id": block.id, "content": result, "is_error": is_error,
            })

        if submission is not None:
            # Other tool calls in the same turn ran first, so the submission reflects them.
            return AttemptResult("submitted", turn, elapsed(), submission=submission)

        paused = response.stop_reason == "pause_turn"
        if paused and not tool_results:
            pass  # the server paused its own tool loop: send the conversation back as is, no user message
        elif not tool_results:
            # Plain-text reply: send it back to work (D-021). The turn limit bounds how often.
            ctx.log.append(NudgeSent(
                run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn, message=NUDGE,
            ))
            conversation.append({"role": "user", "content": NUDGE})
        else:
            conversation.append({"role": "user", "content": tool_results})

        if not search_removed and searches >= expert.web_search_cap and not paused:
            # Appended last, so it sits right before the next assistant message, as the API requires.
            # Not while paused: a search may still be in flight; it will be counted when its result arrives.
            conversation.append(REMOVE_WEB_SEARCH)
            search_removed = True
            ctx.log.append(ToolRemoved(
                run_id=ctx.run_id, task_id=ctx.task_id, attempt=ctx.attempt, turn=turn, tool=WEB_SEARCH,
                reason=f"search cap reached: {searches}/{expert.web_search_cap} searches this attempt",
            ))
