"""The auditor: deterministic checks that judge an expert's submission (D-013).

Part 1: auditing the test writer's suite with rules TS1–TS4 (D-009, D-022).
Part 2: running the accepted suite against the implementation, rules IM1–IM3 (D-011).

Every audit runs in a fresh copy (runs/<id>/audit/<task>-attempt-<n>/), so it can't change
the expert's folder and stays on disk exactly as judged. Test code is real Python, so pytest
runs in a separate process without secrets. Results come from pytest's JUnit XML report.
"""

import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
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
    classname: str = ""                       # pytest's module path, e.g. "test_inches" (D-060: who owns it)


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
            outcomes.append(TestOutcome(case.get("name"), "failed", message[0] if message else "",
                                        case.get("classname") or ""))
        elif case.find("skipped") is not None:
            outcomes.append(TestOutcome(case.get("name"), "skipped", classname=case.get("classname") or ""))
        else:
            outcomes.append(TestOutcome(case.get("name"), "passed", classname=case.get("classname") or ""))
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


def input_name(f: Path, root: Path | None) -> str:
    """An input file's name in an expert's folder: flat for a scenario, its path for a project (D-057)."""
    return str(f.relative_to(root)) if root else f.name


def copy_inputs(files: list[Path], root: Path | None, dest: Path) -> None:
    for f in files:
        target = dest / input_name(f, root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(f, target)


@dataclass
class EarlierSuite:
    """D-060: an accepted suite of a unit built before this one; it must keep passing."""

    path: str                 # where it lies in the audit copy (its delivery path)
    unit: str
    criteria: list[Criterion]

    def owns(self, classname: str) -> bool:
        module = self.path.removesuffix(".py").replace("/", ".")
        return classname == module or classname.startswith(module + ".")


def copy_base(base: list[tuple[str, Path]], dest: Path) -> None:
    """D-060: the accepted files of the units built before this one, at their delivery paths."""
    for path, source in base:
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target)


def audit_test_suite(
    source: Path,
    submitted: list[str],
    audit_dir: Path,
    input_files: list[Path],
    module: str,
    function: str,
    criteria: list[Criterion],
    input_root: Path | None = None,
    base: list[tuple[str, Path]] = (),
    reserved: dict[str, str] | None = None,
) -> AuditResult:
    """Apply TS1–TS4 to the test writer's submission (D-022). `base`: the earlier units' accepted files;
    `reserved`: their suites' paths → unit, which this suite must not replace (D-060)."""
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
    for name in submitted:  # D-060: an earlier unit's suite stays as it was accepted
        if Path(name).name in (reserved or {}):
            problems.append(f"TS1: {Path(name).name} is the accepted suite of {reserved[Path(name).name]}, "
                            f"built before your unit; name your test file differently")
    if problems:
        return _reject(problems)

    # ---- Fresh copy: submitted tests + input files + the stub (D-022)
    if audit_dir.exists():
        shutil.rmtree(audit_dir)
    audit_dir.mkdir(parents=True)
    files = []
    if input_root:  # D-057: a project's files first, so the submission wins where it edits one
        copy_inputs(input_files, input_root, audit_dir)
    copy_base(list(base), audit_dir)
    for name in submitted:
        target = audit_dir / Path(name).name
        shutil.copy(source / name, target)
        files.append(target.name)
    if not input_root:
        copy_inputs(input_files, input_root, audit_dir)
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

    # TODO(D-024, D-013): when the auditor gets its LLM part, add a rule that each test depends only
    # on its own criterion (e.g. a C4 sorting test must not use inputs that C2 changes). Not checkable
    # deterministically; the test writer's prompt asks for it, but nothing verifies it yet.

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


# ---------- Part 2: the implementation ----------


def audit_implementation(
    source: Path,
    submitted: list[str],
    suite_dir: Path,
    suite_files: list[str],
    audit_dir: Path,
    input_files: list[Path],
    module: str,
    criteria: list[Criterion],
    tamper: Callable[[Path], None] | None = None,
    input_root: Path | None = None,
    base: list[tuple[str, Path]] = (),
    earlier: list[EarlierSuite] = (),
) -> AuditResult:
    """Run the accepted, hidden test suite against the implementer's submission (D-011).

    D-060: the audit copy also holds the accepted files of the units built before this one (`base`), and
    their suites (`earlier`) run too: this unit may build on their code, but must not break it. The
    copy is then the combined project so far, exactly as it will be delivered.

    `tamper` is a fault hook (D-025): it may change the audit copy before the tests run.
    It never touches the implementer's own folder.

    The evidence keeps everything (failing tests, assertion messages) for people;
    the feedback names only the failing criteria, never the tests (D-011).
    """
    text_of = {c.id: c.text for c in criteria}
    all_ids = [c.id for c in criteria]

    def reject(evidence: list[str], failed: list[str], detail: str = "") -> AuditResult:
        lines = [f"- {i}: {text_of[i]}" for i in failed]
        feedback = "Your implementation does not meet these criteria:\n" + "\n".join(lines)
        if detail:
            feedback = f"{detail}\n\n{feedback}"
        return AuditResult(verdict="reject", evidence=evidence, failed_criteria=failed, feedback=feedback)

    # ---- IM1: the submitted files exist inside the workspace, and the interface's module is among them
    source = source.resolve()
    problems = []
    for name in submitted:
        path = (source / name).resolve()
        if not path.is_relative_to(source):
            problems.append(f"IM1: {name} is outside your workspace")
        elif not path.is_file():
            problems.append(f"IM1: {name} does not exist")
    if module not in [Path(n).name for n in submitted]:
        problems.append(f"IM1: {module} was not submitted")
    if problems:
        return reject(problems, all_ids, detail="\n".join(problems))

    # ---- Fresh copy: the implementation + the accepted suite + pristine input files
    # Input files are copied from the scenario, not from the workspace: edits to the data don't count.
    # D-057: in a project run the inputs are the user's own code, which the implementer may edit and hand
    # in; there, the project goes first and the submitted files win, so the audit tests what accept writes.
    if audit_dir.exists():
        shutil.rmtree(audit_dir)
    audit_dir.mkdir(parents=True)
    if input_root:
        copy_inputs(input_files, input_root, audit_dir)
    copy_base(list(base), audit_dir)
    for name in submitted:
        target = audit_dir / (name if input_root else Path(name).name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source / name, target)
    if not input_root:
        copy_inputs(input_files, input_root, audit_dir)
    for name in suite_files:
        shutil.copy(suite_dir / name, audit_dir / name)

    if tamper:
        tamper(audit_dir)

    run = run_pytest(audit_dir, suite_files + [e.path for e in earlier])

    # ---- IM2: the tests could run against the implementation (e.g. the module imports)
    if run.exit_code not in (0, 1) or not run.outcomes:
        # Show only the error itself (pytest's last "E " line): the full output could reveal the hidden tests.
        errors = [line[1:].strip() for line in run.output.splitlines() if line.startswith("E ")]
        last = errors[-1] if errors else "the test run failed before any test could run"
        return reject(
            [f"IM2: the tests could not run against the implementation:\n{_tail(run.output)}"],
            all_ids,
            detail=f"Your module could not be loaded or run: {last}",
        )

    # ---- IM3: every test passes; failures are mapped back to criteria (D-019 names)
    evidence, failed, broken = [], [], []
    for o in run.outcomes:
        owner = next((e for e in earlier if e.owns(o.classname)), None)
        if owner and o.outcome != "passed":  # D-060: a unit built before this one no longer works
            evidence.append(f"IM4: {owner.unit} {o.name} {o.outcome.upper()}: {o.message}")
            broken.append(f"- {owner.unit}: {o.name}: {o.message}")
        elif o.outcome != "passed":
            evidence.append(f"IM3: {o.name} {o.outcome.upper()}: {o.message}")
            match = TEST_NAME.match(o.name)
            if match and match.group(1) in text_of and match.group(1) not in failed:
                failed.append(match.group(1))
    passed = sum(o.outcome == "passed" for o in run.outcomes)
    if broken and not failed and len(broken) == len(evidence):  # only earlier units broke
        evidence.append(f"IM3: {passed}/{len(run.outcomes)} tests passed")
        return AuditResult(verdict="reject", evidence=evidence, failed_criteria=[], feedback=(
            "Your files break units that were accepted before yours; their tests must keep passing. "
            "Build on their code without changing what it does:\n" + "\n".join(broken)))
    if failed or evidence:
        evidence.append(f"IM3: {passed}/{len(run.outcomes)} tests passed")
        result = reject(evidence, sorted(failed) or all_ids)
        if broken:
            result.feedback += ("\n\nYour files also break units accepted before yours; their tests must keep "
                                "passing:\n" + "\n".join(broken))
        return result
    with_earlier = f" (with {len(earlier)} earlier unit suite{'s' if len(earlier) != 1 else ''})" if earlier else ""
    return AuditResult(
        verdict="accept",
        evidence=[f"OK IM1: {', '.join(submitted)} submitted", f"OK IM3: all {passed} tests passed{with_earlier}"],
    )
