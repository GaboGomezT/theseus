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


def test_a_project_run_works_on_copies_in_dot_theseus(tmp_path):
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
    assert "Filter the orders in orders.json by status." == state.tasks["T1"].goal


def test_the_result_is_written_as_soon_as_the_run_completes(tmp_path):  # D-058
    root = project(tmp_path)
    s = run_project(tmp_path, root)
    assert sorted(p.name for p in root.iterdir()) == [".env", ".git", ".theseus", "big.bin", "data", "filter_orders.py",
                                                     "orders.json", "test_orders.py"]
    assert (root / "filter_orders.py").read_text() == (s.orch.run_dir / "U1" / "workspace" / "filter_orders.py").read_text()
    [written] = s.orch.state().written
    assert (written.by, written.files) == ("auto", ["test_orders.py", "filter_orders.py"])
    notices = [text for kind, text in iter_inbox(s) if kind == "notice"]
    assert any("Its result was written into" in n and "- filter_orders.py (new)" in n for n in notices)
    assert any("Every accepted suite passed against exactly these files" in n for n in notices)
    assert not any(n.startswith("The run ended completed: all tasks accepted") and "written" not in n for n in notices)


class EditsDuringTheRun(FakeClient):
    """The user edits filter_orders.py in their directory while the run works."""

    def __init__(self, script, root):
        super().__init__(script)
        self.root = root

    def create(self, **kwargs):
        if not self.requests:
            (self.root / "filter_orders.py").write_text("# the user's own work, written during the run\n")
        return super().create(**kwargs)


def test_a_file_the_user_changed_during_the_run_is_held_back_until_they_say_yes(tmp_path):
    root = project(tmp_path)
    s = Session(FakeClient([]), project=root, run_client=lambda: EditsDuringTheRun(FULL, root), out=lambda t: None,
                sleep=lambda x: None)
    s.answers.put(("approved", "ok"))
    s.turn_from_user = True
    s.call("start_run", {"task": "Filter the orders."})
    s.thread.join(timeout=10)
    assert (root / "filter_orders.py").read_text().startswith("# the user's own work")  # held back
    assert (root / "test_orders.py").exists()                                            # the rest written
    notices = [text for kind, text in iter_inbox(s) if kind == "notice"]
    assert any("Not written, because the user changed them since the run read them: filter_orders.py" in n
               for n in notices)
    [written] = s.orch.state().written  # D-060: what the user now has was tested, and the result logged
    assert written.held_back == ["filter_orders.py"]
    assert written.check.startswith("the accepted suites could not run") or " fail against your directory" in written.check
    assert any("with the user's version, " + written.check in n for n in notices)
    assert not (root / "pytest.ini").exists()  # the check ran in a copy, not in the user's directory

    s.turn_from_user = True
    refused, is_error = s.call("accept_result", {"write": True, "overwrite_conflicts": False})
    assert is_error and "filter_orders.py changed in the project since the run read it" in refused
    done, is_error = s.call("accept_result", {"write": True, "overwrite_conflicts": True})
    assert not is_error and "Wrote filter_orders.py" in done
    assert s.orch.state().written[-1].overwritten_conflicts == ["filter_orders.py"]


def test_files_an_earlier_write_made_are_not_conflicts_for_the_next_one(tmp_path):
    root = project(tmp_path)
    s = run_project(tmp_path, root)
    (s.orch.run_dir / "U1" / "workspace" / "filter_orders.py").write_text("# as a change request rebuilt it\n")
    [code] = [w for w in result_plan(s.orch.state(), s.orch.run_dir, root) if w.path == "filter_orders.py"]
    assert (code.status, code.conflict) == ("changed", False)  # Theseus wrote the old one, not the user


def iter_inbox(s):
    while not s.inbox.empty():
        yield s.inbox.get_nowait()


def test_a_project_session_needs_a_task_and_can_reopen_its_runs(tmp_path):
    root = project(tmp_path)
    s = Session(FakeClient([]), project=root, out=lambda t: None)
    assert s.call("start_run", {"task": " "}) == ("Ask the user what to build first.", True)
    first = run_project(tmp_path, root)
    again = Session(FakeClient([]), project=root, out=lambda t: None)
    assert again.attach(first.orch.run_dir).endswith("completed")
    assert again.orch.scenario.input_root == root.resolve()



def test_a_change_request_after_the_write_rebuilds_and_writes_again(tmp_path):  # D-058
    from tests.unit.test_m3_flow import PASS, SUITE, CORRECT, spec, swept, write_and_submit
    rebuilt = write_and_submit("test_orders.py", SUITE) + PASS + \
        edit_and_submit("filter_orders.py", CORRECT, CORRECT + "# sorted by id\n")  # D-062: it's there now
    root = project(tmp_path)
    s = Session(FakeClient([]), project=root, run_client=lambda: FakeClient(FULL + swept(spec()) + rebuilt),
                out=lambda t: None, sleep=lambda x: None)
    s.answers.put(("approved", "ok"))
    s.turn_from_user = True
    s.call("start_run", {"task": "Filter the orders."})
    s.thread.join(timeout=10)
    s.turn_from_user, s.last_user_text = True, "Sort them by id."
    s.call("request_change", {"phase": "spec", "change": "sort by id"})
    s.thread.join(timeout=10)
    state = s.orch.state()
    assert state.status == "completed", state.reason
    assert [(w.by, w.files) for w in state.written] == [("auto", ["test_orders.py", "filter_orders.py"]),
                                                       ("auto", ["filter_orders.py"])]
    assert (root / "filter_orders.py").read_text().endswith("# sorted by id\n")


def test_a_change_request_rereads_the_project_so_researchers_see_the_delivered_code(tmp_path):  # D-062
    from tests.unit.test_m3_flow import PASS, SUITE, CORRECT, spec, swept, write_and_submit
    rebuilt = write_and_submit("test_orders.py", SUITE) + PASS + \
        edit_and_submit("filter_orders.py", "# the user's edit of the delivered code\n", CORRECT)
    root = project(tmp_path)
    s = Session(FakeClient([]), project=root, run_client=lambda: FakeClient(FULL + swept(spec()) + rebuilt),
                out=lambda t: None, sleep=lambda x: None)
    s.answers.put(("approved", "ok"))
    s.turn_from_user = True
    s.call("start_run", {"task": "Filter the orders."})
    s.thread.join(timeout=10)
    assert "filter_orders.py" not in s.orch.research_sources()  # read when the run started, before delivery
    (root / "filter_orders.py").write_text("# the user's edit of the delivered code\n")
    s.turn_from_user, s.last_user_text = True, "Sort them by id."
    s.call("request_change", {"phase": "spec", "change": "sort by id"})
    s.thread.join(timeout=10)
    assert "filter_orders.py" in s.orch.research_sources() and "test_orders.py" in s.orch.research_sources()
    [reread] = [e for e in s.orch.log.read() if isinstance(e, ev.ProjectReread)]
    assert "filter_orders.py" in reread.files
    # the user's edit since the delivery is still theirs: held back, not overwritten
    assert (root / "filter_orders.py").read_text() == "# the user's edit of the delivered code\n"
    assert s.orch.state().written[-1].held_back == ["filter_orders.py"]


def edit_and_submit(path, old, new):
    """A rebuilt implementer's attempt: the delivered file is in its folder now (D-062), so it edits it."""
    return [reply(tool_use("edit_file", {"path": path, "old_str": old, "new_str": new})),
            reply(tool_use("submit", {"files": [path], "summary": "done"}))]
