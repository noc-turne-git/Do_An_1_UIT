"""Measure the real planning pipeline on fixed trips, for before/after comparisons.

capture: catalog -> Agent B -> Agent C (-> one supply-gap search -> Agent C) -> handoff -> frozen PlanningInput, plus pool quality;
solve: frozen inputs -> CP-SAT -> Validator, plus itinerary quality (no database or network);
compare: per-case differences between two result folders.

No LLM is called, so Agent C uses its documented default strategy. Travel times are
straight-line estimates. Results compare versions of the code or catalog; they do not
describe live chat quality.
"""
import argparse
import asyncio
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import statistics
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

START = date(2027, 1, 8)
NATURE, FOOD, CULTURE = ("cảnh thiên nhiên", ["nature_scenery"]), ("ẩm thực địa phương", ["local_food"]), \
    ("văn hóa lịch sử", ["culture_history"])
CASES = {
    "da_lat_couple": dict(city="Đà Lạt", days=3, adults=2, budget=8_000_000, transport="motorbike", interests=[NATURE, FOOD]),
    "ha_noi_culture": dict(city="Hà Nội", days=2, adults=2, budget=6_000_000, transport="taxi", interests=[CULTURE, FOOD]),
    "da_nang_family": dict(city="Đà Nẵng", days=3, adults=2, children_ages=[6, 10], budget=15_000_000, transport="car",
                           interests=[NATURE, FOOD], pace="relaxed"),
    "hue_day_trip": dict(city="Huế", days=1, adults=2, budget=1_500_000, transport="motorbike", interests=[CULTURE, FOOD]),
    "phu_quoc_comfort": dict(city="Phú Quốc", days=4, adults=2, budget=25_000_000, transport="car", interests=[NATURE]),
    "sa_pa_economical": dict(city="Sa Pa", days=3, adults=2, budget=3_500_000, transport="motorbike", interests=[NATURE],
                             budget_preferences={"spending_style": "economical"}),
    "nha_trang_friends": dict(city="Nha Trang", days=3, adults=4, budget=16_000_000, transport="car",
                              interests=[NATURE, FOOD], pace="active"),
    "ninh_binh_short": dict(city="Ninh Bình", days=2, adults=2, budget=4_000_000, transport="motorbike",
                            interests=[CULTURE, NATURE]),
}
# Inputs recorded from the audited Da Lat chat (conversation040/run001).
RECORDED = {f"trace_{name}": Path(f"agent_results/planning_quality_20261224/dot3/{name}.input.json")
            for name in ("motorbike", "economical", "partial_days", "car")}


def save(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def trip_request(city, days, adults, budget, transport, interests, *, children_ages=(), pace="balanced",
                 budget_preferences=None):
    from shared.contracts import TripRequest

    data = json.loads((ROOT / "shared/samples/trip_request.json").read_text(encoding="utf-8"))
    nights = days - 1
    data["destination"].update(city=city, province=None, selection_provenance={"source": "user", "evidence": city})
    data["trip"].update(start_date=str(START), end_date=str(START + timedelta(days=nights)), duration_days=days,
                        lodging_required=nights > 0, lodging_nights=nights)
    data["travelers"].update(adults=adults, children=len(children_ages), children_ages=list(children_ages))
    data["budget"].update(amount=budget, preferences=budget_preferences,
                          includes=["admission", "food", *(["accommodation"] if nights else [])])
    data["preferences"].update(interests=[label for label, _ in interests], pace=pace, transport_modes=[transport],
        taxonomy_interests=[{"text": label, "taxonomy_ids": ids, "service_tags": [], "query": label,
                             "origin": "explicit", "is_hard": False} for label, ids in interests])
    data["daily_preferences"] = []
    data["meta"] = {"raw_prompt": f"Baseline {city}", "field_confidences": {}, "field_sources": {
        "preferences.interests": "user", "preferences.pace": "user", "preferences.transport_modes": "user",
        "trip.timezone": "user"}}
    return TripRequest.model_validate(data)


def spending_reach(planning):
    """Highest group cost the pool can offer for the trip's stays, meals and visits, against the budget.

    Uses the dearest distinct venues and charges a shared ticket once. It is a necessary
    condition: a reach below 0.9 proves the target impossible, a higher one does not prove a schedule.
    """
    days, tickets = planning.time_constraints.days, {}
    for item in planning.shared_passes:
        tickets.update(dict.fromkeys(item.place_ids, item.product_key))
    def best(places, count):
        costs = {}
        for place in places:
            key = tickets.get(place.place_id, place.place_id)
            costs[key] = max(costs.get(key, 0), place.estimated_total_cost.max)
        return sum(sorted(costs.values(), reverse=True)[:count])
    visits = best([p for p in planning.candidate_places if p.activity_role == "visit"],
                  sum(day.visit_target or day.target_activity_count.target.value for day in days))
    meals = sum(best([p for p in planning.candidate_places if role in (p.meal_scores or {})],
                     sum(any(meal.type == role for meal in day.meal_windows) for day in days))
                for role in ("breakfast", "lunch", "dinner"))
    stay = max((hotel.nightly_cost for hotel in planning.hotel_candidates), default=0) * planning.hotel_nights
    return round((visits + meals + stay) / planning.budget.amount, 3)


async def fill_supply_gaps(agent, upstream, evaluation):
    """The workflow's single supply-gap round, without its checkpoints."""
    from uuid import UUID
    from ai.agents.destination.catalog import area_key
    from ai.agents.recommendation.scoring import pool_cap
    from ai.schemas.interaction_contracts import SearchArea, SupplementalSearchRequest
    from ai.workflows.planning.candidate_pool import merge_candidates
    from ai.workflows.planning.search_quota import SearchLimits, reserve_search
    from ai.workflows.planning.search_targets import supply_gap_targets

    region, limits = upstream.destination.selected_region, SearchLimits()
    area = SearchArea(destination_artifact_id=UUID(int=2), area_id=area_key(region.city), region=region,
                      timezone=upstream.request.trip.timezone)
    targets = [item.target for item in supply_gap_targets(evaluation, upstream, area, 0, agent.supplemental_capabilities(),
                                                              limit=limits.targets_per_batch)]
    charge = reserve_search(limits, [], 0, targets, capability=agent.supplemental_usage(limits.targets_per_batch))
    if charge is None:
        return upstream, []
    result = await agent.search_supplemental(SupplementalSearchRequest(
        operation_id=UUID(int=3), workflow_id=UUID(int=1), input_revision=0, pool_artifact_id=UUID(int=4),
        time_constraints_artifact_id=UUID(int=5), request=upstream.request, destination=upstream.destination,
        time_constraints=upstream.time_constraints, targets=targets, quota=charge.allowance,
        popularity_cap=pool_cap(p.user_rating_count for p in upstream.places if p.category != "hotel")))
    merge = merge_candidates(upstream.places, result.candidates, max_pool=agent.settings.graph_max_candidates,
                             max_new=charge.allowance.max_new_candidates)
    return upstream.model_copy(update={"places": merge.candidates}), merge.added_ids


def pool_quality(places, evaluation, planning, report):
    activities = [p for p in places if p.category != "hotel"]
    prices = {item.place_id: item for item in evaluation.places}
    visits = [p for p in planning.candidate_places if p.activity_role == "visit"]
    meals = [p for p in planning.candidate_places if p.activity_role == "meal"]
    return {
        "candidates": len(places), "activities": len(activities), "hotels": len(places) - len(activities),
        "mean_place_score": round(statistics.mean(p.recommendation.score.place_score for p in activities), 4),
        "mean_rating": round(statistics.mean(p.rating for p in activities if p.rating is not None), 3),
        "priced_share": round(sum(prices[p.place_id].price_min is not None for p in activities) / len(activities), 3),
        "usable_visits": len(visits), "usable_meals": len(meals), "usable_hotels": len(planning.hotel_candidates),
        "meals_by_slot": dict(sorted(Counter(slot for p in meals for slot in p.meal_scores or ()).items())),
        "free_visits": sum(p.estimated_total_cost.max == 0 for p in visits),
        "dish_types": len({dish for p in meals for dish in p.dish_types or ()}),
        "spending_reach": spending_reach(planning),
        "exclusions": dict(sorted(Counter(getattr(planning, "candidate_exclusions", {}).values()).items())),
        "experience_types": len({p.experience_type for p in visits if p.experience_type}),
        "warnings": sorted({w.split(":")[0] for w in (report.warnings if report else [])}),
    }


async def capture(root, source, semantic, names, fill_gaps=True):
    from ai.agents.budget.contracts import BudgetInput
    from ai.agents.destination.agent import ExplicitDestinationAgent
    from ai.agents.recommendation.agent import GoogleRecommendationAgent
    from ai.planning.configuration import chat_optimization, chat_solver_config
    from ai.planning.constraint_planner import DeterministicConstraintPlanner, PlannerDefaults
    from ai.planning.handoff_adapter import build_planning_input
    from ai.planning.meal_requirements import MEAL_POLICY
    from ai.planning.routing_matrix import HaversineRoutingMatrix
    from ai.workflows.planning.planning_handoff import prepare_planning_handoff
    from app.repositories.budget_catalog import BudgetCatalog
    from app.services.budget import build_budget_agent
    from scripts.agent_b_qwen_local import remote_settings, target_engine, trial_settings
    from scripts.sync_catalog import source_engine
    from uuid import UUID

    engine = (target_engine() if source == "local" else source_engine()).execution_options(postgresql_readonly=True)
    settings = (trial_settings() if source == "local" else remote_settings()).model_copy(update={
        "llm_provider": "mock", **({} if semantic else {"place_embedding_model": "disabled"})})
    # Same defaults as the chat workflow (workflow_factory._catalog_graph).
    defaults = PlannerDefaults(activity_start="08:00", activity_end="22:00", min_activities=0, target_activities=2,
                               max_activities=4, rest_minutes=60, meal_windows=list(MEAL_POLICY.values()))
    catalog = BudgetCatalog(engine)
    try:
        for name in names:
            request = trip_request(**CASES[name])
            destination = await ExplicitDestinationAgent().select(request)
            constraints = DeterministicConstraintPlanner().plan(request, defaults)
            try:
                agent = GoogleRecommendationAgent(settings, catalog=catalog)
                result = await agent.find_initial(
                    request, destination, constraints, max_candidates=settings.graph_max_candidates, exclude_place_ids=[])
                upstream = BudgetInput(request=request, destination=destination, time_constraints=constraints,
                                       places=result.places, recommendation_report=result.report)
                budget_agent = build_budget_agent(settings, catalog=catalog)
                evaluation = await budget_agent.evaluate(upstream)
                before_gaps, added = evaluation.supply_gaps, []
                if fill_gaps and before_gaps:
                    upstream, added = await fill_supply_gaps(agent, upstream, evaluation)
                    if added:
                        evaluation = await budget_agent.evaluate(upstream)
                handoff = prepare_planning_handoff(
                    UUID(int=1), upstream, evaluation,
                    sum(settings.place_score_weights) + settings.place_score_must_visit_bonus,
                    settings.score_aggregation_weights)
                weights, optimization = chat_optimization(handoff.request.budget)
                planning = build_planning_input(
                    handoff, weights=weights, optimization=optimization, solver_config=chat_solver_config(),
                    routing_provider=HaversineRoutingMatrix(mode=CASES[name]["transport"]))
            except Exception as exc:
                row = {"error": f"{getattr(exc, 'code', type(exc).__name__)}: {exc}"[:500]}
            else:
                row = pool_quality(upstream.places, evaluation, planning, result.report)
                row.update(gap_added_ids=added, gaps_before_search=len(before_gaps))
                row["supply_gaps"] = [gap.model_dump(mode="json", exclude={"exclude_place_ids", "unusable_place_ids"})
                                      for gap in evaluation.supply_gaps]
                row.update(readiness=handoff.readiness, blockers=handoff.blockers,
                           candidate_ids=sorted(p.place_id for p in upstream.places))
                save(root / "inputs" / f"{name}.json", planning.model_dump(mode="json"))
            save(root / "pool" / f"{name}.json", row)
            print(f"capture {name}: {row.get('error') or {k: row[k] for k in ('activities', 'usable_visits', 'usable_meals', 'usable_hotels')}}",
                  flush=True)
    finally:
        engine.dispose()
    if semantic and source == "local":
        for name, path in RECORDED.items():
            if path.exists():
                (root / "inputs" / f"{name}.json").write_bytes(path.read_bytes())


def solve(path, output, time_limit, seed=None, replan=False, allow_repeats=False):
    from ai.planning.engine import CPSATPlanningEngine
    from ai.planning.quality import itinerary_rank, plan_value, replan_stages
    from ai.planning.scheduling_policy import dish_allowance, meal_specialty
    from ai.planning.validator import ItineraryValidator
    from scripts.replay_meal_budget import measure
    from shared.contracts import PlanningInput

    raw = path.read_bytes()
    case = PlanningInput.model_validate_json(raw)
    if time_limit:
        case.solver_config.time_limit_seconds = time_limit
    if seed is not None:
        case.solver_config.random_seed = seed
    case.optimization.allow_restaurant_repeats = allow_repeats
    result = CPSATPlanningEngine().solve(case)
    first, seconds, replanned = result, result.statistics["total_time_seconds"], None
    # The chat's engine round. Frozen inputs hold no catalog, so Agent B rounds are not replayed.
    if replan and result.itinerary.status == "feasible":
        checked = ItineraryValidator().check(result.itinerary, case).validation
        if any(stage == "planning_engine" for stage, _ in replan_stages(checked)):
            retry = case.model_copy(deep=True)
            retry.solver_config.random_seed += 1
            second = CPSATPlanningEngine().solve(retry)
            seconds += second.statistics["total_time_seconds"]
            ranks = [itinerary_rank(item.itinerary, case) if item.itinerary.status == "feasible" else None
                     for item in (first, second)]
            replanned = {"before": ranks[0], "after": ranks[1], "kept": "first"}
            if ranks[1] is not None and ranks[1] > ranks[0]:
                result, replanned["kept"] = second, "second"
    plan = result.itinerary
    report = ItineraryValidator().check(plan, case, metrics=result.metrics).validation
    kinds = {p.place_id: p.experience_type for p in case.candidate_places}
    visits = [a.place_id for day in plan.days for a in day.activities if a.kind == "visit"]
    typed = [kinds[key] for key in visits if kinds.get(key)]
    quality = measure(plan, case)
    restaurants = [a.place_id for day in plan.days for a in day.activities if a.kind == "meal"]
    places = {p.place_id: p for p in case.candidate_places}
    dishes = Counter(dish for key in restaurants if (dish := meal_specialty(places[key])))
    row = {
        "input_sha256": sha256(raw).hexdigest(), "status": result.native_status, "days": len(plan.days),
        "accepted": bool(report.is_valid and report.suggested_action == "accept" and report.covers_required_conditions(case)),
        "suggested_action": report.suggested_action, "visits": len(visits),
        "meals": sum(day["meals"] for day in quality["scheduled"]), "expected_meals": quality["expected_meals"],
        "visits_per_day": [day["visits"] for day in quality["scheduled"]],
        "meals_per_day": [day["meals"] for day in quality["scheduled"]],
        "repeated_restaurants": sum(n - 1 for day in quality["scheduled"] for n in day["repeated_restaurants"].values()),
        "distinct_experience_types": len(set(typed)),
        "variety": round(len(set(typed)) / len(typed), 3) if typed else None,
        "budget_utilization": round(quality["utilization"], 4) if quality["utilization"] is not None else None,
        "travel_minutes": quality["travel_minutes"], "utility": (result.metrics or {}).get("utility"),
        "trip_repeated_restaurants": len(restaurants) - len(set(restaurants)),
        "expected_cost_share": round(result.metrics["expected_cost"] / case.budget.amount, 4)
        if result.metrics and case.budget.amount else None,
        "upper_cost_share": round(result.metrics["total_cost"]["max"] / case.budget.amount, 4)
        if result.metrics and case.budget.amount else None,
        "plan_value": round(plan_value(case, plan, result.metrics), 4) if result.metrics else None,
        "repeated_dishes": sum(max(0, n - dish_allowance(len(plan.days))) for n in dishes.values()),
        "findings": [[w.rule, w.day, w.actual, w.expected] for w in report.warnings if w.expected],
        "replan": replanned,
        "total_seconds": round(seconds, 2),
        "solver_seconds": round(result.statistics["wall_time_seconds"], 3),
        "first_solution_seconds": result.statistics.get("first_solution_seconds"),
        "solver_config": case.solver_config.model_dump(mode="json"),
        "metrics": result.metrics, "itinerary": plan.model_dump(mode="json"),
    }
    save(output / f"{path.stem}.json", row)
    return path.stem, row


SHOWN = ("status", "accepted", "visits_per_day", "meals_per_day", "expected_meals", "distinct_experience_types",
         "variety", "trip_repeated_restaurants", "replan", "findings", "budget_utilization", "expected_cost_share", "plan_value", "utility", "travel_minutes", "solver_seconds")


def results(root):
    return {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted((root / "solved").glob("*.json"))}


def pools(root):
    return {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted((root / "pool").glob("*.json"))}


def totals(rows):
    known = [row for row in rows.values() if "error" not in row]
    used = [row["budget_utilization"] for row in known if row["budget_utilization"] is not None]
    varied = [row["variety"] for row in known if row["variety"] is not None]
    return {"cases": len(rows), "accepted": sum(row["accepted"] for row in known),
            "visits_per_day": round(sum(row["visits"] for row in known) / sum(row["days"] for row in known), 2),
            "meal_coverage": round(sum(row["meals"] for row in known) / sum(row["expected_meals"] for row in known), 3),
            "mean_variety": round(statistics.mean(varied), 3), "mean_budget_utilization": round(statistics.mean(used), 3),
            "median_solver_seconds": round(statistics.median(row["solver_seconds"] for row in known), 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["capture", "solve", "compare"])
    parser.add_argument("root", type=Path)
    parser.add_argument("other", type=Path, nargs="?", help="compare: the later result folder")
    parser.add_argument("--source", choices=["local", "supabase"], default="local")
    parser.add_argument("--no-semantic", action="store_true", help="Rank by catalog fields only, without an encoder")
    parser.add_argument("--no-gap-search", action="store_true", help="capture: skip the supply-gap round")
    parser.add_argument("--inputs", type=Path, help="solve: reuse another baseline's frozen inputs")
    parser.add_argument("--time-limit", type=int, help="solve: override the recorded solver limit")
    parser.add_argument("--seed", type=int, help="solve: override the recorded solver seed")
    parser.add_argument("--replan", action="store_true", help="solve: add the chat's engine round and keep the better result")
    parser.add_argument("--allow-repeats", action="store_true", help="solve: as if the user accepted repeated restaurants")
    parser.add_argument("--jobs", type=int, default=2, help="Parallel solves. Keep it equal across compared runs")
    parser.add_argument("--case", action="append")
    args = parser.parse_args()
    if args.action == "capture":
        asyncio.run(capture(args.root, args.source, not args.no_semantic, args.case or list(CASES),
                            not args.no_gap_search))
        save(args.root / "manifest.json", {
            "source": args.source, "semantic": not args.no_semantic,
            "commit": subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip(),
            "worktree_diff_sha256": sha256(subprocess.run(["git", "diff", "HEAD"], capture_output=True, cwd=ROOT).stdout).hexdigest(),
            "inputs": {p.stem: sha256(p.read_bytes()).hexdigest() for p in sorted((args.root / "inputs").glob("*.json"))}})
    elif args.action == "solve":
        paths = [p for p in sorted((args.inputs or args.root / "inputs").glob("*.json")) if not args.case or p.stem in args.case]
        if not paths:
            parser.error("No frozen inputs; run capture first")
        with ProcessPoolExecutor(args.jobs) as pool:
            for name, row in pool.map(solve, paths, [args.root / "solved"] * len(paths), [args.time_limit] * len(paths),
                                      [args.seed] * len(paths), [args.replan] * len(paths), [args.allow_repeats] * len(paths)):
                print(name, {key: row[key] for key in SHOWN if key in row}, flush=True)
        save(args.root / "summary.json", totals(results(args.root)))
        print(json.dumps(totals(results(args.root)), indent=1))
    else:
        if args.other is None:
            parser.error("compare needs two folders")
        for title, read, ignored in (("pool", pools, set()), ("solved", results, {"metrics", "itinerary", "solver_config"})):
            before, after = read(args.root), read(args.other)
            for name in sorted(before.keys() & after.keys()):
                changed = {key: [before[name].get(key), after[name].get(key)]
                           for key in before[name].keys() | after[name].keys()
                           if key not in ignored and before[name].get(key) != after[name].get(key)}
                print(title, name, json.dumps(changed, ensure_ascii=False) if changed else "identical")
            if before.keys() ^ after.keys():
                print(title, "only in one folder:", sorted(before.keys() ^ after.keys()))
        for root in (args.root, args.other):
            if (root / "summary.json").exists():
                print(root, (root / "summary.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
