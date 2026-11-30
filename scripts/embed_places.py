"""Backfill place embeddings in bounded batches."""
import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys

from sqlalchemy import text


READ_BATCH = text("""
    SELECT place_id, name, types, primary_taxonomy, taxonomy_tags, address, description,
           CAST(xmin AS text) AS row_version
    FROM public.places
    WHERE (:force OR embedding IS NULL) AND (CAST(:after AS text) IS NULL OR place_id > :after)
    ORDER BY place_id LIMIT :batch_size
""")
UPDATE_BATCH = text("""
    UPDATE public.places
    SET embedding = CAST(:embedding AS real[]), embedding_model = :model,
        embedding_hash = :embedding_hash, embedded_at = now()
    WHERE place_id = :place_id AND (:force OR embedding IS NULL) AND CAST(xmin AS text) = :row_version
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


async def backfill(engine, settings, batch_size, *, force=False):
    from ai.agents.recommendation.embeddings import embed_texts, embedding_client

    after = None
    updated = 0
    async with embedding_client(settings) as client:
        while True:
            with engine.connect() as connection:
                rows = connection.execute(READ_BATCH, {
                    "after": after, "batch_size": batch_size, "force": force,
                }).mappings().all()
            if not rows:
                return updated
            texts = [place_text(row) for row in rows]
            vectors = await embed_texts(client, settings, texts)
            updates = [
                dict(place_id=row["place_id"], row_version=row["row_version"], embedding=vector, force=force,
                     model=settings.place_embedding_model,
                     embedding_hash=sha256(content.encode("utf-8")).hexdigest())
                for row, content, vector in zip(rows, texts, vectors)
            ]
            with engine.begin() as connection:
                updated += connection.execute(UPDATE_BATCH, updates).rowcount
            after = rows[-1]["place_id"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--force", action="store_true", help="Regenerate existing embeddings too")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 256:
        parser.error("--batch-size must be between 1 and 256")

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
        updated = asyncio.run(backfill(db.engine, settings, args.batch_size, force=args.force))
    except ApplicationError as exc:
        parser.exit(1, f"{exc.code}: {exc}\n")
    finally:
        db.dispose()
    print(f"Updated {updated} place embeddings.")


if __name__ == "__main__":
    main()
