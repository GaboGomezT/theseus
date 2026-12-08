"""Event vocabulary for the run record (D-005).

A run is recorded as an append-only list of events, one JSON object per line in
runs/<run_id>/events.jsonl. Events are never edited or deleted; the current state
of a run is always rebuilt by replaying them.

This module defines what an event is and how the log is written and read.
Rebuilding state from the events (replay) comes in the next chunk.
"""

import os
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
    status: Literal["completed", "stopped"]
    reason: str


# ---------- Task level ----------


class TaskCreated(EventBase):
    type: Literal["task_created"] = "task_created"
    task_id: str
    expert: str                  # role that will do the work, e.g. "test_writer", "implementer"
    goal: str
    criteria: list[Criterion]
    depends_on: list[str] = []   # task_ids that must be accepted first (tests → implementation)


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


class AttemptEnded(EventBase):
    type: Literal["attempt_ended"] = "attempt_ended"
    task_id: str
    attempt: int
    ended_by: Literal["submitted", "turn_limit", "timeout", "error"]  # D-004
    turns_used: int
    elapsed_s: float
    output_ref: str | None = None  # where the produced work is, e.g. "workspace/api.py"
    error: str | None = None       # set when ended_by == "error"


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


# ---------- Parsing ----------

# Every event type, told apart by its "type" field. Reading a line from events.jsonl
# gives back the right class: {"type": "tool_call", ...} -> ToolCall.
Event = Annotated[
    RunStarted
    | RunEnded
    | TaskCreated
    | TaskAccepted
    | TaskStopped
    | AttemptStarted
    | FaultInjected
    | AttemptEnded
    | AuditCompleted
    | TestsWritten
    | ModelTurn
    | ToolCall,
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

    def __init__(self, run_dir: Path, run_id: str):
        self.run_id = run_id
        self.path = run_dir / "events.jsonl"
        run_dir.mkdir(parents=True, exist_ok=True)
        # Continue numbering if the file already exists (e.g. reopening a run after a crash).
        # A half-written last line from a crash is M2's problem; here we just count lines.
        self._next_seq = len(self.path.read_text().splitlines()) + 1 if self.path.exists() else 1

    def append(self, event: Event) -> Event:
        """Number the event, write it as one line, and make sure it reached the disk."""
        if event.run_id != self.run_id:
            raise ValueError(f"event for run {event.run_id!r} appended to log of run {self.run_id!r}")

        numbered = event.model_copy(update={"seq": self._next_seq})
        with self.path.open("a") as f:
            f.write(numbered.model_dump_json() + "\n")
            f.flush()
            os.fsync(f.fileno())  # don't return until the OS has written it: a crash can't lose an appended event
        self._next_seq += 1
        return numbered

    def read(self) -> list[Event]:
        """Every event in the log, in the order it was written."""
        if not self.path.exists():
            return []
        return [parse_event(line) for line in self.path.read_text().splitlines() if line.strip()]
