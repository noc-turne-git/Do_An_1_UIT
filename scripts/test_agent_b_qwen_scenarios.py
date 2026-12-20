"""Run the unchanged Agent B against the complete local Qwen catalog.

These are structured-input integration scenarios, not chat interpretation tests.
No Google provider or LLM output is substituted. Catalog observations only record
the SQL/parameters/results and return the original values unchanged.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

from sqlalchemy import text

from ai.agents.destination.catalog import AREA_CITIES
from ai.agents.recommendation.agent import GoogleRecommendationAgent
from ai.logging import configure_ai_logging, diagnostic_scope, log_execution, runtime_trace
from ai.planning.constraint_planner import DeterministicConstraintPlanner, PlannerDefaults
from app.repositories.budget_catalog import BudgetCatalog
from shared.contracts import DestinationResult, TripRequest
from scripts.agent_b_qwen_local import MODEL, OUTPUT, target_engine, trial_settings, verify


class ObservedCatalog(BudgetCatalog):
    def __init__(self, engine):
        super().__init__(engine)
        self.observations = []

    async def _query(self, statement, **params):
        rows = await super()._query(statement, **params)
        self.observations.append({"statement": str(statement), "parameters": params,
                                  "rows": [dict(row) for row in rows]})
        return rows


def scenario_request(city, *, cafe=False, lodging=False, must_visit=(), avoid=()):
    # Reuse the public contract example only as an input template. Provider
    # results, candidates, scores and vectors all come from the real local stack.
    data = json.loads((ROOT / "shared/samples/trip_request.json").read_text(encoding="utf-8"))
    data["destination"].update(city=city, province=None, country="Việt Nam", must_visit=list(must_visit),
                               avoid_places=list(avoid), selection_provenance={"source": "user", "evidence": city})
    data["trip"].update(start_date="2027-01-10", end_date="2027-01-12" if lodging else "2027-01-10",
                        duration_days=3 if lodging else 1, lodging_required=lodging,
                        lodging_nights=2 if lodging else 0,
                        lodging_preferences="Khách sạn ở trung tâm, thuận tiện đi lại" if lodging else None)
    data["daily_preferences"] = []
    terms = [("món ăn địa phương", ["local_food"], []),
             ("phong cảnh thiên nhiên", ["nature_scenery"], [])]
    if cafe:
        terms = [("quán cà phê", [], ["cafe"])]
    data["preferences"].update(interests=[term[0] for term in terms], pace="relaxed", transport_modes=["car"],
        taxonomy_interests=[{"text": label, "taxonomy_ids": taxonomies, "service_tags": services,
                             "query": label, "origin": "explicit", "is_hard": False}
                            for label, taxonomies, services in terms])
    data["additional_constraints"] = []
    data["meta"] = {"raw_prompt": f"Structured Agent B Qwen integration scenario: {city}",
                    "field_sources": {"preferences.interests": "user", "preferences.pace": "user",
                                      "preferences.transport_modes": "user", "trip.timezone": "user"},
                    "field_confidences": {}}
    request = TripRequest.model_validate(data)
    destination = DestinationResult.model_validate({"schema_version": "1.0", "request_type": "EXPLICIT",
        "selected_region": {"city": city, "province": None, "country": "Việt Nam"},
        "selection_status": "selected", "selection_reason": "Explicit structured test destination",
        "candidate_regions": [], "missing_fields": []})
    constraints = DeterministicConstraintPlanner().plan(request, PlannerDefaults(
        activity_start="08:00", activity_end="20:00", min_activities=0, target_activities=3,
        max_activities=5, rest_minutes=30))
    return request, destination, constraints


async def run(output, selected_areas=None):
    engine = target_engine()
    output.mkdir(parents=True, exist_ok=False)
    configure_ai_logging(output / "traces")
    settings = trial_settings()
    report = {"status": "running", "model": MODEL, "source_database_writes": 0,
              "catalog_verification": verify(engine), "scenarios": [],
              "scope": "Agent B structured-input integration; not full chat or LLM feature verification"}

    def save():
        (output / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    async def execute(name, area, **options):
        city = AREA_CITIES[area]
        request, destination, constraints = scenario_request(city, **options)
        catalog = ObservedCatalog(engine)
        agent = GoogleRecommendationAgent(settings, catalog=catalog)
        run_id = "agent-b-qwen-" + str(uuid4())
        payload = {"name": name, "area_id": area, "run_id": run_id,
                   "request": request.model_dump(mode="json"),
                   "destination": destination.model_dump(mode="json"),
                   "constraints": constraints.model_dump(mode="json")}
        started = perf_counter()
        try:
            with runtime_trace(enabled=True), diagnostic_scope(run_id=run_id, scenario=name):
                log_execution(step="places", event_type="scenario.started", input=payload)
                result = await agent.find_initial(request, destination, constraints,
                                                  max_candidates=60, exclude_place_ids=[])
                log_execution(step="places", event_type="scenario.completed", output=result)
            raw_result = result.model_dump(mode="json")
            payload.update(result=raw_result, sql=catalog.observations, latency_seconds=perf_counter() - started)
            (output / f"{name}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            warnings = result.report.warnings if result.report else []
            forbidden = [warning for warning in warnings if warning in {"embedding_missing", "embedding_fallback"}]
            semantic = [entry for entry in catalog.observations if "query_embedding" in entry["parameters"]]
            if forbidden or not semantic:
                raise RuntimeError(f"Qwen semantic retrieval did not run: {forbidden}")
            if any(MODEL not in entry["parameters"].get("embedding_models", []) for entry in semantic):
                raise RuntimeError("Semantic SQL used a different embedding model")
            if not result.places:
                raise RuntimeError("Agent B returned no candidates")
            ids = [place.place_id for place in result.places]
            if len(ids) != len(set(ids)):
                raise RuntimeError("Duplicate candidate IDs")
            if not set(options.get("must_visit", ())) <= set(ids) or set(options.get("avoid", ())) & set(ids):
                raise RuntimeError("Must-visit/avoid scenario failed")
            if options.get("lodging") and not any(place.category == "hotel" for place in result.places):
                raise RuntimeError("Lodging scenario returned no hotel candidates")
            entry = {"name": name, "area_id": area, "status": "passed", "run_id": run_id,
                     "candidates": len(ids), "semantic_queries": len(semantic), "warnings": warnings,
                     "latency_seconds": payload["latency_seconds"], "evidence": f"{name}.json"}
            report["scenarios"].append(entry)
            save()
            print(f"PASS {name}: {len(ids)} candidates; {len(semantic)} semantic queries", flush=True)
            return result
        except Exception as exc:
            payload.update(error={"type": type(exc).__name__, "message": str(exc)}, sql=catalog.observations)
            (output / f"{name}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            raise

    save()
    try:
        basics = {}
        for area in selected_areas or sorted(AREA_CITIES):
            basics[area] = await execute(f"{area}-basic", area)
        if not selected_areas:
            await execute("da_lat-cafe", "da_lat", cafe=True)
            basic = basics["da_lat"]
            activities = [place for place in basic.places if place.category != "hotel"]
            if len(activities) < 2:
                raise RuntimeError("Must/avoid test requires two real eligible activities")
            await execute("da_lat-must-avoid", "da_lat", must_visit=[activities[0].place_id], avoid=[activities[1].place_id])
            with engine.connect() as connection:
                areas = connection.execute(text("SELECT DISTINCT area_id FROM public.places WHERE category='hotel' ORDER BY area_id")).scalars().all()
            for area in areas:
                await execute(f"{area}-lodging", area, lodging=True)
        report.update(status="passed", finished_at=datetime.now(timezone.utc).isoformat())
        save()
    except Exception as exc:
        report.update(status="failed", error={"type": type(exc).__name__, "message": str(exc)})
        save()
        raise
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--areas", nargs="+", choices=sorted(AREA_CITIES))
    args = parser.parse_args()
    asyncio.run(run(args.output, args.areas))


if __name__ == "__main__":
    main()
