# Theseus

Claude Shannon built a mechanical mouse named Theseus that learned its way through a maze. It's one of the earliest learning machines, and the name fits agents finding their way through a task.

Theseus is a team of agents that builds what you describe, in the directory you run it in. You talk to one orchestrator agent. Behind it, a product analyst writes a PRD, an architect turns it into a spec, and a test writer and an implementer build each unit. Researchers answer questions from your files and the web, and an auditor checks every phase before the next one builds on it. The delegation, task tracking, auditing and re-running are plain Python written for this project; a library only handles the calls to the model.

It was built for Arkham's "Research Agent Teams" challenge ([CHALLENGE.md](CHALLENGE.md)).

## Install

Theseus needs Python 3.14 and [uv](https://docs.astral.sh/uv/).

```bash
uv tool install /path/to/this/repo
```

It reads your Anthropic API key from `ANTHROPIC_API_KEY`. It never reads your project's `.env`.

An installed copy doesn't pick up later changes to the repo: reinstall with `uv tool install --reinstall /path/to/this/repo`, or install it with `--editable` while developing.

## Use

Run it in any directory, empty or not:

```bash
cd my-project
theseus
```

The prompt stays at the bottom, with a status bar under it: the phase bar (`PRD ▸ Review ▸ Spec ▸ Build ▸ Done`) and a spinner on whatever runs now. Outcomes print above it: ✓ accepted, ✗ rejected or stopped, ↻ a retry or a reopen.

Then talk to it:

- **Describe what to build.** The run starts in the background, and its progress prints as it happens.
- **Review the PRD.** The run pauses and the agent walks you through the questions the analyst resolved. Confirm them, or correct them in your own words.
- **Ask questions** at any time, about the run or about your code and the problem. Research questions go to a researcher.
- **Inspect** the PRD, the spec, the task board, the code or any expert's log trail.
- **Request a change.** The agent says which phase it belongs to; only that phase and the work after it run again.
- **Get the result.** When the run completes, its files are written into your directory and the agent tells you which. If you edited one of those files while the run worked, that file is held back until you say whether to overwrite it.

`theseus --list` lists the directory's runs, and `theseus --run <id>` reopens one, for example one waiting for your review.

## Where things go

The team works on copies. Each run is recorded in `.theseus/runs/<run_id>/` inside your directory, which git ignores:

| Path | What it is |
|---|---|
| `events.jsonl` | The full record: every decision, model turn and tool call. Everything else is rebuilt from it. |
| `tasks.md` | The task board: every task, who did it, its status and attempts |
| `prd.md`, `spec.md`, `research.md` | The PRD, the spec and the findings ledger |
| `U1/tests/`, `U1/workspace/` | Each unit's test suite and code (`U1.2/…` when a unit was rebuilt) |

When a run completes, the accepted code and tests are copied into your directory at the paths the experts wrote them, relative to its root. A run reads at most 300 of your files, and skips `.env`, `.git`, `.venv`, `.theseus`, `node_modules` and files over 1 MB.

## How it works

- **The orchestrator agent** (`harness/session.py`) is the front desk. Every action is a tool, and the harness, not the model, decides what runs next.
- **The flow** (`harness/orchestrator.py`): PRD → review gate → spec → a test-writer + implementer pair per unit. Any expert can delegate a question to a researcher, as a logged sub-task.
- **Auditing** happens in two layers. Deterministic rules check that every link exists (IDs, citations, verbatim quotes, coverage, tests that run). Then an auditor agent checks that each link is *true*. A problem in the phase it reviewed sends that phase back with the auditor's feedback; a problem in an earlier phase reopens that phase and rebuilds only what was built on it.
- **The record** (`harness/events.py`): an append-only event log. A run's state is always rebuilt from it, so a run that crashed resumes from the last thing it shows.

Every design choice is logged with its rationale in [DECISIONS.md](DECISIONS.md).

## Development

```bash
uv sync
uv run pytest                                        # unit tests, with a fake model (no API calls)
uv run --env-file .env main.py run filter_orders end-to-end   # a scripted scenario against the real model
uv run main.py show runs/<run_id>                    # the readable record of a run
```

The scenarios in `tests/scenarios/` stage failures (a dropped criterion, a crash, an API outage, a weakened spec) and check that the harness recovers as designed. [AGENTS.md](AGENTS.md) has the full command list, the architecture and the progress checklist.
