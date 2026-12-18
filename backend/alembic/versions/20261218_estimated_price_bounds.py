"""Allow estimated price ranges with a zero lower bound."""

from alembic import op

revision = "20261218_estimated_price_bounds"
down_revision = "20261217_merge_workflow_heads"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE OR REPLACE FUNCTION public.valid_price(lo bigint, hi bigint, status public.price_status)
        RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = '' AS $$
            SELECT CASE
                WHEN status IS NULL THEN false
                WHEN status = 'UNKNOWN' THEN lo IS NULL AND hi IS NULL
                WHEN lo IS NULL OR hi IS NULL THEN false
                WHEN status = 'VERIFIED_FREE' THEN lo = 0 AND hi = 0
                ELSE lo >= 0 AND hi > 0 AND hi >= lo
            END
        $$
    """)


def downgrade():
    op.execute("""
        LOCK TABLE public.places, public.request_place_candidates, public.itineraries,
            public.itinerary_days, public.itinerary_activities IN SHARE MODE
    """)
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.places
                       WHERE price->>'price_status' = 'ESTIMATED' AND (price->>'min')::bigint = 0)
               OR EXISTS (SELECT 1 FROM public.request_place_candidates
                          WHERE price_status = 'ESTIMATED' AND price_min = 0)
               OR EXISTS (SELECT 1 FROM public.itineraries
                          WHERE price_status = 'ESTIMATED' AND total_cost_min = 0)
               OR EXISTS (SELECT 1 FROM public.itinerary_days
                          WHERE price_status = 'ESTIMATED' AND day_cost_min = 0)
               OR EXISTS (SELECT 1 FROM public.itinerary_activities
                          WHERE price_status = 'ESTIMATED' AND cost_min = 0) THEN
                RAISE EXCEPTION 'Cannot restore the old price rule while zero-based estimates exist';
            END IF;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.valid_price(lo bigint, hi bigint, status public.price_status)
        RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = '' AS $$
            SELECT CASE
                WHEN status IS NULL THEN false
                WHEN status = 'UNKNOWN' THEN lo IS NULL AND hi IS NULL
                WHEN lo IS NULL OR hi IS NULL THEN false
                WHEN status = 'VERIFIED_FREE' THEN lo = 0 AND hi = 0
                ELSE lo > 0 AND hi >= lo
            END
        $$
    """)
