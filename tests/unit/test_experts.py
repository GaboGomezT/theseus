"""Expert definitions (D-007, D-014, D-017, D-019, D-021, D-045, D-046, D-049)."""

import json

import pytest
from pydantic import BaseModel

from harness.artifacts import Prd, Research
from harness.events import Criterion
from harness.experts import ANALYST, ARCHITECT, EXPERTS, IMPLEMENTER, RESEARCHER, TEST_WRITER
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


# ---------- Researcher (D-042, D-044, D-045) ----------


def _same_shape(schema: dict, model: type[BaseModel]):
    """The submit schema has exactly the model's fields, all the way down."""
    assert set(schema["properties"]) == set(model.model_fields)
    for name, field in model.model_fields.items():
        prop = schema["properties"][name]
        inner = field.annotation.__args__[0] if prop["type"] == "array" else field.annotation
        if isinstance(inner, type) and issubclass(inner, BaseModel):
            _same_shape(prop["items"] if prop["type"] == "array" else prop, inner)


def test_researcher_submit_matches_the_research_artifact():
    _same_shape(RESEARCHER.config.submit_definition["input_schema"], Research)


HAND_IN = {
    "findings": [{"id": "F1", "text": "Status is stored as a code", "source": {"location": "orders.json", "excerpt": '"st": "P"'}}],
    "plan": {"goal": "Filter orders", "in_scope": [{"id": "S1", "text": "Filter by status", "cites": ["F1"]}],
             "out_of_scope": [{"id": "S2", "text": "Pagination", "cites": []}],
             "open_questions": [{"id": "Q1", "text": "Does P mean paid?"}]},
}


def test_a_researcher_hand_in_parses_as_research():
    assert Research.model_validate(HAND_IN).findings[0].source.location == "orders.json"


def test_researcher_reads_and_fetches_but_cannot_write_or_run_code():
    assert {"read_file", "list_files", "fetch_url"} <= set(RESEARCHER.tools)
    assert not {"edit_file", "run_python"} & set(RESEARCHER.tools)


def test_only_the_researcher_can_search_the_web():  # D-044
    assert RESEARCHER.config.web_search_cap == 5
    assert all(e.config.web_search_cap == 0 for e in EXPERTS.values() if e is not RESEARCHER)


def test_researcher_brief_names_the_input_files_and_the_search_budget():
    brief = RESEARCHER.build_brief("Filter orders by status", ["orders.json", "notes.md"])
    assert "Filter orders by status" in brief
    assert "- orders.json\n- notes.md" in brief
    assert "up to 5 web searches" in brief
    assert "rejected" not in brief and "previous hand-in" not in brief


def test_researcher_retry_gets_the_feedback_and_its_rejected_hand_in():  # D-045
    retry = RESEARCHER.build_brief("goal", ["orders.json"], feedback="- V3: F1's excerpt does not appear",
                                   previous=HAND_IN)
    assert "- V3: F1's excerpt does not appear" in retry
    previous = retry.split("Your previous hand-in:\n", 1)[1]
    assert json.loads(previous) == HAND_IN


# ---------- Product analyst (D-046, D-047, D-049) ----------

PRD_HAND_IN = {
    "requirements": [{"id": "R1", "text": "'paid' also matches legacy 'P'", "cites": ["S1", "F1"], "rationale": "F1"}],
    "open_questions": [{"id": "Q1", "text": "Does P mean paid?", "assumption": "Yes", "requirements": ["R1"]}],
}


def test_analyst_submit_matches_the_prd_artifact():
    _same_shape(ANALYST.config.submit_definition["input_schema"], Prd)
    assert Prd.model_validate(PRD_HAND_IN).open_questions[0].requirements == ["R1"]


def test_analyst_has_no_tools_but_submit():  # D-046
    assert ANALYST.tools == []


def test_analyst_brief_is_the_accepted_research_as_json():  # D-049
    research = Research.model_validate(HAND_IN)
    brief = ANALYST.build_brief(research)
    assert json.loads(brief.split("Accepted research:\n", 1)[1]) == HAND_IN
    assert "rejected" not in brief


def test_analyst_retry_gets_the_feedback_and_its_rejected_prd():
    retry = ANALYST.build_brief(Research.model_validate(HAND_IN), feedback="- V7: Q2 is not in the PRD's open questions",
                                previous=PRD_HAND_IN)
    assert "- V7: Q2 is not in the PRD's open questions" in retry
    assert json.loads(retry.split("Your previous PRD:\n", 1)[1]) == PRD_HAND_IN


# ---------- Architect (D-050) ----------


def test_architect_submit_matches_the_spec_artifact():
    from harness.artifacts import Spec
    _same_shape(ARCHITECT.config.submit_definition["input_schema"], Spec)


def test_architect_reads_existing_code_but_cannot_write_run_or_fetch():
    assert ARCHITECT.tools == ["read_file", "list_files"]


def test_architect_brief_has_the_task_prd_and_research_and_on_retry_its_spec():
    research, prd = Research.model_validate(HAND_IN), Prd.model_validate(PRD_HAND_IN)
    brief = ARCHITECT.build_brief("Implement filter_orders", prd, research)
    assert "Implement filter_orders" in brief and '"R1"' in brief and '"F1"' in brief
    assert "rejected" not in brief
    retry = ARCHITECT.build_brief("goal", prd, research, feedback="- V8: no unit", previous={"units": []})
    assert "- V8: no unit" in retry
    assert json.loads(retry.split("Your previous spec:\n", 1)[1]) == {"units": []}
