"""Verify fixture digests and offline replay outputs against the frozen baseline."""
import argparse
import hashlib
import json
from pathlib import Path
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs/ai/multi_agent_baseline.json"


def junit_failures(path):
    failures = {}
    for case in ElementTree.parse(path).iter("testcase"):
        for tag in ("failure", "error"):
            finding = case.find(tag)
            if finding is not None:
                key = f"{case.get('classname')}::{case.get('name')}"
                failures[key] = (finding.get("message") or "").split(":", 1)[0]
    return failures


def compare_failures(expected, current):
    return {
        "new_ids": sorted(current.keys() - expected.keys()),
        "resolved_ids": sorted(expected.keys() - current.keys()),
        "changed_types": sorted(key for key in expected.keys() & current.keys()
                                if expected[key] != current[key]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probes", type=Path, required=True)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--junit", type=Path, required=True)
    args = parser.parse_args()
    baseline = json.loads(MANIFEST.read_text(encoding="utf-8"))
    mismatches = [name for name, digest in baseline["fixture_sha256"].items()
                  if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest]
    if mismatches:
        raise SystemExit(f"Fixture digest mismatch: {mismatches}")
    probes = json.loads(args.probes.read_text(encoding="utf-8"))
    verdicts = {item["case"]: item["verdict"] for item in probes}
    if len(probes) != len(baseline["probes"]) or verdicts != dict.fromkeys(baseline["probes"], "PASS"):
        raise SystemExit("Probe identities or verdicts differ from baseline")
    replay = json.loads(args.replay.read_text(encoding="utf-8"))
    for case, metrics in baseline["replay"].items():
        for name, expected in metrics["metrics"].items():
            if replay[case][name] != expected:
                raise SystemExit(f"{case}.{name}: expected {expected!r}, got {replay[case][name]!r}")
        detail = args.replay.with_name(f"{args.replay.stem}_{case}.csv")
        if hashlib.sha256(detail.read_bytes()).hexdigest() != metrics["rows_sha256"]:
            raise SystemExit(f"{case}: replay details differ from the pinned per-ID CSV")
    if replay["dataset_sha256"] != baseline["fixture_sha256"]["agent_results/agent_c_price_final_900.csv"]:
        raise SystemExit("Dataset digest differs from baseline")
    diff = compare_failures(baseline["regression_failures"], junit_failures(args.junit))
    print(json.dumps(diff, indent=2))
    if diff["new_ids"] or diff["changed_types"]:
        raise SystemExit("Regression failures differ from baseline")


if __name__ == "__main__":
    main()
