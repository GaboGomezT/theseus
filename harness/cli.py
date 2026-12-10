"""The `theseus` command (D-057): the orchestrator agent, working on the directory you run it in.

    theseus              start a session here (a clean slate if the directory is empty)
    theseus --run ID     reopen a run of this directory, e.g. one waiting for your review
    theseus --list       list this directory's runs

Runs are recorded in .theseus/runs/ (ignored by git). Your files change only when you accept a result.
"""

import argparse
import sys
from pathlib import Path

import anthropic

from harness import events as ev
from harness.project import runs_root
from harness.session import Session


def main() -> int:
    parser = argparse.ArgumentParser(prog="theseus", description="A team of agents that builds what you describe, "
                                                                 "in the directory you run it in.")
    parser.add_argument("--run", metavar="ID", help="reopen a run of this directory (its ID or folder)")
    parser.add_argument("--list", action="store_true", help="list this directory's runs")
    args = parser.parse_args()
    project = Path.cwd()

    if args.list:
        root = project / ".theseus" / "runs"
        for run_dir in sorted(root.glob("run-*")) if root.exists() else []:
            state = ev.replay(ev.EventLog(run_dir, run_dir.name).read())
            goal = state.tasks["T1"].goal.splitlines()[0][:70] if "T1" in state.tasks else ""
            print(f"{run_dir.name}  {state.status:<11}  {goal}")
        return 0

    session = Session(anthropic.Anthropic(), project=project)
    print(f"Theseus · working in {project}\nDescribe what to build, ask a question, or type exit. "
          f"Nothing here changes until you accept a result.")
    if args.run:
        run_dir = Path(args.run) if Path(args.run).is_dir() else runs_root(project) / args.run
        print(session.attach(run_dir))
    print("> ", end="", flush=True)
    session.serve(sys.stdin)
    return 0


if __name__ == "__main__":
    sys.exit(main())
