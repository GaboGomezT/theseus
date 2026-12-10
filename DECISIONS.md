# Decision Log

Every engineering decision for the Research Agent Teams harness, newest at the bottom. Each entry records the owner's choice and reasoning, so it can be defended in the interview and reused for the presentation's architecture slides.

**Rules**
- One entry per decision. IDs are never reused (`D-001`, `D-002`, …).
- If a decision changes, don't edit the old entry. Add a new one and set the old one's status to `Superseded by D-xxx`.
- Code that implements a decision can mention its ID in a comment where that helps (e.g. `# D-004: retry budget`).

## Template

```markdown
## D-xxx: <short title>
- **Date:** YYYY-MM-DD
- **Milestone:** Mx
- **Requirements:** A?, E?
- **Status:** Accepted | Superseded by D-xxx

**Question:** What had to be decided?

**Options considered:**
- A: … (pros / cons)
- B: … (pros / cons)

**Decision:** What was chosen.

**Rationale:** Why, in the owner's words.

**Consequences:** What this commits us to, what it rules out, known risks.

**Defense:** The short answer to the milestone's interview question.
```

---

<!-- Entries start here -->

## D-001: Own the control flow; libraries only for boilerplate
- **Date:** 2026-12-06
- **Milestone:** M0
- **Requirements:** A7, A8
- **Status:** Accepted

**Question:** Should orchestration (delegation, task tracking, auditing, re-running) run on an agent framework, or on code we write ourselves on top of the plain `anthropic` SDK?

**Options considered:**
- A: Own harness, plain `anthropic` SDK only for LLM calls (pros: matches A7 exactly, every state transition is ours and explainable, no framework behaviour to work around / cons: more code to write: task model, state machine, persistence, event stream)
- B: Agent framework (LangGraph, CrewAI, Agent SDKs) owns orchestration (pros: fast scaffolding, built-in graphs/checkpoints/tracing / cons: contradicts A7, the framework would own retries and state, and "the library did it" is a weak answer to the M0 question)
- C: Hybrid, own orchestrator plus helper libraries such as the SDK tool runner or Pydantic (pros: less boilerplate / cons: the line between our code and the library's has to stay explicit, and the tool runner would hide the loop we already wrote by hand)

**Decision:** A, plus non-orchestration helper libraries where they save boilerplate that doesn't matter. Start with Pydantic. No orchestration library: delegation, tracking, auditing and re-running are written by us. A web search tool is a candidate helper later (research isn't the part being evaluated); which one is still open.

**Rationale:** "It's one of the requirements, and I want to be able to understand how each of the mechanisms work and decide how they should be implemented. But I also think we should probably use tools that will save us boilerplate where it doesn't matter. So initially we should use Pydantic and maybe other tools later, but definitely not an orchestration tool, because we're going to write that ourselves. Maybe some sort of tool for web search, because that's not part of the requirement."

**Consequences:** We build and maintain the task model, state machine, persistence and streaming ourselves. Pydantic gets added as a dependency when the first schema needs it. The SDK's tool runner is out, so the hand-written tool loop stays. The choice of web search tool is deferred to M4 (research). Risk: more code to get right before the first demo, so M1 has to stay small.

**Defense:** "The orchestrator, delegation, task tracking, auditor and retry/invalidation logic are our own Python. The `anthropic` SDK only makes LLM calls, Pydantic only validates data shapes, and a search tool (if used) only fetches web results. No library decides what runs next."

## D-002: M1 demo task and failure scenarios
- **Date:** 2026-12-06
- **Milestone:** M1
- **Requirements:** A5, A7, E
- **Status:** Partially superseded by D-025 (run 2 stops early on a confirmed conflict; the retry limit is shown with corrupt-output)

**Question:** What small task does the M1 demo delegate, and how do we make sure attempt 1 is rejected (run 1) and that every attempt is rejected until the retry limit (run 2), reliably enough for a live demo?

**Options considered:**
- Task: T1, a small function checked by tests (deterministic pass/fail evidence); T2, a short document judged by an LLM (a subjective verdict that's harder to defend); T3, a file summary compared against the file
- Failure, run 1: F1, natural failure (unreliable, and it pushes toward prompt tuning, which the challenge says it won't reward); F2a, a fault hook that drops one specific requirement from attempt 1's brief (the feedback causes the fix); F2b, a fault hook that corrupts the expert's output before the audit (100% failure, but attempt 2 passes only because we stop corrupting, so it proves nothing about the feedback); F3, a requirement hidden in a file (unreliable)
- Failure, run 2: F2b on every attempt, or a task whose requirements contradict each other, so no feedback can fix it

**Decision:**
- Task: **T1**, a small function that the auditor checks by running tests.
- Run 1: **F2a**, a fault hook that drops one requirement from attempt 1's brief. The requirement is chosen so no one could guess it (e.g. "`d` means an 8-hour workday"), so without it the expert misses it essentially every time.
- Run 2: **an impossible task**, two contradictory requirements, so every attempt fails and the orchestrator stops at the retry limit.
- F2b (output corruption) is not used in M1. It's a candidate for M2 (partial writes, tampering).

**Rationale:** "We should write a small function as a task to test the loop, because the function is something the auditor can run, and it's very clear whether it'll pass or fail. A plus an impossible task: that way we cover realistic situations. We can observe the auditor giving enough feedback for a second successful attempt, and we can detect when the agent enters a state where there is no successful end, stop it, and get the user's input."

**Consequences:** We need a fault hook in the orchestrator that changes attempt 1's brief (the attempt record must show that the hook fired, so the demo is honest about it). We need a test-running auditor and a task definition with acceptance criteria. Run 2's stop has to say why it stopped and what happens next: a human has to resolve the contradiction, and that request goes through the orchestrator (M6). Still open: the size of the retry limit and who sets it; whether the M1 function is a slice of the final demo task.

**Defense:** "The injection is staged, the detection isn't: the auditor doesn't know about the fault and catches it from test evidence alone. In run 1, attempt 2 differs because of the auditor's feedback. In run 2, the retry limit ends a loop no feedback can fix, and the run stops with a reason and hands the decision to the user."

## D-003: Final demo task is an API over a mock database
- **Date:** 2026-12-07
- **Milestone:** M1 (affects M3–M5)
- **Requirements:** A1, E
- **Status:** Accepted

**Question:** Which medium-size task does the harness build in the final demo? The M1 task is a slice of it.

**Options considered:**
- Mock DB API, e.g. orders/customers with query endpoints (pros: easy for the auditor to test, and the M4 scenario (an unexpected field name) and the M5 scenario (date filtering dropped from the spec) fit it as written / cons: less flashy)
- MCP server for an Obsidian vault (pros: impressive / cons: needs a vault and the MCP protocol, harder to test live, and M4/M5 would need new scenarios)
- Our own idea

**Decision:** An API over a mock database. The M1 task is one query function of that API, with one requirement no one could guess (D-002).

**Rationale:** The M1 function "should be a slice of the final demo task. That way we can work towards the final demo." The owner agreed with the mock DB API over the alternatives.

**Consequences:** We need a mock dataset (it will later hide the M4 detail) and a test harness the auditor can run against the generated functions. Schema, storage format and API style are still open.

**Defense:** "We picked a task where correctness is testable, so the auditor's verdicts are evidence, not opinion, and every milestone builds toward the same final demo."

## D-004: Execution limits: attempts per task, turns and time per attempt
- **Date:** 2026-12-07
- **Milestone:** M1
- **Requirements:** A7
- **Status:** Accepted

**Question:** What bounds the work on a task, so an expert can never loop forever?

**Options considered:**
- Attempt limit, set as a global constant, per run, or per task with a default
- Attempt limit, applied as the same limit for each task (a) or as one budget shared by the whole run (b)
- Inner limit (tool-use loop inside one attempt): max turns, a wall-clock timeout, a token/cost budget, or a combination

**Decision:**
- **One global limit, the same for each task:** `MAX_ATTEMPTS = 3`. No per-task overrides, and no shared run-wide budget.
- **Inner limits per attempt:** **30 turns** (model calls) and **5 minutes** of wall-clock time.
- An attempt that hits an inner limit ends as failed with the reason `turn_limit` or `timeout`, counts against the 3 attempts, and skips the audit.

**Rationale:** "Maximum global attempts should be enough. I'm not sure why we would need maximum attempts per task. Wouldn't we just be better off improving how it deals with tasks so it shouldn't use too many attempts? If a task is using more than 5 or 10 attempts, it's not doing a good job." The concern is "it getting stuck in an infinite loop where it can't resolve something… so it doesn't spend too much time on a task." The inner limit covers the loop inside an attempt, which the attempt limit can't reach: "30 turns is enough for the inner limit, that and 5 minutes."

**Consequences:** The worst case per task is 3 attempts × (30 turns or 5 minutes), then the task stops with a reason and asks the user. A per-task override can be added later if a real case needs it (YAGNI for now). The attempt record must store which limit ended an attempt.

**Defense:** "Two nested bounds. Inside an attempt, 30 turns or 5 minutes. Across attempts, 3 per task. Each one ends with a recorded reason, so no task can loop forever, and a task that needs more is a signal to fix the brief or the expert, not to raise the limit."

## D-005: The run record is an append-only event log
- **Date:** 2026-12-08
- **Milestone:** M1 (foundation for M2 and M6)
- **Requirements:** A4, A7, E
- **Status:** Accepted

**Question:** What does the record of a run store, and how is it saved?

**Options considered:**
- (a) One JSON snapshot per run, rewritten on every change (pros: simplest, readable directly / cons: keeps only the latest state, and a crash mid-write can damage it)
- (b) An append-only event log per run (`runs/<run_id>/events.jsonl`), with state rebuilt by replaying it (pros: full history, nothing overwritten, a crash loses at most the last line, events double as the M6 stream and as M2's crash evidence / cons: more code up front, for writing events and replaying them)
- (c) SQLite (pros: queries and transactions / cons: not readable during a demo, schema design needed early)

**Decision:** (b). Each run writes an append-only `events.jsonl` covering runs, tasks, attempts, and the steps the experts execute within an attempt. Each step is its own event: every model turn, and every tool call with its name, input, result (truncated if large), error flag and duration, so you can see exactly what the expert did on each turn, not just how many turns it used. A replay function rebuilds the run → task → attempt state, and a small command prints it in readable form. Each attempt's replayed state includes at least: expert, full brief, injected faults, `ended_by` (`submitted` / `turn_limit` / `timeout` / `error`), turns used, elapsed time, output reference, and the audit (verdict, evidence, feedback). Each task has a final accept or stop reason. Record shapes are Pydantic models (D-001).

**Rationale:** "An append-only event log is exactly what describes this behavior: a log registering all of the executed runs, tasks, attempts, and steps executed by the agent and the expert agents. It's the cleanest and most traceable approach." On the record's fields: "Everything looks good. I can't think of anything that's missing right now, but that could change." On steps: "We should also include what tools were executed for each attempt… how each turn looks."

**Consequences:** Events are never edited or deleted. State is always derived from them, so a bug in replay shows up as wrong state, never as lost history. Recording steps inside attempts gives each expert its log trail (A4) from the start. The field list can grow as milestones need it. More code in M1 than a snapshot would need.

**Defense:** "Every decision the harness makes is an event that's never overwritten. The current state is a replay of that log, so 'why did this happen?' is always answerable from the record, even after a crash."

## D-006: M1 agents: orchestrator, implementer, auditor
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A3, A5
- **Status:** Superseded by D-007

**Question:** Which agents exist in M1?

**Options considered:**
- The minimum needed for the loop: orchestrator, one implementer, auditor
- The full expert set now

**Decision:** M1 has only the orchestrator, one implementer expert, and the auditor. The remaining experts (≥3 in total, A3) come in M3.

**Rationale:** The owner agreed that M1 only needs these three: M1 proves the delegate → audit → retry loop, which needs exactly one expert to delegate to and one auditor to judge it.

**Consequences:** The orchestrator must not assume a single expert. Delegation takes the expert role as a parameter, so M3 adds experts without rewriting the loop.

**Defense:** "M1 proves the loop with the smallest cast; the expert roster is a separate decision made in M3."

## D-007: A test-writer expert from M1; the implementer never writes the auditor's tests
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A3, A5, A7
- **Status:** Accepted

**Question:** Who writes the tests the auditor runs, given that every user task is different?

**Options considered:**
- (a) Hand-written for each demo task (pros: deterministic / cons: works only for tasks known in advance, so it doesn't generalize)
- (b) A test-writer expert generates them from the acceptance criteria, before implementation (pros: works for any task, and it's needed later anyway / cons: generated tests can be wrong or incomplete, which is M5's scenario)
- (c) The implementer writes its own tests (rejected: it would grade its own work and could weaken a test to pass)

**Decision:** (b), starting in M1. M1's agents are the orchestrator, a test-writer expert, an implementer expert, and the auditor (this supersedes D-006). The test writer works from the task's acceptance criteria, before implementation. Invariant: **the implementer never writes or edits the tests the auditor runs.**

**Rationale:** "We should go straight to B. We can create the test-writing expert starting now. We're going to do it anyways, and it doesn't cost that much to do it now."

**Consequences:** M1 now delegates two tasks with a dependency (write tests → implement), so task tracking has to handle ordering from the start. The test writer's own output needs auditing, otherwise a bad test could reject good code or pass bad code. How that audit works is still open. Generated tests make the demo less deterministic than hand-written ones. The test writer's handling of the contradictory criteria in run 2 is still open.

**Defense:** "Tests come from an expert who only sees the acceptance criteria and never the implementation, so the implementer can't shape the tests that judge it."

## D-008: M1 slice: `filter_orders` over a JSON mock DB
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A1, E
- **Status:** Accepted

**Question:** What exactly is the M1 slice of the mock DB API (D-003)?

**Decision (proposed by Claude, accepted by the owner):**
- Mock DB: `data/orders.json`, a list of orders with `id`, `customer_id`, `status`, `total_cents`, `created_at`.
- Function: `filter_orders(status: str) -> list[dict]`.
- Criteria: (1) returns the orders whose status matches; (2) status `"paid"` also matches the legacy code `"P"`; (3) an unknown status returns an empty list; (4) results are sorted by `id`, ascending.
- Run 1: criterion 2 is dropped from the first implementer brief (D-002).
- Run 2: criterion 3 is paired with a contradicting "an unknown status raises `ValueError`".

**Rationale:** "It's just a mock example, so no big engineering decisions there." Criterion 2 is a realistic legacy-data quirk that no model would assume.

**Consequences:** The M4 hidden field gets added to this dataset later.

**Defense:** "A small, realistic slice where one requirement can't be guessed, so attempt 2's fix can only have come from the auditor's feedback."

## D-009: How the test writer's output is checked
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5
- **Status:** Accepted

**Question:** Who checks the test writer, so that bad tests don't reject good code or accept bad code?

**Options considered:**
- (a) Structural rules: each test is tagged with the criterion it covers, every criterion has at least one test, and the tests import and run (deterministic, but it misses wrong assertions)
- (b) Red check: run the tests against an empty stub of the function, where every test must fail (deterministic, and it catches tests that prove nothing)
- (c) An LLM review of the tests against the criteria (catches wrong assertions, but it's a judgment call)

**Decision:** (a) + (b) in M1. (c) is deferred.

**Rationale:** "A and B in M1. They are deterministic and can help us weed out some useless tests and have a baseline that every criterion has one test."

**Consequences:** Tests must carry criterion IDs. The harness needs a stub of the target function. A test that asserts the wrong thing can still get through until (c) or M5's cross-phase audit exists.

**Defense:** "Before any implementation exists, every criterion has a test, and every test fails against an empty stub. A test that passes on nothing isn't evidence."

## D-010: The test writer is mechanical; contradictions surface downstream
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5, E
- **Status:** Accepted

**Question:** In run 2, the criteria contradict each other. Should the test writer flag that, or just write one test per criterion?

**Options considered:**
- (a) The test writer may report "contradictory criteria", and the orchestrator stops and asks the user (realistic, but run 2 would no longer show the retry limit being reached)
- (b) The test writer writes one test per criterion without judging the criteria, so the contradiction reaches implementation and the retry limit

**Decision:** (b). The test writer translates criteria into tests and doesn't judge them. Criterion 2 is dropped only from the implementer's brief; the test writer always sees the full criteria (confirms D-008).

**Rationale:** "The one who needs to spot the contradiction needs to be maybe a mix of the implementer and the auditor, but definitely not the test writer."

**Consequences:** Contradictions are detected by the implementer (it can't satisfy both criteria) and the auditor (the same criteria keep failing in alternation across attempts), and surface in the stop reason. Checking the criteria themselves before work starts is a possible future improvement.

**Defense:** "Each role has one job: the test writer turns criteria into executable checks. Judging whether the requirements make sense belongs to whoever has the evidence that they can't be met."

## D-011: Tests are hidden from the implementer; feedback reveals only the failing criterion
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5, A7, E
- **Status:** Accepted

**Question:** Can the implementer see and run the test writer's tests during its attempt? And how much does the auditor's feedback reveal?

**Options considered:**
- (i) The implementer sees and runs the tests (pros: realistic red-green testing, fewer attempts / cons: it fixes dropped criteria before the audit, which defeats the fault demo and M5, the auditor becomes a formality, and the implementer can overfit to the tested inputs)
- (ii) The tests are hidden, and only the auditor runs them (pros: an independent check, a working fault demo, no overfitting / cons: more attempts, and everything depends on specific feedback)
- (iii) The implementer sees only the tests for criteria in its brief (pros: clever / cons: couples tests to briefs, more code, harder to explain)
- Feedback contents: only the failing criterion, the criterion plus the assertion message, or the full test code

**Decision:** (ii). The implementer works only from its brief, and its tools are blocked from the test directory in code, the same way `.env` is blocked. It may write and run its own scratch checks, but only the auditor's hidden suite counts. The auditor's feedback for a retry contains **only the failing criteria** (ID and text): no test code, inputs or assertion messages.

**Rationale:** The owner chose (ii), and limited the feedback to the failing criterion.

**Consequences:** The implementer can't overfit to tests it can't see. The retry brief tells it *what* requirement it missed, not *how* that requirement is checked. The full evidence (failing tests, assertion messages) stays in the event log for people to inspect; only the feedback sent to the implementer is filtered. Criteria must be written clearly enough to act on alone.

**Defense:** "The implementer never sees the tests that judge it, like a holdout set. On a retry it learns which requirement it missed, not the test's answers."

## D-012: Orchestration decisions are deterministic code
- **Date:** 2026-12-08
- **Milestone:** M1 (M6 adds the conversational layer)
- **Requirements:** A2, A7
- **Status:** Accepted

**Question:** In M1, is the orchestrator plain code or an LLM that decides whether to accept, retry or stop?

**Options considered:**
- (a) Deterministic code decides, and an LLM-facing streaming agent wraps it in M6 (pros: predictable, testable, easy to defend / cons: less "agentic")
- (b) An LLM decides from the start, guarded by the code limits (pros: more agentic / cons: its decisions are harder to defend and reproduce)

**Decision:** (a). Delegation, ordering, and accept/retry/stop are plain Python. M6 wraps them in the streaming orchestrator agent that talks to the user, but the decisions stay in code.

**Rationale:** The owner chose (a).

**Consequences:** Every decision the orchestrator makes follows a written rule, and each rule can be cited in the event log. The M6 agent is an interface over this code, not a replacement for it.

**Defense:** "The model does the work; the harness decides what happens next, and those decisions follow rules we wrote and can point to."

## D-013: The M1 auditor is code; LLM checks come later
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5
- **Status:** Accepted

**Question:** Is the M1 auditor code or an LLM?

**Decision:** Code in M1: structural rules, the empty-stub check, and running the hidden suite (D-009, D-011). The auditor's LLM part (reviewing tests against criteria, then M5's cross-phase review) is deferred, and will be added later in the implementation.

**Rationale:** "Agree, it is deferred but we will add it in the implementation."

**Consequences:** The auditor module must leave room for LLM-based checks beside the deterministic ones, with both kinds producing the same verdict/evidence/feedback shape.

**Defense:** "Checks that can be deterministic are; the LLM is reserved for the judgments only it can make."

## D-014: Experts are confined to a per-run workspace; no interactive approvals
- **Date:** 2026-12-08
- **Milestone:** M1 (first step toward M6/M7)
- **Requirements:** A6, A10, E
- **Status:** Accepted

**Question:** What can the experts' tools touch, and what happens to `run_command`'s `input()` approval when an expert runs on its own?

**Options considered:**
- Paths: (a) confine to `runs/<run_id>/workspace/`, or (b) the whole project minus blocked paths
- Commands: (i) no shell, (ii) the implementer may run only its own Python files in the workspace, without approval, or (iii) keep `input()` until M6

**Decision:** (a) + (ii). Every tool path is resolved through `realpath` and must stay inside the run's workspace. The hidden tests and `.env*` are blocked in code. The implementer can run Python files inside its workspace without asking. No tool calls `input()`.

**Rationale:** The owner agreed with (a) + (ii).

**Consequences:** `main.py`'s tools become parameterized by workspace and blocked paths. The test writer gets no command tool (the harness runs the empty-stub check itself). The interactive y/N approval disappears; approvals return in M6 through the orchestrator stream. This is not real isolation (no VM or container); that's M7.

**Defense:** "Experts can only touch their run's workspace, enforced in code with resolved paths, and nothing blocks waiting on a human mid-attempt."

## D-015: M1 code layout
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A8
- **Status:** Partially superseded by D-018 (`demo_scenarios/` moved to `tests/scenarios/`)

**Question:** How is the code organized, and where do demo inputs live?

**Decision:**
```
harness/
  events.py        # Pydantic event models, append-only EventLog, replay → run state   (D-005)
  tools.py         # main.py's tools, bound to a workspace + blocked paths            (D-014)
  agent_loop.py    # one expert attempt: model ↔ tools, 30 turns / 5 min, step events (D-004)
  experts.py       # expert definitions: role, system prompt, allowed tools          (D-007)
  auditor.py       # structural + empty-stub checks, runs the hidden suite            (D-009, D-011, D-013)
  orchestrator.py  # tasks, ordering, attempt loop, accept/retry/stop, faults         (D-002, D-012)
demo_scenarios/
  filter_orders/
    scenario.py    # criteria C1–C4, the run 1 fault, the run 2 contradiction          (D-008)
    orders.json    # mock DB
runs/<run_id>/     # gitignored: events.jsonl, workspace/, tests/
main.py            # CLI: start a run, print a run's record
```

**Rationale:** The owner questioned a `tasks/` directory: "Isn't that in runtime?" In the real system, tasks are created at runtime (from M3, by the Planning and PRD experts). Hand-written criteria and the mock DB are demo inputs, not harness code, so they live in `demo_scenarios/`, a name chosen by the owner to make that explicit.

**Consequences:** `harness/` contains no scenario-specific code. Each demo scenario bundles its inputs and fault settings, and M5's scenario becomes a sibling folder. From M3, a scenario becomes "a prompt plus input files plus faults".

**Defense:** "The harness doesn't know about any particular task; tasks arrive at runtime, and the demo scenarios are just scripted inputs."

## D-016: One folder per expert; access follows each role's job
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5, A10, E
- **Status:** Accepted

**Question:** How are the test writer and the implementer kept apart on disk (D-011, D-014), and what can the auditor access?

**Options considered:**
- (a) A separate root folder per expert (`runs/<id>/tests/`, `runs/<id>/workspace/`), with input files copied into each, and each expert's tools bound to its own root (pros: isolation built into the structure, easy to explain / cons: input files are duplicated)
- (b) One shared workspace with `tests/` on a blocklist for the implementer (pros: closer to D-014's wording / cons: isolation depends on the blocklist being right)

**Decision:** (a). Each LLM expert's file tools are confined to its own root, so the implementer can't reach the tests because they're outside its world. The rule behind it is least privilege: each agent gets exactly the access its job needs. Harness code (the orchestrator, the deterministic auditor checks) is trusted and reads or writes whatever its job needs. When the auditor gets its LLM part (D-013), it gets read access to both experts' folders and write access to neither.

**Rationale:** "I still think we need one folder per expert, with the auditor working as described." The owner checked that the auditor needing both folders doesn't break the pattern: the pattern is access per role, not one folder per agent.

**Consequences:** Input files (e.g. `orders.json`) are copied into each expert's root when its task starts. Known gap: `run_python` executes real Python, which can open files outside the root. Path checks only cover the file tools. Accepted for M1, because every `run_python` call is logged; real isolation is M7.

**Defense:** "Each expert has its own sandbox folder, enforced in code. The implementer never sees the tests because they don't exist in its world, and the auditor can read both but edit neither."

## D-017: Experts finish by calling `submit`; tool use can be forced per expert
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A7, A4
- **Status:** Partially superseded by D-021 (forced tool use isn't available on the chosen model)

**Question:** How does an expert signal it has finished an attempt, and what if it stops without doing so?

**Options considered:**
- (a) It stops calling tools (as in the original `main.py`) (pros: nothing to add / cons: "done", "gave up" and "has a question" all look the same, and nothing structured is handed in)
- (b) An explicit `submit` tool with a fixed shape per expert. If the model stops without submitting: (i) nudge it (costs a turn), (ii) fail the attempt (`no_submission`), or (iii) force a tool call on every turn (`tool_choice: "any"`) so plain-text stops can't happen

**Decision:** (b) + (iii). An attempt is `submitted` only when the expert calls `submit`, and the submission's input is the structured hand-in (for the test writer: its files and each test's criterion, feeding `tests_written` and D-009). Forcing tool use is a **per-expert setting**: on for the test writer and the implementer. Future experts whose job is text (planning, research, writing) may run without it, and how they finish is decided when they're designed (M3).

**Rationale:** "I like the third option… at least for the implementer, I think it would work, but maybe for more of a planning, research, redaction agent, we would want purely text responses with no tools. So yes to this, but only to select agents."

**Consequences:** With forced tool use, a model that wants to give up or object has to say so through `submit`, so its explanation lands in the record (useful for run 2's stop reason). The auditor must verify the submission's claims (e.g. that the listed tests exist), not trust them.

**Future note (owner):** Some experts (e.g. a researcher or PRD writer) will need a back-and-forth with the user. That needs another attempt state besides `submit`: the expert **asks for input**, the question goes up to the orchestrator, the orchestrator (the only direct contact with the user) asks the user, and the answer goes back down to the expert that asked. Not needed for the implementer, which works from a concrete plan. Belongs with M3/M6.

**Defense:** "Done is an explicit act with a structured hand-in, and for task experts the model can't drift into plain-text replies, so every attempt ends in a recorded state."

## D-018: Scenarios are behaviour tests; unit tests for every significant change
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A7, A8, A9
- **Status:** Accepted

**Question:** The demo scenario looks like a test. Should it be one, and how are the harness's own parts tested?

**Options considered:**
- Keep `demo_scenarios/` as demo input only
- Treat scenarios as behaviour tests of the harness (input + action + expected outcome), and add unit tests with a fake model for the harness's parts

**Decision:**
- `demo_scenarios/` moves to `tests/scenarios/`. Each variant gets an `expected` outcome that checks the harness's **decisions** (which criterion was rejected, how tasks and the run ended), never the model's wording. The same scenario drives the live demo.
- Two kinds of tests: **unit tests** (`tests/unit/`, fake model, fast, free, run by default with `uv run pytest`) and **scenario tests** (`tests/scenarios/`, real model, slow, run on purpose).
- pytest is a dev dependency.
- **From now on, every significant code change adds, edits or removes unit tests.** The throwaway checks from chunks 1–7 are now unit tests.

**Rationale:** "It looks a lot like some sort of test. Maybe we can rename it and start considering that we're testing the agent behavior." On unit tests: "Now, and from now on for every significant code change add/edit/remove unit tests."

**Consequences:** Scenario checks have to tolerate model variation (e.g. "accepted within the limit", not "accepted on attempt 2"). Running scenario tests costs API calls. The runner that executes a scenario and compares it with `expected` arrives with the orchestrator (chunk 11/12).

**Defense:** "The demo you're watching is also our test suite: the scenario states what the harness must decide, and the harness's parts are unit-tested with a fake model, so they're checked on every change for free."

## D-019: The auditor runs tests with pytest; each test name carries its criterion ID
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5, A7
- **Status:** Accepted

**Question:** What runs the test writer's tests, and how does the auditor know which criterion each test covers (D-009, D-011)?

**Options considered:**
- Runner: pytest (standard, precise failure reports; becomes a runtime dependency) or our own mini-runner (no dependency, but a worse pytest, and not what's evaluated)
- Tagging: (a) the criterion ID in the test name, e.g. `test_C2_paid_includes_legacy_P`; (b) a pytest marker `@pytest.mark.criterion("C2")`; (c) the test writer's claim in `submit`, which would need verifying against the file

**Decision:** pytest + (a). The `tests_written` event is built from the tests pytest actually collects, never from the model's claims. The test writer's `submit` only lists its files. A test whose name has no valid criterion ID is a structural failure.

**Rationale:** The owner chose pytest + (a).

**Consequences:** pytest moves from a dev dependency to a runtime dependency. The test writer's prompt must require the naming pattern. Coverage can only be counted from tests that exist and are collected.

**Defense:** "The link from test to criterion lives in the test itself, and the auditor only counts tests pytest really finds, so the coverage check can't be fooled by what the model says it wrote."

## D-020: An expert's folder is kept between its attempts
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A7, E
- **Status:** Accepted

**Question:** Does a retry start from the previous attempt's files, or from an empty folder?

**Options considered:**
- Keep the folder (pros: the retry is a fix, which is realistic and cheap, and matches "feedback leads to the fix" (D-002) / cons: a messy earlier attempt carries over)
- A fresh folder per attempt (pros: independent, clean attempts / cons: every retry rewrites from scratch, which is slower and risks new mistakes)

**Decision:** Keep the folder. The retry brief tells the expert its previous work is still there.

**Rationale:** The owner agreed with keeping the workspace between attempts.

**Consequences:** The event log is what keeps each attempt's history (every edit is a logged step). The files on disk show only the latest state. The auditor judges a copy of the files taken at submission (chunk 10), so later attempts can't change what an earlier audit saw.

**Defense:** "A retry is a fix of the previous attempt, guided by the audit's feedback, the way a developer handles a failed review."

## D-021: No forced tool use on this model: nudge plain-text replies, strict `submit`
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A4, A7
- **Status:** Accepted

**Question:** The first real API call showed that `claude-sonnet-5-5` rejects forced tool use (`tool_choice` `any`/`tool` returns a 400), so D-017's option (iii) is impossible. What happens when the model replies without calling a tool?

**Options considered:**
- (i) Nudge: reply "you haven't called submit; continue or submit" (enforced in code, bounded by the 30-turn limit, logged)
- (ii) Fail the attempt as `no_submission` (strict, but costs an attempt for a narrated "I'm done")
- (iii') Switch to an older model that supports forced tool use (rejected: the model choice is the owner's, and deliberate)

**Decision:** (i), with `tool_choice: "auto"`, the prompt telling the expert to finish by calling `submit`, and `submit` marked `strict: true` so a submission always matches its schema. Every nudge is logged as a `nudge_sent` step event. The per-expert `force_tool_use` setting is removed. The rest of D-017 stands: `submit` ends an attempt, and the future "ask for input" state.

**Rationale:** The owner went with the recommendation, which is also the pattern the API reference recommends for this model.

**Consequences:** A plain-text reply can no longer be ruled out, but it's always caught, bounded by the turn limit, and visible in the record. Text-only experts (M3) will need their own finishing rule.

**Defense:** "The model can't be forced to submit, so the harness catches every reply without a tool call and sends it back, at most 30 turns, all logged, and the hand-in is schema-checked by the API."

## D-022: How a test suite is audited: a raising stub, a fresh copy, rules TS1–TS4
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5, A7
- **Status:** Accepted

**Question:** How exactly does the auditor check a test writer's suite (D-009)? The real smoke test showed that the stub's behaviour matters: a stub returning `[]` makes the "unknown status returns an empty list" tests pass.

**Options considered:**
- Stub: (a) raise `NotImplementedError`, (b) return `None`, (c) return `[]`
- Where: in the test writer's folder, or in a fresh copy per audit
- Feedback: filtered to criteria (as for the implementer, D-011), or full detail

**Decision:**
- The stub raises `NotImplementedError`. It's generated from the function name alone: `def <function>(*args, **kwargs): raise NotImplementedError`.
- Each audit runs in a fresh copy, `runs/<id>/audit/<task>-attempt-<n>/` (submitted test files + input files + stub), and pytest runs in a separate process with the same minimal environment as `run_python`. Results are read from pytest's JUnit XML report.
- Named validation rules:
  - **TS1:** the submitted files exist, are named `test_*.py`, and load
  - **TS2:** every test name is `test_<criterion id>_…` with an ID from the task's criteria
  - **TS3:** every criterion has at least one test
  - **TS4:** every test fails against the stub
- On rejection, the test writer gets full detail (the rules, tests and criteria involved). D-011's filtering only protects the implementer from seeing tests.

**Rationale:** The owner agreed with the recommendation.

**Consequences:** Audits are reproducible and stay on disk as judged. Test code is executed (it's real Python), so it runs in a subprocess without secrets. Real isolation is M7. The `tests_written` event is built from the tests pytest actually collected.

**Defense:** "A suite is accepted only if every criterion has a correctly tagged test and every test fails against a function that does nothing, so each test proves something before any implementation exists."

## D-023: The orchestrator's accept / retry / stop rules
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A7, E
- **Status:** Accepted

**Question:** What exactly does the orchestrator do after each attempt (D-012)? Four parts: does a dropped criterion come back on retries; how each attempt ending is handled; what a stop says; what happens to tasks that depend on a stopped task.

**Options considered:**
- Dropped criterion on retries: (a) the full criteria come back with the feedback (attempt 2 might succeed because C2 is back in the list, not because of the feedback), or (b) it stays dropped on every brief and only the audit feedback carries it
- Contradiction detection in M1: automatic (e.g. criteria failing in alternation), or left to the record and to the auditor's deferred LLM part (D-013)
- Dependent tasks: don't start them, or run them without an audit

**Decision:**
1. **(b):** a `drop-criterion` fault removes the criterion from **every** implementer brief, logged as `fault_injected` on each attempt. The only way it can reach the implementer is the audit feedback, so success after a rejection proves the feedback caused it.
2. **Endings:** audit accept → task accepted. Audit reject → retry with the audit's feedback. `turn_limit`, `timeout` or `error` → retry with a note saying how the previous attempt ended (all count against the 3, with no audit, D-004). Deciding which errors shouldn't use up an attempt is M2's job. After 3 attempts without acceptance, the task is stopped.
3. **A stop records** its reason (`3/3 attempts rejected`, the failing criteria per attempt, the implementer's last `summary`) and a `next_action` asking the user to review the criteria involved. No automatic contradiction detection in M1.
4. **A task whose dependency stopped never starts**, and the run ends `stopped` saying which task stopped and which didn't start.

**Rationale:** The owner agreed with the recommendations.

**Consequences:** Run 1's success can only come from feedback. Run 2's stop is explained by the record (the per-attempt failing criteria and the implementer's own explanation), and a person sees the pattern. Detecting it automatically comes with the LLM auditor.

**Defense:** "Accept, retry and stop are written rules over recorded events: an audit verdict or an attempt ending decides the next step, three attempts is the ceiling, and a stop always says why and what the user should do next."

## D-024: A test may depend only on its own criterion (prompt rule now, audit rule with the LLM auditor)
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5, E
- **Status:** Accepted

**Question:** In the first real run 1, the test writer wrote `test_C4_paid_sorted_by_id_ascending`. It checks sorting (C4) using `"paid"`, so it also depends on C2. When the implementation missed C2, the audit also reported C4 as failed, so **the feedback blamed a criterion that was actually met**. How should this be handled?

**Options considered:**
- (a) Loosen the scenario expectation to "attempt 1 failed on at least C2"
- (b) Address the cause: a test-writer rule plus an audit check
- (c) Keep it as a documented limitation

**Decision:** (b), in two parts:
- The test writer's prompt now requires that **each test depend only on its own criterion** (inputs that no other criterion affects).
- The auditor gets a matching rule **when it gets its LLM part** (D-013). It can't be checked deterministically. A TODO in `audit_test_suite` marks where it goes.

**Rationale:** "The test writer only writes tests for a single criterion and doesn't mix multiple in it, and this rule should also be in the audit check… we would need the LLM auditor. Only add the rule in the test writer and add a note for this rule in the auditor, so when we add an LLM to it, we verify this rule as well."

**Consequences:** Until the LLM auditor exists, the rule is a request to the model, not a verified guarantee, so coupled tests can still slip through and mislead the feedback. The scenario expectation stays strict (`["C2"]`), so it will flag it if it happens again.

**Defense:** "Feedback is only as precise as the tests behind it. We found a coupled test in a real run, fixed the cause at the source, and the verification of that rule is planned for the LLM auditor."

## D-025: Stop early on a confirmed conflict; show the retry limit with a corrupt-output fault
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5, A7, E
- **Status:** Partially superseded by D-026 and D-027 (a conflict claim no longer stops a task early)

**Question:** In the first real run 2, the implementer said on attempt 1 that C3 and C5 contradict, but the orchestrator only looks at audit verdicts, so it spent two more attempts on resubmissions that couldn't change anything. And the stop's `next_action` named only C5, the criterion that failed. What should change, and how is the retry limit still demonstrated?

**Options considered:**
- (A) Add the expert's note to `next_action` (about 5 lines)
- (B) A structured `conflicting_criteria` field in the implementer's `submit`, and an early stop when the audit confirms it (about 30–40 lines)
- To keep a retry-limit demo once (B) stops the impossible variant early: (i) a tiny time budget, so every attempt times out (no audit); (ii) a corrupt-output fault on every attempt (rejected by real audits, but staged); (iii) a subtler impossible task (unreliable: the model usually notices)

**Decision:** (A) + (B) + (ii).
- (A): a stop's `next_action` ends with the expert's last note.
- (B): the implementer's strict `submit` has `conflicting_criteria`. After a rejection, the task stops at once **only if every failing criterion is one the expert declared**, so a bare claim can't skip work, and unknown IDs are ignored. The stop names the declared criteria and asks the user to decide which applies.
- (ii): a `corrupt-output` fault replaces the module in each **audit copy** with one that returns `[]` (logged as `fault_injected` on each attempt). The expert's own folder is never touched.
- Scenario variants: `retry` (unchanged), `impossible` (expected: stopped after 1 attempt, `next_action` names C3 and C5), and a new `corrupted` (expected: stopped after 3 rejected attempts).

**Rationale:** "I would say both [A and B]… but I think we still need an impossible task." For the limit demo, the owner chose (ii).

**Consequences:** An expert's report that it's blocked is now acted on, but only with the audit's agreement. This is the first concrete form of the D-017 note on experts asking for user input. The retry limit is demonstrated by a staged fault, which must be presented as such. F2b (rejected for run 1 in D-002) is now used where it fits.

**Defense:** "The harness listens to an expert that says it's blocked, but only believes it when the audit's evidence agrees. A conflict stops the task in one attempt and names both criteria. The retry limit is what ends a loop nobody can fix, which we show by breaking every submission on purpose."

## D-026: A conflict must be proven by the audits across attempts, not confirmed by one
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5, A7, E
- **Status:** Superseded by D-027

**Question:** An evaluator showed that D-025's rule stops a solvable task. The implementer omitted `P`, claimed C1 and C2 conflict, the audit failed only C2, and because C2 was in the claim (`failed ⊆ declared`), the task stopped on attempt 1. What should count as evidence of a conflict?

**Options considered:**
- Keep `failed ⊆ declared` (wrong: one criterion failing while another passes is also exactly what a bug looks like)
- Never stop early on a claim; always run to the limit (safe, but wastes attempts on real conflicts)
- Require proof across attempts: each declared criterion met in one attempt and failed in another, never all met together
- Let the LLM auditor judge whether criteria contradict as written (could stop legitimately on attempt 1; belongs with D-013)

**Decision:** Proof across attempts. After a rejection, the task stops early only if (1) the latest failures are all declared criteria, (2) every declared criterion has passed in some audited attempt and failed in another, and (3) no audited attempt met all of them. The stop reason quotes the evidence ("attempt 1 met C3 but not C5; attempt 2 met C5 but not C3"). An unproven claim doesn't stop anything: the retry gets the normal audit feedback, and the claim stays on record (the `submit` call, and the attempt's line in any later stop reason, marked "not confirmed by the audits"). The implementer's prompt explains how a conflict gets proven: on a retry, meet the criterion the feedback names even if that breaks the other one, because resubmitting unchanged code proves nothing. This saves an attempt when a conflict is real.

**Rationale:** "I think here we need to find a better way to confirm whether there are conflicting criteria." On the prompt: "We should add this into the implementer's prompt just so we can save a step when we can."

**Consequences:** A solvable task can no longer be stopped by a wrong claim. A real conflict stops on attempt 2 at the earliest, or at the limit if the expert never tries the other side. The `impossible` variant now expects 2 attempts. A conflict on attempt 1 can only be judged by the LLM auditor later.

**Defense:** "One audit can't tell a bug from a conflict, since both look like one criterion passing and one failing. Only a conflict makes the failure move when you fix it, so we stop early only when the audits show that, and we say so with the attempts as evidence."

## D-027: A conflict claim never stops a task; retries are told what to keep and what they broke
- **Date:** 2026-12-08
- **Milestone:** M1
- **Requirements:** A5, A7, E
- **Status:** Accepted

**Question:** An evaluator showed that D-026's proof stops a solvable task too. Attempt 1 missed `P` (failed C2), attempt 2 fixed `paid` but broke `shipped` (failed C1), the expert claimed a C1/C2 conflict both times, and the failures "alternated", so the task stopped at 2/3, while a correct third version would have passed. What, if anything, can justify stopping early on a conflict?

**Options considered:**
- Keep D-026's alternation proof (wrong: a regression while fixing makes failures move exactly like a conflict does, so pass/fail results across attempts can't tell them apart)
- Prove the conflict from the tests: show that the two criteria's tests use the same input and require incompatible outcomes (not possible with the current auditor: its evidence is test names, pass/fail and free-text assertion messages, with nothing structured about inputs or required outcomes)
- No early stop on conflict claims; record and flag them, and stop only at the attempt limit

**Decision:**
1. A conflict claim never ends a task; only the attempt limit does. The claim stays on record (the `submit` call, and the attempt's line in the stop reason). If failures alternated between the claimed criteria, it's flagged as "consistent with a conflict but not proof", otherwise as "not shown by the audits". A stop after a claim has a `next_action` naming the suspected conflict for the user to decide.
2. An implementer retry's feedback adds what to keep and what was broken, in criteria only (D-011): "Keep passing: …" and "Regressed: C1 passed in attempt 1 but fails now…", computed from the audits already in the log.
3. The implementer's prompt no longer tells it to meet the named criterion "even if that breaks the other one" (D-026's step-saving advice, which manufactured alternation). It now says: fix the failing criteria without breaking the passing ones, and declare a conflict if it still believes in one.

**Rationale:** The owner accepted all three. The finding showed that D-026's defence ("only a conflict makes the failure move") was false.

**Consequences:** No pattern in test results can stop a solvable task early. Real conflicts (C3/C5) run to the limit, which costs up to 3 attempts. The `impossible` variant expects 3 attempts and a `next_action` naming C3 and C5. Stopping early on a conflict waits for evidence that can show one: the LLM auditor judging the criteria as written (D-013), or asking the user mid-task (D-017 note, M6).

**Defense:** "A conflict is a property of the requirements, not of an expert's attempts. Test results can't separate a contradiction from a regression, so the harness never stops on that basis. It tells the expert what to keep and what it broke, and gives the decision to the user when the attempts run out."

## D-028: Failure policy: who handles each kind of failure
- **Date:** 2026-12-08
- **Milestone:** M2
- **Requirements:** A4, A7
- **Status:** Accepted

**Question:** Which failures go back to the model, which are retried by code, and which stop the run? In M1, every failure other than a tool error ended the attempt as `error` and used up one of the task's attempts. That included API outages, a refused request, and bugs in our own code. The SDK's own retries weren't logged.

**Options considered:**
- (a) Keep M1's behaviour: the SDK retries quietly, and any failure ends the attempt as `error` and counts toward the limit (pros: no new code / cons: the retries are invisible and aren't our code (A7), an outage or a bad API key uses up every attempt, and our bugs are blamed on the expert)
- (b) Sort failures by who can fix them: the model fixes tool errors, our code retries brief API problems, and the run stops on anything only a person can fix

**Decision:** (b):
- **The model handles tool errors**, as in M1, as an `is_error` tool result. The `tool_call` event now also records the traceback.
- **Code retries brief API problems** (429, 408, 409, 5xx including 529, network errors).
  - The SDK's retries are off (`max_retries=0`), and the retry loop is ours.
  - There are up to 4 retries, waiting 2, 4, 8 and 16 s. Each one is logged as an `api_retry` event.
  - Retries don't count as turns, and they stay within the attempt's 5-minute budget. A wait that would go past the budget ends the attempt as `timeout`.
- **The run stops** in three cases. None of them is charged to the expert as an attempt:
  - Retries run out: the run ends `interrupted` and can be resumed (D-029).
  - The API refuses the request (other 4xx, such as 401 or 400): the run ends `stopped` with the next action "check the API key or the request".
  - A bug in our code: the traceback is logged in a `harness_error` event, and the run ends `stopped` with the next action "fix the bug shown in the traceback".
- An attempt can no longer end as `error`.

**Rationale:** The owner accepted the recommendation.

**Consequences:** The `attempt_ended` values are now `submitted`, `turn_limit`, `timeout`, `api_unavailable` and `api_rejected`. `run_ended` gains the status `interrupted` and a `next_action`. Run logs written by M1 that contain `ended_by: "error"` can't be read any more.

**Defense:** "The model gets what it can fix: tool errors, with the message. Code retries what time fixes, the API being busy, and logs every retry. The run stops on what only a person can fix: an outage that outlasts the retries, a refused request, or a bug in the harness. None of those is charged to the expert as a failed attempt."

## D-029: A run that died is resumed from the last thing saved in its log
- **Date:** 2026-12-08
- **Milestone:** M2
- **Requirements:** A4, A7
- **Status:** Accepted

**Question:** What does the harness believe about a task that died mid-attempt, and how does a run continue?

**Options considered:**
- (1) No resume: `show` marks the run `interrupted`, with the next action "re-run" (pros: least code / cons: all the work done so far is thrown away)
- (2) `resume` logs the dead attempt as interrupted, counts it, and starts a new attempt from the folder as it is (D-020) (pros: simple / cons: wastes an attempt even when the work had already been handed in)
- (3) `resume` picks up from the last thing saved in the log: before `submit`, it works like (2); after `submit` but before the audit, it audits the submission from the log, and no expert attempt is spent

**Decision:** (3), as a new `main.py resume runs/<id>` command.
- An interrupted attempt counts toward the limit, so repeated crashes can't loop forever.
- Tool calls in the log are never run again, so an edit is applied only once.
- A task is accepted only after an `audit_completed` with the verdict `accept`.
- The audit is safe to run twice because it always works in a fresh copy.

**Rationale:** The owner accepted the recommendation.

**Consequences:** `resume` has to tell each crash point apart from the log alone. A half-written last line in the log (possible only with a machine crash or a full disk) was considered and left out on purpose: the owner judged it not relevant.

**Defense:** "The log is what the harness believes. Work in the log is never redone by replaying it. An attempt that died before handing in is counted and replaced. One that died after handing in just gets its audit, and nothing is accepted without one."

## D-030: M2 failures are staged with three faults
- **Date:** 2026-12-08
- **Milestone:** M2
- **Requirements:** A4, E
- **Status:** Accepted

**Question:** How are tool exceptions, API failures and crashes shown on demand?

**Decision:** Three new faults, each recorded with `fault_injected` (D-002) and each a `filter_orders` variant with an expected outcome:
- `tool-exception:edit_file`: the first `edit_file` call raises an error.
- `api-error:529`: one model call fails as "overloaded". The unit tests use the fake client; real runs use a wrapper around the client.
- `crash-after-submit:T2`: the process exits hard (`os._exit`) right after the implementer's `submit` is logged. `resume` then finishes the run.

**Rationale:** The owner accepted the recommendation.

**Consequences:** The fault hooks sit next to the code they break and are recorded in the log, as with D-023 and D-025.

**Defense:** "Every failure in the demo is staged, recorded as a fault in the run's own log, and checked against an expected outcome. None of it depends on luck."

## D-031: The per-expert log trail is a view of the event log
- **Date:** 2026-12-08
- **Milestone:** M2
- **Requirements:** A4
- **Status:** Accepted

**Question:** Where does each expert's log trail live?

**Options considered:**
- (a) A view built from `events.jsonl`: `show --expert <role>` (pros: one source of truth, and every line is already labelled with its run, task and attempt / cons: can't be followed with `tail -f` while running)
- (b) A separate log file for each expert, also written as the run happens (pros: easy to `tail -f` / cons: copies data the event log already has, and M6's streaming covers watching runs live)

**Decision:** (a).

**Rationale:** The owner accepted the recommendation.

**Consequences:** No second log to keep in step. Watching a run live waits for M6.

**Defense:** "Each expert's trail is the event log filtered by expert. Every step, error and traceback carries its run, task and attempt, so there's nothing to reconcile."

## D-032: API failures are logged with their traceback
- **Date:** 2026-12-08
- **Milestone:** M2
- **Requirements:** A4
- **Status:** Accepted

**Question:** The M2 checklist asks for an injected tool exception and a simulated API failure each to be "logged with a traceback". After D-028, the tool error had a full traceback, but `api_retry` logged only the one-line error. Should API failures carry a traceback too?

**Options considered:**
- (a) Add a `traceback` field to `api_retry`, and to `attempt_ended` when an API failure ends the attempt (pros: meets the item literally, a few lines / cons: the traceback mostly shows SDK internals)
- (b) Keep the one-line error, arguing it carries all the useful information (pros: shorter log / cons: doesn't meet the item as written)

**Decision:** (a).

**Rationale:** The owner chose (a).

**Consequences:** `show --steps` prints the traceback under each API retry, and under an attempt that an API failure ended. The one-line `error` stays as the short form used in reasons.

**Defense:** "Every failure the harness handles, from a tool or from the API, is in the log with its traceback, next to the run, task and attempt it happened in."

## D-033: Which ended runs `resume` can continue
- **Date:** 2026-12-08
- **Milestone:** M2
- **Requirements:** A4, A7
- **Status:** Accepted

**Question:** D-029's `resume` continues a run that died. Which runs that *ended* can it continue as well?

**Options considered:**
- (a) Every run that ended for a reason outside the expert's work: `interrupted` by an API outage, or `stopped` by a refused API request or a harness bug, once the cause is fixed. A run stopped because a task hit its attempt limit can't be resumed, because its next action ("change the criteria") means a new run (pros: same mechanism as a crash, little extra code / cons: `resume` has to tell the reasons for a stop apart)
- (b) Only runs that died, and runs that ended `interrupted` (pros: narrower / cons: a fixed API key or a fixed bug means starting over)

**Decision:** (a). `resume` refuses a completed run, and a run with a task stopped at its attempt limit, and says why.

**Rationale:** The owner chose (a).

**Consequences:** A `run_resumed` event marks each resume and records what it found; replay sets the run back to `running`. After a harness bug in the auditor is fixed, a resume audits the attempt that was already handed in, without calling the model again.

**Defense:** "Anything that isn't the expert's fault can be resumed once the cause is fixed. A task that ran out of attempts can't, because only a person changing the criteria can fix it, and that's a new run."

## D-034: Attempts not charged to the expert keep their number but don't count toward the limit
- **Date:** 2026-12-08
- **Milestone:** M2
- **Requirements:** A7
- **Status:** Accepted

**Question:** D-028 says an attempt cut short by the API or by a harness bug isn't charged to the expert. How does that show in attempt numbers and in the limit?

**Options considered:**
- (a) Attempt numbers keep counting up, and the limit counts only charged attempts (pros: every attempt has its own number in the log / cons: an attempt number can be higher than the limit)
- (b) The uncharged attempt's number is used again (pros: tidier numbers / cons: two `attempt 1` entries in the log, which replay rejects)

**Decision:** (a). Attempts that ended `api_unavailable`, `api_rejected` or `harness_error` are not counted. An attempt that died in a crash (`interrupted`) *is* counted (D-029). The next brief after an uncharged attempt repeats the feedback that attempt had, plus a note that it was cut short through no fault of the expert's. Reasons name both counts when they differ, e.g. "accepted on attempt 2 (1/3 counted)".

**Rationale:** The owner chose (a).

**Consequences:** The orchestrator works out the attempt count, the feedback and the stop reason from the log, not from local variables. A fresh run and a resumed run therefore follow the same code.

**Defense:** "The limit measures the expert's tries. An outage or our own bug doesn't use one up, but it still gets its own numbered attempt in the record."

## D-035: Edits are logged before they're written; resume makes the file match the log
- **Date:** 2026-12-09
- **Milestone:** M2
- **Requirements:** A4, A7
- **Status:** Accepted

**Question:** An evaluator found a gap in D-029. If the process dies *after* `edit_file` writes a file but *before* the `tool_call` is logged, the log doesn't know the edit happened. `resume` starts a new attempt, whose fresh conversation repeats the edit, and the comment ends up in the file twice. Not re-running logged tool calls doesn't cover this, because the call was never logged. What should resume do?

**Options considered:**
- (a) Log the intent before each write (the file's content before, and a hash of the content after). On resume, compare the file with the intent. If it's unchanged, continue. If the write happened, put the file back to its logged "before" content, then continue. If it matches neither, stop and name the file to inspect (pros: recovers automatically, and the edit lands once whatever the new attempt does / cons: the log holds a copy of each edited file)
- (b) Same intent and check, but stop whenever the write happened (pros: smallest / cons: strands the run, and continuing needs a separate way to accept the file)
- (c) Log the full tool requests, rebuild the conversation on resume, and give the model the result it missed (pros: the attempt goes on as if nothing happened / cons: much more code: rebuilding conversations, resetting time budgets)

**Decision:** (a), for `edit_file` only.
- A `tool_started` event is logged (and flushed to disk) before the write. It records the path, the full content before the edit (or "absent"), and the SHA-256 of the content after.
- On resume, an attempt whose last `tool_started` has no `tool_call` was cut off during that edit:
  - The file matches "before": nothing to undo.
  - It matches "after": the "before" content is restored (or the new file is deleted), and a `tool_rolled_back` event records it.
  - It matches neither: the attempt is closed as `interrupted`, the file is left exactly as it is, and the run stops with a next action naming the file to inspect. Resuming after that continues from the file as the person left it.

**Rationale:** The owner chose (a) once it was clear why the file is put back rather than kept: the new attempt starts with no memory of the edit, so only a file that matches the log makes "applied once" a guarantee instead of depending on the model.

**Consequences:** Known limitation: `run_python` can also write files and has no intent log. The log grows by one copy of each edited file. A crash before the intent is logged needs no handling, because the write hasn't started.

**Defense:** "The log is what the harness believes, so after a crash, resume makes the files agree with it. An edit that landed but was never recorded is undone; one that never landed needs nothing. If the file is in a state neither explains, the harness stops and names it, instead of guessing."

## D-036: M3 expert roster: research is its own role
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A3
- **Status:** Accepted

**Question:** Which experts does the full Plan → PRD → Spec → Implementation flow have, and which phase does each own?

**Options considered:**
- (a) One expert per phase: Planner → PRD writer → Spec writer → Test writer → Implementer; every expert reads input files when it needs to (pros: maps directly onto the challenge's flow / cons: research is nobody's job, so an M4 finding has no single owner)
- (b) A separate researcher: Researcher (Planning: reads files or the web, writes numbered findings `F1…` and the plan) → Product analyst (PRD: requirements `R1…` citing findings) → Architect (Spec: interface and criteria `C1…` citing requirements) → Test writer → Implementer (pros: matches "Research Agent Teams"; M4's trace is F → R → C → API, and M5's dropped requirement is an R that no C cites / cons: Planning merges research and planning, and that needs defending; one more prompt)
- (c) Minimal: Planner → Analyst (PRD and spec together) → Test writer → Implementer (pros: fewest calls / cons: breaks M5, which needs a PRD → spec handoff to audit)

**Decision:** (b). Five experts: researcher, product analyst, architect, test writer, implementer. The test writer and implementer are unchanged; the architect produces the acceptance criteria that `scenario.py` hand-writes today.

**Rationale:** The owner chose (b), "Separate researcher".

**Consequences:** Each artifact carries IDs that cite the artifact upstream of it, so traceability (M3), the research trail (M4) and the omission check (M5) all follow the same F → R → C chain. Still open: who produces the task list (decision 2), the artifacts' exact shape (3), and how non-code artifacts are accepted (4).

**Defense:** "It's a research team, so research has an owner. Every later artifact cites what it was built from, so a finding can be followed to the code, and a requirement that disappears at a handoff shows up as a missing citation."

"Why does the researcher plan, and not the orchestrator?" "The orchestrator doesn't plan because it's only the interface to the team. It doesn't have the necessary tools and context to plan." (owner)

## D-037: Fixed phases; the spec decides how implementation splits
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A7
- **Status:** Accepted

**Question:** With five experts (D-036), what does the researcher's plan control, and who produces the task list?

**Options considered:**
- (a) The pipeline is fixed in code (researcher → analyst → architect → test writer → implementer); the plan is a document the next expert reads (pros: consistent with D-012, resume and replay unchanged, M5 invalidation walks a fixed chain / cons: the plan doesn't drive what runs; one implementer task whatever the size)
- (b) The plan creates the tasks, and code validates it (roles exist, no cycles, every requirement covered) (pros: agentic, scales / cons: a different graph each run, less predictable demos, M5 invalidation becomes a graph search, more code)
- (c) Hybrid: phases are fixed up to the spec; the architect's spec lists implementation units, and code expands each unit into its own test writer + implementer pair (pros: predictable phases, fan-out only where the work splits / cons: more code than (a); briefs scoped to a unit)

**Decision:** (c).

**Rationale:** The owner chose (c), "Hybrid".

**Consequences:** The task list is partly dynamic: T1 researcher → T2 analyst → T3 architect are fixed; after the spec is accepted, code creates a test-writer task and an implementer task per unit (the implementer depends on its own unit's tests). Replay has to rebuild tasks that were created at runtime, so their creation is logged as events. Expansion stays deterministic code (D-012): the architect proposes units, and code validates and schedules them. Open: the unit format and its validation (decision 3), how the spec is accepted (decision 4).

**Defense:** "The phases are the process and never change. How the work splits depends on the task, so the expert who designs the interface proposes the units, and the harness checks and schedules them."

## D-038: Artifacts are handed in through a strict `submit`; the harness renders the Markdown
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A5, A7
- **Status:** Accepted

**Question:** What does each artifact look like, and how are the IDs of the F → R → C chain (D-036) and the units (D-037) carried?

**Options considered:**
- (a) Markdown files with ID conventions (`- R2 [cites F1]: …`, `## Unit U1`), parsed by code (pros: readable, natural for models / cons: fragile parsing; a badly formatted line looks like a missing citation, which M5 must not confuse with a real omission)
- (b) A structured hand-in through a strict `submit` schema; the harness validates it and renders `plan.md`, `prd.md`, `spec.md` (pros: the API guarantees the shape (D-021), citations are checkable data, units feed D-037's expansion directly / cons: less free-form prose, bigger schemas, the readable file is derived)
- (c) Both: free-form Markdown plus a structured index in `submit` (pros: prose and checkable IDs / cons: they can disagree, so one has to win)

**Decision:** (b). The `submit` hand-ins are:
- researcher: `findings[{id, text, source}]`, `source` = a file path plus a quoted excerpt, and the plan
- product analyst: `requirements[{id, text, cites: [F…]}]`
- architect: `units[{id, module, function, signature, criteria[{id, text, cites: [R…]}]}]`

**Rationale:** The owner chose (b), "Structured submit".

**Consequences:** The structured hand-in is the source of truth; the Markdown files are views of it. The architect's criteria replace the `Criterion` lists `scenario.py` hand-writes today. Exact field lists are settled when each expert is written. How a hand-in is accepted is decision 4.

**Defense:** "Traceability runs on data, not on parsing prose. A citation is either in the hand-in or it isn't, so a missing link is a real finding, never a formatting accident. The reasoning is in the text fields and in each expert's log trail."

## D-039: Plan, PRD and spec are accepted by deterministic rules V1–V5; the LLM content review comes in M5
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A5, A7
- **Status:** Accepted

**Question:** The strict schema (D-038) guarantees each hand-in's shape. What else must a plan, PRD or spec pass before the next phase starts?

**Options considered:**
- Rules available: **V1** IDs are unique and carry the right prefix (F, R, U, C); **V2** every citation names an ID that exists upstream; **V3** a finding's quoted excerpt appears word for word in the cited file; **V4** units have valid, unique module and function names, and each has at least one criterion; **V5** every requirement is cited by at least one criterion
- (a) Rules only (pros: reproducible, cheap, D-022 style / cons: a criterion can cite a requirement and still misstate it)
- (b) Rules plus an LLM content review now (pros: catches semantic drift now / cons: judgment calls, cost, pulls M5's auditor design into M3)
- (c) Rules now; the LLM content review is deferred to M5 (pros: M3 stays about flow and traceability / cons: until M5, a citation is assumed to be faithful)

**Decision:** (c), including V5.

**Rationale:** "We want to assure that all our requirements are being translated into criterions. We can defer fixing the scenario where we drop a requirement to test the system's audit feedback loop."

**Consequences:** A spec that drops a requirement entirely is rejected at T3, so M5's planned scenario ("the spec drops date filtering") no longer reaches implementation. Redefining the M5 scenario is deferred to M5 (one candidate: a criterion cites the requirement but leaves out part of it, which only a content review can catch). Until M5, a citation is evidence that a requirement was considered, not proof it was translated faithfully.

**Defense:** "No requirement can disappear between the PRD and the spec without the audit naming it. Whether a criterion says the *right* thing about its requirement is a judgment, and that's the LLM auditor's job in M5."

## D-040: Web research goes through our own `fetch_url`, which snapshots each page for V3
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A5, A7
- **Status:** Accepted

**Question:** The researcher can also search the web (D-036), and web findings need a source too. V3 (D-039) checks a file excerpt word for word, but a live page can change or disappear between reading and auditing. What does a web excerpt get checked against?

**Options considered:**
- (a) Our own `fetch_url` tool fetches the page, extracts its text, stores a snapshot in the run and logs its hash. A web source is `url` + `excerpt`, and V3 checks the excerpt against the snapshot. The model finds pages with the provider's server-side web search; only pages read through `fetch_url` can be cited (pros: V3 holds for the web too; the audit is reproducible; fetching sits inside our harness, so M7 can restrict hosts / cons: one more tool to build, and search depends on a provider feature)
- (b) The provider's server-side search and fetch tools only; V3 checks against the logged tool output (pros: no fetch code / cons: research evidence depends on a library's output format; weaker for A7)
- (c) Web findings carry a URL, skip V3 and are marked unverified (pros: least work / cons: a made-up web finding passes the audit and can shape the spec)

**Decision:** (a).

**Rationale:** The owner chose (a), "Own fetch tool".

**Consequences:** A finding's source is either an input file or a URL that the researcher fetched during this run. Citing a URL that was never fetched is a V3 failure. The run folder keeps the page snapshots, so the audit never re-fetches.

**Defense:** "Every finding is verifiable, from a file or from the web. A web quote is checked against the exact page text the researcher read, which we stored, not against whatever the site serves today."

## D-041: `fetch_url` turns HTML into text with the standard library
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A7
- **Status:** Accepted

**Question:** `fetch_url` (D-040) stores a page's text as the snapshot V3 checks. How is HTML turned into text?

**Options considered:**
- (a) The standard library's `html.parser`: drop scripts and styles, keep the visible text (pros: no new dependency, ~30 lines of our own code / cons: cruder text; navigation and other boilerplate stay in)
- (b) A library such as `trafilatura` (pros: cleaner article text / cons: a new dependency, and A7 asks libraries to stay at the LLM layer)

**Decision:** (a).

**Rationale:** The owner chose (a), "Standard library".

**Consequences:** Snapshots may include page boilerplate. That only affects how readable excerpts are; V3 checks against the same text the researcher read, so it stays exact.

**Defense:** "The model reads exactly the text we store, so a quote is either in it or not. A nicer extractor would make pages easier to read, not the check more correct."

## D-042: The researcher's plan is a structured scope plan
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A3
- **Status:** Accepted

**Question:** The plan can't schedule tasks (D-037). What is it, so the product analyst can build the PRD on it?

**Options considered:**
- (a) Free text: one `plan` string with the approach (pros: simplest, already in D-038's schema / cons: nothing can check it; "Planning" is a paragraph)
- (b) A structured scope plan: `goal` (the task restated), `in_scope[]` and `out_of_scope[]` (items citing findings where they apply) and `open_questions[]` (what the inputs don't settle) (pros: Planning is a real, checkable artifact; open questions are a hook for M6 / cons: a bigger schema; without a rule the analyst can still ignore it)
- (c) Findings only, no plan; the analyst plans while writing the PRD (pros: smallest expert / cons: contradicts D-036's defense that the researcher plans because it holds the context)

**Decision:** (b). This replaces D-038's free-text `plan` field.

**Rationale:** The owner chose (b).

**Consequences:** The researcher's hand-in is findings plus a scope plan. Whether the PRD must cover every in-scope item (a rule V6, in the style of V5) is decided separately.

**Defense:** "Planning produces something the next expert builds on and the record can check: what's in scope, what's out, and what the inputs leave open."

## D-043: The PRD covers the whole scope (V6), the analyst may add requirements, and a review gate waits for M6
- **Date:** 2026-12-09
- **Milestone:** M3 (the person in the review comes in M6)
- **Requirements:** A5, A6, A7
- **Status:** Accepted

**Question:** Should the PRD audit check that every in-scope item (D-042) is covered by a requirement (a rule V6), and how does the plan constrain the analyst?

**Options considered:**
- With V6: scope items get IDs `S…`, requirements cite them, and the trace is F → S → R → C (pros: "the plan shapes the PRD" is checked / cons: every requirement must trace to scope, so the analyst can't add one)
- Without V6: requirements cite findings, F → R → C (pros: simpler / cons: the analyst can silently ignore scope)
- The owner's option: V6 coverage, *and* the analyst may propose requirements of its own, *and* a person reviews the PRD before the architect writes the spec and splits the work. For the review in M3: (a) the run pauses as `awaiting_review` and a CLI `review` command approves or requests changes, or (b) the gate is designed now and auto-approved until M6

**Decision:** The owner's option, with (b):
- **V6:** every in-scope item is cited by at least one requirement.
- Each requirement has `cites` and a `rationale`. It cites in-scope items, or, for a requirement the analyst adds itself, findings. Either way it cites at least one existing ID, so every addition rests on evidence.
- The PRD is presented as a **draft PRD**, with no special section or marker for the analyst's own requirements.
- **Review gate:** after the PRD passes its audit, the run passes through a review step before T3. In M3 the approval is logged automatically; M6 puts a person there through the orchestrator stream. A change request will go back to the analyst as feedback, in an attempt not charged to it (as in D-034).

**Rationale:** "Can't we have an option where the audit checks that every in_scope item has a requirement but the analyst can also propose requirements. Its artifact (PRD) should be human reviewed before the architect creates the spec and splits up the work." On the gate: "B, because we only want to set up the review gate for M6." On marking: "The PRD shouldn't mark a special Proposed section, it should just be presented as a draft PRD."

**Consequences:** The trace is F → S → R → C, with a requirement the analyst added linking straight to findings. A requirement citing an out-of-scope item fails V2. Until M6, the review step is a logged automatic approval, so M3 runs stay one command.

**Defense:** "Nothing in scope can be lost between the plan and the PRD, but the analyst isn't a typist: it can add requirements, as long as each one rests on a finding. A person approves the draft PRD before the work is split, because that's the cheapest place to change your mind."

## D-044: Web search is always available to the researcher, capped per attempt
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A7
- **Status:** Accepted

**Question:** The researcher's tools are `read_file`, `list_files`, `fetch_url` and the provider's server-side web search (D-040). When is search available, and how much of it?

**Options considered:**
- (a) Always available, capped per attempt (e.g. 5 searches) (pros: simple, bounded cost / cons: a cap to choose)
- (b) Only when the goal asks for web research, flagged by the scenario or prompt (pros: deterministic demos / cons: someone has to set the flag)
- (c) Always available, bounded only by the turn and time limits of D-004 (pros: least code / cons: each search costs extra)

**Decision:** (a).

**Rationale:** The owner chose (a), "always available with a per-attempt cap".

**Consequences:** The cap is counted by our code across the attempt's turns, since the provider's own limit resets on every user message (see the follow-up). Once it's reached, search is no longer offered for the rest of the attempt. The cap is a limit next to D-004's.

**Follow-up (2026-12-09): how the cap is enforced, and its value.** Taking search out of the `tools` list mid-conversation would invalidate the earlier thinking blocks on `claude-sonnet-5-5` (a 400 on some accounts) and reset the prompt cache. The owner first chose to declare search once with `max_uses: 1` and, when our count reaches the cap, append the provider's `tool_removal` system message (beta `mid-conversation-tool-changes-2026-07-01`), with a default cap of **5 searches per attempt**.

Probes against the real API then showed:
- the `tool_removal` message works: after it, the model says search is unavailable and doesn't try;
- `max_uses` is not per request: it counts every search until the next plain user message, so `max_uses: 1` meant one search per attempt;
- a plain user message, such as our nudge (D-021), resets that count;
- a system message can't stand in for the nudge (400: it can't follow an assistant reply that ends in text).

Options considered then: (a) `max_uses: 5` plus our count and the removal at the cap; (b) `max_uses: 5` only (the cap becomes "5 between nudges"); (c) keep `max_uses: 1`. The owner chose (a): "max_uses 5 + removal".

So the provider enforces the cap exactly while there's no nudge, and our removal enforces it across nudges. The total can only overshoot if the model fires several searches in parallel within one response right after a nudge, and that's logged. The cap is part of the expert's config, so a scenario can override it.

Implementation details presented with the chunk:
- the plain `web_search_20250305` (the newer version runs its filtering in a server-side container the loop would have to carry);
- a `tool_removed` event;
- failed searches don't count;
- each `pause_turn` resume uses one of the 30 turns;
- each search is logged as a tool call with its query and result URLs.

**Defense:** "The researcher can always look things up, but an attempt can't spend without bound. The provider's limit resets on every user message, so the cap is ours, counted across the whole attempt, and search is withdrawn by an appended message, never by editing the tool list."

## D-045: A researcher retry gets the audit's feedback plus its rejected hand-in
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A7
- **Status:** Accepted

**Question:** What does the researcher's brief contain, and what is sent back on a retry? (The brief is what the expert receives; its hand-in is what it outputs.)

**Options considered:**
- (a) The goal, the input file names and the search budget; on a retry, the audit's rule failures only, as the test writer gets today (pros: consistent, short / cons: the feedback names IDs like F3 the retry can't see, so it redoes the research and spends search budget again)
- (b) As (a), plus the rejected hand-in on a retry (pros: a targeted fix; the feedback's IDs make sense; attempt 2 reads as a diff of attempt 1 / cons: a longer brief; the model may anchor on a flawed plan)
- (c) The input files' contents inlined in the first brief (pros: fewer turns / cons: breaks with large files; reading no longer shows in the log trail as tool calls)

**Decision:** (b).

**Rationale:** The owner chose (b), "Plus hand-in".

**Consequences:** The first brief names the input files but doesn't include them; the researcher reads them with `read_file`, so every read is in its trail. A retry's brief appends the audit feedback and the rejected `Research` hand-in as JSON. Web snapshots from earlier attempts stay valid for V3, so a retry doesn't have to fetch a page again to keep quoting it.

**Defense:** "The audit names the broken finding by ID, and the retry gets the hand-in that ID points to. It fixes F3 instead of starting over, and the record shows exactly what changed between attempts."

## D-046: The product analyst sees only the accepted research
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A3, A7
- **Status:** Accepted

**Question:** What can the product analyst see when it writes the PRD?

**Options considered:**
- (a) Only the accepted research, given in the brief, with no tools but `submit` (pros: findings are the only channel from sources to product, so every requirement traces through cites → F → a V3-verified excerpt; cheap / cons: it can't catch what the researcher missed, only flag it)
- (b) The research plus `read_file`/`list_files` on the input files (pros: can double-check and add detail / cons: a requirement can rest on something no finding records, cited to a loosely related F, which is a false trace; blurs the researcher/analyst split of D-036)
- (c) The research plus read access to the web snapshots (pros: full context of cited pages / cons: the same leak as (b), for web sources)

**Decision:** (a).

**Rationale:** The owner chose (a), "Only research".

**Consequences:** The analyst's toolbox is empty; its only tool is `submit`. A fact reaches the PRD only as a finding, which matches the researcher's prompt ("nobody else reads the sources again"). Catching what the research missed is the M5 audit's job, not the analyst's.

**Defense:** "A finding is the only way a fact travels from the sources to the product. If the analyst could read the files, a requirement could rest on something no finding records, and the trace would be a lie."

## D-047: The PRD carries the open questions; the analyst may assume, and the review gate asks for confirmation
- **Date:** 2026-12-09
- **Milestone:** M3 (the grill session: M6)
- **Requirements:** A1, A6, A7
- **Status:** Accepted

**Question:** The research hands in `open_questions` (D-042), e.g. "What does status `P` mean (paid or pending)?". What does the analyst do with them?

**Options considered:**
- (a) Settle each with a stated assumption, written as a requirement with its rationale (pros: no change to the PRD's shape; definite answers downstream / cons: a wrong guess flows on silently; only the rationale marks it as a guess)
- (b) Carry them in the PRD as an `open_questions` list, each answered by an assumption or left open; the review gate shows them (pros: assumptions are first-class, checkable by a rule, and ready for the M6 review / cons: a bigger `Prd` and one more rule)
- (c) Ignore them (pros: least work / cons: the research's doubts vanish at the PRD)

**Decision:** (b), in the owner's words: "the PRD should carry it as an open questions list. If it has enough context, it can assume, but it should also ask for confirmation by the human reviewer in the review gate. For now, we auto approve because that's how we're deferring M6." And: "the analyst should probably have a grill session for these kind of open questions."

**Rationale:** An assumption is fine when the research gives enough context, but it is still a question until a human confirms it.

**Consequences:**
- The PRD gains `open_questions`. Each carries the question, the analyst's assumption when it has enough context to make one (with the requirements that encode it), and is always put to the human reviewer for confirmation at the review gate (D-043).
- Until M6 the gate auto-approves, so assumptions stand as written and the auto-approval is logged.
- M6: the analyst holds a grill session on the open questions with the user. Its shape (who asks, when it ends, how answers re-enter the PRD) is decided with M6.

**Defense:** "The researcher's doubts don't disappear at the PRD. The analyst may assume when it has the context, but every assumption is listed and goes to the human for confirmation; today that gate auto-approves, and that's logged."

## D-048: Open questions get IDs, and rule V7 checks each one reaches the PRD
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A5, A7
- **Status:** Accepted

**Question:** The research's open questions are plain strings (D-042), so nothing can tell when one is dropped between the research and the PRD (D-047). How is the carry-forward checked?

**Options considered:**
- (a) Research questions get IDs (Q1, Q2, ...); the PRD's `open_questions` are `{id, question, assumption, requirements}`, reusing the research's Q ID (the analyst may add new ones); rule V7 checks it (pros: a dropped question is an audit failure, as V6 does for scope; the M6 gate gets a ready list / cons: changes D-042's plan schema, the researcher's submit and prompt)
- (b) No IDs, no rule; the prompt asks the analyst to copy them (pros: no schema change / cons: a dropped question goes unnoticed, the silent loss M5 is about)
- (c) Match questions by exact text (pros: no IDs / cons: rewording one word looks like dropping it)

**Decision:** (a).

**Rationale:** The owner chose (a).

**Consequences:**
- The research plan's `open_questions` becomes `[{id, text}]`; V1 checks the Q IDs.
- The PRD's `open_questions` are `[{id, text, assumption, requirements}]`. `assumption` is empty when the analyst lacks the context to make one.
- **V7:** every research Q appears in the PRD; an assumption is encoded by at least one requirement that exists; a question left open lists no requirements. V1 checks the PRD's Q IDs.

**Defense:** "A question is tracked by ID like everything else. If the analyst drops one, the audit names it; if it assumes an answer, the audit makes sure a requirement carries that assumption, so the reviewer can confirm or overturn it."

## D-049: The analyst's brief carries the accepted research as JSON; a retry gets feedback plus its rejected PRD
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A7
- **Status:** Accepted

**Question:** How is the research shown in the product analyst's brief? (A retry was proposed under every option to work as D-045: the audit's feedback plus the rejected PRD.)

**Options considered:**
- (a) The accepted `Research` hand-in as JSON, exactly as audited (pros: every F, S and Q ID and excerpt, nothing lost; "what did the analyst see?" has an exact answer / cons: less readable than prose)
- (b) The rendered Markdown view, `plan.md` (pros: readable, the same text the human reviewer sees / cons: the renderer joins the trace; a view that drops a field means the analyst works from less than the audit checked; must be built first)
- (c) Both (pros: covers both readers / cons: twice the tokens; if they differ, which is right?)

**Decision:** (a).

**Rationale:** The owner chose (a), "JSON".

**Consequences:** The analyst's brief is the accepted research as JSON; on a retry, the audit's feedback and the rejected PRD are added (as D-045 does for the researcher). Markdown views are for humans only.

**Defense:** "The analyst reads the very artifact the audit accepted, so there's no rendering step where a fact could fall out between research and PRD."

## D-050: The architect sees PRD + research, retries with its rejected spec, and keeps the scenario's public interface
- **Date:** 2026-12-09
- **Milestone:** M3
- **Requirements:** A1, A3, A7
- **Status:** Accepted

**Question:** What the architect sees, what a retry gets, and who sets the public interface. (Batched; the owner confirmed all defaults.)

**Options considered and decisions:**
1. What it sees: (a) the PRD only (purest chain, but loses the exact values in findings); **(b) the PRD and the research as JSON, no tools** (precise criteria; facts still arrive only as findings); (c) plus `read_file` on the inputs (reopens D-046's leak). Chosen: (b).
2. Retry: **the audit's feedback plus the rejected spec**, as D-045 and D-049.
3. Public interface: (a) the architect chooses freely, V4 checks names only; **(b) the scenario's goal fixes the public module and function, and rule V8 checks the spec has a unit with them** (the hidden tests import a fixed `module.function`). Chosen: (b). Other units stay the architect's choice.

**Rationale:** The owner: "confirm all."

**Consequences:** The architect's criteria replace the scenario's hand-written ones as what the test writer and implementer work from; the scenario keeps its hidden tests as the ground truth.

**Existing code (raised by the owner):** in an existing repo, the architect needs the code's current structure (modules, interfaces, conventions), and findings carry that poorly. First proposed as a deferred limitation; the owner then chose to build it now: "it's just adding another tool to architect, a read-only tool for the code base." So the architect gets `read_file` and `list_files` on a copy of the project's existing code (a scenario's optional `REPO` folder), and nothing else: the input files are not copied in, so product facts still arrive only as findings (D-046). Its reads are logged in its trail. Our scenarios start from an empty repo, so the folder is empty there.

**Defense:** "The architect writes criteria from the findings the requirements cite, never from the sources. The public interface is fixed by the task, because that's the contract the hidden tests check."

## D-051: Research is a delegated service any expert can call, not a phase
- **Date:** 2026-12-10
- **Milestone:** M3 (rework)
- **Requirements:** A1, A3, A7
- **Status:** Accepted. Supersedes the researcher-as-first-phase part of D-036 and D-037, and D-046.

**Question:** Is research a phase of the flow or a layer every phase can use? The owner raised it: "research is more of a layer than a step… an analyst that makes a PRD could do some research on some topic. The architect could do some research on maybe best practices." The challenge authors confirmed by email: Planning is the orchestrator breaking the work down and assigning it to the experts, with PRD, Spec and Implementation run by the experts; research is "essentially a web search layer", as complex as we see fit, and we're expected to have an opinion on why.

**Options considered:**
- (a) A shared toolset plus an evidence rule: every expert gets the research tools, each artifact carries its own findings, V3 checks them anywhere (pros: cheap, reuses everything / cons: no delegation inside an expert)
- (b) A delegated service: any expert can call `research(question)`; our harness runs a researcher sub-task with its own log trail, budget, V3 audit and retries, and returns the accepted findings as the tool result (pros: delegation inside an expert, the area graded most heavily; one verified evidence channel / cons: nested tasks in the log, replay and resume; about 3 hours)
- (c) Keep the researcher phase and also give the others research tools (pros: least change / cons: keeps the step the email says isn't the design)

**Decision:** (b).

**Rationale:** The owner chose (b), "Delegated service".

**Consequences:** The flow becomes Planning (the orchestrator's logged task breakdown) → PRD (analyst) → review gate → Spec (architect) → a test-writer + implementer pair per unit. The researcher is no longer a task of the plan; it runs as sub-tasks that experts delegate to. The orchestrator now plans, so D-036's "the orchestrator doesn't plan" defense no longer holds. The details are D-052.

**Defense:** "Research is a service the experts delegate to, not a phase. Every question an expert asks becomes a tracked sub-task with its own audit, so every fact in the product traces to a verified excerpt and to the expert that asked for it."

## D-052: How the research service works
- **Date:** 2026-12-10
- **Milestone:** M3 (rework)
- **Requirements:** A1, A3, A5, A7
- **Status:** Accepted. Supersedes D-042 (the researcher's scope plan), D-046, D-048's carry-forward, and D-050's read-only code access.

**Question:** The details of D-051's delegated research service. Batched; defaults shown, the owner's changes in his words.

**Decisions:**
1. **Who can call `research(question)`:** every expert in the M3 flow. The owner: "everyone should be able to call researcher. So this truly is a research layer."
2. **Planning:** the phases are fixed (prompt → draft PRD → grill → spec → implementation → final approval). What the orchestrator plans is delegation: which tasks exist, who does them, what waits on what. That's recorded as tasks in the log and rendered as `tasks.md`, the task board, with each research sub-task under the expert that asked for it. There's no upfront `plan.md`.
3. **How a call runs:** synchronously inside the tool call, as a logged sub-task (`T1.R1`, linked to its caller and the caller's attempt), under the full accept / retry / stop rules. Owner: "we need the result to continue the work." If it stops, the caller gets a tool error and carries on.
4. **What the researcher returns:** a short answer plus findings with word-for-word quotes (V3). If it couldn't find something, the answer says so. Scope and open questions belong to the analyst now.
5. **Finding IDs:** a run-wide findings ledger rebuilt from the log. Each accepted call's findings get the next IDs (F1, F2, ...); the raw hand-in stays in the log.
6. **Direct access to sources:** only researchers read the inputs, the existing code (a scenario's `REPO`) and the web. The owner: "architect should not have read only access to the existing code because that's what research is for." Test writers and implementers still get the input files in their workspace, since their code runs against them.
7. **Budget:** at most 5 research calls per expert attempt (the owner raised it from 3). Each call gets the standard limits: 3 attempts, 30 turns, 5 searches per attempt.
8. **The ledger in every brief:** every brief of a research-capable expert includes the findings so far. The owner: "So we don't research things that we've already know."
9. **The PRD:** one artifact with goal, in_scope, out_of_scope, requirements and open_questions. V6 stays (every in-scope item has a requirement); V2: a requirement cites in-scope items or ledger findings. V7 becomes "no unresolved question": every question needs a resolution (from research or a stated assumption) and the requirements that encode it. The owner: "there shouldn't be any open questions by the time the architect has it. That should probably be something the auditor checks." In M6 the grill lets the user confirm or overturn each resolution; until then the gate auto-approves and logs them as "to confirm".
10. **Resume mid-research:** the research sub-task and the caller's attempt are closed as interrupted, and neither is charged. Accepted findings stay in the ledger.

**Rationale:** Owner: "Yes, build it."

**Consequences:** The M3 flow becomes T1 analyst → PRD gate → T2 architect → a test-writer + implementer pair per unit, with research sub-tasks under any of them. The M1 fault variants keep their fixed plan without research.

**Defense:** "Planning is delegation: the orchestrator decides which tasks exist and who does them, and every delegation, research included, is a logged task with its own audit."

## D-053: M4's hidden detail is a data dictionary, checked by running the generated code
- **Date:** 2026-12-10
- **Milestone:** M4
- **Requirements:** A1
- **Status:** Accepted

**Question:** How does research visibly shape the product? (Batched; the owner confirmed all defaults.)

**Decisions:**
1. **The evidence:** a data dictionary, `orders_schema.md`, next to `orders.json`, saying `P` is the legacy code for `paid`. A researcher has to read and quote it, so the PRD resolves "does `P` mean paid?" from a finding instead of an assumption (the two real runs before it assumed the opposite).
2. **Which variants get it:** only `full`; each variant can list its own input files, and the M1 variants are unchanged.
3. **Proof of the trace:** the `full` variant's expected outcome runs the generated `filter_orders('paid')` and requires orders 4 and 9 in the result. `show --trace F<n>` prints a finding's path: its quote → the requirements citing it → the criteria citing those → the accepted tests for those criteria.

**Rationale:** The owner: "Yes, build M4."

**Defense:** "A finding travels by ID: quote → requirement → criterion → test → code. If it got lost, V6/V5 name the broken link when coverage drops, the trace shows where the chain stops, and the scenario check fails because the query returns the wrong orders."

*Note (2026-12-10): the owner renamed the `full` variant to `end-to-end` (D-052, D-053 refer to it by its old name).*

## D-054: An auditor agent sweeps after every phase; a failed sweep retries that phase or reopens an earlier one
- **Date:** 2026-12-10
- **Milestone:** M5
- **Requirements:** A5, A7
- **Status:** Accepted

**Question:** How does an auditor catch what the deterministic rules can't (a criterion that cites a requirement but doesn't test it; a finding whose quote doesn't support its claim), and what re-runs when it does? V5 already catches a spec that drops a requirement outright, so the M5 case is the subtler one.

**Options considered and decisions** (batched; defaults unless noted):
1. **When:** (a) one sweep at the end over the whole chain; (b) **after every phase**. The owner chose (b): "That way we don't cause compounding errors… we're going to wrongly spend all of the tokens for the rest of the phases." Sweeps run after the PRD, the spec and each test suite, but not after each research call (the owner: "we don't need a sweep after every single research call"); the PRD's sweep checks the findings the PRD cites.
2. **What it judges:** each link's faithfulness: findings' quotes support their claims, requirements reflect the task and what they cite, criteria really test the requirements they cite, tests really check their criteria. It names each problem, its IDs, and the phase at fault.
3. **How:** an auditor agent (`claude-sonnet-5-5`, no tools, strict submit), run as a logged sub-task of the phase it reviews (`T2.A1`), with its own log trail. It's the second layer of the phase's audit: it only runs once the deterministic rules pass.
4. **A failed sweep:** if it blames the phase it reviewed, that attempt is rejected and the phase retries with the auditor's feedback and its rejected hand-in (it counts toward the task's 3 attempts). If it blames an earlier phase, that phase is reopened with the feedback, later phase tasks are reopened, and the old unit tasks are superseded and rebuilt from the new spec. Upstream accepted work is kept.
5. **Budget:** at most 3 sweeps per phase. The owner: "3 sweeps at most per phase." When a phase's budget is used, the task stops with a next action.
6. **Staged scenario:** a new variant, `dropped-requirement`, whose task adds a date range; a logged fault rewrites the architect's first spec so the date criterion still cites the date requirement but tests something else.
7. **Who sees it:** logged and acted on automatically; M6 streams it to the user.

**Rationale:** The owner's choices above.

**Consequences:** One `audit_completed` per attempt, written after the sweep. A sweep is a sub-task like research, so it has its own log trail, its verdict is checked by rule V9, and a crash mid-sweep is finished on resume. Reopen and supersede are logged events (`task_reopened`, `task_superseded`); attempts before a reopen no longer count, and a revised PRD goes through the review gate again. The staged variant exercises the same-phase path; the upstream paths (spec sweep → PRD, tests sweep → spec) are shown by unit tests.

**Defense:** "Rules check that every link exists; the auditor checks that each link is true. It reviews every phase before the next one spends tokens on it, and when it finds the fault upstream, only that phase and what was built on it run again."

## D-055: Drop the "every spec-derived test passes" M5 item; stage a re-run of an earlier phase
- **Date:** 2026-12-10
- **Milestone:** M5
- **Requirements:** A5, A7
- **Status:** Accepted

**Question:** With a sweep after every phase (D-054), a dropped requirement is caught at the spec, before any test exists, so the M5 item "every spec-derived test passes" can't happen. And the staged run only re-runs the phase at fault, so "only that step and downstream re-run" isn't shown live.

**Decision:** Remove that item from the checklist. Add a staged variant where the auditor blames an *earlier* phase, so a real run shows that phase and only the work after it re-running.

**Rationale:** The owner: "we should remove that item completely… yes, I would say build that variant."

*Amended (2026-12-10):* the variant would need a second fault forcing one sweep to miss, so the owner dropped it: "this whole case is just too forced… let's just move on." Re-running an earlier phase and only what follows it is shown by unit tests (`tests/unit/test_sweep.py`), not by a staged real run.

## D-056: One streaming entry point: an orchestrator agent you chat with
- **Date:** 2026-12-10
- **Milestone:** M6
- **Requirements:** A2, A6
- **Status:** Accepted

**Question:** How does the user submit a task, follow it, inspect it, ask questions, approve and request changes, all from one place? (Batched; the owner accepted every default and extended 5.)

**Decisions:**
1. **What you talk to:** an orchestrator *agent* (`main.py chat`): a model with tools wrapping the harness (start a run, status, show an artifact or the code, research, review, request a change, accept). Delegation, retries and audits stay in our code (D-001); the agent is the front desk.
2. **Streaming:** its replies stream as they are written; while a run works in the background, its progress (tasks, research calls, sweep verdicts, acceptance) is printed as it happens, and the user can keep talking.
3. **The PRD review gate:** the run pauses in a logged "awaiting review" state; the agent walks the user through the resolved questions (the grill session, D-047); the user confirms or corrects. Corrections send the PRD back to the analyst with the user's answers (the M5 reopen). No tool calls `input()`: the answer reaches the waiting run through the agent.
4. **Change requests:** the agent decides which phase a change belongs to (PRD or spec), tells the user, and the harness reopens that phase with the request, rebuilding only what follows it.
5. **Questions:** answered from the run's record (PRD, spec, task board, events, generated code), citing task and attempt IDs. The owner added: "the agent… should also have access to the research agent layer… so the user can ask questions in general about the problem or the code base while they are working." Its research calls run researcher sub-tasks like any expert's, logged in the session's own record.
6. **Approvals:** the PRD gate and a final "accept the result". The implementer's `run_python` runs without approval (confined to its folder); per-command approval is M7.

**Rationale:** The owner: "yes to all the defaults", plus the research layer for questions.

**Defense:** "An approval request is a logged event; the run's thread waits on it, and the run reads 'awaiting review' in the record until the user answers through the agent. The agent never decides anything the harness decides: it calls tools, and the tools append events."

## D-057: Theseus, an installable CLI that runs in any directory, clean slate by default
- **Date:** 2026-12-10
- **Milestone:** M6 (extends the entry point)
- **Requirements:** A6, A8
- **Status:** Accepted

**Question:** The chat only ran the `filter_orders` scenario, with its data files and fixed interface. How do we run the system on a real directory, empty or not, and get the result there, the way Claude Code works?

**Decisions** (batched; the owner accepted every default):
0. **Name:** the project and its command are **Theseus**. The owner: "Claude Shannon built a mechanical mouse named Theseus that learned its way through a maze. It's one of the earliest learning machines, and the name fits agents finding their way through a task." The repository directory keeps its name.
1. **Install:** an installable package with a `theseus` command (`uv tool install <path or git URL>`). Scenarios and `main.py run` stay in the repo for development and tests.
2. **The project is the directory you run it in**, started fresh (no scenario). Researchers read it; in an empty directory they only have the web.
3. **Work happens in copies:** each run's record is `.theseus/runs/<run_id>/` inside the project; experts work there, so a rejected attempt never touches the user's files.
4. **The result lands on acceptance:** the agent lists the files it will write (new or changed); on the user's yes, the accepted code and tests are written. A file edited since the run read it is a conflict the user must confirm before it's overwritten.
5. **The test writer and implementer get a copy of the project** (without `.git`, `.theseus`, `.venv`, `.env` and similar), so the code can use existing modules and data.
6. **The interface:** the architect chooses each unit's module and function; V8 applies only to scenario runs.
7. **API key:** from `ANTHROPIC_API_KEY` in the environment; the project's `.env` is never read or copied.

**Rationale:** The owner: "I think we should have a clean slate by default… have the results, the final result in that directory, sort of like how Claude Code works."

## D-058: Write the result as soon as the run completes; a richer terminal UI
- **Date:** 2026-12-10
- **Milestone:** M6 (extends D-057)
- **Requirements:** A6
- **Status:** Accepted (replaces D-057 (4))

**Question:** After a run passed every audit, Theseus still asked twice before writing into the directory. And the CLI was plain text, hard to follow.

**Decisions** (batched; the owner accepted the defaults):
1. **Write on completion:** when a project run completes, its accepted files are written at once and the agent says what it wrote; logged as `result_written` by "auto". The PRD review stays the human checkpoint. The one exception is a conflict, a file the user changed since the run read it: everything else is written, and the agent asks about those files only. A change request re-runs and writes the same way.
2. **The UI uses `rich`** (a terminal UI library, not orchestration: A7 is unaffected): a phase bar (`PRD ▸ Review ▸ Spec ▸ Build 1/2 ▸ Done`), a spinner on whatever runs now, one colored line per outcome (✓ accepted, ✗ rejected, ↻ retry or reopen) with research and sweeps indented under their task, a summary line when a phase finishes, a spinner while the agent thinks, its replies formatted from Markdown, and plain lines when the output isn't a terminal.

**Implementation note:** `rich` alone can't keep a live status area animating while the user types (it redraws over the input line), so the input line and the status bar under it use `prompt_toolkit`, and `rich` renders the printed lines and Markdown. Both are UI libraries.

**Rationale:** The owner: "if everything is working, it should just probably write directly into the directory without asking", and "the UI in the CLI is very basic… add some loaders… a bit of color, not too much… a little bit of better formatting to better follow the flow."

## D-059: Theseus builds Python only
- **Date:** 2026-12-10
- **Milestone:** M6 (extends D-057)
- **Requirements:** A6
- **Status:** Accepted

**Question:** With no language named, the analyst raised the language as an open question and suggested Python. What should Theseus do about languages?

**Decision:** Python only, stated in the prompts. The orchestrator agent assumes Python when no language is named. It refuses a request for another language or a non-Python stack, offers the Python version, and starts no run until the user agrees. The analyst doesn't treat the language as an open question.

**Rationale:** The owner: "Whatever someone asks for, it should immediately default to Python and reject trying to do something else that isn't Python, because that's its limitations and it won't be able to." The experts write Python modules and the audits run pytest, so any other language couldn't pass an audit. "I don't want to get too much into it": a prompt rule, not a code check.

## D-060: Each unit builds on the units accepted before it, and keeps their tests passing
- **Date:** 2026-12-11
- **Milestone:** M5/M6 (closes a gap the evaluator reproduced)
- **Requirements:** A5, A7
- **Status:** Accepted (replaces this entry's first version, an end-of-run assembly check that reopened the work at fault)

**Question:** Each unit was audited alone, in its own folder. Nothing checked the units together, so two units could each write a `conversion.py` with different contents: both passed, the run said "all tasks accepted", and in the delivered project one overwrote the other and an accepted test failed.

**Options considered:**
- A. Stage the combined project at the end, check for clashes and run every suite; stop if it fails.
- B. The same check, but reopen the work at fault and carry on.
- C. The owner's proposal: each unit starts from the files of the units accepted before it, so unit 2 sees unit 1's `conversion.py` and builds on it.

**Decision:** C, with three adjustments:
1. The accepted files go into each later unit's own folder (from the run's record), never into the user's directory mid-run; the user's directory still changes once, at the end (D-058).
2. Each unit's audit copy holds the project's files, the earlier units' accepted files and its own; the earlier units' suites run with its own. If its files break an earlier unit, the attempt is rejected with feedback naming that unit and its failing tests, and the normal retry loop repairs it (IM4). A test writer may not replace an earlier unit's suite (TS1).
3. What is delivered is the same list, in build order, so it is exactly what the last unit's audit ran every accepted suite against.

Each unit's starting point is rebuilt from the log, so resume and change requests (which supersede units and rebuild them) start from the right files.

**Rationale:** The owner: "every time a unit is finished, write the files it created, and then the second unit rereads the directory and starts from there. That way, unit 2 would see that there's already a conversion.py, and it would build on top of that instead of creating its own." It prevents the clash instead of detecting it afterwards, and the repair is the retry loop every task already has. The statement it lets the owner defend: "When Theseus reports successful delivery, the accepted suites have passed against the files the user receives." Cost: units run one after another (they already did), which rules out building units in parallel.

## D-061: Only the standard library; anything that is run starts with `python <module>.py`
- **Date:** 2026-12-11
- **Milestone:** M6 (from the warehouse rehearsal)
- **Requirements:** A1, A6
- **Status:** Accepted

**Question:** In the rehearsal, the delivered API passed every audit but couldn't be started: nothing asked for an entry point, so the spec's interface was a `make_server()` function. And the demo prompt had to say "standard library only", because audits run in Theseus's own environment, where no framework is installed. Should users have to know either?

**Decision:** Two rules in the prompts, so no user has to say them:
1. The analyst, architect and implementer are told only the standard library and pytest are installed. The PRD states it as a constraint, so the user sees it at the review.
2. If the product is something people run (a server, a command-line tool), the PRD makes it a requirement that `python <module>.py` starts it, and the architect gives that unit a criterion for it, so the audit checks it.

The architect's prompt also now matches D-060: a later unit may import an earlier unit's module (it used to say units must not import each other).

**Rationale:** The owner agreed users shouldn't have to mention either. Real dependency support (the spec lists packages; each run gets its own environment with them installed) is the limitation to present, with that as its fix; it fits with M7's isolated workspace.

## D-062: The architect researches the existing code first; a change request re-reads the project
- **Date:** 2026-12-11
- **Milestone:** M6 (from the warehouse rehearsal)
- **Requirements:** A1, A6
- **Status:** Accepted

**Question:** In the rehearsal, a change request rebuilt the spec with new module names (`inventory_server.py` instead of `inventory_api.py`, and so on). The new code was right and its tests passed, but the first delivery's files stayed in the user's directory, and some were now broken. Why didn't the architect reuse the old names?

**Finding:** It couldn't see them. A run's readable files were listed once, when it started, before anything was delivered, so after a change the researchers didn't know the first delivery's code existed.

**Options considered:** give a reopened architect its previous accepted spec; have the architect ask a researcher about the existing code (the owner's choice); remove leftover files on delivery.

**Decision:**
1. Before writing any spec, the architect asks a researcher what code already exists in the project, and reuses existing modules and names where they fit. It renames or drops one only when the PRD needs it. This applies to every spec, so a project's own existing code benefits too.
2. A change request re-reads the project directory (`project_reread`), so researchers, and the rebuilt units' folders, see what is there now, an earlier delivery included.
3. The baseline for "did the user edit this file?" stays the first read plus Theseus's own writes, so an edit the user made after a delivery is still held back, not overwritten.

**Rationale:** The owner: "even better than the reopened architect getting its previous accepted spec is have it read the code base before proposing a new solution. I believe the researcher agent should do that for it." It's a prompt rule, so reuse isn't guaranteed; removing leftovers on delivery stays available as a safety net if rehearsals still leave files behind. Cost: one research call per spec.

## D-063: The auditor sees the other units; a phase can be sent back at most 3 times
- **Date:** 2026-12-11
- **Milestone:** M5 (from the warehouse rehearsal)
- **Requirements:** A5, A7
- **Status:** Accepted

**Question:** In the rehearsal, the first delivery took 25 minutes instead of 4. The spec had two units: U1 the calculation, U2 the HTTP server, with the HTTP criteria. The auditor sweeping U1's tests got every PRD requirement but only U1's part of the spec, so it decided "nothing covers the HTTP layer" and blamed the spec. The architect resubmitted the same correct spec, and this repeated 22 times (3 more after the change request). Nothing stopped it, because the 3-failed-sweeps budget counts only sweeps of the phase being swept, and attempts before a reopen don't count.

**Decision:**
1. A sweep of one unit's tests also gets the other units (module, function, criteria and what they cite) as `other_units_not_under_review`, and the auditor's prompt says a requirement their criteria cover is covered.
2. A sweep may send the same earlier phase back at most 3 times (`REOPENS_PER_PHASE`), counted since the last change request. The next one stops the run with the reason ("the auditor and the architect keep disagreeing") and a next action, instead of looping.

**Rationale:** The owner approved both. The first removes this cause; the second bounds any other disagreement between the auditor and a phase, so a run always ends.

## D-064: Document the current security mechanisms; the OS-level sandbox is future work
- **Date:** 2026-12-11
- **Milestone:** M7
- **Requirements:** A10
- **Status:** Accepted

**Question:** M7 asked for the implementer's code to run in an isolated workspace, and for an attempt to read secrets to be blocked and logged. A full sandbox was estimated at about 24 hours (Seatbelt around `run_python`, `run_pytest` and the delivery check, failing closed, with a secret-probe demo). What do we claim now?

**Options considered:** (a) build the Seatbelt sandbox now; (b) document what exists, word the M7 items to match it exactly, and leave the sandbox as named future work (the owner's choice).

**Decision:** (b). Two reworded items are ticked:
1. Each expert works in its own folder: file tools are confined to it in code (realpath checks, D-014, D-016), and checks run in fresh copies, never in the user's directory.
2. Secrets are kept from the experts: `.env` is never copied (D-057) or readable through tools, `ANTHROPIC_API_KEY` is stripped from executed code (`minimal_env`), and refused tool reads are logged.

The OS-level sandbox stays unticked, as future work. The README's Security section lists the mechanisms and states the gap plainly.

**The gap:** code the experts write and run (`Toolbox.run_python`; `run_pytest` in both audits and in `check_delivered`) runs with the user's permissions. It could open a file by its full path, for example the project's `.env` from inside `.theseus/runs/…`, and it can use the network.

**Future work:** a per-run Seatbelt profile (`sandbox-exec`) around those three calls: deny by default; read the Python runtime, Theseus's site-packages and the one working folder; write only that folder; network only to loopback (generated tests start servers on localhost). Fail closed if the sandbox is unavailable. A spike on this Mac showed a denied read of a fake secret (EPERM), blocked external network, and pytest importing under the profile. Docker is the cross-platform alternative.

**Rationale:** The owner: the sandbox "just seems like a lot of work, and I think we can document maybe the current security mechanisms and check that off". The items are worded so nothing is overclaimed.
