"""Command-line entry point for M1 (D-015).

    uv run --env-file .env main.py run filter_orders retry        # run a scenario variant (real model)
    uv run --env-file .env main.py resume runs/<run_id>           # continue a run that died or was halted (D-029)
    uv run main.py show runs/<run_id> [--steps]                   # readable record of a run
    uv run main.py show runs/<run_id> --expert implementer         # one expert's log trail (D-031)

The interactive single-agent chat that used to live here was the starting point for the
harness; its tools and loop now live in harness/tools.py and harness/agent_loop.py.
A single streaming entry point for everything is M6.
"""

import argparse
import importlib
import sys
from pathlib import Path

import anthropic

from harness.agent_loop import Limits
from harness.events import EventLog, ReplayError, replay
from harness.orchestrator import NotResumable, Orchestrator, Scenario
from harness.report import render_run, render_trace, render_trail
from tests.scenarios.expectations import check


def report(state, module, variant: str, orchestrator: Orchestrator, show_steps: bool) -> int:
    """Print the run's record, then whether it matched the variant's expected outcome (D-018)."""
    print(render_run(state, show_steps=show_steps))
    problems = check(state, module.VARIANTS[variant]["expected"], orchestrator.run_dir)
    print("\n" + "─" * 72)
    if problems:
        print("Expected outcome: NOT MET")
        for p in problems:
            print(f"  - {p}")
    else:
        print("Expected outcome: met")
    print(f"Record: {orchestrator.log.path}")
    return 1 if problems else 0


def cmd_run(args) -> int:
    module = importlib.import_module(f"tests.scenarios.{args.scenario}.scenario")
    if args.variant not in module.VARIANTS:
        print(f"unknown variant {args.variant!r}; choose from {', '.join(module.VARIANTS)}", file=sys.stderr)
        return 2
    scenario = Scenario.load(module, args.variant)
    orchestrator = Orchestrator(anthropic.Anthropic(), scenario, runs_root=Path(args.runs))
    print(f"Running {scenario.name}:{scenario.variant} → {orchestrator.run_dir}", flush=True)
    return report(orchestrator.run(), module, args.variant, orchestrator, args.steps)


def cmd_resume(args) -> int:
    """D-029, D-033: rebuild the run from its log and continue from the last thing it shows."""
    run_dir = Path(args.run_dir)
    try:
        before = replay(EventLog(run_dir, run_id=run_dir.name).read())
    except ReplayError as e:
        print(f"can't read the run's log: {e}", file=sys.stderr)
        return 2
    name, variant = before.scenario.split(":", 1)
    module = importlib.import_module(f"tests.scenarios.{name}.scenario")
    orchestrator = Orchestrator(
        anthropic.Anthropic(), Scenario.load(module, variant), runs_root=run_dir.parent, run_id=run_dir.name,
        max_attempts=before.max_attempts, limits=Limits(max_turns=before.max_turns, timeout_s=before.timeout_s),
    )
    try:
        state = orchestrator.resume()
    except NotResumable as e:
        print(f"not resumable: {e}", file=sys.stderr)
        return 2
    print(f"Resumed {before.scenario} → {run_dir}: {state.resumes[-1].found}", flush=True)
    return report(state, module, variant, orchestrator, args.steps)


def cmd_show(args) -> int:
    run_dir = Path(args.run_dir)
    events = EventLog(run_dir, run_id=run_dir.name).read()
    if args.expert:  # D-031: one expert's log trail, straight from the event log
        try:
            print(render_trail(events, args.expert))
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        return 0
    if args.trace:  # D-053: a finding's path into the product
        try:
            print(render_trace(replay(events), args.trace))
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        return 0
    print(render_run(replay(events), show_steps=args.steps))
    return 0


def cmd_chat(args) -> int:
    """D-056: the single streaming entry point, an orchestrator agent you chat with."""
    from harness.session import Session
    if args.scenario:  # development: a scenario's inputs and checks
        module = importlib.import_module(f"tests.scenarios.{args.scenario}.scenario")
        session = Session(anthropic.Anthropic(), module, runs_root=Path(args.runs))
    else:  # D-057: a clean slate on the current directory, as the theseus command does
        session = Session(anthropic.Anthropic(), project=Path.cwd())
    print("Orchestrator agent. Describe a task, ask a question, or type exit.")
    if args.run:
        print(session.attach(Path(args.run)))
    print("> ", end="", flush=True)
    session.serve(sys.stdin)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="main.py", description="Research Agent Teams harness (M1)")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run a scenario variant against the real model")
    run.add_argument("scenario", help="folder name under tests/scenarios, e.g. filter_orders")
    run.add_argument("variant", help="e.g. retry or impossible")
    run.add_argument("--runs", default="runs", help="where run folders are created (default: runs)")
    run.add_argument("--steps", action="store_true", help="list every model turn and tool call")
    run.set_defaults(func=cmd_run)

    resume = sub.add_parser("resume", help="continue a run that died, or was halted by the API or a harness bug")
    resume.add_argument("run_dir", help="e.g. runs/run-20261208-153000-filter_orders-crash")
    resume.add_argument("--steps", action="store_true", help="list every model turn and tool call")
    resume.set_defaults(func=cmd_resume)

    chat = sub.add_parser("chat", help="talk to the orchestrator agent: run, follow, ask, review, change (M6)")
    chat.add_argument("--scenario", help="run a scenario instead of the current directory, e.g. filter_orders")
    chat.add_argument("--run", help="open an existing run, e.g. one waiting for a review")
    chat.add_argument("--runs", default="runs", help="with --scenario: where run folders are created")
    chat.set_defaults(func=cmd_chat)

    show = sub.add_parser("show", help="print the readable record of a finished run")
    show.add_argument("run_dir", help="e.g. runs/run-20261208-153000-filter_orders-retry")
    show.add_argument("--steps", action="store_true", help="list every model turn and tool call")
    show.add_argument("--expert", metavar="ROLE", help="one expert's log trail, e.g. implementer or test_writer")
    show.add_argument("--trace", metavar="FINDING", help="a finding's path into the product, e.g. F2")
    show.set_defaults(func=cmd_show)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
