"""Scenario for M1: filter_orders over a JSON mock DB (D-008, D-018).

A behaviour test of the harness, and the input for the live demo. Not harness code:
in M1 we play the planner and write the criteria by hand; from M3 the Planning/PRD
experts produce them at runtime.

Each variant has an EXPECTED outcome. It checks the harness's decisions (which criterion
was rejected, how the task ended), never the model's wording.

Eight variants. Six exercise the M1/M2 plan with hand-written criteria:
- "retry":      C2 is dropped from every implementer brief, so attempt 1 misses it, the
                auditor catches it, and the feedback alone gets it fixed (D-002, D-023).
- "impossible": C5 contradicts C3. The implementer reports the conflict, which is recorded but
                can't be proven from test results, so the task stops at the attempt limit
                and the next action names both criteria (D-010, D-027).
- "corrupted":  every submission is broken in its audit copy, so no attempt can pass and the
                task stops at the attempt limit (D-025).
- "tool-error": the run's first edit_file call raises. The model gets the error, the log gets
                the traceback, and the run still completes (D-028, D-030).
- "api-error":  the run's first model call fails with 529 (overloaded). Our code retries it,
                logs the retry, and the run still completes (D-028, D-030).
- "crash":      the process dies right after the implementer's submit is logged. `main.py resume`
                audits that submission from the log, re-running nothing, and the run completes
                (D-029, D-030).
And one runs the full M3 flow, where the experts produce the criteria:
- "end-to-end": analyst → (auto-approved PRD gate) → architect → one test-writer + implementer pair
                per spec unit, each able to delegate research as a sub-task (D-037, D-051, D-052).
- "dropped-requirement": the same flow, for a task that adds a date range. A fault rewrites the
                architect's first spec so the date criteria still cite the date requirement but test
                something else. Every rule passes; the auditor's sweep of the spec catches it, and the
                spec is retried before any unit is built (D-054).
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

# M4 (D-053): the data dictionary that says what the legacy code "P" means. Only the "end-to-end" variant
# gets it: a researcher has to find and quote it for the product to get "paid" right.
SCHEMA = HERE / "orders_schema.md"

CRITERIA = [
    Criterion(id="C1", text="Returns the orders whose status equals the given status."),
    Criterion(id="C2", text='Status "paid" also matches orders with the legacy status code "P".'),
    Criterion(id="C3", text="An unknown status (one no order has) returns an empty list, not an error."),
    Criterion(id="C4", text="Results are sorted by id, ascending."),
]

# D-054: the same task plus a date range, for the dropped-requirement variant.
DATED_SIGNATURE = "filter_orders(status: str, created_from: str | None = None, created_to: str | None = None) -> list[dict]"
DATED_GOAL = (
    f"Implement `{DATED_SIGNATURE}` in `{MODULE}`. It reads the orders from `orders.json` "
    "(in the same folder as the module) and returns the matching orders as dicts, unchanged. "
    "When created_from and/or created_to are given (ISO dates, YYYY-MM-DD), only orders created on or "
    "between those dates (inclusive, by the date part of created_at) are returned."
)

CONTRADICTION = Criterion(id="C5", text="An unknown status (one no order has) raises ValueError.")

VARIANTS = {
    "end-to-end": {
        "flow": "m3",
        "input_files": INPUT_FILES + [SCHEMA],
        "faults": [],
        "expected": {
            "run_status": "completed",
            "implementer": {"status": "accepted"},
            # D-053: the finding about "P" reached the code: a "paid" query includes the legacy orders
            "query": {"arg": "paid", "includes_ids": [4, 9]},
        },
    },
    "dropped-requirement": {
        "flow": "m3",
        "goal": DATED_GOAL,
        "input_files": INPUT_FILES + [SCHEMA],
        "faults": ["weaken-criterion:date"],  # the architect's first spec: date criteria test something else
        "expected": {
            "run_status": "completed",
            "faults_fired": ["weaken-criterion"],
            "sweep_rejected": "T2",   # the auditor's sweep of the spec caught it, before any unit was built
            "implementer": {"status": "accepted"},
            # the date requirement reached the code: paid orders created 2025-11-02..2026-04-22 are 2 and 10
            "query": {"arg": "paid", "kwargs": {"created_from": "2025-11-02", "created_to": "2026-04-22"},
                      "equals_ids": [2, 10]},
        },
    },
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
                "attempts": 3,                          # a conflict claim never stops a task early (D-027)
                "next_action_mentions": ["C3", "C5"],   # the stop names both sides of the conflict
            },
        },
    },
    "corrupted": {
        "criteria": CRITERIA,
        "faults": ["corrupt-output"],  # every implementer submission is broken in its audit copy (D-025)
        "expected": {
            "run_status": "stopped",
            "implementer": {
                "status": "stopped",
                "attempts": 3,              # nothing the expert does can fix it: the limit ends it (D-004)
                "next_action_set": True,
            },
        },
    },
    "tool-error": {
        "criteria": CRITERIA,
        "faults": ["tool-exception:edit_file"],  # the first edit_file call of the run raises (D-030)
        "expected": {
            "run_status": "completed",                   # D-028: tool errors go to the model, which recovers
            "faults_fired": ["tool-exception"],
            "tool_error_traceback": "InjectedToolError",  # the logged traceback names the injected error
            "implementer": {"status": "accepted"},
        },
    },
    "api-error": {
        "criteria": CRITERIA,
        "faults": ["api-error:529"],  # the first model call of the run fails as overloaded (D-030)
        "expected": {
            "run_status": "completed",              # D-028: retried by code, not charged to the expert
            "faults_fired": ["api-error"],
            "api_retry_error": "OverloadedError",   # the logged retry names the error it retried
            "implementer": {"status": "accepted"},
        },
    },
    "crash": {
        "criteria": CRITERIA,
        "faults": ["crash-after-submit:T2"],  # dies after T2's submit is logged; finish with `resume` (D-030)
        "expected": {
            "run_status": "completed",
            "faults_fired": ["crash-after-submit"],
            "recovered_after_crash": True,   # resumed; audited after the resume; no step re-run (D-029)
            "implementer": {"status": "accepted"},
        },
    },
}
