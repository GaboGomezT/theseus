"""Event vocabulary for the run record (D-005).

A run is recorded as an append-only list of events, one JSON object per line in
runs/<run_id>/events.jsonl. Events are never edited or deleted; the current state
of a run is always rebuilt by replaying them.

This module defines what an event is and how the log is written and read.
It also rebuilds the current state of a run from its events (replay).
"""

import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter


def _now() -> datetime:
    return datetime.now(UTC)


# ---------- Shared building blocks ----------


class Criterion(BaseModel):
    """One acceptance criterion, e.g. C2: 'status "paid" also matches legacy code "P"'."""

    id: str
    text: str


class EventBase(BaseModel):
    """Fields every event carries."""

    run_id: str
    seq: int | None = None  # position in the log; assigned by EventLog when the event is appended
    ts: datetime = Field(default_factory=_now)


# ---------- Run level ----------


class RunStarted(EventBase):
    type: Literal["run_started"] = "run_started"
    scenario: str           # which demo scenario (or, from M3, which prompt) started the run
    max_attempts: int       # D-004
    max_turns: int          # D-004
    timeout_s: float        # D-004
    faults: list[str] = []  # fault modes enabled for this run (D-002), e.g. ["drop-criterion:C2"]


class RunEnded(EventBase):
    type: Literal["run_ended"] = "run_ended"
    status: Literal["completed", "stopped", "interrupted"]  # interrupted: can be resumed (D-028, D-029)
    reason: str
    next_action: str | None = None  # set when the run ended for a reason only a person can fix (D-028)


class ProjectRead(EventBase):
    """D-057: the project directory a run reads, and each file's hash when the run started, so writing
    the result later can tell which files the user changed meanwhile."""

    type: Literal["project_read"] = "project_read"
    root: str
    files: dict[str, str]        # path relative to the project → sha256


class ResultWritten(EventBase):
    """D-057, D-058: the result was written into the project, as the run completed ("auto") or on the user's yes."""

    type: Literal["result_written"] = "result_written"
    files: list[str]             # relative to the project
    overwritten_conflicts: list[str] = []
    hashes: dict[str, str] = {}  # what each written file hashes to: a later accept treats it as known
    by: str = "user"             # D-058: "auto" when written as the run completed
    held_back: list[str] = []    # D-060: files the user changed during the run, not written
    check: str = ""              # D-060: what the suites showed against the files the user now has


class ProjectReread(EventBase):
    """D-062: a change request re-read the project, so researchers see what is there now (an earlier
    delivery included). The baseline for "did the user edit this file?" stays the first read's."""

    type: Literal["project_reread"] = "project_reread"
    files: list[str]             # what researchers and the rebuilt units can now read


class RunResumed(EventBase):
    """`main.py resume` picked the run up again (D-029, D-033)."""

    type: Literal["run_resumed"] = "run_resumed"
    found: str                   # what the log showed, e.g. "T2 attempt 1 was in progress; its submit is in the log"


class HarnessError(EventBase):
    """A bug in our own code (D-028): logged with its traceback, never charged to the expert."""

    type: Literal["harness_error"] = "harness_error"
    task_id: str | None = None   # where it happened, when known
    attempt: int | None = None
    traceback: str


# ---------- Task level ----------


class TaskCreated(EventBase):
    type: Literal["task_created"] = "task_created"
    task_id: str
    expert: str                  # role that will do the work, e.g. "test_writer", "implementer"
    goal: str
    criteria: list[Criterion]
    depends_on: list[str] = []   # task_ids that must be accepted first (tests → implementation)
    unit: str | None = None      # M3: the spec unit this task builds (D-037), e.g. "U1"
    module: str | None = None    # its module file, e.g. "filter_orders.py"
    function: str | None = None  # its public function
    parent: str | None = None    # D-051: a research sub-task's caller, e.g. "T1"
    parent_attempt: int | None = None  # the caller's attempt that delegated it
    folder: str | None = None    # D-054: where it works, when not the default (a rebuilt unit, e.g. "U1.2/tests")


class ReviewRequested(EventBase):
    """D-056: the run waits for the user to review a hand-in. It stays waiting until a review_decided
    for the same task and attempt; nothing else in the run moves meanwhile."""

    type: Literal["review_requested"] = "review_requested"
    task_id: str
    attempt: int
    gate: str                    # e.g. "prd"
    to_confirm: list[str] = []   # the resolved questions the user is asked to confirm or correct


class ReviewDecided(EventBase):
    """A review gate's decision (D-043, D-047). With no one to ask (`main.py run`), the PRD gate
    approves automatically; in a chat session (D-056) the user decides."""

    type: Literal["review_decided"] = "review_decided"
    task_id: str                 # the task whose hand-in was reviewed, e.g. the analyst's
    gate: str                    # e.g. "prd"
    decision: Literal["approved", "changes_requested"]
    by: str                      # "auto", or "user"
    reason: str                  # the user's own words, when by the user
    to_confirm: list[str] = []   # the open questions and assumptions the reviewer is asked to confirm
    attempt: int | None = None   # the attempt reviewed


class ChangeRequested(EventBase):
    """D-056: the user asked for a change after the run; it re-enters the flow at `phase`."""

    type: Literal["change_requested"] = "change_requested"
    change_id: str               # CR1, CR2, ...
    phase: Literal["prd", "spec"]
    text: str                    # the user's request


class TaskReopened(EventBase):
    """D-054: an auditor's sweep found the fault upstream, so this phase runs again. Its attempts so far
    no longer count; its next brief carries the reason (when it was the phase at fault)."""

    type: Literal["task_reopened"] = "task_reopened"
    task_id: str
    by: str                      # the sweep that found it, e.g. "T2.A1"
    reason: str
    blamed: bool                 # True: its own hand-in was at fault; False: it builds on one that was
    after_attempt: int           # its last attempt before the reopen (0: none)


class TaskSuperseded(EventBase):
    """D-054: work built on a phase that was reopened; replaced by new tasks from the new spec."""

    type: Literal["task_superseded"] = "task_superseded"
    task_id: str
    by: str
    reason: str


class TaskAccepted(EventBase):
    type: Literal["task_accepted"] = "task_accepted"
    task_id: str
    attempt: int
    reason: str                  # e.g. "accepted on attempt 2/3"


class TaskStopped(EventBase):
    type: Literal["task_stopped"] = "task_stopped"
    task_id: str
    reason: str                  # e.g. "3/3 attempts rejected"
    next_action: str             # what has to happen now, e.g. "user must resolve contradicting C3/C5"


# ---------- Attempt level ----------


class AttemptStarted(EventBase):
    type: Literal["attempt_started"] = "attempt_started"
    task_id: str
    attempt: int                 # 1-based
    expert: str
    brief: str                   # the full brief, exactly as sent (includes any audit feedback)


class FaultInjected(EventBase):
    """Recorded whenever a fault hook changes something, so staged failures are visible (D-002)."""

    type: Literal["fault_injected"] = "fault_injected"
    task_id: str
    attempt: int
    fault: str                   # e.g. "drop-criterion"
    detail: str                  # e.g. "C2 removed from the implementer brief"
    replacement: dict | None = None  # D-054: the hand-in as the fault rewrote it; audited and kept instead


class AttemptEnded(EventBase):
    type: Literal["attempt_ended"] = "attempt_ended"
    task_id: str
    attempt: int
    # D-004, D-028: api_unavailable = retries ran out; api_rejected = the API refused the request.
    # interrupted = the process died mid-attempt, logged by resume (D-029).
    ended_by: Literal["submitted", "turn_limit", "timeout", "interrupted", "api_unavailable", "api_rejected",
                      "research_interrupted"]
    turns_used: int
    elapsed_s: float
    output_ref: str | None = None  # where the produced work is, e.g. "workspace/api.py"
    error: str | None = None       # the API error, when ended_by is api_*
    traceback: str | None = None   # its traceback (D-032)


class TestCase(BaseModel):
    """One test in a written suite, and the criterion it covers."""

    name: str
    criterion: str               # criterion id, e.g. "C2"


class TestsWritten(EventBase):
    """The test writer submitted a suite (D-007). Emitted before the suite is audited (D-009)."""

    type: Literal["tests_written"] = "tests_written"
    task_id: str
    attempt: int
    files: list[str]             # test files, relative to the run directory
    tests: list[TestCase]        # what D-009's "every criterion has a test" rule checks


class AuditCompleted(EventBase):
    type: Literal["audit_completed"] = "audit_completed"
    task_id: str
    attempt: int
    verdict: Literal["accept", "reject"]
    evidence: list[str]            # full evidence for humans: failing tests, assertion messages (D-011)
    failed_criteria: list[str] = []  # criterion ids
    feedback: str = ""             # what goes into the retry brief: failing criteria only (D-011)


# ---------- Step level (inside an attempt) ----------


class ModelTurn(EventBase):
    """One call to the model inside an attempt."""

    type: Literal["model_turn"] = "model_turn"
    task_id: str
    attempt: int
    turn: int                    # 1-based, counts toward max_turns
    text: str                    # the model's text output this turn (may be empty)
    stop_reason: str | None
    input_tokens: int
    output_tokens: int
    duration_s: float


class ToolCall(EventBase):
    """One tool the model asked for during a turn, and what came back."""

    type: Literal["tool_call"] = "tool_call"
    task_id: str
    attempt: int
    turn: int
    tool: str
    input: dict
    result: str                  # truncated if large
    is_error: bool
    duration_s: float
    traceback: str | None = None  # when the tool raised an exception (D-028)


class ToolStarted(EventBase):
    """An edit is about to be written (D-035). Logged and flushed before the write, so a crash
    after the write can't leave the log unaware of it."""

    type: Literal["tool_started"] = "tool_started"
    task_id: str
    attempt: int
    turn: int
    tool: str                    # "edit_file"
    path: str                    # relative to the expert's folder
    before: str | None           # the file's content before the edit; None = it didn't exist
    after_sha256: str            # what the file will hash to once written


class ToolRolledBack(EventBase):
    """Resume found an edit written but never logged, and put the file back as it was (D-035)."""

    type: Literal["tool_rolled_back"] = "tool_rolled_back"
    task_id: str
    attempt: int
    path: str
    detail: str


class WebFetched(EventBase):
    """A web page was fetched and its text stored as runs/<id>/web/<sha256>.txt (D-040).
    A web finding may only quote a page with one of these events (V3)."""

    type: Literal["web_fetched"] = "web_fetched"
    task_id: str
    attempt: int
    turn: int
    url: str
    sha256: str                  # of the stored text; also the snapshot's file name


class ToolRemoved(EventBase):
    """A tool was taken away for the rest of the attempt, e.g. web search after its cap (D-044)."""

    type: Literal["tool_removed"] = "tool_removed"
    task_id: str
    attempt: int
    turn: int                    # the turn after which it stopped being offered
    tool: str
    reason: str


class NudgeSent(EventBase):
    """The model replied without calling a tool, so the harness sent it back to work (D-021)."""

    type: Literal["nudge_sent"] = "nudge_sent"
    task_id: str
    attempt: int
    turn: int                    # the turn whose reply had no tool call
    message: str


class ApiRetry(EventBase):
    """A model call failed with a brief API problem, and code will retry it after a wait (D-028)."""

    type: Literal["api_retry"] = "api_retry"
    task_id: str
    attempt: int
    turn: int                    # the turn whose model call failed (retries don't use up turns)
    retry: int                   # 1-based
    error: str                   # e.g. "OverloadedError: 529 ..."
    wait_s: float
    traceback: str | None = None  # D-032


# ---------- Parsing ----------

# Every event type, told apart by its "type" field. Reading a line from events.jsonl
# gives back the right class: {"type": "tool_call", ...} -> ToolCall.
Event = Annotated[
    RunStarted
    | RunEnded
    | RunResumed
    | ProjectRead
    | ResultWritten
    | HarnessError
    | TaskCreated
    | ReviewRequested
    | ReviewDecided
    | ChangeRequested
    | TaskReopened
    | ProjectReread
    | TaskSuperseded
    | TaskAccepted
    | TaskStopped
    | AttemptStarted
    | FaultInjected
    | AttemptEnded
    | AuditCompleted
    | TestsWritten
    | ModelTurn
    | ToolCall
    | NudgeSent
    | ApiRetry
    | ToolStarted
    | ToolRolledBack
    | WebFetched
    | ToolRemoved,
    Field(discriminator="type"),
]

EVENT_ADAPTER = TypeAdapter(Event)


def parse_event(line: str) -> Event:
    """Turn one JSON line from events.jsonl back into its event object."""
    return EVENT_ADAPTER.validate_json(line)


# ---------- Writing and reading the log ----------


class EventLog:
    """The append-only log of one run: runs/<run_id>/events.jsonl.

    The only way to write is append(); nothing here edits or deletes a line.
    """

    def __init__(self, run_dir: Path, run_id: str, listener: "Callable[[Event], None] | None" = None):
        self.run_id = run_id
        self.path = run_dir / "events.jsonl"
        self.listener = listener  # D-056: told of every event once it is on disk (the chat's progress lines)
        self._lock = threading.Lock()  # D-056: the chat reads while the run's thread writes
        run_dir.mkdir(parents=True, exist_ok=True)
        # Continue numbering if the file already exists (e.g. resuming a run after a crash, D-029).
        self._next_seq = len(self.path.read_text().splitlines()) + 1 if self.path.exists() else 1

    def append(self, event: Event) -> Event:
        """Number the event, write it as one line, and make sure it reached the disk."""
        if event.run_id != self.run_id:
            raise ValueError(f"event for run {event.run_id!r} appended to log of run {self.run_id!r}")

        with self._lock:
            numbered = event.model_copy(update={"seq": self._next_seq})
            with self.path.open("a") as f:
                f.write(numbered.model_dump_json() + "\n")
                f.flush()
                os.fsync(f.fileno())  # don't return until the OS has written it: a crash can't lose an appended event
            self._next_seq += 1
        if self.listener:
            self.listener(numbered)
        return numbered

    def read(self) -> list[Event]:
        """Every event in the log, in the order it was written."""
        with self._lock:
            if not self.path.exists():
                return []
            text = self.path.read_text()
        return [parse_event(line) for line in text.splitlines() if line.strip()]


# ---------- Replay: events → current state ----------
# State is never stored; it is always rebuilt by folding the events in order (D-005).
# If the log can't be folded (e.g. an attempt for a task that was never created), that's a
# harness bug, so replay fails loudly instead of guessing.


class ReplayError(Exception):
    pass


# D-034: attempts cut short by something outside the expert's work don't count toward the limit.
UNCHARGED = {"api_unavailable", "api_rejected", "harness_error", "research_interrupted"}  # D-052 (10)


class AttemptState(BaseModel):
    n: int
    expert: str
    brief: str
    started_at: datetime | None = None
    faults: list[FaultInjected] = []
    steps: list[ModelTurn | ToolCall | NudgeSent | ApiRetry | ToolStarted | ToolRolledBack | WebFetched
                | ToolRemoved] = []
    tests: TestsWritten | None = None       # test-writer attempts only
    ended_by: str | None = None             # None while running; "harness_error" if our code failed (D-028)
    turns_used: int = 0
    elapsed_s: float = 0.0
    output_ref: str | None = None
    error: str | None = None
    traceback: str | None = None
    audit: AuditCompleted | None = None

    @property
    def charged(self) -> bool:
        """Counts toward the attempt limit (D-034). A running attempt counts: it's the expert's."""
        return self.ended_by not in UNCHARGED

    @property
    def unfinished_edit(self) -> "ToolStarted | None":
        """An edit whose intent is logged but whose result isn't: the process died during it (D-035)."""
        for s in reversed(self.steps):
            if isinstance(s, ToolCall | ToolRolledBack):
                return None
            if isinstance(s, ToolStarted):
                return s
        return None

    @property
    def submission(self) -> dict | None:
        """The input of this attempt's submit call, read from the log (D-029), or what a fault
        rewrote it to (D-054)."""
        replaced = [f.replacement for f in self.faults if f.replacement is not None]
        if replaced:
            return replaced[-1]
        calls = [s for s in self.steps if isinstance(s, ToolCall) and s.tool == "submit"]
        return calls[-1].input if calls else None


class TaskState(BaseModel):
    task_id: str
    expert: str
    goal: str
    criteria: list[Criterion]
    depends_on: list[str]
    unit: str | None = None
    module: str | None = None
    function: str | None = None
    parent: str | None = None
    parent_attempt: int | None = None
    folder: str | None = None
    status: Literal["pending", "running", "accepted", "stopped", "superseded"] = "pending"
    attempts: list[AttemptState] = []
    final_reason: str | None = None
    next_action: str | None = None          # set when stopped
    reopens: list[TaskReopened] = []        # D-054
    reopened_after: int = 0                 # attempts up to this number belong to before the last reopen

    @property
    def current(self) -> list[AttemptState]:
        """The attempts since the last reopen: the ones that decide and count (D-054)."""
        return [a for a in self.attempts if a.n > self.reopened_after]


class RunState(BaseModel):
    run_id: str
    scenario: str
    max_attempts: int
    max_turns: int
    timeout_s: float
    faults: list[str]
    status: Literal["running", "completed", "stopped", "interrupted"] = "running"
    reason: str | None = None
    next_action: str | None = None
    harness_errors: list[HarnessError] = []
    resumes: list[RunResumed] = []
    reviews: list[ReviewDecided] = []
    awaiting_review: ReviewRequested | None = None  # D-056: set while the run waits for the user
    changes: list[ChangeRequested] = []
    project_files: dict[str, str] | None = None     # D-057
    written: list[ResultWritten] = []
    tasks: dict[str, TaskState] = {}        # insertion order = creation order


def replay(events: list[Event]) -> RunState:
    """Rebuild a run's state from its events, in order."""
    if not events or not isinstance(events[0], RunStarted):
        raise ReplayError("a run's log must start with run_started")

    first = events[0]
    run = RunState(
        run_id=first.run_id,
        scenario=first.scenario,
        max_attempts=first.max_attempts,
        max_turns=first.max_turns,
        timeout_s=first.timeout_s,
        faults=first.faults,
    )

    def task(task_id: str) -> TaskState:
        if task_id not in run.tasks:
            raise ReplayError(f"event refers to unknown task {task_id!r}")
        return run.tasks[task_id]

    def attempt(task_id: str, n: int) -> AttemptState:
        attempts = task(task_id).attempts
        if not attempts or attempts[-1].n != n:
            raise ReplayError(f"event refers to attempt {n} of {task_id!r}, which isn't the current attempt")
        return attempts[-1]

    for e in events[1:]:
        match e:
            case RunStarted():
                raise ReplayError("run_started appears twice")
            case RunEnded():
                run.status, run.reason, run.next_action = e.status, e.reason, e.next_action
            case RunResumed():
                run.status, run.reason, run.next_action = "running", None, None
                run.resumes.append(e)
            case HarnessError():
                run.harness_errors.append(e)
                if e.task_id is not None and e.attempt is not None:
                    a = attempt(e.task_id, e.attempt)
                    if a.ended_by is None:  # the bug cut the attempt short (D-028: not the expert's fault)
                        a.ended_by, a.error = "harness_error", e.traceback
            case TaskCreated():
                if e.task_id in run.tasks:
                    raise ReplayError(f"task {e.task_id!r} created twice")
                run.tasks[e.task_id] = TaskState(
                    task_id=e.task_id, expert=e.expert, goal=e.goal,
                    criteria=e.criteria, depends_on=e.depends_on,
                    unit=e.unit, module=e.module, function=e.function,
                    parent=e.parent, parent_attempt=e.parent_attempt, folder=e.folder,
                )
            case TaskReopened():
                t = task(e.task_id)
                t.status, t.final_reason, t.next_action = "pending", None, None
                t.reopens.append(e)
                t.reopened_after = e.after_attempt
            case TaskSuperseded():
                t = task(e.task_id)
                t.status, t.final_reason = "superseded", e.reason
            case ReviewRequested():
                task(e.task_id)
                run.awaiting_review = e
            case ReviewDecided():
                task(e.task_id)
                run.reviews.append(e)
                w = run.awaiting_review
                if w and w.task_id == e.task_id and w.attempt == e.attempt:
                    run.awaiting_review = None
            case ChangeRequested():
                run.changes.append(e)
            case ProjectRead():
                run.project_files = e.files
            case ResultWritten():
                run.written.append(e)
            case AttemptStarted():
                t = task(e.task_id)
                t.status = "running"
                t.attempts.append(AttemptState(n=e.attempt, expert=e.expert, brief=e.brief, started_at=e.ts))
            case FaultInjected():
                attempt(e.task_id, e.attempt).faults.append(e)
            case (ModelTurn() | ToolCall() | NudgeSent() | ApiRetry() | ToolStarted() | ToolRolledBack() | WebFetched()
                  | ToolRemoved()):
                attempt(e.task_id, e.attempt).steps.append(e)
            case TestsWritten():
                attempt(e.task_id, e.attempt).tests = e
            case AttemptEnded():
                a = attempt(e.task_id, e.attempt)
                a.ended_by, a.turns_used, a.elapsed_s = e.ended_by, e.turns_used, e.elapsed_s
                a.output_ref, a.error, a.traceback = e.output_ref, e.error, e.traceback
            case AuditCompleted():
                attempt(e.task_id, e.attempt).audit = e
            case TaskAccepted():
                t = task(e.task_id)
                t.status, t.final_reason = "accepted", e.reason
            case TaskStopped():
                t = task(e.task_id)
                t.status, t.final_reason, t.next_action = "stopped", e.reason, e.next_action

    return run
