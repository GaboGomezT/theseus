"""Readable view of a run's record (D-005).

Replays a run's events.jsonl and prints run → tasks → attempts, so anyone can
answer "why was this re-run, and what changed?" from the record alone.

    uv run python -m harness.report runs/<run_id>            # summary of each attempt's steps
    uv run python -m harness.report runs/<run_id> --steps    # every model turn and tool call
"""

import sys
from collections import Counter
from pathlib import Path

from harness import events as ev
from harness.artifacts import Prd, Spec, ledger
from harness.events import (ApiRetry, AttemptState, EventLog, ModelTurn, NudgeSent, RunState, TaskState, ToolRolledBack,
                            ToolRemoved, ToolStarted, WebFetched, replay)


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
            elif isinstance(s, ToolStarted):
                if s is a.unfinished_edit:  # the intent is only news when no result followed it (D-035)
                    lines.append(f"    [turn {s.turn}] tool {s.tool} STARTED on {s.path}; no result logged")
            elif isinstance(s, ToolRolledBack):
                lines.append(f"    ⟲ ROLLED BACK {s.path}: {s.detail}")
            elif isinstance(s, WebFetched):
                lines.append(f"    [turn {s.turn}] fetched {s.url} → web/{s.sha256[:12]}….txt")
            elif isinstance(s, ToolRemoved):
                lines.append(f"    [turn {s.turn}] {s.tool} REMOVED: {s.reason}")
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
        calls = [s for s in a.steps if s.type == "tool_call"]
        tools = Counter(s.tool for s in calls)
        errors = sum(s.is_error for s in calls)
        used = ", ".join(f"{name}×{n}" for name, n in tools.items()) or "none"
        extra = "".join([f"; tool errors: {errors}" if errors else "", f"; nudges: {nudges}" if nudges else "",
                         f"; API retries: {retries}" if retries else ""])
        lines.append(f"    Steps: {turns} model turn{'' if turns == 1 else 's'}; tools: {used}{extra}")
        for s in a.steps:
            if isinstance(s, ToolRolledBack):
                lines.append(f"    ⟲ ROLLED BACK {s.path}: {s.detail}")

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
    if t.parent:  # D-051: a delegated research call; D-054: an auditor's sweep
        verb = "sweeps" if t.expert == "auditor" else "asked by"
        after = f" · {verb} {t.parent} (attempt {t.parent_attempt})"
    outcome = f": {t.final_reason}" if t.final_reason else ""
    lines = [f"{t.task_id} · {t.expert}{after} · {t.status.upper()}{outcome}"]
    if t.next_action:
        lines.append(f"  NEXT ACTION: {t.next_action}")
    if t.unit:  # M3: built from a spec unit (D-037)
        lines.append(f"  Unit {t.unit}: {t.function} in {t.module}")
    lines.append(f"  Goal: {t.goal}")
    for c in t.criteria:
        lines.append(f"  {c.id}: {c.text}")
    for a in t.attempts:
        lines.append("")
        lines.extend(render_attempt(a, max_attempts, show_steps))
        for r in t.reopens:  # D-054
            if r.after_attempt == a.n:
                why = "sent back" if r.blamed else "rebuilt on a revised upstream"
                lines += ["", f"  REOPENED by {r.by} ({why}): {r.reason}"]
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
        for r in run.reviews:  # D-043, D-047
            if r.task_id == t.task_id:
                lines += ["", f"  REVIEW GATE ({r.gate}): {r.decision.upper()} by {r.by}. {r.reason}"]
                lines += [f"    to confirm: {q}" for q in r.to_confirm]
    return "\n".join(lines)


# ---------- The task board (D-052 (2): planning is delegation) ----------


def render_board(run: RunState) -> str:
    """Every task the orchestrator created, who does it, what it waits on and where it stands.
    Research sub-tasks are listed under the task that delegated them."""
    lines = [f"# Task board · {run.run_id}", "", f"Run: **{run.status}**" + (f": {run.reason}" if run.reason else ""), "",
             "| Task | Expert | Waits on | Status | Attempts | What |", "|---|---|---|---|---|---|"]

    def row(t: TaskState, indent: str = "") -> str:
        what = t.goal if t.parent else f"{t.function} in {t.module}" if t.unit else ""
        if t.expert == "auditor" and t.status == "accepted":  # D-054: the sweep's verdict
            what += f": **{(t.attempts[-1].submission or {}).get('verdict', '?')}**"
        what = what.replace("|", "\\|")
        return (f"| {indent}{t.task_id} | {t.expert} | {', '.join(t.depends_on) or '-'} | {t.status} | "
                f"{len(t.attempts)} | {what[:100]} |")

    for t in run.tasks.values():
        if t.parent:
            continue
        lines.append(row(t))
        lines += [row(sub, "↳ ") for sub in run.tasks.values() if sub.parent == t.task_id]
    return "\n".join(lines) + "\n"


# ---------- A finding's path into the product (D-053) ----------


def _accepted(run: RunState, expert: str) -> tuple[TaskState, AttemptState] | None:
    for t in run.tasks.values():
        if t.expert == expert and t.status == "accepted":
            return t, [a for a in t.attempts if a.audit and a.audit.verdict == "accept"][-1]
    return None


def render_trace(run: RunState, finding_id: str) -> str:
    """Where a finding went: its quote → the requirements citing it (directly or through a scope item)
    → the criteria citing those → the accepted tests for those criteria. A ✗ marks where the chain stops."""
    entry = next((e for e in ledger(run) if e.finding.id == finding_id), None)
    if entry is None:
        raise ValueError(f"no finding {finding_id} in this run's ledger")
    f, asked_by = entry.finding, run.tasks[entry.task_id].parent
    lines = [f"{f.id}: {f.text}", f"  quote: {f.source.excerpt!r}", f"  from: {f.source.location}",
             f"  found by {entry.task_id}, asked by {asked_by}: {entry.question}"]

    analyst = _accepted(run, "product_analyst")
    if analyst is None:
        return "\n".join(lines + ["✗ no accepted PRD"])
    prd = Prd.model_validate(analyst[1].submission)
    scope = {i.id for i in prd.in_scope if f.id in i.cites}
    reqs = [r for r in prd.requirements if f.id in r.cites or scope & set(r.cites)]
    lines.append(f"→ PRD ({analyst[0].task_id})" + (f", via scope {', '.join(sorted(scope))}" if scope else ""))
    if not reqs:
        return "\n".join(lines + ["  ✗ no requirement cites it"])
    lines += [f"  {r.id}: {r.text}" for r in reqs]
    for q in prd.open_questions:
        if {r.id for r in reqs} & set(q.requirements):
            lines.append(f"  resolves {q.id}: {q.text} → {q.resolution}")

    architect = _accepted(run, "architect")
    if architect is None:
        return "\n".join(lines + ["✗ no accepted spec"])
    spec = Spec.model_validate(architect[1].submission)
    req_ids = {r.id for r in reqs}
    crits = [(u, c) for u in spec.units for c in u.criteria if req_ids & set(c.cites)]
    lines.append(f"→ spec ({architect[0].task_id})")
    if not crits:
        return "\n".join(lines + ["  ✗ no criterion cites those requirements"])
    lines += [f"  {u.id} {c.id}: {c.text}" for u, c in crits]

    crit_ids = {c.id for _, c in crits}
    lines.append("→ tests")
    found = False
    for t in run.tasks.values():
        a = [a for a in t.attempts if a.audit and a.audit.verdict == "accept"][-1:]
        a = a[0] if a and t.status == "accepted" else None
        if t.expert == "test_writer" and a and a.tests:
            for case in a.tests.tests:
                if case.criterion in crit_ids:
                    lines.append(f"  {t.task_id} {case.name}")
                    found = True
    if not found:
        lines.append("  ✗ no accepted test covers those criteria")
    return "\n".join(lines)


# ---------- One expert's log trail (D-031) ----------


def _trail_line(e) -> tuple[str, str | None]:
    """What one event says in an expert's trail, and the traceback to print under it, if any."""
    match e:
        case ev.AttemptStarted():
            return f"attempt started; brief {len(e.brief)} chars", None
        case ev.FaultInjected():
            return f"⚠ FAULT {e.fault}: {e.detail}", None
        case ev.ModelTurn():
            text = e.text.strip().replace("\n", " ")
            return (f"model ({e.stop_reason}, {e.duration_s:.1f}s, {e.input_tokens}→{e.output_tokens} tokens)"
                    + (f": {text[:100]}" if text else "")), None
        case ev.ToolCall():
            flag = "ERROR" if e.is_error else "ok"
            return f"tool {e.tool} {flag} ({e.duration_s:.2f}s): {e.result[:100]!r}", e.traceback
        case ev.NudgeSent():
            return "nudge: no tool call, sent back to work", None
        case ev.ReviewDecided():
            return f"review gate {e.gate}: {e.decision} by {e.by}; {len(e.to_confirm)} item(s) to confirm", None
        case ev.ToolRemoved():
            return f"{e.tool} removed: {e.reason}", None
        case ev.ToolStarted():
            state = "absent" if e.before is None else f"{len(e.before)} chars"
            return f"tool {e.tool} about to write {e.path} (before: {state})", None
        case ev.ToolRolledBack():
            return f"⟲ rolled back {e.path}: {e.detail}", None
        case ev.ApiRetry():
            return f"API retry {e.retry} after {e.error[:100]}; waiting {e.wait_s:.0f}s", e.traceback
        case ev.TestsWritten():
            return f"tests written: {len(e.tests)} in {', '.join(e.files)}", None
        case ev.AttemptEnded():
            error = f": {e.error}" if e.error else ""
            return f"attempt ended: {e.ended_by} ({e.turns_used} turns, {e.elapsed_s:.1f}s){error}", e.traceback
        case ev.AuditCompleted():
            failed = f", failed {', '.join(e.failed_criteria)}" if e.failed_criteria else ""
            return f"audit: {e.verdict}{failed}", None
        case ev.TaskAccepted():
            return f"task accepted: {e.reason}", None
        case ev.TaskReopened():
            return f"⟲ task reopened by {e.by} ({'sent back' if e.blamed else 'upstream revised'}): {e.reason}", None
        case ev.TaskSuperseded():
            return f"task superseded by {e.by}: {e.reason}", None
        case ev.TaskStopped():
            return f"task stopped: {e.reason} | next action: {e.next_action}", None
        case ev.HarnessError():
            return "HARNESS ERROR", e.traceback
        case ev.RunResumed():
            return f"run resumed: {e.found}", None
        case ev.RunEnded():
            return f"run ended {e.status}: {e.reason}", None
    return e.type, None


def render_trail(events: list, role: str) -> str:
    """Every event of one expert's tasks, in the order they happened, each labelled with its
    run, task, attempt and turn. Run-level resumes and endings are kept, since they explain gaps."""
    experts = {e.task_id: e.expert for e in events if isinstance(e, ev.TaskCreated)}
    roles = sorted(set(experts.values()))
    if role not in roles:
        raise ValueError(f"no expert {role!r} in this run; choose from {', '.join(roles)}")
    mine = {task for task, expert in experts.items() if expert == role}

    run = events[0]
    lines = [f"Log trail · {role} · run {run.run_id} ({run.scenario}) · tasks {', '.join(sorted(mine))}"]
    for e in events:
        task = getattr(e, "task_id", None)
        if isinstance(e, ev.RunResumed | ev.RunEnded):
            label = "run"
        elif task in mine and not isinstance(e, ev.TaskCreated):
            attempt = getattr(e, "attempt", None)
            turn = getattr(e, "turn", None)
            label = task + (f"/a{attempt}" if attempt else "") + (f"/t{turn}" if turn else "")
        else:
            continue
        text, tb = _trail_line(e)
        lines.append(f"#{e.seq:<4} {e.ts:%H:%M:%S} {label:<11} {text}")
        if tb:
            lines.append(_indent(tb.rstrip(), "      ! "))
    return "\n".join(lines)


if __name__ == "__main__":
    run_dir = Path(sys.argv[1])
    log = EventLog(run_dir, run_id=run_dir.name)
    print(render_run(replay(log.read()), show_steps="--steps" in sys.argv))
