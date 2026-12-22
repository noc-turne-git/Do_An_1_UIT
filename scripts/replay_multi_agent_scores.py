"""Capture per-place scores and price evidence from the established offline replay."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import sys


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Current tree or a checkout of the baseline commit")
    parser.add_argument("label")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    source = args.source.resolve()
    sys.path[:0] = [str(source / folder) for folder in ("", "backend", "scripts")]
    from ai.workflows.planning import planning_handoff

    build = planning_handoff.prepare_planning_handoff
    captured = []

    def capture(*values, **options):
        handoff = build(*values, **options)
        scores = {row.place_id: row.model_dump(mode="json") for row in handoff.scores}
        rows = {}
        for place in handoff.budget_evaluation.places:
            # Include the complete evaluation and score rows, including nulls and evidence.
            rows[place.place_id] = {"evaluation": place.model_dump(mode="json"), "scores": scores[place.place_id]}
        captured.append(rows)
        return handoff

    replay = ROOT / "agent_results/p0_replay.py"
    planning_handoff.prepare_planning_handoff = capture
    previous = sys.argv
    try:
        sys.argv = [str(replay), str(source), args.label, "--repeats", "1"]
        runpy.run_path(str(replay), run_name="__main__")
    finally:
        sys.argv = previous
        planning_handoff.prepare_planning_handoff = build
    cases = dict(zip(("dalat", "hue", "catalog900"), captured, strict=True))
    args.output.write_text(json.dumps(cases, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
    if args.compare:
        baseline = json.loads(args.compare.read_text(encoding="utf-8"))
        changes = {
            key: sorted(place_id for place_id in rows.keys() | baseline[key].keys()
                        if rows.get(place_id) != baseline[key].get(place_id))
            for key, rows in cases.items()
        }
        print(json.dumps({"checked": {key: len(rows) for key, rows in cases.items()},
                          "changed": changes, "payload_sha256": hashlib.sha256(args.output.read_bytes()).hexdigest()},
                         indent=2))
        if any(changes.values()):
            raise SystemExit("Per-ID score or price evidence changed")


if __name__ == "__main__":
    main()
