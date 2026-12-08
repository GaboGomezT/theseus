"""Compare a finished run with a scenario variant's `expected` outcome (D-018).

Checks the harness's decisions only (how tasks and the run ended, which criterion the
first rejection named), never the model's wording.
"""

from harness.events import RunState


def check(state: RunState, expected: dict) -> list[str]:
    """Return what doesn't match; an empty list means the run behaved as expected."""
    problems = []
    if state.status != expected["run_status"]:
        problems.append(f"run status is {state.status!r}, expected {expected['run_status']!r}")

    impl = next((t for t in state.tasks.values() if t.expert == "implementer"), None)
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
