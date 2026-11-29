BEGIN;
SET LOCAL search_path = public, extensions;

CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE public.places
    ADD COLUMN IF NOT EXISTS description text,
    ADD COLUMN IF NOT EXISTS embedding vector(1024),
    ADD COLUMN IF NOT EXISTS embedding_model text,
    ADD COLUMN IF NOT EXISTS embedding_hash text,
    ADD COLUMN IF NOT EXISTS embedded_at timestamptz,
    ADD COLUMN IF NOT EXISTS taxonomy_tags text[],
    ADD COLUMN IF NOT EXISTS primary_taxonomy text,
    ADD COLUMN IF NOT EXISTS area_id text;

CREATE INDEX IF NOT EXISTS places_taxonomy_tags_idx ON public.places USING gin (taxonomy_tags);
CREATE INDEX IF NOT EXISTS places_area_id_idx ON public.places USING btree (area_id);

COMMIT;
