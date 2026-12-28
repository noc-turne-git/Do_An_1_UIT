from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai.agents.budget.contracts import BudgetDiagnostic, PriceSelection, PriceTripContext, PublishedPrice, Unit
from ai.agents.budget.demand import day_limits, normalize_input
from ai.agents.budget.prices import resolve_published_price
from ai.agents.budget.price_rules import price_rules
from ai.agents.budget.published_conditions import monument_applicable
from ai.workflows.planning.budget_interactions import apply_budget_answer, budget_questions
from ai.workflows.planning.graph_workflow import LangGraphOrchestrator
from ai.schemas.interaction_contracts import ConfirmedBudgetFacts, InteractionAnswer
from test_budget_acceptance import input_for, place, price_row, run
from test_budget_agent import make_input
from test_budget_prices import published_payload, snapshot


def reviewed(**rate):
    payload = published_payload(**rate)
    return payload | {"dataset_sha256": price_rules().evidence_version}


def trip(**changes):
    return PriceTripContext.model_validate({
        "adults": 2, "children": 0, "children_ages": (), "party_size": 2,
        "dates": (date(2026, 12, 22),), "nights": 0, "destination_city": "Huế",
        "destination_province": None, "activity_windows": ((480, 1080),),
    } | changes)


def test_date_effective_tariff_is_not_confirmed_for_an_undated_trip():
    published = SimpleNamespace(dataset_sha256=price_rules().evidence_version)
    assert monument_applicable(published, PriceSelection(trip=trip(dates=(date(2026, 12, 22),))))
    assert not monument_applicable(published, PriceSelection(trip=trip(dates=(None,))))


def resolve(payload, *, place="fixture", role="museum", unit=Unit.VISIT, context=None, **selection):
    facts = context or trip()
    return resolve_published_price(
        PublishedPrice.model_validate(payload), place, role, unit, PriceSelection(trip=facts, **selection),
        facts.children, facts.party_size,
    )


@pytest.mark.parametrize("children,usable", [(0, True), (1, True), (None, False)])
def test_adult_budget_estimate_requires_known_audience(children, usable):
    payload = reviewed(requires_conditions=True)
    price = resolve(payload, role="meal", unit=Unit.MEAL, context=trip(children=children))
    assert (price.price_min is not None) == usable
    if usable:
        assert price.published_price.model_dump() == payload
        assert price.price_status == "ESTIMATED" and price.confidence == .5
        assert "published_standard_adult_estimate" in price.warnings


@pytest.mark.parametrize("scope", ["open_nature_access", "public_park_or_lakeside"])
def test_public_access_is_free_for_family_and_scoped_to_public_path(scope):
    payload = reviewed(min_vnd=0, max_vnd=0, unit=Unit.VISIT, service_scope=scope,
                       price_status="ESTIMATED_FREE", requires_conditions=True)
    assert resolve(payload, context=trip(children=1, party_size=3)).price_min == 0
    assert resolve(payload, service_scope="guided_tour").price_min is None


def test_seafood_cost_defaults_to_trip_party_size():
    payload = reviewed(service_scope="shared_seafood_meal", requires_conditions=True)
    price = resolve(payload, role="meal", unit=Unit.MEAL)
    assert price.price_min == 40000
    assert "meal_attendees_default_trip_party" in price.warnings
    assert price.price_status == "ESTIMATED"
    assert price.published_price.model_dump() == payload
    assert resolve(payload, role="meal", unit=Unit.MEAL, context=trip(adults=3, party_size=3)).price_min == 40000
    partial = resolve(payload, role="meal", unit=Unit.MEAL, calculation_inputs={"actual_attendees": 1})
    assert partial.price_min == 20000
    assert "meal_attendees_default_trip_party" not in partial.warnings
    assert resolve(payload, role="meal", unit=Unit.MEAL,
                   calculation_inputs={"actual_attendees": 3}).price_min is None


def ha_long_tariff():
    payload = reviewed(unit=Unit.VISIT, service_scope="admission", requires_conditions=True, confidence="MEDIUM")
    payload["resolution"].update(route="MATCH_SOURCE_TARIFF", conditional_rates=[
        {"min_vnd": value, "max_vnd": value, "price_status": "ESTIMATED", "currency": "VND",
         "unit": Unit.VISIT, "conditions": [condition], "source_urls": ["https://example.com/tariff"]}
        for value, condition in [(10000, "Vé trẻ 7–16 tuổi hoặc học sinh phổ thông theo biểu phí"),
                                 (20000, "Vé sinh viên"), (40000, "Vé người lớn")]
    ])
    return payload


def test_tariff_uses_child_age_and_preserves_sources():
    payload = ha_long_tariff()
    args = {"place": "curated-ha_long-616120fea2a1"}
    family = trip(children=1, children_ages=(10,), party_size=3)
    price = resolve(payload, context=family, **args)
    assert (price.price_min, price.price_max, price.confidence) == (30000, 30000, .7)
    assert price.conditions == ["Vé người lớn", "Vé trẻ 7–16 tuổi hoặc học sinh phổ thông theo biểu phí"]
    assert resolve(payload, context=trip(children=1, party_size=3), **args).price_min is None
    assert resolve(payload, context=trip(children=1, children_ages=(5,), party_size=3), **args).price_min is None


def test_reviewed_tariff_question_requests_ages_and_preserves_price_evidence(snapshot):
    museum = place("curated-ha_long-616120fea2a1", must=True)
    data = input_for(museum, adults=2, amount=500_000)
    data.request.travelers.children = 1
    row = price_row(museum)
    row.price["agent_c_budget"] = ha_long_tariff()
    before, _ = run(snapshot, data, [row])
    assert before.places[0].price_min is None
    question, = [draft.question for draft in budget_questions(uuid4(), 0, before, data)
                 if draft.question.issue == "PRICE_FACTS"]
    assert question.fields == ["travelers.children_ages"]
    assert not any(option.action.kind == "confirm_price_facts" for option in question.options)
    answer = InteractionAnswer(question_id=question.question_id, expected_input_revision=0, action={
        "kind": "confirm_request_patch",
        "changes": [{"field": "travelers.children_ages", "previous": data.request.travelers.children_ages, "value": [10]}],
    })
    request, facts = apply_budget_answer(answer, question, data, before, ConfirmedBudgetFacts(), uuid4())
    assert not facts.price_selections
    assert request.meta.field_sources["travelers.children_ages"] == "user"
    after, handoff = run(snapshot, data.model_copy(update={"request": request}), [row])
    fare, = after.places
    assert (fare.price_min, fare.booking_total_vnd, fare.confidence) == (30_000, 90_000, .7)
    assert fare.source_urls == ["https://example.com/tariff"]
    assert handoff.budget_evaluation.places[0] == fare


def test_unconfirmed_lakeside_estimate_does_not_ask_for_child_ages(snapshot):
    lake = place("curated-da_lat-b60b30307a25", must=True)
    data = input_for(lake, adults=2, amount=500_000)
    data.request.travelers.children = 1
    row = price_row(lake)
    row.price["agent_c_budget"] = reviewed(
        min_vnd=0, max_vnd=30_000, unit=Unit.VISIT, service_scope="open_nature_access",
        price_status="ESTIMATED", requires_conditions=True,
    )
    evaluation, _ = run(snapshot, data, [row])
    fare, = evaluation.places
    assert (fare.price_min, fare.price_max) == (0, 30_000)
    assert "child_fare_estimated_from_adult" in fare.warnings
    assert not [draft for draft in budget_questions(uuid4(), 0, evaluation, data)
                if "travelers.children_ages" in draft.question.fields]


def test_child_tariff_needs_a_resolvable_fare(snapshot):
    museum = place("curated-ha_long-616120fea2a1", must=True)
    data = input_for(museum, adults=2, amount=500_000)
    data.request.travelers.children = 1
    row = price_row(museum)
    payload = ha_long_tariff()
    payload["resolution"]["conditional_rates"].pop(0)
    row.price["agent_c_budget"] = payload
    evaluation, _ = run(snapshot, data, [row])
    assert "published_child_ages_required" not in evaluation.places[0].warnings
    assert not [draft for draft in budget_questions(uuid4(), 0, evaluation, data)
                if "travelers.children_ages" in draft.question.fields]


@pytest.mark.parametrize('children,ages', [(None, []), (0, []), (1, [10])])
def test_budget_does_not_ask_for_ages_without_a_known_missing_age(snapshot, children, ages):
    restaurant = place('restaurant', 'restaurant')
    data = input_for(restaurant, includes=('food',))
    data.request.travelers.children = children
    data.request.travelers.children_ages = ages
    row = price_row(restaurant)
    row.price['agent_c_budget'] = reviewed(requires_conditions=True)
    evaluation, _ = run(snapshot, data, [row])
    evaluation.diagnostics = [BudgetDiagnostic(
        code='PRICE_UNAVAILABLE', severity='WARNING', required=False, place_ids=[restaurant.place_id],
        facts_to_confirm=['children_ages', 'tariff_audience'],
    )]

    assert not budget_questions(uuid4(), 0, evaluation, data)


def test_garden_does_not_request_an_index_absent_from_the_catalog(snapshot):
    garden = place("garden")
    data = input_for(garden, adults=2, amount=500_000)
    row = price_row(garden)
    row.price["agent_c_budget"] = reviewed(
        unit=Unit.VISIT, service_scope="scenic_garden_admission", requires_conditions=True,
        conditions="Một lượt ngắm cảnh/chụp ảnh cơ bản của người lớn, tách thuê đồ, đồ uống gọi thêm và xe đưa đón.",
    )
    evaluation, _ = run(snapshot, data, [row])
    evaluation.diagnostics = [BudgetDiagnostic(
        code="PRICE_UNAVAILABLE", severity="WARNING", required=False, place_ids=[garden.place_id],
        facts_to_confirm=["rate_index", "service_scope"],
    )]
    assert budget_questions(uuid4(), 0, evaluation, data) == []


def test_known_child_age_prices_the_meal_without_another_question(snapshot):
    meal = place('family-meal', category='local_food')
    data = input_for(meal, adults=2, amount=500_000, nights=0, includes=('food',))
    data.request.travelers.children = 1
    data.request.travelers.children_ages = [8]
    row = price_row(meal)
    row.price['agent_c_budget'] = reviewed(unit=Unit.MEAL, service_scope='main_dish_meal', requires_conditions=True)
    evaluation, _ = run(snapshot, data, [row])
    assert evaluation.places[0].price_min == 40_000
    assert not [q for q in budget_questions(uuid4(), 0, evaluation, data) if q.question.issue == 'PRICE_FACTS']
    assert data.request.travelers.children_ages == [8]


def test_missing_source_tariff_is_a_catalog_gap_not_a_question_for_an_impossible_index(snapshot):
    garden = place('garden-with-missing-tariff')
    data = input_for(garden, adults=2, amount=500_000, nights=0)
    row = price_row(garden)
    payload = reviewed(unit=Unit.VISIT, service_scope='scenic_garden_admission', requires_conditions=True)
    payload['resolution']['route'] = 'MATCH_SOURCE_TARIFF'
    assert payload['resolution']['conditional_rates'] == []
    published = PublishedPrice.model_validate(payload)
    price = resolve_published_price(published, garden.place_id, 'museum', Unit.VISIT,
                                    PriceSelection(trip=trip()), 0, 2)
    assert price.price_min is None and 'published_tariff_missing' in price.warnings
    assert price.published_price.model_dump() == payload
    row.price['agent_c_budget'] = payload
    evaluation, _ = run(snapshot, data, [row])
    diagnostic = next(d for d in evaluation.diagnostics if d.code == 'PRICE_UNAVAILABLE')
    assert not diagnostic.facts_to_confirm
    assert not [d for d in budget_questions(uuid4(), 0, evaluation, data) if d.question.issue == 'PRICE_FACTS']


def test_single_day_shared_admission_deduplicates_only_reviewed_product():
    payload = reviewed(unit=Unit.VISIT, service_scope="hue_citadel_shared_admission",
                       requires_conditions=True, shared_cost_key="hue_citadel_admission",
                       min_vnd=200000, max_vnd=200000, conditions="Người lớn, trẻ 7–12 tuổi 40.000 VND theo biểu.")
    gate, palace = (resolve(payload, place=place) for place in ("gate", "palace"))
    assert gate.price_min == 200000 and gate.shared_cost_key == palace.shared_cost_key
    multiple_days = trip(dates=(date(2026, 12, 22), date(2026, 12, 23)), nights=1)
    assert resolve(payload, context=multiple_days).shared_cost_key == gate.shared_cost_key
    missing_age = resolve(payload, context=trip(children=1, party_size=3))
    assert missing_age.price_min is None
    assert "published_child_ages_required" in missing_age.warnings
    family = trip(adults=1, children=1, children_ages=(8,))
    price = resolve(payload, context=family)
    assert price.price_min == 120000 and price.shared_cost_key == gate.shared_cost_key
    payload["default_rate"]["shared_cost_key"] = "possibly_same_ticket"
    assert resolve(payload).price_min is None


def test_group_and_room_conversions_require_the_actual_allocation():
    lodging = reviewed(unit=Unit.ROOM_NIGHT, service_scope="lodging_night", min_vnd=600000, max_vnd=900000)
    context = trip(dates=(date(2026, 12, 22), date(2026, 12, 23)), nights=1, adults=3, party_size=3)
    selection = {"role": "night", "unit": Unit.NIGHT, "service_scope": "lodging_night", "conditions_confirmed": True}
    assert resolve(lodging, context=context, room_occupancies=(2,), **selection).price_min is None
    price = resolve(lodging, context=context, room_occupancies=(2, 1), **selection)
    assert (price.price_min, price.price_max, price.price_unit) == (400000, 600000, Unit.NIGHT)
    assert price.published_price.default_rate.unit == Unit.ROOM_NIGHT
    assert resolve(lodging, room_occupancies=(2,), **selection).price_min is None
    group = reviewed(unit=Unit.GROUP_VISIT, service_scope="guided_tour")
    assert resolve(group, service_scope="guided_tour", conditions_confirmed=True).price_min is None
    assert resolve(group, service_scope="guided_tour", conditions_confirmed=True,
                   calculation_inputs={"actual_attendees": 2}).price_min == 20000


def test_confirmed_pass_must_match_the_chosen_tariff():
    payload = reviewed(unit=Unit.VISIT, service_scope="hue_citadel_shared_admission",
                       requires_conditions=True, shared_cost_key="hue_citadel_admission",
                       min_vnd=200000, max_vnd=200000)
    payload["resolution"]["conditional_rates"] = [
        {"min_vnd": 40000, "max_vnd": 40000, "price_status": "ESTIMATED", "currency": "VND",
         "unit": Unit.VISIT, "conditions": ["Child tariff"], "source_urls": ["https://example.com/tariff"]},
    ]
    selection = {"service_scope": "hue_citadel_admission", "conditions_confirmed": True, "rate_index": 0}
    purchase = {"min": 40000, "max": 40000, "product_key": "confirmed-visit",
                "covered_place_ids": ["fixture"], "source": "ticket"}
    assert resolve(payload, **selection).price_min is None
    assert resolve(payload, pass_purchase=purchase | {"max": 200000}, **selection).price_min is None
    chosen = resolve(payload, pass_purchase=purchase, **selection)
    assert (chosen.price_min, chosen.shared_cost_key) == (40000, "confirmed-visit")


def test_round_trip_and_tour_use_one_service_unit_when_compatible():
    ferry = reviewed(unit=Unit.ROUND_TRIP, service_scope="island_ferry_round_trip", requires_conditions=True)
    price = resolve(ferry)
    assert (price.price_min, price.price_unit, price.comparison_unit) == (40000, Unit.ROUND_TRIP, Unit.VISIT)
    assert resolve(ferry, service_scope="one_way").price_min is None
    cruise = reviewed(unit=Unit.TOUR, service_scope="shared_day_cruise", requires_conditions=True)
    cruise["resolution"]["route"] = "MATCH_PRODUCT"
    assert resolve(cruise, context=trip(activity_windows=((480, 600),))).price_min is None
    assert resolve(cruise).comparison_unit == Unit.VISIT


def test_boat_uses_the_correct_tier_and_does_not_divide_the_default_range():
    payload = reviewed(unit=Unit.BOAT_TRIP, service_scope="private_hand_rowed_boat_cost_share", requires_conditions=True)
    payload["resolution"]["calculation"] = {
        "operation": "DIVIDE_TIER_AMOUNT", "output_unit": Unit.VISIT, "divisor_input": "actual_riders_on_boat",
        "required_inputs": ["service_kind", "actual_riders_on_boat", "tariff_confirmed"],
        "tiers": [{"min_riders": 1, "max_riders": 3, "boat_total_vnd": 150000}],
        "source_urls": ["https://example.com/boat"], "guards": ["Private hand-rowed boat"],
    }
    choice = {"service_scope": "private_hand_rowed_boat_cost_share", "conditions_confirmed": True}
    assert resolve(payload, **choice).price_min is None
    inputs = {"service_kind": "hand_rowed_boat", "actual_riders_on_boat": 2, "tariff_confirmed": True}
    price = resolve(payload, calculation_inputs=inputs, **choice)
    assert (price.price_min, price.booking_total_vnd) == (75000, 150000)
    assert resolve(payload, calculation_inputs=inputs | {"actual_riders_on_boat": 4}, **choice).price_min is None


def test_graph_price_context_uses_validated_upstream_fields():
    data = make_input([])
    rebuilt = LangGraphOrchestrator._budget_input(
        SimpleNamespace(recommendation_report=None),
        {"request_parser": data.request, "destination_agent": data.destination,
         "constraint_planner": data.time_constraints, "place_agent": []},
    )
    context = normalize_input(rebuilt)
    windows = tuple((limit.start, limit.end) for limit in day_limits(rebuilt))
    facts = rebuilt.context_for_prices(windows, party_size=context.party_size, nights=context.nights)
    assert facts.adults == data.request.travelers.adults and facts.children == data.request.travelers.children
    assert facts.dates == tuple(day.date for day in data.time_constraints.days)
    assert facts.nights == len(facts.dates) - 1
    assert len(facts.activity_windows) == len(facts.dates)


def test_standalone_tariff_for_place_with_shared_ticket_requires_confirmed_scope():
    payload = published_payload(unit=Unit.VISIT, service_scope="monument_pass",
                                shared_cost_key="pair", requires_conditions=True)
    payload["resolution"]["conditional_rates"] = [{
        "min_vnd": 20_000, "max_vnd": 20_000, "currency": "VND", "unit": Unit.VISIT,
        "price_status": "VERIFIED_PRICE", "conditions": ["Single venue entry"],
        "source_urls": ["https://example.com/single"], "service_scope": "admission",
    }]
    assert resolve(payload, service_scope="admission", rate_index=0).price_min is None
    independent = resolve(payload, service_scope="admission", rate_index=0, conditions_confirmed=True)
    assert independent.price_min == 20_000
    assert independent.shared_product_key == "pair" and independent.shared_cost_key is None
    assert independent.source_urls == ["https://example.com/single"]
    assert independent.source_price_status == "VERIFIED_PRICE"


def test_agent_c_does_not_ask_known_party_for_seafood_attendees(snapshot):
    item = place('seafood', category='local_food', must=True)
    data = input_for(item, adults=2, amount=2_000_000, includes=('food',))
    row = price_row(item, 200_000, 300_000, scope='shared_seafood_meal', unit=Unit.MEAL)
    row.price['agent_c_budget'] = reviewed(
        min_vnd=200_000, max_vnd=300_000, unit=Unit.MEAL,
        service_scope='shared_seafood_meal', requires_conditions=True)
    evaluation, _ = run(snapshot, data, [row])
    priced = next(p for p in evaluation.places if p.candidate.place_id == item.place_id)
    assert priced.price_min is not None
    questions = budget_questions(uuid4(), 0, evaluation, data)
    assert not any('actual_attendees' in q.question.fields for q in questions)
    assert data.price_selections == {}


def family_fare(snapshot, children=1, place_id="venue", **rate):
    venue = place(place_id)
    data = input_for(venue, adults=2, amount=3_000_000, nights=0)
    data.request.travelers.children = children
    row = price_row(venue)
    row.price["agent_c_budget"] = reviewed(**{"unit": Unit.VISIT, "requires_conditions": True} | rate)
    evaluation, _ = run(snapshot, data, [row])
    return evaluation.places[0]


@pytest.mark.parametrize("scope", ["public_beach", "public_walk", "public_beach_access"])
@pytest.mark.parametrize("status", ["VERIFIED_FREE", "ESTIMATED_FREE"])
def test_public_access_is_free_for_families(snapshot, scope, status):
    fare = family_fare(snapshot, min_vnd=0, max_vnd=0, service_scope=scope, price_status=status)
    assert (fare.price_max, fare.price_status) == (0, status)
    assert "child_fare_estimated_from_adult" not in fare.warnings


def test_verified_free_admission_needs_no_child_fare(snapshot):
    fare = family_fare(snapshot, min_vnd=0, max_vnd=0, service_scope="admission", price_status="VERIFIED_FREE",
                       requires_conditions=False)
    assert (fare.price_max, fare.price_status) == (0, "VERIFIED_FREE")


def test_verified_adult_fare_becomes_an_estimate_for_children(snapshot):
    rate = dict(min_vnd=50_000, max_vnd=80_000, service_scope="admission", price_status="VERIFIED_PRICE",
                requires_conditions=False)
    adults, family = family_fare(snapshot, 0, **rate), family_fare(snapshot, 1, **rate)
    assert adults.price_status == "VERIFIED_PRICE" and "child_fare_estimated_from_adult" not in adults.warnings
    assert (family.price_min, family.price_max) == (adults.price_min, adults.price_max) == (50_000, 80_000)
    assert family.price_status == "ESTIMATED" and family.confidence <= .7
    assert "child_fare_estimated_from_adult" in family.warnings


def test_shared_pass_never_falls_back_to_the_adult_fare(snapshot):
    fare = family_fare(snapshot, min_vnd=50_000, max_vnd=50_000, service_scope="admission",
                       price_status="VERIFIED_PRICE", shared_cost_key="regional_pass")
    assert fare.price_min is None and "child_fare_estimated_from_adult" not in fare.warnings


def test_reference_price_ignores_free_venues_when_paid_ones_exist():
    from ai.agents.budget.guidance import typical_price
    assert typical_price([0, 0, 0, 40_000, 60_000]) == 50_000
    assert typical_price([0, 0]) == 0


def test_default_weights_do_not_penalize_paid_places():
    from ai.config import AISettings
    weights = AISettings(_env_file=None).score_aggregation_weights
    assert (weights.place_weight, weights.budget_weight) == (1, 0)
