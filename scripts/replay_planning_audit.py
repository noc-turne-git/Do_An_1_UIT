"""Run fixed Travelio planning cases and historical handoffs with offline routing."""
import argparse
from datetime import timedelta
import hashlib
import json
from math import isfinite
from pathlib import Path
import time

from benchmark_planning_quality import save

from ai.logging import trace_paths
from ai.planning import objectives, validator
from ai.planning.configuration import chat_optimization, chat_solver_config
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.handoff_adapter import build_planning_input
from ai.planning.routing_matrix import HaversineRoutingMatrix
from ai.planning.validator import ItineraryValidator
from ai.trace_view import resolve
from ai.workflows.planning.planning_handoff import PlanningHandoff
from shared.contracts import PlanningInput
from shared.taxonomy import matches_interest, planning_interest, planning_place_tags


def recorded_event(run, sequence, root=None):
    path = trace_paths(run_id=run, **({"root": root} if root else {}))[0]
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            event = json.loads(line)
            if event["sequence"] == sequence:
                return path, event
    raise ValueError(f"Missing sequence {sequence} in {path}")


def recorded_result(run, sequence, root=None):
    path, event = recorded_event(run, sequence, root)
    return resolve(event["result"], path.parent)


def prepare(root):
    if (root / "manifest.json").exists():
        raise ValueError("Choose a new output directory to prepare inputs")
    raw = Path("ai/tests/fixtures/planning_quality.json").read_text(encoding="utf-8")
    base = PlanningInput.model_validate_json(raw)
    base.solver_config.time_limit_seconds = 3
    cases = {"balanced": base}
    for pace in ("relaxed", "active"):
        case = base.model_copy(deep=True)
        for day in case.time_constraints.days:
            day.pace.value = pace
        cases[pace] = case
    for name in ("blocked_edge", "isolated_required_place"):
        case = base.model_copy(deep=True)
        for matrix in (case.travel_time_matrix, case.travel_distance_matrix):
            park = matrix.locations.index("park")
            walk = matrix.locations.index("walk")
            matrix.values[park][walk] = None
            if name == "isolated_required_place":
                case.must_visit_place_ids = ["park"]
                for i in range(len(matrix.locations)):
                    if i != park:
                        matrix.values[park][i] = matrix.values[i][park] = None
        cases[name] = case
    case = base.model_copy(deep=True)
    day = case.time_constraints.days[0]
    day.meal_windows[0].required = True
    day.target_activity_count.max.value = 0
    day.target_activity_count.max.is_hard = True
    day.target_activity_count.target.value = 0
    cases["required_meal_count_conflict"] = case
    for days, copies in ((7, 12), (14, 1)):
        case = base.model_copy(deep=True)
        day = case.time_constraints.days[0]
        case.hotel_nights = 0
        case.hotel_candidates = []
        case.must_visit_place_ids = []
        case.time_constraints.days = [
            day.model_copy(deep=True, update={
                "day": i + 1, "date": day.date + timedelta(days=i) if day.date else None,
                "start_location_id": "hotel", "end_location_id": "hotel",
            }) for i in range(days)
        ]
        case.candidate_places = [
            place.model_copy(update={"place_id": f"{place.place_id}-{i}", "latitude": place.latitude + i / 10000})
            for i in range(copies) for place in case.candidate_places
        ]
        hotel = base.hotel_candidates[0]
        coordinates = {place.place_id: (place.latitude, place.longitude) for place in case.candidate_places}
        coordinates["hotel"] = (hotel.latitude, hotel.longitude)
        matrices = HaversineRoutingMatrix(mode="car").build(coordinates)
        case.travel_time_matrix, case.travel_distance_matrix = matrices.time, matrices.distance
        cases[f"load_{days}_days_{len(case.candidate_places)}_venues"] = case
    old = "6eaf1cde-f111-449b-80f1-694a3770597b"
    historical = PlanningInput.model_validate(recorded_result(old, 312))
    cases["historical_pace_input"] = historical
    cases["historical_success"] = PlanningInput.model_validate(recorded_result(
        "51526805-885f-49bd-b649-851caf2e1dda", 115,
        Path("agent_results/system_live_requirements/trace")))
    for name, run, sequence in (
        ("historical_pace_handoff", old, 292),
        ("historical_persistence_handoff", "eeb2732f-9f59-49c0-8119-53fda720d4c9", 452),
    ):
        payload = recorded_result(run, sequence)
        handoff = PlanningHandoff.model_validate(payload.get("validated_output", payload))
        weights, optimization = chat_optimization(handoff.request.budget)
        config = chat_solver_config()
        config.time_limit_seconds = 10
        routes = (
            {"travel_time_matrix": historical.travel_time_matrix,
             "travel_distance_matrix": historical.travel_distance_matrix}
            if run == old else {"routing_provider": HaversineRoutingMatrix(mode="motorbike")}
        )
        started = time.perf_counter()
        cases[name] = build_planning_input(handoff, weights=weights, optimization=optimization,
                                           solver_config=config, **routes)
        save(root / "adaptation" / f"{name}.json", {
            "sequence": sequence, "run": run, "adaptation_seconds": time.perf_counter() - started,
            "locations": len(cases[name].travel_time_matrix.locations),
            "venues": len(cases[name].candidate_places), "hotels": len(cases[name].hotel_candidates),
        })
    manifest = {}
    for name, case in cases.items():
        path = root / "sources" / f"{name}.json"
        save(path, case.model_dump(mode="json"))
        manifest[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    save(root / "manifest.json", manifest)


def run_cases(root, phase, repeats, names, *, light=False):
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    for name, digest in manifest.items():
        if names and name not in names:
            continue
        data = (root / "sources" / f"{name}.json").read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Input hash changed for {name}")
        case = PlanningInput.model_validate_json(data)
        for repeat in range(1, repeats + 1):
            folder = root / phase / name / str(repeat)
            started = time.perf_counter()
            try:
                result = CPSATPlanningEngine().solve(case, artifacts=None if light else folder)
            except (ValueError, TypeError, RuntimeError) as exc:
                row = {"status": "exception", "exception": f"{type(exc).__name__}: {exc}",
                       "accepted": False, "elapsed_seconds": time.perf_counter() - started}
            else:
                validation_started = time.perf_counter()
                report = ItineraryValidator().check(result.itinerary, case, metrics=result.metrics)
                validation_seconds = time.perf_counter() - validation_started
                if light:
                    save(folder / "itinerary.json", result.itinerary.model_dump(mode="json"))
                    save(folder / "solver_result.json", {"statistics": result.statistics, "metrics": result.metrics})
                save(folder / "validator.json", report.as_dict())
                place_tags = {place.place_id: planning_place_tags(place) for place in case.candidate_places}
                aligned = rated = 0
                for day, plan in zip(case.time_constraints.days, result.itinerary.days):
                    interests = [tags for pref in day.preferences
                                 if (tags := planning_interest(pref, case.interest_types))]
                    for visit in (a for a in plan.activities if a.kind == "visit" and interests):
                        rated += 1
                        aligned += any(matches_interest(place_tags[visit.place_id], tags) for tags in interests)
                row = {
                    "status": result.native_status,
                    "accepted": report.validation.is_valid and report.validation.suggested_action == "accept"
                    and report.validation.covers_required_conditions(case),
                    "elapsed_seconds": time.perf_counter() - started, "metrics": result.metrics,
                    "validation_seconds": validation_seconds,
                    "build_seconds": result.statistics["build_time_seconds"],
                    "search_seconds": result.statistics["wall_time_seconds"],
                    "first_solution_seconds": result.statistics.get("first_solution_seconds"),
                    "extraction_seconds": result.statistics.get("extraction_seconds"),
                    "variables": result.model_summary["total_variables"],
                    "constraints": result.model_summary["total_constraints"],
                    "arcs": result.model_summary["counts"]["next"],
                    "preference_matches": aligned, "visits_with_preferences": rated,
                    "visits_per_day": [sum(a.kind == "visit" for a in d.activities)
                                       for d in result.itinerary.days],
                }
            save(folder / "measurement.json", {"input_sha256": digest, **row})
        print(f"{phase}: {name} ({repeats} runs)", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--phase", choices=["before", "after"])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--case", action="append", help="Run only the specified frozen case; repeat to select multiple")
    parser.add_argument("--idle-weight", type=float, help="Override idle weight for this offline sensitivity run")
    parser.add_argument("--light", action="store_true", help="Skip detailed model and search logs")
    args = parser.parse_args()
    if args.repeats <= 0:
        parser.error("--repeats must be positive")
    if args.phase:
        if args.idle_weight is not None:
            if not isfinite(args.idle_weight) or args.idle_weight < 0:
                parser.error("--idle-weight must be finite and nonnegative")
            objectives.IDLE_WEIGHT = validator.IDLE_WEIGHT = args.idle_weight
        run_cases(args.root, args.phase, args.repeats, args.case, light=args.light)
    elif args.idle_weight is not None:
        parser.error("--idle-weight requires --phase")
    else:
        prepare(args.root)
