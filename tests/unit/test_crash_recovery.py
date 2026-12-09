"""A crash in the middle of an edit, with a real process exit (D-035).

The child process runs a scripted run and calls os._exit at one exact boundary:
- before_write: the edit's intent is logged, the file is not yet written
- after_write:  the file is written, the tool_call isn't logged yet (the evaluator's case)

The parent then resumes in-process. A new attempt requests the same edit again, and the
edit must still end up in the file exactly once.
"""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from harness.orchestrator import Orchestrator
from tests.unit.fakes import FakeClient, reply, tool_use
from tests.unit.test_orchestrator import CORRECT, PLAIN

REPO = Path(__file__).resolve().parents[2]
CRASH_EXIT_CODE = 75
NOTE = {"path": "filter_orders.py", "old_str": "def filter_orders", "new_str": "# note\ndef filter_orders"}

CHILD = textwrap.dedent('''
    import os, sys
    from pathlib import Path
    sys.path.insert(0, {repo!r})
    from harness import tools
    from harness.orchestrator import Orchestrator
    from tests.unit.fakes import FakeClient, reply, tool_use
    from tests.unit.test_orchestrator import CORRECT, PLAIN, SUITE, write_and_submit
    from tests.unit.test_crash_recovery import NOTE

    boundary = {boundary!r}
    original = tools.Toolbox.execute

    def execute(self, name, input, journal=None, fetched=None):
        if input != NOTE:
            return original(self, name, input, journal, fetched)
        if boundary == "before_write":
            def stop_after_intent(*args):
                journal(*args)
                os._exit({code})      # the intent is on disk; the write never starts
            return original(self, name, input, stop_after_intent, fetched)
        original(self, name, input, journal, fetched)
        os._exit({code})              # the write happened; the tool_call is never logged

    tools.Toolbox.execute = execute
    script = (write_and_submit("test_orders.py", SUITE)
              + [reply(tool_use("edit_file", {{"path": "filter_orders.py", "old_str": "", "new_str": CORRECT}})),
                 reply(tool_use("edit_file", NOTE))])
    Orchestrator(FakeClient(script), PLAIN, runs_root=Path({root!r}), run_id="r1").run()
''')


def crash_at(tmp_path, boundary):
    child = tmp_path / "child.py"
    child.write_text(CHILD.format(repo=str(REPO), boundary=boundary, code=CRASH_EXIT_CODE, root=str(tmp_path)))
    return subprocess.run([sys.executable, str(child)], cwd=REPO, capture_output=True, text=True)


def resume(tmp_path, script):
    return Orchestrator(FakeClient(script), PLAIN, runs_root=tmp_path, run_id="r1").resume()


@pytest.mark.parametrize("boundary, notes_after_crash", [("before_write", 0), ("after_write", 1)])
def test_a_crash_around_an_edit_leaves_it_applied_once_after_resume(tmp_path, boundary, notes_after_crash):
    done = crash_at(tmp_path, boundary)
    assert done.returncode == CRASH_EXIT_CODE, done.stderr
    module = tmp_path / "r1" / "workspace" / "filter_orders.py"
    assert module.read_text().count("# note") == notes_after_crash

    # A new attempt, with no memory of the edit, requests it again.
    state = resume(tmp_path, [reply(tool_use("edit_file", NOTE)),
                              reply(tool_use("submit", {"files": ["filter_orders.py"]}))])

    assert module.read_text() == CORRECT.replace("def filter_orders", "# note\ndef filter_orders")  # once
    assert state.status == "completed"
    first = state.tasks["T2"].attempts[0]
    assert first.ended_by == "interrupted"
    rolled_back = [s for s in first.steps if s.type == "tool_rolled_back"]
    if boundary == "after_write":
        assert [s.path for s in rolled_back] == ["filter_orders.py"]
        assert "after the write; the edit was rolled back" in first.error
    else:
        assert rolled_back == []
        assert "before the write; the file is unchanged" in first.error


def test_a_file_that_matches_neither_side_of_the_edit_stops_the_run_untouched(tmp_path):
    assert crash_at(tmp_path, "after_write").returncode == CRASH_EXIT_CODE
    module = tmp_path / "r1" / "workspace" / "filter_orders.py"
    module.write_text("someone changed this\n")

    state = resume(tmp_path, [])                       # the model is never called

    assert state.status == "stopped"
    assert "Inspect workspace/filter_orders.py" in state.next_action
    assert module.read_text() == "someone changed this\n"
    assert state.tasks["T2"].attempts[0].ended_by == "interrupted"
