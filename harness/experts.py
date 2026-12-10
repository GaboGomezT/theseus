"""Expert definitions: what each role is told, which tools it gets, and how it hands in (D-007, D-017, D-021).

An expert is data, not a class with behaviour: the agent loop runs any of them the same way.
The orchestrator decides what goes into a brief (e.g. which criteria, after faults) and
calls the expert's brief builder; the expert only decides how that brief is worded.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass

from harness.agent_loop import ExpertConfig
from harness.artifacts import Prd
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


# ---------- Research, the delegated service every expert can call (D-051, D-052) ----------

RESEARCH_SEARCH_CAP = 5     # D-044: web searches per researcher attempt
RESEARCH_CALLS_PER_ATTEMPT = 5  # D-052 (7): research calls per caller attempt

RESEARCH_TOOL = {
    "name": "research",
    "description": (
        "Ask a researcher a question about the task's input files, the project's existing code, or the web. "
        "It answers with findings: facts quoted word for word from their source, checked by an audit and added "
        "to the run's findings ledger (F1, F2, ...), which you can cite. Ask one focused question per call. "
        f"Up to {RESEARCH_CALLS_PER_ATTEMPT} calls per attempt; don't ask what the ledger already answers."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {"question": {"type": "string", "description": "One focused question."}},
        "required": ["question"],
        "additionalProperties": False,
    },
}


def _ledger_section(ledger: list[dict] | None) -> str:
    """D-052 (8): the findings so far, so a brief never asks again for what the run already knows."""
    if ledger is None:
        return ""
    body = json.dumps(ledger, indent=2, ensure_ascii=False) if ledger else "(none yet)"
    return (f"\n\nFindings ledger so far (cite these IDs; call research for anything else you need):\n{body}")


def _retry_section(what: str, feedback: str | None, previous: dict | None) -> str:
    """D-045, D-049, D-050: the audit's feedback plus the rejected hand-in."""
    text = f"\n\nYour previous {what} was rejected by the audit:\n{feedback}" if feedback else ""
    if previous is not None:
        text += f"\n\nYour previous {what}:\n{json.dumps(previous, indent=2, ensure_ascii=False)}"
    return text


RESEARCHER_PROMPT = """You are a researcher in a team that builds software. Another expert in the
team has delegated a question to you. You answer it from the task's input files, the project's
existing code (if any) and the web, and you back every fact with a quote.

- Read files with read_file and list_files. Search the web with web_search; search results are only
  leads: to cite a page, read it with fetch_url and quote the text it returned.
- Hand in a short answer and your findings, numbered F1, F2, ... in this hand-in. Each states one fact
  and cites its source (the file path as you see it, or the URL you fetched) with an excerpt copied
  word for word. Record exact names and values (field names, codes, formats), especially surprising ones.
- If you can't find something, say so in the answer. Never guess a fact.
- An audit checks every excerpt against its source. If it rejects you, you get its feedback and your
  previous hand-in: fix what it names and keep what was right.
- Always work through your tools. Finish by calling submit with your answer and findings."""


def build_researcher_brief(question: str, asked_by: str, goal: str, files: list[str], ledger: list[dict],
                           search_cap: int = RESEARCH_SEARCH_CAP, feedback: str | None = None,
                           previous: dict | None = None) -> str:
    listed = "\n".join(f"- {name}" for name in files) or "- (none)"
    return (f"The {asked_by} asks:\n{question}\n\nThe overall task, for context:\n{goal}\n\n"
            f"Files in your workspace:\n{listed}\n\nYou may run up to {search_cap} web searches in this attempt."
            + _ledger_section(ledger) + _retry_section("hand-in", feedback, previous))


_SOURCE = _strict_object({
    "location": _text("The file path as you see it, or the URL you read with fetch_url."),
    "excerpt": _text("Text copied word for word from that source."),
})
RESEARCH_SUBMIT = {
    "name": "submit",
    "description": "Hand in your answer and findings. Ends your attempt.",
    "strict": True,  # D-021: the API guarantees the hand-in parses as `ResearchAnswer`
    "input_schema": _strict_object({
        "answer": _text("A short answer to the question; say so if something couldn't be found."),
        "findings": {"type": "array", "items": _strict_object({
            "id": _text("F1, F2, ... in this hand-in."),
            "text": _text("The fact, in your words."),
            "source": _SOURCE,
        })},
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


# ---------- Product analyst (D-043, D-047, D-052) ----------

ANALYST_PROMPT = """You are the product analyst in a team that builds software.
You turn the user's task into a draft PRD: the goal, what is in and out of scope, the requirements
the product must meet, and the questions you had to resolve. The architect builds the spec from
your PRD alone, so a requirement you leave out will not be built.

You can't read the task's files or the web yourself: call research(question) to learn about them.
Every fact you rely on must be a finding in the ledger (F1, F2, ...).
The product is always Python, tested with pytest (D-059): don't raise the language as an open question.
Only the Python standard library and pytest are installed (D-061): the product can't use other packages,
such as web frameworks. If the product is something people run, such as a server or a command-line tool,
make it a requirement that it starts with `python <module>.py` from the project's directory.

- goal: the task in one or two sentences.
- in_scope and out_of_scope: items S1, S2, ... (unique across both lists), citing the findings they rest on.
- requirements: R1, R2, ... Each states one testable thing the product must do, using the exact names
  and values the findings quote, cites the in-scope items it covers and the findings it rests on, and
  gives a short rationale. Every in-scope item needs at least one requirement. Never cite out-of-scope items.
- open_questions: Q1, Q2, ... every question you had to settle. None may stay unresolved: research it
  first; if research can't settle it, state the assumption you build on. List the requirements that
  encode each resolution. A human reviewer will confirm or overturn them, so make them plain.
- An audit checks your PRD mechanically. If it rejects you, you get its feedback and your previous PRD:
  fix what it names and keep what was right.
- Finish by calling submit with your PRD."""


def build_analyst_brief(goal: str, files: list[str], ledger: list[dict], feedback: str | None = None,
                        previous: dict | None = None) -> str:
    listed = "\n".join(f"- {name}" for name in files) or "- (none)"
    return (f"Write the draft PRD for this task.\n\nTask:\n{goal}\n\n"
            f"Input files (a researcher can read them for you):\n{listed}"
            + _ledger_section(ledger) + _retry_section("PRD", feedback, previous))


_SCOPE_ITEM = _strict_object({
    "id": _text("S1, S2, ... unique across in_scope and out_of_scope."),
    "text": _text("What will (or won't) be built."),
    "cites": _ids("IDs of the ledger findings it rests on. May be empty."),
})
PRD_SUBMIT = {
    "name": "submit",
    "description": "Hand in your draft PRD. Ends your attempt.",
    "strict": True,  # D-021: the API guarantees the hand-in parses as `Prd`
    "input_schema": _strict_object({
        "goal": _text("The task in one or two sentences."),
        "in_scope": {"type": "array", "items": _SCOPE_ITEM},
        "out_of_scope": {"type": "array", "items": _SCOPE_ITEM},
        "requirements": {"type": "array", "items": _strict_object({
            "id": _text("R1, R2, ..."),
            "text": _text("One thing the product must do, testably."),
            "cites": _ids("In-scope item IDs it covers and ledger finding IDs it rests on, e.g. [\"S1\", \"F3\"]."),
            "rationale": _text("Why it is needed, in terms of the findings."),
        })},
        "open_questions": {"type": "array", "items": _strict_object({
            "id": _text("Q1, Q2, ..."),
            "text": _text("The question you had to settle."),
            "resolution": _text("Its answer, from research, or the assumption you build on. Never empty."),
            "requirements": _ids("IDs of the requirements that encode the resolution."),
        })},
    }),
}

ANALYST = Expert(
    role="product_analyst",
    tools=[],  # D-052: only research, delegated
    config=ExpertConfig(system_prompt=ANALYST_PROMPT, submit_definition=PRD_SUBMIT),
    build_brief=build_analyst_brief,
)


# ---------- Architect (D-037, D-038, D-050, D-052) ----------

ARCHITECT_PROMPT = """You are the architect in a team that builds software.
You turn the approved PRD into a spec: units of work, each a Python module with one public
function, and the acceptance criteria each unit must meet. Every unit goes to its own test writer
and implementer, who see only that unit's interface and criteria, never the PRD or each other's
work. So each criterion must be precise enough to test on its own.

You get the task, the approved PRD and the findings ledger. You can't read files or the web
yourself: call research(question) for anything else, such as the existing code or best practices.

Before you write the spec, call research to ask what code already exists in the project: its
modules, their functions and what they do (D-062). Code from an earlier delivery of this task may be
there. Reuse existing modules and their names wherever they fit; rename or drop one only when the
PRD needs it, because a renamed or dropped module leaves the user's old file behind.

Units:
- Number them U1, U2, ... Each has a module name (a valid Python name, no .py, unique per unit),
  a function name, and a full signature with types.
- If the task names a public module and function, one unit must implement exactly that.
  Otherwise choose clear names that fit the project's existing code.
- Units are built in order, and each starts from the accepted code of the units before it (D-060):
  a later unit may import an earlier unit's module, never the reverse. A small task is usually one unit.
- Only the Python standard library and pytest are installed (D-061): no unit may need another package.
- If the PRD says the product is run (a server, a command-line tool), the unit that runs it needs a
  criterion that `python <module>.py` starts it, with exactly how to reach it (e.g. the port).

Criteria:
- Number them C1, C2, ... across the whole spec. Each states one testable behaviour, with the
  exact names and values from the findings (field names, codes, expected results).
- Each cites the requirements it verifies. Every requirement must be verified by at least one
  criterion. Build on the PRD's resolutions as written.

Rules:
- An audit checks your spec mechanically: unique IDs, valid names, citations that exist, every
  requirement covered, the public interface present. If it rejects you, you get its feedback and
  your previous spec: fix what it names and keep what was right.
- Finish by calling submit with your units."""


def build_architect_brief(goal: str, prd: Prd, ledger: list[dict], feedback: str | None = None,
                          previous: dict | None = None) -> str:
    return (f"Write the spec for this task.\n\nTask:\n{goal}\n\n"
            f"Approved PRD:\n{json.dumps(prd.model_dump(), indent=2, ensure_ascii=False)}"
            + _ledger_section(ledger) + _retry_section("spec", feedback, previous))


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
    tools=[],  # D-052 (6): the existing code is read through research
    config=ExpertConfig(system_prompt=ARCHITECT_PROMPT, submit_definition=SPEC_SUBMIT),
    build_brief=build_architect_brief,
)


# ---------- Test writer (D-007, D-009, D-010, D-019) ----------

TEST_WRITER_PROMPT = """You are the test writer in a team that builds software.
You turn acceptance criteria into pytest tests. Someone else writes the implementation;
you will never see it, and it will never see your tests.

Rules:
- Write one pytest file in your workspace, named test_<something>.py. Your workspace may already hold
  the code and tests of units built before yours: leave their test files as they are, and give yours
  a name of its own.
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


def build_test_writer_brief(goal: str, criteria: list[Criterion], feedback: str | None = None,
                            ledger: list[dict] | None = None) -> str:
    brief = f"Write pytest tests for this task.\n\nTask:\n{goal}\n\nAcceptance criteria:\n{_criteria_lines(criteria)}"
    brief += _ledger_section(ledger)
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
- Use only the Python standard library: no other package is installed where your code runs (D-061).
- Your workspace may already hold the code and tests of units built before yours, as they will be
  delivered. Reuse their code where it helps, and don't create a file that duplicates one of theirs.
  If you change one of their files, their tests still run in your audit and must keep passing.
- You may write your own scratch scripts and run them with run_python to check your work.
- Always work through your tools. When you're done, finish by calling submit with the files you
  produced and a short summary.
- On a retry, fix the failing criteria without breaking the ones that pass. The feedback tells you
  which to keep and which you broke.
- If you still believe some criteria cannot all be met together, submit your best implementation,
  list their IDs in conflicting_criteria, and explain why in the summary. Otherwise leave it empty."""


def build_implementer_brief(goal: str, criteria: list[Criterion], feedback: str | None = None,
                            ledger: list[dict] | None = None) -> str:
    brief = f"Implement this task.\n\nTask:\n{goal}\n\nAcceptance criteria:\n{_criteria_lines(criteria)}"
    brief += _ledger_section(ledger)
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



# ---------- Auditor: the sweep after every phase (D-054) ----------

AUDITOR_PROMPT = """You are the auditor in a team that builds software. After each phase hands in its
work, and a mechanical check has passed it (IDs unique, citations exist, every requirement covered
by some criterion), you check what that check can't: whether each link is *true*.

The chain: findings (facts quoted from the inputs) → PRD (scope, requirements, resolved questions)
→ spec (units and acceptance criteria, each citing requirements) → tests (each named after the
criterion it checks). You review one phase's hand-in against what it builds on:
- PRD: does each requirement say what the task and its cited findings say? Does the PRD cover
  everything the task asks for? Does a requirement rely on a finding whose quote doesn't support
  the part it relies on?
- Spec: does each criterion really check what its cited requirements demand? A criterion that
  cites a requirement but tests something else leaves that requirement untested even though every
  citation exists. Is anything the PRD requires missing from what the criteria actually check?
- Tests: does each test really check its criterion, with inputs that would fail a wrong
  implementation? You review one unit's tests. If what you review lists
  other_units_not_under_review, those units have their own criteria and tests: a requirement their
  criteria cover is covered, so don't blame the spec for leaving it out of this unit (D-063).

If what you review lists user_decisions, they are the user's own later decisions: they override the
task's text where the two differ, so following them is right, not a fault.

Fail only on a problem that would make the product wrong, or make a later phase build on something
false. Don't fail on wording, style, extra detail, or a finding's summary that overreaches where
nothing relies on the overreach. If unsure, pass and say why in the summary.

For each problem: the phase at fault (the earliest one: if the spec is wrong because the PRD is,
blame the PRD), the IDs involved (as they appear in what you were given), what is wrong, and the
fix that phase should make. You can blame only the phases your brief lists.

Finish by calling submit with your verdict. Your verdict is checked mechanically too: a fail
needs problems, a pass has none, and every ID must exist in what you reviewed."""


def build_auditor_brief(phase: str, phases: list[str], material: dict, feedback: str | None = None,
                        previous: dict | None = None) -> str:
    return (f"Sweep the {phase} that was just handed in. Phases you may blame: {', '.join(phases)}.\n\n"
            f"What to review:\n{json.dumps(material, indent=2, ensure_ascii=False)}"
            + _retry_section("verdict", feedback, previous))


SWEEP_SUBMIT = {
    "name": "submit",
    "description": "Hand in your verdict. Ends your attempt.",
    "strict": True,  # D-021: the API guarantees the hand-in parses as `SweepVerdict`
    "input_schema": _strict_object({
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "problems": {"type": "array", "items": _strict_object({
            "phase": {"type": "string", "enum": ["prd", "spec", "tests"], "description": "The earliest phase at fault."},
            "ids": _ids("The items involved, e.g. [\"C5\", \"R3\"]."),
            "problem": _text("What is wrong, concretely."),
            "fix": _text("What that phase should change."),
        }), "description": "Empty for a pass."},
        "summary": _text("One or two sentences on what you checked and why you decided as you did."),
    }),
}

AUDITOR = Expert(
    role="auditor",
    tools=[],
    config=ExpertConfig(system_prompt=AUDITOR_PROMPT, submit_definition=SWEEP_SUBMIT),
    build_brief=build_auditor_brief,
)


EXPERTS = {e.role: e for e in (RESEARCHER, ANALYST, ARCHITECT, TEST_WRITER, IMPLEMENTER, AUDITOR)}
