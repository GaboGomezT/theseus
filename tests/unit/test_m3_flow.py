"""The M3 flow with scripted fake experts: research → PRD → gate → spec → one pair per unit (D-036, D-037).

Real audits (rules V1–V8, pytest for the units), no model.
"""

import json
from dataclasses import replace

from harness.orchestrator import Orchestrator, Scenario
from tests.scenarios.filter_orders import scenario as filter_orders
from tests.unit.fakes import FakeClient, api_error, reply, tool_use
from tests.unit.test_orchestrator import CORRECT, SUITE, write_and_submit

RESEARCH = {
    "findings": [{"id": "F1", "text": "Some orders use the legacy status code P",
                  "source": {"location": "orders.json", "excerpt": '"status": "P"'}}],
    "plan": {"goal": "Filter orders by status", "in_scope": [{"id": "S1", "text": "Filter by status", "cites": ["F1"]}],
             "out_of_scope": [{"id": "S2", "text": "Pagination", "cites": []}],
             "open_questions": [{"id": "Q1", "text": "Does P mean paid?"}]},
}
PRD = {
    "requirements": [{"id": "R1", "text": "'paid' also matches 'P'", "cites": ["S1", "F1"], "rationale": "F1"}],
    "open_questions": [{"id": "Q1", "text": "Does P mean paid?", "assumption": "Yes", "requirements": ["R1"]}],
}


def spec(module="filter_orders"):
    criteria = [{"id": f"C{i}", "text": f"criterion {i}", "cites": ["R1"]} for i in range(1, 5)]
    return {"units": [{"id": "U1", "module": module, "function": "filter_orders",
                       "signature": "filter_orders(status: str) -> list[dict]", "criteria": criteria}]}


def submit(hand_in):
    return [reply(tool_use("submit", hand_in))]


FULL = (submit(RESEARCH) + submit(PRD) + submit(spec())
        + write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="done"))


def run(tmp_path, script, scenario=None):
    client = FakeClient(script)
    scenario = scenario or Scenario.load(filter_orders, "full")
    orch = Orchestrator(client, scenario, runs_root=tmp_path, run_id="r1", sleep=lambda s: None)
    return orch, orch.run(), client


def first_brief(client, n):
    return [r["messages"][0]["content"] for r in client.requests if len(r["messages"]) == 1][n]


def test_the_full_flow_runs_research_prd_spec_then_a_pair_per_unit(tmp_path):
    _, state, _ = run(tmp_path, FULL)
    assert state.status == "completed", state.reason
    assert [(t.task_id, t.expert, t.status) for t in state.tasks.values()] == [
        ("T1", "researcher", "accepted"), ("T2", "product_analyst", "accepted"), ("T3", "architect", "accepted"),
        ("T4", "test_writer", "accepted"), ("T5", "implementer", "accepted")]
    t4, t5 = state.tasks["T4"], state.tasks["T5"]
    assert (t4.unit, t4.module, t4.function, t4.depends_on) == ("U1", "filter_orders.py", "filter_orders", ["T3"])
    assert t5.depends_on == ["T4"]
    assert [c.id for c in t5.criteria] == ["C1", "C2", "C3", "C4"]  # the architect's criteria


def test_the_prd_gate_is_auto_approved_and_lists_what_to_confirm(tmp_path):  # D-043, D-047
    _, state, _ = run(tmp_path, FULL)
    [review] = state.reviews
    assert (review.task_id, review.decision, review.by) == ("T2", "approved", "auto")
    assert review.to_confirm == ["Q1: Does P mean paid? → assumed: Yes"]


def test_each_artifact_is_rendered_for_people(tmp_path):
    _, _, _ = run(tmp_path, FULL)
    run_dir = tmp_path / "r1"
    assert "**S1** Filter by status [F1]" in (run_dir / "plan.md").read_text()
    prd = (run_dir / "prd.md").read_text()
    assert "auto-approved" in prd and "assumed: Yes [R1]" in prd
    assert "## U1: `filter_orders.filter_orders`" in (run_dir / "spec.md").read_text()


def test_each_expert_gets_the_upstream_artifact_it_builds_on(tmp_path):  # D-045, D-049, D-050
    _, _, client = run(tmp_path, FULL)
    assert "- orders.json" in first_brief(client, 0)
    assert json.loads(first_brief(client, 1).split("Accepted research:\n", 1)[1]) == RESEARCH
    architect = first_brief(client, 2)
    assert '"R1"' in architect and '"F1"' in architect
    assert "C1: criterion 1" in first_brief(client, 3)


def test_only_the_researcher_and_the_unit_experts_get_the_input_files(tmp_path):  # D-046, D-050
    run(tmp_path, FULL)
    run_dir = tmp_path / "r1"
    assert (run_dir / "research" / "orders.json").exists()
    assert (run_dir / "U1" / "tests" / "orders.json").exists()
    assert not (run_dir / "analyst" / "orders.json").exists()
    assert not (run_dir / "architect" / "orders.json").exists()


def test_the_architect_gets_a_copy_of_the_existing_code(tmp_path):  # D-050
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "legacy.py").write_text("def old(): ...\n")
    _, _, client = run(tmp_path, FULL, replace(Scenario.load(filter_orders, "full"), repo=repo))
    assert (tmp_path / "r1" / "architect" / "legacy.py").exists()
    assert {"read_file", "list_files"} <= {t["name"] for t in client.requests[2]["tools"]}


def test_a_spec_without_the_public_interface_is_retried_with_its_rejected_spec(tmp_path):  # V8, D-050
    script = (submit(RESEARCH) + submit(PRD) + submit(spec(module="orders_api")) + submit(spec())
              + write_and_submit("test_orders.py", SUITE) + write_and_submit("filter_orders.py", CORRECT, summary="ok"))
    _, state, client = run(tmp_path, script)
    t3 = state.tasks["T3"]
    assert [a.audit.verdict for a in t3.attempts] == ["reject", "accept"]
    assert any(e.startswith("V8: no unit implements") for e in t3.attempts[0].audit.evidence)
    retry = first_brief(client, 3)
    assert "V8: no unit implements" in retry
    assert json.loads(retry.split("Your previous spec:\n", 1)[1]) == spec(module="orders_api")
    assert state.status == "completed"


def test_resume_rebuilds_the_unit_tasks_from_the_log_without_creating_them_twice(tmp_path):  # D-029, D-037
    script = (submit(RESEARCH) + submit(PRD) + submit(spec()) + write_and_submit("test_orders.py", SUITE)
              + [api_error(401)])
    orch, state, _ = run(tmp_path, script)
    assert state.status == "stopped" and "T5" in state.reason
    again = Orchestrator(FakeClient(write_and_submit("filter_orders.py", CORRECT, summary="done")),
                         Scenario.load(filter_orders, "full"), runs_root=tmp_path, run_id="r1", sleep=lambda s: None)
    state = again.resume()
    assert state.status == "completed", state.reason
    assert list(state.tasks) == ["T1", "T2", "T3", "T4", "T5"]
    assert len(state.reviews) == 1


def test_the_record_shows_units_and_the_review_gate(tmp_path):
    from harness.report import render_run, render_trail
    orch, state, _ = run(tmp_path, FULL)
    text = render_run(state)
    assert "Unit U1: filter_orders in filter_orders.py" in text
    assert "REVIEW GATE (prd): APPROVED by auto." in text
    assert "to confirm: Q1: Does P mean paid? → assumed: Yes" in text
    assert "review gate prd: approved by auto; 1 item(s) to confirm" in render_trail(orch.log.read(), "product_analyst")
