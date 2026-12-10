"""The M3 flow with scripted fake experts (D-037, D-051, D-052): T1 analyst → gate → T2 architect →
a test-writer + implementer pair per unit, with research delegated as sub-tasks (T1.R1, ...).

Real audits (rules V1–V8, pytest for the units), no model. The fake client plays one script in
order, so a research call's researcher replies sit between its caller's replies, and the auditor's
sweep verdict follows every PRD, spec and test suite that passes its rules (D-054).
"""

import json
from dataclasses import replace

import pytest

from harness.orchestrator import Orchestrator, Scenario
from harness.report import render_run
from tests.scenarios.filter_orders import scenario as filter_orders
from tests.unit.fakes import FakeClient, SimulatedCrash, api_error, reply, tool_use
from tests.unit.test_orchestrator import CORRECT, SUITE, write_and_submit

ANSWER = {"answer": "Orders use statuses like paid, and a legacy code P.",
          "findings": [{"id": "F1", "text": "Some orders use the legacy status code P",
                        "source": {"location": "orders.json", "excerpt": '"status": "P"'}}]}
PRD = {
    "goal": "Filter orders by status",
    "in_scope": [{"id": "S1", "text": "Filter by status", "cites": ["F1"]}],
    "out_of_scope": [{"id": "S2", "text": "Pagination", "cites": []}],
    "requirements": [{"id": "R1", "text": "'paid' also matches 'P'", "cites": ["S1", "F1"], "rationale": "F1"}],
    "open_questions": [{"id": "Q1", "text": "Does P mean paid?", "resolution": "Yes", "requirements": ["R1"]}],
}


def spec(module="filter_orders"):
    criteria = [{"id": f"C{i}", "text": f"criterion {i}", "cites": ["R1"]} for i in range(1, 5)]
    return {"units": [{"id": "U1", "module": module, "function": "filter_orders",
                       "signature": "filter_orders(status: str) -> list[dict]", "criteria": criteria}]}


def submit(hand_in):
    return [reply(tool_use("submit", hand_in))]


def ask(question, id="q1"):
    return reply(tool_use("research", {"question": question}, id=id))


PASS = submit({"verdict": "pass", "problems": [], "summary": "every link holds"})


def swept(hand_in):
    """A hand-in that passes its rules, then the auditor's passing sweep of it."""
    return submit(hand_in) + PASS


ANALYST_WITH_RESEARCH = [ask("What statuses exist?")] + submit(ANSWER) + swept(PRD)
UNITS = write_and_submit("test_orders.py", SUITE) + PASS + write_and_submit("filter_orders.py", CORRECT, summary="done")
FULL = ANALYST_WITH_RESEARCH + swept(spec()) + UNITS


def run(tmp_path, script, scenario=None):
    client = FakeClient(script)
    scenario = scenario or Scenario.load(filter_orders, "end-to-end")
    orch = Orchestrator(client, scenario, runs_root=tmp_path, run_id="r1", sleep=lambda s: None)
    return orch, orch.run(), client


def resume(tmp_path, script):
    orch = Orchestrator(FakeClient(script), Scenario.load(filter_orders, "end-to-end"), runs_root=tmp_path, run_id="r1",
                        sleep=lambda s: None)
    return orch.resume()


def first_brief(client, n):
    return [r["messages"][0]["content"] for r in client.requests if len(r["messages"]) == 1][n]


def tool_results(request):
    """The tool results the last user message of a request sent back to the model."""
    return {b["tool_use_id"]: b for b in request["messages"][-1]["content"]}


# ---------- The flow ----------


def test_the_flow_is_analyst_then_architect_then_a_pair_per_unit_with_research_under_its_caller(tmp_path):
    _, state, _ = run(tmp_path, FULL)
    assert state.status == "completed", state.reason
    assert [(t.task_id, t.expert, t.status) for t in state.tasks.values()] == [
        ("T1", "product_analyst", "accepted"), ("T2", "architect", "accepted"),
        ("T1.R1", "researcher", "accepted"), ("T1.A1", "auditor", "accepted"), ("T2.A1", "auditor", "accepted"),
        ("T3", "test_writer", "accepted"), ("T4", "implementer", "accepted"), ("T3.A1", "auditor", "accepted")]
    sub = state.tasks["T1.R1"]
    assert (sub.parent, sub.parent_attempt, sub.goal) == ("T1", 1, "What statuses exist?")
    t3, t4 = state.tasks["T3"], state.tasks["T4"]
    assert (t3.unit, t3.module, t3.depends_on, t4.depends_on) == ("U1", "filter_orders.py", ["T2"], ["T3"])
    assert [c.id for c in t4.criteria] == ["C1", "C2", "C3", "C4"]  # the architect's criteria


def test_a_research_call_returns_its_findings_numbered_in_the_ledger(tmp_path):  # D-052 (3), (5)
    _, _, client = run(tmp_path, FULL)
    result = tool_results(client.requests[2])["q1"]
    assert result["is_error"] is False
    returned = json.loads(result["content"])
    assert returned["research"] == "T1.R1" and [f["id"] for f in returned["findings"]] == ["F1"]


def test_each_brief_carries_what_it_builds_on(tmp_path):  # D-052 (8)
    _, _, client = run(tmp_path, FULL)
    analyst, researcher, architect, tests = (first_brief(client, i) for i in (0, 1, 3, 5))
    assert "- orders.json" in analyst and "(none yet)" in analyst
    assert researcher.startswith("The product analyst asks:\nWhat statuses exist?")
    assert '"goal": "Filter orders by status"' in architect and '"F1"' in architect
    assert "C1: criterion 1" in tests and "Findings ledger" in tests


def test_every_m3_expert_can_delegate_research_but_researchers_cannot(tmp_path):  # D-052 (1)
    _, _, client = run(tmp_path, FULL)
    tools = [{t["name"] for t in r["tools"]} for r in client.requests if len(r["messages"]) == 1]
    analyst, researcher, _, architect, _, tests, _, code = tools
    assert all("research" in t for t in (analyst, architect, tests, code))
    assert "research" not in researcher
    assert all(t == {"submit"} for t in tools[2::2][:3])  # the auditor's sweeps: no tools, no research


def test_the_prd_gate_is_auto_approved_and_lists_the_resolutions(tmp_path):  # D-043, D-052 (9)
    _, state, _ = run(tmp_path, FULL)
    [review] = state.reviews
    assert (review.task_id, review.decision, review.by) == ("T1", "approved", "auto")
    assert review.to_confirm == ["Q1: Does P mean paid? → resolved: Yes"]


def test_the_views_show_the_task_board_ledger_prd_and_spec(tmp_path):  # D-052 (2)
    run(tmp_path, FULL)
    run_dir = tmp_path / "r1"
    board = (run_dir / "tasks.md").read_text()
    assert "| T1 | product_analyst |" in board and "| ↳ T1.R1 | researcher |" in board
    assert "## T1.R1: What statuses exist?" in (run_dir / "research.md").read_text()
    assert "resolved: Yes [R1]" in (run_dir / "prd.md").read_text()
    assert "## U1: `filter_orders.filter_orders`" in (run_dir / "spec.md").read_text()


def test_only_researchers_and_unit_experts_get_files(tmp_path):  # D-052 (6)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "legacy.py").write_text("def old(): ...\n")
    run(tmp_path, FULL, replace(Scenario.load(filter_orders, "end-to-end"), repo=repo))
    run_dir = tmp_path / "r1"
    assert (run_dir / "research" / "T1.R1" / "orders.json").exists()
    assert (run_dir / "research" / "T1.R1" / "legacy.py").exists()
    assert (run_dir / "U1" / "tests" / "orders.json").exists()
    assert not any((run_dir / "analyst").iterdir()) and not any((run_dir / "architect").iterdir())


def test_a_spec_without_the_public_interface_is_retried_with_its_rejected_spec(tmp_path):  # V8
    script = ANALYST_WITH_RESEARCH + submit(spec(module="orders_api")) + swept(spec()) + UNITS
    _, state, client = run(tmp_path, script)
    t2 = state.tasks["T2"]
    assert [a.audit.verdict for a in t2.attempts] == ["reject", "accept"]
    retry = first_brief(client, 4)
    assert "V8: no unit implements" in retry
    assert json.loads(retry.split("Your previous spec:\n", 1)[1]) == spec(module="orders_api")
    assert state.status == "completed"


# ---------- Research budget and failures (D-052 (3), (7), (10)) ----------


def test_a_sixth_research_call_in_one_attempt_is_refused(tmp_path):
    six = reply(*[tool_use("research", {"question": f"q{i}"}, id=f"q{i}") for i in range(1, 7)])
    script = [six] + submit(ANSWER) * 5 + swept(PRD) + swept(spec()) + UNITS
    _, state, client = run(tmp_path, script)
    results = tool_results(client.requests[6])
    assert results["q6"]["is_error"] and "Research budget used: 5 calls per attempt" in results["q6"]["content"]
    assert [t for t in state.tasks if t.startswith("T1.R")] == ["T1.R1", "T1.R2", "T1.R3", "T1.R4", "T1.R5"]
    assert state.status == "completed", state.reason


def test_a_research_call_that_stops_is_a_tool_error_and_the_caller_carries_on(tmp_path):
    bad = {"answer": "a", "findings": [{"id": "F1", "text": "t", "source": {"location": "orders.json",
                                                                            "excerpt": "not in the file"}}]}
    prd_without_findings = {**PRD, "in_scope": [{"id": "S1", "text": "Filter", "cites": []}],
                            "requirements": [{"id": "R1", "text": "x", "cites": ["S1"], "rationale": "r"}]}
    script = [ask("What statuses exist?")] + submit(bad) * 3 + swept(prd_without_findings) + swept(spec()) + UNITS
    _, state, client = run(tmp_path, script)
    assert state.tasks["T1.R1"].status == "stopped"
    result = tool_results(client.requests[4])["q1"]
    assert result["is_error"] and "Research T1.R1 stopped without an accepted answer" in result["content"]
    assert state.status == "completed", state.reason


def test_an_api_halt_inside_research_closes_the_caller_uncharged_and_resume_retries_it(tmp_path):
    _, state, _ = run(tmp_path, [ask("What statuses exist?"), api_error(401)])
    assert state.status == "stopped"
    analyst = state.tasks["T1"]
    assert analyst.attempts[0].ended_by == "research_interrupted" and not analyst.attempts[0].charged
    assert state.tasks["T1.R1"].status == "stopped"

    state = resume(tmp_path, ANALYST_WITH_RESEARCH + swept(spec()) + UNITS)
    assert state.status == "completed", state.reason
    assert "cut short while a research call was running" in state.tasks["T1"].attempts[1].brief
    assert state.tasks["T1.R2"].status == "accepted"  # asked again by the retried attempt


def test_a_crash_mid_research_is_closed_uncharged_on_resume(tmp_path):
    with pytest.raises(SimulatedCrash):
        run(tmp_path, [ask("What statuses exist?"), SimulatedCrash()])
    state = resume(tmp_path, ANALYST_WITH_RESEARCH + swept(spec()) + UNITS)
    assert state.status == "completed", state.reason
    first = state.tasks["T1"].attempts[0]
    assert first.ended_by == "research_interrupted" and not first.charged
    assert state.tasks["T1.R1"].status == "stopped"


def test_resume_rebuilds_the_unit_tasks_without_creating_them_twice(tmp_path):  # D-029, D-037
    script = ANALYST_WITH_RESEARCH + swept(spec()) + write_and_submit("test_orders.py", SUITE) + PASS + [api_error(401)]
    _, state, _ = run(tmp_path, script)
    assert state.status == "stopped" and "T4" in state.reason
    state = resume(tmp_path, write_and_submit("filter_orders.py", CORRECT, summary="done"))
    assert state.status == "completed", state.reason
    assert list(state.tasks) == ["T1", "T2", "T1.R1", "T1.A1", "T2.A1", "T3", "T4", "T3.A1"]
    assert len(state.reviews) == 1


def test_the_record_shows_who_asked_for_research_and_the_gate(tmp_path):
    _, state, _ = run(tmp_path, FULL)
    text = render_run(state)
    assert "T1.R1 · researcher · asked by T1 (attempt 1)" in text
    assert "REVIEW GATE (prd): APPROVED by auto." in text
    assert "Unit U1: filter_orders in filter_orders.py" in text


# ---------- M4: the finding reaches the code (D-053) ----------


def test_the_full_variants_query_passes_when_paid_includes_the_legacy_orders(tmp_path):
    from tests.scenarios.expectations import check
    _, state, _ = run(tmp_path, FULL)
    assert check(state, filter_orders.VARIANTS["end-to-end"]["expected"], tmp_path / "r1") == []


def test_the_query_names_the_missing_orders_when_the_finding_got_lost(tmp_path):
    from tests.scenarios.expectations import check
    from tests.unit.test_orchestrator import MISSES_C2
    no_c2 = SUITE.split("def test_C2")[0] + "def test_C2" + SUITE.split("def test_C2")[1].replace(
        "[1, 2, 4, 9, 10]", "[1, 2, 10]")
    script = ANALYST_WITH_RESEARCH + swept(spec()) + write_and_submit("test_orders.py", no_c2) + PASS \
        + write_and_submit("filter_orders.py", MISSES_C2, summary="done")
    _, state, _ = run(tmp_path, script)
    assert check(state, filter_orders.VARIANTS["end-to-end"]["expected"], tmp_path / "r1") == [
        "query: filter_orders('paid') returned ids [1, 2, 10], missing [4, 9]"]


def test_trace_follows_a_finding_to_the_tests(tmp_path):
    from harness.report import render_trace
    _, state, _ = run(tmp_path, FULL)
    text = render_trace(state, "F1")
    assert text.startswith("F1: Some orders use the legacy status code P")
    assert "found by T1.R1, asked by T1: What statuses exist?" in text
    assert "→ PRD (T1), via scope S1" in text and "  R1: 'paid' also matches 'P'" in text
    assert "  resolves Q1: Does P mean paid? → Yes" in text
    assert "  U1 C2: criterion 2" in text
    assert "  T3 test_C2_paid_includes_legacy_P" in text
    assert "✗" not in text


def test_trace_marks_where_the_chain_stops(tmp_path):
    from harness.report import render_trace
    unused = {**PRD, "in_scope": [{"id": "S1", "text": "Filter", "cites": []}],
              "requirements": [{"id": "R1", "text": "x", "cites": ["S1"], "rationale": "r"}]}
    _, state, _ = run(tmp_path, [ask("What statuses exist?")] + submit(ANSWER) + swept(unused) + swept(spec())
                      + UNITS)
    assert render_trace(state, "F1").endswith("  ✗ no requirement cites it")
    with pytest.raises(ValueError, match="no finding F9"):
        render_trace(state, "F9")
