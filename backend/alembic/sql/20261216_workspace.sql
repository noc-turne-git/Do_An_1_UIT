ALTER TABLE public.trips
    ADD COLUMN destination text,
    ADD COLUMN start_date date,
    ADD COLUMN end_date date,
    ADD COLUMN budget bigint CHECK (budget >= 0),
    ADD COLUMN currency text NOT NULL DEFAULT 'VND' CHECK (currency ~ '^[A-Z]{3}$'),
    ADD COLUMN travelers text[] NOT NULL DEFAULT '{}',
    ADD COLUMN cover_url text,
    ADD COLUMN archived_at timestamptz,
    ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN workspace jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(workspace) = 'object'),
    ADD COLUMN workspace_revision integer NOT NULL DEFAULT 0 CHECK (workspace_revision >= 0),
    ADD CONSTRAINT trip_dates_ordered CHECK (end_date >= start_date);
UPDATE public.trips SET updated_at = created_at;
CREATE TRIGGER trips_updated BEFORE UPDATE ON public.trips
    FOR EACH ROW EXECUTE FUNCTION public.touch_updated_at();

ALTER TABLE public.conversations
    DROP CONSTRAINT conversations_trip_id_key,
    ADD COLUMN IF NOT EXISTS title text,
    ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now();
UPDATE public.conversations c SET updated_at = COALESCE(
    (SELECT max(m.created_at) FROM public.messages m WHERE m.conversation_id = c.conversation_id), c.created_at);
CREATE INDEX conversations_trip_idx ON public.conversations(trip_id);
CREATE TRIGGER conversations_updated BEFORE UPDATE ON public.conversations
    FOR EACH ROW EXECUTE FUNCTION public.touch_updated_at();

CREATE TABLE public.saved_places (
    user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    place_id text NOT NULL REFERENCES public.places(place_id) ON DELETE CASCADE,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, place_id)
);
CREATE INDEX saved_places_recent_idx ON public.saved_places(user_id, saved_at);

CREATE TABLE public.trip_links (
    link_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    trip_id uuid NOT NULL REFERENCES public.trips(trip_id) ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE,
    kind text NOT NULL CHECK (kind IN ('view', 'invite')),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at)
);
CREATE INDEX trip_links_trip_idx ON public.trip_links(trip_id);

CREATE TABLE public.trip_members (
    trip_id uuid NOT NULL REFERENCES public.trips(trip_id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    joined_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (trip_id, user_id)
);
CREATE INDEX trip_members_user_idx ON public.trip_members(user_id);

ALTER TABLE public.saved_places ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.trip_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.trip_members ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.saved_places, public.trip_links, public.trip_members FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.saved_places, public.trip_links, public.trip_members TO service_role;
GRANT SELECT ON public.saved_places, public.trip_members TO authenticated;
CREATE POLICY saved_places_read ON public.saved_places FOR SELECT TO authenticated
    USING (user_id = (SELECT auth.uid()));
CREATE POLICY trip_members_read ON public.trip_members FOR SELECT TO authenticated
    USING (user_id = (SELECT auth.uid()) OR public.owns_trip(trip_id));
NOTIFY pgrst, 'reload schema';
