"""The `theseus` command (D-057): the orchestrator agent, working on the directory you run it in.

    theseus              start a session here (a clean slate if the directory is empty)
    theseus --run ID     reopen a run of this directory, e.g. one waiting for your review
    theseus --list       list this directory's runs

Runs work on copies and are recorded in .theseus/runs/ (ignored by git). When a run completes, its result
is written into the directory (D-058); a file you changed during the run is written only if you say so.

In a terminal (D-058), the prompt stays at the bottom with a status bar under it (the phase bar and what
runs now) while replies and progress print above it. Piped or captured, it falls back to plain lines.
"""

import argparse
import logging
import queue
import sys
import threading
from pathlib import Path

import anthropic

from harness import events as ev
from harness.project import runs_root
from harness.session import Session
from harness.ui import RichView


def main() -> int:
    parser = argparse.ArgumentParser(prog="theseus", description="A team of agents that builds what you describe, "
                                                                 "in the directory you run it in.")
    parser.add_argument("--run", metavar="ID", help="reopen a run of this directory (its ID or folder)")
    parser.add_argument("--list", action="store_true", help="list this directory's runs")
    args = parser.parse_args()
    logging.getLogger("anthropic").setLevel(logging.ERROR)  # the SDK's notes on credentials aren't for the user
    project = Path.cwd()

    if args.list:
        root = project / ".theseus" / "runs"
        for run_dir in sorted(root.glob("run-*")) if root.exists() else []:
            state = ev.replay(ev.EventLog(run_dir, run_dir.name).read())
            goal = state.tasks["T1"].goal.splitlines()[0][:70] if "T1" in state.tasks else ""
            print(f"{run_dir.name}  {state.status:<11}  {goal}")
        return 0

    run_dir = None
    if args.run:
        run_dir = Path(args.run) if Path(args.run).is_dir() else runs_root(project) / args.run
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        session = Session(anthropic.Anthropic(), project=project)
        print(f"Theseus · working in {project}\nDescribe what to build, ask a question, or type exit.")
        if run_dir:
            print(session.attach(run_dir))
        print("> ", end="", flush=True)
        session.serve(sys.stdin)
        return 0
    return terminal(project, run_dir)


def terminal(project: Path, run_dir: Path | None) -> int:
    """The terminal UI: prompt_toolkit owns the input line and the status bar; everything else prints above."""
    from prompt_toolkit import PromptSession
    from prompt_toolkit.patch_stdout import patch_stdout
    from prompt_toolkit.styles import Style
    from rich.console import Console

    banner = Console(highlight=False)
    banner.print(f"[bold cyan]Theseus[/] [bright_black]· working in {project}[/]")
    banner.print("[bright_black]Describe what to build, ask a question, or type exit. "
                 "Your files change only when a run completes.[/]\n")
    lines: queue.Queue = queue.Queue()
    with patch_stdout(raw=True):
        view = RichView()
        session = Session(anthropic.Anthropic(), project=project, view=view)
        if run_dir:
            for e in ev.EventLog(run_dir, run_dir.name).read():  # the phase bar starts from the run's log
                view.board.apply(e)
            view.note(session.attach(run_dir))
        worker = threading.Thread(target=session.serve, args=(iter(lines.get, None), ""), daemon=True)
        worker.start()
        prompt = PromptSession(bottom_toolbar=view.toolbar, refresh_interval=0.1,
                               style=Style.from_dict({"bottom-toolbar": "noreverse", "prompt": "ansicyan bold"}))
        while worker.is_alive():
            try:
                text = prompt.prompt([("class:prompt", "› ")])
            except (EOFError, KeyboardInterrupt):
                text = "exit"
            lines.put(text)
            if text.strip().lower() in ("exit", "quit"):
                break
        worker.join(timeout=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
