"""Exercise the search contract without an external provider or a database."""
import asyncio
from dataclasses import replace
from datetime import date
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from ai.agents.llm import MockLLMAdapter, TransientLLMError
from ai.agents.recommendation.agent import GoogleRecommendationAgent, structured
from ai.agents.recommendation.features import FeatureChecks, validate_checks, verification_turn
from ai.config import AISettings
from ai.orchestration.context import _field_guide
from ai.workflows.planning.mock_workflow import fixture
from ai.workflows.request_updates import RequestPatch, apply_changes
from shared.contracts import AdditionalConstraint, TaxonomyInterest, TripRequest
from shared.errors import ApplicationError
from test_place_recommendation import _day, _place


def request_with(*rules):
    request = TripRequest.model_validate(fixture("trip_request"))
    request.destination.must_visit = []
    request.destination.avoid_places = []
    intents = [
        dict(text="giảm stress", origin="inferred", query="hồ yên tĩnh", taxonomy_ids=["nature_scenery"],
             service_tags=[], is_hard=False),
        dict(text="cà phê", origin="explicit", query="quán ngắm cảnh", taxonomy_ids=[],
             service_tags=["cafe"], is_hard=False),
    ]
    patch = RequestPatch(changes=[dict(path=path, decision="SPECIFIED", value_json=json.dumps(value))
        for path, value in [("preferences.interests", [i["text"] for i in intents]),
                            ("preferences.taxonomy_interests", intents), ("additional_constraints", rules)]])
    return apply_changes(request, patch)


FEATURE = dict(type="place_feature", description="Phòng đọc riêng", scope="service",
               service_tags=["cafe"], is_hard=True)


class Catalog:
    def __init__(self, description=None):
        self.description = description
        self.groups = []

    async def embedding_status(self, *args):
        return True, None

    async def fetch_references(self, *args):
        return []

    async def fetch_hotel_offers(self, *args, **kwargs):
        return [replace(_place(), place_id="hotel", primary_type="hotel", types=("hotel",))]

    async def fetch_candidates_by_taxonomy(self, city, timezone, taxonomy, **kwargs):
        self.groups.append(taxonomy)
        if taxonomy not in {"cafe", "nature_scenery"}:
            return []
        return [replace(_place(), place_id=taxonomy, types=(taxonomy,), semantic_relevance=.91,
                        primary_type="restaurant" if taxonomy == "cafe" else taxonomy,
                        description=self.description)]


def find(catalog, request, llm=None, limit=10, favorite_lookup=None):
    agent = GoogleRecommendationAgent(AISettings(_env_file=None), catalog=catalog)
    agent.favorite_lookup = favorite_lookup
    days = [_day(date(2027, 1, i), "08:00", "20:00") for i in [15, 16, 17]]
    dest = SimpleNamespace(selection_status="selected", selected_region=request.destination)
    if llm is None:
        return asyncio.run(agent.find_initial(request, dest, SimpleNamespace(days=days),
                                              max_candidates=limit, exclude_place_ids=[]))
    return asyncio.run(agent._find(llm, None, request, request.destination, days, limit, set(), issues=[]))


def test_model_guide_and_round_trip():
    guide = _field_guide()
    assert "service_tags?:[cafe]" in guide["preferences"] and "scope?:" in guide["additional_constraints"]
    r = request_with(FEATURE)
    assert TripRequest.model_validate_json(r.model_dump_json()) == r
    assert r.preferences.taxonomy_interests[0].origin == "inferred"
    assert "preferences.taxonomy_interests" not in r.meta.field_sources
    with pytest.raises(ValidationError):
        TaxonomyInterest(text="bad", service_tags=["not_supported"])
    with pytest.raises(ValidationError):
        TaxonomyInterest(text="bad", taxonomy_ids=["cafe"])
    with pytest.raises(ValidationError):
        TaxonomyInterest(text="bad", origin="inferred", is_hard=True)
    with pytest.raises(ValidationError):
        AdditionalConstraint.model_validate(FEATURE | {"scope": "destination"})
    with pytest.raises(ValidationError):
        AdditionalConstraint.model_validate(FEATURE | {"quantifier": "at_least"})


def test_new_model_edits_must_specify_routes_but_existing_form_snapshots_remain_valid():
    legacy = TripRequest.model_validate(fixture("trip_request"))
    assert apply_changes(legacy, RequestPatch(changes=[]), model_patch=True).preferences == legacy.preferences
    for path, value in [("preferences.interests", ["nature"]),
                        ("additional_constraints", [dict(type="custom", description="x", is_hard=True)])]:
        patch = RequestPatch(changes=[dict(path=path, decision="SPECIFIED", value_json=json.dumps(value))])
        with pytest.raises(ValueError, match="constraint_scopes|taxonomy_interests|invalid_trip_value"):
            apply_changes(legacy, patch, model_patch=True)


def test_no_model_or_key_needed_and_global_cap_includes_hotels():
    catalog = Catalog()
    request = request_with(dict(type="avoid_place_type", description="Tránh khu vui chơi",
                                taxonomy_ids=["theme_park_entertainment"], scope="place", is_hard=True))
    result = find(catalog, request, limit=2)
    assert "cafe" in catalog.groups and "nature_scenery" in catalog.groups
    assert len(result.places) == 2
    assert any(p.category == "hotel" for p in result.places)
    assert next(p for p in result.places if p.category != "hotel").recommendation.score.relevance == pytest.approx((.8 + .91) / 2)
    assert "place_classification_fallback" not in result.report.warnings


def test_catalog_bonus_looks_up_eligible_optional_hotels_only():
    class HotelCatalog(Catalog):
        async def fetch_hotel_offers(self, *args, **kwargs):
            return [replace(_place(rating=rating, userRatingCount=500), place_id=identifier,
                            primary_type='hotel', types=('hotel',))
                    for identifier, rating in [('first', 4.9), ('second', 4.8), ('favorite', 4.7)]]

        async def fetch_candidates_by_taxonomy(self, *args, **kwargs):
            return []

    seen = []

    def favorite_lookup(ids):
        seen.append(set(ids))
        return {'favorite'}

    request = request_with()
    baseline = find(HotelCatalog(), request, limit=2)
    personalized = find(HotelCatalog(), request, limit=2, favorite_lookup=favorite_lookup)
    assert [p.place_id for p in baseline.places] == ['first', 'second']
    assert [p.place_id for p in personalized.places] == ['first', 'favorite']
    assert personalized.places[0] == baseline.places[0]
    assert personalized.places[1].source.type == 'agent_suggested'
    assert personalized.report.quotas == baseline.report.quotas
    assert seen == [{'second', 'favorite'}]


def test_pier_endpoint_kept_without_making_the_island_a_required_visit():
    from shared.contracts import RoadAccess

    request = request_with()
    request.trip.departure.location = 'Bến tàu du lịch Nha Trang'

    class PierCatalog(Catalog):
        async def fetch_references(self, city, timezone, references):
            assert request.trip.departure.location in references
            point = RoadAccess(label='Bến tàu du lịch Nha Trang, 388 Võ Thị Sáu',
                               latitude=12.1987645, longitude=109.2028926)
            island = replace(_place(), name='Hòn Mun', place_id='mun', primary_type='nature_scenery',
                             types=('island',))
            return [replace(island, location=island.location.model_copy(update={'road_access': point}))]

    result = find(PierCatalog(), request, limit=2)
    island = next(p for p in result.places if p.place_id == 'mun')
    assert island.source.type == 'agent_suggested'
    assert island.location.road_access.label.startswith(request.trip.departure.location)


def test_unverified_service_does_not_remove_hotel_or_nature():
    places = find(Catalog(), request_with(FEATURE)).places
    assert {p.place_id for p in places} == {"hotel", "nature_scenery"}


def test_scoped_evidence_uses_only_cafes_and_one_correction_per_turn():
    r = request_with(FEATURE | {"quantifier": "at_least", "min_count": 1})
    key = r.additional_constraints[0].constraint_id
    record = dict(place_id="cafe", constraint_id=key, status="supported", evidence_ids=["description"])
    bad = {"checks": [record | {"place_id": "other"}]}
    llm = MockLLMAdapter([dict(kind="final", output=bad), dict(kind="final", output={"checks": [record]})])
    with verification_turn():
        result = find(Catalog("Có phòng đọc riêng trên lầu."), r, llm, limit=2)
        repeat = find(Catalog("Có phòng đọc riêng trên lầu."), r, llm)
    assert len(llm.requests) == 2
    assert [p["place_id"] for p in json.loads(llm.requests[0].messages[1]["content"])["places"]] == ["cafe"]
    assert json.loads(llm.requests[1].messages[-1]["content"])["previous_output"] == bad
    assert {p.place_id for p in result} == {"hotel", "cafe"}
    cafe = next(p for p in result if p.place_id == "cafe")
    assert cafe.recommendation.feature_checks[0].model_dump() == record
    assert "feature_review_limit" in repeat.report.warnings
    assert f"feature_shortage:{key}" in repeat.report.warnings


@pytest.mark.parametrize("execution_error", [True, False])
def test_verifier_does_not_fabricate_a_replacement(execution_error):
    response = TransientLLMError("down") if execution_error else dict(kind="final", output={"checks": []})
    llm = MockLLMAdapter([response, response])
    with pytest.raises(ApplicationError) as exc:
        asyncio.run(structured(llm, "test", {}, FeatureChecks,
                               lambda raw: validate_checks(raw, {("p", "c"): {"description"}})))
    assert exc.value.code == ("place_llm_provider_unavailable" if execution_error else "place_llm_output_invalid")
    assert len(llm.requests) == (1 if execution_error else 2)
