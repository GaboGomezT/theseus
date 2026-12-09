"""The orchestrator: delegation, task tracking, auditing and re-running, in plain code (D-001, D-012).

For M1 the plan is fixed (we play the planner): T1 test writer → T2 implementer (D-007).
Every decision is appended to the event log before anything acts on it (D-005), and the
rules for accept / retry / stop are D-023.

The log is what the harness believes (D-029): each step of a task is chosen from the task's
state as replayed from the log, never from local variables. So a fresh run and a resumed run
take the same path, and a resume continues from the last thing the log shows.
"""

import os
import shutil
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import anthropic

from harness import events as ev
from harness.agent_loop import AttemptContext, Limits, run_attempt
from harness.auditor import AuditResult, audit_implementation, audit_test_suite
from harness.experts import IMPLEMENTER, TEST_WRITER, Expert
from harness.faults import ApiFault, ToolFault
from harness.tools import Toolbox, sha256

MAX_ATTEMPTS = 3  # D-004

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
}

# D-028: API failures only a person (or time) can fix end the run; they are never charged to the expert.
API_HALTS = {
    "api_unavailable": ("interrupted", "The API stayed unavailable after every retry. Resume the run when it is back."),
    "api_rejected": ("stopped", "The API refused the request. Check the API key or the request, then resume."),
}
HARNESS_BUG_ACTION = "A bug in the harness stopped the run. Fix the bug shown in the traceback, then resume."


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
    module: str
    function: str
    input_files: list[Path]
    criteria: list[ev.Criterion]
    faults: list[str]

    @classmethod
    def load(cls, module: ModuleType, variant: str) -> "Scenario":
        v = module.VARIANTS[variant]
        return cls(
            name=module.NAME, variant=variant, goal=module.GOAL, module=module.MODULE,
            function=module.FUNCTION, input_files=module.INPUT_FILES,
            criteria=v["criteria"], faults=v["faults"],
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
    ):
        self.client = client
        self.sleep = sleep
        self.scenario = scenario
        self.max_attempts = max_attempts
        self.limits = limits
        self.run_id = run_id or f"run-{datetime.now(UTC):%Y%m%d-%H%M%S}-{scenario.name}-{scenario.variant}"
        self.run_dir = runs_root / self.run_id
        self.log = ev.EventLog(self.run_dir, self.run_id)
        self.tasks = [
            Task("T1", TEST_WRITER, folder="tests", depends_on=[]),
            Task("T2", IMPLEMENTER, folder="workspace", depends_on=["T1"]),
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
        for t in self.tasks:
            self.emit(ev.TaskCreated, task_id=t.task_id, expert=t.expert.role, goal=s.goal,
                      criteria=s.criteria, depends_on=t.depends_on)
        return self.drive()

    def resume(self) -> ev.RunState:
        """D-029, D-033: continue a run from the last thing its log shows."""
        run = self.state()
        if run.status == "completed":
            raise NotResumable("the run already completed")
        stopped = [t for t in run.tasks.values() if t.status == "stopped"]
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
            for i, t in enumerate(self.tasks):
                if not self.run_task(t):
                    not_started = [x.task_id for x in self.tasks[i + 1:]]
                    reason = f"{t.task_id} stopped" + (f"; {', '.join(not_started)} not started" if not_started else "")
                    self.emit(ev.RunEnded, status="stopped", reason=reason)
                    return self.state()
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
        return self.state()

    # ---------- One task: attempts until accept or the limit (D-023) ----------

    def run_task(self, t: Task) -> bool:
        """Take the task's next step, as its replayed state says, until it is accepted or stopped."""
        s = self.scenario
        folder = self.run_dir / t.folder
        folder.mkdir(parents=True, exist_ok=True)
        for f in s.input_files:  # D-016: inputs are copied into each expert's own folder (once: D-029)
            if not (folder / f.name).exists():
                shutil.copy(f, folder / f.name)
        toolbox = Toolbox(folder, t.expert.tools, fault=self.tool_fault)
        dropped = s.dropped_criteria() if t.expert is IMPLEMENTER else set()
        brief_criteria = [c for c in s.criteria if c.id not in dropped]

        while True:
            task = self.state().tasks[t.task_id]
            if task.status == "accepted":
                return True
            last = task.attempts[-1] if task.attempts else None

            # D-029: finish whatever the log shows as unfinished, without redoing any logged step.
            if last and last.ended_by is None:
                self.close_interrupted(t, last)
                continue
            if last and last.ended_by == "submitted" and last.audit is None:
                self.current = (t.task_id, last.n)
                self.audit(t, last.n, (last.submission or {}).get("files", []))
                continue
            if last and last.audit and last.audit.verdict == "accept":
                counted = sum(a.charged for a in task.attempts)
                where = f"{last.n}/{self.max_attempts}" if counted == last.n else \
                    f"{last.n} ({counted}/{self.max_attempts} counted)"
                self.emit(ev.TaskAccepted, task_id=t.task_id, attempt=last.n, reason=f"accepted on attempt {where}")
                return True

            # D-034: only attempts charged to the expert count toward the limit.
            if sum(a.charged for a in task.attempts) >= self.max_attempts:
                self.stop(t, task)
                return False

            n = (last.n if last else 0) + 1
            brief = t.expert.build_brief(s.goal, brief_criteria, self.feedback_for(t, task.attempts))
            self.current = (t.task_id, n)
            self.emit(ev.AttemptStarted, task_id=t.task_id, attempt=n, expert=t.expert.role, brief=brief)
            for c in sorted(dropped):
                self.emit(ev.FaultInjected, task_id=t.task_id, attempt=n, fault="drop-criterion",
                          detail=f"{c} removed from the implementer brief")

            ctx = AttemptContext(self.log, self.run_id, t.task_id, n)
            result = run_attempt(self.client, ctx, t.expert.config, toolbox, brief, self.limits, self.sleep)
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
            if result.ended_by in API_HALTS:
                status, next_action = API_HALTS[result.ended_by]
                raise RunHalted(status, f"{t.task_id} attempt {n}: {result.ended_by} ({result.error})", next_action)

    def close_interrupted(self, t: Task, a: ev.AttemptState) -> None:
        """D-029: log how an attempt that died mid-way ended, from what its steps show. Nothing is re-run.

        D-035: if it died during an edit, first make the file match the log.
        """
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
            known = {c.id for c in self.scenario.criteria}
            feedback += self.preserve_and_repair(self.failed_per_attempt(attempts), known)
        return feedback

    def accepted_suite(self) -> tuple[Path, list[str]]:
        """T1's accepted audit folder and test files, from the log (D-029: survives a resume)."""
        t1 = self.state().tasks["T1"]
        a = next(a for a in t1.attempts if a.audit and a.audit.verdict == "accept")
        files = (a.submission or {}).get("files", [])
        return self.run_dir / "audit" / f"T1-attempt-{a.n}", [Path(f).name for f in files]

    def audit(self, t: Task, n: int, files: list[str]) -> AuditResult:
        s = self.scenario
        source = self.run_dir / t.folder
        audit_dir = self.run_dir / "audit" / f"{t.task_id}-attempt-{n}"
        if t.expert is TEST_WRITER:
            audit = audit_test_suite(source, files, audit_dir, s.input_files, s.module, s.function, s.criteria)
            if audit.tests:  # D-019: built from what pytest collected, not from the model's claims
                self.emit(ev.TestsWritten, task_id=t.task_id, attempt=n, files=files, tests=audit.tests)
        else:
            suite_dir, suite_files = self.accepted_suite()
            tamper = None
            if s.corrupts_output():
                tamper = self.corrupt_output
                self.emit(ev.FaultInjected, task_id=t.task_id, attempt=n, fault="corrupt-output",
                          detail=f"{s.module} replaced in the audit copy by a version that returns []")
            audit = audit_implementation(source, files, suite_dir, suite_files, audit_dir,
                                         s.input_files, s.module, s.criteria, tamper=tamper)
        self.emit(ev.AuditCompleted, task_id=t.task_id, attempt=n, verdict=audit.verdict,
                  evidence=audit.evidence, failed_criteria=audit.failed_criteria, feedback=audit.feedback)
        return audit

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

    def corrupt_output(self, audit_dir: Path) -> None:
        """D-025 fault: the audited module always returns [], whatever the expert wrote."""
        f = self.scenario.function
        (audit_dir / self.scenario.module).write_text(f"def {f}(*args, **kwargs):\n    return []\n")

    def stop(self, t: Task, task: ev.TaskState) -> None:
        """D-023: say why the task stopped and what the user should do next, from the log."""
        known = {c.id for c in self.scenario.criteria}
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
