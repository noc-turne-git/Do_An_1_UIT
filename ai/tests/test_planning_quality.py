"""Business-policy regression with frozen OSRM roads and synthetic venue fixtures."""
from pathlib import Path

import pytest

from ai.planning.engine import CPSATPlanningEngine
from ai.planning.validator import ItineraryValidator
from shared.contracts import InterestConstraint, PlanningInput, PlaceMealRequirement
from shared.taxonomy import Taxonomy


@pytest.fixture
def trip():
    p = PlanningInput.model_validate_json((Path(__file__).parent/'fixtures/planning_quality.json').read_text(encoding='utf-8'))
    p.solver_config.time_limit_seconds = 3  # Unit-test budget; frozen before/after benchmarks retain 30 seconds.
    return p


def solve(p):
    result = CPSATPlanningEngine().solve(p)
    assert result.native_status in {'OPTIMAL', 'FEASIBLE'}, result.statistics
    report = ItineraryValidator().check(result.itinerary, p, metrics=result.metrics)
    assert report.validation.is_valid, report.as_dict()
    return result


def test_different_restaurants_share_a_specialty_penalty_and_validator_checks_it(trip):
    from ai.planning.constraints import is_restaurant
    from ai.planning.scheduling_policy import dish_allowance
    for place in trip.candidate_places:
        if is_restaurant(place):
            place.dish_types = ['chicken_rice']
    trip.optimization.allow_restaurant_repeats = True
    result = solve(trip)
    meals = sum(a.kind == 'meal' for d in result.itinerary.days for a in d.activities)
    same_day = sum(max(0,sum(a.kind == 'meal' for a in d.activities)-1) for d in result.itinerary.days)
    expected = max(0, meals-dish_allowance(len(trip.time_constraints.days)),same_day)/(3*len(trip.time_constraints.days))
    assert result.metrics['objective_components']['M_dish_repeat'] == expected
    assert expected > 0


def test_soft_preferences_cannot_create_midnight_checkout_or_predawn_visits(trip):
    result = solve(trip)
    for day in result.itinerary.days:
        assert day.departure_time >= '08:00'
        assert all('08:00' <= a.start_time <= a.departure_time <= '22:00' for a in day.activities)
    checkout = next(a for d in result.itinerary.days for a in d.activities if a.kind == 'check_out')
    assert '09:00' <= checkout.start_time <= '11:30'


@pytest.mark.parametrize('opening,closing,arrival,expected', [
    ('13:00', None, '08:00', 840),
    ('15:00', None, '08:00', 900),
    ('13:00', None, '17:00', 1020),
    ('12:00', '13:00', '08:00', 760),
])
def test_check_in_preference_uses_the_available_service_window(trip, opening, closing, arrival, expected):
    from dataclasses import replace
    from ai.planning.scheduling_policy import preferred_node_window
    from ai.planning.solvers.cp_sat import Node

    hotel = trip.hotel_candidates[0].model_copy(update={'check_in': opening, 'check_in_until': closing})
    day = trip.time_constraints.days[0]
    day.activity_window.start.value = arrival
    day.activity_window.start.is_hard = True
    service = Node('check_in', hotel.place_id, 'check_in', 20, 0, 0, 0, [], [])
    assert preferred_node_window(service, day, {hotel.place_id: hotel}) == (expected, expected)
    assert preferred_node_window(replace(service, kind='check_out'), day, {hotel.place_id: hotel})[0] == 540


def test_check_in_rest_uses_existing_daily_allocation(trip):
    trip.candidate_places = [p for p in trip.candidate_places if p.place_id == 'park']
    trip.must_visit_place_ids = ['park']
    first, last = trip.time_constraints.days
    first.meal_windows = last.meal_windows = []
    last.target_activity_count.target.value = 0
    last.target_activity_count.max.value = 0
    last.target_activity_count.max.is_hard = True
    first.rest_minutes.value = 45
    park = trip.candidate_places[0]
    park.always_open = True

    result = solve(trip)
    day = result.itinerary.days[0]
    check_in = next(a for a in day.activities if a.kind == 'check_in')
    assert check_in.start_time == '14:00'
    assert [(block.start_time, block.end_time) for block in day.time_blocks if block.kind == 'rest'] == [
        (check_in.departure_time, '15:00'),
    ]


def test_shortening_either_of_two_long_gaps_improves_idle_score(trip):
    trip.hotel_candidates = []
    trip.hotel_nights = 0
    trip.candidate_places = [p for p in trip.candidate_places if p.place_id == 'food']
    trip.time_constraints.days = trip.time_constraints.days[:1]
    day = trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = 'hotel'
    day.rest_minutes.value = 0
    for meal, times in zip(day.meal_windows, [('08:10','08:55'), ('12:00','12:45'), ('18:00','18:45')], strict=True):
        meal.required = True
        meal.start, meal.end = times
    trip.meal_requirements = [PlaceMealRequirement(role="any", first_day=1, place_reference="food", place_id="food",
                              minimum_count=3, is_hard=True,
                              provenance={"source": "user", "evidence": "All three meals at food on day 1"})]
    original = solve(trip)
    day.meal_windows[0].start, day.meal_windows[0].end = '09:10', '09:55'
    shorter = solve(trip)
    # The longer afternoon gap is unchanged. Morning loses an hour of severe waiting.
    assert (original.metrics['objective_components']['W_idle'] - shorter.metrics['objective_components']['W_idle']
            == pytest.approx(60 * (2+3+6) / 720))


def test_car_prefers_a_nearby_stop_but_can_reach_a_required_remote_stop(trip):
    trip.hotel_candidates = []
    trip.hotel_nights = 0
    trip.time_constraints.days = trip.time_constraints.days[:1]
    day = trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = 'hotel'
    day.meal_windows = []
    day.target_activity_count.target.value = 2
    for bound in (day.target_activity_count.min, day.target_activity_count.max):
        bound.value = 2
        bound.is_hard = True
    trip.candidate_places = [p for p in trip.candidate_places if p.place_id in {'park','walk','cafe'}]
    trip.must_visit_place_ids = ['cafe']
    next(p for p in trip.candidate_places if p.place_id == 'park').score_places = 100
    matrix = trip.travel_distance_matrix
    remote = matrix.locations.index('park')
    for j in range(len(matrix.locations)):
        if j != remote:
            matrix.values[remote][j] = matrix.values[j][remote] = 17000
    near = solve(trip)
    assert set(near.metrics['visited_ids']) == {'walk','cafe'}
    trip.must_visit_place_ids.append('park')
    far = solve(trip)
    assert 'park' in far.metrics['visited_ids']
    assert far.metrics['distance_m'] >= 34000
    assert far.metrics['utility'] < near.metrics['utility']


@pytest.mark.parametrize("isolated", [False, True])
def test_car_objective_preserves_blocked_transfers(trip, isolated):
    trip.must_visit_place_ids = ['park', 'walk']
    blocked = {('park', 'walk')}
    if isolated:
        blocked.update((origin, target) for origin in trip.travel_time_matrix.locations
                       for target in trip.travel_time_matrix.locations
                       if origin != target and 'park' in (origin, target))
    for matrix in (trip.travel_time_matrix, trip.travel_distance_matrix):
        for origin, target in blocked:
            matrix.values[matrix.locations.index(origin)][matrix.locations.index(target)] = None
    if isolated:
        result = CPSATPlanningEngine().solve(trip)
        assert result.native_status == 'INFEASIBLE'
        assert 'routing_unavailable: no path through required place park' in (
            result.itinerary.diagnostics.unsatisfied_constraints)
        assert not result.itinerary.days
    else:
        result = solve(trip)
        assert {'park', 'walk'} <= set(result.metrics['visited_ids'])
        assert 'D_road' in result.metrics['objective_components']
        assert all((leg.from_place_id, leg.to_place_id) not in blocked
                   for leg in result.itinerary.routing_estimate.legs)


def test_required_meal_conflicts_with_hard_activity_limit(trip):
    day = trip.time_constraints.days[0]
    day.meal_windows[0].required = True
    day.target_activity_count.target.value = 0
    day.target_activity_count.max.value = 0
    day.target_activity_count.max.is_hard = True
    result = CPSATPlanningEngine().solve(trip)
    assert result.native_status == 'INFEASIBLE'
    assert any(reason.startswith('activity_count_conflict: day 1')
               for reason in result.itinerary.diagnostics.unsatisfied_constraints)


def test_transfer_too_long_from_start_keeps_the_visit_reachable_via_another_stop(trip):
    from ai.planning.solvers.cp_sat import build_model

    trip.hotel_candidates = []
    trip.hotel_nights = 0
    trip.time_constraints.days = trip.time_constraints.days[:1]
    day = trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = "hotel"
    day.meal_windows = []
    trip.candidate_places = [place for place in trip.candidate_places if place.place_id in {"park", "walk"}]
    trip.must_visit_place_ids = ["park", "walk"]
    matrix = trip.travel_time_matrix
    matrix.values[matrix.locations.index("hotel")][matrix.locations.index("park")] = 900
    built = build_model(trip)
    indices = {node.place_id: i for i, node in enumerate(built.nodes[0], 2)}
    assert (0, indices["park"]) not in built.arcs[0]
    assert (indices["walk"], indices["park"]) in built.arcs[0]
    assert solve(trip).metrics["visited_ids"] == ["walk", "park"]


def test_required_rest_still_has_to_fit_before_the_previous_visit_closes(trip):
    trip.hotel_candidates = []
    trip.hotel_nights = 0
    trip.time_constraints.days = trip.time_constraints.days[:1]
    day = trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = "hotel"
    day.meal_windows = []
    day.rest_minutes.value = 60
    day.rest_minutes.is_hard = True
    trip.candidate_places = [place for place in trip.candidate_places if place.place_id in {"park", "walk"}]
    trip.must_visit_place_ids = ["park", "walk"]
    park, walk = sorted(trip.candidate_places, key=lambda place: place.place_id)
    for place, opening, closing in ((park, "08:00", "09:30"), (walk, "12:00", "16:00")):
        place.always_open = False
        place.visit_duration_typical = 90
        for row in place.opening_hours.weekly_schedule:
            row.open, row.close, row.is_closed = opening, closing, False
    assert CPSATPlanningEngine().solve(trip).native_status == "INFEASIBLE"
    for row in park.opening_hours.weekly_schedule:
        row.close = "10:45"
    assert solve(trip).metrics["rest_minutes"] == 60


def test_required_visits_compete_for_slots_on_the_same_days(trip):
    trip.hotel_candidates = []
    trip.hotel_nights = 0
    trip.must_visit_place_ids = ["park", "walk", "cafe"]
    for day in trip.time_constraints.days:
        day.start_location_id = day.end_location_id = "hotel"
        day.meal_windows = []
        day.target_activity_count.target.value = 1
        day.target_activity_count.target.is_hard = False
        day.target_activity_count.max.value = 1
        day.target_activity_count.max.is_hard = True

    result = CPSATPlanningEngine().solve(trip)
    assert result.native_status == "INFEASIBLE"
    assert ("visit_capacity_conflict: days [1, 2] provide at most 2 slots after required meals "
            "for 3 required visits: park, walk, cafe") in result.itinerary.diagnostics.unsatisfied_constraints

    trip.time_constraints.days[1].target_activity_count.max.value = 2
    assert set(trip.must_visit_place_ids) <= set(solve(trip).metrics["visited_ids"])


def test_required_visits_exceed_service_minutes_in_the_only_day(trip):
    trip.hotel_candidates = []
    trip.hotel_nights = 0
    trip.must_visit_place_ids = ["park", "walk"]
    trip.time_constraints.days = trip.time_constraints.days[:1]
    day = trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = "hotel"
    day.meal_windows = []
    day.activity_window.start.is_hard = day.activity_window.end.is_hard = True
    day.activity_window.end.value = "10:20"
    result = CPSATPlanningEngine().solve(trip)
    assert result.native_status == "INFEASIBLE"
    assert ("visit_time_conflict: day 1 has 140 minutes after hard rest, "
            "but required visits need at least 150: park, walk") in result.itinerary.diagnostics.unsatisfied_constraints


def test_closed_extra_place_does_not_dilute_the_score_of_required_visits(trip):
    trip.hotel_candidates = []
    trip.hotel_nights = 0
    trip.time_constraints.days = trip.time_constraints.days[:1]
    day = trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = 'hotel'
    day.meal_windows = []
    trip.must_visit_place_ids = ['park', 'walk']
    extra = next(p for p in trip.candidate_places if p.place_id == 'market')
    trip.candidate_places = [p for p in trip.candidate_places if p.place_id in trip.must_visit_place_ids]
    baseline = solve(trip)
    extra.always_open = False
    extra.opening_hours.weekly_schedule = []
    extra.opening_hours.special_hours = []
    trip.candidate_places.append(extra)
    expanded = solve(trip)
    assert set(expanded.metrics['visited_ids']) == set(trip.must_visit_place_ids)
    assert (expanded.metrics['objective_components']['S_places']
            == baseline.metrics['objective_components']['S_places'])


def test_second_market_costs_more_than_a_second_park_but_remains_possible(trip):
    trip.hotel_candidates = []
    trip.hotel_nights = 0
    trip.time_constraints.days = trip.time_constraints.days[:1]
    day = trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = 'hotel'
    day.meal_windows = []
    trip.must_visit_place_ids = ['park', 'walk']
    trip.candidate_places = [p for p in trip.candidate_places if p.place_id in trip.must_visit_place_ids]
    parks = solve(trip)
    for place in trip.candidate_places:
        place.types = ['shopping_market']
    markets = solve(trip)
    assert set(markets.metrics['visited_ids']) == set(trip.must_visit_place_ids)
    assert markets.metrics['objective_components']['P_fit'] > parks.metrics['objective_components']['P_fit']


def test_similar_noodle_soups_cost_more_than_a_different_specialty(trip):
    trip.hotel_candidates = []
    trip.hotel_nights = 0
    trip.time_constraints.days = trip.time_constraints.days[:1]
    day = trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = 'hotel'
    day.meal_windows = day.meal_windows[:2]
    for window in day.meal_windows:
        window.required = True
    trip.candidate_places = [p for p in trip.candidate_places if p.place_id in {'walk','food'}]
    for p in trip.candidate_places:
        p.activity_role = 'meal'
        p.dish_types = ['fish_noodle'] if p.place_id == 'food' else ['banh_canh']
        p.meal_scores = {'breakfast' if p.place_id == 'food' else 'lunch': 85}
    similar = solve(trip)
    next(p for p in trip.candidate_places if p.place_id == 'walk').dish_types = ['chicken_rice']
    varied = solve(trip)
    assert similar.metrics['meals_scheduled'] == varied.metrics['meals_scheduled'] == 2
    assert similar.metrics['utility'] < varied.metrics['utility']


def test_can_visit_a_night_market_after_checkin_before_desk_closure(trip):
    trip.hotel_candidates[0].check_in_until = '16:00'
    trip.must_visit_place_ids = ['market']
    trip.time_constraints.days[1].activity_window.end.value = '17:00'
    trip.time_constraints.days[1].activity_window.end.is_hard = True
    trip.time_constraints.days[1].meal_windows = [m for m in trip.time_constraints.days[1].meal_windows if m.type != 'dinner']
    result = solve(trip)
    day = result.itinerary.days[0]
    checkin = next(a for a in day.activities if a.kind == 'check_in')
    market = next(a for a in day.activities if a.place_id == 'market')
    assert checkin.departure_time <= '16:00' < market.start_time
    assert day.return_time >= market.departure_time
    assert day.activities[-1].kind != 'check_in'


def test_outside_breakfast_or_visit_can_precede_checkout(trip):
    trip.hotel_candidates[0].check_out_from = '09:30'
    trip.must_visit_place_ids = ['cafe']
    cafe = next(p for p in trip.candidate_places if p.place_id == 'cafe')
    for w in cafe.opening_hours.weekly_schedule:
        w.open, w.close = '07:00', '08:30'
    trip.time_constraints.days[0].activity_window.start.value = '14:00'
    trip.time_constraints.days[0].activity_window.start.is_hard = True
    trip.time_constraints.days[1].activity_window.start.value = '07:00'
    trip.time_constraints.days[1].activity_window.start.is_hard = True
    result = solve(trip)
    day = result.itinerary.days[1]
    cafe_visit = next(a for a in day.activities if a.place_id == 'cafe')
    checkout = next(a for a in day.activities if a.kind == 'check_out')
    assert cafe_visit.departure_time < checkout.start_time


def test_explicit_early_departure_remains_possible(trip):
    day = trip.time_constraints.days[1]
    day.activity_window.start.value, day.activity_window.end.value = '05:00', '06:00'
    day.activity_window.start.is_hard = day.activity_window.end.is_hard = True
    day.meal_windows = []
    result = solve(trip)
    last = result.itinerary.days[1]
    checkout = next(a for a in last.activities if a.kind == 'check_out')
    assert '05:00' <= checkout.start_time < checkout.departure_time <= last.return_time <= '06:00'


def test_rest_is_allocated_and_cannot_overlap_travel_or_visits(trip):
    for d in trip.time_constraints.days:
        d.rest_minutes.value, d.rest_minutes.is_hard = 60, True
    result = solve(trip)
    assert result.metrics['rest_minutes'] == 120
    broken = result.itinerary.model_copy(deep=True)
    day = broken.days[0]
    rest = next(b for b in day.time_blocks if b.kind == 'rest')
    activity = day.activities[0]
    rest.start_time, rest.end_time = activity.start_time, activity.departure_time
    report = ItineraryValidator().check(broken, trip)
    assert not report.validation.is_valid
    assert any(f.rule == 'overlap' for f in report.validation.violations)


def test_ending_early_is_valid_and_free_time_has_no_fake_venue_or_end_hour(trip):
    trip.candidate_places = [p for p in trip.candidate_places if p.place_id in {'park', 'food'}]
    result = solve(trip)
    assert all(d.return_time < '22:00' for d in result.itinerary.days)
    assert any(b.kind == 'free_time' and b.end_time is None for d in result.itinerary.days for b in d.time_blocks)
    assert all(a.place_id in {'park', 'food', 'hotel'} for d in result.itinerary.days for a in d.activities)


def test_three_paces_affect_number_of_optional_visits_without_changing_pool_or_roads(trip):
    trip.hotel_nights = 0
    trip.hotel_candidates = []
    trip.time_constraints.days = trip.time_constraints.days[:1]
    day = trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = 'hotel'
    results = []
    for pace in ['relaxed', 'balanced', 'active']:
        candidate = trip.model_copy(deep=True)
        candidate.time_constraints.days[0].pace.value = pace
        result = solve(candidate)
        results.append(sum(a.kind == 'visit' for a in result.itinerary.days[0].activities))
    assert results[0] < results[1] <= results[2], results


def test_full_days_with_equal_routes_share_the_required_visits(trip):
    trip.hotel_candidates = []
    trip.hotel_nights = 0
    trip.candidate_places = [place for place in trip.candidate_places if place.place_id != "food"]
    trip.must_visit_place_ids = [place.place_id for place in trip.candidate_places]
    for place, taxonomy in zip(trip.candidate_places,
                               ("nature_scenery", "culture_history", "photo_spot", "shopping_market"), strict=True):
        place.primary_taxonomy = Taxonomy(taxonomy)
        place.visit_duration_typical = 60
        place.always_open = True
    for day, busy in zip(trip.time_constraints.days, (480, 125), strict=True):
        day.meal_windows = []
        day.rest_minutes.value = 0
        day.start_location_id = day.end_location_id = "hotel"
        day.preferred_busy_minutes = busy
    for matrix, leg in ((trip.travel_time_matrix, 6), (trip.travel_distance_matrix, 700)):
        size = len(matrix.locations)
        matrix.values = [[leg if i != j else 0 for j in range(size)] for i in range(size)]

    result = solve(trip)
    assert [day["visits"] for day in result.metrics["days"]] == [2, 2]
    assert result.metrics["travel_minutes"] == 36
    assert result.metrics["waiting_minutes"] == 0


@pytest.mark.parametrize('violation', ['checkout_at_night', 'late_return', 'dinner_outside_window', 'fake_rest'])
def test_validator_independently_rejects_temporal_corruption(trip, violation):
    itinerary = solve(trip).itinerary.model_copy(deep=True)
    if violation == 'checkout_at_night':
        checkout = next(a for d in itinerary.days for a in d.activities if a.kind == 'check_out')
        checkout.arrival_time = checkout.start_time = '01:39'
        checkout.departure_time = '01:54'
    elif violation == 'late_return':
        itinerary.days[0].return_time = '23:00'
    elif violation == 'dinner_outside_window':
        meal = next(a for d in itinerary.days for a in d.activities if a.meal_type == 'dinner')
        meal.arrival_time = meal.start_time = '17:00'
        meal.departure_time = '17:45'
    else:
        rest = next(b for d in itinerary.days for b in d.time_blocks if b.kind == 'rest')
        rest.start_time, rest.end_time = '01:00', '02:00'
    assert not ItineraryValidator().check(itinerary, trip).validation.is_valid


def test_hotel_actual_service_restrictions_override_default_preferences(trip):
    trip.hotel_candidates[0].check_out_from = '10:00'
    trip.hotel_candidates[0].check_in_until = '15:00'
    result = solve(trip)
    assert next(a for d in result.itinerary.days for a in d.activities if a.kind == 'check_in').departure_time <= '15:00'
    assert next(a for d in result.itinerary.days for a in d.activities if a.kind == 'check_out').start_time >= '10:00'


def test_unrelated_night_market_is_not_added_to_fill_a_nature_trip(trip):
    for day in trip.time_constraints.days:
        day.preferences = [InterestConstraint(value='Nature',taxonomy_ids=['nature_scenery'],is_hard=False)]
    result = solve(trip)
    assert all(a.place_id != 'market' for d in result.itinerary.days for a in d.activities)


def test_structured_evening_suitability_influences_a_required_cafe_visit(trip):
    trip.must_visit_place_ids = ['cafe']
    next(p for p in trip.candidate_places if p.place_id == 'cafe').suitable_time_slots = ['evening']
    result = solve(trip)
    cafe = next(a for d in result.itinerary.days for a in d.activities if a.kind == 'visit' and a.place_id == 'cafe')
    assert cafe.start_time >= '18:00'


def test_slot_metrics_remain_exact_when_soft_weight_is_zero(trip):
    trip.weights.delta = 0
    trip.must_visit_place_ids = ['cafe']
    next(p for p in trip.candidate_places if p.place_id == 'cafe').suitable_time_slots = ['morning','afternoon','evening','evening']
    # The solver's optional slot indicators must describe actual times even when
    # the objective is indifferent, so independent metrics validation still passes.
    solve(trip)


def test_direct_engine_input_enforces_explicit_meal_times_even_with_wider_day_windows(trip):
    requirement = PlaceMealRequirement(role='dinner', first_day=1, minimum_count=1, is_hard=True,
        earliest_start='19:00', latest_end='20:00', provenance={'source':'user','evidence':'Dinner 19:00–20:00'})
    trip.meal_requirements = [requirement]
    result = solve(trip)
    dinner = next(a for a in result.itinerary.days[0].activities if a.meal_type == 'dinner')
    assert '19:00' <= dinner.start_time < dinner.departure_time <= '20:00'
    broken = result.itinerary.model_copy(deep=True)
    dinner = next(a for a in broken.days[0].activities if a.meal_type == 'dinner')
    dinner.arrival_time = dinner.start_time = '18:00'
    dinner.departure_time = '18:45'
    report = ItineraryValidator().check(broken, trip)
    assert any(f.rule == 'meal_window' and 'explicit required' in f.message for f in report.validation.violations)


def test_breaks_precede_the_transfer_and_require_an_eligible_origin(trip):
    for day in trip.time_constraints.days:
        day.rest_minutes.is_hard = True
    result = solve(trip)
    for day in result.itinerary.days:
        for block in day.time_blocks:
            if block.kind == 'rest':
                origin = next(a for a in day.activities if a.departure_time == block.start_time)
                assert origin.kind in {'visit', 'hotel_breakfast', 'check_in'}
        for activity in day.activities:
            assert activity.arrival_time == activity.start_time
    broken = result.itinerary.model_copy(deep=True)
    day = broken.days[0]
    first_meal = next(a for a in day.activities if a.kind == 'meal')
    rest = next(b for b in day.time_blocks if b.kind == 'rest')
    rest.start_time = first_meal.departure_time
    findings = ItineraryValidator().check(broken, trip).validation.violations
    assert any('Rest must follow' in issue.message for issue in findings)


def test_impossible_preferred_breakfast_does_not_penalize_transfer(trip):
    from types import SimpleNamespace
    from ai.planning.scheduling_policy import preferred_node_window
    day = trip.time_constraints.days[0]
    meal = next(m for m in day.meal_windows if m.type == 'breakfast')
    meal.start = meal.preferred_start = meal.preferred_end = '09:00'
    service = SimpleNamespace(kind='meal', meal='breakfast', duration=45)
    assert preferred_node_window(service, day, {}) is None


def test_evening_preference_requires_evidence_and_interest(trip):
    from ai.planning.scheduling_policy import evening_opportunity
    market = next(p for p in trip.candidate_places if p.place_id == 'market')
    window = [(1020, 1320)]
    assert evening_opportunity(market, window, [('shopping_market',)])
    assert not evening_opportunity(market, window, [('beach',)])
    assert not evening_opportunity(market, [(480, 1320)], [('shopping_market',)])


@pytest.mark.parametrize('hard', [False, True])
def test_start_only_dinner_reaches_solver_and_validator(trip, hard):
    requirement = PlaceMealRequirement(role='dinner', first_day=1, last_day=2, minimum_count=2,
        earliest_start='18:30', is_hard=hard, provenance={'source':'user','evidence':'Dinner at 18:30'})
    trip.meal_requirements = [requirement]
    trip.optimization.allow_restaurant_repeats = True  # The fixture has a single dinner restaurant.
    for day in trip.time_constraints.days:
        next(m for m in day.meal_windows if m.type=='dinner').required = True
    result = solve(trip)
    dinners = [a for d in result.itinerary.days for a in d.activities if a.meal_type=='dinner']
    assert len(dinners) == 2
    if hard:
        assert all(a.start_time >= '18:30' for a in dinners)
    else:
        from ai.planning.scheduling_policy import preferred_node_window
        for day in result.itinerary.days:
            dinner = next(a for a in day.activities if a.meal_type == 'dinner')
            assert preferred_node_window(dinner, trip.time_constraints.days[day.day-1], {},
                                         trip.meal_requirements) == (1110, 1110)
            assert '18:00' <= dinner.start_time < dinner.departure_time <= '21:00'
    assert requirement.latest_end is None
