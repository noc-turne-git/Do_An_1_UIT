"""Allow zero estimated charges without marking them verified."""
from alembic import op

revision = "20261218_estimated_free_cost"
down_revision = "20261218_estimated_price_bounds"
branch_labels = None
depends_on = None


def _price_rule(estimated_free):
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.valid_price(lo bigint, hi bigint, status public.price_status)
        RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = '' AS $$
            SELECT CASE
                WHEN status IS NULL THEN false
                WHEN status = 'UNKNOWN' THEN lo IS NULL AND hi IS NULL
                WHEN lo IS NULL OR hi IS NULL THEN false
                WHEN status = 'VERIFIED_FREE' THEN lo = 0 AND hi = 0
                WHEN status::text = 'ESTIMATED_FREE' THEN {estimated_free}
                ELSE lo >= 0 AND hi > 0 AND hi >= lo
            END
        $$
    """)


def upgrade():
    op.execute("ALTER TYPE public.price_status ADD VALUE IF NOT EXISTS 'ESTIMATED_FREE'")
    _price_rule("lo = 0 AND hi = 0")


def downgrade():
    op.execute("""
        LOCK TABLE public.places, public.request_place_candidates, public.itineraries,
            public.itinerary_days, public.itinerary_activities IN SHARE MODE
    """)
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.places WHERE price->>'price_status' = 'ESTIMATED_FREE')
               OR EXISTS (SELECT 1 FROM public.request_place_candidates WHERE price_status::text = 'ESTIMATED_FREE')
               OR EXISTS (SELECT 1 FROM public.itineraries WHERE price_status::text = 'ESTIMATED_FREE')
               OR EXISTS (SELECT 1 FROM public.itinerary_days WHERE price_status::text = 'ESTIMATED_FREE')
               OR EXISTS (SELECT 1 FROM public.itinerary_activities WHERE price_status::text = 'ESTIMATED_FREE') THEN
                RAISE EXCEPTION 'Cannot remove estimated-free support while estimated-free prices exist';
            END IF;
        END $$
    """)
    # PostgreSQL cannot remove a single enum label. The restored CHECK rejects it.
    _price_rule("false")
