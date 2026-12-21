"""Resolve a selector to an exact catalog key within the supplied context."""
from uuid import uuid4

from pydantic import ValidationError

from ai.agents.destination.catalog import AREA_CITIES, PROVINCES, area_key
from ai.schemas.place_contracts import (
    CHOICE_LIMIT, PlaceDetailsResult, PlaceIdentity, PlaceReference, PlaceResolution,
)
from ai.planning.place_references import place_key
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_IDS


def unresolved(status, **payload):
    return PlaceResolution(result=PlaceDetailsResult(status=status, **payload))


class PlaceIdentityResolver:
    def __init__(self, catalog):
        self.catalog = catalog

    async def resolve(self, args, references, fields, *, find_identities=None):
        prepared = self._prepare(args, references, fields)
        if isinstance(prepared, PlaceResolution):
            return prepared
        name, area = prepared
        find = find_identities or self.catalog.find_identities
        rows = await find(name, area_id=area, limit=CHOICE_LIMIT + 1)
        area_exists = bool(rows or area is None or area in AREA_CITIES or await self.catalog.has_area(area))
        partial = not rows and area_exists and await self.catalog.has_partial_name(name, area_id=area)
        return self._finish(rows, area_exists, partial, fields)

    async def resolve_batch(self, selectors, references, fields):
        prepared = [self._prepare(args, references, fields) for args in selectors]
        keys = list(dict.fromkeys(item for item in prepared if not isinstance(item, PlaceResolution)))
        try:
            matches = await self.catalog.find_identities_batch(keys, limit=CHOICE_LIMIT + 1) if keys else {}
        except (ApplicationError, TimeoutError) as exc:
            if isinstance(exc, ApplicationError) and exc.code != "CATALOG_UNAVAILABLE":
                raise
            failure = unresolved("FAILED", error_code="CATALOG_UNAVAILABLE", retryable=True)
            return [item if isinstance(item, PlaceResolution) else failure for item in prepared]
        resolved = []
        for item in prepared:
            if isinstance(item, PlaceResolution):
                resolved.append(item)
                continue
            rows, area_exists, partial = matches[item]
            try:
                outcome = self._finish(rows, area_exists or item[1] in AREA_CITIES, partial, fields)
            except ValidationError:
                outcome = unresolved("FAILED", error_code="INVALID_STORED_PLACE")
            resolved.append(outcome)
        return resolved

    @staticmethod
    def _prepare(args, references, fields):
        if args.reference_id is not None:
            reference = next((ref for ref in references if ref.reference_id == args.reference_id), None)
            if reference is None:
                return unresolved("FAILED", error_code="INVALID_PLACE_BINDING", retryable=True,
                                  validation_error={"field": "reference_id",
                                                    "valid_reference_ids": [ref.reference_id for ref in references]})
            if reference.place_id in VIRTUAL_IDS:
                return unresolved("NOT_FOUND", error_code="PLACE_NOT_FOUND", reason="VIRTUAL_PLACE")
            return PlaceResolution(place_id=reference.place_id)

        if args.place_name is None or not place_key(args.place_name):
            return unresolved("NEEDS_INPUT", reason="REFERENCE_REQUIRED" if references else "PLACE_NAME_REQUIRED",
                              requested_fields=fields)

        area = area_key(args.area) if args.area else None
        if args.area:
            if not area:
                return unresolved("NEEDS_INPUT", reason="AREA_REQUIRED", requested_fields=fields)
            if area not in AREA_CITIES:
                province_matches = sorted(key for key, values in PROVINCES.items() if area in values)
                if len(province_matches) > 1:
                    return unresolved("NEEDS_INPUT", reason="AREA_REQUIRED", requested_fields=fields)
                area = province_matches[0] if province_matches else args.area

        # Only server-provided aliases participate, and repeated itinerary visits
        # to the same place still represent one identity.
        aliases = {ref.place_id for ref in references
                   if ref.place_id not in VIRTUAL_IDS and ref.external_id == args.place_name
                   and (area is None or area == ref.area_id)}
        if len(aliases) == 1:
            return PlaceResolution(place_id=next(iter(aliases)))

        return args.place_name, area

    @staticmethod
    def _finish(rows, area_exists, partial, fields):
        if not rows:
            if not area_exists or partial:
                return unresolved("NEEDS_INPUT", reason="PLACE_NAME_REQUIRED" if area_exists else "AREA_REQUIRED",
                                  requested_fields=fields)
            return unresolved("NOT_FOUND", error_code="PLACE_NOT_FOUND")
        identities = [PlaceIdentity.model_validate(dict(row)) for row in rows[:CHOICE_LIMIT]]
        if len(rows) == 1:
            return PlaceResolution(place_id=identities[0].place_id)

        group_id = uuid4().hex
        choices = [
            PlaceReference(**identity.model_dump(), reference_id=f"choice:{group_id}:{index}",
                           source="choice", position=index)
            for index, identity in enumerate(identities, 1)
        ]
        return unresolved("NEEDS_CHOICE", choices=choices, requested_fields=fields, has_more=len(rows) > CHOICE_LIMIT)
