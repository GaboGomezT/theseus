"""The M3 artifacts and the rules that accept them (D-036, D-038, D-039).

Each upstream expert hands in a structured artifact through a strict `submit` (D-038):
the researcher's findings and plan, the product analyst's requirements, the architect's
units and criteria. IDs chain them: a requirement cites findings (F → R), a criterion
cites requirements (R → C). The hand-in is the source of truth; Markdown is a view of it.

Acceptance is deterministic (D-039):
- V1 IDs are unique and carry the right prefix (F, R, U, C)
- V2 every citation names an ID that exists upstream
- V3 a finding's excerpt appears word for word in the file, or the snapshot of the page, it cites
- V4 units have valid, unique module and function names, and at least one criterion each
- V5 every requirement is cited by at least one criterion
Whether a citation is *faithful* is a judgment, left to the LLM auditor in M5.
"""

import re
from pathlib import Path

from pydantic import BaseModel

from harness.auditor import AuditResult
from harness.events import RunState, WebFetched

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class Source(BaseModel):
    location: str  # an input file's name, or a URL the researcher fetched with fetch_url (D-040)
    excerpt: str   # quoted word for word from that file or page (V3)

    @property
    def is_web(self) -> bool:
        return self.location.startswith(("http://", "https://"))


class Finding(BaseModel):
    id: str        # F1, F2, ...
    text: str
    source: Source


class Research(BaseModel):
    """The researcher's hand-in: what it found, and the plan the analyst builds on."""

    findings: list[Finding]
    plan: str


class Requirement(BaseModel):
    id: str        # R1, R2, ...
    text: str
    cites: list[str]  # finding IDs


class Prd(BaseModel):
    requirements: list[Requirement]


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


def _check_cites(items: list[Requirement] | list[SpecCriterion], known: set[str], upstream: str) -> list[str]:
    """V2: every item cites at least one upstream ID, and only IDs that exist."""
    problems = []
    for item in items:
        if not item.cites:
            problems.append(f"V2: {item.id} cites no {upstream}")
        for c in item.cites:
            if c not in known:
                problems.append(f"V2: {item.id} cites {c}, which is not in the {upstream}")
    return problems


def _result(problems: list[str], what: str) -> AuditResult:
    if not problems:
        return AuditResult(verdict="accept", evidence=[f"OK {what}: V1–V5 rules pass"])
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


def audit_research(research: Research, input_files: list[Path], snapshots: dict[str, list[Path]]) -> AuditResult:
    """V1 and V3: findings have valid IDs, and each excerpt is really in the file or page it cites.

    `snapshots` maps each URL fetched during the run to the stored text of that page (D-040):
    a web excerpt is checked against what the researcher read, never against the live site.
    """
    problems = _check_ids([f.id for f in research.findings], "F")
    if not research.findings:
        problems.append("V1: no findings were handed in")
    files = {p.name: p for p in input_files}
    for f in research.findings:
        where = f.source.location
        texts = snapshots.get(where, []) if f.source.is_web else [files[where]] if where in files else []
        if not texts:
            missing = "was not fetched during this run" if f.source.is_web else "is not an input file"
            problems.append(f"V3: {f.id} cites {where!r}, which {missing}")
        elif not f.source.excerpt.strip():
            problems.append(f"V3: {f.id} has an empty excerpt")
        elif not any(f.source.excerpt in path.read_text() for path in texts):
            problems.append(f"V3: {f.id}'s excerpt does not appear word for word in {where}")
    return _result(problems, "research")


def audit_prd(prd: Prd, research: Research) -> AuditResult:
    """V1 and V2: requirements have valid IDs and cite findings that exist."""
    problems = _check_ids([r.id for r in prd.requirements], "R")
    if not prd.requirements:
        problems.append("V1: no requirements were handed in")
    problems += _check_cites(prd.requirements, {f.id for f in research.findings}, "findings")
    return _result(problems, "PRD")


def audit_spec(spec: Spec, prd: Prd) -> AuditResult:
    """V1, V2, V4 and V5 on the architect's units and criteria."""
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
    return _result(problems, "spec")
