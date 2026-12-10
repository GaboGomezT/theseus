"""The orchestrator: delegation, task tracking, auditing and re-running, in plain code (D-001, D-012).

Two plans. M1 (the fault variants): we play the planner, T1 test writer → T2 implementer (D-007).
M3 (D-037, D-051, D-052): T1 product analyst → [PRD review gate] → T2 architect, then one
test-writer + implementer pair per spec unit, created from the accepted spec and logged as tasks.
Any M3 expert can delegate a question with `research`: that runs a researcher sub-task (T1.R1, ...)
under the same accept / retry / stop rules, and its accepted findings join the run's ledger.
In M3 every PRD, spec and test suite that passes its rules is then swept by the auditor agent, as
a sub-task (T2.A1, ...) whose verdict decides the attempt (D-054).
Every decision is appended to the event log before anything acts on it (D-005), and the
rules for accept / retry / stop are D-023.

The log is what the harness believes (D-029): each step of a task is chosen from the task's
state as replayed from the log, never from local variables. So a fresh run and a resumed run
take the same path, and a resume continues from the last thing the log shows.
"""

import json
import os
import shutil
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import anthropic

from harness import events as ev
from harness.agent_loop import AttemptContext, Limits, run_attempt
from harness.artifacts import (PHASES, Prd, ResearchAnswer, Spec, SweepVerdict, audit_prd, audit_research, audit_spec,
                               audit_sweep, findings_of, ledger, render_prd, render_research, render_spec,
                               web_snapshots)
from harness.auditor import EarlierSuite, AuditResult, audit_implementation, audit_test_suite, copy_inputs, input_name
from harness.project import hashes, project_files, unit_outputs
from harness.report import render_board
from harness.experts import (ANALYST, ARCHITECT, AUDITOR, EXPERTS, IMPLEMENTER, RESEARCH_CALLS_PER_ATTEMPT,
                             RESEARCH_TOOL, RESEARCHER, TEST_WRITER, Expert)
from harness.faults import ApiFault, ToolFault
from harness.tools import Toolbox, sha256

MAX_ATTEMPTS = 3  # D-004

# D-054: the phases the auditor agent sweeps once their rules pass, and its budget per phase.
SWEPT = {ANALYST.role: "prd", ARCHITECT.role: "spec", TEST_WRITER.role: "tests"}
SWEEPS_PER_PHASE = 3
REOPENS_PER_PHASE = 3  # D-063: sweeps of later phases may send one phase back at most this often (per change request)
WEAKENED_TEXT = "{function} can be called with only its first argument and returns a list."

CRASH_EXIT_CODE = 75  # D-030: the crash-after-submit fault's exit status

ENDING_NOTES = {  # D-023, D-034: the note a retry brief gets when the previous attempt didn't reach an audit
    "turn_limit": "Your previous attempt ran out of turns without calling submit. Your work is still in your workspace.",
    "timeout": "Your previous attempt ran out of time without calling submit. Your work is still in your workspace.",
    "interrupted": "Your previous attempt was interrupted before you called submit (the harness stopped). "
                   "Your work is still in your workspace.",
    "api_unavailable": "Your previous attempt was cut short because the API was unavailable, not by anything "
                       "you did. Your work is still in your workspace.",
    "api_rejected": "Your previous attempt was cut short by an API error, not by anything you did. "
                    "Your work is still in your workspace.",
    "harness_error": "Your previous attempt was cut short by an error in the harness, not by anything you did. "
                     "Your work is still in your workspace.",
    "research_interrupted": "Your previous attempt was cut short while a research call was running, not by "
                            "anything you did. Findings already accepted are in the ledger.",
}

# D-028: API failures only a person (or time) can fix end the run; they are never charged to the expert.
API_HALTS = {
    "api_unavailable": ("interrupted", "The API stayed unavailable after every retry. Resume the run when it is back."),
    "api_rejected": ("stopped", "The API refused the request. Check the API key or the request, then resume."),
}
HARNESS_BUG_ACTION = "A bug in the harness stopped the run. Fix the bug shown in the traceback, then resume."

AUTO_REVIEW = ("Review gate auto-approved: human review is deferred to M6 (D-043). "
               "The open questions and assumptions below await confirmation (D-047).")


class NotResumable(Exception):
    """The run can't be resumed (D-033); the message says why and what to do instead."""


class RunHalted(Exception):
    """Ends the run early for a reason outside the expert's work (D-028)."""

    def __init__(self, status: str, reason: str, next_action: str):
        super().__init__(reason)
        self.status, self.reason, self.next_action = status, reason, next_action


@dataclass
class Scenario:
    """Everything the M1 orchestrator needs from a scenario (tests/scenarios/*/scenario.py)."""

    name: str
    variant: str
    goal: str
    module: str | None        # the public module and function the task names; None in a project run (D-057)
    function: str | None
    input_files: list[Path]
    criteria: list[ev.Criterion]
    faults: list[str]
    flow: str = "m1"          # "m1": fixed criteria, T1 tests → T2 code; "m3": research → PRD → spec → units
    repo: Path | None = None  # the project's existing code, read-only for the architect (D-050)
    input_root: Path | None = None  # D-057: a project directory; input files keep their paths under it

    @classmethod
    def for_project(cls, project: Path, goal: str) -> "Scenario":
        """D-057: a clean-slate run on the user's directory: their task, their files, no fixed interface."""
        return cls(name="project", variant=project.name or "project", goal=goal, module=None, function=None,
                   input_files=project_files(project), criteria=[], faults=[], flow="m3", input_root=project)

    def input_name(self, f: Path) -> str:
        return input_name(f, self.input_root)

    @classmethod
    def load(cls, module: ModuleType, variant: str) -> "Scenario":
        v = module.VARIANTS[variant]
        return cls(
            name=module.NAME, variant=variant, goal=v.get("goal", module.GOAL), module=module.MODULE,
            function=module.FUNCTION, input_files=v.get("input_files", module.INPUT_FILES),
            criteria=v.get("criteria", []), faults=v["faults"], flow=v.get("flow", "m1"),
            repo=getattr(module, "REPO", None),
        )

    def corrupts_output(self) -> bool:
        """A corrupt-output fault breaks every implementer submission in its audit copy (D-025)."""
        return "corrupt-output" in self.faults

    def fault_arg(self, name: str) -> str | None:
        """The argument of a `name:arg` fault, e.g. "edit_file" for tool-exception:edit_file (D-030)."""
        return next((f.split(":", 1)[1] for f in self.faults if f.startswith(f"{name}:")), None)

    def dropped_criteria(self) -> set[str]:
        """Criteria removed from implementer briefs by a drop-criterion fault (D-002, D-023)."""
        return {f.split(":", 1)[1] for f in self.faults if f.startswith("drop-criterion:")}


@dataclass
class Task:
    task_id: str
    expert: Expert
    folder: str               # the expert's own folder inside the run (D-016)
    depends_on: list[str]
    goal: str = ""
    criteria: list[ev.Criterion] = field(default_factory=list)  # test writer and implementer only
    module: str | None = None     # e.g. "filter_orders.py"
    function: str | None = None
    unit: str | None = None       # M3: the spec unit it builds
    parent: str | None = None     # D-051: for a research sub-task, the task that delegated it
    parent_attempt: int | None = None


def unit_tasks(k: int, unit, goal: str, root: str) -> list[Task]:
    """D-037: the test-writer + implementer pair for a spec unit, numbered T{k} and T{k+1}, working in
    {root}/tests and {root}/workspace (D-054: a rebuilt unit gets new IDs and a new folder)."""
    tests, code = f"T{k}", f"T{k + 1}"
    criteria = [ev.Criterion(id=c.id, text=c.text) for c in unit.criteria]
    common = dict(criteria=criteria, module=f"{unit.module}.py", function=unit.function, unit=unit.id,
                  goal=f"Implement `{unit.signature}` in `{unit.module}.py`. It is part of this task: {goal}")
    return [Task(tests, TEST_WRITER, f"{root}/tests", ["T2"], **common),
            Task(code, IMPLEMENTER, f"{root}/workspace", [tests], **common)]


class Orchestrator:
    def __init__(
        self,
        client: anthropic.Anthropic,
        scenario: Scenario,
        runs_root: Path = Path("runs"),
        max_attempts: int = MAX_ATTEMPTS,
        limits: Limits = Limits(),
        run_id: str | None = None,
        sleep: Callable[[float], None] = time.sleep,  # waits between API retries; tests pass a recorder
        crash: Callable[[], None] | None = None,      # D-030: how the crash fault kills the run; tests raise
        reviewer: Callable[[ev.ReviewRequested], tuple[str, str]] | None = None,  # D-056: (decision, user's words)
        on_event: Callable[[ev.Event], None] | None = None,  # D-056: progress for the chat
    ):
        self.client = client
        self.sleep = sleep
        self.scenario = scenario
        self.max_attempts = max_attempts
        self.limits = limits
        self.run_id = run_id or f"run-{datetime.now(UTC):%Y%m%d-%H%M%S}-{scenario.name}-{scenario.variant}"
        self.run_dir = runs_root / self.run_id
        self.log = ev.EventLog(self.run_dir, self.run_id, listener=on_event)
        self.reviewer = reviewer
        if scenario.flow == "m3":
            self.tasks = [
                Task("T1", ANALYST, folder="analyst", depends_on=[], goal=scenario.goal),
                Task("T2", ARCHITECT, folder="architect", depends_on=["T1"], goal=scenario.goal),
            ]
        else:
            m1 = dict(goal=scenario.goal, criteria=scenario.criteria, module=scenario.module,
                      function=scenario.function)
            self.tasks = [
                Task("T1", TEST_WRITER, folder="tests", depends_on=[], **m1),
                Task("T2", IMPLEMENTER, folder="workspace", depends_on=["T1"], **m1),
            ]
        self.current: tuple[str, int] | None = None  # (task, attempt) in progress, to locate errors and faults
        self.crash = crash or self.exit_now

        # D-030: staged failures, each fired once per run and recorded when it fires. A fault already in
        # the log (before a resume) has fired, so it doesn't fire again.
        fired = {e.fault for e in self.log.read() if isinstance(e, ev.FaultInjected)}
        tool = scenario.fault_arg("tool-exception")
        self.tool_fault = ToolFault(tool, self.fault_recorder("tool-exception")) if tool else None
        if self.tool_fault:
            self.tool_fault.fired = "tool-exception" in fired
        status = scenario.fault_arg("api-error")
        if status:
            self.client = ApiFault(client, int(status), self.fault_recorder("api-error"))
            self.client.fired = "api-error" in fired
        self.crash_task = None if "crash-after-submit" in fired else scenario.fault_arg("crash-after-submit")
        self.weaken_term = None if "weaken-criterion" in fired else scenario.fault_arg("weaken-criterion")

    def emit(self, event_class, **fields):
        return self.log.append(event_class(run_id=self.run_id, **fields))

    def fault_recorder(self, fault: str):
        """What a fault calls when it fires: a fault_injected event on the attempt in progress."""
        def record(detail: str) -> None:
            task_id, attempt = self.current
            self.emit(ev.FaultInjected, task_id=task_id, attempt=attempt, fault=fault, detail=detail)
        return record

    def exit_now(self) -> None:
        """D-030: die the hard way, with no cleanup and no further events, as a killed process would."""
        print(f"\n⚠ FAULT crash-after-submit: the process is exiting now.\n"
              f"Resume with: uv run --env-file .env main.py resume {self.run_dir}", file=sys.stderr, flush=True)
        os._exit(CRASH_EXIT_CODE)

    def state(self) -> ev.RunState:
        return ev.replay(self.log.read())

    # ---------- The run ----------

    def run(self) -> ev.RunState:
        s = self.scenario
        self.emit(ev.RunStarted, scenario=f"{s.name}:{s.variant}", max_attempts=self.max_attempts,
                  max_turns=self.limits.max_turns, timeout_s=self.limits.timeout_s, faults=s.faults)
        if s.input_root:  # D-057: what the run reads, and how it looked, so writing the result can spot edits
            self.emit(ev.ProjectRead, root=str(s.input_root), files=hashes(s.input_root, s.input_files))
        for t in self.tasks:
            self.create(t)
        return self.drive()

    def create(self, t: Task) -> None:
        self.emit(ev.TaskCreated, task_id=t.task_id, expert=t.expert.role, goal=t.goal, criteria=t.criteria,
                  depends_on=t.depends_on, unit=t.unit, module=t.module, function=t.function,
                  parent=t.parent, parent_attempt=t.parent_attempt, folder=t.folder if t.unit else None)

    def sync_tasks(self) -> None:
        """D-029: tasks created during the run (the spec's units) come back from the log on a resume."""
        known = {t.task_id for t in self.tasks}
        for ts in self.state().tasks.values():
            if ts.task_id not in known and ts.parent is None and ts.status != "superseded":  # sub-tasks run in their caller
                expert = EXPERTS[ts.expert]
                folder = ts.folder or (f"{ts.unit}/tests" if expert is TEST_WRITER else f"{ts.unit}/workspace")
                self.tasks.append(Task(ts.task_id, expert, folder, ts.depends_on, goal=ts.goal, criteria=ts.criteria,
                                       module=ts.module, function=ts.function, unit=ts.unit))

    def resume(self) -> ev.RunState:
        """D-029, D-033: continue a run from the last thing its log shows."""
        run = self.state()
        if run.status == "completed":
            raise NotResumable("the run already completed")
        stopped = [t for t in run.tasks.values() if t.status == "stopped" and t.parent is None]
        if stopped:
            t = stopped[0]
            raise NotResumable(f"{t.task_id} stopped at its attempt limit; that needs a person to change the "
                               f"criteria, then a new run. Its next action: {t.next_action}")
        self.emit(ev.RunResumed, found=self.describe(run))
        return self.drive()

    def describe(self, run: ev.RunState) -> str:
        """What a resume found in the log, in one line."""
        parts = [f"the run had ended {run.status}: {run.reason}" if run.status != "running"
                 else "the run had no run_ended: the process died"]
        for t in run.tasks.values():
            last = t.attempts[-1] if t.attempts else None
            if last and last.ended_by is None:
                handed_in = "its submit is in the log" if last.submission is not None else "no submit in the log"
                parts.append(f"{t.task_id} attempt {last.n} was in progress; {handed_in}")
                if last.unfinished_edit:
                    folder = next(x.folder for x in self.tasks if x.task_id == t.task_id)
                    parts.append(f"it died during edit_file on {folder}/{last.unfinished_edit.path}")
            elif last and last.ended_by == "submitted" and last.audit is None:
                parts.append(f"{t.task_id} attempt {last.n} was handed in but never audited")
        return "; ".join(parts)

    def drive(self) -> ev.RunState:
        try:
            # Tasks are in dependency order, so the first stopped task blocks everything after it (D-023).
            # The list grows when the spec is accepted (D-037), so it's walked by index.
            self.sync_tasks()
            i = 0
            while i < len(self.tasks):
                t = self.tasks[i]
                outcome = self.run_task(t)
                if outcome is None:  # D-054: an earlier phase was reopened; go back to the first unfinished task
                    run = self.state()
                    self.tasks = [x for x in self.tasks if run.tasks[x.task_id].status != "superseded"]
                    i = next(j for j, x in enumerate(self.tasks) if run.tasks[x.task_id].status != "accepted")
                    self.write_views()
                    continue
                if not outcome:
                    not_started = [x.task_id for x in self.tasks[i + 1:]]
                    reason = f"{t.task_id} stopped" + (f"; {', '.join(not_started)} not started" if not_started else "")
                    self.emit(ev.RunEnded, status="stopped", reason=reason)
                    return self.state()
                self.after_accepted(t)
                i += 1
        except RunHalted as h:
            self.emit(ev.RunEnded, status=h.status, reason=h.reason, next_action=h.next_action)
            return self.state()
        except Exception as e:
            # D-028: a bug in our own code. Log it with its traceback and stop; the expert isn't blamed.
            task_id, attempt = self.current or (None, None)
            self.emit(ev.HarnessError, task_id=task_id, attempt=attempt, traceback=traceback.format_exc())
            where = f" in {task_id} attempt {attempt}" if task_id else ""
            self.emit(ev.RunEnded, status="stopped", reason=f"harness error{where}: {type(e).__name__}: {e}",
                      next_action=HARNESS_BUG_ACTION)
            return self.state()

        self.emit(ev.RunEnded, status="completed", reason="all tasks accepted")
        self.write_views()
        return self.state()

    # ---------- Between tasks: views, the review gate, the spec's units (M3) ----------

    def after_accepted(self, t: Task) -> None:
        """What follows an accepted artifact. Safe to repeat on a resume: each step checks the log first."""
        run = self.state()
        if t.expert is ANALYST:
            prd = self.hand_in(ANALYST, Prd)
            (self.run_dir / "prd.md").write_text(render_prd(prd, AUTO_REVIEW if self.reviewer is None else None))
            self.review_prd(t, prd)
            if self.state().tasks[t.task_id].status != "accepted":
                return  # sent back by the user: the drive loop goes back to it
        elif t.expert is ARCHITECT:
            spec = self.hand_in(ARCHITECT, Spec)
            (self.run_dir / "spec.md").write_text(render_spec(spec))
            if not any(ts.unit and ts.status != "superseded" for ts in run.tasks.values()):  # D-037: logged once
                k = 1 + max(int(i[1:]) for i in run.tasks if "." not in i)
                for n, unit in enumerate(spec.units):
                    root, gen = unit.id, 1
                    while (self.run_dir / root).exists():  # D-054: a rebuilt unit doesn't reuse old files
                        gen += 1
                        root = f"{unit.id}.{gen}"
                    for pair in unit_tasks(k + 2 * n, unit, self.scenario.goal, root):
                        self.create(pair)
                        self.tasks.append(pair)
        self.write_views()

    def review_prd(self, t: Task, prd: Prd) -> None:
        """The PRD gate (D-043, D-047, D-056), once per accepted attempt. In a chat session the run waits
        here for the user; with no one to ask it approves automatically, unless a review was already
        requested from a person, which only a person can answer."""
        run = self.state()
        n = self.accepted_attempt(run.tasks[t.task_id]).n
        if any(r.task_id == t.task_id and r.attempt == n for r in run.reviews):
            return
        to_confirm = [f"{q.id}: {q.text} → resolved: {q.resolution}" for q in prd.open_questions]
        pending = run.awaiting_review if run.awaiting_review and run.awaiting_review.attempt == n else None
        if self.reviewer is None:
            if pending:
                raise RunHalted("interrupted", f"awaiting the user's review of the PRD ({t.task_id} attempt {n})",
                                f"Review it in a chat session: uv run --env-file .env main.py chat --run {self.run_dir}")
            self.emit(ev.ReviewDecided, task_id=t.task_id, attempt=n, gate="prd", decision="approved", by="auto",
                      reason=AUTO_REVIEW, to_confirm=to_confirm)
            return
        if pending is None:
            pending = self.emit(ev.ReviewRequested, task_id=t.task_id, attempt=n, gate="prd", to_confirm=to_confirm)
        decision, words = self.reviewer(pending)
        self.emit(ev.ReviewDecided, task_id=t.task_id, attempt=n, gate="prd", decision=decision, by="user",
                  reason=words, to_confirm=to_confirm)
        if decision == "changes_requested":
            self.reopen("prd", f"review of {t.task_id} attempt {n}",
                        f"At the PRD review, the user asked for changes: {words}")

    def user_decisions(self) -> list[str]:
        """D-056: what the user decided at reviews and in change requests. Every brief and sweep gets them,
        and they override the task's text where they differ."""
        run = self.state()
        said = [f"At the PRD review ({r.task_id} attempt {r.attempt}): {r.reason}" for r in run.reviews
                if r.by == "user" and r.decision == "changes_requested"]
        return said + [f"Change request {c.change_id} ({c.phase}): {c.text}" for c in run.changes]

    def change(self, phase: str, text: str) -> ev.RunState:
        """D-056: the user's change request re-enters the flow at its phase; only that phase and the work
        after it run again (the M5 reopen). For a run that is not running."""
        run = self.state()
        if run.status == "running":
            raise NotResumable("the run is still working; ask for the change once it has ended")
        cr = f"CR{len(run.changes) + 1}"
        self.emit(ev.ChangeRequested, change_id=cr, phase=phase, text=text)
        if self.scenario.input_root:  # D-062: researchers see the project as it is now, an earlier delivery included
            self.scenario = replace(self.scenario, input_files=project_files(self.scenario.input_root))
            self.emit(ev.ProjectReread, files=[self.scenario.input_name(f) for f in self.scenario.input_files])
        self.reopen(phase, cr, f"The user asked for a change ({cr}): {text}")
        self.emit(ev.RunResumed, found=f"change request {cr} re-enters at the {phase}")
        return self.drive()

    def write_views(self) -> None:
        """The task board (D-052 (2): planning is delegation) and the findings ledger, for people."""
        run = self.state()
        (self.run_dir / "tasks.md").write_text(render_board(run))
        if self.scenario.flow == "m3":
            (self.run_dir / "research.md").write_text(render_research(ledger(run)))

    # ---------- Research, delegated (D-051, D-052) ----------

    def ledger_for_brief(self) -> list[dict]:
        return [e.finding.model_dump() for e in ledger(self.state())]

    def research(self, caller: Task, attempt: int, question: str) -> tuple[str, bool]:
        """Run a researcher sub-task for the caller's question, synchronously (D-052 (3)).

        Its accepted findings, numbered in the run's ledger, are the tool result. If it stops, the
        caller gets a tool error and carries on. If the API halts the run inside it, the caller's
        attempt is closed too, uncharged (D-052 (10)), and the halt goes on up.
        """
        mine = [ts for ts in self.state().tasks.values() if ts.parent == caller.task_id and ts.expert == RESEARCHER.role]
        if sum(ts.parent_attempt == attempt for ts in mine) >= RESEARCH_CALLS_PER_ATTEMPT:
            return (f"Research budget used: {RESEARCH_CALLS_PER_ATTEMPT} calls per attempt. "
                    f"Work with the findings in the ledger."), True
        sub_id = f"{caller.task_id}.R{len(mine) + 1}"
        sub = Task(sub_id, RESEARCHER, f"research/{sub_id}", [], goal=question,
                   parent=caller.task_id, parent_attempt=attempt)
        self.create(sub)
        outer = self.current
        try:
            accepted = self.run_task(sub)
        except RunHalted as h:
            self.current = outer
            self.emit(ev.TaskStopped, task_id=sub_id, reason=f"cut short: {h.reason}",
                      next_action=f"None: {caller.task_id} is retried and can ask again.")
            self.end_caller_attempt(caller, attempt, f"research {sub_id} was cut short: {h.reason}")
            raise
        finally:
            self.current = outer
        self.write_views()
        if not accepted:
            return f"Research {sub_id} stopped without an accepted answer: {self.state().tasks[sub_id].final_reason}", True
        answer = ResearchAnswer.model_validate(self.hand_in_of(sub_id))
        findings = findings_of(self.state(), sub_id)
        return json.dumps({"research": sub_id, "answer": answer.answer,
                           "findings": [f.model_dump() for f in findings]}, ensure_ascii=False), False

    def end_caller_attempt(self, caller: Task, attempt: int, note: str) -> None:
        """D-052 (10): the caller's attempt ends uncharged when its research was cut short."""
        a = self.state().tasks[caller.task_id].attempts[-1]
        last_ts = a.steps[-1].ts if a.steps else a.started_at
        self.emit(ev.AttemptEnded, task_id=caller.task_id, attempt=attempt, ended_by="research_interrupted",
                  turns_used=sum(isinstance(x, ev.ModelTurn) for x in a.steps),
                  elapsed_s=(last_ts - a.started_at).total_seconds() if a.started_at else 0.0, error=note)

    @staticmethod
    def accepted_attempt(ts: ev.TaskState) -> ev.AttemptState:
        """The attempt a task was (last) accepted on: after a reopen (D-054), the newest one."""
        return [a for a in ts.attempts if a.audit and a.audit.verdict == "accept"][-1]

    def hand_in_of(self, task_id: str) -> dict:
        return self.accepted_attempt(self.state().tasks[task_id]).submission

    def research_sources(self) -> dict[str, Path]:
        """What a researcher can read, by the name it sees, mapped to the originals (for V3)."""
        sources = {self.scenario.input_name(f): f for f in self.scenario.input_files}
        repo = self.scenario.repo
        if repo:
            sources |= {str(p.relative_to(repo)): p for p in repo.rglob("*") if p.is_file()}
        return sources

    def hand_in(self, expert: Expert, model):
        """The accepted hand-in of the task this expert did, from the log, as its artifact."""
        for ts in self.state().tasks.values():
            if ts.expert == expert.role and ts.status == "accepted":
                return model.model_validate(self.accepted_attempt(ts).submission)
        raise LookupError(f"no accepted {expert.role} hand-in in the log")

    @staticmethod
    def previous_hand_in(attempts: list[ev.AttemptState]) -> dict | None:
        """D-045, D-049, D-050: the last rejected hand-in, for the retry brief."""
        return next((a.submission for a in reversed(attempts) if a.audit and a.audit.verdict == "reject"), None)

    def brief_for(self, t: Task, attempts: list[ev.AttemptState], criteria: list[ev.Criterion]) -> str:
        s = self.scenario
        feedback = self.feedback_for(t, attempts)
        previous = self.previous_hand_in(attempts)
        ts = self.state().tasks[t.task_id]
        if not attempts and ts.reopens and ts.reopens[-1].blamed:  # D-054: sent back by the auditor
            feedback, previous = ts.reopens[-1].reason, self.accepted_attempt(ts).submission
        decided = self.user_decisions()
        if decided and t.expert in (ANALYST, ARCHITECT):  # D-056
            return self.brief_for_role(t, feedback, previous, criteria) + (
                "\n\nDecisions by the user (they override the task where they differ):\n"
                + "\n".join(f"- {d}" for d in decided))
        return self.brief_for_role(t, feedback, previous, criteria)

    def brief_for_role(self, t: Task, feedback: str | None, previous: dict | None,
                       criteria: list[ev.Criterion]) -> str:
        s = self.scenario
        if t.expert is AUDITOR:
            phase, phases, material, _ = self.sweep_material(t)
            return AUDITOR.build_brief(phase, phases, material, feedback, previous)
        if t.expert is RESEARCHER:
            asked_by = self.state().tasks[t.parent].expert.replace("_", " ")
            return RESEARCHER.build_brief(t.goal, asked_by, s.goal, sorted(self.research_sources()),
                                          self.ledger_for_brief(), feedback=feedback, previous=previous)
        if t.expert is ANALYST:
            return ANALYST.build_brief(s.goal, [s.input_name(f) for f in s.input_files], self.ledger_for_brief(),
                                       feedback, previous)
        if t.expert is ARCHITECT:
            return ARCHITECT.build_brief(s.goal, self.hand_in(ANALYST, Prd), self.ledger_for_brief(), feedback, previous)
        ledger_now = self.ledger_for_brief() if s.flow == "m3" else None
        return t.expert.build_brief(t.goal, criteria, feedback, ledger=ledger_now)

    def prepare_folder(self, t: Task, folder: Path) -> None:
        """D-016, D-052 (6): what each expert may read. Copied once (D-029)."""
        s = self.scenario
        if t.expert is RESEARCHER and s.repo:  # D-052 (6): only researchers read the existing code
            shutil.copytree(s.repo, folder, dirs_exist_ok=True)
        if "read_file" in t.expert.tools and t.unit:  # D-060: a unit starts from the units accepted before it
            for path, source in self.earlier_units(t):
                if not (folder / path).exists():  # copied once; on a resume, the expert's own edits stay
                    (folder / path).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(source, folder / path)
        if "read_file" in t.expert.tools:  # D-057: in a project run, the project's files, with their paths
            copy_inputs([f for f in s.input_files if not (folder / s.input_name(f)).exists()], s.input_root, folder)

    def earlier_units(self, t: Task) -> list[tuple[str, Path]]:
        """D-060: the accepted files of the units built before t's unit, at their delivery paths."""
        if self.scenario.flow != "m3" or not t.unit:
            return []
        outputs = unit_outputs(self.state(), self.run_dir, flat=self.scenario.input_root is None, before=t.unit)
        return [(o.path, o.source) for o in outputs]

    def earlier_suites(self, t: Task) -> list[EarlierSuite]:
        if self.scenario.flow != "m3" or not t.unit:
            return []
        run = self.state()
        outputs = unit_outputs(run, self.run_dir, flat=self.scenario.input_root is None, before=t.unit)
        return [EarlierSuite(o.path, o.unit, run.tasks[o.task_id].criteria)
                for o in outputs if o.expert == "test_writer"]

    # ---------- One task: attempts until accept or the limit (D-023) ----------

    def run_task(self, t: Task) -> bool:
        """Take the task's next step, as its replayed state says, until it is accepted or stopped."""
        s = self.scenario
        folder = self.run_dir / t.folder
        folder.mkdir(parents=True, exist_ok=True)
        self.prepare_folder(t, folder)
        web_dir = self.run_dir / "web" if "fetch_url" in t.expert.tools else None
        if web_dir:
            web_dir.mkdir(exist_ok=True)
        toolbox = Toolbox(folder, t.expert.tools, fault=self.tool_fault, web_dir=web_dir)
        dropped = s.dropped_criteria() if t.expert is IMPLEMENTER else set()
        brief_criteria = [c for c in t.criteria if c.id not in dropped]

        while True:
            run = self.state()
            task = run.tasks[t.task_id]
            if task.status == "accepted":
                return True
            if task.status == "superseded" or any(run.tasks[d].status != "accepted" for d in t.depends_on):
                return None  # D-054: an earlier phase was reopened; the drive loop goes back to it
            current = task.current
            last = current[-1] if current else None

            # D-029: finish whatever the log shows as unfinished, without redoing any logged step.
            if last and last.ended_by is None:
                self.close_interrupted(t, last)
                continue
            if last and last.ended_by == "submitted" and last.audit is None:
                self.current = (t.task_id, last.n)
                self.audit(t, last.n, last.submission or {})
                continue
            if last and last.audit and last.audit.verdict == "reject" and self.reopen_upstream(t, last.n):
                return None  # D-054: the sweep blamed an earlier phase, now reopened
            if last and last.audit and last.audit.verdict == "accept":
                counted = sum(a.charged for a in current)
                where = f"{last.n}/{self.max_attempts}" if counted == last.n else \
                    f"{last.n} ({counted}/{self.max_attempts} counted)"
                self.emit(ev.TaskAccepted, task_id=t.task_id, attempt=last.n, reason=f"accepted on attempt {where}")
                return True

            # D-054: a phase the auditor keeps failing stops, even with attempts left.
            failed = self.failed_sweeps(t.task_id)
            if failed >= SWEEPS_PER_PHASE:
                self.emit(ev.TaskStopped, task_id=t.task_id,
                          reason=f"{failed}/{SWEEPS_PER_PHASE} auditor sweeps failed ({', '.join(self.sweep_ids(t.task_id))})",
                          next_action="Read the auditor's problems in the record (show --expert auditor); change the "
                                      "task or its inputs so they can be met, then start a new run.")
                return False

            # D-034: only attempts charged to the expert count toward the limit (D-054: since the last reopen).
            if sum(a.charged for a in current) >= self.max_attempts:
                self.stop(t, task.model_copy(update={"attempts": current}))
                return False

            n = (task.attempts[-1].n if task.attempts else 0) + 1
            brief = self.brief_for(t, current, brief_criteria)
            self.current = (t.task_id, n)
            self.emit(ev.AttemptStarted, task_id=t.task_id, attempt=n, expert=t.expert.role, brief=brief)
            for c in sorted(dropped):
                self.emit(ev.FaultInjected, task_id=t.task_id, attempt=n, fault="drop-criterion",
                          detail=f"{c} removed from the implementer brief")

            ctx = AttemptContext(self.log, self.run_id, t.task_id, n)
            delegated = None
            if s.flow == "m3" and t.expert not in (RESEARCHER, AUDITOR):  # D-052 (1): every M3 expert can delegate research
                delegated = {"research": (RESEARCH_TOOL, lambda inp, t=t, n=n: self.research(t, n, inp["question"]))}
            result = run_attempt(self.client, ctx, t.expert.config, toolbox, brief, self.limits, self.sleep,
                                 delegated=delegated)
            if result.ended_by == "submitted" and t.task_id == self.crash_task:
                # D-030: the submit is in the log; die before attempt_ended, as a killed process would.
                self.emit(ev.FaultInjected, task_id=t.task_id, attempt=n, fault="crash-after-submit",
                          detail="process killed after submit was logged, before the attempt was marked ended")
                self.crash_task = None
                self.crash()
            files = (result.submission or {}).get("files", [])
            self.emit(ev.AttemptEnded, task_id=t.task_id, attempt=n, ended_by=result.ended_by,
                      turns_used=result.turns_used, elapsed_s=result.elapsed_s,
                      output_ref=", ".join(files) or None, error=result.error, traceback=result.traceback)
            if result.ended_by == "submitted" and t.expert is ARCHITECT and self.weaken_term:
                self.weaken_criteria(t, n, result.submission)
            if result.ended_by in API_HALTS:
                status, next_action = API_HALTS[result.ended_by]
                raise RunHalted(status, f"{t.task_id} attempt {n}: {result.ended_by} ({result.error})", next_action)

    def close_interrupted(self, t: Task, a: ev.AttemptState) -> None:
        """D-029: log how an attempt that died mid-way ended, from what its steps show. Nothing is re-run.

        D-035: if it died during an edit, first make the file match the log.
        D-052 (10): if it died while a research call ran, that sub-task and this attempt are closed
        as interrupted and neither is charged; findings already accepted stay in the ledger.
        """
        run = self.state()
        open_research = [ts for ts in run.tasks.values() if ts.parent == t.task_id and ts.parent_attempt == a.n
                         and ts.expert == RESEARCHER.role and ts.status not in ("accepted", "stopped")]
        for sub in open_research:
            last = sub.attempts[-1] if sub.attempts else None
            if last and last.ended_by is None:
                self.emit(ev.AttemptEnded, task_id=sub.task_id, attempt=last.n, ended_by="interrupted",
                          turns_used=sum(isinstance(x, ev.ModelTurn) for x in last.steps), elapsed_s=0.0,
                          error="the process died during this research call")
            self.emit(ev.TaskStopped, task_id=sub.task_id, reason="the process died during this research call",
                      next_action=f"None: {t.task_id} is retried and can ask again.")
        if open_research:
            self.end_caller_attempt(t, a.n, f"the process died during research {open_research[0].task_id}")
            return
        submission = a.submission
        last_ts = a.steps[-1].ts if a.steps else a.started_at
        elapsed = (last_ts - a.started_at).total_seconds() if a.started_at else 0.0
        turns = sum(isinstance(x, ev.ModelTurn) for x in a.steps)
        files = (submission or {}).get("files", [])
        note, halt = self.reconcile_edit(t, a)
        self.emit(ev.AttemptEnded, task_id=t.task_id, attempt=a.n,
                  ended_by="submitted" if submission is not None and halt is None else "interrupted",
                  turns_used=turns, elapsed_s=elapsed, output_ref=", ".join(files) or None, error=note)
        if halt:
            raise halt

    def reconcile_edit(self, t: Task, a: ev.AttemptState) -> tuple[str | None, RunHalted | None]:
        """D-035: compare a file the process died while editing with the edit's logged intent.

        Returns a note for attempt_ended, and a RunHalted when the file can't be explained.
        """
        edit = a.unfinished_edit
        if edit is None:
            return None, None
        shown = f"{t.folder}/{edit.path}"
        target = self.run_dir / t.folder / edit.path
        current = target.read_text() if target.exists() else None
        if current == edit.before:
            return f"died during edit_file on {shown}, before the write; the file is unchanged", None
        if current is not None and sha256(current) == edit.after_sha256:
            if edit.before is None:
                target.unlink()
            else:
                target.write_text(edit.before)
            self.emit(ev.ToolRolledBack, task_id=t.task_id, attempt=a.n, path=edit.path,
                      detail="written but never logged before the process died; restored to its content "
                             "before the edit" + (" (removed: it didn't exist)" if edit.before is None else ""))
            return f"died during edit_file on {shown}, after the write; the edit was rolled back", None
        note = f"died during edit_file on {shown}; the file matches neither its content before that edit nor after it"
        return note, RunHalted(
            "stopped", f"{t.task_id} attempt {a.n} {note}",
            f"Inspect {shown}: the process died while editing it, and something else has changed it since. "
            f"Put it in the state you want (it was left untouched), then resume.")

    def feedback_for(self, t: Task, attempts: list[ev.AttemptState]) -> str | None:
        """What the next brief says about the attempts so far, from the log (D-023, D-027, D-034)."""
        if not attempts:
            return None
        a = attempts[-1]
        if not a.charged:
            # Not the expert's doing: repeat what that attempt was told, and say why it was cut short.
            earlier = self.feedback_for(t, attempts[:-1])
            return "\n\n".join(x for x in (earlier, ENDING_NOTES[a.ended_by]) if x)
        if a.audit is None:
            return ENDING_NOTES[a.ended_by]
        feedback = a.audit.feedback
        if t.expert is IMPLEMENTER:
            known = {c.id for c in t.criteria}
            feedback += self.preserve_and_repair(self.failed_per_attempt(attempts), known)
        return feedback

    def accepted_suite(self, t: Task) -> tuple[Path, list[str]]:
        """The implementer's test-writer task's accepted audit folder and test files, from the log (D-029)."""
        tests = t.depends_on[0]
        a = self.accepted_attempt(self.state().tasks[tests])
        files = (a.submission or {}).get("files", [])
        return self.run_dir / "audit" / f"{tests}-attempt-{a.n}", [Path(f).name for f in files]

    def audit(self, t: Task, n: int, submission: dict) -> AuditResult:
        s = self.scenario
        files = submission.get("files", [])
        source = self.run_dir / t.folder
        audit_dir = self.run_dir / "audit" / f"{t.task_id}-attempt-{n}"
        if t.expert is AUDITOR:  # V9: the verdict itself is checked before anyone acts on it
            _, phases, _, known = self.sweep_material(t)
            audit = audit_sweep(SweepVerdict.model_validate(submission), phases, known)
        elif t.expert is RESEARCHER:  # D-039: deterministic rules on the artifacts
            audit = audit_research(ResearchAnswer.model_validate(submission), self.research_sources(),
                                   web_snapshots(self.state(), self.run_dir / "web"))
        elif t.expert is ANALYST:
            audit = audit_prd(Prd.model_validate(submission), [e.finding for e in ledger(self.state())])
        elif t.expert is ARCHITECT:
            audit = audit_spec(Spec.model_validate(submission), self.hand_in(ANALYST, Prd),
                               interface=(Path(s.module).stem, s.function) if s.module else None)  # D-057
        elif t.expert is TEST_WRITER:
            audit = audit_test_suite(source, files, audit_dir, s.input_files, t.module, t.function, t.criteria,
                                     input_root=s.input_root, base=self.earlier_units(t),
                                     reserved={e.path: e.unit for e in self.earlier_suites(t)})
            if audit.tests:  # D-019: built from what pytest collected, not from the model's claims
                self.emit(ev.TestsWritten, task_id=t.task_id, attempt=n, files=files, tests=audit.tests)
        else:
            suite_dir, suite_files = self.accepted_suite(t)
            tamper = None
            if s.corrupts_output():
                tamper = lambda audit_dir: self.corrupt_output(t, audit_dir)  # noqa: E731
                self.emit(ev.FaultInjected, task_id=t.task_id, attempt=n, fault="corrupt-output",
                          detail=f"{t.module} replaced in the audit copy by a version that returns []")
            audit = audit_implementation(source, files, suite_dir, suite_files, audit_dir,
                                         s.input_files, t.module, t.criteria, tamper=tamper, input_root=s.input_root,
                                         base=self.earlier_units(t), earlier=self.earlier_suites(t))
        if audit.verdict == "accept" and s.flow == "m3" and t.expert.role in SWEPT:
            audit = self.sweep(t, n, audit)  # D-054: one audit_completed per attempt, after the sweep
        self.emit(ev.AuditCompleted, task_id=t.task_id, attempt=n, verdict=audit.verdict,
                  evidence=audit.evidence, failed_criteria=audit.failed_criteria, feedback=audit.feedback)
        return audit

    # ---------- The auditor's sweep (D-054) ----------

    def sweep_ids(self, task_id: str) -> list[str]:
        return [ts.task_id for ts in self.state().tasks.values()
                if ts.parent == task_id and ts.expert == AUDITOR.role]

    def failed_sweeps(self, task_id: str) -> int:
        """Sweeps of this phase whose accepted verdict was fail, over the task's whole life."""
        run = self.state()
        return sum(run.tasks[i].status == "accepted" and self.hand_in_of(i).get("verdict") == "fail"
                   for i in self.sweep_ids(task_id))

    def sweep(self, t: Task, n: int, rules: AuditResult) -> AuditResult:
        """Run (or, after a crash, finish) the auditor's sweep of attempt n, and turn its verdict into
        the attempt's audit. A problem in this phase rejects the attempt with the auditor's feedback."""
        phase = SWEPT[t.expert.role]
        run = self.state()
        existing = next((run.tasks[i] for i in self.sweep_ids(t.task_id) if run.tasks[i].parent_attempt == n), None)
        sub_id = existing.task_id if existing else f"{t.task_id}.A{len(self.sweep_ids(t.task_id)) + 1}"
        sub = Task(sub_id, AUDITOR, f"sweeps/{sub_id}", [], goal=f"Sweep the {phase} ({t.task_id} attempt {n})",
                   parent=t.task_id, parent_attempt=n)
        if existing is None:
            self.create(sub)
        outer = self.current
        try:
            accepted = self.run_task(sub)
        finally:
            self.current = outer
        self.write_views()
        if not accepted:
            raise RunHalted("stopped", f"auditor {sub_id} gave no usable verdict on {t.task_id} attempt {n}",
                            f"Read {sub_id}'s attempts (show --expert auditor); fix the cause, then start a new run.")
        v = SweepVerdict.model_validate(self.hand_in_of(sub_id))
        if v.verdict == "pass":
            return AuditResult(verdict="accept", evidence=rules.evidence + [f"OK sweep {sub_id}: {v.summary}"],
                               tests=rules.tests)
        lines = [f"[{', '.join(p.ids)}] ({p.phase}) {p.problem} Fix: {p.fix}" for p in v.problems]
        earliest = min((p.phase for p in v.problems), key=PHASES.index)
        if earliest != phase:  # D-054 (4): run_task reopens that phase once this verdict is logged
            return AuditResult(verdict="reject", evidence=rules.evidence + [
                f"FAIL sweep {sub_id}: {v.summary} The fault is in the {earliest}, which is reopened."] + lines,
                feedback="", tests=rules.tests)
        mine = [x for x, p in zip(lines, v.problems) if p.phase == phase]
        return AuditResult(
            verdict="reject", evidence=rules.evidence + [f"FAIL sweep {sub_id}: {v.summary}"] + mine,
            feedback=f"The auditor ({sub_id}) found problems in your {phase}:\n" + "\n".join(f"- {x}" for x in mine),
            tests=rules.tests)

    def reopen_upstream(self, t: Task, n: int) -> bool:
        """D-054 (4): if attempt n's sweep blamed an earlier phase, reopen it and the phases after it, and
        supersede the unit tasks built on them. Safe to repeat on a resume: a reopen is logged once."""
        run = self.state()
        sweep = next((run.tasks[i] for i in self.sweep_ids(t.task_id)
                      if run.tasks[i].parent_attempt == n and run.tasks[i].status == "accepted"), None)
        if sweep is None:
            return False
        v = SweepVerdict.model_validate(self.hand_in_of(sweep.task_id))
        if v.verdict == "pass":
            return False
        earliest = min((p.phase for p in v.problems), key=PHASES.index)
        if earliest == SWEPT[t.expert.role]:
            return False
        if any(r.by == sweep.task_id for ts in run.tasks.values() for r in ts.reopens):
            return True  # already reopened (e.g. before a crash)
        blamed = next(x for x in self.tasks if x.parent is None and x.unit is None and SWEPT[x.expert.role] == earliest)
        sent_back = 0  # D-063: times a sweep sent this phase back since the last change request
        for r in run.tasks[blamed.task_id].reopens:
            sent_back = 0 if r.by.startswith("CR") else sent_back + r.blamed
        if sent_back >= REOPENS_PER_PHASE:
            raise RunHalted("stopped", f"the auditor sent the {earliest} ({blamed.task_id}) back {sent_back + 1} times "
                            f"({sweep.task_id} was the last): the auditor and the {blamed.expert.role} keep disagreeing",
                            f"Read the auditor's problems (show --expert auditor) and {blamed.task_id}'s last hand-in; "
                            f"change the task or its inputs, or request a change that settles the disagreement.")
        problems = "\n".join(f"- [{', '.join(p.ids)}] ({p.phase}) {p.problem} Fix: {p.fix}" for p in v.problems)
        self.reopen(earliest, sweep.task_id, f"The auditor ({sweep.task_id}), sweeping {t.task_id} attempt {n}, "
                                             f"found:\n{problems}")
        return True

    def reopen(self, phase: str, by: str, found: str) -> None:
        """D-054 (4), D-056: send `phase` back, reopen the phases after it to rebuild on it, and supersede
        the unit tasks built on them. Upstream accepted work is kept."""
        run = self.state()
        phases = [x for x in self.tasks if x.parent is None and x.unit is None]  # T1 analyst, T2 architect
        first = next(i for i, x in enumerate(phases) if SWEPT[x.expert.role] == phase)
        for i, x in enumerate(phases[first:]):
            last = run.tasks[x.task_id].attempts[-1].n if run.tasks[x.task_id].attempts else 0
            reason = (f"{found}\nYour {phase} is sent back: fix what is named, keep what was right." if i == 0
                      else f"The {phase} you build on was revised. {found}")
            self.emit(ev.TaskReopened, task_id=x.task_id, by=by, reason=reason, blamed=i == 0, after_attempt=last)
        for ts in run.tasks.values():
            if ts.unit and ts.status != "superseded":
                self.emit(ev.TaskSuperseded, task_id=ts.task_id, by=by,
                          reason=f"built on the {phase} that {by} sent back; rebuilt from the new spec")

    def sweep_material(self, sub: Task) -> tuple[str, list[str], dict, set[str]]:
        """What the auditor reviews for the hand-in it sweeps: (phase, phases it may blame, material, known IDs)."""
        run = self.state()
        parent = run.tasks[sub.parent]
        submission = next(a for a in parent.attempts if a.n == sub.parent_attempt).submission or {}
        phase = SWEPT[parent.expert]
        prd = Prd.model_validate(submission) if phase == "prd" else self.hand_in(ANALYST, Prd)
        cited = {c for item in prd.in_scope + prd.requirements for c in item.cites}
        findings = [e.finding.model_dump() for e in ledger(run) if e.finding.id in cited]
        known = {x.id for x in prd.in_scope + prd.out_of_scope + prd.requirements + prd.open_questions}
        known |= {f["id"] for f in findings}
        material: dict = {"task": self.scenario.goal}
        if self.user_decisions():  # D-056: they override the task's text
            material["user_decisions"] = self.user_decisions()
        if phase == "prd":
            material |= {"prd": submission, "findings_it_cites": findings}
        elif phase == "spec":
            spec = Spec.model_validate(submission)
            known |= {u.id for u in spec.units} | {c.id for u in spec.units for c in u.criteria}
            material |= {"prd": prd.model_dump(), "findings_the_prd_cites": findings, "spec": submission}
        else:
            spec = self.hand_in(ARCHITECT, Spec)
            unit = next(u for u in spec.units if u.id == parent.unit)
            others = [u for u in spec.units if u.id != unit.id]  # D-063: a requirement may be another unit's job
            known |= {u.id for u in spec.units} | {c.id for u in spec.units for c in u.criteria}
            folder = self.run_dir / next(x.folder for x in self.tasks if x.task_id == parent.task_id)
            tests = {f: (folder / f).read_text() for f in submission.get("files", []) if (folder / f).is_file()}
            attempt = next(a for a in parent.attempts if a.n == sub.parent_attempt)
            known |= {c.name for c in (attempt.tests.tests if attempt.tests else [])}
            material |= {"prd_requirements": [r.model_dump() for r in prd.requirements],
                         "unit": unit.model_dump(), "test_files": tests}
            if others:
                material["other_units_not_under_review"] = [
                    {"id": u.id, "module": u.module, "function": u.function,
                     "criteria": [{"id": c.id, "text": c.text, "cites": c.cites} for c in u.criteria]} for u in others]
        return phase, PHASES[:PHASES.index(phase) + 1], material, known

    def weaken_criteria(self, t: Task, n: int, submission: dict) -> None:
        """D-054 fault: every criterion citing a requirement that mentions the term is rewritten to test
        something else, keeping its ID and citations, so every rule still passes. Logged with the
        rewritten spec, which is what gets audited and kept."""
        term = self.weaken_term.lower()
        targets = {r.id for r in self.hand_in(ANALYST, Prd).requirements if term in r.text.lower()}
        spec = Spec.model_validate(submission)
        changed = []
        for u in spec.units:
            for c in u.criteria:
                if targets & set(c.cites):
                    c.text = WEAKENED_TEXT.format(function=u.function)
                    changed.append(c.id)
        if not changed:
            return  # not fired: the expectation's faults_fired says so
        self.emit(ev.FaultInjected, task_id=t.task_id, attempt=n, fault="weaken-criterion",
                  detail=f"{', '.join(changed)} (citing {', '.join(sorted(targets))}) rewritten to test something else",
                  replacement=spec.model_dump())
        self.weaken_term = None

    @staticmethod
    def failed_per_attempt(attempts: list[ev.AttemptState]) -> list[tuple[int, set[str]]]:
        """(attempt number, failed criteria) for every audited attempt, from the log."""
        return [(a.n, set(a.audit.failed_criteria)) for a in attempts if a.audit]

    @staticmethod
    def preserve_and_repair(failed_per_attempt: list[tuple[int, set[str]]], known: set[str]) -> str:
        """D-027: tell a retry what it must keep and what it broke, in criteria only (D-011)."""
        (_, now), earlier = failed_per_attempt[-1], failed_per_attempt[:-1]
        lines = []
        keep = sorted(known - now)
        if keep:
            lines.append(f"Keep passing: {', '.join(keep)}. Your current code meets these; don't break them.")
        for c in sorted(now):
            passed_in = [n for n, failed in earlier if c not in failed]
            if passed_in:
                lines.append(f"Regressed: {c} passed in attempt {passed_in[-1]} but fails now. "
                             f"Restore it without losing what now passes.")
        return ("\n" + "\n".join(lines)) if lines else ""

    @staticmethod
    def alternated(failed_per_attempt: list[tuple[int, set[str]]], claim: set[str]) -> bool:
        """Did failures move between the claimed criteria (each passed once, failed once, never all met)?

        A flag for people, not a decision (D-027): a regression produces the same pattern.
        """
        failed = [f for _, f in failed_per_attempt]
        return (
            all(any(c in f for f in failed) and any(c not in f for f in failed) for c in claim)
            and all(claim & f for f in failed)
        )

    @staticmethod
    def corrupt_output(t: Task, audit_dir: Path) -> None:
        """D-025 fault: the audited module always returns [], whatever the expert wrote."""
        (audit_dir / t.module).write_text(f"def {t.function}(*args, **kwargs):\n    return []\n")

    def stop(self, t: Task, task: ev.TaskState) -> None:
        """D-023: say why the task stopped and what the user should do next, from the log."""
        known = {c.id for c in t.criteria}
        history: list[str] = []          # per-attempt outcome, for the stop reason
        claimed: set[str] = set()        # criteria the expert has said conflict (D-027: recorded, never decisive)
        summary = ""
        audited: list[ev.AttemptState] = []
        for a in task.attempts:
            if not a.charged:
                continue
            submission = a.submission or {}
            summary = submission.get("summary", summary)
            if a.audit is None:
                history.append(f"attempt {a.n}: {a.ended_by}")
                continue
            audited.append(a)
            # D-027: a conflict claim is recorded and flagged, but never ends a task: pass/fail results
            # can't tell a conflict from a regression, so only the attempt limit stops a task.
            line = f"attempt {a.n}: rejected on {', '.join(a.audit.failed_criteria) or 'structure'}"
            declared = sorted(set(submission.get("conflicting_criteria", [])) & known)
            if declared:
                claimed |= set(declared)
                pattern = ("failures alternated between them, consistent with a conflict but not proof"
                           if self.alternated(self.failed_per_attempt(audited), set(declared))
                           else "not shown by the audits")
                line += f" (expert reports a {'/'.join(declared)} conflict; {pattern})"
            history.append(line)

        involved = sorted({c for a in audited for c in a.audit.failed_criteria})
        reason = f"{len(history)}/{self.max_attempts} attempts without acceptance ({'; '.join(history)})"
        uncounted = sum(not a.charged for a in task.attempts)
        if uncounted:  # D-034
            reason += f" (+{uncounted} cut short by the API or the harness, not counted)"
        if summary:
            reason += f". Expert's last note: {summary}"
        if claimed:
            next_action = (f"Suspected conflict between {', '.join(sorted(claimed))} (reported by the expert, not "
                           f"provable from test results). Decide which criterion applies, change the criteria, "
                           f"then re-run.")
        elif involved:
            next_action = (f"Review criteria {', '.join(involved)}: they could not be met within "
                           f"{self.max_attempts} attempts. Change the criteria or the task, then re-run.")
        else:
            next_action = "Inspect the attempts in the record (no audit verdict was reached), fix the cause, then re-run."
        if summary:  # D-025 (A): the expert's own explanation travels with the next action
            next_action += f" Expert's note: {summary}"
        self.emit(ev.TaskStopped, task_id=t.task_id, reason=reason, next_action=next_action)
