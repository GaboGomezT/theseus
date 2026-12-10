"""Accepting research answers, the PRD and the spec with rules V1–V8 (D-039, D-043, D-050, D-052). No model."""

import pytest

from harness import events as ev
from harness.artifacts import (
    Finding, Prd, PrdQuestion, Requirement, ResearchAnswer, ScopeItem, Source, Spec, SpecCriterion, Unit,
    audit_prd, audit_research, audit_spec, findings_of, ledger, render_prd, render_research,
)

ORDERS = '[{"id": 1, "status": "P", "created_at": "2026-01-01"}]'


@pytest.fixture
def orders(tmp_path):
    path = tmp_path / "orders.json"
    path.write_text(ORDERS)
    return path


@pytest.fixture
def sources(orders):
    return {"orders.json": orders}


def finding(id="F1", location="orders.json", excerpt='"status": "P"') -> Finding:
    return Finding(id=id, text="legacy status code P", source=Source(location=location, excerpt=excerpt))


def research(*findings: Finding, answer="Some orders use the legacy code P.") -> ResearchAnswer:
    return ResearchAnswer(answer=answer, findings=list(findings))


def scope(id="S1", cites=("F1",)) -> ScopeItem:
    return ScopeItem(id=id, text="filter orders by status", cites=list(cites))


def req(id="R1", cites=("S1",)) -> Requirement:
    return Requirement(id=id, text="paid matches legacy P", cites=list(cites), rationale="orders use code P")


def question(id="Q1", resolution="P means paid", requirements=("R1",)) -> PrdQuestion:
    return PrdQuestion(id=id, text="what does P mean?", resolution=resolution, requirements=list(requirements))


def prd(*reqs: Requirement, questions=(), in_scope=None, out_of_scope=()) -> Prd:
    return Prd(goal="Filter orders.", in_scope=[scope()] if in_scope is None else list(in_scope),
               out_of_scope=list(out_of_scope), requirements=list(reqs), open_questions=list(questions))


LEDGER = [finding()]  # the run's findings so far, with run-wide IDs


def unit(id="U1", module="orders_api", function="filter_orders", criteria=None) -> Unit:
    if criteria is None:
        criteria = [SpecCriterion(id="C1", text="paid includes P", cites=["R1"])]
    return Unit(id=id, module=module, function=function, signature="(status: str) -> list[dict]", criteria=criteria)


# ---------- Research answers: V1, V3 ----------


def test_research_with_real_excerpt_is_accepted(sources):
    assert audit_research(research(finding()), sources, {}).verdict == "accept"


def test_excerpt_not_in_file_is_rejected(sources):
    result = audit_research(research(finding(excerpt='"state": "PAID"')), sources, {})
    assert result.verdict == "reject"
    assert any(e.startswith("V3:") and "word for word" in e for e in result.evidence)
    assert "F1" in result.feedback


def test_source_must_be_a_file_the_researcher_can_read(sources):
    result = audit_research(research(finding(location="secrets.txt")), sources, {})
    assert "V3: F1 cites 'secrets.txt', which is not a file you can read" in result.evidence


def test_existing_code_can_be_quoted(tmp_path):  # D-052 (6): research covers the existing code
    code = tmp_path / "legacy.py"
    code.write_text("STATUS_ALIASES = {'P': 'paid'}\n")
    answer = research(finding(location="src/legacy.py", excerpt="STATUS_ALIASES = {'P': 'paid'}"))
    assert audit_research(answer, {"src/legacy.py": code}, {}).verdict == "accept"


def test_duplicate_and_malformed_finding_ids(sources):
    result = audit_research(research(finding("F1"), finding("F1"), finding("X2")), sources, {})
    assert "V1: F1 is used more than once" in result.evidence
    assert any("'X2' is not a valid F ID" in e for e in result.evidence)


def test_an_answer_that_found_nothing_is_accepted_if_it_says_so(sources):  # D-052 (4)
    assert audit_research(research(answer="The files don't say what P means."), sources, {}).verdict == "accept"
    assert "V1: the answer is empty" in audit_research(research(answer=" "), sources, {}).evidence


URL = "https://example.com/legacy-codes"


@pytest.fixture
def snapshot(tmp_path):
    """The stored text of a page the researcher fetched (D-040)."""
    path = tmp_path / "page.txt"
    path.write_text("Legacy code P means paid.")
    return {URL: [path]}


def test_web_excerpt_in_snapshot_is_accepted(sources, snapshot):
    result = audit_research(research(finding(location=URL, excerpt="code P means paid")), sources, snapshot)
    assert result.verdict == "accept"


def test_web_excerpt_not_in_snapshot_is_rejected(sources, snapshot):
    result = audit_research(research(finding(location=URL, excerpt="P means pending")), sources, snapshot)
    assert f"V3: F1's excerpt does not appear word for word in {URL}" in result.evidence


def test_url_never_fetched_is_rejected(sources, snapshot):
    other = "https://example.com/never-read"
    result = audit_research(research(finding(location=other, excerpt="anything")), sources, snapshot)
    assert f"V3: F1 cites '{other}', which was not fetched during this run" in result.evidence


# ---------- The run's findings ledger (D-052 (5)) ----------


def accepted_research(task_id, question, findings, parent="T1"):
    R = "r1"
    answer = {"answer": "a", "findings": [f.model_dump() for f in findings]}
    return [
        ev.TaskCreated(run_id=R, task_id=task_id, expert="researcher", goal=question, criteria=[], parent=parent,
                       parent_attempt=1),
        ev.AttemptStarted(run_id=R, task_id=task_id, attempt=1, expert="researcher", brief="b"),
        ev.ToolCall(run_id=R, task_id=task_id, attempt=1, turn=1, tool="submit", input=answer, result="ok",
                    is_error=False, duration_s=0),
        ev.AttemptEnded(run_id=R, task_id=task_id, attempt=1, ended_by="submitted", turns_used=1, elapsed_s=1),
        ev.AuditCompleted(run_id=R, task_id=task_id, attempt=1, verdict="accept", evidence=["ok"]),
        ev.TaskAccepted(run_id=R, task_id=task_id, attempt=1, reason="ok"),
    ]


def run_with_two_research_calls():
    return ev.replay([
        ev.RunStarted(run_id="r1", scenario="s", max_attempts=3, max_turns=30, timeout_s=300),
        ev.TaskCreated(run_id="r1", task_id="T1", expert="product_analyst", goal="g", criteria=[]),
        *accepted_research("T1.R1", "What statuses exist?", [finding("F1"), finding("F2", excerpt='"id": 1')]),
        *accepted_research("T1.R2", "What does P mean?", [finding("F1", excerpt="P")]),
    ])


def test_findings_are_numbered_run_wide_in_the_order_the_calls_were_made():
    entries = ledger(run_with_two_research_calls())
    assert [(e.finding.id, e.task_id, e.local_id) for e in entries] == [
        ("F1", "T1.R1", "F1"), ("F2", "T1.R1", "F2"), ("F3", "T1.R2", "F1")]
    assert entries[2].question == "What does P mean?"


def test_a_call_returns_its_findings_with_their_ledger_ids():
    assert [f.id for f in findings_of(run_with_two_research_calls(), "T1.R2")] == ["F3"]


def test_the_ledger_renders_each_call_with_its_quotes():
    text = render_research(ledger(run_with_two_research_calls()))
    assert "## T1.R2: What does P mean?" in text
    assert "- **F3** legacy status code P" in text and "  — orders.json" in text


# ---------- PRD: V1, V2, V6, V7 ----------


def test_prd_covering_the_scope_is_accepted():
    assert audit_prd(prd(req()), LEDGER).verdict == "accept"


def test_a_requirement_may_rest_on_a_ledger_finding():
    assert audit_prd(prd(req(), req("R2", cites=["F1"])), LEDGER).verdict == "accept"


def test_requirement_citing_unknown_id_is_rejected():
    result = audit_prd(prd(req(cites=["S1", "F9"])), LEDGER)
    assert "V2: R1 cites F9, which is not in the in-scope items or findings" in result.evidence


def test_requirement_may_not_cite_an_out_of_scope_item():
    result = audit_prd(prd(req(), req("R2", cites=["S2"]), out_of_scope=[scope("S2")]), LEDGER)
    assert "V2: R2 cites S2, which is not in the in-scope items or findings" in result.evidence


def test_requirement_must_cite_something():
    assert "V2: R1 cites no in-scope items or findings" in audit_prd(prd(req(cites=[])), LEDGER).evidence


def test_scope_items_cite_ledger_findings_but_may_cite_none():
    assert audit_prd(prd(req(), in_scope=[scope(cites=[])]), LEDGER).verdict == "accept"
    result = audit_prd(prd(req(), in_scope=[scope(cites=["F7"])]), LEDGER)
    assert "V2: S1 cites F7, which is not in the findings" in result.evidence


def test_scope_ids_are_unique_across_in_and_out_of_scope():
    assert "V1: S1 is used more than once" in audit_prd(prd(req(), out_of_scope=[scope("S1")]), LEDGER).evidence


def test_prd_needs_something_in_scope():
    assert "V1: nothing is in scope" in audit_prd(prd(req(cites=["F1"]), in_scope=[]), LEDGER).evidence


def test_dropped_scope_item_is_named():  # V6
    result = audit_prd(prd(req(), in_scope=[scope(), scope("S2")]), LEDGER)
    assert any(e.startswith("V6: S2 is not covered") for e in result.evidence)


def test_a_resolved_question_encoded_by_a_requirement_is_accepted():  # V7
    assert audit_prd(prd(req(), questions=[question()]), LEDGER).verdict == "accept"


def test_an_unresolved_question_is_rejected():  # V7: D-052 (9)
    result = audit_prd(prd(req(), questions=[question(resolution=" ", requirements=())]), LEDGER)
    assert "V7: Q1 is unresolved: research it or state an assumption (what does P mean?)" in result.evidence


def test_a_resolution_must_be_encoded_by_an_existing_requirement():
    unencoded = audit_prd(prd(req(), questions=[question(requirements=())]), LEDGER)
    assert "V7: Q1 is resolved, but no requirement encodes the resolution" in unencoded.evidence
    unknown = audit_prd(prd(req(), questions=[question(requirements=("R9",))]), LEDGER)
    assert "V7: Q1 lists R9, which is not in the PRD" in unknown.evidence


def test_prd_question_ids_are_checked():
    result = audit_prd(prd(req(), questions=[question("Q1"), question("Q1")]), LEDGER)
    assert "V1: Q1 is used more than once" in result.evidence


def test_the_prd_view_lists_resolutions_for_the_reviewer():
    text = render_prd(prd(req(), questions=[question()]), "auto-approved")
    assert "*auto-approved*" in text and "  - resolved: P means paid [R1]" in text


# ---------- Spec: V1, V2, V4, V5 ----------


def test_spec_covering_every_requirement_is_accepted():
    assert audit_spec(Spec(units=[unit()]), prd(req())).verdict == "accept"


def test_dropped_requirement_is_named():  # V5: the D-039 guarantee
    result = audit_spec(Spec(units=[unit()]), prd(req("R1"), req("R2")))
    assert result.verdict == "reject"
    assert any(e.startswith("V5: R2 is not covered") for e in result.evidence)


def test_criterion_citing_unknown_requirement_is_rejected():
    crit = [SpecCriterion(id="C1", text="x", cites=["R1", "R7"])]
    result = audit_spec(Spec(units=[unit(criteria=crit)]), prd(req()))
    assert "V2: C1 cites R7, which is not in the PRD" in result.evidence


def test_criterion_ids_are_unique_across_units():
    u2 = unit("U2", module="other", criteria=[SpecCriterion(id="C1", text="y", cites=["R1"])])
    result = audit_spec(Spec(units=[unit(), u2]), prd(req()))
    assert "V1: C1 is used more than once" in result.evidence


@pytest.mark.parametrize("module, function, expected", [
    ("orders-api", "filter_orders", "module 'orders-api' is not a valid Python module name"),
    ("orders_api", "filter orders", "function 'filter orders' is not a valid Python name"),
])
def test_unit_names_must_be_python_identifiers(module, function, expected):
    result = audit_spec(Spec(units=[unit(module=module, function=function)]), prd(req()))
    assert any(expected in e for e in result.evidence)


def test_two_units_cannot_share_a_module():
    u2 = unit("U2", criteria=[SpecCriterion(id="C2", text="y", cites=["R1"])])
    result = audit_spec(Spec(units=[unit(), u2]), prd(req()))
    assert "V4: module 'orders_api' is used by more than one unit" in result.evidence


def test_unit_without_criteria_is_rejected():
    u2 = unit("U2", module="other", criteria=[])
    result = audit_spec(Spec(units=[unit(), u2]), prd(req()))
    assert "V4: U2 has no criteria" in result.evidence


# ---------- Snapshots come from the log (D-040, D-029) ----------


def test_snapshot_map_is_rebuilt_from_the_log(tmp_path):
    from harness import events as ev
    from harness.artifacts import web_snapshots

    R = "r1"
    run = ev.replay([
        ev.RunStarted(run_id=R, scenario="s", max_attempts=3, max_turns=30, timeout_s=300),
        ev.TaskCreated(run_id=R, task_id="T1", expert="researcher", goal="g", criteria=[]),
        ev.AttemptStarted(run_id=R, task_id="T1", attempt=1, expert="researcher", brief="b"),
        ev.WebFetched(run_id=R, task_id="T1", attempt=1, turn=1, url=URL, sha256="aaa"),
        ev.WebFetched(run_id=R, task_id="T1", attempt=1, turn=2, url="https://x.org", sha256="bbb"),
        ev.WebFetched(run_id=R, task_id="T1", attempt=1, turn=3, url=URL, sha256="ccc"),  # fetched again, changed
    ])
    web = tmp_path / "web"
    assert web_snapshots(run, web) == {
        URL: [web / "aaa.txt", web / "ccc.txt"],
        "https://x.org": [web / "bbb.txt"],
    }


def test_excerpt_may_quote_any_snapshot_of_the_url(orders, tmp_path):
    first, second = tmp_path / "a.txt", tmp_path / "b.txt"
    first.write_text("Code P means paid.")
    second.write_text("Page was redesigned.")
    result = audit_research(research(finding(location=URL, excerpt="P means paid")), {"orders.json": orders}, {URL: [first, second]})
    assert result.verdict == "accept"


# ---------- Spec: V8, the task's public interface (D-050) ----------


def test_a_spec_with_the_public_interface_is_accepted():
    result = audit_spec(Spec(units=[unit(module="filter_orders")]), prd(req()), interface=("filter_orders", "filter_orders"))
    assert result.verdict == "accept", result.evidence


def test_a_spec_without_the_public_interface_is_rejected():
    result = audit_spec(Spec(units=[unit(module="orders_api")]), prd(req()), interface=("filter_orders", "filter_orders"))
    assert "V8: no unit implements the task's public interface: function 'filter_orders' in module 'filter_orders'" \
        in result.evidence
