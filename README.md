<p align="center"><img src="assets/theseus-team.png" alt="Theseus: three pixel-art mice working out a maze together" width="640"></p>

# Theseus

Theseus is a multi-agent harness built from scratch that takes a task from plan to PRD, spec and tested Python code, auditing every step and retrying what fails.

You talk to one agent in your terminal. Behind it:
- a product analyst writes a PRD and you review it;
- an architect turns the PRD into a spec;
- a test writer and an implementer build each unit of the spec.

Researchers answer the team's questions from your files and the web. An auditor checks every phase before the next one builds on it. When the run is done, the result lands in your directory as tested Python code.

The agents decide what to write. Plain Python code decides everything else: who works on what, what counts as done, when to retry and when to stop. Every step is recorded, so you can always see why something happened.

## Why "Theseus"

Claude Shannon built a mechanical mouse named Theseus that learned its way through a maze. It's one of the earliest learning machines, and the name fits agents finding their way through a task.

## Install

You need Python 3.14, [uv](https://docs.astral.sh/uv/) and an Anthropic API key.

```bash
uv tool install git+https://github.com/GaboGomezT/theseus
export ANTHROPIC_API_KEY=sk-ant-...
```

Theseus reads the key from `ANTHROPIC_API_KEY`. It never reads your project's `.env`.

To update to the latest version:

```bash
uv tool upgrade theseus
```

To work on Theseus itself, clone it and install your checkout instead:

```bash
git clone https://github.com/GaboGomezT/theseus
cd theseus && uv sync
uv tool install --editable .
```

## Use

Run it in any directory, empty or not:

```bash
cd my-project
theseus
```

The prompt stays at the bottom of the screen, with a status bar under it. The status bar shows where the run is (`PRD ▸ Review ▸ Spec ▸ Build ▸ Done`) and a spinner on whatever is running now. Progress prints above the prompt, one line per outcome:

- **✓** a phase or unit was accepted;
- **✗** something was rejected or stopped;
- **↻** a retry, a reopened phase, or a change request.

A typical session:

1. **Describe what to build.** For example: *"Add a function count_by_status() to store.py that counts the orders in orders.json by status."* The run starts in the background, and you can keep chatting.
2. **Review the PRD.** The run pauses and the full PRD appears in a box. The agent then lists the questions the analyst had to settle on its own. Confirm them, or correct anything in your own words; a correction sends the PRD back to be rewritten.
3. **Follow along, or ask.** Ask about progress, the spec, the code, or why something was retried. Questions about your code or the problem go to a researcher.
4. **Get the result.** When the run completes, the new and changed files are written into your directory, and the agent tells you which ones. If you edited one of those files while the run was working, that file is held back until you say whether to overwrite it.
5. **Ask for changes.** Describe what to change. Only the affected phase and the work built on it run again, and the new result is written the same way.

### Commands

| Command | What it does |
|---|---|
| `theseus` | Start a session in the current directory |
| `theseus --list` | List this directory's runs, with their status and task |
| `theseus --run <run_id>` | Reopen a run: resume one you stopped (Ctrl-C included), answer a pending review, or ask about a finished one |
| `exit` (or Ctrl-C / Ctrl-D) | Leave the session. A run that was working can be resumed later with `--run` |

### Where things go

The team works on copies of your files, never on your files directly. Each run is recorded in `.theseus/runs/<run_id>/` inside your directory, which git ignores:

| Path | What it is |
|---|---|
| `events.jsonl` | The full record: every decision, model turn and tool call. Everything else is rebuilt from it. |
| `tasks.md` | The task board: every task, who did it, its status and attempts |
| `prd.md`, `spec.md`, `research.md` | The PRD, the spec, and the research findings |
| `U1/tests/`, `U1/workspace/` | Each unit's test suite and code (`U1.2/…` when a unit was rebuilt) |

A run reads at most 300 of your files. It skips `.env`, `.git`, `.venv`, `.theseus`, `node_modules` and files over 1 MB.

## How it works

```mermaid
flowchart TD
    U([You, in the terminal]) <-->|chat, streamed| O[Orchestrator agent]
    O -->|tools: start, status, show,<br/>review, change, research| H{{Harness: plain Python<br/>delegation · tracking · audits · retries}}
    H --> PA[Product analyst<br/>writes the PRD]
    PA --> G{{Your PRD review}}
    G --> AR[Architect<br/>writes the spec]
    AR --> TW[Test writer<br/>one suite per unit]
    TW --> IM[Implementer<br/>one module per unit]
    IM --> W[(Your directory)]
    PA & AR & TW & IM -.->|"research(question)"| R[Researcher<br/>your files and the web]
    PA & AR & TW -.->|each hand-in| A[Auditor agent<br/>sweeps the phase]
    H <--> L[(events.jsonl<br/>append-only record)]
```

**The orchestrator agent** is the front desk. Every action it takes is a tool call into the harness, and it can't skip a step, approve a review for you, or decide a retry. Its replies stream as they are written.

**The harness** runs the flow. It hands each task to an expert with a written brief, tracks every task and attempt, audits each hand-in, and decides whether to accept it, retry it or stop. When it retries, it sends the audit's feedback and the rejected hand-in back to the expert. Each task has a fixed budget of 3 attempts.

It's a custom, lower-level harness built directly on the Anthropic SDK, with no agent framework ([D-001](DECISIONS.md)). The SDK only sends requests and returns responses. Here is one model turn of an attempt ([`harness/agent_loop.py`](harness/agent_loop.py)):
1. Theseus sends the expert's conversation so far through the SDK, and gets back the model's reply, usually a tool call such as `edit_file` or `research`.
2. Theseus dispatches that tool itself, confined to the expert's folder, and logs the call.
3. It adds the tool's result to the conversation, and the next turn starts with it.
4. Theseus decides when the attempt ends: on `submit`, or at a limit of 30 turns, 5 minutes or an API failure.

The orchestrator then applies its own rules to the attempt: the audit, then accept, retry or stop, and recovery after a crash. None of that is left to the model or the SDK.

**The experts** each have their own prompt, tools and folder:

| Expert | Does | Can use |
|---|---|---|
| Product analyst | Turns your task into a PRD: scope, requirements, resolved questions | research |
| Architect | Turns the PRD into a spec: units, interfaces, test criteria | research |
| Test writer | Writes a pytest suite for one unit | its folder, research |
| Implementer | Writes the module for one unit | its folder, Python (no secrets), research |
| Researcher | Answers one question, citing exact quotes as numbered findings | your files, the web |
| Auditor | Judges whether each link holds: findings → requirements → spec → tests | what it's shown |

**Auditing has two layers:**
- **Rules written in code** check that every link exists: IDs, citations, quotes that match their source word for word, coverage, and tests that run. Code is checked in a fresh copy against the accepted tests plus hidden ones.
- **The auditor agent** then checks that each link is *true*. For example, a criterion might cite the right requirement but test something else.

**Units build on each other.** Each unit starts from the files of the units accepted before it, so it can reuse their code instead of duplicating it. Its audit also runs their tests: if its files break an earlier unit, the attempt is rejected and retried. The last unit's audit therefore runs every accepted suite against exactly the files you receive.

If the auditor finds a problem in the phase it reviewed, that phase is retried with its feedback. If the problem started in an earlier phase, the harness reopens that phase. It then rebuilds only the work that depended on it.

**Findings travel.** A fact a researcher finds gets a number (`F2`). The requirement that relies on it cites `F2`, the test criterion cites the requirement, and the test checks the criterion. You can trace any finding into the code.

**Findings are the run's memory.** Take one finding through a run:
1. While writing the PRD, the product analyst asks a researcher what the order statuses mean. The researcher finds that the legacy status `"P"` means `"paid"`, and quotes the line that says so.
2. Once the research is accepted, the finding goes into the run's findings ledger with a run-wide ID, e.g. `F1`.
3. When the architect starts, Theseus puts the whole ledger in its brief automatically. The architect can cite `F1` in the spec without asking a researcher again. So does every expert after it. [`test_each_brief_carries_what_it_builds_on`](tests/unit/test_m3_flow.py) checks that the findings reach the architect's brief.

The ledger is rebuilt from the run's record. Reopening the same run, with `theseus --run`, reconstructs it with the same IDs. A fresh run starts with its own, empty ledger.

**Failures are sorted:**
- A broken tool call goes back to the model as an error it can fix.
- A brief API outage is retried by the harness, without using up the expert's attempts.
- A crash leaves the record intact, and `--run` resumes from the last step the record shows as finished.

Every design choice is logged with its reasoning in [DECISIONS.md](DECISIONS.md).

### Agent hooks during execution

The harness passes callbacks into a run, and they fire while the agents are working:

| Hook | When it runs | Why |
|---|---|---|
| `journal` | Before a file edit | Records the intended change, so Theseus can recover if the process crashes around the write. [`test_crash_recovery.py`](tests/unit/test_crash_recovery.py) checks that an interrupted edit is applied exactly once after a resume. |
| `fetched` | After a web page snapshot is saved | Records the URL and the content's hash, so a finding can be traced to the page the researcher saw. |
| `on_event` | After a run event is saved | Queues the event, so the session can show progress. |
| `reviewer` | When the PRD reaches human review | Waits for the user to approve it or request changes. |

## Security

The experts can only reach what Theseus gives them. These rules are enforced in code, not in the prompts, and each one has unit tests:

| Mechanism | What it does |
|---|---|
| Confined file tools | Every path an expert sends to `read_file`, `edit_file` or `list_files` is resolved (`..`, symlinks) and refused if it's outside the expert's own folder. |
| `.env` refused | `.env` and `.env.*` can't be read through a tool, even inside the folder, and don't appear in listings. |
| `.env` never copied | When Theseus copies your project for the experts, it leaves out `.env`, `.git`, `.venv` and large files. |
| API key stripped | Code the experts write runs with only `PATH` in its environment, so `ANTHROPIC_API_KEY` isn't there. |
| Hidden tests | The implementer can't read the tests its code is judged by. |
| No shell | Only the implementer can run code, and only its own `.py` files. The test writer can't run anything. |
| Separate copies | Every check runs in a fresh copy, never in your directory. Results are written to your directory only at the end, and a file you edited during the run is held back until you say so. |
| Time limits | 60 seconds per script, a limit per test run, and 5 minutes per attempt. |

A refused tool call goes back to the expert as "access denied", and is recorded in the run's log.

**What isn't covered yet:** the code an expert writes and runs (the implementer's scripts, and the test suites run in audits) runs as you, with your permissions. The file tools can't reach a secret, but that code could open a file by its full path, such as `~/.ssh/...` or your project's `.env`, and it can use the network. The fix is an OS-level sandbox around the three places generated code runs, on macOS with the built-in Seatbelt (`sandbox-exec`). It would allow reads of the Python runtime and the one working folder, writes only to that folder, and network only to localhost. See D-064 in [DECISIONS.md](DECISIONS.md).

## Limitations

- **Python only.** Theseus writes Python and tests it with pytest. If you don't name a language, it uses Python. If you ask for another language, it offers to build the same thing in Python instead.
- **Standard library only.** The code it writes can use Python's standard library, and nothing else: no web frameworks, database drivers or other packages from PyPI. Theseus runs and tests the code in its own environment, where no other packages are installed, so a server is built with `http.server` rather than FastAPI or Flask.
- **No OS-level sandbox yet.** Code the experts write runs with your permissions; see [Security](#security).

## Development

### Unit tests

```bash
uv sync
uv run pytest
```

The unit tests (`tests/unit/`) use a scripted fake model. They make no API calls and need no key.

### Scenario tests

Scenarios check that Theseus behaves correctly when something goes wrong. Each variant stages one thing that could go wrong in a real run, then checks how the run handles it:
- an expert's work fails its audit, and the retry has to fix it;
- a spec quietly drops a requirement, and its tests would still pass;
- the task can't be done at all;
- a tool raises an exception;
- the API is overloaded;
- the process dies in the middle of a task.

The check is on how the run ends: retried, recovered, or stopped with a reason and a next action. One variant, `end-to-end`, stages nothing: it checks that the full flow works and that research shapes the product.

All variants use the same small task: implement `filter_orders(status)` over an `orders.json` where some old orders use the legacy status code `"P"` instead of `"paid"`. Each has fixed input files and an expected outcome. They run the whole team against the real model, so they cost API calls.

Each variant is described in the tables below, then how to run them.

The full flow (PRD, review, spec, units):

| Variant | What happens | What it shows |
|---|---|---|
| `end-to-end` | The whole flow on the task. The inputs include `orders_schema.md`, which says `"P"` means paid. | Research shapes the product: the finding about `"P"` is cited by a requirement, then a criterion, then a test. Calling the generated `filter_orders("paid")` returns the legacy orders 4 and 9. |
| `dropped-requirement` | The task adds a date range. The architect's first spec is quietly weakened, so its date criteria no longer test dates. Its tests would still pass. | The auditor's sweep of the spec catches it before any unit is built. The spec is redone, and the generated code returns exactly orders 2 and 10 for the date range. |

Implementation only (a test writer, then an implementer, with fixed criteria):

| Variant | What happens | What it shows |
|---|---|---|
| `retry` | The implementer's first brief leaves out criterion C2 (`"paid"` also matches `"P"`). | The audit fails C2 on attempt 1. The retry gets that feedback, and a later attempt is accepted. |
| `impossible` | The criteria contradict each other: an unknown status must return `[]` (C3) and also raise an error (C5). | No attempt can pass. The task stops at its 3-attempt limit, and the next action names both C3 and C5. |
| `corrupted` | Every submission is broken in its audit copy. | Nothing the expert does can fix it, so the attempt limit ends the run with a stop reason and a next action. |
| `tool-error` | The first file edit of the run raises an exception. | The error goes back to the model, which recovers. The traceback is logged and the run completes. |
| `api-error` | The first model call fails with an overloaded error (529). | The harness retries the call itself, without using up an attempt. The retry is logged and the run completes. |
| `crash` | The process dies right after the implementation is handed in, before it's audited. | Resuming continues from the record. The hand-in is audited once, nothing is redone, and the run completes. From the CLI, finish it with `uv run --env-file .env main.py resume runs/<run_id>`. |

### Running the variants

From the root of a clone, after `uv sync`, with your key in `.env` (`ANTHROPIC_API_KEY=sk-ant-...`).

**As tests.** Each variant runs once, and its record is checked against the outcome it should have; a test fails if the run ends any other way:

```bash
uv run --env-file .env pytest tests/scenarios -v                        # every variant (about 8 runs)
uv run --env-file .env pytest tests/scenarios -v -k end-to-end          # one variant, by its name
uv run --env-file .env pytest tests/scenarios -v -k "retry or crash"    # a few
```

**To watch one.** The development CLI runs a variant with its progress on screen, and leaves its record in `runs/<run_id>/`:

```bash
uv run --env-file .env main.py run filter_orders <variant>    # e.g. dropped-requirement
uv run main.py show runs/<run_id>                             # the readable record
uv run main.py show runs/<run_id> --steps                     # every attempt, audit and retry
uv run main.py show runs/<run_id> --expert implementer        # one expert's log trail
uv run main.py show runs/<run_id> --trace F2                  # a finding's path into the code
```

**In a session.** The same chat `theseus` gives you, on the scenario's inputs instead of the current directory:

```bash
uv run --env-file .env main.py chat --scenario filter_orders
```

[AGENTS.md](AGENTS.md) has the full command list and the project's progress checklist.
