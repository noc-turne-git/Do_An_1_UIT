"""Deterministic tests for place scoring and provider data conversion."""
import asyncio
from datetime import date
import json
from types import SimpleNamespace

import httpx
from pydantic import ValidationError
import pytest

from ai.config import AISettings
from ai.agents.recommendation.agent import GoogleRecommendationAgent, merge_round
from ai.agents.recommendation.availability import availability, fits_operational_day, longest_overlap
from ai.agents.recommendation.contracts import Match, Taxonomy
from ai.agents.recommendation.google_places import FIELD_MASK, SEARCH_URL, map_place, parse_hours
from ai.agents.recommendation.limiter import GoogleLimiter, TripAllowance
from ai.agents.recommendation.scoring import export_score, need_relevance, pool_cap, popularity, quality, score
from ai.agents.recommendation.selection import allocate_demand, demand, group_caps, priority_order, reserve_required_meals, select
from ai.agents.recommendation.validation import validate_classifications, validate_plan
from ai.workflows.planning.mock_workflow import fixture
from shared.contracts import ActivityWindow, TripRequest


def test_scoring_and_interpolated_cap():
    assert [popularity(v, 5000) for v in (20, 200, 2000, 20000)] == pytest.approx(
        [.357, .622, .892, 1.], abs=.001)
    assert quality(5, 50) == pytest.approx(.92)
    assert quality(5, 0) == pytest.approx(.84)
    assert quality(5, None) == pytest.approx(.84)
    # Unknown evidence is neutral: below a typical venue, above a poor one. A stored zero stays zero.
    assert quality(3, 500) < quality(None, 50) == .7 < quality(4.2, 500)
    assert popularity(0, 500) == 0 < popularity(None, 500) < popularity(20, 500)
    assert pool_cap([1000] * 9 + [None]) == 500
    assert pool_cap([1000 * n for n in range(10)] + [None]) == pytest.approx(8550)
    result = score(5, 1_000_000, 500, 1, 1, True, AISettings())
    assert result.place_score > 1 and result.bonus == .1 and export_score(result.place_score) == 100


@pytest.mark.parametrize("weights", [{"place_score_w1": .45}, {"place_score_w1": -1},
                                     {"place_score_w1": float("nan")}])
def test_invalid_weights(weights):
    with pytest.raises(ValidationError):
        AISettings(**weights)


def test_stated_needs_outrank_similarity_alone():
    assert need_relevance(True) > need_relevance(False)
    assert need_relevance(True, .4) > need_relevance(False, .6)
    assert need_relevance(True, .6) > need_relevance(True, .4)


def _day(date_, start, end):
    return SimpleNamespace(date=date_, meal_windows=[], availability=None, activity_window=SimpleNamespace(
        start=SimpleNamespace(value=start, is_hard=False), end=SimpleNamespace(value=end, is_hard=False)))


def _place(periods=None, **fields):
    payload = {"id": "p1", "displayName": {"text": "Place"}, "location": {"latitude": 11, "longitude": 108}}
    if periods is not None:
        payload["regularOpeningHours"] = {"periods": periods}
    return map_place(payload | fields, "Asia/Ho_Chi_Minh")


def test_required_lunch_provider_survives_dining_quota():
    agent = GoogleRecommendationAgent(AISettings(), None)
    day = _day(date(2026, 11, 16), "08:00", "18:00")
    day.activity_window = ActivityWindow(
        start={"value": "08:00", "is_hard": True}, end={"value": "18:00", "is_hard": True})
    day.meal_windows = [SimpleNamespace(type="lunch", start="11:30", end="14:00",
                                       duration_minutes=40, required=True)]
    diners = []
    for key, opens, closes in (("breakfast-only", 8, 10), ("lunch-provider", 12, 14)):
        place = _place([{"open": {"day": 1, "hour": opens}, "close": {"day": 1, "hour": closes}}], id=key)
        diners.append(agent._export(Match(place, Taxonomy.restaurant, 0), None, 500, [day]))
    group = SimpleNamespace(taxonomy=Taxonomy.restaurant, priority=1)
    quotas = {Taxonomy.restaurant: 1}
    reserved = set()
    reserve_required_meals(diners, [day], reserved, limit=1)
    chosen, _ = select(diners, [group], quotas, 1, reserved_ids=reserved)
    assert [p.place_id for p in chosen] == ["lunch-provider"]


@pytest.mark.parametrize("evidence", ["day", "session", "area", "interest"])
def test_coverage_keeps_lower_ranked_provider_within_existing_quota(evidence):
    agent = GoogleRecommendationAgent(AISettings(), None)
    days = [_day(date(2026, 11, 16), "08:00", "18:00")]
    if evidence == "day":
        days.append(_day(date(2026, 11, 17), "08:00", "18:00"))
    for number, day in enumerate(days, 1):
        day.day = number
        day.preferences = []
    if evidence == "interest":
        days[0].preferences = [SimpleNamespace(taxonomy_ids=["monument"], service_tags=[], is_hard=True)]
    places = []
    for index in range(3):
        special = index == 2
        weekday = 2 if special and evidence == "day" else 1
        hour = 14 if special and evidence == "session" else 9
        latitude = 11.10 if special and evidence == "area" else 11
        raw = _place([{"open": {"day": weekday, "hour": hour}, "close": {"day": weekday, "hour": hour + 2}}],
                     id=f"venue-{index}", location={"latitude": latitude, "longitude": 108})
        candidate = agent._export(Match(raw, Taxonomy.museum, index), None, 500, days)
        candidate.recommendation.score.place_score = 90 - 10 * index
        if special and evidence == "interest":
            candidate.taxonomy_tags.append("monument")
        places.append(candidate)
    groups = [SimpleNamespace(taxonomy=Taxonomy.museum, priority=1)]
    quotas = {Taxonomy.museum: 2}
    before, before_quotas = select(places, groups, quotas, 2)
    after, after_quotas = select(places, groups, quotas, 2, days=days)
    assert [p.place_id for p in before] == ["venue-0", "venue-1"]
    assert [p.place_id for p in after] == ["venue-0", "venue-2"]
    assert before_quotas == after_quotas == quotas


def test_unknown_date_uses_recurring_alternatives_without_joining_different_weekdays():
    place = _place([
        {"open": {"day": 1, "hour": 9}, "close": {"day": 1, "hour": 12}},
        {"open": {"day": 2, "hour": 12}, "close": {"day": 2, "hour": 18}},
    ])
    assert longest_overlap(place.opening_hours, None, '09:00', '18:00') == 360
    assert availability(place, [_day(None, '09:00', '18:00')], 360) == 1
    assert availability(place, [_day(None, '09:00', '18:00')], 400) == 0


def test_soft_day_window_affects_rank_but_does_not_exclude_a_feasible_place():
    day = _day(date(2026, 11, 16), "09:00", "17:00")
    day.activity_window = ActivityWindow(
        start={"value": "09:00", "is_hard": False}, end={"value": "17:00", "is_hard": False})
    place = _place([{"open": {"day": 1, "hour": 18}, "close": {"day": 1, "hour": 20}}])
    assert availability(place, [day], 60) == 0
    assert fits_operational_day(place, [day], 60)
    day.activity_window.end.is_hard = True
    assert not fits_operational_day(place, [day], 60)


def test_mapper_and_availability_intersections():
    periods = [
        {"open": {"day": 0, "hour": 23}, "close": {"day": 1, "hour": 9}},
        {"open": {"day": 1, "hour": 9}, "close": {"day": 1, "hour": 10}},
        {"open": {"day": 1, "hour": 11}, "close": {"day": 1, "hour": 13}},
    ]
    place = _place(periods, userRatingCount=0)
    assert place.user_rating_count == 0 and place.rating is None
    assert _place().user_rating_count is None
    day = _day(date(2026, 11, 16), "08:00", "13:00")
    assert longest_overlap(place.opening_hours, 7, "23:30", "00:30") == 60
    assert availability(place, [day], 120) == 1
    assert availability(place, [day], 121) == 0
    assert availability(place, [day], None) == .5
    tuesday = _day(date(2026, 11, 17), "08:00", "13:00")
    assert availability(place, [day, tuesday], 90) == .5
    assert availability(_place(), [day], 60) == .5
    assert availability(_place([]), [day], 60) == 0
    always = _place([{"open": {"day": 0, "hour": 0, "minute": 0}}])
    assert availability(always, [day], 0) == 1
    assert len(parse_hours({"periods": periods}, "Asia/Ho_Chi_Minh")[0].weekly_schedule) == 4


def test_required_closed_place_stays_scored_and_has_a_warning():
    agent = GoogleRecommendationAgent(AISettings(), None)
    match = Match(_place([]), Taxonomy.museum, 0, "Place")
    day = _day(date(2026, 11, 16), "08:00", "12:00")
    candidate = agent._export(match, None, 500, [day])
    assert candidate.source.type == "user_requested"
    assert candidate.recommendation.score.availability == 0
    assert candidate.recommendation.score.bonus == .1
    assert "must_visit_unavailable" in candidate.recommendation.warnings


def test_special_closure_overrides_regular_and_overnight_hours():
    from dataclasses import replace
    from shared.contracts import SpecialHours

    place = _place([
        {"open": {"day": 0, "hour": 23}, "close": {"day": 1, "hour": 10}},
        {"open": {"day": 1, "hour": 10}, "close": {"day": 1, "hour": 17}},
    ])
    monday = date(2026, 11, 16)
    special = SpecialHours(date=monday, open=None, close=None, is_closed=True)
    place = replace(place, opening_hours=place.opening_hours.model_copy(update={"special_hours": [special]}))
    assert availability(place, [_day(monday, "08:00", "14:00")], 60) == 0


@pytest.mark.parametrize("detected_by", ["text", "catalog_identity"])
def test_conflicting_required_and_avoided_place_is_rejected(detected_by):
    from dataclasses import replace
    from shared.errors import ApplicationError

    class Catalog:
        async def embedding_status(self, city, model):
            return True, None

        async def fetch_references(self, city, timezone, refs):
            return [replace(_place(), name="Đồi Thông", google_place_id="google_id", primary_type="museum")]

    data = fixture("trip_request")
    data["destination"].update(must_visit=["Đồi Thông"],
        avoid_places=["Doi Thong" if detected_by == "text" else "google_id"])
    request = TripRequest.model_validate(data)
    agent = GoogleRecommendationAgent(AISettings(), catalog=Catalog())
    with pytest.raises(ApplicationError) as caught:
        if detected_by == "text":
            asyncio.run(agent._find(None, None, request, request.destination, [], 20, set()))
        else:
            asyncio.run(agent._collect_catalog("Đà Lạt", request, [], [], {}, set(), []))
    assert caught.value.code == "place_reference_conflict"


@pytest.mark.parametrize("failure", ["invalid_classification", "violated", "unverified", "banned_type",
                                    "excluded_id", "closed_status", "short_opening"])
def test_required_and_optional_places_must_both_pass_hard_filters(monkeypatch, failure):
    from dataclasses import replace
    from ai.agents.recommendation import agent as recommendation
    from shared.errors import ApplicationError

    dates = [_day(date(2026, 11, 16), "08:00", "14:00")]
    if failure == "short_opening":
        dates = [_day(date(2026, 11, 16), "08:00", "08:25")]
        base = _place([{"open": {"day": 1, "hour": 8}, "close": {"day": 1, "hour": 9}}])
    else:
        base = _place()
    dates[0].activity_window = ActivityWindow(
        start={"value": dates[0].activity_window.start.value, "is_hard": True},
        end={"value": dates[0].activity_window.end.value, "is_hard": True})
    base = replace(base, primary_type="museum",
                   business_status="CLOSED_TEMPORARILY" if failure == "closed_status" else None)
    must = replace(base, place_id="required", name="Required")
    optional = replace(base, place_id="optional")
    excluded = {"required", "optional"} if failure == "excluded_id" else set()
    data = fixture("trip_request")
    data["destination"]["must_visit"] = ["Required"]
    if failure in {"invalid_classification", "violated", "unverified"}:
        data["additional_constraints"] = [{"type": "accessibility", "description": "Step-free access", "is_hard": True}]
    if failure == "banned_type":
        data["additional_constraints"] = [{"type": "avoid_place_type", "description": "museum", "is_hard": True}]
    request = TripRequest.model_validate(data)

    class Catalog:
        async def embedding_status(self, city, model):
            return True, None

        async def fetch_references(self, city, timezone, refs):
            return [must]

        async def fetch_candidates_by_taxonomy(self, city, timezone, taxonomy, **params):
            return [optional]

    async def structured(llm, prompt, data, schema, validate):
        if schema is recommendation.CatalogQueryPlan:
            return validate({"groups": [_semantic_group("local_food", "default", .5),
                                        _semantic_group("museum", "explicit", .9)]})
        if failure == "invalid_classification":
            raise ApplicationError("place_llm_output_invalid", "Invalid classification")
        return validate({"places": [{
            "place_id": place["place_id"], "estimated_duration_minutes": 60, "indoor_outdoor": "indoor",
            "suitable_time_slots": [], "group_suitability": [], "relevance_score": .8, "confidence": .9,
            "violated_constraints": ["Step-free access"] if failure == "violated" else [],
            "unverified_constraints": ["Step-free access"] if failure == "unverified" else [],
        } for place in data["places"]]})

    monkeypatch.setattr(recommendation, "structured", structured)
    agent = GoogleRecommendationAgent(AISettings(), catalog=Catalog())
    result = asyncio.run(agent._find(None, None, request, request.destination, dates, 20, excluded))
    assert result == []
    assert result.report.exhausted
    assert any(warning.startswith("blocked_must_visit: Required") for warning in result.report.warnings)


def test_selection_transfers_shortage_within_demand_and_breaks_score_ties_by_id():
    def place(identifier, taxonomy, value, required=False):
        return SimpleNamespace(place_id=identifier, category=taxonomy,
            source=SimpleNamespace(type="user_requested" if required else "agent_suggested"),
            recommendation=SimpleNamespace(score=SimpleNamespace(place_score=value)))

    groups = validate_plan(_plan(), "Đà Lạt", 3)
    quotas = {"local_food": 1, "museum": 2, "photo_spot": 2}
    pool = [place("food", "local_food", .9), place("z", "museum", .8),
            place("a", "museum", .8), place("b", "museum", .8),
            place("c", "museum", .7), place("d", "museum", .6),
            place("required", "photo_spot", .1, required=True)]
    chosen, adjusted = select(pool, groups, quotas, 10)
    assert adjusted == {"local_food": 1, "museum": 4, "photo_spot": 0}
    assert [p.place_id for p in chosen] == ["food", "a", "b", "z", "c", "required"]


def _plan():
    return {"groups": [
        {"taxonomy": "local_food", "origin": "default", "priority": .5,
         "evidence_priorities": [.5], "queries": ["món ngon Đà Lạt", "quán ăn Đà Lạt"]},
        {"taxonomy": "museum", "origin": "explicit", "priority": .96,
         "evidence_priorities": [.8, .8], "queries": ["bảo tàng Đà Lạt", "museum Đà Lạt"]},
        {"taxonomy": "photo_spot", "origin": "diversity", "priority": .2,
         "evidence_priorities": [.2], "queries": ["điểm ảnh Đà Lạt", "góc chụp Đà Lạt"]},
    ]}


def test_favorite_bonus_changes_only_optional_selection_and_preserves_scores():
    def place(identifier, value, source='agent_suggested', category='museum'):
        return SimpleNamespace(place_id=identifier, category=category, source=SimpleNamespace(type=source),
                               recommendation=SimpleNamespace(score=SimpleNamespace(place_score=value)))

    groups = validate_plan(_plan(), 'Đà Lạt', 3)
    quotas = {'local_food': 0, 'museum': 1, 'photo_spot': 1}
    pool = [place('highest', .81), place('favorite', .78), place('too-low', .65),
            place('required', .40, 'user_requested'), place('other-group', .80, category='photo_spot')]
    baseline, counts = select(pool, groups, quotas, 2)
    selected, favorite_counts = select(pool, groups, quotas, 2,
                                       favorite_ids={'favorite', 'too-low', 'absent', 'other-group'}, favorite_bonus=.05)
    assert [p.place_id for p in baseline] == ['highest', 'required']
    assert [p.place_id for p in selected] == ['favorite', 'required']
    assert selected[0].recommendation.score.place_score == .78
    assert favorite_counts == counts
    assert select(pool, groups, quotas, 2, favorite_ids={'favorite'}, favorite_bonus=0)[0] == baseline


def test_plan_validation_and_quota_allocation():
    plan = validate_plan(_plan(), "Đà Lạt", 3)
    monday = date(2026, 11, 16)
    assert demand([_day(monday, "08:00", "11:00")], .8) == (3, 5)
    assert demand([_day(monday, "08:00", "17:00")], .8) == (4, 7)
    assert demand([_day(monday, "08:00", "20:00")] * 2, .8) == (10, 16)
    assert allocate_demand(plan, 3, 3) == {"local_food": 3, "museum": 3, "photo_spot": 0}
    quotas = allocate_demand(plan, 5, 10)
    assert quotas == {"local_food": 5, "museum": 7, "photo_spot": 3}
    invalid = _plan()
    invalid["groups"][1]["priority"] = .95
    with pytest.raises(ValueError):
        validate_plan(invalid, "Đà Lạt", 3)
    invalid = _plan()
    invalid["groups"][1]["queries"] = ["món ngon Đà Lạt", "mon ngon Da Lat"]
    with pytest.raises(ValueError):
        validate_plan(invalid, "Đà Lạt", 3)


def _semantic_group(taxonomy, origin, priority):
    return {"taxonomy": taxonomy, "origin": origin, "priority": priority,
            "evidence_priorities": [priority], "queries": ["Find places for this experience."]}


@pytest.mark.parametrize(("status", "message", "retryable"), [
    (429, "simulated provider error", True), (503, "simulated provider error", True),
    (None, "simulated provider error", True), (401, "simulated provider error", False),
    (400, "Invalid dimensions", False),
    (400, "Function id 'example': DEGRADED function cannot be invoked", True),
])
def test_embedding_provider_errors_classify_temporary_failures(status, message, retryable):
    from openai import AsyncOpenAI
    from ai.agents.recommendation.embeddings import embed_texts
    from shared.errors import ApplicationError

    def respond(request):
        if status is None:
            raise httpx.ReadTimeout("simulated timeout", request=request)
        return httpx.Response(status, json={"error": {"message": message}})

    async def run():
        async with AsyncOpenAI(
            api_key="test", base_url="https://embedding.test/v1", max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ) as client:
            await embed_texts(client, AISettings(), ["museum"])

    with pytest.raises(ApplicationError) as caught:
        asyncio.run(run())
    assert caught.value.code == "place_embedding_unavailable"
    assert caught.value.retryable is retryable
    assert ("timed out" if status is None else f"HTTP {status}") in str(caught.value)


@pytest.mark.parametrize(("windows", "expected_pool", "expected_caps"), [
    ([("08:00", "11:00")], (3, 5), (1, 2)),
    ([("08:00", "20:00"), ("09:00", "12:00"), ("08:00", "20:00")], (13, 20), (3, 5)),
    ([("08:00", "20:00")] * 5, (25, 40), (4, 6)),
])
def test_catalog_group_caps(windows, expected_pool, expected_caps):
    days = [_day(date(2026, 11, 14 + i), *window) for i, window in enumerate(windows)]
    pools = demand(days, .8)
    assert pools == expected_pool
    assert group_caps(*pools, 4) == expected_caps
    assert group_caps(3, 3, 4) == (1, 1)


def test_catalog_plan_trims_by_origin_then_priority_and_allocates():
    groups = [
        _semantic_group("street_food", "diversity", .3),
        _semantic_group("restaurant", "default", .5),
        _semantic_group("local_food", "inferred", .4),
        _semantic_group("seafood_dining", "explicit", .8),
        _semantic_group("museum", "explicit", .8),
        _semantic_group("nature_scenery", "explicit", .9),
        _semantic_group("photo_spot", "explicit", .85),
    ]
    plan = validate_plan({"groups": groups}, "Đà Lạt", 5, catalog_caps=(3, 2))
    assert [g.taxonomy.value for g in plan] == [
        "seafood_dining", "local_food", "restaurant", "nature_scenery", "photo_spot"]
    assert allocate_demand(plan, 11, 7) == {
        "seafood_dining": 4, "local_food": 3, "restaurant": 4, "nature_scenery": 4, "photo_spot": 3}
    diversity = [_semantic_group(tag, "diversity", weight) for tag, weight in [
        ("local_food", .2), ("museum", .3), ("photo_spot", .28), ("nature_scenery", .25)]]
    kept = validate_plan({"groups": diversity}, "Đà Lạt", 5, catalog_caps=(1, 4))
    assert [g.taxonomy.value for g in kept] == ["local_food", "museum", "photo_spot"]


def test_catalog_plan_recomputes_priority_from_validated_evidence():
    groups = [
        _semantic_group("local_food", "default", .5),
        _semantic_group("museum", "explicit", 0) | {"evidence_priorities": [.8, .9]},
    ]
    plan = validate_plan({"groups": groups}, "Huế", 2, catalog_caps=(1, 1))
    assert plan[1].priority == pytest.approx(.98)
    groups[1]["evidence_priorities"] = [.1]
    with pytest.raises(ValueError, match="Evidence priority"):
        validate_plan({"groups": groups}, "Huế", 2, catalog_caps=(1, 1))


@pytest.mark.parametrize(("vector_schema", "embedding_failure", "warning"), [
    (None, None, "embedding_missing"),
    ("extensions", None, None),
    ("extensions", "HTTP 429", "embedding_fallback"),
    ("extensions", "timed out", "embedding_fallback"),
    ("extensions", "HTTP 503", "embedding_fallback"),
    ("extensions", "HTTP 401", None),
])
def test_catalog_queries_deduplicate_and_report_remaining_shortage(
    monkeypatch, vector_schema, embedding_failure, warning,
):
    from contextlib import asynccontextmanager
    from dataclasses import replace
    from ai.agents.recommendation import agent as recommendation

    queries = []
    required = replace(_place(), place_id="required", primary_type="museum")
    avoided = replace(_place(), place_id="avoid", name="Đồi Thông")
    vectors = [[float(i)] * 1024 for i in (1, 2, 3)]

    @asynccontextmanager
    async def embedding_client(settings):
        yield object()

    async def embed(client, settings, texts):
        assert vector_schema is not None
        assert texts == ["Find places for this experience."] * 3
        if embedding_failure:
            raise recommendation.ApplicationError(
                "place_embedding_unavailable", embedding_failure,
                retryable=embedding_failure != "HTTP 401",
            )
        return vectors

    monkeypatch.setattr(recommendation, "embedding_client", embedding_client)
    monkeypatch.setattr(recommendation, "embed_texts", embed)

    class Catalog:
        async def embedding_status(self, city, model):
            return True, vector_schema

        async def fetch_references(self, city, timezone, refs):
            assert refs == ["required", "Doi Thong"]
            return [required, avoided]

        async def fetch_candidates_by_taxonomy(self, city, timezone, taxonomy, **params):
            expected_schema = vector_schema if embedding_failure is None else None
            assert params["embedding"] == (vectors[len(queries)] if expected_schema else None)
            assert params["vector_schema"] == expected_schema
            assert params["limit"] == 9
            assert params["min_rating"] == 3
            assert {"avoid", "required", "external"} <= params["excluded"]
            queries.append(taxonomy)
            if taxonomy == "local_food":
                return []
            if taxonomy == "museum":
                return [replace(_place(), place_id="shared")]
            assert "shared" in params["excluded"]
            return [replace(_place(), place_id=identifier) for identifier in ("shared", "a", "b", "c")]

    groups = validate_plan({"groups": [
        _semantic_group("local_food", "default", .5), _semantic_group("museum", "explicit", .9),
        _semantic_group("photo_spot", "inferred", .6),
    ]}, "Đà Lạt", 3, catalog_caps=(1, 2))
    groups.sort(key=priority_order)
    quotas = allocate_demand(groups, 2, 4)
    agent = GoogleRecommendationAgent(AISettings(), catalog=Catalog())
    request = SimpleNamespace(trip=SimpleNamespace(timezone="Asia/Ho_Chi_Minh"),
        destination=SimpleNamespace(must_visit=["required"], avoid_places=["Doi Thong"]),
        additional_constraints=[])
    days = [_day(date(2026, 11, 14), "08:00", "18:00")]
    warnings = []
    if embedding_failure == "HTTP 401":
        with pytest.raises(recommendation.ApplicationError, match="HTTP 401"):
            asyncio.run(agent._collect_catalog(
                "Đà Lạt", request, days, groups, quotas, {"external"}, warnings,
            ))
        assert queries == []
        return
    matches = asyncio.run(agent._collect_catalog("Đà Lạt", request, days, groups, quotas, {"external"}, warnings))
    scored = [agent._export(match, None, 500, days) for match in matches.values()]
    chosen, adjusted = select(scored, groups, quotas, 20)
    result = agent._result(chosen, adjusted, TripAllowance(0), warnings)
    assert queries == ["museum", "photo_spot", "local_food"]
    assert {p.place_id for p in result} == {"required", "shared", "a", "b", "c"}
    assert result.report.exhausted_groups == ["local_food"]
    assert result.report.exhausted
    assert result.report.warnings == ([warning] if warning else [])


@pytest.mark.parametrize("viewport", [None, ((10, 107), (12, 109))])
def test_agent_b_searches_places_without_geocoding(monkeypatch, viewport):
    from ai.agents.recommendation import agent as recommendation
    monkeypatch.setattr(recommendation, "build_groups", lambda *a, **kw: validate_plan(_plan(), "Đà Lạt", 3))

    class Counter:
        count = 0

        async def reserve(self, *args):
            self.count += 1
            return self.count

    def place(identifier, name, address, latitude=11):
        return {"id": identifier, "displayName": {"text": name},
                "location": {"latitude": latitude, "longitude": 108},
                "formattedAddress": address, "rating": 5}

    local = "1 Nguyễn Trãi, TP. Đà Lạt, Lâm Đồng, Việt Nam"
    outside = "Đường Đà Lạt, Bảo Lộc, Lâm Đồng, Việt Nam"
    requests = []

    def respond(request):
        assert request.method == "POST" and str(request.url) == SEARCH_URL
        assert request.headers["X-Goog-FieldMask"] == FIELD_MASK
        body = json.loads(request.content)
        requests.append(body)
        query = body["textQuery"]
        assert query.endswith(" tại Đà Lạt, Lâm Đồng, Việt Nam")
        assert "locationBias" not in body
        assert ("locationRestriction" in body) == (viewport is not None and "minRating" in body)
        if query.startswith("Chợ"):
            assert "minRating" not in body
            return httpx.Response(200, json={"places": [
                place("outside-market", "Chợ", outside, latitude=13),
                place("market", "Chợ", local),
            ]})
        if body.get("pageToken"):
            assert body["pageToken"] == "page-2"
            return httpx.Response(200, json={"places": [place("museum", "Bảo tàng", local)]})
        if query.startswith("bảo tàng"):
            return httpx.Response(200, json={"places": [
                place("outside", "Bảo tàng", outside, latitude=13),
            ], "nextPageToken": "page-2"})
        prefix, count = ("food", 3) if query.startswith("món ngon") else ("photo", 2)
        return httpx.Response(200, json={"places": [
            place(f"{prefix}-{index}", f"{prefix} {index}", local) for index in range(count)
        ]})

    async def run():
        payload = fixture("trip_request")
        payload["destination"]["must_visit"] = ["Chợ"]
        request = TripRequest.model_validate(payload)
        counter = Counter()
        settings = AISettings(google_maps_api_key="test-key", places_response_cache=False,
                              places_destination_viewport=viewport)
        agent = GoogleRecommendationAgent(settings, counter)
        day = _day(date(2026, 11, 16), "08:00", "11:00")
        day.activity_window = ActivityWindow(
            start={"value": "08:00", "is_hard": True}, end={"value": "11:00", "is_hard": True})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            result = await agent._find(None, client, request, request.destination, [day], 20, set())
        assert {p.place_id for p in result} == {
            "food-0", "food-1", "food-2", "photo-0", "photo-1", "museum", "market"}
        assert next(p for p in result if p.place_id == "market").source.type == "user_requested"
        assert any(b["textQuery"] == "món ngon tại Đà Lạt, Lâm Đồng, Việt Nam" for b in requests)
        first_page = next(b for b in requests if b["textQuery"].startswith("bảo tàng"))
        assert first_page | {"pageToken": "page-2"} in requests
        assert result.report.request_count == counter.count == len(requests)
        assert result.report.request_limit == 2 * len(_plan()["groups"])

    asyncio.run(run())


def test_taxonomy_compares_rank_then_priority_and_retains_prior_assignment():
    groups = {g.taxonomy: g for g in validate_plan(_plan(), "Đà Lạt", 3)}
    museum = groups[Taxonomy.museum]
    food = groups[Taxonomy.local_food]
    place = _place()
    another = map_place({"id": "p2", "displayName": {"text": "Another"},
                         "location": {"latitude": 11, "longitude": 108}}, "Asia/Ho_Chi_Minh")
    pool = {}
    merge_round(pool, [(museum, [another, place]), (food, [place])], {}, groups, lambda p: True)
    assert pool["p1"].taxonomy == food.taxonomy
    merge_round(pool, [(museum, [place])], {}, groups, lambda p: True)
    assert pool["p1"].taxonomy == food.taxonomy
    pool = {}
    merge_round(pool, [(food, [place]), (museum, [place])], {}, groups, lambda p: True)
    assert pool["p1"].taxonomy == museum.taxonomy


def test_classification_validation_discards_foreign_ids():
    entry = {"place_id": "p1", "estimated_duration_minutes": 60, "indoor_outdoor": "indoor",
             "suitable_time_slots": ["morning"], "group_suitability": ["family"],
             "relevance_score": .8, "confidence": .7}
    assert set(validate_classifications({"places": [{"place_id": "other"}, entry]}, {"p1"})) == {"p1"}
    for change in ({"relevance_score": 1.1}, {"confidence": float("nan")},
                   {"estimated_duration_minutes": 0}, {"indoor_outdoor": "maybe"}):
        with pytest.raises(ValueError):
            validate_classifications({"places": [entry | change]}, {"p1"})


def test_limiter_uses_one_shared_reservation_and_warns_on_threshold(caplog):
    class Counter:
        count = 798
        async def reserve(self, now, minute, month, trip_id, trip_limit):
            assert now.utcoffset().total_seconds() == 0 and (minute, month) == (30, 900)
            if self.count >= month:
                return 0
            self.count += 1
            return self.count

    async def execute():
        counter = Counter()
        first = GoogleLimiter(counter, AISettings())
        second = GoogleLimiter(counter, AISettings())
        allowance = TripAllowance(2)
        assert await allowance.acquire(first)
        assert await allowance.acquire(second)
        assert not await allowance.acquire(first)
        assert allowance.used == 2 and allowance.exhausted
        assert counter.count == 800
        counter.count = 899
        final = TripAllowance(2)
        assert await final.acquire(first)
        assert not await final.acquire(second)
        assert final.used == 1 and final.exhausted
        assert not (await first.acquire()).allowed

    asyncio.run(execute())
    assert caplog.text.count("monthly usage reached 800") == 1
