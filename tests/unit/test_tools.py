"""Per-expert toolbox confined to its own folder (D-014, D-016)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from harness.tools import Toolbox, html_to_text, sha256

ALL = ["read_file", "list_files", "edit_file", "run_python"]


@pytest.fixture
def run_dir(tmp_path):
    """A run with the implementer's workspace next to the hidden tests (D-016)."""
    (tmp_path / "workspace").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_hidden.py").write_text("SECRET TEST")
    (tmp_path / "workspace" / ".env").write_text("KEY=1")
    (tmp_path / "workspace" / "sneaky.py").symlink_to(tmp_path / "tests" / "test_hidden.py")
    return tmp_path


@pytest.fixture
def implementer(run_dir):
    return Toolbox(run_dir / "workspace", ALL)


def ok(toolbox, name, input):
    result, is_error, _ = toolbox.execute(name, input)
    assert not is_error, result
    return result


def denied(toolbox, name, input):
    result, is_error, _ = toolbox.execute(name, input)
    assert is_error
    return result


# ---------- Confinement ----------


@pytest.mark.parametrize("tool", ["read_file", "edit_file", "run_python", "list_files"])
def test_parent_directory_is_outside_the_workspace(implementer, tool):
    input = {"path": "../tests/test_hidden.py", "old_str": "", "new_str": "x"}
    if tool == "list_files":
        input = {"path": "../tests"}
    assert "outside your workspace" in denied(implementer, tool, input)


def test_absolute_path_to_the_tests_is_denied(implementer, run_dir):
    assert "access denied" in denied(implementer, "read_file", {"path": str(run_dir / "tests" / "test_hidden.py")})


def test_symlink_pointing_outside_is_denied(implementer):
    assert "outside your workspace" in denied(implementer, "read_file", {"path": "sneaky.py"})


def test_env_files_are_denied_and_not_listed(implementer):
    assert "access denied" in denied(implementer, "read_file", {"path": ".env"})
    assert ".env" not in json.loads(ok(implementer, "list_files", {}))


def test_tools_not_given_to_an_expert_are_refused(run_dir):
    test_writer = Toolbox(run_dir / "tests", ["read_file", "list_files", "edit_file"])
    assert "not available to you" in denied(test_writer, "run_python", {"path": "test_hidden.py"})
    assert "run_python" not in [d["name"] for d in test_writer.definitions()]


def test_unknown_tool_names_are_rejected_at_construction(run_dir):
    with pytest.raises(ValueError, match="unknown tools"):
        Toolbox(run_dir, ["read_file", "delete_everything"])


# ---------- File tools ----------


def test_create_edit_and_read_a_file(implementer):
    ok(implementer, "edit_file", {"path": "pkg/a.py", "old_str": "", "new_str": "x = 1\n"})
    ok(implementer, "edit_file", {"path": "pkg/a.py", "old_str": "x = 1", "new_str": "x = 2"})
    assert ok(implementer, "read_file", {"path": "pkg/a.py"}) == "x = 2\n"
    assert "pkg/a.py" in json.loads(ok(implementer, "list_files", {}))


def test_edit_requires_exactly_one_match(implementer):
    ok(implementer, "edit_file", {"path": "a.py", "old_str": "", "new_str": "x\nx\n"})
    assert "found 2 matches" in denied(implementer, "edit_file", {"path": "a.py", "old_str": "x", "new_str": "y"})
    assert "found 0 matches" in denied(implementer, "edit_file", {"path": "a.py", "old_str": "z", "new_str": "y"})


# ---------- run_python ----------


def test_run_python_returns_exit_code_and_output(implementer):
    ok(implementer, "edit_file", {"path": "a.py", "old_str": "", "new_str": "print('hi')\nraise SystemExit(3)\n"})
    result = ok(implementer, "run_python", {"path": "a.py"})
    assert "exit code: 3" in result
    assert "hi" in result


def test_run_python_does_not_pass_secrets_to_the_script(implementer, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake")
    script = "import os\nprint(os.environ.get('ANTHROPIC_API_KEY'))\n"
    ok(implementer, "edit_file", {"path": "leak.py", "old_str": "", "new_str": script})
    result = ok(implementer, "run_python", {"path": "leak.py"})
    assert "sk-fake" not in result
    assert "None" in result


def test_run_python_only_runs_python_files(implementer):
    ok(implementer, "edit_file", {"path": "notes.txt", "old_str": "", "new_str": "hello"})
    assert "not a Python file" in denied(implementer, "run_python", {"path": "notes.txt"})


# ---------- Errors and tracebacks (D-028) ----------


def test_a_tool_exception_gives_the_model_a_message_and_the_log_a_traceback(implementer):
    result, is_error, tb = implementer.execute("read_file", {"path": "missing.py"})
    assert is_error
    assert result.startswith("FileNotFoundError:")
    assert "Traceback" not in result
    assert tb.startswith("Traceback") and "FileNotFoundError" in tb


def test_an_unavailable_tool_is_an_error_without_a_traceback(run_dir):
    result, is_error, tb = Toolbox(run_dir / "workspace", ["read_file"]).execute("run_python", {"path": "a.py"})
    assert is_error and tb is None


def test_a_fault_hook_that_raises_is_an_ordinary_tool_error_and_runs_nothing(run_dir):  # D-030
    def fault(name, input):
        raise OSError("injected")

    toolbox = Toolbox(run_dir / "workspace", ALL, fault=fault)
    result, is_error, tb = toolbox.execute("edit_file", {"path": "a.py", "old_str": "", "new_str": "x"})
    assert is_error and result == "OSError: injected" and "Traceback" in tb
    assert not (run_dir / "workspace" / "a.py").exists()


def test_the_journal_sees_the_edit_before_it_is_written_and_can_stop_it(implementer, run_dir):  # D-035
    seen = []

    def journal(path, before, after):
        seen.append((path, before, after, (run_dir / "workspace" / path).exists()))
        raise RuntimeError("stop here")

    result, is_error, _ = implementer.execute("edit_file", {"path": "a.py", "old_str": "", "new_str": "x"}, journal)
    assert seen == [("a.py", None, "x", False)]       # called before the file existed
    assert is_error and not (run_dir / "workspace" / "a.py").exists()


# ---------- fetch_url (D-040, D-041) ----------

PAGES = {
    "/codes": ("text/html; charset=utf-8",
               "<html><head><title>T</title><style>p{color:red}</style></head>"
               "<body><h1>Legacy codes</h1><script>var x=1;</script>"
               "<p>Code   <b>P</b> means &quot;paid&quot;.</p></body></html>"),
    "/data.json": ("application/json", '{"status": "P"}'),
    "/logo.png": ("image/png", "\x89PNG"),
}


class _Pages(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in PAGES:
            self.send_error(404)
            return
        ctype, body = PAGES[self.path]
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # keep test output quiet
        pass


@pytest.fixture(scope="module")
def site():
    server = HTTPServer(("127.0.0.1", 0), _Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def researcher(tmp_path):
    (tmp_path / "research").mkdir()
    return Toolbox(tmp_path / "research", ["read_file", "fetch_url"], web_dir=tmp_path / "web")


def test_html_to_text_keeps_visible_text_only():
    text = html_to_text(PAGES["/codes"][1])
    assert text == 'Legacy codes\nCode P means "paid".'


def test_fetch_stores_the_text_the_model_reads(researcher, site, tmp_path):
    seen = []
    result, is_error, _ = researcher.execute(
        "fetch_url", {"url": f"{site}/codes"}, fetched=lambda *a: seen.append(a),
    )
    assert not is_error, result
    url, digest, snapshot = seen[0]
    assert url == f"{site}/codes"
    assert digest == sha256(result)
    assert snapshot == tmp_path / "web" / f"{digest}.txt"
    assert snapshot.read_text() == result  # V3 checks the exact text the model saw


def test_snapshots_are_outside_the_researchers_folder(researcher, site):
    researcher.execute("fetch_url", {"url": f"{site}/codes"})
    assert "denied" in denied(researcher, "read_file", {"path": "../web"})


def test_json_is_stored_as_is(researcher, site):
    assert ok(researcher, "fetch_url", {"url": f"{site}/data.json"}) == '{"status": "P"}'


@pytest.mark.parametrize("url, message", [
    ("file:///etc/passwd", "only http(s) URLs"),
    ("/logo.png", "not a text page"),
    ("/missing", "404"),
])
def test_fetch_errors_go_back_to_the_model(researcher, site, url, message):
    full = url if url.startswith("file:") else f"{site}{url}"
    assert message in denied(researcher, "fetch_url", {"url": full})


def test_fetch_url_requires_a_snapshot_folder(tmp_path):
    with pytest.raises(ValueError, match="web_dir"):
        Toolbox(tmp_path, ["fetch_url"])
