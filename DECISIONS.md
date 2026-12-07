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
