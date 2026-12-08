"""Scenario for M1: filter_orders over a JSON mock DB (D-008, D-018).

A behaviour test of the harness, and the input for the live demo. Not harness code:
in M1 we play the planner and write the criteria by hand; from M3 the Planning/PRD
experts produce them at runtime.

Each variant has an EXPECTED outcome. It checks the harness's decisions (which criterion
was rejected, how the task ended), never the model's wording.

Two variants:
- "retry"      (run 1): C2 is dropped from the implementer's first brief, so attempt 1
                        misses it, the auditor catches it, and attempt 2 fixes it (D-002).
- "impossible" (run 2): C5 contradicts C3, so no implementation can pass and the task
                        stops at the attempt limit (D-002, D-010).
"""

from pathlib import Path

from harness.events import Criterion

HERE = Path(__file__).parent

NAME = "filter_orders"

# What gets built: fixed here so the test writer and the implementer agree on the interface
# without seeing each other's work (D-011, D-016).
MODULE = "filter_orders.py"
FUNCTION = "filter_orders"
SIGNATURE = "filter_orders(status: str) -> list[dict]"

GOAL = (
    f"Implement `{SIGNATURE}` in `{MODULE}`. It reads the orders from `orders.json` "
    "(in the same folder as the module) and returns the matching orders as dicts, unchanged."
)

# Copied into each expert's own folder when its task starts (D-016).
INPUT_FILES = [HERE / "orders.json"]

CRITERIA = [
    Criterion(id="C1", text="Returns the orders whose status equals the given status."),
    Criterion(id="C2", text='Status "paid" also matches orders with the legacy status code "P".'),
    Criterion(id="C3", text="An unknown status (one no order has) returns an empty list, not an error."),
    Criterion(id="C4", text="Results are sorted by id, ascending."),
]

CONTRADICTION = Criterion(id="C5", text="An unknown status (one no order has) raises ValueError.")

VARIANTS = {
    "retry": {
        "criteria": CRITERIA,
        "faults": ["drop-criterion:C2"],  # applied to the implementer's first brief only
        "expected": {
            "run_status": "completed",
            "implementer": {
                "status": "accepted",
                "first_attempt_failed_criteria": ["C2"],  # the dropped criterion, caught by the audit
                # accepted on attempt 2 or 3: the model may need more than one retry
            },
        },
    },
    "impossible": {
        "criteria": CRITERIA + [CONTRADICTION],
        "faults": [],
        "expected": {
            "run_status": "stopped",
            "implementer": {
                "status": "stopped",
                "attempts": 3,              # every attempt used (D-004)
                "next_action_set": True,    # the stop says what has to happen next (D-002)
            },
        },
    },
}
