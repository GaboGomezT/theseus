"""Running the hidden suite against an implementation, rules IM1–IM3 (D-011). Real pytest, no model."""

import pytest

from harness.auditor import audit_implementation
from harness.events import Criterion

CRITERIA = [
    Criterion(id="C1", text="Returns the orders whose status equals the given status."),
    Criterion(id="C2", text='Status "paid" also matches the legacy code "P".'),
]
ORDERS = '[{"id": 2, "status": "paid"}, {"id": 1, "status": "P"}, {"id": 3, "status": "shipped"}]'
SUITE = """import json, pathlib
from filter_orders import filter_orders
ORDERS = json.loads((pathlib.Path(__file__).parent / "orders.json").read_text())

def test_C1_shipped():
    assert [o["id"] for o in filter_orders("shipped")] == [3]

def test_C2_paid_includes_legacy_P():
    assert sorted(o["id"] for o in filter_orders("paid")) == [1, 2]
"""
LOADER = 'import json, pathlib\nORDERS = json.loads((pathlib.Path(__file__).parent / "orders.json").read_text())\n'
CORRECT = LOADER + 'def filter_orders(status):\n    want = {"paid", "P"} if status == "paid" else {status}\n    return [o for o in ORDERS if o["status"] in want]\n'
MISSES_C2 = LOADER + 'def filter_orders(status):\n    return [o for o in ORDERS if o["status"] == status]\n'


@pytest.fixture
def audit(tmp_path):
    workspace, suite = tmp_path / "workspace", tmp_path / "audit" / "T1-attempt-1"
    workspace.mkdir()
    suite.mkdir(parents=True)
    (suite / "test_orders.py").write_text(SUITE)
    data = tmp_path / "orders.json"
    data.write_text(ORDERS)

    def go(code: str | None, submitted=("filter_orders.py",)):
        if code is not None:
            (workspace / "filter_orders.py").write_text(code)
        return audit_implementation(
            source=workspace, submitted=list(submitted), suite_dir=suite, suite_files=["test_orders.py"],
            audit_dir=tmp_path / "audit" / "T2-attempt-1", input_files=[data],
            module="filter_orders.py", criteria=CRITERIA,
        )

    return go


def test_a_correct_implementation_is_accepted(audit):
    result = audit(CORRECT)
    assert result.verdict == "accept", result.evidence
    assert "OK IM3: all 2 tests passed" in result.evidence


def test_a_missed_criterion_is_rejected_with_full_evidence_and_criterion_only_feedback(audit):
    result = audit(MISSES_C2)
    assert result.verdict == "reject"
    assert result.failed_criteria == ["C2"]
    # Evidence, for people: the failing test and its assertion
    assert any("test_C2_paid_includes_legacy_P FAILED" in e for e in result.evidence)
    assert "IM3: 1/2 tests passed" in result.evidence
    # Feedback, for the implementer: the criterion only (D-011)
    assert '- C2: Status "paid" also matches the legacy code "P".' in result.feedback
    assert "test_" not in result.feedback
    assert "assert" not in result.feedback


def test_missing_module_is_rejected(audit):
    result = audit(None, submitted=())
    assert result.verdict == "reject"
    assert "IM1: filter_orders.py was not submitted" in result.feedback


def test_a_module_that_does_not_import_is_rejected_without_revealing_tests(audit):
    result = audit("def filter_orders(status:\n")
    assert result.verdict == "reject"
    assert result.failed_criteria == ["C1", "C2"]
    assert "could not be loaded or run" in result.feedback
    assert "SyntaxError" in result.feedback
    assert "test_" not in result.feedback


def test_input_files_come_from_the_scenario_not_the_workspace(audit, tmp_path):
    """An implementer that edits its copy of the data can't make the tests pass that way."""
    (tmp_path / "workspace" / "orders.json").write_text("[]")
    result = audit(CORRECT, submitted=("filter_orders.py", "orders.json"))
    copied = (tmp_path / "audit" / "T2-attempt-1" / "orders.json").read_text()
    assert copied == ORDERS
    assert result.verdict == "accept", result.evidence


def test_in_a_project_run_an_edited_project_file_is_audited_as_submitted(tmp_path):  # D-057
    project = tmp_path / "project"
    project.mkdir()
    (project / "orders.json").write_text(ORDERS)
    (project / "filter_orders.py").write_text(MISSES_C2)  # the project's own, older version
    workspace, suite = tmp_path / "workspace", tmp_path / "suite"
    workspace.mkdir()
    suite.mkdir()
    (suite / "test_orders.py").write_text(SUITE)
    (workspace / "filter_orders.py").write_text(CORRECT)  # the implementer's edit of it
    result = audit_implementation(
        source=workspace, submitted=["filter_orders.py"], suite_dir=suite, suite_files=["test_orders.py"],
        audit_dir=tmp_path / "audit", input_files=[project / "orders.json", project / "filter_orders.py"],
        module="filter_orders.py", criteria=CRITERIA, input_root=project)
    assert result.verdict == "accept", result.evidence
