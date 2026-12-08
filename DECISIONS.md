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
- **Status:** Accepted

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
