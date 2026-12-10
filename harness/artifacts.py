"""The M3 artifacts and the rules that accept them (D-038, D-039, D-043, D-047, D-050, D-052).

Each expert hands in a structured artifact through a strict `submit` (D-038):
a researcher answers one delegated question with findings; the product analyst hands in the PRD;
the architect hands in the spec. Findings from every accepted research call form the run's
ledger, numbered run-wide (F1, F2, ...), and IDs chain the rest, F → S → R → C: a scope item cites
findings, a requirement cites in-scope items or findings, a criterion cites requirements.
The hand-in is the source of truth; Markdown is a view of it.

Acceptance is deterministic (D-039, D-043, D-052):
- V1 IDs are unique and carry the right prefix (F, S, Q, R, U, C)
- V2 every citation names an ID that exists upstream (a requirement may not cite out-of-scope items)
- V3 a finding's excerpt appears word for word in the file, or the snapshot of the page, it cites
- V4 units have valid, unique module and function names, and at least one criterion each
- V5 every requirement is cited by at least one criterion
- V6 every in-scope item is cited by at least one requirement
- V7 no question in the PRD is unresolved: each has a resolution and the requirements that encode it
- V8 the spec has a unit with the public module and function the task names (D-050)
Whether a citation is *faithful* is a judgment, left to the auditor agent's sweep (D-054); its
verdict is itself checked by a rule (V9: problems name IDs that exist, in phases it may blame).
"""

import re
from pathlib import Path

from typing import Literal

from pydantic import BaseModel

from harness.auditor import AuditResult
from harness.events import RunState, WebFetched

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# ---------- Research: one delegated question (D-051, D-052) ----------


class Source(BaseModel):
    location: str  # an input file or existing-code path, or a URL the researcher fetched with fetch_url (D-040)
    excerpt: str   # quoted word for word from that file or page (V3)

    @property
    def is_web(self) -> bool:
        return self.location.startswith(("http://", "https://"))


class Finding(BaseModel):
    id: str        # F1, F2, ... (local to one hand-in; the ledger renumbers them run-wide)
    text: str
    source: Source


class ResearchAnswer(BaseModel):
    """A researcher's hand-in: the answer to the question it was asked, and the evidence for it."""

    answer: str    # says so if something couldn't be found
    findings: list[Finding]


class LedgerEntry(BaseModel):
    """One finding in the run's ledger, with where it came from (D-052)."""

    finding: Finding           # with its run-wide ID
    task_id: str               # the research sub-task that found it, e.g. "T1.R2"
    local_id: str              # its ID in that hand-in
    question: str


def ledger(run: RunState) -> list[LedgerEntry]:
    """Every finding of every accepted research call, numbered run-wide in the order the calls were
    made. Rebuilt from the log, so it survives a resume (D-029)."""
    entries: list[LedgerEntry] = []
    for task in run.tasks.values():
        if task.expert != "researcher" or task.status != "accepted":
            continue
        a = next(a for a in task.attempts if a.audit and a.audit.verdict == "accept")
        for f in ResearchAnswer.model_validate(a.submission).findings:
            numbered = f.model_copy(update={"id": f"F{len(entries) + 1}"})
            entries.append(LedgerEntry(finding=numbered, task_id=task.task_id, local_id=f.id, question=task.goal))
    return entries


def findings_of(run: RunState, task_id: str) -> list[Finding]:
    """One research call's findings, with their ledger IDs: what the caller gets back."""
    return [e.finding for e in ledger(run) if e.task_id == task_id]


# ---------- PRD (D-043, D-047, D-052) ----------


class ScopeItem(BaseModel):
    id: str        # S1, S2, ... unique across in_scope and out_of_scope
    text: str
    cites: list[str]  # ledger finding IDs, where they apply (may be empty)


class Requirement(BaseModel):
    id: str        # R1, R2, ...
    text: str
    cites: list[str]  # in-scope item IDs and ledger finding IDs
    rationale: str


class PrdQuestion(BaseModel):
    """A question the analyst raised and resolved (V7). The human confirms or overturns the
    resolution at the review gate (D-047); until M6 the gate approves it automatically."""

    id: str                  # Q1, Q2, ...
    text: str
    resolution: str          # the answer: from research, or a stated assumption
    requirements: list[str]  # R IDs that encode the resolution


class Prd(BaseModel):
    goal: str
    in_scope: list[ScopeItem]     # each must be covered by a requirement (V6)
    out_of_scope: list[ScopeItem]
    requirements: list[Requirement]
    open_questions: list[PrdQuestion]


# ---------- Spec (D-037, D-038, D-050) ----------


class SpecCriterion(BaseModel):
    id: str        # C1, C2, ... unique across the whole spec
    text: str
    cites: list[str]  # requirement IDs


class Unit(BaseModel):
    """One piece of implementation; becomes a test-writer + implementer pair (D-037)."""

    id: str        # U1, U2, ...
    module: str    # e.g. "orders_api" (the file is orders_api.py)
    function: str
    signature: str
    criteria: list[SpecCriterion]


class Spec(BaseModel):
    units: list[Unit]


# ---------- Rules ----------


def _check_ids(ids: list[str], prefix: str) -> list[str]:
    """V1: unique, and of the form <prefix><number>."""
    problems = [f"V1: {i!r} is not a valid {prefix} ID (expected {prefix}1, {prefix}2, ...)"
                for i in ids if not re.fullmatch(rf"{prefix}[1-9][0-9]*", i)]
    seen: set[str] = set()
    for i in ids:
        if i in seen:
            problems.append(f"V1: {i} is used more than once")
        seen.add(i)
    return problems


def _check_cites(items: list[ScopeItem] | list[Requirement] | list[SpecCriterion], known: set[str], upstream: str,
                 optional: bool = False) -> list[str]:
    """V2: every item cites at least one upstream ID, and only IDs that exist."""
    problems = []
    for item in items:
        if not item.cites and not optional:
            problems.append(f"V2: {item.id} cites no {upstream}")
        for c in item.cites:
            if c not in known:
                problems.append(f"V2: {item.id} cites {c}, which is not in the {upstream}")
    return problems


def _result(problems: list[str], what: str) -> AuditResult:
    if not problems:
        return AuditResult(verdict="accept", evidence=[f"OK {what}: every rule passes"])
    return AuditResult(
        verdict="reject",
        evidence=problems,
        feedback=f"Your {what} was rejected:\n" + "\n".join(f"- {p}" for p in problems),
    )


def web_snapshots(run: RunState, web_dir: Path) -> dict[str, list[Path]]:
    """Every page fetched during the run, from the log (D-040), so it survives a resume (D-029).

    A URL fetched more than once can have several snapshots; an excerpt may quote any of them.
    """
    found: dict[str, list[Path]] = {}
    for task in run.tasks.values():
        for a in task.attempts:
            for s in a.steps:
                if isinstance(s, WebFetched):
                    found.setdefault(s.url, []).append(web_dir / f"{s.sha256}.txt")
    return found


def audit_research(answer: ResearchAnswer, sources: dict[str, Path], snapshots: dict[str, list[Path]]) -> AuditResult:
    """V1 and V3 on one research hand-in: each excerpt is really in the file or page it cites.

    `sources` maps each readable file's name (as the researcher sees it) to the original;
    `snapshots` maps each URL fetched during the run to the stored text of that page (D-040):
    a web excerpt is checked against what the researcher read, never against the live site.
    """
    problems = _check_ids([f.id for f in answer.findings], "F")
    if not answer.answer.strip():
        problems.append("V1: the answer is empty")
    for f in answer.findings:
        where = f.source.location
        texts = snapshots.get(where, []) if f.source.is_web else [sources[where]] if where in sources else []
        if not texts:
            missing = "was not fetched during this run" if f.source.is_web else "is not a file you can read"
            problems.append(f"V3: {f.id} cites {where!r}, which {missing}")
        elif not f.source.excerpt.strip():
            problems.append(f"V3: {f.id} has an empty excerpt")
        elif not any(f.source.excerpt in path.read_text() for path in texts):
            problems.append(f"V3: {f.id}'s excerpt does not appear word for word in {where}")
    return _result(problems, "research")


def audit_prd(prd: Prd, findings: list[Finding]) -> AuditResult:
    """V1, V2, V6 and V7 on the PRD, against the run's ledger of findings."""
    scope = prd.in_scope + prd.out_of_scope
    problems = (_check_ids([i.id for i in scope], "S") + _check_ids([r.id for r in prd.requirements], "R")
                + _check_ids([q.id for q in prd.open_questions], "Q"))
    if not prd.in_scope:
        problems.append("V1: nothing is in scope")
    if not prd.requirements:
        problems.append("V1: no requirements were handed in")
    known_findings = {f.id for f in findings}
    problems += _check_cites(scope, known_findings, "findings", optional=True)
    in_scope = {i.id for i in prd.in_scope}
    problems += _check_cites(prd.requirements, in_scope | known_findings, "in-scope items or findings")

    # V6: nothing in scope is left without a requirement
    cited = {c for r in prd.requirements for c in r.cites}
    for item in prd.in_scope:
        if item.id not in cited:
            problems.append(f"V6: {item.id} is not covered by any requirement ({item.text})")

    # V7: no question reaches the architect unresolved, and each resolution is written down as requirements
    requirements = {r.id for r in prd.requirements}
    for q in prd.open_questions:
        if not q.resolution.strip():
            problems.append(f"V7: {q.id} is unresolved: research it or state an assumption ({q.text})")
        elif not q.requirements:
            problems.append(f"V7: {q.id} is resolved, but no requirement encodes the resolution")
        for r in q.requirements:
            if r not in requirements:
                problems.append(f"V7: {q.id} lists {r}, which is not in the PRD")
    return _result(problems, "PRD")


def audit_spec(spec: Spec, prd: Prd, interface: tuple[str, str] | None = None) -> AuditResult:
    """V1, V2, V4, V5 and V8 on the architect's units and criteria.

    `interface` is the task's public (module, function), e.g. ("filter_orders", "filter_orders").
    """
    criteria = [c for u in spec.units for c in u.criteria]
    problems = _check_ids([u.id for u in spec.units], "U") + _check_ids([c.id for c in criteria], "C")
    if not spec.units:
        problems.append("V4: no units were handed in")
    problems += _check_cites(criteria, {r.id for r in prd.requirements}, "PRD")

    # V4: each unit can become its own module, function and test suite
    modules: set[str] = set()
    for u in spec.units:
        if not IDENTIFIER.match(u.module):
            problems.append(f"V4: {u.id}'s module {u.module!r} is not a valid Python module name")
        elif u.module in modules:
            problems.append(f"V4: module {u.module!r} is used by more than one unit")
        modules.add(u.module)
        if not IDENTIFIER.match(u.function):
            problems.append(f"V4: {u.id}'s function {u.function!r} is not a valid Python name")
        if not u.criteria:
            problems.append(f"V4: {u.id} has no criteria")

    # V5: no requirement disappears between the PRD and the spec
    cited = {c for crit in criteria for c in crit.cites}
    for r in prd.requirements:
        if r.id not in cited:
            problems.append(f"V5: {r.id} is not covered by any criterion ({r.text})")

    # V8: the contract the task names is the one that gets built (D-050)
    if interface and not any((u.module, u.function) == interface for u in spec.units):
        module, function = interface
        problems.append(f"V8: no unit implements the task's public interface: function {function!r} "
                        f"in module {module!r}")
    return _result(problems, "spec")


# ---------- The auditor's sweep verdict (D-054) ----------

PHASES = ["prd", "spec", "tests"]  # in flow order: a problem is blamed on the earliest phase at fault


class SweepProblem(BaseModel):
    phase: Literal["prd", "spec", "tests"]  # the earliest phase at fault
    ids: list[str]                          # the items involved, e.g. ["C5", "R3"]
    problem: str
    fix: str                                # what that phase must do about it


class SweepVerdict(BaseModel):
    verdict: Literal["pass", "fail"]
    problems: list[SweepProblem]
    summary: str


def audit_sweep(v: SweepVerdict, phases: list[str], known: set[str]) -> AuditResult:
    """V9: a verdict is usable: fail has problems and pass has none; each names IDs that exist,
    and blames a phase this sweep may blame (the swept phase or an earlier one)."""
    problems = []
    if v.verdict == "fail" and not v.problems:
        problems.append("V9: a fail verdict names no problem")
    if v.verdict == "pass" and v.problems:
        problems.append("V9: a pass verdict lists problems; fail if any of them matters, else drop them")
    for i, p in enumerate(v.problems, 1):
        if p.phase not in phases:
            problems.append(f"V9: problem {i} blames {p.phase!r}, which this sweep can't: choose from {phases}")
        if not p.ids:
            problems.append(f"V9: problem {i} names no ID")
        unknown = [x for x in p.ids if x not in known]
        if unknown:
            problems.append(f"V9: problem {i} names {', '.join(unknown)}, which aren't in what you reviewed")
    return _result(problems, "verdict")


# ---------- Markdown views (D-038: the hand-in is the source of truth; these are for people) ----------


def _cites(ids: list[str]) -> str:
    return f" [{', '.join(ids)}]" if ids else ""


def render_research(entries: list[LedgerEntry]) -> str:
    """The run's findings ledger: every verified fact, the call that found it, and its quote."""
    lines = ["# Research ledger"]
    question = None
    for e in entries:
        if e.question != question:
            question = e.question
            lines += ["", f"## {e.task_id}: {question}"]
        f = e.finding
        lines += [f"- **{f.id}** {f.text}", f"  > {f.source.excerpt}", f"  — {f.source.location}"]
    return "\n".join(lines) + "\n"


def render_prd(prd: Prd, review: str | None = None) -> str:
    lines = ["# PRD (draft)", ""]
    if review:
        lines += [f"*{review}*", ""]
    lines += [f"**Goal:** {prd.goal}", "", "## In scope"]
    lines += [f"- **{i.id}** {i.text}{_cites(i.cites)}" for i in prd.in_scope]
    lines += ["", "## Out of scope"] + [f"- **{i.id}** {i.text}{_cites(i.cites)}" for i in prd.out_of_scope]
    lines += ["", "## Requirements"]
    for r in prd.requirements:
        lines += [f"- **{r.id}** {r.text}{_cites(r.cites)}", f"  - why: {r.rationale}"]
    lines += ["", "## Questions resolved (for the reviewer to confirm)"]
    for q in prd.open_questions:
        lines += [f"- **{q.id}** {q.text}", f"  - resolved: {q.resolution}{_cites(q.requirements)}"]
    return "\n".join(lines) + "\n"


def render_spec(spec: Spec) -> str:
    lines = ["# Spec"]
    for u in spec.units:
        lines += ["", f"## {u.id}: `{u.module}.{u.function}`", "", f"`{u.signature}`", ""]
        lines += [f"- **{c.id}** {c.text}{_cites(c.cites)}" for c in u.criteria]
    return "\n".join(lines) + "\n"
