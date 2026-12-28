"""Bounded catalog reads using a separate session inside the worker."""
import asyncio
from collections.abc import Mapping
from urllib.parse import urlsplit

from fastapi import Request
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ai.agents.budget.prices import read_published_price
from ai.schemas.place_contracts import (
    CatalogOpeningHours, PlaceAmount, PlaceDetailsData, PlaceDetailsResult, PlaceDetailField, PlacePhoto, PlacePrice,
)
from app.repositories.place_catalog import (
    destination_candidates,
    fetch_place_identities, get_public_place, get_public_places, has_partial_place_name, has_public_place_area,
    lookup_place_identities, lookup_place_identity_batch, search_distances, search_public_places,
)
from ai.schemas.search_tools import SearchHit
from app.models.workspace import validate_photo
from shared.contracts import SpecialHours, Trip, VisitDuration, WeeklyHours
from shared.errors import ApplicationError


def public_url(value):
    if not isinstance(value, str) or len(value) > 1024:
        return None
    try:
        url = urlsplit(value)
        return value if url.scheme in {"https", "http"} and url.hostname and not url.username else None
    except ValueError:
        return None


def photo_url(value):
    if isinstance(value, str) and value.startswith('data:'):
        try:
            return validate_photo(value)
        except ValueError:
            return None
    return public_url(value)


def catalog_price(row, warn):
    raw = row.price
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        warn("INVALID_STORED_PRICE")
        return None
    published, issue = read_published_price(row)
    if published is None and issue != "published_price_missing":
        warn("INVALID_STORED_PRICE")
        return None
    try:
        if published is None:
            return PlacePrice(
                min=raw.get("min"), max=raw.get("max"), currency=raw.get("currency"),
                unit=raw.get("unit"), source_status=raw.get("price_status"),
                source_urls=raw.get("source_urls"), conditions=raw.get("conditions"),
                requires_conditions=raw.get("requires_conditions"), service_scope=raw.get("service_scope"),
                snapshot_as_of=raw.get("snapshot_as_of"), evidence_type=raw.get("evidence_type"),
                confidence=raw.get("confidence"), reason=raw.get("reason"),
            ) if raw else None
        rate = published.default_rate
        budget = raw.get("hotel_budget")
        original = None
        if isinstance(budget, Mapping) and any(budget.get(key) is not None for key in
                                              ("raw_currency", "raw_price_min", "raw_price_max")):
            try:
                original = PlaceAmount(min=budget.get("raw_price_min"), max=budget.get("raw_price_max"),
                                       currency=budget.get("raw_currency"))
                if not original.currency or (original.min is None and original.max is None):
                    raise ValueError("Incomplete original price")
            except (ValidationError, ValueError):
                warn("INVALID_STORED_PRICE")
                original = None
        return PlacePrice(
            min=rate.min_vnd, max=rate.max_vnd, currency=rate.currency, unit=rate.unit,
            source_status=rate.price_status, source_urls=rate.source_urls,
            conditions=rate.conditions if "agent_c_budget" in raw else rate.reason,
            requires_conditions=rate.requires_conditions if "agent_c_budget" in raw else None,
            service_scope=rate.service_scope,
            snapshot_as_of=published.snapshot_as_of if "agent_c_budget" in raw else budget.get("snapshot_as_of"),
            evidence_type=rate.evidence_type, confidence=rate.confidence, reason=rate.reason,
            original_amount=original,
        )
    except ValidationError:
        warn("INVALID_STORED_PRICE")
        return None


class CatalogPlaceReader:
    def __init__(self, bind, *, statement_timeout_ms=2000):
        self.bind = bind
        self.statement_timeout_ms = statement_timeout_ms

    async def _read(self, query, *args, **kwargs):
        return await asyncio.to_thread(self._execute, query, args, kwargs)

    def _execute(self, query, args, kwargs):
        try:
            with Session(self.bind) as session:
                session.execute(text("SELECT set_config('statement_timeout', :timeout, true)"),
                                {"timeout": str(self.statement_timeout_ms)})
                return query(session, *args, **kwargs)
        except SQLAlchemyError as exc:
            if getattr(getattr(exc, "orig", None), "sqlstate", None) == "57014":
                raise TimeoutError("Catalog statement timeout") from exc
            raise ApplicationError("CATALOG_UNAVAILABLE", "Could not read the place catalog",
                                   retryable=True) from exc

    async def find_identities(self, name, *, area_id, limit):
        return await self._read(lookup_place_identities, name, area_id=area_id, limit=limit)

    async def find_identities_batch(self, keys, *, limit):
        return await self._read(lookup_place_identity_batch, keys, limit=limit)

    async def has_partial_name(self, name, *, area_id):
        return await self._read(has_partial_place_name, name, area_id=area_id)

    async def has_area(self, area_id):
        return await self._read(has_public_place_area, area_id)

    async def read_identities(self, place_ids):
        return await self._read(fetch_place_identities, place_ids)

    async def read_destination_candidates(self, area_ids, request, *, preferred_place_ids=()):
        from ai.schemas.destination_showcase import ShowcasePlace

        taxonomies = list({str(t.value if hasattr(t, 'value') else t)
                           for interest in (request.preferences.taxonomy_interests or []) for t in interest.taxonomy_ids})
        def read(session):
            places = []
            for row in destination_candidates(session, area_ids, taxonomies, request.destination.avoid_places, preferred_place_ids):
                photos = row['photos'] if isinstance(row['photos'], list) else [row['photos']]
                photo = next((p for p in photos if isinstance(p, dict) and isinstance(p.get('url'), str)
                              and (public_url(p['url']) or p['url'].startswith(('data:image/png;base64,',
                                  'data:image/jpeg;base64,', 'data:image/webp;base64,')))), None)
                places.append(ShowcasePlace(place_id=row['place_id'], name=row['name'], area_id=row['area_id'],
                    description=(row['description'] or '')[:1600] or None, category=row['primary_taxonomy'],
                    address=row['address'], rating=row['rating'], price=catalog_price_summary(row['price']),
                    photos=[{key: photo[key] for key in ('url', 'attributions') if key in photo}] if photo else []))
            return places
        return await self._read(read)

    async def read_details(self, place_id, fields):
        def read(session):
            row = get_public_place(session, place_id)
            return project_details(row, fields) if row is not None else None

        return await self._read(read)

    async def read_details_batch(self, place_ids, fields):
        def read(session):
            results = {}
            for row in get_public_places(session, place_ids):
                try:
                    results[row.place_id] = project_details(row, fields)
                except ValidationError:
                    results[row.place_id] = PlaceDetailsResult(status="FAILED", error_code="INVALID_STORED_PLACE")
            return results

        return await self._read(read)

    async def search_places(self, **filters):
        def read(session):
            hits = []
            for row, embedded, distance in search_public_places(session, **filters):
                try:
                    hits.append(SearchHit(place=project_details(row, SEARCH_FIELDS).place, embedded=embedded,
                                          distance_km=distance))
                except ValidationError:
                    continue  # An unreadable row is not a result.
            return hits

        return await self._read(read)

    async def search_distances(self, place_ids, embedding, embedding_model):
        return await self._read(search_distances, place_ids, embedding, embedding_model)


SEARCH_FIELDS = [PlaceDetailField.DESCRIPTION, PlaceDetailField.CLASSIFICATION, PlaceDetailField.ADDRESS,
                 PlaceDetailField.RATING, PlaceDetailField.OPENING_HOURS, PlaceDetailField.PRICE, PlaceDetailField.PHOTOS]


def catalog_price_summary(value):
    if not isinstance(value, Mapping):
        return None
    rate = value.get('agent_c_budget', {}).get('default_rate') if isinstance(value.get('agent_c_budget'), dict) else None
    raw = rate if isinstance(rate, dict) else value
    return {key: raw[key] for key in ('min', 'max', 'min_vnd', 'max_vnd', 'currency', 'unit', 'price_status') if key in raw} or None


def get_catalog_place_reader(request: Request):
    database = getattr(request.app.state, "database", None)
    engine = database.engine if database is not None else None
    return CatalogPlaceReader(engine) if engine is not None else None


def project_details(row, fields):
    facts = dict(place_id=row.place_id, name=row.name, area_id=row.area_id,
                 external_id=row.google_place_id, catalog_source=row.source, last_verified_at=row.last_verified_at)
    missing, warnings = [], []
    basic = {
        "description": {"description": row.description},
        "classification": {"category": row.category, "primary_taxonomy": row.primary_taxonomy,
                           "types": row.types, "taxonomy_tags": row.taxonomy_tags},
        "address": {"address": row.address},
        "coordinates": {"latitude": row.latitude, "longitude": row.longitude},
        "rating": {"rating": row.rating, "rating_count": row.user_rating_count},
    }

    def warn(code):
        entry = {"field": field, "code": code}
        if entry not in warnings:
            warnings.append(entry)

    def limited(items, limit):
        if len(items) > limit:
            warn("TRUNCATED")
        return items[:limit]

    def bounded_text(value, limit=1024):
        if isinstance(value, str) and len(value) > limit:
            warn("TRUNCATED")
            prefix = value[:limit - 1]
            return (prefix.rsplit(maxsplit=1)[0] if " " in prefix else prefix) + "…"
        return value

    def checked(schema, value):
        if value is None:
            return None
        try:
            return schema.model_validate(value)
        except ValidationError:
            warn("INVALID_STORED_FIELD")
            return None

    for field in fields:
        values = basic.get(field, {})
        if field in basic:
            for key, value in values.items():
                try:
                    if isinstance(value, list):
                        value = [bounded_text(item, 128) for item in limited(value, 16)]
                    else:
                        value = bounded_text(value)
                    facts[key] = getattr(PlaceDetailsData(place_id=row.place_id, name=row.name,
                                                         **{key: value}), key)
                except ValidationError:
                    warn("INVALID_STORED_FIELD")
            available = all(facts.get(key) is not None for key in values) if field in {
                "coordinates", "rating"
            } else any(facts.get(key) for key in values)
        elif field == PlaceDetailField.OPENING_HOURS:
            raw = row.opening_hours
            timezone = row.timezone
            hours = None
            if isinstance(raw, Mapping):
                timezone = raw.get("timezone") or row.timezone
                if raw.get("timezone") and row.timezone and row.timezone != raw["timezone"]:
                    warn("INVALID_STORED_FIELD")
                    timezone = None
            try:
                timezone = Trip.valid_timezone(timezone)
            except (TypeError, ValueError):
                warn("INVALID_STORED_FIELD")
                timezone = None
            if isinstance(raw, Mapping):
                schedules = {}
                for key, schema, limit in (("weekly_schedule", WeeklyHours, 14), ("special_hours", SpecialHours, 14)):
                    entries = raw.get(key)
                    if isinstance(entries, list):
                        rows = [checked(schema, entry) for entry in limited(entries, limit)]
                        schedules[key] = [entry for entry in rows if entry is not None]
                    elif entries is not None:
                        warn("INVALID_STORED_FIELD")
                hours = CatalogOpeningHours(timezone=timezone, **schedules)
            elif raw is not None:
                warn("INVALID_STORED_FIELD")
            available = bool(hours and (hours.weekly_schedule or hours.special_hours))
            if available and hours.special_hours:
                hours = hours.model_copy(update={"special_hours": [
                    entry.model_copy(update={"note": bounded_text(entry.note, 256)}) for entry in hours.special_hours
                ]})
            facts.update(opening_hours=hours if available else None,
                         opening_hours_timezone=timezone,
                         opening_hours_verified=row.opening_hours_verified, business_status=row.business_status)
        elif field == PlaceDetailField.VISIT_DURATION:
            duration = checked(VisitDuration, row.visit_duration)
            if (duration and duration.source == "estimated" and duration.confidence == 0
                    and (duration.min_minutes, duration.typical_minutes, duration.max_minutes) == (60, 60, 60)
                    and not any((duration.crawled_at, duration.source_url, duration.reason))):
                duration = None
                warn("PLANNING_DEFAULT")
            if duration:
                source_url = public_url(duration.source_url)
                if duration.source_url and source_url is None:
                    warn("INVALID_STORED_FIELD")
                duration = duration.model_copy(update=dict(
                    reason=bounded_text(duration.reason), source=bounded_text(duration.source, 128),
                    source_url=source_url))
            facts["visit_duration"] = duration
            available = duration is not None
        elif field == PlaceDetailField.PHOTOS:
            photos = []
            if isinstance(row.photos, list):
                for raw in limited(row.photos, 4):
                    photo = checked(PlacePhoto, raw)
                    url = photo_url(photo.url) if photo else None
                    ref = photo.photo_reference if photo else None
                    if ref and len(ref) > 512:
                        warn("TRUNCATED")
                        ref = None
                    if photo and photo.url and url is None:
                        warn("INVALID_STORED_FIELD")
                    if photo and (ref or url):
                        photos.append(photo.model_copy(update=dict(
                            url=url, photo_reference=ref,
                            attributions=[bounded_text(item, 256) for item in limited(photo.attributions, 4)]
                            if photo.attributions is not None else None)))
                    elif photo or raw is None:
                        warn("INVALID_STORED_FIELD")
            elif row.photos is not None:
                warn("INVALID_STORED_FIELD")
            facts["photos"] = photos or None
            available = bool(photos)
        elif field == PlaceDetailField.AMENITIES_ACTIVITIES:
            raw = row.accessibility_notes
            notes = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
            notes = [bounded_text(item, 256) for item in limited(notes, 8) if isinstance(item, str) and item.strip()]
            if raw and not notes:
                warn("INVALID_STORED_FIELD")
            facts.update(reservation_required=row.reservation_required, accessibility_notes=notes or None)
            budget = row.price.get("hotel_budget") if isinstance(row.price, Mapping) else None
            breakfast = budget.get("breakfast_service") if row.category == "hotel" and isinstance(budget, Mapping) else None
            if isinstance(breakfast, Mapping) and public_url(breakfast.get("source_url")):
                policy = breakfast.get("policy")
                if isinstance(policy, str) and policy.strip():
                    facts.update(breakfast=bounded_text(policy, 128), breakfast_source=breakfast["source_url"])
            # General amenities and activities are not stored as structured facts.
            available = False
        else:
            price = catalog_price(row, warn)
            if price is not None:
                urls = [public_url(url) for url in limited(price.source_urls or [], 5)]
                if any(url is None for url in urls):
                    warn("INVALID_STORED_PRICE")
                price = price.model_copy(update=dict(
                    source_urls=[url for url in urls if url] if price.source_urls is not None else None,
                    conditions=bounded_text(price.conditions), reason=bounded_text(price.reason),
                    service_scope=bounded_text(price.service_scope, 128),
                    evidence_type=bounded_text(price.evidence_type, 128),
                    snapshot_as_of=bounded_text(price.snapshot_as_of, 128)))
            facts["price"] = price
            available = price is not None and (price.min is not None or price.max is not None)
        if not available:
            missing.append(field)
    return PlaceDetailsResult(status="FOUND", place=PlaceDetailsData(**facts), requested_fields=fields,
                              missing_fields=missing, warnings=warnings)
