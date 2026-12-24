"""Replay meal pricing and CP-SAT per destination for families with children of different ages.

Uses the frozen food catalog and straight-line travel times, so it needs no network, database or LLM.
Compares each family with the same adults travelling without children.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai.agents.budget.contracts import CatalogPrice, PriceSelection, PriceStatus, PriceTripContext, Unit
from ai.agents.budget.prices import charge_meal_payers, load_metadata, normalize_price
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.handoff_adapter import _price_snapshot
from ai.planning.routing_matrix import HaversineRoutingMatrix, with_open_endpoints
from ai.planning.validator import ItineraryValidator
from shared.contracts import PlanningInput, Travelers
from shared.planning_endpoints import VIRTUAL_IDS

CATALOG = Path("agent_results/food_catalog_enrichment_20261223")
BASELINE = Path("agent_results/meal_budget_replay/after_catalog_input.json")
METADATA = Path("backend/app/data/agent_c_price_normalized_2026-12-11-v1.csv")
FAMILIES = {"no_children": [], "age_4": [4], "age_5": [5], "age_6": [6], "ages_4_5_6": [4, 5, 6]}
ROLES = ("breakfast", "lunch", "dinner")


def scenario_for(base, rows, roles, metadata, travelers, seconds):
    party = travelers.adults + travelers.children
    trip = PriceTripContext(adults=travelers.adults, children=travelers.children,
                            children_ages=tuple(travelers.children_ages), party_size=party, dates=(None,), nights=0,
                            destination_city=None, destination_province=None, activity_windows=((480, 1320),))
    scenario = json.loads(json.dumps(base))
    day = scenario["time_constraints"]["days"][0]
    day.update(date=None, start_location_id=None, end_location_id=None, preferences=[])
    scenario["time_constraints"].update(days=[day], required_interests=[])
    scenario["budget"].update(amount=10_000_000, includes=["food"], excludes=[])
    scenario.update(hotel_candidates=[], hotel_nights=0, must_visit_place_ids=[], avoid_place_ids=[],
                    price_snapshots={}, candidate_places=[], interest_types={}, budget_guidance=None)
    prices, coordinates, unknown = {}, {}, []
    for key, row in sorted(rows.items()):
        record = CatalogPrice.model_validate({name: row[name] for name in CatalogPrice.model_fields if name in row})
        price = normalize_price(record, metadata.rows.get(key), "meal", Unit.MEAL, selection=PriceSelection(trip=trip),
                                party_size=party, children=travelers.children)
        price = charge_meal_payers(price, travelers.meal_payers, party)
        snapshot = _price_snapshot(price, party, None)
        cost = snapshot.group_cost()
        if cost is None:
            unknown.append(key)
            continue
        prices[key] = cost
        coordinates[key] = (row["latitude"], row["longitude"])
        scenario["price_snapshots"][key] = snapshot.model_dump(mode="json")
        scenario["candidate_places"].append(dict(
            place_id=key, types=row["types"], primary_taxonomy=row["primary_taxonomy"],
            taxonomy_tags=row["taxonomy_tags"], activity_role="meal", budget_category="food", score_places=80,
            meal_scores={role: 80 for role in roles[key]},
            visit_duration_typical=row["visit_duration"]["typical_minutes"],
            estimated_total_cost={**cost.model_dump(), "currency": "VND"},
            price_status=price.price_status if price.price_status in {
                PriceStatus.VERIFIED_FREE, PriceStatus.ESTIMATED_FREE} else "ESTIMATED",
            price_confidence_score=price.confidence, latitude=row["latitude"], longitude=row["longitude"],
            cluster_id=None, opening_hours=row["opening_hours"]))
    routing = HaversineRoutingMatrix(mode="motorbike").build(coordinates)
    scenario["travel_time_matrix"] = with_open_endpoints(routing.time, VIRTUAL_IDS).model_dump(mode="json")
    scenario["travel_distance_matrix"] = with_open_endpoints(routing.distance, VIRTUAL_IDS).model_dump(mode="json")
    scenario["solver_config"].update(time_limit_seconds=seconds, num_workers=1)
    return PlanningInput.model_validate(scenario), prices, unknown


def replay(job):
    area, seconds = job
    audit = json.loads((CATALOG / "audit.json").read_text(encoding="utf-8"))["rows"]
    with gzip.open(CATALOG / "after.json.gz", "rt", encoding="utf-8") as stream:
        catalog = json.load(stream)["rows"]
    roles = {key: [role for role in audit[key]["adapter"] if role in ROLES] for key in catalog}
    rows = {key: row for key, row in catalog.items() if row["area_id"] == area and roles[key]}
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    metadata = load_metadata(METADATA, "2026-12-11-v1")
    result, adults_only = {}, None
    for family, ages in FAMILIES.items():
        travelers = Travelers(adults=2, children=len(ages), children_ages=ages)
        source, prices, unknown = scenario_for(base, rows, roles, metadata, travelers, seconds)
        adults_only = adults_only or prices
        # Group tariffs cover the table, so compare only fares that scale with guests.
        payers = travelers.meal_payers
        wrong = [key for key, cost in prices.items() if key in adults_only
                 and (cost.min, cost.max) != (adults_only[key].min * payers // 2, adults_only[key].max * payers // 2)]
        solved = CPSATPlanningEngine().solve(source)
        validation = ItineraryValidator().check(solved.itinerary, source, metrics=solved.metrics).validation
        meals = [a for day in solved.itinerary.days for a in day.activities if a.kind == "meal"]
        cost = solved.itinerary.summary.total_cost
        result[family] = dict(
            party=travelers.adults + travelers.children, payers=payers, priced=len(prices), unknown=len(unknown),
            newly_unknown=sorted(adults_only.keys() - prices.keys()), wrong_cost=wrong,
            solver=str(solved.itinerary.diagnostics.native_solver_status), meals=[a.meal_type for a in meals],
            total=cost.model_dump() if cost else None,
            total_matches=bool(cost) and cost.max == sum(prices[a.place_id].max for a in meals),
            violations=[item.rule for item in validation.violations], validator=validation.suggested_action)
    return area, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("agent_results/child_meal_replay_20261225/results.json"))
    parser.add_argument("--area", action="append", help="Limit to these area IDs")
    parser.add_argument("--time-limit", type=int, default=5, help="Solver seconds per family")
    parser.add_argument("--jobs", type=int, default=6)
    args = parser.parse_args()
    runs = json.loads((CATALOG / "audit.json").read_text(encoding="utf-8"))["runs"]
    areas = args.area or [run["area_id"] for run in runs]
    with ProcessPoolExecutor(args.jobs) as pool:
        results = dict(pool.map(replay, [(area, args.time_limit) for area in areas]))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = 0
    for area, families in results.items():
        for family, row in families.items():
            ok = (not row["newly_unknown"] and not row["wrong_cost"] and not row["violations"]
                  and row["total_matches"] and row["meals"] == families["no_children"]["meals"])
            failed += not ok
            print(f"{'PASS' if ok else 'FAIL'} {area:12} {family:12} guests={row['party']} payers={row['payers']} "
                  f"priced={row['priced']} unknown={row['unknown']} meals={len(row['meals'])} "
                  f"max={row['total'] and row['total']['max']} {row['solver']} {row['validator']}")
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
