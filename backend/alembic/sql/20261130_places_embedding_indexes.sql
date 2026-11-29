BEGIN;
SET LOCAL search_path = public, extensions;

CREATE INDEX IF NOT EXISTS places_embedding_cosine_idx
    ON public.places USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS places_taxonomy_tags_idx
    ON public.places USING gin (taxonomy_tags);

COMMIT;
