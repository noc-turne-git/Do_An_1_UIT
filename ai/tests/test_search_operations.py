import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID
import httpx
import pytest

from ai.agents.budget.contracts import BudgetDiagnostic, Group, Unit
from ai.agents.destination.catalog import area_key
from ai.agents.recommendation.agent import (
    GoogleRecommendationAgent, RecommendationResult, initial_recommendation,
)
from ai.agents.recommendation.contracts import GooglePlace
from ai.agents.recommendation.scoring import popularity
from ai.agents.recommendation.selection import variety_cap
from ai.config import AISettings
from ai.workflows.planning.budget_interactions import (
    apply_budget_answer, budget_questions, discard_stale_price_facts, effective_budget_facts,
)
from ai.workflows.planning.candidate_pool import merge_candidates
from ai.schemas.interaction_contracts import (
    ConfirmedBudgetFacts, InteractionAnswer, SearchArea, SearchPurpose, SearchUsage,
    SupplementalSearchRequest, TargetOutcome,
)
from ai.workflows.planning.search_progress import TargetMetrics, assess_progress, target_metrics
from ai.workflows.planning.search_quota import SearchLimits, reserve_search
from ai.workflows.planning.search_targets import build_search_targets, solver_search_targets, supply_gap_targets
from ai.planning.place_references import match_place_references
from test_budget_acceptance import input_for, place, price_row, run, snapshot
from test_interaction_contracts import batch_payload
from shared.contracts import RecommendationReport
from test_planning_handoff import candidate
from shared.contracts import MealWindow, SpecialHours


ID = UUID(int=1)


def test_ids_aliases_and_conflicts_are_canonical():
    canonical = candidate("catalog-a").model_copy(update={"google_place_id": "external-a", "name": "Twin"})
    duplicate = candidate("alias-a").model_copy(update={"google_place_id": "external-a", "name": "Twin"})
    conflict = candidate("catalog-a").model_copy(update={"google_place_id": "different", "name": "Changed"})
    other = candidate("catalog-b").model_copy(update={"name": "Twin"})
    resolution = match_place_references(["twin", "catalog-b", "external-a"], [canonical, other])
    assert resolution == {"twin": ["catalog-a", "catalog-b"], "catalog-b": ["catalog-b"], "external-a": ["catalog-a"]}
    merged = merge_candidates([canonical], [duplicate, conflict, other], max_pool=2, max_new=1)
    assert merged.candidates == [canonical, other]
    assert merged.aliases == {"alias-a": "catalog-a"}
    assert merged.rejected_ids == ["catalog-a"]
    assert merged.duplicate_count == 1


def test_pool_cap_keeps_confirmed_must_and_coverage_and_discards_avoid():
    base = [candidate("coverage", .6), candidate("unneeded", 1.1)]
    delta = [candidate("must", .5), candidate("avoid", 1.1)]
    merged = merge_candidates(base, delta, max_new=1, max_pool=2, must_ids={"must"},
                              coverage_ids={"coverage"}, avoid_refs=["avoid"])
    assert [item.place_id for item in merged.candidates] == ["coverage", "must"]
    assert merged.evicted_ids == ["unneeded"]
    assert merged.rejected_ids == ["avoid"]


def test_legacy_b_adapter_only_uses_structured_report_fields_as_evidence():
    report = RecommendationReport(exhausted=True, request_count=2, request_limit=2, pool_size=3,
                                  quotas={"museum": 3}, exhausted_groups=["museum"],
                                  warnings=["scope appears invalid", "must visit mentioned in a warning"])
    result = initial_recommendation(RecommendationResult([], report))
    assert result.report == report
    assert [issue.code for issue in result.issues] == ["EMPTY_POOL", "TAXONOMY_SHORTAGE", "PROVIDER_QUOTA"]


def test_quota_holds_ambiguous_attempt_and_preserves_workflow_cap_across_edits(batch_payload):
    batch = SupplementalSearchRequest.model_validate(batch_payload)
    target, = batch.targets
    usage = SearchUsage(catalog_queries=2)
    limits = SearchLimits(batches_per_workflow=2, catalog_queries_per_workflow=3)
    first = reserve_search(limits, [], 0, [target], capability=usage)
    second = reserve_search(limits, [first], 1, [target], capability=usage)
    assert first.allowance.catalog_queries_remaining == 2
    assert second.allowance.catalog_queries_remaining == 1
    assert reserve_search(limits, [first, second], 2, [target], capability=usage) is None
    settled = first.model_copy(update={"state": "committed", "usage": SearchUsage(catalog_queries=1)})
    assert reserve_search(limits, [settled], 1, [target], capability=usage).allowance.catalog_queries_remaining == 2


def test_optional_reference_has_a_single_workflow_allowance(batch_payload):
    target, = SupplementalSearchRequest.model_validate(batch_payload).targets
    optional = target.model_copy(update={"purpose": SearchPurpose.WITHIN_REFERENCE, "required": False})
    usage = SearchUsage(catalog_queries=1)
    limits = SearchLimits()
    consumed = reserve_search(limits, [], 0, [optional], capability=usage)
    assert consumed.optional
    assert reserve_search(limits, [consumed], 1, [optional], capability=usage) is None
    assert reserve_search(limits, [consumed], 1, [target], capability=usage) is not None


def test_supply_gaps_become_one_search_per_revision(snapshot, batch_payload):
    museum = place("museum")
    data = input_for(museum, amount=50_000_000, includes=("tickets", "food"))
    evaluation, _ = run(snapshot, data, [price_row(museum)])
    area = SupplementalSearchRequest.model_validate(batch_payload).targets[0].area
    supported = {(SearchPurpose.SUPPLY_GAP, role) for role in ("activities", "lunch")}
    found = {item.target.role: item for item in supply_gap_targets(evaluation, data, area, 0, supported)}
    assert set(found) == {"activities", "lunch"} and all(item.supported for item in found.values())
    visits = found["activities"].target
    assert visits.price_range_vnd.min > 0 and visits.comparison_unit and "museum" in visits.excluded_place_ids
    assert supply_gap_targets(evaluation, data, area, 0, set()) == []
    ranked = supply_gap_targets(evaluation, data, area, 0, supported, limit=1)
    gaps = [gap for gap in evaluation.supply_gaps if gap.shortfall_group_vnd and gap.role in {"visit", "lunch"}]
    largest = max(gaps, key=lambda gap: gap.shortfall_group_vnd).role
    assert [item.target.role for item in ranked] == ["activities" if largest == "visit" else largest]

    limits, usage = SearchLimits(), SearchUsage(catalog_queries=3)
    first = reserve_search(limits, [], 0, [visits], capability=usage)
    assert first.supply_gap and reserve_search(limits, [first], 0, [visits], capability=usage) is None
    assert reserve_search(limits, [first], 1, [visits], capability=usage) is not None
    # The required searches of this revision keep their own allowance.
    required, = SupplementalSearchRequest.model_validate(batch_payload).targets
    regular = reserve_search(limits, [first], 0, [required], capability=usage)
    assert reserve_search(limits, [first, regular], 0, [required], capability=usage) is not None


def test_gap_search_skips_boats_varies_types_and_keeps_the_pool_scale(batch_payload):
    prototype = candidate("base")

    def row(key, kind, rating, **fields):
        return GooglePlace(**{**dict(
            place_id=key, name=key, location=prototype.location, types=("theme_park_entertainment",),
            primary_type="theme_park_entertainment", business_status=None, rating=rating, user_rating_count=100,
            opening_hours=prototype.opening_hours, hours_known=False, always_open=True, price_level=None,
            taxonomy_tags=("theme_park_entertainment",), price_record_present=True, experience_type=kind), **fields})

    rows = [row("boat", "island", 4.9, types=("island",)), *(row(f"park-{i}", "theme_park", 4.8) for i in range(3)),
            row("zoo", "wildlife", 4.1)]
    catalog = SimpleNamespace(fetch_gap_candidates=AsyncMock(return_value=rows))
    agent = GoogleRecommendationAgent(AISettings(_env_file=None), catalog=catalog)
    template = batch_payload["targets"][0]
    template["area"]["area_id"] = area_key(batch_payload["destination"].selected_region.city)
    batch_payload["request"]["trip"]["timezone"] = "Asia/Ho_Chi_Minh"
    batch_payload["request"]["additional_constraints"] = []
    batch_payload["popularity_cap"] = 1e6
    batch_payload["quota"]["max_new_candidates"] = 3
    batch_payload["targets"] = [dict(
        target_id="gap", purpose="SUPPLY_GAP", role="activities", group="SIGHTSEEING", requested_count=3, required=False,
        area=template["area"], price_range_vnd={"min": 300000, "max": 900000}, comparison_unit="VND_PER_PERSON_VISIT")]
    result = asyncio.run(agent.search_supplemental(SupplementalSearchRequest.model_validate(batch_payload)))
    assert variety_cap(len(batch_payload["time_constraints"]["days"])) == 2
    assert [p.place_id for p in result.candidates] == ["park-0", "park-1", "zoo"]
    assert all(p.recommendation.score.popularity == pytest.approx(popularity(100, 1e6)) for p in result.candidates)
    assert catalog.fetch_gap_candidates.await_args.kwargs["price_range"].min == 300000


def test_new_ids_alone_do_not_improve_exact_slot(batch_payload):
    target, = SupplementalSearchRequest.model_validate(batch_payload).targets
    outcome = TargetOutcome(target_id=target.target_id, status="FOUND", place_ids=["outside-slot"])
    unchanged = TargetMetrics(eligible=1)
    assert assess_progress(target, outcome, ["outside-slot"], unchanged, unchanged) == "NO_PROGRESS"
    assert assess_progress(target, outcome, ["outside-slot"], unchanged, TargetMetrics(eligible=2)) == "PROGRESSED"
    assert assess_progress(target, outcome, [], unchanged, TargetMetrics(eligible=2)) == "NO_PROGRESS"


def test_catalog_mixed_targets_cap_and_read_only_call(batch_payload):
    prototype = candidate("new")
    row = GooglePlace(
        place_id=prototype.place_id, name=prototype.name, location=prototype.location, types=("local_food",),
        primary_type="local_food", business_status=None, rating=4.0, user_rating_count=12,
        opening_hours=prototype.opening_hours, hours_known=False, always_open=False, price_level=None,
        taxonomy_tags=("local_food",), price_record_present=True,
    )
    catalog = SimpleNamespace(fetch_supplemental_candidates=AsyncMock(return_value=[row]))
    agent = GoogleRecommendationAgent(AISettings(), catalog=catalog)
    template = batch_payload["targets"][0]
    template["area"]["area_id"] = area_key(batch_payload["destination"].selected_region.city)
    batch_payload["request"]["trip"]["timezone"] = "Asia/Ho_Chi_Minh"
    batch_payload["request"]["additional_constraints"] = []
    batch_payload["targets"] = [
        template | {"purpose": "PRICED_ALTERNATIVE", "requested_count": 2},
        template | {"target_id": "night", "role": "night"},
        template | {"target_id": "other", "role": "dinner"},
    ]
    batch = SupplementalSearchRequest.model_validate(batch_payload)
    result = asyncio.run(agent.search_supplemental(batch))
    assert [outcome.status for outcome in result.outcomes] == ["PARTIAL", "UNSUPPORTED", "QUOTA_EXHAUSTED"]
    assert result.outcomes[0].price_evidence == {"new": "CATALOG_RECORD_PRESENT"}
    assert result.usage == SearchUsage(catalog_queries=1)
    assert catalog.fetch_supplemental_candidates.await_args.kwargs["prefer_price"] is True


def test_solver_meal_shortage_search_filters_by_evidence_and_full_duration(batch_payload):
    from datetime import date

    times = batch_payload["time_constraints"]
    day = times["days"][0]
    meal_date = date.fromisoformat(day["date"])
    day["meal_windows"] = [MealWindow(type="lunch", start="11:30", end="13:00",
                                      duration_minutes=40, required=True).model_dump()]
    template = batch_payload["targets"][0]
    template["area"]["area_id"] = area_key(batch_payload["destination"].selected_region.city)
    batch_payload["request"]["trip"]["timezone"] = "Asia/Ho_Chi_Minh"
    batch_payload["request"]["additional_constraints"] = []
    batch_payload["targets"] = [template | {
        "role": "lunch", "date": meal_date, "window_minutes": [690, 780],
        "requested_count": 1, "diagnostic_keys": ["meal_provider_missing"],
    }]
    prototype = candidate("lunch")
    from shared.contracts import WeeklyHours

    def row(key, close):
        hours = prototype.opening_hours.model_copy(update={
            "weekly_schedule": [WeeklyHours(weekday=meal_date.isoweekday(), open="11:30",
                                             close=close, is_closed=False)],
            "special_hours": [],
        })
        return GooglePlace(place_id=key, name=key, location=prototype.location, types=("local_food",),
                           primary_type="local_food", business_status=None, rating=4.0, user_rating_count=12,
                           opening_hours=hours, hours_known=True, always_open=False, price_level=None,
                           supported_meals=("lunch",), taxonomy_tags=("local_food",), price_record_present=True)

    query = AsyncMock(return_value=[row("too-short", "12:00"), row("fits-slot", "13:00")])
    agent = GoogleRecommendationAgent(AISettings(), catalog=SimpleNamespace(fetch_supplemental_candidates=query))
    result = asyncio.run(agent.search_supplemental(SupplementalSearchRequest.model_validate(batch_payload)))
    assert [p.place_id for p in result.candidates] == ["fits-slot"]
    assert result.usage.catalog_queries == 1
    assert result.outcomes[0].price_evidence == {"fits-slot": "CATALOG_RECORD_PRESENT"}


def test_solver_interest_shortage_uses_the_bound_daily_taxonomy(batch_payload):
    from shared.contracts import InterestConstraint

    batch = SupplementalSearchRequest.model_validate(batch_payload)
    day = batch.time_constraints.days[0]
    day.preferences = [InterestConstraint(value="Interest label", taxonomy_ids=["museum"], is_hard=True)]
    itinerary = SimpleNamespace(diagnostics=SimpleNamespace(unsatisfied_constraints=[
        f"interest_provider_missing: day {day.day} interest Interest label needs 1 providers or slots, at most 0 can be used",
        "feature_provider_missing: feature unsupported needs 1 providers or slots, at most 0 can be used",
    ]))
    opportunity, = solver_search_targets(
        itinerary, batch.time_constraints, [candidate("already-present")], batch.targets[0].area,
        batch.input_revision, {(SearchPurpose.COVERAGE, "museum")},
    )
    assert opportunity.supported
    assert opportunity.target.role == "museum"
    assert opportunity.target.date == day.date
    assert opportunity.target.excluded_place_ids == ["already-present"]


def test_google_supplement_charges_shared_limiter_without_an_unfunded_retry(batch_payload, monkeypatch):
    from ai.agents.recommendation import supplemental

    city = batch_payload["destination"].selected_region.city
    batch_payload["request"]["trip"]["timezone"] = "Asia/Ho_Chi_Minh"
    batch_payload["request"]["additional_constraints"] = []
    batch_payload["targets"][0]["area"]["area_id"] = area_key(city)
    batch_payload["quota"].update(provider_attempts_remaining=1, catalog_queries_remaining=0)
    batch = SupplementalSearchRequest.model_validate(batch_payload | {"trip_id": ID, "provider_trip_limit": 5})
    counter = SimpleNamespace(reserve=AsyncMock(return_value=1))
    settings = AISettings(google_maps_api_key="mock-key")
    agent = GoogleRecommendationAgent(settings, counter)
    outbound = []

    def response(request):
        outbound.append(request)
        return httpx.Response(200, json={"places": [{
            "id": "google-supplement", "displayName": {"text": "Meal"},
            "location": {"latitude": 11.9, "longitude": 108.4},
            "formattedAddress": f"Fixture, {city}, Việt Nam", "types": ["restaurant"],
        }]})

    actual_client = httpx.AsyncClient
    monkeypatch.setattr(supplemental.httpx, "AsyncClient", lambda **_: actual_client(transport=httpx.MockTransport(response)))
    result = asyncio.run(agent.search_supplemental(batch))
    assert result.usage == SearchUsage(provider_attempts=1)
    assert result.outcomes[0].price_evidence == {"google-supplement": "NOT_OBSERVED"}
    assert counter.reserve.await_args.args[-2:] == (str(ID), 5)
    assert len(outbound) == 1


def test_real_c_output_maps_conditional_price_fact_and_target(snapshot):
    item = place("must-meal", "restaurant", must=True)
    data = input_for(item, amount=500_000, includes=("food",))
    rows = [price_row(item, low=40_000, scope="main_dish_meal", unit=Unit.MEAL, requires_conditions=True)]
    # A direct tariff with conditions needs a confirmation before it is used.
    rows[0].price["agent_c_budget"]["resolution"]["route"] = "DIRECT"
    evaluation, _ = run(snapshot, data, rows)
    questions = budget_questions(ID, 0, evaluation, data)
    issued = next(draft.question for draft in questions if draft.question.issue == "PRICE_FACTS")
    evidence = issued.evidence
    response = InteractionAnswer(
        question_id=issued.question_id, expected_input_revision=0,
        action={"kind": "confirm_price_facts", "place_id": item.place_id,
                "tariff_fingerprint": evidence.tariff_fingerprint,
                "selection": {"service_scope": "main_dish_meal", "conditions_confirmed": True}},
    )
    updated, facts = apply_budget_answer(response, issued, data, evaluation, ConfirmedBudgetFacts(), ID)
    assert updated == data.request
    effective = effective_budget_facts(facts, data.request, data.time_constraints, data.destination, data.places)
    fresh = type(data).model_validate(data.model_dump() | effective)
    after, _ = run(snapshot, fresh, rows)
    assert after.places[0].price_min == 40_000
    assert after.places[0].price_source == "SUPABASE"
    changed = [price_row(item, low=41_000, scope="main_dish_meal", unit=Unit.MEAL, requires_conditions=True)]
    refreshed, _ = run(snapshot, fresh, changed)
    assert discard_stale_price_facts(facts, refreshed, effective["price_selections"]) == [item.place_id]
    assert item.place_id not in facts.price_selections
    area = SearchArea(destination_artifact_id=ID, area_id="fixture", region=data.destination.selected_region,
                      timezone="Asia/Ho_Chi_Minh")
    targets = build_search_targets(evaluation, data, area, 0, {(SearchPurpose.RECHECK_SAME_PLACE, "must_visit")})
    assert any(item.target.group == Group.FOOD and item.target.same_place_id == "must-meal" for item in targets)


@pytest.mark.parametrize("amount", [100_000, 99_999])
def test_verified_shared_pass_updates_both_places_and_counts_once(snapshot, amount):
    first, second = place("museum-a", must=True), place("museum-b", must=True)
    data = input_for(first, second, amount=amount, adults=1)
    rows = [price_row(item, low=100_000, shared_cost_key="museum-pass") for item in (first, second)]
    before, _ = run(snapshot, data, rows)
    issued = next(draft.question for draft in budget_questions(ID, 0, before, data)
                  if any(option.option_id == "confirm_shared_pass" for option in draft.question.options))
    option = next(option for option in issued.options if option.option_id == "confirm_shared_pass")
    answer = InteractionAnswer(question_id=issued.question_id, expected_input_revision=0,
                               action=option.action, option_id=option.option_id)
    request, facts = apply_budget_answer(answer, issued, data, before, ConfirmedBudgetFacts(), ID)
    effective = effective_budget_facts(facts, request, data.time_constraints, data.destination, data.places)
    after, handoff = run(snapshot, type(data).model_validate(data.model_dump() | effective), rows)
    assert set(effective["price_selections"]) == {"museum-a", "museum-b"}
    assert [item.shared_cost_key for item in after.places] == ["museum-pass", "museum-pass"]
    assert after.required_cost.confirmed_min_vnd == 100_000
    assert ("must_visit_minimum_above_allowed_budget" in handoff.conflicts) is (amount == 99_999)


def test_optional_unpriced_meal_does_not_repeat_search_when_covered(snapshot):
    meal, optional = place("main", "restaurant"), place("unpriced", "restaurant")
    data = input_for(meal, optional, includes=("food",))
    meal.supported_meals = ["lunch", "dinner"]
    optional.supported_meals = ["lunch", "dinner"]
    data.time_constraints.days[0].meal_windows = [
        MealWindow(type="breakfast", start="09:00", end="10:00", duration_minutes=30, required=True),
        MealWindow(type="lunch", start="11:30", end="13:30", duration_minutes=30, required=True)]
    evaluation, _ = run(snapshot, data, [price_row(meal, scope="main_dish_meal", unit=Unit.MEAL)])
    area = SearchArea(destination_artifact_id=ID, area_id="fixture", region=data.destination.selected_region,
                      timezone="Asia/Ho_Chi_Minh")
    targets = build_search_targets(evaluation, data, area, 0, set())
    assert any(t.target.role == "breakfast" and t.target.required for t in targets)
    assert not any(t.target.role == "meal" and t.target.purpose == SearchPurpose.PRICED_ALTERNATIVE
                   for t in targets)


@pytest.mark.parametrize("dated", [False, True])
@pytest.mark.parametrize("code,purpose", [
    ("MISSING_CANDIDATES", SearchPurpose.COVERAGE),
    ("PRICE_UNAVAILABLE", SearchPurpose.PRICED_ALTERNATIVE),
    ("REFERENCE_OVERRUN_RISK", SearchPurpose.WITHIN_REFERENCE),
])
def test_search_targets_support_duration_only_trips(snapshot, batch_payload, dated, code, purpose):
    data = input_for(place("meal", "restaurant"), includes=("food",))
    if not dated:
        data.request.trip.start_date = data.request.trip.end_date = None
        for day in data.time_constraints.days:
            day.date = None
    evaluation, _ = run(snapshot, data)
    reference = next(ref for ref in evaluation.trip_budget.references if ref.role == "lunch")
    diagnostic = BudgetDiagnostic(
        code=code, severity="WARNING", required=False, group=Group.FOOD, role="lunch",
        date=data.time_constraints.days[0].date, window_minutes=(690, 750),
        missing_slots=1, reference_vnd=reference.reference_budget,
    )
    evaluation = evaluation.model_copy(update={"diagnostics": [diagnostic]})
    before = evaluation.model_dump(mode="json"), data.model_dump(mode="json")
    area = SearchArea(destination_artifact_id=ID, area_id="fixture", region=data.destination.selected_region,
                      timezone="Asia/Ho_Chi_Minh")

    opportunity, = build_search_targets(evaluation, data, area, 0, {(purpose, "lunch")})
    target = opportunity.target
    batch = SupplementalSearchRequest.model_validate(batch_payload | {
        "request": data.request, "destination": data.destination, "time_constraints": data.time_constraints,
        "targets": [target],
    })

    assert opportunity.supported and target.purpose == purpose
    assert target.date == diagnostic.date
    assert target.window_minutes == ((690, 750) if dated else None)
    assert target.requested_count == 1
    assert target.excluded_place_ids == ["meal"]
    if purpose == SearchPurpose.WITHIN_REFERENCE:
        assert (target.reference_vnd, target.comparison_unit) == (reference.reference_budget, reference.price_unit)
    assert SupplementalSearchRequest.model_validate_json(batch.model_dump_json()) == batch
    assert (evaluation.model_dump(mode="json"), data.model_dump(mode="json")) == before


@pytest.mark.parametrize(("service_minutes", "lunch_purpose"), [
    (45, SearchPurpose.PRICED_ALTERNATIVE),
    (90, SearchPurpose.COVERAGE),
])
def test_targets_distinguish_unknown_lunch_and_distinct_trip_coverage(snapshot, service_minutes, lunch_purpose):
    museum = place("museum")
    meal = place("meal", "restaurant")
    meal.visit_duration = meal.visit_duration.model_copy(update={
        "min_minutes": service_minutes, "typical_minutes": service_minutes, "max_minutes": service_minutes,
    })
    data = input_for(museum, meal, includes=("tickets", "food"))
    for day in data.time_constraints.days[:2]:
        day.target_activity_count.min.value = 1
        day.target_activity_count.min.is_hard = True
    first, second, *_ = data.time_constraints.days
    first.meal_windows = [MealWindow(type="lunch", start="11:30", end="12:30",
                                    duration_minutes=30, required=True)]
    museum.opening_hours.special_hours = [SpecialHours(date=second.date, open=None, close=None, is_closed=True)]
    before, _ = run(snapshot, data, [price_row(museum)])
    area = SearchArea(destination_artifact_id=ID, area_id="fixture", region=data.destination.selected_region,
                      timezone="Asia/Ho_Chi_Minh")
    capabilities = {(SearchPurpose.COVERAGE, "activities"), (SearchPurpose.COVERAGE, "lunch"),
                    (SearchPurpose.PRICED_ALTERNATIVE, "lunch")}
    targets = [item.target for item in build_search_targets(before, data, area, 0, capabilities) if item.supported]
    lunch = next(target for target in targets if target.role == "lunch" and target.required)
    second_day = next(target for target in targets if target.date == second.date and target.role == "activities")
    assert lunch.purpose == lunch_purpose
    assert (lunch.date, lunch.window_minutes, lunch.requested_count) == (first.date, (690, 750), 1)
    assert second_day.requested_count == 1
    assert not any(target.date is None and target.role == "activities" for target in targets)
    assert target_metrics(second_day, before, data.time_constraints).eligible == 0
    replacement = place("another-museum")
    data.places.append(replacement)
    after, _ = run(snapshot, data, [price_row(museum), price_row(replacement)])
    assert target_metrics(second_day, after, data.time_constraints).eligible == 1


def test_trip_coverage_requires_distinct_visits_when_no_meal_supplies_the_minimum(snapshot):
    museum = place("museum")
    data = input_for(museum, includes=("tickets",))
    for day in data.time_constraints.days[:2]:
        day.target_activity_count.min.value = 1
        day.target_activity_count.min.is_hard = True
        day.meal_windows = []
    area = SearchArea(destination_artifact_id=ID, area_id="fixture", region=data.destination.selected_region,
                      timezone="Asia/Ho_Chi_Minh")
    capabilities = {(SearchPurpose.COVERAGE, "activities")}
    before, _ = run(snapshot, data, [price_row(museum)])
    target, = [item.target for item in build_search_targets(before, data, area, 0, capabilities)
               if item.supported and item.target.required and item.target.role == "activities"]
    assert target.date is None and target.requested_count == 1
    assert target_metrics(target, before, data.time_constraints).eligible == 1
    replacement = place("another-museum")
    data.places.append(replacement)
    after, _ = run(snapshot, data, [price_row(museum), price_row(replacement)])
    assert target_metrics(target, after, data.time_constraints).eligible == 2
