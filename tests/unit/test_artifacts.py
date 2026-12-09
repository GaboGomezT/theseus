"""Accepting the researcher's, analyst's and architect's hand-ins with rules V1–V5 (D-039). No model."""

import pytest

from harness.artifacts import (
    Finding, Prd, Requirement, Research, Source, Spec, SpecCriterion, Unit,
    audit_prd, audit_research, audit_spec,
)

ORDERS = '[{"id": 1, "status": "P", "created_at": "2026-01-01"}]'


@pytest.fixture
def orders(tmp_path):
    path = tmp_path / "orders.json"
    path.write_text(ORDERS)
    return path


def research(*findings: Finding) -> Research:
    return Research(findings=list(findings), plan="Build a filter over orders.json.")


def finding(id="F1", location="orders.json", excerpt='"status": "P"') -> Finding:
    return Finding(id=id, text="legacy status code P", source=Source(location=location, excerpt=excerpt))


def prd(*reqs: Requirement) -> Prd:
    return Prd(requirements=list(reqs))


def req(id="R1", cites=("F1",)) -> Requirement:
    return Requirement(id=id, text="paid matches legacy P", cites=list(cites))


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


# ---------- PRD: V1, V2 ----------


def test_prd_citing_known_findings_is_accepted(orders):
    assert audit_prd(prd(req()), research(finding())).verdict == "accept"


def test_prd_citing_unknown_finding_is_rejected():
    result = audit_prd(prd(req(cites=["F9"])), research(finding()))
    assert "V2: R1 cites F9, which is not in the findings" in result.evidence


def test_requirement_must_cite_something():
    result = audit_prd(prd(req(cites=[])), research(finding()))
    assert "V2: R1 cites no findings" in result.evidence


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
