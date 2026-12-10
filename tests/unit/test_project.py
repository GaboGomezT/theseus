"""Theseus on the user's own directory (D-057): a clean slate, work on copies, and the result
written into the project only when the user accepts it."""

import shutil

from harness import events as ev
from harness.orchestrator import Scenario
from harness.project import project_files, result_plan
from harness.session import Session
from tests.scenarios.filter_orders import scenario as filter_orders
from tests.unit.fakes import FakeClient, reply, text_reply, tool_use
from tests.unit.test_m3_flow import FULL


def project(tmp_path):
    root = tmp_path / "my-project"
    (root / "data").mkdir(parents=True)
    shutil.copy(filter_orders.HERE / "orders.json", root / "orders.json")
    (root / "data" / "notes.md").write_text("P is paid.\n")
    (root / ".env").write_text("ANTHROPIC_API_KEY=secret\n")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("x")
    (root / "big.bin").write_bytes(b"0" * 2_000_000)
    return root


def call(name, **inp):
    return reply(tool_use(name, inp, id=name))


def run_project(tmp_path, root, chat=()):
    s = Session(FakeClient(list(chat)), project=root, run_client=lambda: FakeClient(FULL), out=lambda t: None,
                sleep=lambda x: None)
    s.answers.put(("approved", "ok"))  # the PRD review, answered up front
    s.turn_from_user = True
    s.call("start_run", {"task": "Filter the orders in orders.json by status."})
    s.thread.join(timeout=10)
    return s


def test_a_run_reads_the_project_but_never_its_secrets_tool_folders_or_large_files(tmp_path):
    root = project(tmp_path)
    assert [str(f.relative_to(root)) for f in project_files(root)] == ["data/notes.md", "orders.json"]
    scenario = Scenario.for_project(root, "do it")
    assert (scenario.module, scenario.function, scenario.flow) == (None, None, "m3")


def test_a_project_run_works_on_copies_in_dot_theseus_and_leaves_the_project_alone(tmp_path):
    root = project(tmp_path)
    s = run_project(tmp_path, root)
    state = s.orch.state()
    assert state.status == "completed", state.reason
    run_dir = s.orch.run_dir
    assert run_dir.parent == root / ".theseus" / "runs" and (root / ".theseus" / ".gitignore").read_text() == "*\n"
    assert state.project_files.keys() == {"data/notes.md", "orders.json"}
    assert (run_dir / "research" / "T1.R1" / "data" / "notes.md").exists()   # paths kept
    assert (run_dir / "U1" / "workspace" / "data" / "notes.md").exists()
    assert not (run_dir / "research" / "T1.R1" / ".env").exists()
    assert sorted(p.name for p in root.iterdir()) == [".env", ".git", ".theseus", "big.bin", "data", "orders.json"]
    assert "Filter the orders in orders.json by status." == state.tasks["T1"].goal


def test_accepting_lists_the_files_then_writes_them_only_on_yes(tmp_path):
    root = project(tmp_path)
    s = run_project(tmp_path, root)
    listed, is_error = s.call("accept_result", {"write": False, "overwrite_conflicts": False})
    assert not is_error and "- filter_orders.py (new)" in listed and "- test_orders.py (new)" in listed
    assert not (root / "filter_orders.py").exists()

    s.turn_from_user, s.last_user_text = True, "Yes, write them."
    done, is_error = s.call("accept_result", {"write": True, "overwrite_conflicts": False})
    assert not is_error and "Wrote test_orders.py, filter_orders.py" in done
    assert (root / "filter_orders.py").read_text() == (s.orch.run_dir / "U1" / "workspace" / "filter_orders.py").read_text()
    [written] = s.orch.state().written
    assert written.files == ["test_orders.py", "filter_orders.py"]


def test_a_file_the_user_changed_meanwhile_is_a_conflict_they_must_confirm(tmp_path):
    root = project(tmp_path)
    s = run_project(tmp_path, root)
    (root / "filter_orders.py").write_text("# the user's own work, written during the run\n")
    [code] = [w for w in result_plan(s.orch.state(), s.orch.run_dir, root) if w.path == "filter_orders.py"]
    assert (code.status, code.conflict) == ("changed", True)

    s.turn_from_user = True
    refused, is_error = s.call("accept_result", {"write": True, "overwrite_conflicts": False})
    assert is_error and "filter_orders.py changed in the project since the run read it" in refused
    assert (root / "filter_orders.py").read_text().startswith("# the user's own work")
    done, is_error = s.call("accept_result", {"write": True, "overwrite_conflicts": True})
    assert not is_error and s.orch.state().written[0].overwritten_conflicts == ["filter_orders.py"]


def test_a_project_session_needs_a_task_and_can_reopen_its_runs(tmp_path):
    root = project(tmp_path)
    s = Session(FakeClient([]), project=root, out=lambda t: None)
    assert s.call("start_run", {"task": " "}) == ("Ask the user what to build first.", True)
    first = run_project(tmp_path, root)
    again = Session(FakeClient([]), project=root, out=lambda t: None)
    assert again.attach(first.orch.run_dir).endswith("completed")
    assert again.orch.scenario.input_root == root.resolve()


def test_files_an_earlier_accept_wrote_are_not_conflicts_for_the_next_one(tmp_path):
    root = project(tmp_path)
    s = run_project(tmp_path, root)
    s.turn_from_user = True
    s.call("accept_result", {"write": True, "overwrite_conflicts": False})
    (s.orch.run_dir / "U1" / "workspace" / "filter_orders.py").write_text("# as a change request rebuilt it\n")
    [code] = [w for w in result_plan(s.orch.state(), s.orch.run_dir, root) if w.path == "filter_orders.py"]
    assert (code.status, code.conflict) == ("changed", False)  # Theseus wrote the old one, not the user
