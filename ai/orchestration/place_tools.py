"""Resolve and read public places within one tool invocation."""
import re
from typing import Protocol

from pydantic import ValidationError

from ai.orchestration.place_contracts import (
    DEFAULT_FIELDS, PlaceBatchItem, PlaceBatchResult, PlaceBindingError, PlaceDetailsArgs, PlaceDetailsResult,
    PlaceDetailField, PlaceReference, PlaceResolution, PlaceSelector,
)
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_IDS

TOOL_NAME = "get_place_details"
TOOL_TIMEOUT_SECONDS = 8


class PlaceReader(Protocol):
    async def read_details(self, place_id: str, fields: list[PlaceDetailField]) -> PlaceDetailsResult | None: ...
    async def read_details_batch(self, place_ids: list[str], fields: list[PlaceDetailField]) -> dict[str, PlaceDetailsResult]: ...


class IdentityResolver(Protocol):
    async def resolve(self, args: PlaceSelector, references: tuple[PlaceReference, ...],
                      fields: list[PlaceDetailField]) -> PlaceResolution: ...
    async def resolve_batch(self, selectors: list[PlaceSelector], references: tuple[PlaceReference, ...],
                            fields: list[PlaceDetailField]) -> list[PlaceResolution]: ...


def _explicit_id(content, place_id, evidence):
    if place_id != evidence:
        return False
    # The verbatim token must stand alone, including for keys such as p.001 or provider:key.
    return re.search(rf"(?<![\w:/-])(?<!\w\.){re.escape(place_id)}(?![\w:/-]|\.\w)", content) is not None


class PlaceDetailsTool:
    def __init__(self, context, reader: PlaceReader, resolver: IdentityResolver):
        self.context = context
        self.reader = reader
        self.resolver = resolver

    async def execute(self, args: PlaceDetailsArgs):
        if args.places is not None:
            return await self._execute_batch(args)
        references = self.context.place_refs
        bound = self._bound(args)
        fields = args.fields
        if fields is None and bound is not None and bound.source == "choice":
            fields = self.context.place_choice_fields
        fields = fields or DEFAULT_FIELDS.copy()

        try:
            place_id = args.place_id
            if place_id is None:
                resolution = PlaceResolution.model_validate(await self.resolver.resolve(args, references, fields))
                if resolution.result is not None:
                    return resolution.result
                place_id = resolution.place_id
            elif bound is None and not _explicit_id(self.context.content, place_id, args.place_id_evidence):
                return PlaceDetailsResult(status="FAILED", error_code="INVALID_PLACE_BINDING",
                    retryable=True, validation_error={"field": "place_id",
                                                    "valid_reference_ids": [ref.reference_id for ref in references]})
            if place_id in VIRTUAL_IDS:
                return PlaceDetailsResult(status="NOT_FOUND", error_code="PLACE_NOT_FOUND", reason="VIRTUAL_PLACE")
            result = _read_result(await self.reader.read_details(place_id, fields), place_id, fields)
            return result.model_copy(update={"answer_focus": args.answer_focus}) if result.status == "FOUND" else result
        except ApplicationError as exc:
            if exc.code != "CATALOG_UNAVAILABLE":
                raise
            return PlaceDetailsResult(status="FAILED", error_code="CATALOG_UNAVAILABLE", retryable=exc.retryable)
        except ValidationError:
            return PlaceDetailsResult(status="FAILED", error_code="INVALID_STORED_PLACE")

    def _bound(self, selector):
        return next((ref for ref in self.context.place_refs
                     if (ref.reference_id == selector.reference_id if selector.reference_id is not None
                         else ref.place_id == selector.place_id)), None)

    async def _execute_batch(self, args):
        selectors = args.places
        references = self.context.place_refs
        bound = [self._bound(selector) for selector in selectors]
        for index, (selector, ref) in enumerate(zip(selectors, bound), 1):
            field = None
            if ref is None:
                if selector.reference_id is not None:
                    field = "reference_id"
                elif selector.place_id and not _explicit_id(self.context.content, selector.place_id,
                                                            selector.place_id_evidence):
                    field = "place_id"
            if field:
                return PlaceDetailsResult(status="FAILED", error_code="INVALID_PLACE_BINDING", retryable=True,
                    validation_error=PlaceBindingError(field=field, request_index=index,
                                                       valid_reference_ids=[ref.reference_id for ref in references]))

        fields = args.fields
        if fields is None and any(ref and ref.source == "choice" for ref in bound):
            fields = self.context.place_choice_fields
        fields = fields or DEFAULT_FIELDS.copy()
        unresolved = [selector for selector in selectors if selector.place_id is None]
        resolutions = iter(await self.resolver.resolve_batch(unresolved, references, fields) if unresolved else ())
        entries = []
        seen = set()
        for index, (selector, ref) in enumerate(zip(selectors, bound), 1):
            resolution = PlaceResolution(place_id=selector.place_id) if selector.place_id else next(resolutions)
            place_id = resolution.place_id or (ref.place_id if ref else None)
            if place_id is not None:
                if place_id in seen:
                    continue
                seen.add(place_id)
            label = ref.name if ref else selector.place_name or selector.place_id
            outcome = resolution.result
            if place_id in VIRTUAL_IDS:
                outcome = PlaceDetailsResult(status="NOT_FOUND", error_code="PLACE_NOT_FOUND", reason="VIRTUAL_PLACE")
            entries.append((index, label, place_id, outcome))

        ids = [place_id for _, _, place_id, outcome in entries if outcome is None]
        try:
            results = await self.reader.read_details_batch(ids, fields) if ids else {}
        except (ApplicationError, TimeoutError) as exc:
            if isinstance(exc, ApplicationError) and exc.code != "CATALOG_UNAVAILABLE":
                raise
            failure = PlaceDetailsResult(status="FAILED", error_code="CATALOG_UNAVAILABLE", retryable=True)
            results = dict.fromkeys(ids, failure)
        items = [PlaceBatchItem(request_index=index, label=label,
                    result=outcome or _read_result(results.get(place_id), place_id, fields))
                 for index, label, place_id, outcome in entries]
        return PlaceBatchResult(items=items, answer_focus=args.answer_focus)


def _read_result(raw, place_id, fields):
    if raw is None:
        return PlaceDetailsResult(status="NOT_FOUND", error_code="PLACE_NOT_FOUND")
    try:
        result = PlaceDetailsResult.model_validate(raw)
        if result.status == "FOUND" and result.place.place_id == place_id and result.requested_fields == fields:
            return result
        if result.status == "FAILED" and result.error_code in {"INVALID_STORED_PLACE", "CATALOG_UNAVAILABLE"}:
            return result
    except ValidationError:
        pass
    return PlaceDetailsResult(status="FAILED", error_code="INVALID_STORED_PLACE")
