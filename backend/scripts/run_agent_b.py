"""Run live place recommendation from a TripRequest JSON file."""

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description="Run Agent B with the PostgreSQL place catalog and the configured LLM.")
    parser.add_argument("trip_request", type=Path, help="Path to a TripRequest JSON file")
    parser.add_argument("--db-only", action="store_true", help="Print catalog addresses without calling the LLM")
    args = parser.parse_args()

    # Support running from a checkout where the backend is not installed.
    backend_root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(backend_root), str(backend_root.parent)]

    from ai.interface import recommend_places
    from app.core.config import Settings
    from app.db.session import Database
    from app.repositories.place_catalog import PlaceCatalog
    from shared.contracts import PlaceCandidates, TripRequest
    from shared.errors import ApplicationError

    request = TripRequest.model_validate_json(args.trip_request.read_text(encoding="utf-8"))
    settings = Settings(place_recommendation_enabled=not args.db_only, places_response_cache=False)
    db = Database(settings)
    if db.engine is None:
        parser.exit(1, "DATABASE_URL is required to read the place catalog.\n")
    catalog = PlaceCatalog(db.engine)
    try:
        if args.db_only:
            city, trip_timezone = request.destination.city, request.trip.timezone
            if not city or not trip_timezone:
                parser.error("--db-only requires destination.city and trip.timezone in the input")
            places = asyncio.run(catalog.list_places(city, trip_timezone))
            print(json.dumps({
                "city": city,
                "count": len(places),
                "places": [
                    {"place_id": place.place_id, "name": place.name,
                     "location": place.location.model_dump(mode="json")}
                    for place in sorted(places, key=lambda place: place.place_id)
                ],
            }, indent=2, ensure_ascii=True))
            return
        result = asyncio.run(
            recommend_places(settings, request, place_catalog=catalog)
        )
        output = PlaceCandidates(places=result, recommendation=result.report)
        payload = output.model_dump_json(indent=2)
        results_dir = backend_root.parent / "agent_results" / "agent_b"
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        output_path = results_dir / f"{timestamp}-{uuid4().hex[:8]}.json"
        try:
            results_dir.mkdir(parents=True, exist_ok=True)
            with output_path.open("x", encoding="utf-8") as output_file:
                output_file.write(payload + "\n")
        except OSError as exc:
            parser.exit(1, f"Could not save Agent B result: {exc}\n")
        print(payload)
        print(f"Saved Agent B result to {output_path}", file=sys.stderr)
    except ApplicationError as exc:
        hint = ""
        if exc.code == "place_llm_provider_unavailable":
            endpoint = urlsplit(settings.openai_base_url or "https://api.openai.com")
            host = endpoint.hostname or "configured host"
            if endpoint.port:
                host = f"{host}:{endpoint.port}"
            hint = f"\nCheck the LLM service at {host}, or use --db-only to inspect the catalog."
        parser.exit(1, f"{exc.code}: {exc}{hint}\n")
    finally:
        db.engine.dispose()


if __name__ == "__main__":
    main()
