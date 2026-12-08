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

pytestmark = pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY")


@pytest.mark.parametrize("variant", list(filter_orders.VARIANTS))
def test_filter_orders(variant, tmp_path):
    scenario = Scenario.load(filter_orders, variant)
    state = Orchestrator(anthropic.Anthropic(), scenario, runs_root=tmp_path).run()
    assert check(state, filter_orders.VARIANTS[variant]["expected"]) == []
