"""Replay the recorded Travelio meal and cost regressions with the original matrices."""
import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path
import time

from ai.planning.configuration import chat_optimization
from ai.planning.cost_projection import project_itinerary_costs
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.handoff_adapter import _price_snapshot
from ai.planning.routing_matrix import HaversineRoutingMatrix, with_open_endpoints
from ai.planning.validator import ItineraryValidator
from ai.trace_view import resolve
from ai.agents.budget.contracts import CatalogPrice, Unit
from ai.agents.budget.prices import load_metadata, normalize_price
from shared.contracts import Itinerary, PlanningInput
from shared.planning_endpoints import VIRTUAL_IDS
from shared.taxonomy import matches_interest, planning_interest, planning_place_tags


def read_event(folder, sequence):
    with (folder / "events.jsonl").open(encoding="utf-8") as stream:
        event = next(event for line in stream if (event := json.loads(line))["sequence"] == sequence)
    return resolve(event["result"], folder)


def measure(plan, source):
    total = plan.summary.total_cost
    lodging = project_itinerary_costs(plan)
    tags = {place.place_id: planning_place_tags(place) for place in source.candidate_places}
    scheduled = []
    for day, expected_day in zip(plan.days, source.time_constraints.days):
        ids = [a.place_id for a in day.activities if a.kind == "meal"]
        visits = [a.place_id for a in day.activities if a.kind == "visit"]
        preferences = [planning_interest(pref, source.interest_types) for pref in expected_day.preferences]
        matches = [[matches_interest(tags.get(place_id, ()), pref) for pref in preferences] for place_id in visits]
        scheduled.append(dict(day=day.day, meals=sum(a.kind in {"meal", "hotel_breakfast"} for a in day.activities),
                              repeated_restaurants={key: count for key, count in Counter(ids).items() if count > 1},
                              visits=len(visits), preferred_visits=sum(any(row) for row in matches),
                              preference_groups_met=sum(any(row[i] for row in matches) for i in range(len(preferences))),
                              preference_groups_available=len(preferences)))
    return dict(expected_meals=sum(len(day.meal_windows) for day in source.time_constraints.days), scheduled=scheduled,
                costs=lodging, total=total.model_dump() if total else None,
                expected=(total.min + total.max)/2 if total else None,
                utilization=(total.min + total.max)/(2*source.budget.amount) if total and source.budget.amount else None,
                travel_minutes=plan.summary.total_travel_minutes, status=plan.diagnostics.native_solver_status)


def scarcity_inputs(baseline):
    root = Path("agent_results/food_catalog_enrichment_20261223")
    audit = json.loads((root / "audit.json").read_text(encoding="utf-8"))
    with gzip.open(root / "after.json.gz", "rt", encoding="utf-8") as stream:
        catalog = json.load(stream)["rows"]
    metadata = load_metadata(Path("backend/app/data/agent_c_price_normalized_2026-12-11-v1.csv"), "2026-12-11-v1")
    for area in ("ninh_binh", "sa_pa"):
        scenario = baseline.model_dump(mode="json")
        day = scenario["time_constraints"]["days"][0]
        day.update(date=None, start_location_id=None, end_location_id=None, preferences=[])
        scenario["time_constraints"].update(days=[day], required_interests=[])
        scenario["budget"].update(amount=3_000_000, includes=["food"], excludes=[])
        scenario.update(hotel_candidates=[], hotel_nights=0, must_visit_place_ids=[], avoid_place_ids=[],
                        price_snapshots={}, candidate_places=[], interest_types={})
        coordinates = {}
        for key, row in catalog.items():
            roles = audit["rows"][key]["adapter"]
            if row["area_id"] != area or not roles:
                continue
            record = CatalogPrice.model_validate({name: row[name] for name in CatalogPrice.model_fields if name in row})
            price = normalize_price(record, metadata.rows.get(key), "meal", Unit.MEAL, party_size=2, children=0)
            snapshot = _price_snapshot(price, 2, None)
            group_cost = snapshot.group_cost()
            if group_cost is None:
                continue
            coordinates[key] = (row["latitude"], row["longitude"])
            scenario["price_snapshots"][key] = snapshot
            scenario["candidate_places"].append(dict(
                place_id=key, types=row["types"], primary_taxonomy=row["primary_taxonomy"],
                taxonomy_tags=row["taxonomy_tags"], activity_role="meal", budget_category="food", score_places=80,
                meal_scores={role: 80 for role in roles if role in {"breakfast", "lunch", "dinner"}},
                visit_duration_typical=row["visit_duration"]["typical_minutes"],
                estimated_total_cost={**group_cost.model_dump(), "currency": "VND"},
                price_status=price.price_status if group_cost.max == 0 else "ESTIMATED", price_confidence_score=price.confidence,
                latitude=row["latitude"], longitude=row["longitude"], cluster_id=None, opening_hours=row["opening_hours"],
            ))
        routing = HaversineRoutingMatrix(mode="motorbike").build(coordinates)
        scenario["travel_time_matrix"] = with_open_endpoints(routing.time, VIRTUAL_IDS)
        scenario["travel_distance_matrix"] = with_open_endpoints(routing.distance, VIRTUAL_IDS)
        scenario["solver_config"].update(time_limit_seconds=3, num_workers=1)
        yield area, PlanningInput.model_validate(scenario), next(run for run in audit["runs"] if run["area_id"] == area)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("agent_results/meal_budget_replay"))
    folder = parser.parse_args().output
    folder.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, conversation, run, input_seq, itinerary_seq, validator_seq, timing_seq in (
        ("before_catalog", 39, 2, 500, 523, 616, 502),
        ("after_catalog", 40, 1, 493, 516, 641, 495),
    ):
        trace = Path(f"ai/logs/conversations/conversation{conversation:03d}/runs/run{run:03d}")
        baseline_raw = read_event(trace, input_seq)
        artifact = read_event(trace, itinerary_seq)
        historical_validation = read_event(trace, validator_seq)
        baseline = PlanningInput.model_validate(baseline_raw)
        recorded = Itinerary.model_validate(artifact.get("output", artifact))
        snapshot = json.dumps(baseline_raw, ensure_ascii=False, sort_keys=True).encode("utf-8")
        (folder / f"{name}_input.json").write_bytes(snapshot)
        before = measure(recorded, baseline)
        historical_output = historical_validation.get("output", historical_validation.get("validated_output", historical_validation))
        before["validator"] = historical_output.get("suggested_action")
        before["stats"] = read_event(trace, timing_seq)
        after = baseline.model_copy(deep=True)
        _, after.optimization = chat_optimization(after.budget)
        started = time.monotonic()
        result = CPSATPlanningEngine().solve(after)
        validation = ItineraryValidator().check(result.itinerary, after, metrics=result.metrics).validation
        results[name] = dict(trace=str(trace), input_sequence=input_seq, itinerary_sequence=itinerary_seq,
                             validation_sequence=validator_seq, sha256=sha256(snapshot).hexdigest(),
                             config=after.solver_config.model_dump(), before=before,
                             after=measure(result.itinerary, after) | dict(
                                 seconds=time.monotonic()-started, stats={k: result.statistics[k] for k in
                                     ("model_validation", "meal_search_status", "budget_search_status", "wall_time_seconds")},
                                 violations=[item.model_dump(mode="json") for item in validation.violations],
                                 warnings=[item.model_dump(mode="json") for item in validation.warnings if item.rule == "meal_coverage"],
                                 validator=validation.suggested_action,
                                 objective_expected_vnd=result.metrics.get("expected_cost") if result.metrics else None,
                                 days=result.metrics["days"] if result.metrics else [],
                                 objective=result.metrics["objective_components"] if result.metrics else {}))
        (folder / f"{name}_itinerary.json").write_text(result.itinerary.model_dump_json(indent=2), encoding="utf-8")
        (folder / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    for area, baseline, previous in scarcity_inputs(baseline):
        _, baseline.optimization = chat_optimization(baseline.budget)
        (folder / f"{area}_input.json").write_text(baseline.model_dump_json(indent=2), encoding="utf-8")
        result = CPSATPlanningEngine().solve(baseline)
        validation = ItineraryValidator().check(result.itinerary, baseline, metrics=result.metrics).validation
        results[area] = dict(source="food_catalog_enrichment_20261223", eligible=previous["eligible"],
                             previous_validator=previous["validator"]["suggested_action"],
                             after=measure(result.itinerary, baseline) | dict(
                                 missing=[(item.day, item.actual, item.expected) for item in validation.warnings
                                          if item.rule == "meal_coverage"], validator=validation.suggested_action,
                                 seconds=result.statistics["total_time_seconds"]))
    (folder / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
