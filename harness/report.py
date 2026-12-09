"""Readable view of a run's record (D-005).

Replays a run's events.jsonl and prints run → tasks → attempts, so anyone can
answer "why was this re-run, and what changed?" from the record alone.

    uv run python -m harness.report runs/<run_id>            # summary of each attempt's steps
    uv run python -m harness.report runs/<run_id> --steps    # every model turn and tool call
"""

import sys
from collections import Counter
from pathlib import Path

from harness.events import ApiRetry, AttemptState, EventLog, ModelTurn, NudgeSent, RunState, TaskState, replay


def _indent(text: str, prefix: str) -> str:
    return "\n".join(prefix + line for line in text.splitlines()) or prefix


def render_attempt(a: AttemptState, max_attempts: int, show_steps: bool) -> list[str]:
    counted = "" if a.charged else " · not counted"  # D-034
    if a.ended_by is None:  # unfinished (running, or the process died): say what its steps show (D-029)
        turns = sum(isinstance(s, ModelTurn) for s in a.steps)
        submitted = "submit logged" if a.submission is not None else "no submit yet"
        lines = [f"  Attempt {a.n}/{max_attempts} · {a.expert} · UNFINISHED ({submitted}) · {turns} turn{"" if turns == 1 else "s"} so far"]
    else:
        lines = [f"  Attempt {a.n}/{max_attempts} · {a.expert} · {a.ended_by}{counted} · "
                 f"{a.turns_used} turns · {a.elapsed_s:.1f}s"]

    for f in a.faults:
        lines.append(f"    ⚠ FAULT INJECTED: {f.fault}: {f.detail}")

    lines.append("    Brief:")
    lines.append(_indent(a.brief, "      | "))

    if show_steps:
        for s in a.steps:
            if isinstance(s, ModelTurn):
                text = s.text.strip().replace("\n", " ")
                lines.append(f"    [turn {s.turn}] model ({s.stop_reason}, {s.duration_s:.1f}s): {text[:120]}")
            elif isinstance(s, NudgeSent):
                lines.append(f"    [turn {s.turn}] NUDGE: no tool call, sent back to work")
            elif isinstance(s, ApiRetry):
                lines.append(f"    [turn {s.turn}] API RETRY {s.retry} after {s.error[:100]}; waited {s.wait_s:.0f}s")
                if s.traceback:
                    lines.append(_indent(s.traceback.rstrip(), "      ! "))
            else:
                flag = " ERROR" if s.is_error else ""
                lines.append(f"    [turn {s.turn}] tool {s.tool}{flag} ({s.duration_s:.2f}s): {s.result[:120]!r}")
                if s.traceback:
                    lines.append(_indent(s.traceback.rstrip(), "      ! "))
    else:
        turns = sum(isinstance(s, ModelTurn) for s in a.steps)
        nudges = sum(isinstance(s, NudgeSent) for s in a.steps)
        retries = sum(isinstance(s, ApiRetry) for s in a.steps)
        tools = Counter(s.tool for s in a.steps if not isinstance(s, ModelTurn | NudgeSent | ApiRetry))
        errors = sum(1 for s in a.steps if not isinstance(s, ModelTurn | NudgeSent | ApiRetry) and s.is_error)
        used = ", ".join(f"{name}×{n}" for name, n in tools.items()) or "none"
        extra = "".join([f"; tool errors: {errors}" if errors else "", f"; nudges: {nudges}" if nudges else "",
                         f"; API retries: {retries}" if retries else ""])
        lines.append(f"    Steps: {turns} model turn{'' if turns == 1 else 's'}; tools: {used}{extra}")

    if a.tests:
        covered = sorted({t.criterion for t in a.tests.tests})
        lines.append(f"    Tests written: {len(a.tests.tests)} in {', '.join(a.tests.files)} · covers {', '.join(covered)}")

    if a.ended_by == "harness_error":
        lines.append("    Error: a bug in the harness cut this attempt short (see HARNESS ERROR above)")
    elif a.error:
        lines.append(f"    Error: {a.error}")
        if a.traceback and show_steps:
            lines.append(_indent(a.traceback.rstrip(), "      ! "))

    if a.audit:
        failed = f" · failed: {', '.join(a.audit.failed_criteria)}" if a.audit.failed_criteria else ""
        lines.append(f"    Audit: {a.audit.verdict.upper()}{failed}")
        for item in a.audit.evidence:
            lines.append(f"      evidence: {item}")
        if a.audit.feedback:
            lines.append("      feedback sent to retry:")
            lines.append(_indent(a.audit.feedback, "        | "))
    return lines


def render_task(t: TaskState, max_attempts: int, show_steps: bool) -> list[str]:
    after = f" · after {', '.join(t.depends_on)}" if t.depends_on else ""
    outcome = f": {t.final_reason}" if t.final_reason else ""
    lines = [f"{t.task_id} · {t.expert}{after} · {t.status.upper()}{outcome}"]
    if t.next_action:
        lines.append(f"  NEXT ACTION: {t.next_action}")
    lines.append(f"  Goal: {t.goal}")
    for c in t.criteria:
        lines.append(f"  {c.id}: {c.text}")
    for a in t.attempts:
        lines.append("")
        lines.extend(render_attempt(a, max_attempts, show_steps))
    return lines


def render_run(run: RunState, show_steps: bool = False) -> str:
    outcome = f": {run.reason}" if run.reason else ""
    lines = [
        f"Run {run.run_id} · {run.scenario} · {run.status.upper()}{outcome}",
        f"Limits: {run.max_attempts} attempts/task · {run.max_turns} turns/attempt · {run.timeout_s:.0f}s/attempt",
        f"Faults enabled: {', '.join(run.faults) or 'none'}",
    ]
    for r in run.resumes:  # D-029
        lines.append(f"RESUMED: {r.found}")
    if run.next_action:
        lines.append(f"NEXT ACTION: {run.next_action}")
    for e in run.harness_errors:  # D-028
        where = f" in {e.task_id} attempt {e.attempt}" if e.task_id else ""
        lines.append(f"HARNESS ERROR{where}:")
        lines.append(_indent(e.traceback.rstrip(), "  ! "))
    for t in run.tasks.values():
        lines.append("")
        lines.append("─" * 72)
        lines.extend(render_task(t, run.max_attempts, show_steps))
    return "\n".join(lines)


if __name__ == "__main__":
    run_dir = Path(sys.argv[1])
    log = EventLog(run_dir, run_id=run_dir.name)
    print(render_run(replay(log.read()), show_steps="--steps" in sys.argv))
