"""Expert definitions: what each role is told, which tools it gets, and how it hands in (D-007, D-017, D-021).

An expert is data, not a class with behaviour: the agent loop runs any of them the same way.
The orchestrator decides what goes into a brief (e.g. which criteria, after faults) and
calls the expert's brief builder; the expert only decides how that brief is worded.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass

from harness.agent_loop import ExpertConfig
from harness.artifacts import Prd, Research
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


def _strict_object(properties: dict) -> dict:
    """A strict-mode object: every field required, nothing extra (D-021)."""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _text(description: str) -> dict:
    return {"type": "string", "description": description}


def _ids(description: str) -> dict:
    return {"type": "array", "items": {"type": "string"}, "description": description}


# ---------- Researcher (D-036, D-038, D-040, D-042, D-044, D-045, D-048) ----------

RESEARCH_SEARCH_CAP = 5  # D-044: web searches per attempt

RESEARCHER_PROMPT = """You are the researcher in a team that builds software.
You study the task's input files (and the web, when the task needs it) and hand in two things:
findings, the facts the team will build on, and a scope plan, what will and won't be built.
The product analyst turns your scope into requirements; nobody else reads the sources again,
so a fact you don't record is lost to the team.

Findings:
- Number them F1, F2, ... Each states one fact and cites its source: the input file name, or the
  URL you read with fetch_url, plus an excerpt copied word for word from it.
- Record exact names and values as they appear in the files (field names, codes, formats),
  especially anything a reader would not expect. Quote them; never paraphrase an excerpt.
- Search results are only leads. To cite a web page, read it with fetch_url and quote the text
  it returned. A page you didn't fetch can't be cited.

Scope plan:
- goal: the task in one or two sentences.
- in_scope: what will be built, numbered S1, S2, ... Each cites the findings it rests on.
- out_of_scope: what won't be built, numbered on from the in-scope items (S IDs are unique across
  both lists), so the team knows it was left out on purpose.
- open_questions: what you could not settle from the sources, numbered Q1, Q2, ... Each one is
  carried into the PRD and put to a human reviewer, so ask what the team really needs to know.

Rules:
- Always work through your tools. Read the input files with read_file; don't guess their contents.
- An audit checks your hand-in mechanically: unique IDs, citations that exist, and excerpts that
  appear word for word in the cited source. If it rejects you, you get its feedback and your
  previous hand-in: fix what it names and keep what was right.
- When you're done, finish by calling submit with your findings and plan."""


def build_researcher_brief(
    goal: str,
    input_files: list[str],
    search_cap: int = RESEARCH_SEARCH_CAP,
    feedback: str | None = None,
    previous: dict | None = None,
) -> str:
    """D-045: input file names, not contents; on a retry, the feedback plus the rejected hand-in."""
    files = "\n".join(f"- {name}" for name in input_files) or "- (none)"
    brief = (f"Research this task and hand in findings and a scope plan.\n\nTask:\n{goal}\n\n"
             f"Input files in your workspace:\n{files}\n\n"
             f"You may run up to {search_cap} web searches in this attempt.")
    if feedback:
        brief += f"\n\nYour previous hand-in was rejected by the audit:\n{feedback}"
    if previous is not None:
        brief += f"\n\nYour previous hand-in:\n{json.dumps(previous, indent=2, ensure_ascii=False)}"
    return brief


_SOURCE = _strict_object({
    "location": _text("The input file name, or the URL you read with fetch_url."),
    "excerpt": _text("Text copied word for word from that source."),
})
_SCOPE_ITEM = _strict_object({
    "id": _text("S1, S2, ... unique across in_scope and out_of_scope."),
    "text": _text("What will (or won't) be built."),
    "cites": _ids("IDs of the findings it rests on, e.g. [\"F1\"]. May be empty."),
})
RESEARCH_SUBMIT = {
    "name": "submit",
    "description": "Hand in your findings and scope plan. Ends your attempt.",
    "strict": True,  # D-021: the API guarantees the hand-in parses as `Research` (D-038, D-042)
    "input_schema": _strict_object({
        "findings": {"type": "array", "items": _strict_object({
            "id": _text("F1, F2, ..."),
            "text": _text("The fact, in your words."),
            "source": _SOURCE,
        })},
        "plan": _strict_object({
            "goal": _text("The task in one or two sentences."),
            "in_scope": {"type": "array", "items": _SCOPE_ITEM},
            "out_of_scope": {"type": "array", "items": _SCOPE_ITEM},
            "open_questions": {"type": "array", "items": _strict_object({
                "id": _text("Q1, Q2, ..."),
                "text": _text("A question the sources don't settle."),
            })},
        }),
    }),
}

RESEARCHER = Expert(
    role="researcher",
    tools=["read_file", "list_files", "fetch_url"],  # plus the provider's web search, via the cap (D-044)
    config=ExpertConfig(
        system_prompt=RESEARCHER_PROMPT,
        submit_definition=RESEARCH_SUBMIT,
        web_search_cap=RESEARCH_SEARCH_CAP,
    ),
    build_brief=build_researcher_brief,
)


# ---------- Product analyst (D-036, D-043, D-046, D-047, D-048, D-049) ----------

ANALYST_PROMPT = """You are the product analyst in a team that builds software.
You turn the researcher's accepted research into a draft PRD: the requirements the product must
meet, and the open questions a human reviewer must confirm. The architect builds the spec from
your PRD alone, so a requirement you leave out will not be built.

You get the research as JSON: findings (F1, F2, ...), each quoting its source; a scope plan with
in-scope and out-of-scope items (S1, S2, ...); and open questions (Q1, Q2, ...). It is all you
see: you can't read the sources yourself, so rely on the findings.

Requirements:
- Number them R1, R2, ... Each states one thing the product must do, testably and precisely,
  using the exact names and values the findings quote.
- Each cites what it rests on: the in-scope items it covers, and findings where it adds something
  the scope doesn't say. Never cite an out-of-scope item.
- Every in-scope item must be covered by at least one requirement.
- Give each a short rationale: why it is needed, in terms of the findings.

Open questions:
- Carry every question from the research into the PRD, keeping its ID. You may add new ones,
  numbered on after the research's.
- If the findings give you enough context, write down your assumption and the requirements that
  encode it. Otherwise leave the assumption empty and list no requirements.
- Either way, the question goes to a human reviewer for confirmation, so make the assumption
  plain enough to confirm or overturn.

Rules:
- An audit checks your PRD mechanically: unique IDs, citations that exist and are in scope,
  every in-scope item covered, every research question carried. If it rejects you, you get its
  feedback and your previous PRD: fix what it names and keep what was right.
- You have no tools but submit. Finish by calling submit with your requirements and open questions."""


def build_analyst_brief(research: Research, feedback: str | None = None, previous: dict | None = None) -> str:
    """D-049: the accepted research as JSON; on a retry, the feedback plus the rejected PRD."""
    brief = ("Write the draft PRD for this research.\n\nAccepted research:\n"
             + json.dumps(research.model_dump(), indent=2, ensure_ascii=False))
    if feedback:
        brief += f"\n\nYour previous PRD was rejected by the audit:\n{feedback}"
    if previous is not None:
        brief += f"\n\nYour previous PRD:\n{json.dumps(previous, indent=2, ensure_ascii=False)}"
    return brief


PRD_SUBMIT = {
    "name": "submit",
    "description": "Hand in your draft PRD. Ends your attempt.",
    "strict": True,  # D-021: the API guarantees the hand-in parses as `Prd`
    "input_schema": _strict_object({
        "requirements": {"type": "array", "items": _strict_object({
            "id": _text("R1, R2, ..."),
            "text": _text("One thing the product must do, testably."),
            "cites": _ids("In-scope item IDs it covers, and finding IDs it rests on, e.g. [\"S1\", \"F3\"]."),
            "rationale": _text("Why it is needed, in terms of the findings."),
        })},
        "open_questions": {"type": "array", "items": _strict_object({
            "id": _text("The research's Q ID, or a new one numbered after them."),
            "text": _text("The question."),
            "assumption": _text("Your assumed answer, or empty if the findings don't give enough context."),
            "requirements": _ids("IDs of the requirements that encode the assumption; empty if none."),
        })},
    }),
}

ANALYST = Expert(
    role="product_analyst",
    tools=[],  # D-046: only the research, in the brief
    config=ExpertConfig(system_prompt=ANALYST_PROMPT, submit_definition=PRD_SUBMIT),
    build_brief=build_analyst_brief,
)


# ---------- Architect (D-036, D-037, D-038, D-050) ----------

ARCHITECT_PROMPT = """You are the architect in a team that builds software.
You turn the approved PRD into a spec: units of work, each a Python module with one public
function, and the acceptance criteria each unit must meet. Every unit goes to its own test writer
and implementer, who see only that unit's interface and criteria, never the PRD or each other's
work. So each criterion must be precise enough to test on its own.

You get the task, the approved PRD (requirements R1, R2, ... and open questions with the
assumptions to build on) and the research it rests on (findings F1, F2, ... quoting the sources),
as JSON. Your workspace holds a read-only copy of the project's existing code, if there is any:
use list_files and read_file to fit the spec to it. You never see the task's input files; their
facts are in the findings.

Units:
- Number them U1, U2, ... Each has a module name (a valid Python name, no .py, unique per unit),
  a function name, and a full signature with types.
- The task names a public module and function: one unit must implement exactly that.
- Keep units self-contained: a unit's module must not import another unit's module. A small task
  is usually one unit.

Criteria:
- Number them C1, C2, ... across the whole spec. Each states one testable behaviour, with the
  exact names and values from the findings (field names, codes, expected results).
- Each cites the requirements it verifies. Every requirement must be verified by at least one
  criterion. Build on the PRD's assumptions as written.

Rules:
- An audit checks your spec mechanically: unique IDs, valid names, citations that exist, every
  requirement covered, the public interface present. If it rejects you, you get its feedback and
  your previous spec: fix what it names and keep what was right.
- Finish by calling submit with your units."""


def build_architect_brief(goal: str, prd: Prd, research: Research, feedback: str | None = None,
                          previous: dict | None = None) -> str:
    """D-050: the task, the approved PRD and the research as JSON; on a retry, feedback plus the rejected spec."""
    brief = (f"Write the spec for this task.\n\nTask:\n{goal}\n\n"
             f"Approved PRD:\n{json.dumps(prd.model_dump(), indent=2, ensure_ascii=False)}\n\n"
             f"Research it rests on:\n{json.dumps(research.model_dump(), indent=2, ensure_ascii=False)}")
    if feedback:
        brief += f"\n\nYour previous spec was rejected by the audit:\n{feedback}"
    if previous is not None:
        brief += f"\n\nYour previous spec:\n{json.dumps(previous, indent=2, ensure_ascii=False)}"
    return brief


SPEC_SUBMIT = {
    "name": "submit",
    "description": "Hand in your spec. Ends your attempt.",
    "strict": True,  # D-021: the API guarantees the hand-in parses as `Spec`
    "input_schema": _strict_object({
        "units": {"type": "array", "items": _strict_object({
            "id": _text("U1, U2, ..."),
            "module": _text("Module name, a valid Python name without .py, e.g. \"filter_orders\"."),
            "function": _text("The public function's name."),
            "signature": _text("The full signature with types, e.g. \"filter_orders(status: str) -> list[dict]\"."),
            "criteria": {"type": "array", "items": _strict_object({
                "id": _text("C1, C2, ... unique across the spec."),
                "text": _text("One testable behaviour, with exact names and values."),
                "cites": _ids("IDs of the requirements it verifies, e.g. [\"R2\"]."),
            })},
        })},
    }),
}

ARCHITECT = Expert(
    role="architect",
    tools=["read_file", "list_files"],  # read-only, on the existing code only (D-050)
    config=ExpertConfig(system_prompt=ARCHITECT_PROMPT, submit_definition=SPEC_SUBMIT),
    build_brief=build_architect_brief,
)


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
- On a retry, fix the failing criteria without breaking the ones that pass. The feedback tells you
  which to keep and which you broke.
- If you still believe some criteria cannot all be met together, submit your best implementation,
  list their IDs in conflicting_criteria, and explain why in the summary. Otherwise leave it empty."""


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


EXPERTS = {e.role: e for e in (RESEARCHER, ANALYST, ARCHITECT, TEST_WRITER, IMPLEMENTER)}
