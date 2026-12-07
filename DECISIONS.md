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
