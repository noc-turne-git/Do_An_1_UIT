import json
from pathlib import Path

from scripts.verify_multi_agent_baseline import MANIFEST, compare_failures, junit_failures


def test_manifest_pins_historical_fixture_and_failure_identities():
    baseline = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert len(baseline["commit"]) == 40
    assert len(baseline["probes"]) == len(set(baseline["probes"])) == 16
    assert len(baseline["regression_failures"]) == baseline["pytest_counts"]["failed"] == 19
    catalog = baseline["replay"]["catalog900"]["metrics"]
    assert (catalog["candidates"], catalog["usable"], catalog["budget_scored"], catalog["final_scored"]) == (
        900, 748, 369, 369,
    )


def test_comparator_uses_test_ids_and_error_types(tmp_path: Path):
    path = tmp_path / "result.xml"
    path.write_text("""
    <testsuite>
      <testcase classname="module" name="known"><failure message="TypeError: changed details"/></testcase>
      <testcase classname="module" name="new"><error message="ValueError: missing"/></testcase>
      <testcase classname="module" name="skip"><skipped/></testcase>
    </testsuite>
    """, encoding="utf-8")
    assert compare_failures(
        {"module::known": "AssertionError", "module::resolved": "ValueError"}, junit_failures(path),
    ) == {"new_ids": ["module::new"], "resolved_ids": ["module::resolved"], "changed_types": ["module::known"]}
