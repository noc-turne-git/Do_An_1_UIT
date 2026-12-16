"""Run the nine requested offline experiments, small cases before ALL."""
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai.planning.mock_data import RunOptions, load_mock
from ai.planning.reporting import write_json
from ai.planning.standalone import execute_run

SCENARIOS = [
    ("A B C", "", dict(days=1)),
    ("A C J", "", dict(days=1)),
    ("A C J M O P", "H1 H2", dict(days=3)),
    ("", "A C J M O P", dict(days=1, budget=700000)),
    ("A B C", "Q R S X", dict(days=1, meals=["breakfast", "lunch", "dinner"])),
    ("A C J M", "Q R S T X H1 H2", dict(days=2, meals=["breakfast", "lunch", "dinner"], nights=1, budget=3000000)),
    ("A B C", "", dict(days=1, meals=["lunch"])),
    ("A B", "H1 H2", dict(days=2, budget=100000)),
    ("", "ALL", dict(days=3, meals=["breakfast", "lunch", "dinner"], budget=5000000)),
]


def main():
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    dataset = load_mock()
    rows = []
    for number, (must_visit, optional_places, settings) in enumerate(SCENARIOS, 1):
        if number == 9 and any(not row["valid"] for row in rows[:2]):
            raise RuntimeError("Small-instance verification failed; ALL is not run")
        print(f"Run {number}/{len(SCENARIOS)}: starting", flush=True)
        result = execute_run(dataset, must_visit, RunOptions(**settings), optional_places=optional_places)
        row = dict(scenario=number, must_visit=must_visit, optional_places=optional_places, settings=settings, log=str(result.path),
            draft_status=result.draft.native_status if result.draft else "INPUT_ERROR",
            phase_2_status=result.phase_2.native_status if result.phase_2 else "SKIPPED",
            valid=result.final is not None and result.error is None, metrics=result.final.metrics if result.final else None,
            draft_metrics=result.draft.metrics if result.draft else None,
            statistics=result.final.statistics if result.final else None, error=result.error)
        rows.append(row)
        print(f"Run {number}: draft={row['draft_status']}; phase_2={row['phase_2_status']}; valid={row['valid']}", flush=True)
    index_path = result.path/"raw"/"scenario_results.json"
    write_json(index_path, rows)
    if not index_path.is_file() or json.loads(index_path.read_text(encoding="utf-8")) != rows:
        raise OSError(f"Cannot verify batch log index: {index_path}")
    print(f"Batch log index saved and verified: {index_path.resolve()}", flush=True)


if __name__ == "__main__":
    main()
