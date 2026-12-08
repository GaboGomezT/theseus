"""Expert definitions (D-007, D-014, D-017, D-019, D-021)."""

import pytest

from harness.events import Criterion
from harness.experts import EXPERTS, IMPLEMENTER, TEST_WRITER
from harness.tools import TOOL_DEFINITIONS

CRITERIA = [Criterion(id="C1", text="matches status"), Criterion(id="C2", text='"paid" matches "P"')]


@pytest.mark.parametrize("expert", EXPERTS.values(), ids=lambda e: e.role)
def test_every_expert_submits_files_through_a_strict_submit_tool(expert):
    submit = expert.config.submit_definition
    assert submit["name"] == "submit"
    assert submit["strict"] is True  # D-021
    schema = submit["input_schema"]
    assert "files" in schema["required"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])  # strict mode needs every field required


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


@pytest.mark.parametrize("expert", EXPERTS.values(), ids=lambda e: e.role)
def test_brief_contains_goal_and_every_given_criterion(expert):
    brief = expert.build_brief("Implement filter_orders", CRITERIA)
    assert "Implement filter_orders" in brief
    assert '- C1: matches status' in brief
    assert '- C2: "paid" matches "P"' in brief


@pytest.mark.parametrize("expert", EXPERTS.values(), ids=lambda e: e.role)
def test_brief_only_lists_the_criteria_it_was_given(expert):
    brief = expert.build_brief("goal", CRITERIA[:1])  # e.g. C2 dropped by a fault
    assert "C2" not in brief


@pytest.mark.parametrize("expert", EXPERTS.values(), ids=lambda e: e.role)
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
