"""Expert definitions (D-007, D-014, D-017, D-019, D-021, D-050, D-052)."""

import json

import pytest
from pydantic import BaseModel

from harness.artifacts import Prd, ResearchAnswer, Spec, SweepVerdict
from harness.events import Criterion
from harness.experts import ANALYST, ARCHITECT, AUDITOR, EXPERTS, IMPLEMENTER, RESEARCH_TOOL, RESEARCHER, TEST_WRITER
from harness.tools import TOOL_DEFINITIONS

CRITERIA = [Criterion(id="C1", text="matches status"), Criterion(id="C2", text='"paid" matches "P"')]
BUILDERS = [TEST_WRITER, IMPLEMENTER]  # the experts that work from criteria and hand in files


def _objects(schema):
    """Every object schema inside a JSON schema, the top one included."""
    if schema.get("type") == "object":
        yield schema
        for prop in schema["properties"].values():
            yield from _objects(prop)
    elif schema.get("type") == "array":
        yield from _objects(schema["items"])


@pytest.mark.parametrize("expert", EXPERTS.values(), ids=lambda e: e.role)
def test_every_expert_hands_in_through_a_strict_submit_tool(expert):
    submit = expert.config.submit_definition
    assert submit["name"] == "submit"
    assert submit["strict"] is True  # D-021
    for obj in _objects(submit["input_schema"]):  # strict mode, at every level
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])


@pytest.mark.parametrize("expert", BUILDERS, ids=lambda e: e.role)
def test_builders_hand_in_files(expert):
    assert "files" in expert.config.submit_definition["input_schema"]["required"]


@pytest.mark.parametrize("expert", EXPERTS.values(), ids=lambda e: e.role)
def test_every_prompt_says_to_finish_by_calling_submit(expert):
    assert "calling submit" in expert.config.system_prompt


@pytest.mark.parametrize("expert", EXPERTS.values(), ids=lambda e: e.role)
def test_every_expert_only_gets_tools_that_exist(expert):
    assert set(expert.tools) <= TOOL_DEFINITIONS.keys()


def test_test_writer_cannot_run_code_but_implementer_can():
    assert "run_python" not in TEST_WRITER.tools  # D-014
    assert "run_python" in IMPLEMENTER.tools


def test_implementer_submit_asks_for_a_summary():
    assert "summary" in IMPLEMENTER.config.submit_definition["input_schema"]["required"]


def test_test_writer_prompt_requires_the_criterion_naming_pattern():
    assert "test_<criterion id>_" in TEST_WRITER.config.system_prompt  # D-019


@pytest.mark.parametrize("expert", BUILDERS, ids=lambda e: e.role)
def test_brief_contains_goal_and_every_given_criterion(expert):
    brief = expert.build_brief("Implement filter_orders", CRITERIA)
    assert "Implement filter_orders" in brief
    assert '- C1: matches status' in brief
    assert '- C2: "paid" matches "P"' in brief


@pytest.mark.parametrize("expert", BUILDERS, ids=lambda e: e.role)
def test_brief_only_lists_the_criteria_it_was_given(expert):
    brief = expert.build_brief("goal", CRITERIA[:1])  # e.g. C2 dropped by a fault
    assert "C2" not in brief


@pytest.mark.parametrize("expert", BUILDERS, ids=lambda e: e.role)
def test_feedback_is_included_only_on_a_retry(expert):
    assert "audit" not in expert.build_brief("goal", CRITERIA).lower()
    retry = expert.build_brief("goal", CRITERIA, feedback="- C2 failed")
    assert "- C2 failed" in retry


def test_test_writer_prompt_requires_each_test_to_depend_only_on_its_criterion():
    assert "depend only on its own criterion" in TEST_WRITER.config.system_prompt  # D-024


def test_implementer_can_declare_conflicting_criteria():
    schema = IMPLEMENTER.config.submit_definition["input_schema"]
    assert schema["properties"]["conflicting_criteria"]["type"] == "array"  # D-025
    assert "conflicting_criteria" in IMPLEMENTER.config.system_prompt


def test_implementer_is_told_to_fix_without_breaking_what_passes():
    prompt = IMPLEMENTER.config.system_prompt
    assert "without breaking the ones that pass" in prompt  # D-027
    assert "even if that breaks" not in prompt              # D-026's advice to create alternation is gone


# ---------- Research, the delegated service (D-044, D-051, D-052) ----------


def _same_shape(schema: dict, model: type[BaseModel]):
    """The submit schema has exactly the model's fields, all the way down."""
    assert set(schema["properties"]) == set(model.model_fields)
    for name, field in model.model_fields.items():
        prop = schema["properties"][name]
        inner = field.annotation.__args__[0] if prop["type"] == "array" else field.annotation
        if isinstance(inner, type) and issubclass(inner, BaseModel):
            _same_shape(prop["items"] if prop["type"] == "array" else prop, inner)


@pytest.mark.parametrize("expert, model", [(RESEARCHER, ResearchAnswer), (ANALYST, Prd), (ARCHITECT, Spec), (AUDITOR, SweepVerdict)],
                         ids=lambda x: getattr(x, "role", ""))
def test_artifact_submits_match_their_models(expert, model):
    _same_shape(expert.config.submit_definition["input_schema"], model)


LEDGER = [{"id": "F1", "text": "P is a legacy code", "source": {"location": "orders.json", "excerpt": '"P"'}}]


def test_only_researchers_read_sources():  # D-052 (6)
    assert {"read_file", "list_files", "fetch_url"} <= set(RESEARCHER.tools)
    assert not {"edit_file", "run_python"} & set(RESEARCHER.tools)
    assert ANALYST.tools == [] and ARCHITECT.tools == []


def test_only_the_researcher_can_search_the_web():  # D-044
    assert RESEARCHER.config.web_search_cap == 5
    assert all(e.config.web_search_cap == 0 for e in EXPERTS.values() if e is not RESEARCHER)


def test_the_research_tool_takes_one_question():
    assert RESEARCH_TOOL["input_schema"]["required"] == ["question"]
    assert RESEARCH_TOOL["strict"] is True


def test_researcher_brief_has_the_question_who_asked_the_files_and_the_ledger():
    brief = RESEARCHER.build_brief("What does P mean?", "product analyst", "Filter orders", ["orders.json"], LEDGER)
    assert brief.startswith("The product analyst asks:\nWhat does P mean?")
    assert "- orders.json" in brief and "up to 5 web searches" in brief
    assert json.loads(brief.split("Findings ledger so far (cite these IDs; call research for anything else you need):\n", 1)[1]) == LEDGER


def test_researcher_retry_gets_the_feedback_and_its_rejected_hand_in():  # D-045
    previous = {"answer": "a", "findings": []}
    retry = RESEARCHER.build_brief("q", "architect", "g", [], [], feedback="- V3: F1's excerpt", previous=previous)
    assert "- V3: F1's excerpt" in retry
    assert json.loads(retry.split("Your previous hand-in:\n", 1)[1]) == previous


def test_analyst_brief_has_the_task_the_input_names_and_the_ledger():
    brief = ANALYST.build_brief("Filter orders", ["orders.json"], [])
    assert "Filter orders" in brief and "- orders.json" in brief and "(none yet)" in brief
    assert "rejected" not in brief


def test_analyst_is_told_no_question_may_stay_unresolved():  # V7, D-052 (9)
    assert "None may stay unresolved" in ANALYST.config.system_prompt


def test_architect_brief_has_the_task_the_prd_and_the_ledger_and_on_retry_its_spec():
    prd = Prd(goal="g", in_scope=[], out_of_scope=[], requirements=[], open_questions=[])
    brief = ARCHITECT.build_brief("Implement filter_orders", prd, LEDGER)
    assert "Implement filter_orders" in brief and '"goal": "g"' in brief and '"F1"' in brief
    retry = ARCHITECT.build_brief("goal", prd, [], feedback="- V8: no unit", previous={"units": []})
    assert "- V8: no unit" in retry
    assert json.loads(retry.split("Your previous spec:\n", 1)[1]) == {"units": []}


def test_unit_briefs_carry_the_ledger_only_when_given_one():
    assert "Findings ledger" not in TEST_WRITER.build_brief("g", CRITERIA)
    assert "Findings ledger" in IMPLEMENTER.build_brief("g", CRITERIA, ledger=LEDGER)
