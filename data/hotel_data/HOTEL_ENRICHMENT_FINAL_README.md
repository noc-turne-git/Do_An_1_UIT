# Hotel catalog — final enrichment (17/12/2026, VN)

- 67 rows, 14 areas, 32 columns matching supplied public.places extract; 24 BUDGET / 29 MID_RANGE / 14 PREMIUM.
- 67 ratings/counts from OTA snapshots, scale /5 (not Google ratings); 67 published 24-hour reception schedules encoded 00:00–00:00 as the repo's Google Places parser expects.
- OPERATIONAL means publicly listed lodging with service information; not onsite verification or live room availability. last_verified_at is date-level source-check marker (midnight local time), not measured verification hour.
- 65 accessibility notes. Lotus Phu Quoc Hotel and Gaia Hotel PhuQuoc lack sufficiently reliable accessibility information; other notes may be limited and require confirmation with property.
- 65 fixed check-in/out pairs; two A25 properties advertise flexible 24-hour service, planner retains 14:00/12:00 assumptions. A25 Bui Thi Xuan 12:00/12:00 from third party; confirm with property.
- 25 published breakfast service windows. A free-breakfast listing does not prove sampled room price includes breakfast; planner's false is conservative assumption.
- Ocean Star Da Nang Bay Hotel at 10–12 Ton That Dam: current website and OTA display this name; previously Vy Thuyen/Alcove. Retained place_id, replaced price estimate with official 500,000–600,000 VND published double-room range, rating 3.9/5 (7.8/10), 1,154 reviews from Booking snapshot. Same address; retained coordinates; still BUDGET.
- google_place_id NULL: no verified Google identifier; google_maps_url is search link.
- reservation_required NULL: mandatory-booking policy unverified. photos []: no sourced image metadata. visit_duration NULL: lodging does not have sightseeing duration; repo hotel service default 15 minutes documented in price.hotel_budget, an assumption.
- embedding, embedding_model, embedding_hash, embedded_at NULL: actual vector backfill requires project DB/provider. No mock vectors.
- All prices estimates, may exclude tax or breakfast, not date-specific quotes.

## Files
- hotels_places_final_enriched.csv — full 32-column DB-aligned CSV.
- import_hotels_final_enriched.sql — original export kept for reference. Its conflict handler updates existing rows and can invalidate their embeddings.
- hotel_details_final_enriched.csv — hotel-specific data, including breakfast and planning.
- hotel_field_evidence.csv, hotel_rating_evidence_enriched.csv — per-field and ratings sources.
- hotel_enrichment_audit.csv — populated/missing counts (photos [] is syntactically populated; no images).
- planning_hotels_final_enriched.json — 67 standalone PlanningHotel records.

## Import
From the repo root, use `scripts/import_hotels.py` with the Python project environment.
Set `DATABASE_URL` to the intended PostgreSQL database for dry-run and apply.

```powershell
python scripts/import_hotels.py
python scripts/import_hotels.py --dry-run
python scripts/import_hotels.py --apply
```

The first command validates the bundle offline. Dry-run executes the import and checks
`PlanningHotel` readback before rolling back. Apply performs the same checks in the
transaction it commits. Matching `place_id` records are preserved. A differing record
with the same ID, or a matching hotel name or address in the same area under another ID,
stops the whole transaction. Embeddings are outside this import.

`PlaceCatalog.fetch_hotel_candidates(city, excluded=...)` reads the catalog estimates
for `PlanningInput.hotel_candidates`. The caller supplies trip nights and time/distance
matrices that contain the hotel IDs. The engine prices one room for the selected number
of nights. Reference occupancy is an assumption, and the bundle has neither verified
maximum room occupancy nor room inventory. Published breakfast service is stored
separately from whether the reference room rate includes breakfast.

## Validation
The validator checks matching identities across the catalog, details, rating evidence
and standalone JSON, plus price basis, reception hours, check-in/out, breakfast and the
DB-to-`PlanningHotel` mapping.
