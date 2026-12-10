"""The terminal view of a chat session (D-058).

`Board` turns the run's events into what the user follows: a phase bar (PRD ▸ Review ▸ Spec ▸ Build ▸ Done),
what is running now, and one line per outcome. It is pure: it only reads events, so it can be rebuilt from
a run's log when a session reopens it.

Two views share one interface:
- `PlainView` writes plain text through a callback: tests, pipes and captured output.
- `RichView` is for a terminal: colored outcome lines and Markdown replies printed above the input line
  (prompt_toolkit), and a status bar under it with the phase bar and a spinner (`toolbar`).
"""

import re
import shutil
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from harness import events as ev

PHASE_OF = {"product_analyst": "prd", "architect": "spec"}
LABEL = {"product_analyst": "PRD", "architect": "Spec"}
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


@dataclass
class Line:
    kind: str          # ok | fail | retry | wait | info | dim
    text: str
    indent: int = 0


@dataclass
class Running:
    task_id: str
    label: str
    expert: str
    attempt: int
    since: float       # time.monotonic() when it started


@dataclass
class Board:
    """The run as the user follows it, rebuilt from events."""

    tasks: dict[str, ev.TaskCreated] = field(default_factory=dict)
    started: dict[str, datetime] = field(default_factory=dict)       # task → its first attempt's start
    phase: dict[str, str] = field(default_factory=lambda: {"prd": "pending", "review": "pending", "spec": "pending"})
    units: dict[str, bool] = field(default_factory=dict)              # live unit → its code is accepted
    running: list[Running] = field(default_factory=list)              # innermost last (sub-tasks run inside)
    run_started: datetime | None = None
    ended: str | None = None                                          # the run's end status

    def label(self, task_id: str) -> str:
        t = self.tasks.get(task_id)
        if t is None:
            return task_id
        if t.expert in LABEL:
            return LABEL[t.expert]
        if t.expert == "test_writer":
            return f"Tests {t.unit or ''}".strip()
        if t.expert == "implementer":
            return f"Code {t.unit or ''}".strip()
        return {"researcher": "research", "auditor": "audit sweep"}.get(t.expert, t.expert)

    def bar(self) -> list[tuple[str, str]]:
        """(label, pending | active | done) for each step of the flow."""
        done_units, n = sum(self.units.values()), len(self.units)
        if self.ended == "completed":
            build = "done"
        elif n and self.phase["spec"] == "done":
            build = "done" if done_units == n else "active"
        else:
            build = "pending"
        return [("PRD", self.phase["prd"]), ("Review", self.phase["review"]), ("Spec", self.phase["spec"]),
                (f"Build {done_units}/{n}" if n else "Build", build),
                ("Done", "done" if self.ended == "completed" else "pending")]

    def apply(self, e: ev.Event) -> list[Line]:
        """Update the board with one event; return the lines to print for it."""
        match e:
            case ev.RunStarted():
                self.run_started = e.ts
            case ev.RunResumed():
                self.ended = None
                return [Line("info", f"resumed: {e.found}")]
            case ev.TaskCreated():
                self.tasks[e.task_id] = e  # tasks are planned up front; a phase is active once it starts
                if e.expert == "implementer" and e.unit:
                    self.units[e.unit] = False
            case ev.AttemptStarted():
                self.started.setdefault(e.task_id, e.ts)
                self.running = [r for r in self.running if r.task_id != e.task_id]
                self.running.append(Running(e.task_id, self.label(e.task_id), e.expert, e.attempt, time.monotonic()))
                if e.expert in PHASE_OF:
                    self.phase[PHASE_OF[e.expert]] = "active"
            case ev.AuditCompleted() if e.verdict == "reject":
                t = self.tasks.get(e.task_id)
                why = [l.strip(" -•*") for l in (e.feedback or "\n".join(e.evidence)).splitlines()
                       if l.strip() and not l.rstrip().endswith(":")]  # the first problem, not a heading
                return [Line("retry", f"{self.label(e.task_id)} attempt {e.attempt} rejected"
                                      + (f": {_short(why[0])}" if why else ""), indent=1 if t and t.parent else 0)]
            case ev.TaskAccepted():
                self._stop(e.task_id)
                t = self.tasks.get(e.task_id)
                if t and t.parent:  # research and sweeps show under the task that asked for them
                    what = _short(t.goal.splitlines()[0], 70) if t.expert == "researcher" else "passed"
                    return [Line("dim", f"↳ {self.label(e.task_id)}: {what}", indent=1)]
                if t and t.expert in PHASE_OF:
                    self.phase[PHASE_OF[t.expert]] = "done"
                if t and t.expert == "implementer" and t.unit:
                    self.units[t.unit] = True
                took = _elapsed(self.started.get(e.task_id), e.ts)
                tries = f"{e.attempt} attempt{'s' if e.attempt > 1 else ''}"
                return [Line("ok", f"{self.label(e.task_id)} ({e.task_id}) · {tries}" + (f" · {took}" if took else ""))]
            case ev.TaskStopped():
                self._stop(e.task_id)
                return [Line("fail", f"{self.label(e.task_id)} ({e.task_id}) stopped: {e.reason}")]
            case ev.TaskReopened():
                t = self.tasks.get(e.task_id)
                if t and t.expert == "product_analyst":
                    self.phase.update(prd="active", review="pending", spec="pending")
                elif t and t.expert == "architect":
                    self.phase["spec"] = "active"
                self.started.pop(e.task_id, None)
                return [Line("retry", f"{self.label(e.task_id)} ({e.task_id}) reopened by {e.by}: {_short(e.reason)}")]
            case ev.TaskSuperseded():
                t = self.tasks.get(e.task_id)
                if t and t.expert == "implementer" and t.unit:
                    self.units.pop(t.unit, None)
                return [Line("dim", f"{self.label(e.task_id)} ({e.task_id}) superseded by {e.by}")]
            case ev.ReviewRequested():
                self.phase["review"] = "active"
                return [Line("wait", "the PRD is ready for your review")]
            case ev.ReviewDecided() if e.gate == "prd":
                approved = e.decision == "approved"
                self.phase["review"] = "done" if approved else "pending"
                if e.by != "user":
                    return []
                return [Line("ok" if approved else "retry", "PRD review: " + ("approved" if approved else "changes requested"))]
            case ev.ReviewDecided() if e.by == "user":
                return [Line("ok", "result accepted")]
            case ev.ChangeRequested():
                self.ended = None
                return [Line("retry", f"change {e.change_id} → {e.phase}: {_short(e.text)}")]
            case ev.ApiRetry():
                return [Line("dim", f"the API is busy; retrying ({e.retry})", indent=1)]
            case ev.ResultWritten():
                files = ", ".join(e.files) or "nothing (no changes)"
                return [Line("ok", f"wrote {files}")]
            case ev.RunEnded():
                self.ended = e.status
                self.running = []
                took = _elapsed(self.run_started, e.ts)
                if e.status == "completed":
                    return [Line("ok", "run completed" + (f" · {took}" if took else ""))]
                return [Line("fail", f"run {e.status}: {e.reason}" + (f" · next: {e.next_action}" if e.next_action else ""))]
        return []

    def _stop(self, task_id: str) -> None:
        self.running = [r for r in self.running if r.task_id != task_id]

    def status(self) -> str | None:
        """What is running now, e.g. "Spec · architect · attempt 2 · 0:41", or None."""
        if not self.running:
            return None
        r = self.running[-1]
        where = f" for {self.running[-2].label}" if len(self.running) > 1 else ""
        return f"{r.label}{where} · {r.expert.replace('_', ' ')} · attempt {r.attempt} · {_clock(time.monotonic() - r.since)}"


def _short(text: str, n: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}:{s % 60:02d}"


def _elapsed(start: datetime | None, end: datetime) -> str:
    return _clock((end - start).total_seconds()) if start else ""


def markdown_blocks(buffer: str) -> tuple[str, str]:
    """Split streamed Markdown into (complete blocks to print now, the rest to keep). A block ends at a blank
    line outside a code fence."""
    cut = 0
    for m in re.finditer(r"\n\s*\n", buffer):
        if buffer[: m.start()].count("```") % 2 == 0:
            cut = m.end()
    return buffer[:cut], buffer[cut:]


# ---------------------------------------------------------------- views


class PlainView:
    """Plain text through a callback. Progress waits while a reply streams, so lines don't interleave."""

    def __init__(self, write: Callable[[str], None]):
        self.write = write
        self.lock = threading.Lock()
        self.board = Board()

    def note(self, text: str) -> None:
        with self.lock:
            self.write(text)

    def event(self, e: ev.Event) -> None:
        self.board.apply(e)
        line = progress_line(e)
        if line:
            self.note(f"  · {line}\n")

    def document(self, title: str, text: str) -> None:
        self.note(f"\n----- {title} -----\n{text.rstrip()}\n----- end of {title} -----\n")

    def reply_begin(self) -> None:
        self.lock.acquire()

    def reply_chunk(self, text: str) -> None:
        self.write(text)

    def reply_end(self) -> None:
        self.write("\n")
        self.lock.release()

    def thinking(self, on: bool) -> None:
        pass


STYLE = {"ok": ("✓", "green"), "fail": ("✗", "red"), "retry": ("↻", "yellow"), "wait": ("◆", "cyan"),
         "info": ("·", "default"), "dim": (" ", "bright_black")}


class RichView:
    """A terminal: colored lines and Markdown replies above the prompt, a live status bar below it."""

    def __init__(self):
        self.board = Board()
        self.lock = threading.Lock()
        self.buffer = ""
        self.busy = False          # the agent is thinking or replying
        self.started_reply = False

    def console(self):
        from rich.console import Console
        return Console(file=sys.stdout, force_terminal=True, width=shutil.get_terminal_size().columns,
                       highlight=False, soft_wrap=False)

    def note(self, text: str) -> None:
        text = text.strip("\n")
        if text and text.strip() not in (">",):
            with self.lock:
                self.console().print(text, style="bright_black", markup=False)

    def event(self, e: ev.Event) -> None:
        lines = self.board.apply(e)
        if lines:
            from rich.text import Text
            with self.lock:
                c = self.console()
                for line in lines:
                    symbol, color = STYLE[line.kind]
                    text = Text("  " * line.indent + "  ")
                    if line.kind == "dim":
                        text.append(line.text, style="bright_black")
                    else:
                        text.append(f"{symbol} ", style=f"bold {color}")
                        text.append(line.text, style="bright_black" if line.kind == "info" else "default")
                    c.print(text)

    def document(self, title: str, text: str) -> None:
        """A whole document, e.g. the PRD at its review, in a box."""
        from rich.markdown import Markdown
        from rich.panel import Panel
        with self.lock:
            c = self.console()
            c.print()
            c.print(Panel(Markdown(text, code_theme="ansi_dark"), title=f"[bold]{title}[/]", title_align="left",
                          border_style="cyan", padding=(1, 2)))

    def reply_begin(self) -> None:
        self.buffer, self.started_reply = "", False

    def reply_chunk(self, text: str) -> None:
        self.buffer += text
        ready, self.buffer = markdown_blocks(self.buffer)
        if ready.strip():
            self._print_markdown(ready)

    def reply_end(self) -> None:
        if self.buffer.strip():
            self._print_markdown(self.buffer)
        self.buffer = ""

    def _print_markdown(self, text: str) -> None:
        from rich.markdown import Markdown
        from rich.padding import Padding
        with self.lock:
            c = self.console()
            if not self.started_reply:
                c.print()
                c.print("theseus ›", style="bold cyan")
                self.started_reply = True
            c.print(Padding(Markdown(text, code_theme="ansi_dark"), (0, 0, 0, 2)))

    def thinking(self, on: bool) -> None:
        self.busy = on
        if not on and self.started_reply:
            with self.lock:
                self.console().print()

    def toolbar(self):
        """The status bar under the prompt: the phase bar, then what runs now (prompt_toolkit formatted text)."""
        frame = SPINNER[int(time.monotonic() * 10) % len(SPINNER)]
        parts: list[tuple[str, str]] = [("", " ")]
        if self.board.tasks:
            for i, (label, state) in enumerate(self.board.bar()):
                if i:
                    parts.append(("fg:ansibrightblack", " ▸ "))
                style = {"done": "fg:ansigreen", "active": "fg:ansicyan bold", "pending": "fg:ansibrightblack"}[state]
                parts.append((style, ("✓ " if state == "done" else "") + label))
            parts.append(("", "\n "))
        status = self.board.status()
        if self.busy:
            parts.append(("fg:ansicyan", f"{frame} theseus is thinking"))
            if status:
                parts.append(("fg:ansibrightblack", f"   ·   {status}"))
        elif status:
            parts.append(("fg:ansicyan", f"{frame} {status}"))
        elif self.board.phase["review"] == "active":
            parts.append(("fg:ansicyan", "◆ waiting for your review"))
        else:
            parts.append(("fg:ansibrightblack", "describe what to build, ask a question, or type exit"))
        return parts


def progress_line(e: ev.Event) -> str | None:
    """One plain line of progress for the user, or None for events too small to show."""
    match e:
        case ev.AttemptStarted():
            return f"{e.task_id} attempt {e.attempt}: {e.expert} started"
        case ev.AuditCompleted():
            return f"{e.task_id} attempt {e.attempt}: audit {e.verdict}"
        case ev.TaskAccepted():
            return f"{e.task_id} accepted ({e.reason})"
        case ev.TaskStopped():
            return f"{e.task_id} stopped: {e.reason}"
        case ev.TaskReopened():
            return f"{e.task_id} reopened by {e.by}"
        case ev.TaskSuperseded():
            return f"{e.task_id} superseded by {e.by}"
        case ev.ReviewRequested():
            return f"waiting for your review of the PRD ({e.task_id} attempt {e.attempt})"
        case ev.ReviewDecided() if e.by == "user":
            return f"review of {e.task_id}: {e.decision}"
        case ev.ChangeRequested():
            return f"change {e.change_id} → {e.phase}"
        case ev.ResultWritten():
            return f"wrote {', '.join(e.files) or 'nothing (no changes)'}"
        case ev.RunEnded():
            return f"run {e.status}: {e.reason}"
    return None
