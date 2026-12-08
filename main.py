"""Command-line entry point for M1 (D-015).

    uv run --env-file .env main.py run filter_orders retry        # run a scenario variant (real model)
    uv run main.py show runs/<run_id> [--steps]                   # readable record of a run

The interactive single-agent chat that used to live here was the starting point for the
harness; its tools and loop now live in harness/tools.py and harness/agent_loop.py.
A single streaming entry point for everything is M6.
"""

import argparse
import importlib
import sys
from pathlib import Path

import anthropic

from harness.events import EventLog, replay
from harness.orchestrator import Orchestrator, Scenario
from harness.report import render_run
from tests.scenarios.expectations import check


def cmd_run(args) -> int:
    module = importlib.import_module(f"tests.scenarios.{args.scenario}.scenario")
    if args.variant not in module.VARIANTS:
        print(f"unknown variant {args.variant!r}; choose from {', '.join(module.VARIANTS)}", file=sys.stderr)
        return 2
    scenario = Scenario.load(module, args.variant)
    orchestrator = Orchestrator(anthropic.Anthropic(), scenario, runs_root=Path(args.runs))
    print(f"Running {scenario.name}:{scenario.variant} → {orchestrator.run_dir}", flush=True)

    state = orchestrator.run()
    print(render_run(state, show_steps=args.steps))

    problems = check(state, module.VARIANTS[args.variant]["expected"])
    print("\n" + "─" * 72)
    if problems:
        print("Expected outcome: NOT MET")
        for p in problems:
            print(f"  - {p}")
    else:
        print("Expected outcome: met")
    print(f"Record: {orchestrator.log.path}")
    return 1 if problems else 0


def cmd_show(args) -> int:
    run_dir = Path(args.run_dir)
    state = replay(EventLog(run_dir, run_id=run_dir.name).read())
    print(render_run(state, show_steps=args.steps))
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

    show = sub.add_parser("show", help="print the readable record of a finished run")
    show.add_argument("run_dir", help="e.g. runs/run-20261208-153000-filter_orders-retry")
    show.add_argument("--steps", action="store_true", help="list every model turn and tool call")
    show.set_defaults(func=cmd_show)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
