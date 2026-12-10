"""Sanity checks on scenario data: the data must make each criterion detectable."""

import json

from tests.scenarios.filter_orders import scenario as filter_orders

ORDERS = json.loads(filter_orders.INPUT_FILES[0].read_text())


def ids(orders):
    return [o["id"] for o in orders]


def test_c2_is_detectable_forgetting_the_legacy_code_gives_a_different_answer():
    with_c2 = [o for o in ORDERS if o["status"] in {"paid", "P"}]
    without_c2 = [o for o in ORDERS if o["status"] == "paid"]
    assert len(with_c2) > len(without_c2)


def test_c4_is_detectable_the_file_is_not_already_in_id_order():
    assert ids(ORDERS) != sorted(ids(ORDERS))


def test_ids_are_unique():
    assert len(set(ids(ORDERS))) == len(ORDERS)


def test_impossible_variant_contains_both_contradicting_criteria():
    criteria = {c.id for c in filter_orders.VARIANTS["impossible"]["criteria"]}
    assert {"C3", "C5"} <= criteria


def test_retry_variant_drops_a_criterion_that_exists():
    criteria = {c.id for c in filter_orders.VARIANTS["retry"]["criteria"]}
    dropped = filter_orders.VARIANTS["retry"]["faults"][0].split(":")[1]
    assert dropped in criteria


def test_every_variant_states_its_expected_outcome():
    for variant in filter_orders.VARIANTS.values():
        assert variant["expected"]["run_status"] in {"completed", "stopped", "interrupted"}


def test_corrupted_variant_uses_the_corrupt_output_fault():
    assert filter_orders.VARIANTS["corrupted"]["faults"] == ["corrupt-output"]


def test_m2_variants_stage_one_failure_each_and_expect_it_to_fire():
    for name, fault in [("tool-error", "tool-exception"), ("api-error", "api-error")]:
        variant = filter_orders.VARIANTS[name]
        assert [f.split(":")[0] for f in variant["faults"]] == [fault]
        assert variant["expected"]["faults_fired"] == [fault]


def test_only_the_full_variant_gets_the_data_dictionary():  # D-053
    from harness.orchestrator import Scenario
    full = Scenario.load(filter_orders, "end-to-end")
    assert [f.name for f in full.input_files] == ["orders.json", "orders_schema.md"]
    assert [f.name for f in Scenario.load(filter_orders, "retry").input_files] == ["orders.json"]


def test_the_data_dictionary_settles_what_P_means_and_P_orders_exist():
    assert "`P`, the legacy code for `paid`" in filter_orders.SCHEMA.read_text()
    assert {o["id"] for o in ORDERS if o["status"] == "P"} == {4, 9}
