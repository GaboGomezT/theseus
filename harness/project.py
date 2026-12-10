"""The user's project directory (D-057): what a run reads from it, and what it writes back.

A run never works in the project itself. It reads a filtered copy of it (the researchers, test
writers and implementers get one; secrets and tool folders are left out), records each file's
hash when it starts, and keeps its own record in `.theseus/runs/<run_id>/`. Only when the user
accepts the result are the accepted files written into the project; a file that changed since
the run read it is a conflict the user must confirm.
"""

from dataclasses import dataclass
from pathlib import Path

from harness import events as ev
from harness.tools import sha256

STATE_DIR = ".theseus"
SKIP_DIRS = {".git", STATE_DIR, ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache",
             ".ruff_cache", ".idea", ".vscode", "dist", "build", ".tox"}
MAX_FILE_BYTES = 1_000_000
MAX_FILES = 300


def runs_root(project: Path) -> Path:
    """Where a project's runs are recorded. Ignored by git, so the record never lands in a commit."""
    root = project / STATE_DIR
    root.mkdir(exist_ok=True)
    (root / ".gitignore").write_text("*\n")
    return root / "runs"


def is_secret(name: str) -> bool:
    return name == ".env" or name.startswith(".env.") or name.endswith((".pem", ".key"))


def project_files(project: Path) -> list[Path]:
    """The files a run may read, in a stable order: no secrets, tool folders or large files."""
    found: list[Path] = []
    for path in sorted(project.rglob("*")):
        rel = path.relative_to(project)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]) or rel.parts[0] in SKIP_DIRS:
            continue
        if path.is_file() and not path.is_symlink() and not is_secret(path.name) \
                and path.stat().st_size <= MAX_FILE_BYTES:
            found.append(path)
            if len(found) == MAX_FILES:
                break
    return found


def hashes(project: Path, files: list[Path]) -> dict[str, str]:
    return {str(f.relative_to(project)): sha256(f.read_text(errors="replace")) for f in files}


@dataclass
class Write:
    path: str          # relative to the project
    source: Path       # the accepted file in the run's record
    status: str        # "new", "changed" or "same"
    conflict: bool     # the project's file changed since the run read it


@dataclass
class Output:
    """One accepted unit file, at the path it is delivered to."""

    path: str
    source: Path
    task_id: str
    unit: str
    expert: str


def unit_outputs(run: ev.RunState, run_dir: Path, flat: bool = False, before: str | None = None) -> list[Output]:
    """D-060: every live accepted unit's files, in build order. Each unit builds on the ones before it, so
    where two write the same path, the later one's file is the one it was audited with, and delivered.
    `before`: only the units built before that one. `flat`: scenario runs keep only file names."""
    order: list[str] = []
    for t in run.tasks.values():
        if t.unit and t.status != "superseded" and t.unit not in order:
            order.append(t.unit)
    if before is not None:
        order = order[:order.index(before)] if before in order else order
    out = []
    for unit in order:
        for t in run.tasks.values():
            if t.unit != unit or t.status != "accepted" or t.expert not in ("test_writer", "implementer"):
                continue
            a = [a for a in t.attempts if a.audit and a.audit.verdict == "accept"][-1]
            folder = run_dir / (t.folder or f"{t.unit}/{'tests' if t.expert == 'test_writer' else 'workspace'}")
            for name in (a.submission or {}).get("files", []):
                out.append(Output(Path(name).name if flat else name, folder / name, t.task_id, unit, t.expert))
    return out


def result_plan(run: ev.RunState, run_dir: Path, project: Path) -> list[Write]:
    """What accepting the result would write: every live accepted test suite and implementation.
    A file counts as the user's edit if it differs from what the run read and from what an earlier
    accept of this run wrote."""
    read = dict(run.project_files or {})
    for w in run.written:
        read |= w.hashes
    final: dict[str, Path] = {}
    for o in unit_outputs(run, run_dir):  # D-060: a later unit's file is the one the combined audit used
        final[o.path] = o.source
    plan: list[Write] = []
    for name, source in final.items():
        dest = project / name
        new = source.read_text()
        if not dest.exists():
            status, conflict = "new", name in read
        else:
            current = dest.read_text(errors="replace")
            status = "same" if current == new else "changed"
            conflict = status == "changed" and read.get(name) != sha256(current)
        plan.append(Write(name, source, status, conflict))
    return plan


def check_delivered(run: ev.RunState, run_dir: Path, project: Path, scratch: Path) -> str:
    """D-060: run every accepted suite against the project as it is now, in a copy (pytest never runs
    in the user's directory). Used when files were held back, so the delivery isn't the audited set."""
    from harness.auditor import run_pytest  # the auditor's pytest runner, without secrets
    import shutil
    if scratch.exists():
        shutil.rmtree(scratch)
    scratch.mkdir(parents=True)
    for f in project_files(project):
        target = scratch / f.relative_to(project)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(f, target)
    suites = sorted({o.path for o in unit_outputs(run, run_dir) if o.expert == "test_writer"})
    result = run_pytest(scratch, suites)
    failed = [f"{o.name}: {o.message}" for o in result.outcomes if o.outcome != "passed"]
    if result.outcomes and not failed:
        return f"all {len(result.outcomes)} tests of the accepted suites pass against your directory as it is now"
    if not result.outcomes:
        return "the accepted suites could not run against your directory as it is now"
    return (f"{len(failed)} of {len(result.outcomes)} tests of the accepted suites fail against your directory "
            f"as it is now: " + "; ".join(failed[:5]))


def render_plan(plan: list[Write]) -> str:
    if not plan:
        return "Nothing to write."
    lines = []
    for w in plan:
        flag = " ⚠ CONFLICT: changed in the project since the run read it" if w.conflict else ""
        lines.append(f"- {w.path} ({w.status}){flag}")
    return "\n".join(lines)


def write_result(plan: list[Write], project: Path) -> dict[str, str]:
    """Write the plan's new and changed files; returns each written path's hash."""
    written = {}
    for w in plan:
        if w.status == "same":
            continue
        dest = project / w.path
        dest.parent.mkdir(parents=True, exist_ok=True)
        text = w.source.read_text()
        dest.write_text(text)
        written[w.path] = sha256(text)
    return written
