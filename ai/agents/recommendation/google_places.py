"""Transport and pure mapping for Google Places Text Search (New)."""
import asyncio
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4

import httpx

from ai.planning.place_references import place_key
from shared.contracts import Location, OpeningHours, WeeklyHours
from shared.errors import ApplicationError
from .contracts import GooglePlace
from .availability import DAY, WEEK


FIELD_MASK = ",".join("places." + field for field in (
    "id", "displayName", "location", "formattedAddress", "types", "primaryType",
    "businessStatus", "rating", "userRatingCount", "regularOpeningHours", "priceLevel",
)) + ",nextPageToken"
SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"


def in_destination(place, city, viewport):
    if viewport is not None:
        (south, west), (north, east) = viewport
        lat, lng = place.location.latitude, place.location.longitude
        longitude_ok = west <= lng <= east if west <= east else lng >= west or lng <= east
        return south <= lat <= north and longitude_ok

    def locality(value):
        return re.sub(r"^(?:thanh pho |tp\.? )| city$| \d{4,6}$", "",
                      place_key(value).replace("đ", "d")).strip()

    address = place.location.address or ""
    return bool(city) and any(locality(part) == locality(city) for part in address.split(","))


def _google_minute(point):
    return ((point["day"] - 1) % 7) * DAY + point.get("hour", 0) * 60 + point.get("minute", 0)


def _clock(minute):
    hour, minute = divmod(minute % DAY, 60)
    return f"{hour:02d}:{minute:02d}"


def parse_hours(raw, timezone):
    schedule = []
    always = False
    for period in (raw or {}).get("periods", []):
        start = _google_minute(period["open"])
        if "close" not in period:
            if start == 6 * DAY:
                always = True
                break
            continue
        end = _google_minute(period["close"])
        if end < start:
            end += WEEK
        while start < end:
            weekday = start // DAY % 7 + 1
            boundary = min(end, (start // DAY + 1) * DAY)
            schedule.append(WeeklyHours(weekday=weekday, open=_clock(start),
                                        close=_clock(boundary), is_closed=False))
            start = boundary
    if always:
        schedule = [WeeklyHours(weekday=d, open="00:00", close="00:00", is_closed=False)
                    for d in range(1, 8)]
    return OpeningHours(timezone=timezone, weekly_schedule=schedule, special_hours=[]), raw is not None, always


def map_place(raw, timezone):
    coordinates = raw["location"]
    hours, known, always = parse_hours(raw.get("regularOpeningHours"), timezone)
    return GooglePlace(raw["id"], raw["displayName"]["text"],
        Location(latitude=coordinates["latitude"], longitude=coordinates["longitude"],
                 address=raw.get("formattedAddress")),
        tuple(raw.get("types", ())), raw.get("primaryType"), raw.get("businessStatus"),
        raw.get("rating"), raw.get("userRatingCount"), hours, known, always, raw.get("priceLevel"))


class GoogleHTTP:
    def __init__(self, client, settings, limiter, allowance, *, supplemental=False):
        self.client = client
        self.key = settings.google_maps_api_key.get_secret_value()
        self.cache = Path(settings.places_cache_dir) if settings.places_response_cache else None
        self.limiter = limiter
        self.allowance = allowance
        self.supplemental = supplemental

    async def request(self, url, *, body=None, query=None, field_mask=None, allow_not_found=False):
        path = None
        if self.cache is not None:
            key = json.dumps([url, body, query, field_mask], sort_keys=True).encode()
            path = self.cache / (hashlib.sha256(key).hexdigest() + ".json")
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                pass
        for attempt in range(1 if self.supplemental else 2):
            if not await self.allowance.acquire(self.limiter):
                return None
            try:
                if body is None:
                    params = dict(query or {})
                    headers = None
                    if field_mask:
                        headers = {"X-Goog-Api-Key": self.key, "X-Goog-FieldMask": field_mask}
                    else:
                        params["key"] = self.key
                    response = await self.client.get(url, params=params, headers=headers)
                else:
                    response = await self.client.post(url, json=body, headers={
                        "X-Goog-Api-Key": self.key, "X-Goog-FieldMask": field_mask})
                if response.status_code == 404 and allow_not_found:
                    return {}
                if response.status_code not in (408, 429) and response.status_code < 500:
                    if response.is_error:
                        print("Google status:", response.status_code)
                        print("Google response:", response.text)
                        raise ApplicationError("google_places_http_error",
                            f"Google Maps returned HTTP {response.status_code}. Check API configuration.")
                    payload = response.json()
                    if path is not None:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        temp = path.with_suffix(f".{uuid4().hex}.tmp")
                        try:
                            temp.write_text(json.dumps(payload), encoding="utf-8")
                            temp.replace(path)
                        finally:
                            temp.unlink(missing_ok=True)
                    return payload
            except (httpx.TransportError, ValueError):
                pass
            if self.supplemental:
                raise ApplicationError("google_places_attempt_ambiguous", "Supplemental search needs reconciliation")
            if attempt == 0:
                await asyncio.sleep(.25)
        self.allowance.exhausted = True
        return None


class GooglePlacesProvider:
    def __init__(self, http, timezone, min_rating):
        self.http = http
        self.timezone = timezone
        self.min_rating = min_rating

    async def search(self, query, city, viewport=None, *, token=None, required=False):
        body = {"textQuery": query, "pageSize": 20, "languageCode": "vi"}
        if viewport is not None and not required:
            low, high = (dict(zip(("latitude", "longitude"), point)) for point in viewport)
            body["locationRestriction"] = {"rectangle": {"low": low, "high": high}}
        if not required:
            body["minRating"] = self.min_rating
        if token:
            body["pageToken"] = token
        raw = await self.http.request(SEARCH_URL, body=body, field_mask=FIELD_MASK)
        if raw is None:
            return [], None
        places = []
        for item in raw.get("places", []):
            if {"id", "location", "displayName"} <= item.keys():
                place = map_place(item, self.timezone)
                if in_destination(place, city, viewport):
                    places.append(place)
        return places, raw.get("nextPageToken")

    async def resolve_required(self, reference, city, area, viewport=None):
        if re.fullmatch(r"ChI[A-Za-z0-9_-]+", reference):
            details_mask = FIELD_MASK.removesuffix(",nextPageToken").replace("places.", "")
            raw = await self.http.request(f"https://places.googleapis.com/v1/places/{reference}",
                                          query={"languageCode": "vi"}, field_mask=details_mask,
                                          allow_not_found=True)
            if raw:
                place = map_place(raw, self.timezone)
                if in_destination(place, city, viewport):
                    return [place]
            return []
        places, _ = await self.search(f"{reference} tại {area}", city, viewport, required=True)
        return places
