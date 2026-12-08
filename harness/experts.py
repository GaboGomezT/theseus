"""Expert definitions: what each role is told, which tools it gets, and how it hands in (D-007, D-017, D-021).

An expert is data, not a class with behaviour: the agent loop runs any of them the same way.
The orchestrator decides what goes into a brief (e.g. which criteria, after faults) and
calls the expert's brief builder; the expert only decides how that brief is worded.
"""

from collections.abc import Callable
from dataclasses import dataclass

from harness.agent_loop import ExpertConfig
from harness.events import Criterion


@dataclass(frozen=True)
class Expert:
    role: str
    tools: list[str]                     # tool names for its Toolbox (D-016)
    config: ExpertConfig                 # system prompt, submit tool
    build_brief: Callable[..., str]


def _criteria_lines(criteria: list[Criterion]) -> str:
    return "\n".join(f"- {c.id}: {c.text}" for c in criteria)


def _submit_files(description: str, extra: dict | None = None) -> dict:
    properties = {
        "files": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Files you produced, relative to your workspace.",
        },
        **(extra or {}),
    }
    return {
        "name": "submit",
        "description": description,
        "strict": True,  # the API guarantees the hand-in matches this schema (D-021)
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


# ---------- Test writer (D-007, D-009, D-010, D-019) ----------

TEST_WRITER_PROMPT = """You are the test writer in a team that builds software.
You turn acceptance criteria into pytest tests. Someone else writes the implementation;
you will never see it, and it will never see your tests.

Rules:
- Write one pytest file in your workspace, named test_<something>.py.
- Write at least one test per criterion. Every test name must start with test_<criterion id>_,
  for example test_C2_paid_includes_legacy_P. A test covers exactly one criterion.
- A test must depend only on its own criterion: choose inputs that no other criterion affects.
  For example, a sorting test must not use a status whose matching rule is another criterion,
  or a code that breaks that other criterion would also fail the sorting test.
- Import the code under test exactly as the interface says; it will sit next to your test file
  when the tests run, together with the same input files you have in your workspace.
- Read the input files to compute exact expected values. Assert exact results, not just types or lengths.
- Write a test for every criterion as given, even if criteria seem to conflict. Judging the
  criteria is not your job.
- You cannot run the tests. Always work through your tools. When the file is complete, finish by
  calling submit with the file name."""


def build_test_writer_brief(goal: str, criteria: list[Criterion], feedback: str | None = None) -> str:
    brief = f"Write pytest tests for this task.\n\nTask:\n{goal}\n\nAcceptance criteria:\n{_criteria_lines(criteria)}"
    if feedback:
        brief += f"\n\nYour previous test suite was rejected by the audit:\n{feedback}"
    return brief


TEST_WRITER = Expert(
    role="test_writer",
    tools=["read_file", "list_files", "edit_file"],  # no run_python (D-014)
    config=ExpertConfig(
        system_prompt=TEST_WRITER_PROMPT,
        submit_definition=_submit_files("Hand in your finished test file(s). Ends your attempt."),
    ),
    build_brief=build_test_writer_brief,
)


# ---------- Implementer (D-011, D-017) ----------

IMPLEMENTER_PROMPT = """You are the implementer in a team that builds software.
You write the code for a task from its acceptance criteria. An independent auditor will test
your code with tests you cannot see, so meet every criterion exactly as written.

Rules:
- Work only in your workspace. Implement the interface exactly as specified (file, function, signature).
- You may write your own scratch scripts and run them with run_python to check your work.
- Always work through your tools. When you're done, finish by calling submit with the files you
  produced and a short summary.
- If you believe some criteria cannot all be met together, submit your best implementation, list
  their IDs in conflicting_criteria, and explain why in the summary. Otherwise leave it empty.
- A conflict is only accepted when the audits show it: each criterion met in one attempt and failed
  in another, never all at once. So when a retry's feedback names a criterion you believe conflicts
  with another, change your code to meet the criterion the feedback names, even if that breaks the
  other one, and declare the conflict again. Resubmitting unchanged code proves nothing."""


def build_implementer_brief(goal: str, criteria: list[Criterion], feedback: str | None = None) -> str:
    brief = f"Implement this task.\n\nTask:\n{goal}\n\nAcceptance criteria:\n{_criteria_lines(criteria)}"
    if feedback:
        brief += f"\n\nFEEDBACK FROM THE AUDIT of your previous attempt (your code is still in your workspace):\n{feedback}"
    return brief


IMPLEMENTER = Expert(
    role="implementer",
    tools=["read_file", "list_files", "edit_file", "run_python"],
    config=ExpertConfig(
        system_prompt=IMPLEMENTER_PROMPT,
        submit_definition=_submit_files(
            "Hand in your implementation. Ends your attempt.",
            {
                "summary": {"type": "string", "description": "What you did, and any criteria you could not meet and why."},
                "conflicting_criteria": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "IDs of criteria that cannot all be met together, e.g. [\"C3\", \"C5\"]. Empty if none.",
                },
            },
        ),
    ),
    build_brief=build_implementer_brief,
)


EXPERTS = {e.role: e for e in (TEST_WRITER, IMPLEMENTER)}
