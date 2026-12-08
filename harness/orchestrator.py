"""The orchestrator: delegation, task tracking, auditing and re-running, in plain code (D-001, D-012).

For M1 the plan is fixed (we play the planner): T1 test writer → T2 implementer (D-007).
Every decision is appended to the event log before anything acts on it (D-005), and the
rules for accept / retry / stop are D-023.
"""

import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import anthropic

from harness import events as ev
from harness.agent_loop import AttemptContext, AttemptResult, Limits, run_attempt
from harness.auditor import AuditResult, audit_implementation, audit_test_suite
from harness.experts import IMPLEMENTER, TEST_WRITER, Expert
from harness.tools import Toolbox

MAX_ATTEMPTS = 3  # D-004

ENDING_NOTES = {  # D-023: the note a retry brief gets when the previous attempt didn't reach an audit
    "turn_limit": "Your previous attempt ran out of turns without calling submit. Your work is still in your workspace.",
    "timeout": "Your previous attempt ran out of time without calling submit. Your work is still in your workspace.",
    "error": "Your previous attempt was interrupted by an error. Your work is still in your workspace.",
}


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
    ):
        self.client = client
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

    def emit(self, event_class, **fields):
        return self.log.append(event_class(run_id=self.run_id, **fields))

    # ---------- The run ----------

    def run(self) -> ev.RunState:
        s = self.scenario
        self.emit(ev.RunStarted, scenario=f"{s.name}:{s.variant}", max_attempts=self.max_attempts,
                  max_turns=self.limits.max_turns, timeout_s=self.limits.timeout_s, faults=s.faults)
        for t in self.tasks:
            self.emit(ev.TaskCreated, task_id=t.task_id, expert=t.expert.role, goal=s.goal,
                      criteria=s.criteria, depends_on=t.depends_on)

        # Tasks are in dependency order, so the first stopped task blocks everything after it (D-023).
        for i, t in enumerate(self.tasks):
            if not self.run_task(t):
                not_started = [x.task_id for x in self.tasks[i + 1:]]
                reason = f"{t.task_id} stopped" + (f"; {', '.join(not_started)} not started" if not_started else "")
                self.emit(ev.RunEnded, status="stopped", reason=reason)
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
        toolbox = Toolbox(folder, t.expert.tools)

        dropped = s.dropped_criteria() if t.expert is IMPLEMENTER else set()
        brief_criteria = [c for c in s.criteria if c.id not in dropped]
        feedback: str | None = None
        history: list[str] = []          # per-attempt outcome, for the stop reason
        last_summary = ""
        known = {c.id for c in s.criteria}

        for n in range(1, self.max_attempts + 1):
            brief = t.expert.build_brief(s.goal, brief_criteria, feedback)
            self.emit(ev.AttemptStarted, task_id=t.task_id, attempt=n, expert=t.expert.role, brief=brief)
            for c in sorted(dropped):
                self.emit(ev.FaultInjected, task_id=t.task_id, attempt=n, fault="drop-criterion",
                          detail=f"{c} removed from the implementer brief")

            ctx = AttemptContext(self.log, self.run_id, t.task_id, n)
            result = run_attempt(self.client, ctx, t.expert.config, toolbox, brief, self.limits)
            submission = result.submission or {}
            files = submission.get("files", [])
            last_summary = submission.get("summary", last_summary)
            declared = sorted(set(submission.get("conflicting_criteria", [])) & known)
            self.emit(ev.AttemptEnded, task_id=t.task_id, attempt=n, ended_by=result.ended_by,
                      turns_used=result.turns_used, elapsed_s=result.elapsed_s,
                      output_ref=", ".join(files) or None, error=result.error)

            if result.ended_by != "submitted":
                feedback = ENDING_NOTES[result.ended_by]
                history.append(f"attempt {n}: {result.ended_by}")
                continue

            audit = self.audit(t, n, files)
            if audit.verdict == "accept":
                self.emit(ev.TaskAccepted, task_id=t.task_id, attempt=n,
                          reason=f"accepted on attempt {n}/{self.max_attempts}")
                return True
            feedback = audit.feedback
            line = f"attempt {n}: rejected on {', '.join(audit.failed_criteria) or 'structure'}"

            # D-026: an expert's conflict claim stops the task early only when the audits prove it.
            if declared:
                proof = self.conflict_proof(t.task_id, declared, known)
                if proof:
                    self.emit(ev.TaskStopped, task_id=t.task_id,
                              reason=(f"conflict between {', '.join(declared)} proven by the audits on attempt "
                                      f"{n}/{self.max_attempts}: {proof}. Expert's note: {last_summary}"),
                              next_action=(f"Resolve the conflict between {', '.join(declared)}: decide which one "
                                           f"applies, change the criteria, then re-run."))
                    return False
                line += f" (expert reports a {'/'.join(declared)} conflict, not confirmed by the audits)"
            history.append(line)

        self.stop(t, history, last_summary)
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

    def conflict_proof(self, task_id: str, declared: list[str], known: set[str]) -> str | None:
        """D-026: is there audit evidence that the declared criteria conflict?

        A conflict means each criterion can be met on its own but never together. A single attempt
        where one passes and the other fails looks exactly like a bug, so the evidence must span
        attempts: every declared criterion has passed in some audited attempt and failed in
        another, no audited attempt met all of them, and the latest failures are all declared.
        Returns the evidence as text, or None if the conflict isn't proven.
        """
        audits = [a.audit for a in ev.replay(self.log.read()).tasks[task_id].attempts if a.audit]
        failed_per_attempt = [set(a.failed_criteria) for a in audits]
        claim = set(declared)
        if not failed_per_attempt or not failed_per_attempt[-1] or not failed_per_attempt[-1] <= claim:
            return None
        for c in claim:
            passed_somewhere = any(c not in failed for failed in failed_per_attempt)
            failed_somewhere = any(c in failed for failed in failed_per_attempt)
            if not (passed_somewhere and failed_somewhere):
                return None
        if any(not (claim & failed) for failed in failed_per_attempt):
            return None  # some attempt met every declared criterion: they don't conflict
        return "; ".join(
            f"attempt {i} met {', '.join(sorted(claim - f)) or 'none'} but not {', '.join(sorted(claim & f))}"
            for i, f in enumerate(failed_per_attempt, start=1)
        )

    def corrupt_output(self, audit_dir: Path) -> None:
        """D-025 fault: the audited module always returns [], whatever the expert wrote."""
        f = self.scenario.function
        (audit_dir / self.scenario.module).write_text(f"def {f}(*args, **kwargs):\n    return []\n")

    def stop(self, t: Task, history: list[str], summary: str) -> None:
        """D-023: say why the task stopped and what the user should do next."""
        state = ev.replay(self.log.read()).tasks[t.task_id]
        involved = sorted({c for a in state.attempts if a.audit for c in a.audit.failed_criteria})
        reason = f"{len(history)}/{self.max_attempts} attempts without acceptance ({'; '.join(history)})"
        if summary:
            reason += f". Expert's last note: {summary}"
        if involved:
            next_action = (f"Review criteria {', '.join(involved)}: they could not be met within "
                           f"{self.max_attempts} attempts. Change the criteria or the task, then re-run.")
        else:
            next_action = "Inspect the attempts in the record (no audit verdict was reached), fix the cause, then re-run."
        if summary:  # D-025 (A): the expert's own explanation travels with the next action
            next_action += f" Expert's note: {summary}"
        self.emit(ev.TaskStopped, task_id=t.task_id, reason=reason, next_action=next_action)
