# AGENTS.md

This file provides guidance to AI coding agents (Claude Code, Codex, ...) working in this repository.

## What this repo is

An interview challenge: build a multi-agent "Research Agent Teams" harness (Planning → PRD → Spec → Implementation, a streaming orchestrator, ≥3 expert agents, an auditor with validation rules, and re-run logic). The challenge stresses that **delegation, task tracking, auditing and re-running must be hand-built**; libraries should only handle LLM calls.

**How we work:** the repo owner makes every engineering decision. Present the options and trade-offs, wait for a decision, then implement it in **small reviewable chunks**, stopping after each one. Don't make design choices that weren't discussed, and don't skip ahead to later milestones. Commit directly on `main`, and only when asked.

**Tests:** every significant code change adds, edits or removes unit tests in `tests/unit/` (fake model, no API calls), and `uv run pytest` must pass before a chunk is presented (D-018).

**Keep two records up to date:**
- **Progress checklist** (below): tick an item only after it has been shown working, or, for decisions, after the decision is made and logged.
- **Decision log** (`DECISIONS.md`): add an entry every time the owner makes an engineering decision, in their words, using the template in that file. Code should be traceable to a decision ID.

## Requirements

**[A] The challenge's explicit requirements** (summarized from the challenge doc, which wins if the two disagree):
- **A1** Planning → PRD → Spec → Implementation flow, producing a minimum viable solution; research on files or the web
- **A2** All interaction goes through a streaming orchestrator agent
- **A3** The orchestrator has ≥3 expert agents (the choice of roles is evaluated)
- **A4** Each expert has a log trail, exception handling and a traceback system
- **A5** Validation rules plus an auditor agent that sweeps the steps
- **A6** A prompt entry point (CLI or simple UI) with response validation; the user can view what was implemented and ask for changes
- **A7** Delegation, task tracking, auditing and re-running are implemented by us (highest weight); libraries only handle LLM serving and connection
- **A8** A well-structured, readable Python codebase
- **A9** Presentation: live demo including Q&A through the system; architecture, performance and future improvements
- **A10** Bonuses (optional): memory, self-improvement, agent hooks, low-level harnesses, gateway control, remote access, open-source or local models, security harnesses

**[E] Ways to demonstrate them, suggested by an independent evaluator** (not challenge requirements):
- The first runnable milestone exercises failure and recovery: delegation, tracking, auditing and re-running together
- An inspectable attempt record: the expert's brief, the auditor's evidence, the feedback given to the retry, the accept/stop reason
- A tests-pass-but-wrong case: the spec drops a PRD requirement; the auditor finds the earliest affected step and only downstream work re-runs
- Research that visibly shapes the product: a mock DB with an unexpected field name, traceable to the generated API
- A single interaction path: submit, follow progress, inspect, ask, approve and request changes from one streaming entry point
- Presentation: per-stage elapsed time; the live question "Why did you re-run that task, and what changed on the second attempt?"; one limitation and how to address it

## Progress checklist

Requirement tags refer to the lists above. Each milestone ends with a question the owner must be able to defend.

**When a milestone is done:** every acceptance item can be shown live from a fresh run, and the owner can answer the milestone's question without notes. The rationales in `DECISIONS.md` become the presentation's architecture slides.

### M0 Control-flow ownership · A7, A8
- [x] Decide framework vs own harness, and log the rationale (D-001)
- Defend: "Which parts of the orchestration did you write, and which did a library do?"

### M1 Minimal working version with failure and recovery · A3, A5, A7 · [E]
- [x] Orchestrator delegates a small task to ≥1 expert, and the auditor reviews its work
- [x] Attempt 1 is rejected and attempt 2 is accepted
- [x] A second run hits the retry budget and stops with a reason
- [x] The persisted run record shows: the expert's brief, the auditor's evidence, the feedback injected into the retry, and the accept/stop reason
- Defend: "What ends the retry loop, and how does the orchestrator decide between accept, retry and stop?"

### M2 Observability, exceptions, crash recovery · A4, A7
- [x] Per-expert log trail, linked to run, task and attempt (D-031)
- [x] An injected tool exception and a simulated API failure are each logged with a traceback, and each ends in the status your policy says (D-028, D-030, D-032)
- [x] A task killed after writing its artifact (but before being marked complete) either recovers safely or stops with an accurate status and a next action (D-029, D-033)
- [x] After that crash, the edit appears only once, and the task can't complete without passing validation (D-029)
- Defend: "Which failures go to the model, which are retried by code, which stop the run? What does the harness believe about a task that died mid-attempt?"

### M3 Full phase flow with ≥3 experts · A1, A3
- [x] Plan → PRD → Spec → Implementation runs end to end (D-050)
- [x] Each artifact can be traced to the task/attempt/expert that produced it and to the upstream artifact it was based on (D-038, D-048)
- Defend: "Why this split of experts? What can each one do that the others can't?"

### M4 Research shapes the product · A1 · [E]
- [x] An input file hides a detail (e.g. an unexpected field name in a mock DB) (D-053)
- [x] You can trace the research finding → the spec line that cites it → a query against the generated API that works because of it (`show --trace`, D-053)
- Defend: "How does a finding travel to the implementer, and how would you notice if it got lost?"

### M5 Cross-phase audit: tests pass but the result is wrong · A5, A7 · [E]
- [x] The auditor flags the omission and names the earliest affected step (D-054)
- [x] Only that step and the work downstream of it re-run (shown by unit tests, D-055)
- Defend: "How does the auditor detect what tests can't, and how do you decide what to invalidate?"

### M6 One streaming entry point for everything · A2, A6 · [E]
- [x] From a single session: submit a task, follow progress, inspect what was implemented, ask a question, request a change (D-056)
- [x] Command approvals go through the orchestrator stream; no tool calls `input()` (the PRD gate and accepting the result, D-056)
- [x] A change request re-enters the flow at the right phase (D-056)
- Defend: "Where does an approval request go, and what state is the run in while it waits?"

### M7 Safety / bonus (optional) · A10
- [x] Each expert works in its own folder: file tools are confined to it in code, and checks run in fresh copies, never in the user's directory (D-014, D-016, D-064)
- [x] Secrets are kept from the experts: `.env` is never copied or readable through tools, the API key is stripped from executed code, and refused reads are logged (D-014, D-057, D-064)
- [ ] OS-level sandbox for code the experts run (macOS Seatbelt): future work (D-064)
- [x] Agent hooks run during execution for edit journaling, web-source tracking, session progress, and human PRD review.
- [x] Memory: accepted research findings go into a run-wide ledger with IDs, are put in every later expert's brief automatically, and are rebuilt from the record when the run is reopened.
- [x] Low-level harness: a custom agent loop on the plain Anthropic SDK (D-001). Theseus dispatches every tool call, ends each attempt, and applies its own audit, retry and recovery rules.
- Defend: "What is your threat model for code the implementer writes and runs?"

### M8 Presentation · A9 · [E]
- [ ] Rehearsed live run with a forced audit failure + re-run and a change request
- [ ] Live Q&A answered through the system
- [ ] Architecture walkthrough grounded in that run's records
- [ ] Total and per-stage elapsed time reported
- [ ] One limitation, with a concrete mitigation
- Defend (live): "Why did you re-run that task, and what changed on the second attempt?"

## Commands

```bash
uv sync                                                    # install deps (Python >= 3.14)
uv run pytest                                              # unit tests (tests/unit/, fake model, no API key needed)
uv tool install .                                          # install the `theseus` command (D-057)
theseus                                                    # in any directory: a clean-slate session there; results written on completion
theseus --list / theseus --run <run_id>                    # this directory's runs / reopen one (e.g. waiting for a review)
uv run --env-file .env main.py chat                       # the same session on the current directory, from the repo
uv run --env-file .env main.py chat --scenario filter_orders  # M6 on the scenario's inputs instead
uv run --env-file .env main.py run filter_orders end-to-end # M3: PRD → gate → spec → one pair per unit, research delegated
uv run --env-file .env main.py run filter_orders dropped-requirement  # M5: weakened spec caught by the auditor's sweep
uv run --env-file .env main.py run filter_orders retry     # run a scenario variant against the real model
uv run --env-file .env main.py run filter_orders impossible   # contradicting criteria → attempt limit, conflict flagged
uv run --env-file .env main.py run filter_orders corrupted    # every submission broken → retry limit
uv run --env-file .env main.py run filter_orders tool-error   # first edit_file raises → model recovers, traceback logged
uv run --env-file .env main.py run filter_orders api-error    # first model call fails 529 → retried by code, logged
uv run --env-file .env main.py run filter_orders crash        # process dies after T2's submit (exit 75) → then:
uv run --env-file .env main.py resume runs/<run_id>           # continue a run that died or was halted, from its log
uv run main.py show runs/<run_id> [--steps]                # readable record of a run
uv run main.py show runs/<run_id> --expert implementer     # one expert's log trail
uv run main.py show runs/<run_id> --trace F2               # a finding's path: quote → requirement → criterion → test
uv run --env-file .env pytest tests/scenarios -v           # scenario (behaviour) tests: real model, costs API calls
```

VS Code injects `.env` into its terminals automatically (`python.terminal.useEnvFile` in `.vscode/settings.json`); the code itself doesn't load `.env`. No linters are set up yet.

## Current architecture (M6)

The decisions behind each part are in `DECISIONS.md` (IDs in brackets).

- `harness/events.py`: the event vocabulary, the append-only `EventLog` (`runs/<run_id>/events.jsonl`), and `replay`, which rebuilds run → task → attempt state from events. Which attempts count toward the limit is decided here [D-005, D-034].
- `harness/tools.py`: each expert's `Toolbox`, confined to its own folder (realpath checks, `.env` denied); `run_python` runs without secrets. Tool errors go back to the model; the log also gets the traceback [D-014, D-016, D-028].
- `harness/agent_loop.py`: one attempt, the model ↔ tools loop; ends on `submit`, 30 turns, 5 minutes or an API failure; plain-text replies are nudged; brief API problems are retried by our code (SDK retries off), each logged as `api_retry`; a bug in our code is raised, not blamed on the expert; every turn and tool call is logged. An expert with a search cap gets the provider's web search (`max_uses` = cap; a nudge resets the provider's count, so ours spans the attempt), removed at the cap by an appended `tool_removal` message (never by editing `tools`); `pause_turn` is resumed as is [D-004, D-017, D-021, D-028, D-032, D-044].
- `harness/experts.py`: each expert as data (prompt, tools, strict `submit`, brief builder) [D-007, D-019]. The researcher answers one delegated question from the input files, the existing code and the web (`fetch_url`, web search capped at 5 per attempt) [D-044, D-052]. The product analyst (PRD) and the architect (spec) read nothing directly [D-050, D-052]. Then the test writer and the implementer. `RESEARCH_TOOL` is the `research(question)` tool every M3 expert gets, up to 5 calls per attempt [D-051, D-052].
- `harness/artifacts.py`: the research answer, PRD and spec models; the run-wide findings ledger rebuilt from the log; the deterministic rules V1–V8 (IDs, citations, verbatim excerpts, names, coverage, resolved questions, public interface); and the Markdown views `research.md`, `prd.md`, `spec.md` [D-038, D-039, D-043, D-050, D-052].
- The auditor agent (`AUDITOR` in `experts.py`, D-054): every PRD, spec and test suite that passes its rules is swept by an auditor sub-task (`T2.A1`, …; no tools) that judges whether each link is true. Its verdict is checked by V9 (`audit_sweep` in `artifacts.py`), then decides the attempt; one `audit_completed` per attempt, after the sweep. A problem in the swept phase rejects the attempt with the auditor's feedback; at most 3 failed sweeps per phase. If it blames an earlier phase, that phase is reopened (`task_reopened`, its next brief gets the auditor's problems and its previous hand-in), the phases after it are reopened to rebuild on it, and unit tasks built on them are superseded (`task_superseded`) and recreated from the new spec with new IDs and folders (`U1.2/…`). Upstream work is kept; attempts before a reopen don't count.
- `harness/auditor.py`: deterministic audits in fresh copies with pytest: test suites (TS1–TS4, raising stub) and implementations (IM1–IM3, hidden tests, criteria-only feedback) [D-011, D-022]. Each unit builds on the units accepted before it: its folder and audit copy hold their accepted files (`unit_outputs` in `harness/project.py`, the same list delivery writes), their suites run in its audit, and breaking one rejects the attempt (IM4); a test writer can't replace an earlier suite (TS1) [D-060].
- `harness/orchestrator.py`: two plans. M1 (fault variants): T1 tests → T2 implementation. M3 (`end-to-end`): T1 analyst → PRD review gate (auto-approved and logged until M6) → T2 architect, then a test-writer + implementer pair per spec unit, created from the accepted spec as logged tasks. Any M3 expert's `research` call runs a researcher sub-task (`T1.R1`, …) synchronously under the same accept / retry / stop rules; its accepted findings join the ledger and are the tool result. A research call cut short by the API or a crash ends its caller's attempt uncharged. Planning is delegation, shown as the task board `tasks.md`. Briefs and audits are chosen per expert; retries of artifact experts get the feedback plus their rejected hand-in [D-012, D-023, D-027, D-037, D-043, D-051, D-052]. Each step of a task is chosen from the task's state as replayed from the log, so a fresh run and `resume` share one path [D-029]. API outages, refused requests and harness bugs end the run with a next action and aren't charged to the expert [D-028, D-033, D-034].
- `harness/faults.py`: staged M2 failures (`tool-exception:<tool>`, `api-error:<status>`), each fired once per run and logged as `fault_injected`; the `crash-after-submit:<task>` and M1 faults live in the orchestrator [D-002, D-025, D-030].
- `harness/report.py`: the readable record of a run, one expert's log trail (`show --expert`) [D-031], the task board (`tasks.md`) [D-052], and a finding's trace into the product (`show --trace`) [D-053].
- `harness/session.py`: the single streaming entry point (D-056), an orchestrator agent (`claude-sonnet-5-5`, streamed replies) with tools over the harness: `start_run`, `status`, `show`, `research`, `review`, `request_change`, `accept_result`. The run works in a background thread and is the only writer of its log; its events go to a view (`harness/ui.py`, D-058): plain lines, or in a terminal a prompt_toolkit input line with a status bar (phase bar, spinner) and rich-colored outcome lines and Markdown replies above it. The PRD gate logs `review_requested` and the run's thread waits until the `review` tool answers, which only works in a turn the user started; the user's words are logged. A correction or a change request (`change_requested`, CR1, …) reopens its phase (the M5 reopen), and the user's decisions go into every later brief and sweep. Research from the chat runs researcher sub-tasks (`Q.R1`, …) in the session's own record, reading the inputs plus a snapshot of what the run has built. With no one to ask (`main.py run`), the gate still auto-approves.
- `harness/project.py` and `harness/cli.py`: Theseus on the user's directory (D-057). `Scenario.for_project` makes a clean-slate run: the user's task, the directory's files (no `.env`, `.git`, `.theseus`, `.venv`, large files) copied with their paths to researchers, test writers and implementers, no fixed interface (V8 off). Runs are recorded in `.theseus/runs/` (git-ignored) with each file's hash (`project_read`); when a run completes its files are written at once (`result_written` by "auto", D-058); a file the user changed during the run is held back until they say yes. `theseus` is the installed command (`pyproject.toml`).
- `main.py`: the development CLI (`run`, `resume`, `show`, `chat`). `tests/scenarios/`: scenarios with expected outcomes, plus the checker [D-018]. The `end-to-end` variant also gets `orders_schema.md`, which says the legacy code `P` means `paid`, and its check calls the generated `filter_orders('paid')` and requires orders 4 and 9 [D-053].
- The model is `claude-sonnet-5-5`, which the owner chose on purpose; keep it. It doesn't support forced tool use [D-021].
