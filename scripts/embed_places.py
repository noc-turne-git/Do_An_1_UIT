"""Backfill place embeddings in bounded batches."""
import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError


READ_BATCH = text("""
    SELECT place_id, name, types, primary_taxonomy, taxonomy_tags, address, description,
           CAST(xmin AS text) AS row_version
    FROM public.places
    WHERE (:force OR embedding IS NULL) AND (CAST(:after AS text) IS NULL OR place_id > :after)
      AND (NOT :hotels_only OR (category = 'hotel' AND place_id = ANY(CAST(:hotel_ids AS text[]))))
    ORDER BY place_id LIMIT :batch_size
""")
UPDATE_BATCH = text("""
    UPDATE public.places
    SET embedding = CAST(:embedding AS real[]), embedding_model = :model,
        embedding_hash = :embedding_hash, embedded_at = now()
    WHERE place_id = :place_id AND (:force OR embedding IS NULL) AND CAST(xmin AS text) = :row_version
      AND (NOT :hotels_only OR (category = 'hotel' AND place_id = ANY(CAST(:hotel_ids AS text[]))))
""")


def place_text(row):
    fields = {
        "name": row["name"],
        "types": row["types"],
        "primary_taxonomy": row["primary_taxonomy"],
        "taxonomy_tags": row["taxonomy_tags"],
        "address": row["address"],
        "description": row["description"],
    }
    return json.dumps(fields, ensure_ascii=False)


async def backfill(engine, settings, batch_size, *, force=False, hotel_ids=None):
    from ai.agents.recommendation.embeddings import embed_texts, embedding_client

    if hotel_ids is not None and (force or len(set(hotel_ids)) != 67):
        raise ValueError("Hotel backfill requires the 67 unique bundle IDs and cannot force updates")
    scope = {"hotels_only": hotel_ids is not None, "hotel_ids": sorted(hotel_ids or [])}
    after = None
    updated = 0
    async with embedding_client(settings) as client:
        while True:
            with engine.connect() as connection:
                rows = connection.execute(READ_BATCH, {
                    **scope, "after": after, "batch_size": batch_size, "force": force,
                }).mappings().all()
            if not rows:
                return updated
            texts = [place_text(row) for row in rows]
            vectors = await embed_texts(client, settings, texts)
            updates = [
                dict(**scope, place_id=row["place_id"], row_version=row["row_version"], embedding=vector, force=force,
                     model=settings.place_embedding_model,
                     embedding_hash=sha256(content.encode("utf-8")).hexdigest())
                for row, content, vector in zip(rows, texts, vectors)
            ]
            with engine.begin() as connection:
                updated += connection.execute(UPDATE_BATCH, updates).rowcount
            after = rows[-1]["place_id"]


def hotel_embedding_snapshot(engine, settings, hotel_ids):
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT place_id, name, types, primary_taxonomy, taxonomy_tags, address, description,
                   embedding::text AS vector_text, embedding_model, embedding_hash, embedded_at
            FROM public.places WHERE category = 'hotel' AND place_id = ANY(CAST(:ids AS text[]))
        """), {"ids": hotel_ids}).mappings()
        verified = sum(
            row["vector_text"] is not None
            and len(row["vector_text"].strip("[]").split(",")) == settings.place_embedding_dimensions
            and row["embedding_model"] == settings.place_embedding_model
            and row["embedding_hash"] == sha256(place_text(row).encode("utf-8")).hexdigest()
            and row["embedded_at"] is not None
            for row in rows
        )
        other_rows = connection.execute(text("""
            SELECT place_id, embedding::text, embedding_model, embedding_hash, embedded_at::text
            FROM public.places WHERE NOT (place_id = ANY(CAST(:ids AS text[]))) ORDER BY place_id
        """), {"ids": hotel_ids})
        digest = sha256()
        count = 0
        for row in other_rows:
            digest.update(json.dumps(tuple(row), ensure_ascii=False).encode("utf-8"))
            count += 1
    return verified, f"{count} rows, sha256={digest.hexdigest()}"


async def verify_hotel_search(engine, settings, places, *, top_k=3):
    """Compare search by hotel name and documented description in two bundle areas."""
    from ai.agents.recommendation.embeddings import embed_texts, embedding_client

    with engine.connect() as connection:
        schema = connection.execute(text("""
            SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
            WHERE e.extname = 'vector'
        """)).scalar_one()
    if schema not in {"public", "extensions"}:
        raise ValueError("Unsupported pgvector schema")
    samples = {}
    for row in places.values():
        if row["description"]:
            samples.setdefault(row["area_id"], row)
    cases = [(row, field) for _, row in sorted(samples.items())[:2] for field in ("name", "description")]
    if len(cases) != 4:
        raise ValueError("Semantic verification requires descriptions in two areas")
    async with embedding_client(settings) as client:
        vectors = await embed_texts(client, settings, [row[field] for row, field in cases])
    statement = text(f"""
        SELECT place_id, embedding OPERATOR({schema}.<=>) CAST(:vector AS {schema}.vector) AS cosine_distance
        FROM public.places
        WHERE category = 'hotel' AND primary_taxonomy = 'hotel' AND area_id = :area
          AND embedding_model = :model AND embedding IS NOT NULL
        ORDER BY cosine_distance, place_id LIMIT :top_k
    """)
    with engine.connect() as connection:
        for (expected, field), vector in zip(cases, vectors, strict=True):
            found = connection.execute(statement, {
                "area": expected["area_id"], "model": settings.place_embedding_model,
                "top_k": top_k, "vector": str(vector),
            }).all()
            print(f"{expected['area_id']} {field} for {expected['place_id']}: {found}")
            if expected["place_id"] not in {key for key, _ in found}:
                raise ValueError(f"{expected['place_id']} absent from top {top_k} for {field}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=int, default=64)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--force", action="store_true", help="Regenerate existing embeddings too")
    scope.add_argument("--hotels", action="store_true", help="Backfill only the 67 IDs in the validated hotel bundle")
    scope.add_argument("--verify-hotels", action="store_true", help="Verify hotel vector metadata without writing")
    parser.add_argument("--verify-hotel-search", action="store_true", help="Also verify two areas with name and description queries")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 256:
        parser.error("--batch-size must be between 1 and 256")
    if args.verify_hotel_search and not (args.hotels or args.verify_hotels):
        parser.error("--verify-hotel-search requires --hotels or --verify-hotels")

    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root / "backend"), str(root)]
    from app.core.config import Settings
    from app.db.session import Database
    from shared.errors import ApplicationError

    settings = Settings(place_recommendation_enabled=False)
    db = Database(settings)
    if db.engine is None:
        parser.error("DATABASE_URL is required")
    try:
        if args.hotels or args.verify_hotels:
            from scripts.import_hotels import validate_dataset

            places = validate_dataset().places
            hotel_ids = sorted(places)
            before = hotel_embedding_snapshot(db.engine, settings, hotel_ids)
            if args.verify_hotels:
                print(f"Verified {before[0]}/67 hotel embeddings. Other rows: {before[1]}")
                if before[0] != 67:
                    parser.exit(1)
                if args.verify_hotel_search:
                    asyncio.run(verify_hotel_search(db.engine, settings, places))
                return
            updated = asyncio.run(backfill(db.engine, settings, args.batch_size, hotel_ids=hotel_ids))
            after = hotel_embedding_snapshot(db.engine, settings, hotel_ids)
            if after != (67, before[1]):
                parser.exit(1, f"Verified {after[0]}/67 hotels. Other-row fingerprint unchanged: {before[1] == after[1]}\n")
            print(f"Verified 67/67 hotel embeddings. Other rows: {after[1]}")
            if args.verify_hotel_search:
                asyncio.run(verify_hotel_search(db.engine, settings, places))
        else:
            updated = asyncio.run(backfill(db.engine, settings, args.batch_size, force=args.force))
    except ApplicationError as exc:
        parser.exit(1, f"{exc.code}: {exc}\n")
    except SQLAlchemyError:
        parser.exit(1, "Could not connect to or query the configured PostgreSQL catalog.\n")
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    finally:
        db.dispose()
    print(f"Updated {updated} place embeddings.")


if __name__ == "__main__":
    main()
