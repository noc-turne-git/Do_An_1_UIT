"""Compare budget optimization on frozen PlanningInput snapshots without network calls."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import platform
import statistics

import ortools

from ai.planning.configuration import chat_optimization
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.validator import ItineraryValidator
from scripts.replay_meal_budget import measure
from shared.contracts import PlanningInput
from shared.planning_endpoints import VIRTUAL_IDS


def run(source):
    result = CPSATPlanningEngine().solve(source)
    plan = result.itinerary
    report = ItineraryValidator().check(plan, source, metrics=result.metrics).validation
    metrics = result.metrics or {}
    place_visits = Counter(activity.place_id for day in plan.days for activity in day.activities
                           if activity.kind == "visit")
    restaurant_visits = Counter(activity.place_id for day in plan.days for activity in day.activities
                                if activity.kind == "meal")
    return measure(plan, source) | {
        "validator": report.suggested_action,
        "violations": [item.model_dump(mode="json") for item in report.violations],
        "expected_solver": metrics.get("expected_cost"),
        "objective": metrics.get("objective_components"),
        "budget_diagnostic": metrics.get("budget_optimization"),
        "categories": metrics.get("breakdown"),
        "restaurant_repeats": sum(count - 1 for count in restaurant_visits.values()),
        "visit_repeats": sum(count - 1 for count in place_visits.values()),
        "routes": metrics.get("routes"),
        "hotel": plan.selected_hotel_id,
        "days": metrics.get("days"),
        "timing": {key: value for key, value in result.statistics.items()
                   if key.endswith(("_seconds", "_status"))},
    }


def make_variants(baseline):
    for name, amount, economical in (
        ("low", 2_800_000, False), ("medium", 5_000_000, False), ("high", 12_000_000, False),
        ("economical", 5_000_000, True), ("no_budget", None, False),
    ):
        source = baseline.model_copy(deep=True)
        source.budget.amount = amount
        source.budget.preferences = {"spending_style": "economical"} if economical else None
        source.solver_config.time_limit_seconds = 10
        yield name, source
    source = baseline.model_copy(deep=True)
    source.solver_config.time_limit_seconds = 10
    first, last = source.time_constraints.days[0], source.time_constraints.days[-1]
    first.activity_window.start.value = "16:30"
    first.activity_window.start.is_hard = True
    first.meal_windows = [slot for slot in first.meal_windows if slot.type == "dinner"]
    last.activity_window.end.value = "10:00"
    last.activity_window.end.is_hard = True
    last.meal_windows = [slot for slot in last.meal_windows if slot.type == "breakfast"]
    yield "partial_days", source
    source = baseline.model_copy(deep=True)
    source.solver_config.time_limit_seconds = 3
    source.time_constraints.days = source.time_constraints.days[:1]
    source.time_constraints.days[0].meal_windows = []
    source.hotel_candidates, source.hotel_nights = [], 0
    source.candidate_places = [place for place in source.candidate_places
                               if place.activity_role != "meal" and place.estimated_total_cost.max == 0]
    retained = {place.place_id for place in source.candidate_places}
    source.price_snapshots = {key: value for key, value in source.price_snapshots.items() if key in retained}
    for matrix in (source.travel_time_matrix, source.travel_distance_matrix):
        # Keep the virtual endpoints and slice the retained real rows/columns.
        indices = [i for i, key in enumerate(matrix.locations) if key in retained or key in VIRTUAL_IDS]
        matrix.locations = [matrix.locations[i] for i in indices]
        matrix.values = [[matrix.values[i][j] for j in indices] for i in indices]
    yield "free_only", source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--write-variants", type=Path)
    parser.add_argument("--source-archive", type=Path)
    args = parser.parse_args()
    if not args.output and not args.write_variants:
        parser.error("--output or --write-variants is required")
    if args.write_variants:
        args.write_variants.mkdir(parents=True, exist_ok=True)
        baseline = PlanningInput.model_validate_json(args.inputs[0].read_bytes())
        for name, source in make_variants(baseline):
            frozen = PlanningInput.model_validate(source.model_dump()).model_dump_json(indent=2)
            (args.write_variants / f"{name}.json").write_text(frozen, encoding="utf-8")
    if args.output is None:
        return
    args.output.parent.mkdir(parents=True, exist_ok=True)
    results = {"ortools": ortools.__version__, "python": platform.python_version(),
               "source_archive_sha256": sha256(args.source_archive.read_bytes()).hexdigest()
               if args.source_archive else None, "scenarios": {}}
    for path in args.inputs:
        source = PlanningInput.model_validate_json(path.read_bytes())
        _, source.optimization = chat_optimization(source.budget)
        frozen = source.model_dump_json().encode()
        scenario = results["scenarios"][path.stem] = {
            "input_sha256": sha256(frozen).hexdigest(),
            "config": source.solver_config.model_dump(),
            "runs": [],
        }
        for _ in range(args.repeats):
            scenario["runs"].append(run(source))
            for key in ("utilization", "expected_solver", "travel_minutes"):
                values = [row[key] for row in scenario["runs"] if row[key] is not None]
                scenario[key] = [min(values), statistics.median(values), max(values)] if values else None
            args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
