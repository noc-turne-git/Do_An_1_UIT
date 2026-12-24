import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ai.planning.configuration import chat_optimization, chat_solver_config
from ai.planning.constraint_planner import DeterministicConstraintPlanner, PlannerDefaults
from ai.planning.meal_requirements import MEAL_POLICY
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.routing_matrix import HaversineRoutingMatrix, with_open_endpoints
from ai.planning.validator import ItineraryValidator
from ai.workflows.planning.planning_handoff import PlanningHandoff
from scripts.replay_meal_budget import measure, read_event
from shared.contracts import PlanningInput, clock_minutes
from shared.planning_endpoints import VIRTUAL_IDS


def replay(case):
    result = CPSATPlanningEngine().solve(case)
    plan = result.itinerary
    validation = ItineraryValidator().check(plan, case, metrics=result.metrics).validation
    check_in = next((a for day in plan.days for a in day.activities if a.kind == "check_in"), None)
    rest = next((b for day in plan.days for b in day.time_blocks
                 if check_in and day.day == 1 and b.kind == "rest" and b.start_time == check_in.departure_time), None)
    blocks = [clock_minutes(b.end_time) - clock_minutes(b.start_time)
              for day in plan.days for b in day.time_blocks if b.kind == "free_time" and b.end_time]
    legs = (plan.routing_estimate.legs or []) if plan.routing_estimate else []
    restaurants = Counter(a.place_id for day in plan.days for a in day.activities if a.kind == "meal")
    travel_by_day = {day.day: sum(a.travel_minutes_from_previous or 0 for a in day.activities)
                     + (day.return_travel_minutes or 0) for day in plan.days}
    return measure(plan, case) | {
        "check_in": check_in.start_time if check_in else None,
        "check_in_rest": clock_minutes(rest.end_time) - clock_minutes(rest.start_time) if rest else 0,
        "restaurant_repeats": sum(n - 1 for n in restaurants.values()),
        "meal_slots": [[a.meal_type for a in d.activities if a.meal_type] for d in plan.days],
        "evening": [[a.place_id for a in d.activities if a.kind == "visit" and a.start_time >= "18:00"] for d in plan.days],
        "ends": [d.return_time or (d.activities[-1].departure_time if d.activities else None) for d in plan.days],
        "idle": sum(blocks), "longest_gap": max(blocks, default=0),
        "travel_by_day": travel_by_day,
        "longest_leg": max((leg.duration_minutes for leg in legs), default=0),
        "meters": sum(leg.distance_m for leg in legs),
        "expected_solver": (result.metrics or {}).get("expected_cost"),
        "search_seconds": result.statistics["wall_time_seconds"],
        "validator": validation.suggested_action,
        "required_covered": validation.covers_required_conditions(case),
        "violations": [v.model_dump(mode="json") for v in validation.violations],
        "itinerary": plan.model_dump(mode="json"),
    }


def main():
    parser = argparse.ArgumentParser(description="Replay Travelio scheduling policy on the saved Da Lat trace.")
    parser.add_argument("phase")
    parser.add_argument("--frozen", type=Path, help="Reuse inputs for an engine-only comparison")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    trace = Path("ai/logs/conversations/conversation040/runs/run001")
    handoff = PlanningHandoff.model_validate(read_event(trace, 485)["output"])
    baseline = PlanningInput.model_validate(read_event(trace, 493))
    defaults = PlannerDefaults(activity_start="08:00", activity_end="22:00", min_activities=0,
                               target_activities=2, max_activities=4, rest_minutes=60,
                               meal_windows=list(MEAL_POLICY.values()))
    output = Path("agent_results/planning_quality_20261224") / args.phase
    output.mkdir(parents=True, exist_ok=True)
    for name in ("motorbike", "economical", "partial_days", "car"):
        path = output / f"{name}.input.json"
        if args.frozen:
            case = PlanningInput.model_validate_json((args.frozen / path.name).read_bytes())
        else:
            case = baseline.model_copy(deep=True)
            request = handoff.request.model_copy(deep=True)
            case.solver_config = chat_solver_config()
            if name != "motorbike":
                case.solver_config.time_limit_seconds = 10
            if name == "economical":
                case.budget.preferences = {"spending_style": "economical"}
            if name == "partial_days":
                from datetime import datetime
                request.trip.arrival.datetime = datetime.fromisoformat("2026-12-24T16:30:00+07:00")
                request.trip.departure.datetime = datetime.fromisoformat("2026-12-26T10:00:00+07:00")
                for field in ("arrival", "departure"):
                    request.meta.field_sources[f"trip.{field}.datetime"] = "user"
            if name == "car":
                request.preferences.transport_modes = ["car"]
                coordinates = {p.place_id: (p.latitude, p.longitude)
                               for p in [*case.candidate_places, *case.hotel_candidates]}
                routes = HaversineRoutingMatrix(mode="car").build(coordinates)
                case.travel_time_matrix = with_open_endpoints(routes.time, VIRTUAL_IDS)
                case.travel_distance_matrix = with_open_endpoints(routes.distance, VIRTUAL_IDS)
            case.time_constraints = DeterministicConstraintPlanner().plan(request, defaults)
            case.weights, case.optimization = chat_optimization(case.budget)
        path.write_text(case.model_dump_json(indent=2), encoding="utf-8")
        result_path = output / f"{name}.json"
        data = {"input_sha256": sha256(path.read_bytes()).hexdigest(), "runs": []}
        for _ in range(args.repeats):
            data["runs"].append(replay(case))
            result_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"{args.phase} {name} {len(data['runs'])}", flush=True)


if __name__ == "__main__":
    main()
