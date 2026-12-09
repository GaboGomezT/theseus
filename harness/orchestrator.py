"""The orchestrator: delegation, task tracking, auditing and re-running, in plain code (D-001, D-012).

For M1 the plan is fixed (we play the planner): T1 test writer → T2 implementer (D-007).
Every decision is appended to the event log before anything acts on it (D-005), and the
rules for accept / retry / stop are D-023.
"""

import shutil
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import anthropic

from harness import events as ev
from harness.agent_loop import AttemptContext, AttemptResult, Limits, run_attempt
from harness.auditor import AuditResult, audit_implementation, audit_test_suite
from harness.experts import IMPLEMENTER, TEST_WRITER, Expert
from harness.faults import ApiFault, ToolFault
from harness.tools import Toolbox

MAX_ATTEMPTS = 3  # D-004

ENDING_NOTES = {  # D-023: the note a retry brief gets when the previous attempt didn't reach an audit
    "turn_limit": "Your previous attempt ran out of turns without calling submit. Your work is still in your workspace.",
    "timeout": "Your previous attempt ran out of time without calling submit. Your work is still in your workspace.",
}

# D-028: API failures only a person (or time) can fix end the run; they are never charged to the expert.
API_HALTS = {
    "api_unavailable": ("interrupted", "The API stayed unavailable after every retry. Resume the run when it is back."),
    "api_rejected": ("stopped", "The API refused the request. Check the API key or the request, then resume."),
}
HARNESS_BUG_ACTION = "A bug in the harness stopped the run. Fix the bug shown in the traceback, then resume."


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
        self.accepted_suite: tuple[Path, list[str]] | None = None  # T1's audit folder + test files
        self.current: tuple[str, int] | None = None  # (task, attempt) in progress, to locate errors and faults

        # D-030: staged failures, each fired once per run and recorded when it fires.
        tool = scenario.fault_arg("tool-exception")
        self.tool_fault = ToolFault(tool, self.fault_recorder("tool-exception")) if tool else None
        status = scenario.fault_arg("api-error")
        if status:
            self.client = ApiFault(client, int(status), self.fault_recorder("api-error"))

    def emit(self, event_class, **fields):
        return self.log.append(event_class(run_id=self.run_id, **fields))

    def fault_recorder(self, fault: str):
        """What a fault calls when it fires: a fault_injected event on the attempt in progress."""
        def record(detail: str) -> None:
            task_id, attempt = self.current
            self.emit(ev.FaultInjected, task_id=task_id, attempt=attempt, fault=fault, detail=detail)
        return record

    # ---------- The run ----------

    def run(self) -> ev.RunState:
        s = self.scenario
        self.emit(ev.RunStarted, scenario=f"{s.name}:{s.variant}", max_attempts=self.max_attempts,
                  max_turns=self.limits.max_turns, timeout_s=self.limits.timeout_s, faults=s.faults)
        for t in self.tasks:
            self.emit(ev.TaskCreated, task_id=t.task_id, expert=t.expert.role, goal=s.goal,
                      criteria=s.criteria, depends_on=t.depends_on)

        try:
            # Tasks are in dependency order, so the first stopped task blocks everything after it (D-023).
            for i, t in enumerate(self.tasks):
                if not self.run_task(t):
                    not_started = [x.task_id for x in self.tasks[i + 1:]]
                    reason = f"{t.task_id} stopped" + (f"; {', '.join(not_started)} not started" if not_started else "")
                    self.emit(ev.RunEnded, status="stopped", reason=reason)
                    return ev.replay(self.log.read())
        except RunHalted as h:
            self.emit(ev.RunEnded, status=h.status, reason=h.reason, next_action=h.next_action)
            return ev.replay(self.log.read())
        except Exception as e:
            # D-028: a bug in our own code. Log it with its traceback and stop; the expert isn't blamed.
            task_id, attempt = self.current or (None, None)
            self.emit(ev.HarnessError, task_id=task_id, attempt=attempt, traceback=traceback.format_exc())
            where = f" in {task_id} attempt {attempt}" if task_id else ""
            self.emit(ev.RunEnded, status="stopped", reason=f"harness error{where}: {type(e).__name__}: {e}",
                      next_action=HARNESS_BUG_ACTION)
            return ev.replay(self.log.read())

        self.emit(ev.RunEnded, status="completed", reason="all tasks accepted")
        return ev.replay(self.log.read())

    # ---------- One task: attempts until accept or the limit (D-023) ----------

    def run_task(self, t: Task) -> bool:
        s = self.scenario
        folder = self.run_dir / t.folder
        folder.mkdir(parents=True, exist_ok=True)
        for f in s.input_files:  # D-016: inputs are copied into each expert's own folder
            shutil.copy(f, folder / f.name)
        toolbox = Toolbox(folder, t.expert.tools, fault=self.tool_fault)

        dropped = s.dropped_criteria() if t.expert is IMPLEMENTER else set()
        brief_criteria = [c for c in s.criteria if c.id not in dropped]
        feedback: str | None = None
        history: list[str] = []          # per-attempt outcome, for the stop reason
        last_summary = ""
        known = {c.id for c in s.criteria}
        claimed: set[str] = set()        # criteria the expert has said conflict (D-027: recorded, never decisive)

        for n in range(1, self.max_attempts + 1):
            brief = t.expert.build_brief(s.goal, brief_criteria, feedback)
            self.current = (t.task_id, n)
            self.emit(ev.AttemptStarted, task_id=t.task_id, attempt=n, expert=t.expert.role, brief=brief)
            for c in sorted(dropped):
                self.emit(ev.FaultInjected, task_id=t.task_id, attempt=n, fault="drop-criterion",
                          detail=f"{c} removed from the implementer brief")

            ctx = AttemptContext(self.log, self.run_id, t.task_id, n)
            result = run_attempt(self.client, ctx, t.expert.config, toolbox, brief, self.limits, self.sleep)
            submission = result.submission or {}
            files = submission.get("files", [])
            last_summary = submission.get("summary", last_summary)
            declared = sorted(set(submission.get("conflicting_criteria", [])) & known)
            self.emit(ev.AttemptEnded, task_id=t.task_id, attempt=n, ended_by=result.ended_by,
                      turns_used=result.turns_used, elapsed_s=result.elapsed_s,
                      output_ref=", ".join(files) or None, error=result.error, traceback=result.traceback)

            if result.ended_by in API_HALTS:
                status, next_action = API_HALTS[result.ended_by]
                raise RunHalted(status, f"{t.task_id} attempt {n}: {result.ended_by} ({result.error})", next_action)
            if result.ended_by != "submitted":
                feedback = ENDING_NOTES[result.ended_by]
                history.append(f"attempt {n}: {result.ended_by}")
                continue

            audit = self.audit(t, n, files)
            if audit.verdict == "accept":
                self.emit(ev.TaskAccepted, task_id=t.task_id, attempt=n,
                          reason=f"accepted on attempt {n}/{self.max_attempts}")
                return True
            failed_per_attempt = self.failed_per_attempt(t.task_id)
            feedback = audit.feedback
            if t.expert is IMPLEMENTER:
                feedback += self.preserve_and_repair(failed_per_attempt, known)

            # D-027: a conflict claim is recorded and flagged, but never ends a task: pass/fail results
            # can't tell a conflict from a regression, so only the attempt limit stops a task.
            line = f"attempt {n}: rejected on {', '.join(audit.failed_criteria) or 'structure'}"
            if declared:
                claimed |= set(declared)
                pattern = ("failures alternated between them, consistent with a conflict but not proof"
                           if self.alternated(failed_per_attempt, set(declared)) else "not shown by the audits")
                line += f" (expert reports a {'/'.join(declared)} conflict; {pattern})"
            history.append(line)

        self.stop(t, history, last_summary, claimed)
        return False

    def audit(self, t: Task, n: int, files: list[str]) -> AuditResult:
        s = self.scenario
        source = self.run_dir / t.folder
        audit_dir = self.run_dir / "audit" / f"{t.task_id}-attempt-{n}"
        if t.expert is TEST_WRITER:
            audit = audit_test_suite(source, files, audit_dir, s.input_files, s.module, s.function, s.criteria)
            if audit.tests:  # D-019: built from what pytest collected, not from the model's claims
                self.emit(ev.TestsWritten, task_id=t.task_id, attempt=n, files=files, tests=audit.tests)
            if audit.verdict == "accept":
                self.accepted_suite = (audit_dir, [Path(f).name for f in files])
        else:
            suite_dir, suite_files = self.accepted_suite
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

    def failed_per_attempt(self, task_id: str) -> list[tuple[int, set[str]]]:
        """(attempt number, failed criteria) for every audited attempt of a task, from the log."""
        attempts = ev.replay(self.log.read()).tasks[task_id].attempts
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

    def stop(self, t: Task, history: list[str], summary: str, claimed: set[str] = frozenset()) -> None:
        """D-023: say why the task stopped and what the user should do next."""
        state = ev.replay(self.log.read()).tasks[t.task_id]
        involved = sorted({c for a in state.attempts if a.audit for c in a.audit.failed_criteria})
        reason = f"{len(history)}/{self.max_attempts} attempts without acceptance ({'; '.join(history)})"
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
