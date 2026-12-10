"""D-060: each unit builds on the units accepted before it, and must keep their tests passing.

The evaluator's case: U1 implements inches_to_cm with a helper conversion.py (FACTOR = 2.54); U2 implements
feet_to_cm and writes its own conversion.py (FACTOR = 30.48). Before D-060 each passed alone, the run
completed, and in the delivered project one overwrote the other. Now U2's audit runs U1's suite against
the combined files, rejects the clash, and U2's retry repairs it; the delivered project passes both suites.
"""

import subprocess
import sys

from harness import events as ev
from harness.auditor import EarlierSuite, audit_implementation, audit_test_suite
from harness.events import Criterion
from harness.session import Session
from tests.unit.fakes import FakeClient, reply, tool_use
from tests.unit.test_m3_flow import PASS, ask, submit, swept

NOTES = "Unit conversions: 1 inch is 2.54 cm. 1 foot is 30.48 cm.\n"
ANSWER = {"answer": "An inch is 2.54 cm and a foot is 30.48 cm.",
          "findings": [{"id": "F1", "text": "The conversion factors",
                        "source": {"location": "notes.md", "excerpt": "1 inch is 2.54 cm. 1 foot is 30.48 cm."}}]}
PRD = {
    "goal": "Convert inches and feet to centimetres",
    "in_scope": [{"id": "S1", "text": "inches and feet to cm", "cites": ["F1"]}],
    "out_of_scope": [{"id": "S2", "text": "other units", "cites": []}],
    "requirements": [{"id": "R1", "text": "Use 2.54 cm per inch and 30.48 cm per foot", "cites": ["S1", "F1"],
                      "rationale": "F1"}],
    "open_questions": [{"id": "Q1", "text": "Which factors?", "resolution": "Those in notes.md", "requirements": ["R1"]}],
}
SPEC = {"units": [
    {"id": "U1", "module": "inches", "function": "inches_to_cm", "signature": "inches_to_cm(x: float) -> float",
     "criteria": [{"id": "C1", "text": "inches_to_cm(1) == 2.54", "cites": ["R1"]}]},
    {"id": "U2", "module": "feet", "function": "feet_to_cm", "signature": "feet_to_cm(x: float) -> float",
     "criteria": [{"id": "C2", "text": "feet_to_cm(1) == 30.48", "cites": ["R1"]}]},
]}
TEST_INCHES = "from inches import inches_to_cm\n\ndef test_C1_one_inch():\n    assert inches_to_cm(1) == 2.54\n"
TEST_FEET = "from feet import feet_to_cm\n\ndef test_C2_one_foot():\n    assert feet_to_cm(1) == 30.48\n"
INCHES = "from conversion import FACTOR\n\ndef inches_to_cm(x):\n    return x * FACTOR\n"
FEET_WITH_HELPER = "from conversion import FACTOR\n\ndef feet_to_cm(x):\n    return x * FACTOR\n"
FEET_ALONE = "def feet_to_cm(x):\n    return x * 30.48\n"


def write(files: dict[str, str], **submit_extra) -> list:
    """An expert attempt: create each file, then submit them all."""
    return [reply(tool_use("edit_file", {"path": p, "old_str": "", "new_str": c})) for p, c in files.items()] + \
        [reply(tool_use("submit", {"files": list(files), **submit_extra}))]


def overwrite(path: str, old: str, new: str) -> list:
    return [reply(tool_use("edit_file", {"path": path, "old_str": old, "new_str": new}))]


SCRIPT = (
    [ask("What are the conversion factors?")] + submit(ANSWER) + swept(PRD)        # T1 analyst (+ research)
    + swept(SPEC)                                                                   # T2 architect
    + write({"test_inches.py": TEST_INCHES}) + PASS                                 # T3 U1 tests (+ sweep)
    + write({"conversion.py": "FACTOR = 2.54\n", "inches.py": INCHES}, summary="U1")  # T4 U1 code
    + write({"test_feet.py": TEST_FEET}) + PASS                                     # T5 U2 tests (+ sweep)
    # T6 attempt 1: the evaluator's clash. U1's conversion.py is already in U2's workspace; U2 replaces it.
    + overwrite("conversion.py", "FACTOR = 2.54\n", "FACTOR = 30.48\n")
    + write({"feet.py": FEET_WITH_HELPER}) [:-1]
    + [reply(tool_use("submit", {"files": ["conversion.py", "feet.py"], "summary": "U2"}))]
    # T6 attempt 2, after the audit's feedback: leave U1's helper alone.
    + overwrite("feet.py", FEET_WITH_HELPER, FEET_ALONE)
    + [reply(tool_use("submit", {"files": ["feet.py"], "summary": "U2, without touching conversion.py"}))]
)


def project(tmp_path):
    root = tmp_path / "converter"
    root.mkdir()
    (root / "notes.md").write_text(NOTES)
    return root


def run_session(root):
    s = Session(FakeClient([]), project=root, run_client=lambda: FakeClient(SCRIPT), out=lambda t: None,
                sleep=lambda x: None)
    s.answers.put(("approved", "ok"))  # the PRD review
    s.turn_from_user = True
    s.call("start_run", {"task": "Convert inches and feet to centimetres."})
    s.thread.join(timeout=20)
    return s


def test_the_second_unit_starts_from_the_first_units_accepted_files(tmp_path):
    s = run_session(project(tmp_path))
    run_dir = s.orch.run_dir
    assert (run_dir / "U2" / "workspace" / "inches.py").read_text() == INCHES
    assert (run_dir / "U2" / "tests" / "test_inches.py").read_text() == TEST_INCHES
    assert not (run_dir / "U1" / "workspace" / "feet.py").exists()  # nothing flows backwards


def test_a_clash_with_an_earlier_unit_is_rejected_in_its_audit_and_repaired_by_the_retry(tmp_path):
    root = project(tmp_path)
    s = run_session(root)
    state = s.orch.state()
    assert state.status == "completed", state.reason
    first, second = state.tasks["T6"].attempts
    assert first.audit.verdict == "reject"
    assert "Your files break units that were accepted before yours" in first.audit.feedback
    assert "U1: test_C1_one_inch" in first.audit.feedback and "30.48" in first.audit.feedback
    assert any(line.startswith("IM4: U1 test_C1_one_inch FAILED") for line in first.audit.evidence)
    assert "Your files break units that were accepted before yours" in second.brief  # the retry was told
    assert second.audit.verdict == "accept"
    assert "OK IM3: all 2 tests passed (with 1 earlier unit suite)" in second.audit.evidence


def test_the_delivered_project_is_the_audited_one_and_passes_every_accepted_suite(tmp_path):
    root = project(tmp_path)
    s = run_session(root)
    [written] = s.orch.state().written
    assert sorted(written.files) == ["conversion.py", "feet.py", "inches.py", "test_feet.py", "test_inches.py"]
    assert (root / "conversion.py").read_text() == "FACTOR = 2.54\n"  # U1's, not U2's discarded attempt
    # Independently, from the user's directory: every accepted suite, against the files delivered.
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           "test_inches.py", "test_feet.py"], cwd=root, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout
    assert "2 passed" in proc.stdout


def test_a_test_writer_cannot_replace_an_earlier_units_suite(tmp_path):
    folder = tmp_path / "tests"
    folder.mkdir()
    (folder / "test_inches.py").write_text(TEST_FEET)
    result = audit_test_suite(folder, ["test_inches.py"], tmp_path / "audit", [], "feet.py", "feet_to_cm",
                              [Criterion(id="C2", text="x")], reserved={"test_inches.py": "U1"})
    assert result.verdict == "reject"
    assert "TS1: test_inches.py is the accepted suite of U1, built before your unit" in result.feedback


def test_an_implementation_that_breaks_an_earlier_unit_names_it_and_its_failing_test(tmp_path):
    u1, ws, suite = tmp_path / "u1", tmp_path / "ws", tmp_path / "suite"
    for d in (u1, ws, suite):
        d.mkdir()
    (u1 / "conversion.py").write_text("FACTOR = 2.54\n")
    (u1 / "inches.py").write_text(INCHES)
    (u1 / "test_inches.py").write_text(TEST_INCHES)
    (ws / "conversion.py").write_text("FACTOR = 30.48\n")
    (ws / "feet.py").write_text(FEET_WITH_HELPER)
    (suite / "test_feet.py").write_text(TEST_FEET)
    result = audit_implementation(
        ws, ["conversion.py", "feet.py"], suite, ["test_feet.py"], tmp_path / "audit", [], "feet.py",
        [Criterion(id="C2", text="feet_to_cm(1) == 30.48")],
        base=[(n, u1 / n) for n in ("conversion.py", "inches.py", "test_inches.py")],
        earlier=[EarlierSuite("test_inches.py", "U1", [Criterion(id="C1", text="inches_to_cm(1) == 2.54")])])
    assert result.verdict == "reject" and result.failed_criteria == []
    assert result.feedback.startswith("Your files break units that were accepted before yours")
    assert "- U1: test_C1_one_inch" in result.feedback


def test_superseded_units_are_not_built_on(tmp_path):
    """After a change request rebuilds the units, a new unit starts from the new units only."""
    from harness.project import unit_outputs
    s = run_session(project(tmp_path))
    run = s.orch.state()
    s.orch.emit(ev.TaskSuperseded, task_id="T4", by="CR1", reason="rebuilt")
    assert [o.path for o in unit_outputs(s.orch.state(), s.orch.run_dir, before="U2")] == ["test_inches.py"]
    assert [o.unit for o in unit_outputs(run, s.orch.run_dir)] == ["U1", "U1", "U1", "U2", "U2"]


def test_the_auditor_sweeping_one_units_tests_sees_the_other_units(tmp_path):  # D-063
    s = run_session(project(tmp_path))
    state = s.orch.state()
    u1_sweep = state.tasks["T3.A1"].attempts[0].brief
    assert '"other_units_not_under_review"' in u1_sweep and "feet_to_cm(1) == 30.48" in u1_sweep
    u2_sweep = state.tasks["T5.A1"].attempts[0].brief
    assert "inches_to_cm(1) == 2.54" in u2_sweep.split('"other_units_not_under_review"', 1)[1]
