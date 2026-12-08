"""The auditor: deterministic checks that judge an expert's submission (D-013).

Part 1 (this chunk): auditing the test writer's suite with rules TS1–TS4 (D-009, D-022).
Part 2 (next chunk): running the accepted suite against the implementation.

Every audit runs in a fresh copy (runs/<id>/audit/<task>-attempt-<n>/), so it can't change
the expert's folder and stays on disk exactly as judged. Test code is real Python, so pytest
runs in a separate process without secrets. Results come from pytest's JUnit XML report.
"""

import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from harness.events import Criterion, TestCase
from harness.tools import minimal_env

PYTEST_TIMEOUT_S = 60
REPORT = "report.xml"
TEST_NAME = re.compile(r"^test_([A-Za-z0-9]+)_")  # D-019: test_<criterion id>_...


@dataclass
class AuditResult:
    verdict: Literal["accept", "reject"]
    evidence: list[str]                       # full detail, for people (D-011)
    failed_criteria: list[str] = field(default_factory=list)
    feedback: str = ""                        # what goes into the expert's retry brief
    tests: list[TestCase] = field(default_factory=list)  # what pytest collected (for tests_written)


@dataclass
class TestOutcome:
    name: str                                 # e.g. "test_C2_paid_includes_legacy_P" or "...[param]"
    outcome: Literal["passed", "failed", "skipped"]
    message: str = ""


@dataclass
class PytestRun:
    exit_code: int
    output: str                               # pytest's terminal output (for evidence when it breaks)
    outcomes: list[TestOutcome]


def stub_source(function: str) -> str:
    """A function that does nothing useful: every meaningful test must fail against it (D-022)."""
    return f"def {function}(*args, **kwargs):\n    raise NotImplementedError\n"


def run_pytest(folder: Path, test_files: list[str]) -> PytestRun:
    """Run the given test files in `folder`, in a separate process without secrets."""
    (folder / "pytest.ini").write_text("[pytest]\n")  # this folder is the rootdir: ignore the project's config
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junit-xml={REPORT}", *test_files],
            cwd=folder, env=minimal_env(), capture_output=True, text=True, timeout=PYTEST_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return PytestRun(exit_code=-1, output=f"pytest timed out after {PYTEST_TIMEOUT_S}s", outcomes=[])
    return PytestRun(proc.returncode, (proc.stdout + proc.stderr).strip(), _read_report(folder / REPORT))


def _read_report(path: Path) -> list[TestOutcome]:
    if not path.exists():
        return []
    outcomes = []
    for case in ET.parse(path).getroot().iter("testcase"):
        problem = case.find("failure")
        if problem is None:
            problem = case.find("error")
        if problem is not None:
            message = (problem.get("message") or problem.text or "").strip().splitlines()
            outcomes.append(TestOutcome(case.get("name"), "failed", message[0] if message else ""))
        elif case.find("skipped") is not None:
            outcomes.append(TestOutcome(case.get("name"), "skipped"))
        else:
            outcomes.append(TestOutcome(case.get("name"), "passed"))
    return outcomes


def _base_name(test_name: str) -> str:
    return test_name.split("[", 1)[0]  # drop a parametrize suffix


def _tail(text: str, lines: int = 15) -> str:
    return "\n".join(text.splitlines()[-lines:])


def _reject(evidence: list[str], failed_criteria: list[str] | None = None, tests=None) -> AuditResult:
    failures = [e for e in evidence if not e.startswith("OK ")]
    return AuditResult(
        verdict="reject",
        evidence=evidence,
        failed_criteria=sorted(set(failed_criteria or [])),
        feedback="Your test suite was rejected:\n" + "\n".join(f"- {f}" for f in failures),
        tests=tests or [],
    )


def audit_test_suite(
    source: Path,
    submitted: list[str],
    audit_dir: Path,
    input_files: list[Path],
    module: str,
    function: str,
    criteria: list[Criterion],
) -> AuditResult:
    """Apply TS1–TS4 to the test writer's submission (D-022)."""
    ids = [c.id for c in criteria]

    # ---- TS1 (files): submitted files exist inside the expert's folder and are test_*.py
    source = source.resolve()
    problems = []
    for name in submitted:
        path = (source / name).resolve()
        if not path.is_relative_to(source):
            problems.append(f"TS1: {name} is outside your workspace")
        elif not (path.name.startswith("test_") and path.suffix == ".py"):
            problems.append(f"TS1: {name} is not named test_*.py")
        elif not path.is_file():
            problems.append(f"TS1: {name} does not exist")
    if not submitted:
        problems.append("TS1: no test files were submitted")
    if problems:
        return _reject(problems)

    # ---- Fresh copy: submitted tests + input files + the stub (D-022)
    if audit_dir.exists():
        shutil.rmtree(audit_dir)
    audit_dir.mkdir(parents=True)
    files = []
    for name in submitted:
        target = audit_dir / Path(name).name
        shutil.copy(source / name, target)
        files.append(target.name)
    for f in input_files:
        shutil.copy(f, audit_dir / f.name)
    (audit_dir / module).write_text(stub_source(function))

    run = run_pytest(audit_dir, files)

    # ---- TS1 (loading): pytest could import and collect the tests
    # Exit codes: 0 all passed, 1 some failed, 5 nothing collected, anything else = broken run.
    if run.exit_code not in (0, 1, 5):
        return _reject([f"TS1: the test files could not be loaded:\n{_tail(run.output)}"])
    if not run.outcomes:
        return _reject(["TS1: no tests were collected"], failed_criteria=ids)

    tests, evidence, failed = [], [], []

    # ---- TS2: every test is tagged with a criterion of this task
    for o in run.outcomes:
        match = TEST_NAME.match(o.name)
        if not match or match.group(1) not in ids:
            evidence.append(f"TS2: {o.name} does not start with test_<criterion id>_ for one of {', '.join(ids)}")
        else:
            tests.append(TestCase(name=o.name, criterion=match.group(1)))
    if not any(e.startswith("TS2") for e in evidence):
        evidence.append(f"OK TS2: all {len(run.outcomes)} tests carry a valid criterion id")

    # ---- TS3: every criterion has at least one test
    covered = {t.criterion for t in tests}
    missing = [i for i in ids if i not in covered]
    for i in missing:
        evidence.append(f"TS3: {i} has no test")
    failed += missing
    if not missing:
        evidence.append(f"OK TS3: every criterion has a test ({', '.join(ids)})")

    # ---- TS4: every test fails against the stub
    criterion_of = {t.name: t.criterion for t in tests}
    useless = [o for o in run.outcomes if o.outcome != "failed"]
    for o in useless:
        evidence.append(f"TS4: {o.name} {o.outcome} against an empty stub, so it proves nothing")
        if o.name in criterion_of:
            failed.append(criterion_of[o.name])
    if not useless:
        evidence.append(f"OK TS4: all {len(run.outcomes)} tests fail against the stub")

    if any(not e.startswith("OK ") for e in evidence):
        return _reject(evidence, failed, tests)
    return AuditResult(verdict="accept", evidence=[f"OK TS1: {len(files)} file(s) loaded"] + evidence, tests=tests)
