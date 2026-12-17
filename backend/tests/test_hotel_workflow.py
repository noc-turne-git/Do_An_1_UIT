"""Exercise catalog evidence through Recommendation, Budget, handoff and the solver."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from ortools.sat.python import cp_model
from pydantic import ValidationError

from ai.agents.budget.agent import BudgetAgent
from ai.agents.budget.contracts import CatalogPrice, PriceSelection
from ai.agents.budget.hotel_prices import read_hotel_rate
from ai.agents.llm import MockLLMAdapter
from ai.agents.recommendation.agent import GoogleRecommendationAgent
from ai.agents.recommendation.contracts import Match, Taxonomy
from ai.config import AISettings
from ai.interface import plan_handoff
from ai.orchestration.budget_interactions import budget_questions
from ai.orchestration.interaction_contracts import SearchPurpose, SupplementalSearchRequest
from ai.orchestration.mock_workflow import fixture
from ai.orchestration.planning_handoff import EndpointLocation, PlanningHandoff, prepare_planning_handoff
from ai.orchestration.score_aggregation import ScoreWeights
from ai.orchestration.search_progress import TargetMetrics, assess_progress, target_metrics
from ai.orchestration.search_targets import build_search_targets
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.handoff_adapter import build_planning_input
from ai.planning.routing_matrix import HaversineRoutingMatrix
from ai.planning.validator import ItineraryValidator
from app.repositories.place_catalog import PlaceCatalog
from shared.contracts import DailyPreference, PlaceCandidate, PlanningInput, SpecialHours, TimeConstraints, TravelMatrix
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_END, VIRTUAL_IDS, VIRTUAL_START
from test_budget_agent import UnitCatalog, make_input
from test_budget_prices import record, snapshot  # noqa: F401
from test_hotel_import import dataset  # noqa: F401
from test_interaction_contracts import batch_payload  # noqa: F401
from test_planning_handoff import candidate


def room_record(row):
    return CatalogPrice.model_validate({field: row[field] for field in (
        "place_id", "name", "area_id", "category", "types", "taxonomy_tags", "primary_taxonomy", "price",
    )})


def hotel_fixture(dataset, snapshot, *, rooms=(2, 1), scope="whole_trip", exclude=False, nights=2, amount=4_500_000,
                  party_size=3):
    row = deepcopy(next(iter(dataset.places.values())))
    row["price"].update(min=300_000, max=300_000)
    row["price"]["hotel_budget"]["nightly_cost_vnd"] = 300_000
    settings = AISettings()
    recommendation = GoogleRecommendationAgent(settings, catalog=PlaceCatalog(None))
    hotel, = recommendation._hotel_exports(
        [Match(PlaceCatalog._places([row], row["timezone"])[0], Taxonomy.hotel, 0, row["place_id"])],
        make_input([]).request,
    )
    data = make_input([hotel])
    data.request.destination.must_visit = [hotel.place_id]
    data.request.destination.avoid_places = []
    data.request.trip.lodging_required = True
    data.request.travelers.adults, data.request.travelers.children = party_size, 0
    data.request.budget.amount, data.request.budget.scope = amount, scope
    data.request.budget.includes = [] if exclude else ["accommodation"]
    data.request.budget.excludes = ["accommodation"] if exclude else []
    data.accommodation_nights = nights
    if rooms:
        data.price_selections[hotel.place_id] = PriceSelection(room_occupancies=rooms)
    windows = data.time_constraints.model_dump()
    for day in windows["days"]:
        day.update(start_location_id=None, end_location_id=None, meal_windows=[], preferences=[])
        day["target_activity_count"]["min"] = {"value": 0, "is_hard": False}
        day["rest_minutes"] = {"value": 0, "is_hard": False}
    data.time_constraints = TimeConstraints.model_validate(windows)
    agent = BudgetAgent(settings, UnitCatalog([room_record(row)]), snapshot, llm=MockLLMAdapter([TimeoutError()]))
    return data, agent


def test_all_bundle_rates_remain_estimates_with_source(dataset):
    assert len(dataset.places) == 67
    for row in dataset.places.values():
        rate = read_hotel_rate(row["price"]).default_rate
        original = row["price"]["hotel_budget"]
        assert (rate.price_status, rate.unit) == ("ESTIMATED", "VND_PER_ROOM_NIGHT")
        assert rate.confidence == original["confidence"]
        assert rate.evidence_type == original["method"]
        assert rate.source_urls == original["source_urls"]


def test_recommendation_excludes_alias_and_ambiguous_hotel(dataset):
    row = next(iter(dataset.places.values()))
    first, = PlaceCatalog._places([row], row["timezone"])
    second = replace(first, place_id="another-hotel", google_place_id="external-hotel-id")
    catalog = PlaceCatalog(None)
    catalog.fetch_hotel_offers = AsyncMock(return_value=[first, second])
    catalog.embedding_status = AsyncMock(return_value=(False, None))
    catalog.fetch_references = AsyncMock(return_value=[])
    agent = GoogleRecommendationAgent(AISettings(), catalog=catalog)
    data = make_input([])

    async def collect(excluded, issues):
        return await agent._collect_catalog(
            row["area_id"], data.request, data.time_constraints.days, [], {}, set(excluded), [], issues=issues)

    data.request.trip.lodging_required = False
    assert not asyncio.run(collect([], []))
    catalog.fetch_hotel_offers.assert_not_awaited()
    data.request.trip.lodging_required = True
    data.request.destination.must_visit = [first.name]
    issues = []
    assert not asyncio.run(collect([], issues))
    issue, = issues
    assert set(issue.place_ids) == {first.place_id, second.place_id}
    data.request.destination.must_visit = [first.place_id]
    pool = asyncio.run(collect([second.google_place_id], []))
    assert list(pool) == [first.place_id] and pool[first.place_id].must_visit == first.place_id
    matches = [Match(hotel, Taxonomy.hotel, rank) for rank, hotel in enumerate((first, second))]
    assert [place.place_id for place in agent._hotel_exports(matches, data.request)] == sorted(
        (first.place_id, second.place_id))


def test_hotel_catalog_accepts_room_night_request_and_still_checks_amenities(dataset):
    row = next(iter(dataset.places.values()))
    offer, = PlaceCatalog._places([row], row["timezone"])
    catalog = PlaceCatalog(None)
    catalog.fetch_hotel_offers = AsyncMock(return_value=[offer])
    catalog.embedding_status = AsyncMock(return_value=(False, None))
    catalog.fetch_references = AsyncMock(return_value=[])
    agent = GoogleRecommendationAgent(AISettings(), catalog=catalog)
    data = make_input([])
    request = data.request
    request.trip.lodging_required = True
    request.trip.lodging_nights = 2

    def collect(description):
        candidate_request = type(request).model_validate(request.model_dump() | {
            "additional_constraints": [{"type": "lodging_requirement", "is_hard": True,
                                        "description": description}],
        })
        return asyncio.run(agent._collect_catalog(
            row["area_id"], candidate_request, data.time_constraints.days, [], {}, set(), [], issues=[]))

    assert list(collect("Khách sạn 1 phòng trong 2 đêm")) == [offer.place_id]
    assert not collect("Khách sạn 1 phòng trong 3 đêm")
    assert not collect("Khách sạn 1 phòng trong 2 đêm, có lối đi xe lăn")


@pytest.mark.parametrize("nights", [1, 2])
def test_lodging_target_is_scoped_and_does_not_claim_inventory(dataset, snapshot, batch_payload, nights):
    data, budget = hotel_fixture(dataset, snapshot, nights=nights)
    hotel = data.places[0]
    payload_target = batch_payload["targets"][0]
    payload_target.update(target_id="night", role="night", group="ACCOMMODATION", date=None, window_minutes=None)
    payload_target["area"]["area_id"] = "da_lat"
    batch = SupplementalSearchRequest.model_validate(batch_payload)
    target = batch.targets[0]
    row = deepcopy(next(iter(dataset.places.values())))
    row["price"]["hotel_budget"]["note"] = "Indicative estimate"
    offer, = PlaceCatalog._places([row], row["timezone"])
    catalog = PlaceCatalog(None)
    catalog.fetch_hotel_offers = AsyncMock(return_value=[offer])
    agent = GoogleRecommendationAgent(AISettings(), catalog=catalog)
    assert (SearchPurpose.COVERAGE, "night") in agent.supplemental_capabilities()
    assert (SearchPurpose.WITHIN_REFERENCE, "night") not in agent.supplemental_capabilities()
    outcome, = asyncio.run(agent.search_supplemental(batch)).outcomes
    assert outcome.status == "FOUND" and outcome.place_ids == [hotel.place_id]
    assert catalog.fetch_hotel_offers.await_args.args[0] == batch.destination.selected_region.city
    output = asyncio.run(budget.evaluate(data))
    metrics = target_metrics(target, output, data.time_constraints)
    assert metrics.eligible == 0 and metrics.priced == 1
    assert assess_progress(target, outcome, [hotel.place_id], TargetMetrics(), metrics) == "NO_PROGRESS"
    hotel.opening_hours.special_hours.append(
        SpecialHours(date=data.time_constraints.days[0].date, open=None, close=None, is_closed=True))
    closed = asyncio.run(budget.evaluate(data))
    assert target_metrics(target, closed, data.time_constraints) == TargetMetrics()
    empty_input = make_input([])
    empty_input.request.trip.lodging_required = True
    empty_result = asyncio.run(BudgetAgent(AISettings(), UnitCatalog([]), snapshot,
                                           llm=MockLLMAdapter([TimeoutError()])).evaluate(empty_input))
    targets = build_search_targets(empty_result, empty_input, target.area, 0, agent.supplemental_capabilities())
    night, = [op for op in targets if op.target.role == "night" and op.target.purpose == SearchPurpose.COVERAGE]
    assert night.supported and night.target.date is None


@pytest.mark.parametrize("scope,amount,rooms,expected", [
    ("whole_trip", 1_200_000, (2, 1), 600_000),
    ("per_person", 400_000, (2, 1), 600_000),
    ("group_per_day", 400_000, (2, 1), 600_000),
    ("per_person_per_day", 133_334, (2, 1), 600_000),
    ("whole_trip", 1_200_000, (1, 1, 1), 900_000),
])
def test_room_cost_and_budget_basis(dataset, snapshot, scope, amount, rooms, expected):
    data, agent = hotel_fixture(dataset, snapshot, rooms=rooms, scope=scope, amount=amount)
    result = asyncio.run(agent.evaluate(data))
    item, = result.places
    assert (item.price_status, item.price_unit, item.confidence) == ("ESTIMATED", "VND_PER_PERSON_NIGHT", .5)
    assert (item.price_min, item.price_max, item.booking_total_vnd, item.booking_max_total_vnd) == (
        expected // 3, expected // 3, expected, expected)
    assert item.ratings[0].role == "night"
    assert item.ratings[0].budget_rank == 1
    assessment = result.required_cost
    assert assessment.known_min_vnd == expected * 2 // (3 if scope.startswith("per_person") else 1)
    assert assessment.confirmed_min_vnd == 0
    assert any(d.code == "AVAILABILITY_UNCONFIRMED" and d.role == "night" for d in result.diagnostics)


def test_two_travelers_one_room(dataset, snapshot):
    data, budget = hotel_fixture(dataset, snapshot, rooms=(2,), party_size=2)
    output = asyncio.run(budget.evaluate(data))
    item, = output.places
    assert item.booking_total_vnd == 300_000
    assert (item.price_min, output.required_cost.known_min_vnd) == (150_000, 600_000)


def test_two_partial_offers_do_not_cover_one_stay(dataset, snapshot):
    data, budget = hotel_fixture(dataset, snapshot)
    first, = data.places
    second = type(first).model_validate(first.model_dump() | {
        "place_id": "different-hotel", "source": {"type": "agent_suggested"},
    })
    for candidate, day in zip((first, second), data.time_constraints.days[:2], strict=True):
        candidate.opening_hours.special_hours.append(
            SpecialHours(date=day.date, open=None, close=None, is_closed=True))
    data.places.append(second)
    output = asyncio.run(budget.evaluate(data))
    unavailable = [item for item in output.diagnostics if item.code == "CANDIDATES_UNAVAILABLE" and item.role == "night"]
    assert [item.date for item in unavailable] == [day.date for day in data.time_constraints.days[:2]]
    handoff = prepare_planning_handoff(uuid4(), data, output, 1.1, ScoreWeights())
    assert "unresolved_day_endpoints" not in handoff.engine_blockers
    assert handoff.lodging.options == []


@pytest.mark.parametrize("rooms,nights,field", [
    (None, None, "accommodation_nights"),
    (None, 2, "room_occupancies"),
    ((3,), 2, None),
])
def test_questions_and_unconfirmed_room_basis(dataset, snapshot, rooms, nights, field):
    data, agent = hotel_fixture(dataset, snapshot, rooms=rooms, nights=nights)
    output = asyncio.run(agent.evaluate(data))
    item, = output.places
    assert item.price_status == "UNKNOWN" and item.booking_total_vnd is None and item.budget_rank is None
    questions = budget_questions(uuid4(), 0, output, data)
    if field:
        assert [draft.question.fields for draft in questions] == [[field]]
        if field == "room_occupancies":
            draft, = questions
            assert draft.prompt == "Bạn dự định phân bao nhiêu khách trong từng phòng khi ở khách sạn"
            assert [option.action.kind for option in draft.question.options] == ["unknown"]
    else:
        assert not questions
        assert "hotel_room_rate_basis_unverified" in item.warnings


def solver_parameters(hotel_id):
    defaults = fixture("planning_input")
    matrix = dict(locations=["terminal", hotel_id], mode="motorbike", values=[[0, 5], [5, 0]])
    return {"travel_time_matrix": TravelMatrix(**matrix, unit="minutes"),
            "travel_distance_matrix": TravelMatrix(**matrix, unit="m"),
            **{key: defaults[key] for key in ("weights", "optimization", "solver_config")}}


def solver_input(handoff, hotel_id):
    return build_planning_input(handoff, **solver_parameters(hotel_id))


@pytest.mark.parametrize("exclude", [False, True])
def test_hotel_handoff_roundtrip_and_real_engine(dataset, snapshot, exclude):
    data, agent = hotel_fixture(dataset, snapshot, exclude=exclude)
    output = asyncio.run(agent.evaluate(data))
    place, = data.places
    handoff = prepare_planning_handoff(uuid4(), data, output, 1.1, ScoreWeights())
    assert PlanningHandoff.model_validate_json(handoff.model_dump_json()) == handoff
    option, = handoff.lodging.options
    assert option.model_nightly_cost == 600_000
    assert handoff.lodging.inventory_status == "UNCONFIRMED"
    assert place.hotel_stay.breakfast_included is not True
    assert place.recommendation.score.availability == .5
    tampered = handoff.model_dump()
    tampered["lodging"]["options"][0]["room_occupancies"] = [3]
    with pytest.raises(ValidationError):
        PlanningHandoff.model_validate(tampered)
    planning = solver_input(handoff, place.place_id)
    assert planning.hotel_candidates[0].breakfast_included is False
    result = CPSATPlanningEngine().solve(planning)
    assert result.itinerary.status == "feasible"
    assert result.itinerary.selected_hotel_id == place.place_id
    validation = ItineraryValidator().check(result.itinerary, planning, metrics=result.metrics)
    assert validation.validation.is_valid, validation.as_dict()
    services = [activity for day in result.itinerary.days for activity in day.activities]
    assert [activity.kind for activity in services] == ["check_in", "check_out"]
    assert services[0].estimated_total_cost.max == 1_200_000
    assert {(day.start_location_id, day.end_location_id) for day in result.itinerary.days} == {
        (place.place_id, place.place_id)
    }
    assert validation.validation.recomputed.cost_in_scope.max == (0 if exclude else 1_200_000)

    missing = planning.model_dump()
    for field in ("travel_time_matrix", "travel_distance_matrix"):
        missing[field].update(locations=["terminal"], values=[[0]])
    with pytest.raises(ValidationError, match="hotel IDs"):
        PlanningInput.model_validate(missing)


def test_partial_stay_uses_hotel_through_checkout_then_leaves_open_boundaries(dataset, snapshot):
    data, agent = hotel_fixture(dataset, snapshot, nights=1)
    output = asyncio.run(agent.evaluate(data))
    assert output.places[0].booking_total_vnd == 600_000
    handoff = prepare_planning_handoff(uuid4(), data, output, 1.1, ScoreWeights())
    hotel_id = data.places[0].place_id
    assert handoff.lodging.check_out_date == data.time_constraints.days[1].date
    planning = solver_input(handoff, hotel_id)
    assert VIRTUAL_IDS <= set(planning.travel_time_matrix.locations)
    result = CPSATPlanningEngine().solve(planning)
    check_in, checkout, after = result.itinerary.days
    assert (check_in.start_location_id, check_in.end_location_id) == (hotel_id, hotel_id)
    assert (checkout.start_location_id, checkout.end_location_id) == (hotel_id, hotel_id)
    assert [activity.kind for activity in checkout.activities] == ["check_out"]
    assert (after.start_location_id, after.end_location_id) == (VIRTUAL_START, VIRTUAL_END)
    assert after.return_time is after.return_travel_minutes is None
    assert result.metrics["breakdown"]["accommodation"] == {"min": 600_000, "max": 600_000}
    assert ItineraryValidator().check(result.itinerary, planning, metrics=result.metrics).validation.is_valid


@pytest.mark.parametrize("preferred", [0, 1])
def test_explicit_departure_leg_can_change_the_selected_hotel(dataset, snapshot, monkeypatch, preferred):
    data, agent = hotel_fixture(dataset, snapshot)
    first, = data.places
    first.source = first.source.model_copy(update={"type": "agent_suggested", "original_name": None})
    second = first.model_copy(update={"place_id": "second-hotel", "google_place_id": None})
    data.places.append(second)
    data.request.destination.must_visit = []
    data.request.trip.departure.location = "terminal"
    data.price_selections[second.place_id] = data.price_selections[first.place_id]
    agent.catalog.rows.append(agent.catalog.rows[0].model_copy(update={"place_id": second.place_id}))
    output = asyncio.run(agent.evaluate(data))
    handoff = prepare_planning_handoff(uuid4(), data, output, 1.1, ScoreWeights())
    assert {item.place_id for item in handoff.lodging.options} == {first.place_id, second.place_id}
    assert all(day.start_location_id is None and day.end_location_id is None for day in handoff.time_constraints.days)
    params = solver_parameters(first.place_id)
    ids = [first.place_id, second.place_id, "terminal"]
    values = [[0, 1, 70], [1, 0, 70], [80, 90, 0]]
    values[preferred][2] = 7
    params["travel_time_matrix"] = TravelMatrix(locations=ids, mode="motorbike", unit="minutes", values=values)
    params["travel_distance_matrix"] = TravelMatrix(
        locations=ids, mode="motorbike", unit="m", values=[[v * 100 for v in row] for row in values])
    params["weights"] = dict(alpha=0, beta=1, gamma=0, delta=0, normalized=True)
    solves = []
    native_solve = cp_model.CpSolver.solve

    def count_solve(solver, *args, **kwargs):
        solves.append(solver)
        return native_solve(solver, *args, **kwargs)

    monkeypatch.setattr(cp_model.CpSolver, "solve", count_solve)
    itinerary, validation = asyncio.run(plan_handoff(handoff, **params))
    assert validation.is_valid, validation
    assert len(solves) == 1
    assert itinerary.selected_hotel_id == ids[preferred]
    assert [(day.start_location_id, day.end_location_id) for day in itinerary.days] == [
        (ids[preferred], ids[preferred]), (ids[preferred], ids[preferred]), (ids[preferred], "terminal"),
    ]
    assert itinerary.days[-1].return_travel_minutes == itinerary.summary.total_travel_minutes == 7


@pytest.mark.parametrize("lodging_required", [False, None])
def test_no_stay_with_open_legs_and_real_endpoint(dataset, snapshot, lodging_required):
    data, agent = hotel_fixture(dataset, snapshot)
    price = next(row for row in snapshot.rows.values() if row["primary_taxonomy"] == "museum"
                 and row["agent_c_price_route"] == "DIRECT" and 0 < row["normalized_min_vnd"])
    place = candidate(price["place_id"]).model_copy(update={"name": "Museum", "category": "museum", "types": ["museum"]})
    data.places = [place]
    agent.catalog.rows = [record(price)]
    data.accommodation_nights = None
    data.price_selections = {}
    data.request.trip.lodging_required = lodging_required
    data.request.trip.departure.location = "terminal"
    data.request.budget.includes = ["tickets"]
    data.request.destination.must_visit = [place.place_id]
    counts = data.time_constraints.days[1].target_activity_count
    counts.min = counts.min.model_copy(update={"value": 1, "is_hard": True})
    output = asyncio.run(agent.evaluate(data))
    handoff = prepare_planning_handoff(uuid4(), data, output, 1.1, ScoreWeights())
    handoff.endpoint_locations["terminal"] = EndpointLocation(latitude=place.location.latitude + .01,
                                                               longitude=place.location.longitude)
    params = solver_parameters(place.place_id)
    del params["travel_time_matrix"], params["travel_distance_matrix"]
    provider = HaversineRoutingMatrix()
    observed = []

    class Provider:
        def build(self, locations):
            observed.append(set(locations))
            return provider.build(locations)

    planning = build_planning_input(handoff, **params, routing_provider=Provider())
    assert planning.hotel_nights == 0 and not planning.hotel_candidates
    assert observed == [{place.place_id, "terminal"}]
    assert set(planning.travel_time_matrix.locations) == observed[0] | VIRTUAL_IDS
    result = CPSATPlanningEngine().solve(planning)
    itinerary = result.itinerary
    validator = ItineraryValidator()
    assert validator.check(itinerary, planning, metrics=result.metrics).validation.is_valid
    assert itinerary.selected_hotel_id is None
    _, day, last = itinerary.days
    assert (day.start_location_id, day.end_location_id) == (VIRTUAL_START, VIRTUAL_END)
    activity, = day.activities
    assert activity.travel_minutes_from_previous is None
    assert activity.arrival_time == activity.start_time
    assert day.return_time is day.return_travel_minutes is None
    assert last.end_location_id == "terminal" and last.return_travel_minutes is None
    assert itinerary.summary.total_travel_minutes == 0
    assert itinerary.diagnostics.warnings
    activity.travel_minutes_from_previous = 0
    day.return_travel_minutes = 0
    assert {"route", "travel_time"} <= {v.rule for v in validator.check(itinerary, planning).validation.violations}


def test_handoff_estimates_routes_for_hotel_and_terminals(dataset, snapshot):
    data, budget = hotel_fixture(dataset, snapshot)
    for day in data.time_constraints.days:
        day.start_location_id = "terminal"
        day.end_location_id = "departure"
    hotel, = data.places
    pool = {"museum": "museum", "restaurant": "restaurant", "station": "train_station"}
    for place_id, category in pool.items():
        place = fixture("place_candidates")[0]
        place.update(place_id=place_id, category=category, types=[category], name=place_id,
                     source={"type": "agent_suggested"})
        data.places.append(PlaceCandidate.model_validate(place))
    output = asyncio.run(budget.evaluate(data))
    handoff = prepare_planning_handoff(uuid4(), data, output, 1.1, ScoreWeights())
    params = solver_parameters(hotel.place_id)
    del params["travel_time_matrix"], params["travel_distance_matrix"]
    with pytest.raises(ApplicationError, match="departure, terminal") as error:
        build_planning_input(handoff, **params)
    assert error.value.code == "missing_routing_coordinates"
    terminal = EndpointLocation(latitude=hotel.location.latitude, longitude=hotel.location.longitude + .03)
    handoff.endpoint_locations = {
        "terminal": terminal,
        "departure": terminal.model_copy(update={"longitude": hotel.location.longitude - .04}),
    }
    handoff = PlanningHandoff.model_validate_json(handoff.model_dump_json())
    planning = build_planning_input(handoff, **params, travel_cost_per_km=1_000)
    times, distances = planning.travel_time_matrix, planning.travel_distance_matrix
    assert times.locations == distances.locations == sorted([*pool, hotel.place_id, "terminal", "departure"])
    assert times.provenance.status == distances.provenance.status == "ESTIMATED"
    result = CPSATPlanningEngine().solve(planning)
    assert {(day.start_location_id, day.end_location_id) for day in result.itinerary.days} == {
        ("terminal", "departure")
    }
    validation = ItineraryValidator().check(result.itinerary, planning, metrics=result.metrics)
    assert validation.validation.is_valid, validation.as_dict()
    indices = {key: index for index, key in enumerate(times.locations)}
    edges = []
    for day in result.itinerary.days:
        route = [day.start_location_id, *(activity.place_id for activity in day.activities), day.end_location_id]
        edges.extend(zip(route, route[1:]))
    travel = sum(times.values[indices[a]][indices[b]] for a, b in edges)
    meters = sum(distances.values[indices[a]][indices[b]] for a, b in edges)
    assert result.metrics["travel_minutes"] == travel > 0
    assert result.metrics["distance_m"] == meters > 0
    assert result.metrics["breakdown"]["transport"] == {"min": meters, "max": meters}
    itinerary, validation = asyncio.run(plan_handoff(handoff, **params, travel_cost_per_km=1_000))
    assert validation.is_valid
    assert itinerary.summary.total_travel_minutes == travel

    inconsistent = handoff.model_copy(deep=True)
    inconsistent.time_constraints.days[0].start_location_id = hotel.place_id
    inconsistent.endpoint_locations[hotel.place_id] = terminal
    with pytest.raises(ApplicationError) as error:
        build_planning_input(inconsistent, **params)
    assert error.value.code == "conflicting_routing_coordinates"

    for bad_latitude in (None, True, 91):
        invalid = handoff.model_dump()
        invalid["endpoint_locations"]["terminal"]["latitude"] = bad_latitude
        with pytest.raises(ValidationError, match="endpoint_locations.terminal.latitude"):
            PlanningHandoff.model_validate(invalid)


def test_daily_endpoint_reference_takes_precedence_and_requires_unambiguous_evidence(dataset, snapshot):
    data, budget = hotel_fixture(dataset, snapshot)
    data.request.trip.arrival.location = "trip-terminal"
    fields = {name: None for name in DailyPreference.model_fields}
    data.request.daily_preferences = [DailyPreference(**(fields | {"day": 1, "start_location": "Central Station"}))]
    hotel_location = data.places[0].location
    station = candidate("station").model_copy(update={
        "name": "Central Station", "category": "train_station",
        "location": hotel_location.model_copy(update={"longitude": hotel_location.longitude + .01}),
    })
    another = station.model_copy(update={"place_id": "second-station"})
    data.places.extend((station, another))
    output = asyncio.run(budget.evaluate(data))
    handoff = prepare_planning_handoff(uuid4(), data, output, 1.1, ScoreWeights())
    assert "ambiguous_day_endpoint" in handoff.engine_blockers
    params = solver_parameters(data.places[0].place_id)
    del params["travel_time_matrix"], params["travel_distance_matrix"]
    with pytest.raises(ApplicationError, match="Central Station"):
        build_planning_input(handoff, **params)
    handoff.request.daily_preferences[0].start_location = "station"
    planning = build_planning_input(handoff, **params)
    assert planning.time_constraints.days[0].start_location_id == station.place_id
    assert "trip-terminal" not in planning.travel_time_matrix.locations
    itinerary, validation = asyncio.run(plan_handoff(handoff, **params))
    assert validation.is_valid
    assert itinerary.days[0].start_location_id == station.place_id


@pytest.mark.parametrize("day_end,expected", [("14:14", "infeasible"), ("14:15", "feasible")])
def test_hotel_service_respects_hard_check_in_boundary(dataset, snapshot, day_end, expected):
    data, budget = hotel_fixture(dataset, snapshot)
    day = data.time_constraints.days[0]
    day.activity_window.end = day.activity_window.end.model_copy(update={"value": day_end, "is_hard": True})
    output = asyncio.run(budget.evaluate(data))
    handoff = prepare_planning_handoff(uuid4(), data, output, 1.1, ScoreWeights())
    result = CPSATPlanningEngine().solve(solver_input(handoff, data.places[0].place_id))
    assert result.itinerary.status == expected
