"""Accepting the researcher's, analyst's and architect's hand-ins with rules V1–V7 (D-039, D-043, D-048). No model."""

import pytest

from harness.artifacts import (
    Finding, Plan, Prd, PrdQuestion, Question, Requirement, Research, ScopeItem, Source, Spec, SpecCriterion, Unit,
    audit_prd, audit_research, audit_spec,
)

ORDERS = '[{"id": 1, "status": "P", "created_at": "2026-01-01"}]'


@pytest.fixture
def orders(tmp_path):
    path = tmp_path / "orders.json"
    path.write_text(ORDERS)
    return path


def scope(id="S1", cites=("F1",)) -> ScopeItem:
    return ScopeItem(id=id, text="filter orders by status", cites=list(cites))


def research(*findings: Finding, in_scope=None, out_of_scope=(), questions=()) -> Research:
    plan = Plan(goal="Filter orders.", in_scope=[scope()] if in_scope is None else list(in_scope),
                out_of_scope=list(out_of_scope), open_questions=[Question(id=q, text="what does P mean?") for q in questions])
    return Research(findings=list(findings), plan=plan)


def finding(id="F1", location="orders.json", excerpt='"status": "P"') -> Finding:
    return Finding(id=id, text="legacy status code P", source=Source(location=location, excerpt=excerpt))


def prd(*reqs: Requirement, questions=()) -> Prd:
    return Prd(requirements=list(reqs), open_questions=list(questions))


def question(id="Q1", assumption="P means paid", requirements=("R1",)) -> PrdQuestion:
    return PrdQuestion(id=id, text="what does P mean?", assumption=assumption, requirements=list(requirements))


def req(id="R1", cites=("S1",)) -> Requirement:
    return Requirement(id=id, text="paid matches legacy P", cites=list(cites), rationale="orders use code P")


def unit(id="U1", module="orders_api", function="filter_orders", criteria=None) -> Unit:
    if criteria is None:
        criteria = [SpecCriterion(id="C1", text="paid includes P", cites=["R1"])]
    return Unit(id=id, module=module, function=function, signature="(status: str) -> list[dict]", criteria=criteria)


# ---------- Research: V1, V3 ----------


def test_research_with_real_excerpt_is_accepted(orders):
    result = audit_research(research(finding()), [orders], {})
    assert result.verdict == "accept"


def test_excerpt_not_in_file_is_rejected(orders):
    result = audit_research(research(finding(excerpt='"state": "PAID"')), [orders], {})
    assert result.verdict == "reject"
    assert any(e.startswith("V3:") and "word for word" in e for e in result.evidence)
    assert "F1" in result.feedback


def test_source_must_be_an_input_file(orders):
    result = audit_research(research(finding(location="secrets.txt")), [orders], {})
    assert any("not an input file" in e for e in result.evidence)


def test_duplicate_and_malformed_finding_ids(orders):
    result = audit_research(research(finding("F1"), finding("F1"), finding("X2")), [orders], {})
    assert "V1: F1 is used more than once" in result.evidence
    assert any("'X2' is not a valid F ID" in e for e in result.evidence)


def test_no_findings_is_rejected(orders):
    assert audit_research(research(), [orders], {}).verdict == "reject"


URL = "https://example.com/legacy-codes"


@pytest.fixture
def snapshot(tmp_path):
    """The stored text of a page the researcher fetched (D-040)."""
    path = tmp_path / "page.txt"
    path.write_text("Legacy code P means paid.")
    return {URL: [path]}


def test_web_excerpt_in_snapshot_is_accepted(orders, snapshot):
    result = audit_research(research(finding(location=URL, excerpt="code P means paid")), [orders], snapshot)
    assert result.verdict == "accept"


def test_web_excerpt_not_in_snapshot_is_rejected(orders, snapshot):
    result = audit_research(research(finding(location=URL, excerpt="P means pending")), [orders], snapshot)
    assert f"V3: F1's excerpt does not appear word for word in {URL}" in result.evidence


def test_url_never_fetched_is_rejected(orders, snapshot):
    other = "https://example.com/never-read"
    result = audit_research(research(finding(location=other, excerpt="anything")), [orders], snapshot)
    assert f"V3: F1 cites '{other}', which was not fetched during this run" in result.evidence


def test_scope_items_cite_real_findings_but_may_cite_none(orders):
    plan_ok = research(finding(), in_scope=[scope(cites=[])], out_of_scope=[scope("S2", cites=["F1"])])
    assert audit_research(plan_ok, [orders], {}).verdict == "accept"
    bad = research(finding(), in_scope=[scope(cites=["F7"])])
    assert "V2: S1 cites F7, which is not in the findings" in audit_research(bad, [orders], {}).evidence


def test_scope_ids_are_unique_across_in_and_out_of_scope(orders):
    result = audit_research(research(finding(), out_of_scope=[scope("S1")]), [orders], {})
    assert "V1: S1 is used more than once" in result.evidence


def test_plan_needs_something_in_scope(orders):
    result = audit_research(research(finding(), in_scope=[]), [orders], {})
    assert "V1: the plan has nothing in scope" in result.evidence


# ---------- PRD: V1, V2, V6 ----------


def test_prd_covering_the_scope_is_accepted():
    assert audit_prd(prd(req()), research(finding())).verdict == "accept"


def test_analyst_may_add_a_requirement_backed_by_a_finding():  # D-043
    assert audit_prd(prd(req(), req("R2", cites=["F1"])), research(finding())).verdict == "accept"


def test_requirement_citing_unknown_id_is_rejected():
    result = audit_prd(prd(req(), req("R2", cites=["F9"])), research(finding()))
    assert "V2: R2 cites F9, which is not in the in-scope items or findings" in result.evidence


def test_requirement_may_not_cite_an_out_of_scope_item():
    result = audit_prd(prd(req(), req("R2", cites=["S2"])), research(finding(), out_of_scope=[scope("S2")]))
    assert "V2: R2 cites S2, which is not in the in-scope items or findings" in result.evidence


def test_requirement_must_cite_something():
    result = audit_prd(prd(req(), req("R2", cites=[])), research(finding()))
    assert "V2: R2 cites no in-scope items or findings" in result.evidence


def test_dropped_scope_item_is_named():  # V6: the D-043 guarantee
    two = research(finding(), in_scope=[scope("S1"), scope("S2")])
    result = audit_prd(prd(req()), two)
    assert result.verdict == "reject"
    assert any(e.startswith("V6: S2 is not covered") for e in result.evidence)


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
    result = audit_research(research(finding(location=URL, excerpt="P means paid")), [orders], {URL: [first, second]})
    assert result.verdict == "accept"


# ---------- Open questions: V1, V7 (D-047, D-048) ----------


def test_research_question_ids_are_checked():
    result = audit_research(research(finding(), questions=("Q1", "Q1", "X2")), [], {})
    assert "V1: Q1 is used more than once" in result.evidence
    assert any(e.startswith("V1: 'X2' is not a valid Q ID") for e in result.evidence)


def test_an_assumed_answer_encoded_by_a_requirement_is_accepted():
    result = audit_prd(prd(req(), questions=[question()]), research(finding(), questions=("Q1",)))
    assert result.verdict == "accept", result.evidence


def test_a_question_left_open_is_accepted():
    result = audit_prd(prd(req(), questions=[question(assumption="", requirements=())]),
                       research(finding(), questions=("Q1",)))
    assert result.verdict == "accept", result.evidence


def test_the_analyst_may_raise_new_questions():
    result = audit_prd(prd(req(), questions=[question("Q1"), question("Q2", "", ())]),
                       research(finding(), questions=("Q1",)))
    assert result.verdict == "accept", result.evidence


def test_a_dropped_question_is_named():  # V7: the D-048 guarantee
    result = audit_prd(prd(req(), questions=[question("Q1")]), research(finding(), questions=("Q1", "Q2")))
    assert result.verdict == "reject"
    assert "V7: Q2 is not in the PRD's open questions (what does P mean?)" in result.evidence


def test_an_assumption_must_be_encoded_by_an_existing_requirement():
    unencoded = audit_prd(prd(req(), questions=[question(requirements=())]), research(finding(), questions=("Q1",)))
    assert "V7: Q1 assumes an answer, but no requirement encodes it" in unencoded.evidence
    unknown = audit_prd(prd(req(), questions=[question(requirements=("R9",))]), research(finding(), questions=("Q1",)))
    assert "V7: Q1 lists R9, which is not in the PRD" in unknown.evidence


def test_a_question_left_open_lists_no_requirements():
    result = audit_prd(prd(req(), questions=[question(assumption=" ", requirements=("R1",))]),
                       research(finding(), questions=("Q1",)))
    assert "V7: Q1 is left open, so it should list no requirements" in result.evidence


def test_prd_question_ids_are_checked():
    result = audit_prd(prd(req(), questions=[question("Q1"), question("Q1")]), research(finding(), questions=("Q1",)))
    assert "V1: Q1 is used more than once" in result.evidence


# ---------- Spec: V8, the task's public interface (D-050) ----------


def test_a_spec_with_the_public_interface_is_accepted():
    result = audit_spec(Spec(units=[unit(module="filter_orders")]), prd(req()), interface=("filter_orders", "filter_orders"))
    assert result.verdict == "accept", result.evidence


def test_a_spec_without_the_public_interface_is_rejected():
    result = audit_spec(Spec(units=[unit(module="orders_api")]), prd(req()), interface=("filter_orders", "filter_orders"))
    assert "V8: no unit implements the task's public interface: function 'filter_orders' in module 'filter_orders'" \
        in result.evidence
