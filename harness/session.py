"""The single streaming entry point (D-056): an orchestrator agent the user chats with.

The agent is the front desk. It starts runs, reports their progress, shows what was built, answers
questions (from the run's record, or through the research layer), walks the user through the PRD
review and sends their change requests to the right phase. It decides nothing the harness decides:
every action is a tool, and every tool that changes a run appends events through the orchestrator.

Threads: the run works in a background thread; the chat stays responsive. The run's thread is the
only writer of the run's log. When the run waits for a review, it blocks on a queue that only the
`review` tool fills, and that tool only works in a turn the user started (no tool calls input()).
What the user sees goes through a view (harness/ui.py, D-058): plain text, or the terminal UI.
"""

import json
import queue
import shutil
import threading
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import anthropic

from harness import events as ev
from harness.artifacts import ResearchAnswer, findings_of
from harness.experts import RESEARCH_CALLS_PER_ATTEMPT, RESEARCHER
from harness.orchestrator import NotResumable, Orchestrator, RunHalted, Scenario, Task
from harness.project import check_delivered, render_plan, result_plan, write_result
from harness.ui import PlainView, RichView, progress_line  # noqa: F401 (progress_line: re-exported)
from harness.project import runs_root as runs_root_of
from harness.report import render_board, render_run, render_trail

MODEL = "claude-sonnet-5-5"  # D-021: the owner's choice
MAX_TOOL_ROUNDS = 12         # per user message
MAX_RESULT_CHARS = 12_000    # a tool result the agent gets back (render_run includes whole briefs)
SNAPSHOT_SKIP = {"audit", "research", "sweeps", "web", "analyst", "architect"}

SYSTEM_PROMPT = """You are the orchestrator agent of a software team, and the user's only way in.
Behind you is a harness that runs the team: a product analyst writes the PRD, an architect writes
the spec, then a test writer and an implementer build each unit. Researchers answer questions
from the input files, the generated code and the web. An auditor sweeps every phase. The harness
decides delegation, retries, audits and re-runs; you don't. You act only through your tools.

Theseus builds Python only (D-059): its experts write Python modules and pytest tests, and its audits
run them. If the user names no language, it's Python: don't ask. If they ask for another language,
framework or stack that isn't Python (JavaScript, a web front end, Go, ...), say plainly that Theseus
only builds Python, offer to build it in Python instead, and don't start a run until they agree.

What you do:
- Start a run when the user describes a task (start_run). The team works on the directory the user
  started you in (or, in development, on a scenario), always on copies: the user's directory changes
  only when the run completes and its result is written.
- Report progress briefly when asked or when the harness tells you something happened. Progress
  lines are printed to the user directly; don't repeat them all.
- Show what was built (show) and answer questions from the run's record, citing task and attempt
  IDs (e.g. "T2 attempt 2"). For general questions about the problem or the code, call research;
  cite its findings by research ID (e.g. "Q.R1 F2").
- The PRD review: when the harness says the run is waiting, the user has just seen the full PRD
  printed above your reply, so don't repeat its requirements. Give the path to the PRD and its goal
  in one sentence, then walk the user through each resolved question, one short line each, and ask
  them to confirm or correct anything in the PRD, the requirements included. Call review only after the
  user has answered: approved if they confirm everything, changes_requested with their
  corrections otherwise. Never answer for them.
- Change requests after a run: decide the phase. A change in behaviour or scope goes to the prd;
  a change only in how the spec states or splits the work goes to the spec. Tell the user which
  phase and why, then call request_change.
- When a run in the user's directory completes, its result is written there at once (the PRD review
  was the user's checkpoint); tell them what was written. If some files were held back because the
  user changed them during the run, ask about those only, and call accept_result with write=true and
  overwrite_conflicts=true if they say yes. In a scenario run, the user accepts with accept_result.

Keep replies short and plain. Don't invent anything the record doesn't show."""


def _tool(name: str, description: str, properties: dict) -> dict:
    return {"name": name, "description": description, "input_schema": {
        "type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}}


def _str(description: str) -> dict:
    return {"type": "string", "description": description}


TOOLS = [
    _tool("start_run", "Start a run of the team on the task. Only one run at a time.",
          {"task": _str("The task as the user gave it (in a scenario, empty means the scenario's own task).")}),
    _tool("status", "The run's status and its task board.", {}),
    _tool("show", "Show part of the run's record.", {
        "what": {"type": "string", "enum": ["prd", "spec", "research", "tasks", "record", "code", "trail"]},
        "detail": _str("For code: a file name (empty lists the files). For trail: an expert role, e.g. "
                       "auditor. Otherwise empty.")}),
    _tool("research", "Ask a researcher a question about the problem, the input files or the code built "
                      f"so far. Up to {RESEARCH_CALLS_PER_ATTEMPT} per user message.",
          {"question": _str("One focused question.")}),
    _tool("review", "Give the user's PRD review decision to the waiting run. Only after the user answered.", {
        "decision": {"type": "string", "enum": ["approved", "changes_requested"]},
        "corrections": _str("The user's corrections, in their words; empty when approved.")}),
    _tool("request_change", "Send the user's change request to the finished run; it re-enters at the phase.", {
        "phase": {"type": "string", "enum": ["prd", "spec"]},
        "change": _str("The change, in the user's words.")}),
    _tool("accept_result", "In a scenario run: record that the user accepts the result. In the user's directory: "
                           "write=false lists what is left to write; write=true writes it (files held back as "
                           "conflicts need overwrite_conflicts=true, only if the user agreed).", {
        "write": {"type": "boolean"},
        "overwrite_conflicts": {"type": "boolean", "description": "Only if the user agreed to overwrite them."}}),
]


class Session:
    def __init__(self, client: anthropic.Anthropic, scenario_module: ModuleType | None = None,
                 runs_root: Path | None = None, run_client: Callable[[], anthropic.Anthropic] | None = None,
                 out: Callable[[str], None] | None = None, variant: str = "end-to-end",
                 sleep: Callable[[float], None] | None = None, project: Path | None = None,
                 view: "PlainView | RichView | None" = None):
        """Either a project directory (D-057: the user's own, clean slate) or a scenario module (development)."""
        assert (project is None) != (scenario_module is None), "a session works on a project or a scenario"
        self.client = client
        self.module = scenario_module
        self.project = project.resolve() if project else None
        self.variant = variant
        self.runs_root = runs_root or (runs_root_of(self.project) if self.project else Path("runs"))
        self.run_client = run_client or (lambda: client)
        self.view = view or PlainView(out or (lambda text: print(text, end="", flush=True)))
        self.sleep = sleep
        self.messages: list[dict] = []
        self.inbox: queue.Queue = queue.Queue()      # ("user", text) | ("notice", text) | ("eof", None)
        self.answers: queue.Queue = queue.Queue()    # review decisions for the waiting run
        self.progress: queue.Queue = queue.Queue()   # events from the run's thread, for the view
        self.orch: Orchestrator | None = None
        self.thread: threading.Thread | None = None
        self.questions: Orchestrator | None = None   # the session's own record of research questions
        self.turn = 0
        self.turn_from_user = False
        self.last_user_text = ""

    # ---------- Output ----------

    def say(self, text: str) -> None:
        self.view.note(text)

    def print_progress(self) -> None:
        """Runs in its own thread: hands the run's events to the view, in order."""
        while True:
            e = self.progress.get()
            if e is None:
                return
            self.view.event(e)
            if isinstance(e, ev.ReviewRequested):
                self.show_prd()

    def show_prd(self) -> None:
        """The PRD, in full, for the user to review (it's written before the review is requested)."""
        prd = self.orch.run_dir / "prd.md" if self.orch else None
        if prd and prd.exists():
            self.view.document("PRD", prd.read_text())

    def on_event(self, e: ev.Event) -> None:
        """Called by the run's thread for every event (D-056). Progress for the user; notices for the agent."""
        self.progress.put(e)
        if isinstance(e, ev.ReviewRequested):
            self.inbox.put(("notice", review_notice(e, self.orch.run_dir if self.orch else None)))
        elif isinstance(e, ev.RunEnded) and not (self.project and e.status == "completed"):
            self.inbox.put(("notice", f"The run ended {e.status}: {e.reason}"
                                      + (f". Next action: {e.next_action}" if e.next_action else "")))

    # ---------- The run ----------

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def reviewer(self, request: ev.ReviewRequested) -> tuple[str, str]:
        """The run's thread waits here until the user decides, through the review tool."""
        return self.answers.get()

    def attach(self, run_dir: Path) -> str:
        """Open an existing run (main.py chat --run); if it was waiting for a review, wait again."""
        before = ev.replay(ev.EventLog(run_dir, run_dir.name).read())
        name, variant = before.scenario.split(":", 1)
        scenario = Scenario.for_project(self.project, before.tasks["T1"].goal) if name == "project" \
            else Scenario.load(self.module, variant)
        self.orch = self.orchestrator(scenario, run_id=run_dir.name, root=run_dir.parent)
        if before.status != "completed":
            if before.awaiting_review:  # logged before this session: no new event will say so
                self.inbox.put(("notice", review_notice(before.awaiting_review, run_dir)))
                self.show_prd()
            self.background(self.orch.resume)
        return f"Opened {run_dir.name}: {before.status}"

    def orchestrator(self, scenario: Scenario, run_id: str | None = None, root: Path | None = None) -> Orchestrator:
        kwargs = {"sleep": self.sleep} if self.sleep else {}
        return Orchestrator(self.run_client(), scenario, runs_root=root or self.runs_root, run_id=run_id,
                            reviewer=self.reviewer, on_event=self.on_event, **kwargs)

    def background(self, work: Callable[[], ev.RunState]) -> None:
        def target():
            try:
                state = work()
                if self.project and state.status == "completed":
                    self.write_completed(state)
            except NotResumable as e:
                self.inbox.put(("notice", f"The run can't continue: {e}"))
            except Exception as e:  # the harness logs its own errors; this is for anything outside drive()
                self.inbox.put(("notice", f"The run's thread failed: {type(e).__name__}: {e}"))
        self.thread = threading.Thread(target=target, daemon=True)
        self.thread.start()

    def write_completed(self, state: ev.RunState) -> None:
        """D-058: a completed project run writes its result at once, except files the user changed since the
        run read them; the agent asks about those. Runs on the run's thread, the log's only writer."""
        plan = result_plan(state, self.orch.run_dir, self.project)
        safe = [w for w in plan if not w.conflict]
        conflicts = [w.path for w in plan if w.conflict]
        written = write_result(safe, self.project)
        check = check_delivered(state, self.orch.run_dir, self.project, self.orch.run_dir / "delivered-check") \
            if conflicts else ""  # D-060: the directory isn't the audited set, so test what the user has
        if written or conflicts:
            self.orch.emit(ev.ResultWritten, files=list(written), hashes=written, by="auto", held_back=conflicts,
                           check=check)
        shown = render_plan([w for w in safe if w.status != "same"]) if written else "nothing (no changes)"
        verified = ("\nEvery accepted suite passed against exactly these files, in the last unit's audit."
                    if not conflicts else "")
        held = (f"\nNot written, because the user changed them since the run read them: {', '.join(conflicts)}. "
                f"The suites were audited with Theseus's version of those files; with the user's version, {check}. "
                f"Tell the user both. Ask whether to overwrite them; if yes, call accept_result with write=true and "
                f"overwrite_conflicts=true." if conflicts else "")

        self.inbox.put(("notice", f"The run ended completed: {state.reason}. Its result was written into "
                                  f"{self.project}:\n{shown}{verified}{held}"))

    # ---------- Tools ----------

    def call(self, name: str, inp: dict) -> tuple[str, bool]:
        try:
            result, is_error = getattr(self, f"tool_{name}")(**inp)
        except Exception as e:
            result, is_error = f"{type(e).__name__}: {e}", True
        return result[:MAX_RESULT_CHARS], is_error

    def tool_start_run(self, task: str) -> tuple[str, bool]:
        if self.running():
            return "A run is already working; wait for it to end.", True
        if self.project:  # D-057: a clean slate on the user's directory
            if not task.strip():
                return "Ask the user what to build first.", True
            scenario = Scenario.for_project(self.project, task.strip())
        else:
            scenario = Scenario.load(self.module, self.variant)
            if task.strip():
                scenario = replace(scenario, goal=f"{scenario.goal}\nThe user's request: {task.strip()}")
        self.orch = self.orchestrator(scenario)
        self.background(self.orch.run)
        return f"Started {self.orch.run_id} (record: {self.orch.run_dir}).", False

    def tool_status(self) -> tuple[str, bool]:
        if self.orch is None:
            return "No run yet.", False
        run = self.orch.state()
        waiting = (f"\nWaiting for the user's review of {run.awaiting_review.task_id} attempt "
                   f"{run.awaiting_review.attempt}." if run.awaiting_review else "")
        return render_board(run) + waiting, False

    def tool_show(self, what: str, detail: str) -> tuple[str, bool]:
        if self.orch is None:
            return "No run yet.", True
        run_dir, run = self.orch.run_dir, self.orch.state()
        if what in ("prd", "spec", "research", "tasks"):
            path = run_dir / f"{what}.md"
            return (path.read_text(), False) if path.exists() else (f"No {what}.md yet.", True)
        if what == "record":
            return render_run(run), False
        if what == "trail":
            return render_trail(self.orch.log.read(), detail), False
        impl = next((t for t in reversed(run.tasks.values()) if t.expert == "implementer"
                     and t.status != "superseded"), None)
        if impl is None or impl.folder is None and impl.unit is None:
            return "No code yet.", True
        folder = run_dir / (impl.folder or f"{impl.unit}/workspace")
        files = sorted(p.name for p in folder.glob("*.py")) if folder.exists() else []
        if not detail:
            return f"{impl.task_id} ({impl.status}) in {folder.relative_to(run_dir)}: {', '.join(files) or 'nothing yet'}", False
        path = folder / Path(detail).name
        return (path.read_text(), False) if path.is_file() else (f"No {detail} in {folder.relative_to(run_dir)}.", True)

    def tool_review(self, decision: str, corrections: str) -> tuple[str, bool]:
        if self.orch is None or self.orch.state().awaiting_review is None:
            return "No review is pending.", True
        if not self.turn_from_user:
            return "Only the user can decide a review: ask them, and call review once they have answered.", True
        words = self.last_user_text if decision == "approved" else \
            f"{corrections.strip()} (the user said: {self.last_user_text!r})"
        self.answers.put((decision, words))
        return f"Sent: {decision}. The run continues.", False

    def tool_request_change(self, phase: str, change: str) -> tuple[str, bool]:
        if self.orch is None:
            return "No run yet.", True
        if self.running():
            return "The run is still working; ask again once it has ended.", True
        if not self.turn_from_user:
            return "Only the user can request a change.", True
        text = f"{change.strip()} (the user said: {self.last_user_text!r})"
        self.background(lambda: self.orch.change(phase, text))
        return f"Change sent to the {phase}; the run re-enters there.", False

    def tool_accept_result(self, write: bool = True, overwrite_conflicts: bool = False) -> tuple[str, bool]:
        if self.orch is None or self.orch.state().status != "completed":
            return "There's no completed run to accept.", True
        run = self.orch.state()
        plan = result_plan(run, self.orch.run_dir, self.project) if self.project else []
        if self.project and not write:
            return f"Accepting would write into {self.project}:\n{render_plan(plan)}", False
        if not self.turn_from_user:
            return "Only the user can accept the result.", True
        conflicts = [w.path for w in plan if w.conflict]
        if conflicts and not overwrite_conflicts:
            return (f"Not written: {', '.join(conflicts)} changed in the project since the run read it. "
                    f"Ask the user whether to overwrite."), True
        impl = next(t for t in reversed(run.tasks.values()) if t.expert == "implementer" and t.status == "accepted")
        self.orch.emit(ev.ReviewDecided, task_id=impl.task_id, gate="result", decision="approved", by="user",
                       reason=self.last_user_text)
        if not self.project:
            return f"Accepted ({impl.task_id}).", False
        written = write_result(plan, self.project)  # D-057: the only place a run writes into the project
        self.orch.emit(ev.ResultWritten, files=list(written), overwritten_conflicts=conflicts, hashes=written)
        return f"Accepted ({impl.task_id}). Wrote {', '.join(written) or 'nothing (no changes)'} into {self.project}.", False

    def tool_research(self, question: str) -> tuple[str, bool]:
        """The research layer from the chat (D-056 (5)): a researcher sub-task in the session's own record,
        reading the input files and a snapshot of what the run has built so far."""
        q = self.question_log()
        run = q.state()
        mine = [t for t in run.tasks.values() if t.parent == "Q"]
        if sum(t.parent_attempt == self.turn for t in mine) >= RESEARCH_CALLS_PER_ATTEMPT:
            return f"Research budget used: {RESEARCH_CALLS_PER_ATTEMPT} per user message.", True
        sub_id = f"Q.R{len(mine) + 1}"
        q.scenario.repo = self.snapshot(q.run_dir / "snapshots" / sub_id)
        sub = Task(sub_id, RESEARCHER, f"research/{sub_id}", [], goal=question, parent="Q", parent_attempt=self.turn)
        q.create(sub)
        try:
            accepted = q.run_task(sub)
        except RunHalted as h:
            q.emit(ev.TaskStopped, task_id=sub_id, reason=f"cut short: {h.reason}", next_action="Ask again later.")
            return f"Research {sub_id} was cut short: {h.reason}", True
        if not accepted:
            return f"Research {sub_id} stopped without an accepted answer: {q.state().tasks[sub_id].final_reason}", True
        answer = ResearchAnswer.model_validate(q.hand_in_of(sub_id))
        findings = [f.model_dump() for f in findings_of(q.state(), sub_id)]
        return json.dumps({"research": sub_id, "answer": answer.answer, "findings": findings}, ensure_ascii=False), False

    def question_log(self) -> Orchestrator:
        """The session's record of research questions: its own log, so it never writes into the run's."""
        if self.questions is None:
            scenario = self.orch.scenario if self.orch else (
                Scenario.for_project(self.project, "Questions asked in the chat") if self.project
                else Scenario.load(self.module, self.variant))
            kwargs = {"sleep": self.sleep} if self.sleep else {}
            self.questions = Orchestrator(self.client, replace(scenario, variant="questions"), runs_root=self.runs_root,
                                          run_id=f"session-{datetime.now(UTC):%Y%m%d-%H%M%S}", **kwargs)
            self.questions.emit(ev.RunStarted, scenario=f"{scenario.name}:questions", max_attempts=3, max_turns=30,
                                timeout_s=300, faults=[])
            self.questions.emit(ev.TaskCreated, task_id="Q", expert="user", goal="Questions asked in the chat",
                                criteria=[])
        return self.questions

    def snapshot(self, dest: Path) -> Path | None:
        """What the run has built so far (artifacts and code), for the researcher to read."""
        if self.orch is None or not self.orch.run_dir.exists():
            return None
        root = self.orch.run_dir
        for p in root.rglob("*"):
            rel = p.relative_to(root)
            if p.is_file() and p.suffix in (".py", ".md") and rel.parts[0] not in SNAPSHOT_SKIP:
                (dest / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(p, dest / rel)
        return dest if dest.exists() else None

    # ---------- The chat ----------

    def respond(self, text: str, from_user: bool) -> None:
        """One agent turn: stream its reply, run its tools, until it stops calling them."""
        self.turn += 1
        self.turn_from_user = from_user
        if from_user:
            self.last_user_text = text
        start = len(self.messages)
        self.messages.append({"role": "user", "content": text if from_user else f"[harness] {text}"})
        try:
            self.view.thinking(True)
            for _ in range(MAX_TOOL_ROUNDS):
                self.view.reply_begin()
                try:
                    with self.client.messages.stream(model=MODEL, max_tokens=4096, system=SYSTEM_PROMPT,
                                                     tools=TOOLS, messages=self.messages) as stream:
                        for chunk in stream.text_stream:
                            self.view.reply_chunk(chunk)
                        message = stream.get_final_message()
                finally:
                    self.view.reply_end()
                self.messages.append({"role": "assistant", "content": message.content})
                calls = [b for b in message.content if b.type == "tool_use"]
                if message.stop_reason != "tool_use" or not calls:
                    break
                results = []
                for b in calls:
                    result, is_error = self.call(b.name, b.input)
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": result, "is_error": is_error})
                self.messages.append({"role": "user", "content": results})
            else:
                self.say("(stopping here: too many tool calls for one message)\n")
        except anthropic.AnthropicError as e:  # the session and the run survive a failed chat turn
            del self.messages[start:]
            if isinstance(e, anthropic.CredentialsError | anthropic.AuthenticationError):
                self.say("\n(no working Anthropic credentials: set ANTHROPIC_API_KEY, then start again)\n")
            else:
                self.say(f"\n(the model call failed: {type(e).__name__}; say that again in a moment)\n")
        finally:
            self.view.thinking(False)

    def serve(self, lines: Iterable[str], prompt: str = "> ") -> None:
        """Read the user's lines in a thread; answer them and the harness's notices in order. The session
        ends on 'exit', or at the end of input once no run is working."""
        printer = threading.Thread(target=self.print_progress, daemon=True)
        printer.start()

        def read():
            for line in lines:
                self.inbox.put(("user", line.rstrip("\n")))
            self.inbox.put(("eof", None))
        threading.Thread(target=read, daemon=True).start()

        ended = False
        while True:
            try:
                kind, text = self.inbox.get(timeout=0.5)
            except queue.Empty:
                if ended and self.inbox.empty() and self.orch and self.orch.state().awaiting_review:
                    self.say(f"(input ended while the run waits for a review; reopen it with: "
                             f"main.py chat --run {self.orch.run_dir})\n")
                    break
                if ended and not self.running() and self.inbox.empty():
                    break
                continue
            if kind == "eof":
                ended = True
                continue
            if kind == "user" and text.strip().lower() in ("exit", "quit"):
                break
            if kind == "user" and not text.strip():
                continue
            self.respond(text, from_user=kind == "user")
            self.say(prompt if not ended else "")
        self.progress.put(None)
        printer.join(timeout=2)


def review_notice(e: ev.ReviewRequested, run_dir: Path | None = None) -> str:
    items = "\n".join(f"- {q}" for q in e.to_confirm) or "- (no open questions)"
    text = (f"The run is waiting for the user's review of the PRD ({e.task_id} attempt {e.attempt}). "
            f"Resolved questions to confirm or correct:\n{items}")
    prd = run_dir / "prd.md" if run_dir else None
    if prd and prd.exists():  # the whole PRD, so the user reviews what will be built, not only the questions
        shown = prd.resolve().relative_to(Path.cwd()) if prd.resolve().is_relative_to(Path.cwd()) else prd.resolve()
        text += f"\n\nThe full PRD, at {shown}:\n{prd.read_text()[:MAX_RESULT_CHARS]}"
    return text

