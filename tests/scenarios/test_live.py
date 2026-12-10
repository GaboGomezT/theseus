"""Scenario tests: whole runs against the real model (D-018). They cost API calls.

Not run by `uv run pytest` (testpaths is tests/unit). Run on purpose:
    uv run --env-file .env pytest tests/scenarios -v
"""

import os

import anthropic
import pytest

from harness.orchestrator import Orchestrator, Scenario
from tests.scenarios.expectations import check
from tests.scenarios.filter_orders import scenario as filter_orders
from tests.unit.fakes import SimulatedCrash, crash

pytestmark = pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY")


@pytest.mark.parametrize("variant", list(filter_orders.VARIANTS))
def test_filter_orders(variant, tmp_path):
    scenario = Scenario.load(filter_orders, variant)
    client = anthropic.Anthropic()
    # The crash fault would os._exit pytest itself; here it raises instead, and a second
    # orchestrator resumes the run from its log, as `main.py resume` does (D-029, D-030).
    orch = Orchestrator(client, scenario, runs_root=tmp_path, crash=crash)
    try:
        state = orch.run()
    except SimulatedCrash:
        state = Orchestrator(client, scenario, runs_root=tmp_path, run_id=orch.run_id).resume()
    assert check(state, filter_orders.VARIANTS[variant]["expected"], tmp_path / state.run_id) == []
