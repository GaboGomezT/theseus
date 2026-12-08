"""Auditing a test writer's suite with rules TS1–TS4 (D-009, D-022). Runs real pytest, no model."""

import pytest

from harness.auditor import audit_test_suite
from harness.events import Criterion

CRITERIA = [
    Criterion(id="C1", text="returns matching orders"),
    Criterion(id="C3", text="unknown status returns []"),
]
HEADER = "from filter_orders import filter_orders\n\n"
GOOD = HEADER + """
def test_C1_shipped():
    assert filter_orders("shipped") == [{"id": 1, "status": "shipped"}]

def test_C3_unknown_is_empty():
    assert filter_orders("lost") == []
"""


@pytest.fixture
def audit(tmp_path):
    """Write the given test files into the test writer's folder, then audit the submission."""
    source = tmp_path / "tests"
    source.mkdir()
    data = tmp_path / "orders.json"
    data.write_text('[{"id": 1, "status": "shipped"}]')

    def go(files: dict[str, str], submitted: list[str] | None = None, criteria=CRITERIA):
        for name, content in files.items():
            (source / name).write_text(content)
        result = audit_test_suite(
            source=source,
            submitted=list(files) if submitted is None else submitted,
            audit_dir=tmp_path / "audit" / "T1-attempt-1",
            input_files=[data],
            module="filter_orders.py",
            function="filter_orders",
            criteria=criteria,
        )
        return result

    return go


def test_a_good_suite_is_accepted_and_its_tests_are_listed(audit):
    result = audit({"test_orders.py": GOOD})
    assert result.verdict == "accept", result.evidence
    assert [(t.name, t.criterion) for t in result.tests] == [("test_C1_shipped", "C1"), ("test_C3_unknown_is_empty", "C3")]
    assert result.feedback == ""


def test_audit_runs_in_a_fresh_copy_and_leaves_the_source_untouched(audit, tmp_path):
    audit({"test_orders.py": GOOD})
    copy = tmp_path / "audit" / "T1-attempt-1"
    assert {p.name for p in copy.iterdir()} >= {"test_orders.py", "orders.json", "filter_orders.py", "report.xml"}
    assert "NotImplementedError" in (copy / "filter_orders.py").read_text()
    assert {p.name for p in (tmp_path / "tests").iterdir()} == {"test_orders.py"}


# ---------- TS1 ----------


@pytest.mark.parametrize(
    "files, submitted, expected",
    [
        ({"test_orders.py": GOOD}, ["test_missing.py"], "does not exist"),
        ({"orders_tests.py": GOOD}, None, "is not named test_*.py"),
        ({"test_orders.py": GOOD}, ["../orders.json"], "outside your workspace"),
        ({"test_orders.py": GOOD}, [], "no test files were submitted"),
    ],
    ids=["missing", "bad-name", "outside", "nothing"],
)
def test_ts1_rejects_bad_submissions(audit, files, submitted, expected):
    result = audit(files, submitted)
    assert result.verdict == "reject"
    assert expected in result.feedback


def test_ts1_rejects_a_suite_that_cannot_load(audit):
    result = audit({"test_orders.py": HEADER + "def test_C1_broken(:\n    pass\n"})
    assert result.verdict == "reject"
    assert "could not be loaded" in result.feedback


def test_ts1_rejects_a_file_without_tests(audit):
    result = audit({"test_orders.py": HEADER})
    assert result.verdict == "reject"
    assert "no tests were collected" in result.feedback


# ---------- TS2 / TS3 ----------


def test_ts2_rejects_tests_without_a_valid_criterion_id(audit):
    result = audit({"test_orders.py": GOOD + "\ndef test_shipped_again():\n    assert filter_orders('shipped')\n"
                                             "\ndef test_C9_unknown_criterion():\n    assert filter_orders('x') == 1\n"})
    assert result.verdict == "reject"
    assert "TS2: test_shipped_again" in result.feedback
    assert "TS2: test_C9_unknown_criterion" in result.feedback


def test_ts3_rejects_a_criterion_without_tests(audit):
    only_c1 = HEADER + "def test_C1_shipped():\n    assert filter_orders('shipped') == []\n"
    result = audit({"test_orders.py": only_c1})
    assert result.verdict == "reject"
    assert "TS3: C3 has no test" in result.feedback
    assert result.failed_criteria == ["C3"]


# ---------- TS4 ----------


def test_ts4_rejects_a_test_that_passes_against_the_stub(audit):
    trivial = GOOD + "\ndef test_C1_exists():\n    assert callable(filter_orders)\n"
    result = audit({"test_orders.py": trivial})
    assert result.verdict == "reject"
    assert "TS4: test_C1_exists passed against an empty stub" in result.feedback
    assert result.failed_criteria == ["C1"]


def test_ts4_rejects_skipped_tests(audit):
    skipped = GOOD + "\nimport pytest\n@pytest.mark.skip\ndef test_C1_later():\n    assert False\n"
    result = audit({"test_orders.py": skipped})
    assert result.verdict == "reject"
    assert "test_C1_later skipped" in result.feedback


def test_raising_stub_fails_empty_list_and_raises_tests_alike(audit):
    """Why the stub raises (D-022): 'returns []' and 'raises ValueError' tests must both fail against it."""
    criteria = CRITERIA + [Criterion(id="C5", text="unknown status raises ValueError")]
    suite = GOOD + "\nimport pytest\ndef test_C5_unknown_raises():\n    with pytest.raises(ValueError):\n        filter_orders('lost')\n"
    result = audit({"test_orders.py": suite}, criteria=criteria)
    assert result.verdict == "accept", result.evidence


def test_audit_does_not_pass_secrets_to_test_code(audit, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake")
    leak = HEADER + "import os\ndef test_C1_leak():\n    assert os.environ.get('ANTHROPIC_API_KEY') == 'sk-fake'\n" \
                    "def test_C3_x():\n    assert filter_orders('x') == []\n"
    result = audit({"test_orders.py": leak})
    # If the key had leaked, test_C1_leak would pass against the stub and TS4 would flag it.
    assert result.verdict == "accept", result.evidence
