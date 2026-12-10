"""Compare a finished run with a scenario variant's `expected` outcome (D-018).

Checks the harness's decisions only (how tasks and the run ended, which criterion the
first rejection named, which staged failures fired and how they were logged), never the
model's wording.
"""

import json
import subprocess
import sys
from pathlib import Path

from harness.events import ApiRetry, ModelTurn, RunState, ToolCall
from harness.tools import minimal_env


def query_problems(state: RunState, run_dir: Path, query: dict) -> list[str]:
    """D-053: call the generated function and check the result, e.g. "paid" must include orders 4 and 9.

    Runs in the implementer's own folder, in a separate process without secrets, as the audits do.
    """
    impl = next((t for t in reversed(state.tasks.values()) if t.expert == "implementer" and t.status == "accepted"),
                None)
    if impl is None:
        return ["query: no accepted implementer to query"]
    folder = run_dir / (impl.folder or (f"{impl.unit}/workspace" if impl.unit else "workspace"))
    module = Path(impl.module or "").stem
    kwargs = query.get("kwargs", {})
    call = f"{impl.function}({query['arg']!r}" + "".join(f", {k}={v!r}" for k, v in kwargs.items()) + ")"
    code = (f"import json; from {module} import {impl.function} as f; "
            f"print(json.dumps([o['id'] for o in f({query['arg']!r}, **{kwargs!r})]))")
    done = subprocess.run([sys.executable, "-c", code], cwd=folder, capture_output=True, text=True, timeout=30,
                          env=minimal_env())
    if done.returncode != 0:
        return [f"query: {call} failed: {done.stderr.strip().splitlines()[-1:]}"]
    ids = json.loads(done.stdout)
    missing = [i for i in query.get("includes_ids", []) if i not in ids]
    if missing:
        return [f"query: {call} returned ids {ids}, missing {missing}"]
    if "equals_ids" in query and sorted(ids) != sorted(query["equals_ids"]):
        return [f"query: {call} returned ids {ids}, expected {query['equals_ids']}"]
    return []


def check(state: RunState, expected: dict, run_dir: Path | None = None) -> list[str]:
    """Return what doesn't match; an empty list means the run behaved as expected."""
    problems = []
    if "query" in expected:
        problems += (query_problems(state, run_dir, expected["query"]) if run_dir
                     else ["query: the check needs the run's folder"])
    if state.status != expected["run_status"]:
        problems.append(f"run status is {state.status!r}, expected {expected['run_status']!r}")

    # D-030: staged failures must fire, and be logged as D-028 says.
    attempts = [a for t in state.tasks.values() for a in t.attempts]
    fired = {f.fault for a in attempts for f in a.faults}
    for fault in expected.get("faults_fired", []):
        if fault not in fired:
            problems.append(f"fault {fault} never fired")
    steps = [s for a in attempts for s in a.steps]
    if "tool_error_traceback" in expected:
        term = expected["tool_error_traceback"]
        if not any(isinstance(s, ToolCall) and s.is_error and term in (s.traceback or "") for s in steps):
            problems.append(f"no tool error logged with a traceback mentioning {term}")
    if "api_retry_error" in expected:
        term = expected["api_retry_error"]
        if not any(isinstance(s, ApiRetry) and term in s.error and s.traceback for s in steps):
            problems.append(f"no API retry logged with a traceback for {term}")
    if expected.get("recovered_after_crash"):
        problems += crash_recovery_problems(state)

    if "sweep_rejected" in expected:  # D-054: an auditor sweep of that task failed, and was acted on
        task_id = expected["sweep_rejected"]
        failed = [ts for ts in state.tasks.values() if ts.parent == task_id and ts.expert == "auditor"
                  and any(a.audit and a.audit.verdict == "accept" and (a.submission or {}).get("verdict") == "fail"
                          for a in ts.attempts)]
        if not failed:
            problems.append(f"no auditor sweep of {task_id} failed")

    impl = next((t for t in reversed(state.tasks.values()) if t.expert == "implementer"), None)
    want = expected.get("implementer", {})
    if impl is None:
        return problems + ["no implementer task in the run"]

    if "status" in want and impl.status != want["status"]:
        problems.append(f"implementer is {impl.status!r}, expected {want['status']!r}")

    if "first_attempt_failed_criteria" in want:
        first = impl.attempts[0] if impl.attempts else None
        got = first.audit.failed_criteria if first and first.audit else None
        if got != want["first_attempt_failed_criteria"]:
            problems.append(f"implementer attempt 1 failed on {got}, expected {want['first_attempt_failed_criteria']}")

    if "attempts" in want and len(impl.attempts) != want["attempts"]:
        problems.append(f"implementer used {len(impl.attempts)} attempts, expected {want['attempts']}")

    if want.get("next_action_set") and not impl.next_action:
        problems.append("implementer stopped without a next action")

    for term in want.get("next_action_mentions", []):
        if term not in (impl.next_action or ""):
            problems.append(f"implementer's next action doesn't mention {term}")

    return problems


def crash_recovery_problems(state: RunState) -> list[str]:
    """D-029: the crashed attempt was finished by a resume, from the log, without re-running anything."""
    if not state.resumes:
        return ["the run was never resumed"]
    resumed_at = state.resumes[0].seq
    crashed = next((a for t in state.tasks.values() for a in t.attempts
                    if any(f.fault == "crash-after-submit" for f in a.faults)), None)
    if crashed is None:
        return ["no attempt shows the crash"]
    problems = []
    if crashed.audit is None or crashed.audit.seq < resumed_at:
        problems.append(f"attempt {crashed.n} wasn't audited after the resume")
    rerun = [s for s in crashed.steps if isinstance(s, ModelTurn | ToolCall) and s.seq > resumed_at]
    if rerun:
        problems.append(f"attempt {crashed.n} has {len(rerun)} steps logged after the resume: work was redone")
    return problems
