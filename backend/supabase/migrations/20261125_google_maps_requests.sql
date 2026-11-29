CREATE TABLE IF NOT EXISTS google_maps_requests (reserved_at timestamptz NOT NULL);
CREATE INDEX IF NOT EXISTS google_maps_requests_reserved_at_idx ON google_maps_requests (reserved_at);
ALTER TABLE google_maps_requests ENABLE ROW LEVEL SECURITY;
CREATE TABLE IF NOT EXISTS google_maps_trip_usage (
    trip_id uuid PRIMARY KEY, used integer NOT NULL, request_limit integer NOT NULL
);
ALTER TABLE google_maps_trip_usage ENABLE ROW LEVEL SECURITY;
