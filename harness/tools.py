"""Tools an expert can call, confined to that expert's own folder (D-014, D-016).

Each expert gets a Toolbox bound to one root folder (e.g. runs/<id>/workspace/ for the
implementer). Every path the model sends is resolved (realpath: "..", symlinks) and must
stay inside that root. The check is in code, not in the prompt.

A tool has two parts, as in the original main.py: a definition sent to the model, and a
Python function we run. Logging a call is the agent loop's job (chunk 6); here a call
just returns (result, is_error).
"""

import hashlib
import json
import os
import subprocess
import sys
import traceback
from collections.abc import Callable
from pathlib import Path

MAX_OUTPUT_CHARS = 10_000  # a noisy result shouldn't flood the conversation
RUN_TIMEOUT_S = 60
SKIP_DIRS = {".git", ".venv", "__pycache__"}
SKIP_FILES = {".DS_Store"}


def minimal_env() -> dict[str, str]:
    """Environment for code the model wrote: no secrets such as ANTHROPIC_API_KEY (D-014)."""
    return {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# D-035: called with (path relative to the root, content before or None if absent, content after),
# before the write. Its event must reach the disk first, so a crash can't hide a write.
Journal = Callable[[str, str | None, str], None]


def _is_env_file(path: Path) -> bool:
    return path.name == ".env" or path.name.startswith(".env.")


class Toolbox:
    def __init__(self, root: Path, allowed: list[str], fault: Callable[[str, dict], None] | None = None):
        self.root = root.resolve()
        unknown = set(allowed) - TOOL_DEFINITIONS.keys()
        if unknown:
            raise ValueError(f"unknown tools: {sorted(unknown)}")
        self.allowed = allowed
        self.fault = fault  # D-030: a staged failure, called before each tool runs; it may raise

    # ---------- Guardrail ----------

    def _resolve(self, path: str) -> Path:
        """Turn a model-supplied path into a real path inside the root, or refuse."""
        real = Path(os.path.realpath(self.root / path))  # also handles absolute paths: root / "/etc" == "/etc"
        if not real.is_relative_to(self.root):
            raise PermissionError(f"access denied: {path} is outside your workspace")
        if _is_env_file(real):
            raise PermissionError(f"access denied: {path}")
        return real

    # ---------- Tools ----------

    def read_file(self, input: dict) -> str:
        return self._resolve(input["path"]).read_text()

    def list_files(self, input: dict) -> str:
        start = self._resolve(input.get("path") or ".")
        found = []
        for dirpath, dirnames, filenames in os.walk(start):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            here = Path(dirpath)
            found += [str((here / d).relative_to(self.root)) + "/" for d in dirnames]
            found += [
                str((here / f).relative_to(self.root))
                for f in filenames
                if f not in SKIP_FILES and not _is_env_file(here / f)  # don't even reveal it exists
            ]
        return json.dumps(sorted(found))

    def edit_file(self, input: dict, journal: Journal | None = None) -> str:
        path, old, new = input.get("path", ""), input.get("old_str", ""), input.get("new_str", "")
        if not path or old == new:
            raise ValueError("invalid input parameters")
        target = self._resolve(path)

        # Work out the new content first, so the intent can be logged before anything is written (D-035).
        if not target.exists():
            if old != "":
                raise FileNotFoundError(f"file not found: {path}")
            before, after, done = None, new, f"Successfully created file {path}"
        else:
            if old == "":
                raise ValueError("old_str can't be empty when editing an existing file")
            before = target.read_text()
            if before.count(old) != 1:
                raise ValueError(f"old_str must match exactly once, found {before.count(old)} matches")
            after, done = before.replace(old, new), "OK"

        if journal:
            journal(str(target.relative_to(self.root)), before, after)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(after)
        return done

    def run_python(self, input: dict) -> str:
        """Run one Python file from the workspace. No shell, no approval prompt (D-014)."""
        script = self._resolve(input["path"])
        if script.suffix != ".py" or not script.is_file():
            raise ValueError(f"not a Python file in your workspace: {input['path']}")

        try:
            result = subprocess.run(
                [sys.executable, str(script)],
                cwd=self.root, env=minimal_env(), capture_output=True, text=True, timeout=RUN_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            return f"Timed out after {RUN_TIMEOUT_S} seconds."
        return f"exit code: {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"

    # ---------- What the agent loop uses ----------

    def definitions(self) -> list[dict]:
        """The tool definitions to send to the model: only this expert's allowed tools."""
        return [TOOL_DEFINITIONS[name] for name in self.allowed]

    def execute(self, name: str, input: dict, journal: Journal | None = None) -> tuple[str, bool, str | None]:
        """Run one tool call: (result, is_error, traceback).

        Errors come back as results, so the model can see them and recover (D-028). The model
        gets the one-line message; the traceback is for the log only. `journal` records an
        edit's intent before it is written (D-035).
        """
        if name not in self.allowed:
            return f"tool not available to you: {name}", True, None
        try:
            if self.fault:
                self.fault(name, input)
            result = self.edit_file(input, journal) if name == "edit_file" else getattr(self, name)(input)
            return str(result)[:MAX_OUTPUT_CHARS], False, None
        except Exception as e:
            return f"{type(e).__name__}: {e}", True, traceback.format_exc()


TOOL_DEFINITIONS = {
    "read_file": {
        "name": "read_file",
        "description": "Read a file in your workspace. Paths are relative to your workspace. Not for directories.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "File path, relative to your workspace."}},
            "required": ["path"],
        },
    },
    "list_files": {
        "name": "list_files",
        "description": "List files and directories in your workspace (directories end with /).",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Optional sub-directory. Defaults to the workspace root."}},
        },
    },
    "edit_file": {
        "name": "edit_file",
        "description": (
            "Edit a text file in your workspace by replacing 'old_str' with 'new_str'. "
            "'old_str' must match exactly once. To create a new file, use an empty 'old_str'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path, relative to your workspace."},
                "old_str": {"type": "string", "description": "Exact text to replace (empty to create a file)."},
                "new_str": {"type": "string", "description": "Replacement text."},
            },
            "required": ["path", "old_str", "new_str"],
        },
    },
    "run_python": {
        "name": "run_python",
        "description": (
            "Run a Python file from your workspace and get its exit code, stdout and stderr. "
            f"Use it to check your own code. Times out after {RUN_TIMEOUT_S} seconds."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Python file, relative to your workspace."}},
            "required": ["path"],
        },
    },
}
