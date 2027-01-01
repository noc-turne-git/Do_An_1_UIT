"""Recompute validity from source input and ordered output; no solver/model imports."""
from collections import Counter
from dataclasses import dataclass
from math import isclose
import json

from shared.contracts import Finding, ValidationResult, clock_minutes
from shared.planning_endpoints import CABLE_CAR_NOTE, OPEN_ROUTE_WARNING, VIRTUAL_IDS, day_endpoints
from shared.taxonomy import Taxonomy, matches_interest, planning_interest, planning_place_tags
from ai.planning.itinerary_edits import (
    HOTEL_CHANGE, LOST_MEAL, TIME_SHIFT_PER_MINUTE, UNMET_PREFERRED_VISIT, baseline_meals, change_weight,
    fills_replacement, is_replaced, matches_visit, replacement_groups, requested_duration, slot_key, start_bounds,
)
from ai.planning.meal_requirements import meal_matches, same_day_meal_limit, trip_meal_limit
from ai.planning.scheduling_policy import type_day_allowance, dish_allowance, meal_specialty, DISH_REPEAT_WEIGHT
from ai.planning.price_limits import price_target_matches, snapshot_limit_status
from ai.planning.routing_matrix import itinerary_routing_legs
from ai.planning.scheduling_policy import (
    EVENING_BONUS, EXCESS_GAP_WEIGHT, IDLE_WEIGHT, TIME_SCALE, TIME_SLOTS,
    CHECK_IN_REST_MAX, CHECK_IN_REST_WEIGHT, REST_ORIGINS, check_in_rest_target, day_bounds, evening_opportunity,
    full_day, gap_allowance,
    preferred_node_window,
    score_denominators, visit_category, visit_mismatch, visit_preferences, repeat_rules,
    LONG_GAP_MINUTES, LONG_GAP_WEIGHT, WITHIN_ALLOWANCE_WEIGHT, MAJOR_ATTRACTION_WEIGHT, major_attractions,
    IDLE_MINUTE_WEIGHT,
    DISH_FAMILY, RELATED_DISH_WEIGHT,
    eligible_visit_count, road_policy, visit_shortfall_weight, visit_fits_day, visit_gap_rule,
)
from ai.planning.quality import BUDGET_CAUSE_TEXT, budget_cause
from ai.planning.constraints import (activity_cost_status, budget_floor_twice, room_midpoints_twice, covered_by_pass, pass_by_place, budget_cost_categories, budget_limit, cost_group, cost_in_scope, legacy_transport_rate,
                                     is_restaurant, meal_score, money_status, opening_windows,
                                     transport_mode_allowed, unlimited_cost_reference, budget_target_twice,
                                     MEALS, MISSED_MEAL_WEIGHT, REPEATED_RESTAURANT_WEIGHT)
from ai.planning.constraints import clock

RULES = ["input_integrity", "price_integrity", "travel_time", "overlap", "opening_hours", "visit_duration",
         "day_start_window", "day_end_window", "meal_window", "activity_count", "rest_time", "must_visit",
         "budget", "summary_consistency", "candidate_scope", "route", "hotel", "score", "distance", "waiting", "meal_repeat",
         "visit_requirement", "keep_itinerary",
         "empty_day", "day_balance", "visit_shortage", "budget_target"]


@dataclass
class ValidationReport:
    validation: ValidationResult
    groups: dict
    metrics: dict

    def as_dict(self):
        return dict(validation=self.validation.model_dump(mode="json"), groups=self.groups, recomputed_metrics=self.metrics)


class ItineraryValidator:
    async def validate(self, itinerary, planning_input, *, low_price_confidence=.5):
        return self.check(itinerary, planning_input, low_price_confidence=low_price_confidence).validation

    def check(self, itinerary, p, *, metrics=None, low_price_confidence=.5):
        p.check_execution_contract()
        violations, warnings = [], []
        requirement_results = {requirement.requirement_id: "unknown" for requirement in p.meal_requirements}
        requirement_results.update({f"price:{cap.id}": "unknown" for cap in p.price_limits})
        requirement_results.update({item.requirement_id: "unknown" for item in p.visit_requirements})
        groups = {rule: "PASS" for rule in RULES}
        if not p.visit_requirements:
            groups["visit_requirement"] = "N/A"
        if p.baseline is None:
            groups["keep_itinerary"] = "N/A"
        if not any(d.meal_windows for d in p.time_constraints.days):
            groups["meal_window"] = "N/A"
        if not p.hotel_candidates:
            groups["hotel"] = "N/A"
        if p.budget.amount is None:
            groups["budget"] = "N/A"
        if not any(d.rest_minutes.value for d in p.time_constraints.days):
            groups["rest_time"] = "N/A"
        places = {place.place_id: place for place in p.candidate_places}
        place_tags = {place_id: planning_place_tags(place) for place_id, place in places.items()}
        hotels = {h.place_id: h for h in p.hotel_candidates}
        locations = {pid: i for i, pid in enumerate(p.travel_time_matrix.locations)}
        provenance = p.travel_distance_matrix.provenance
        distance_limit = provenance.daily_distance_limit_m if provenance is not None else None
        limit = budget_limit(p.budget)
        total_low = total_high = total_travel = distance = waiting = total_score = 0
        visit_score_total = meal_score_total = total_rest = 0
        category_days = Counter()
        variety = repeat_rules(p)
        dishes_scheduled = Counter()
        dish_day_counts = Counter()
        road = road_policy(p.travel_distance_matrix.mode)
        road_excess_m = 0
        long_legs_m = 0
        visit_supply = eligible_visit_count(p)
        shortfall_weight = visit_shortfall_weight(p, visit_supply)
        pace_penalty = time_penalty = fit_penalty = long_gaps = 0
        visit_den, meal_score_den, hotel_den = score_denominators(p, visit_supply)
        score_hotel = 0
        recomputed = {}

        unset = object()
        def fail(rule, message, day=None, pid=None, *, actual=unset, expected=unset):
            groups[rule] = "FAIL"
            def detail(value):
                if value is unset:
                    return None
                if value is None:
                    return "Không có"
                return value if isinstance(value, (int, str)) else json.dumps(value, ensure_ascii=False, default=str)
            violations.append(Finding(type=rule+"_violation", rule=rule, severity="hard", message=message, day=day, place_id=pid,
                                      actual=detail(actual), expected=detail(expected)))

        def warn(rule, message, day=None, pid=None, *, actual=None, expected=None):
            warnings.append(Finding(type=rule+"_warning", rule=rule, severity="soft", message=message, day=day, place_id=pid,
                                    actual=actual, expected=expected))

        def finish():
            valid = not violations
            missing = p.optimization.budget_profile != "legacy" and any(w.rule == "meal_coverage" for w in warnings)
            result = ValidationResult(trip_id=p.trip_id, is_valid=valid, violations=violations, warnings=warnings,
                checked_rules=RULES, suggested_action=("ask_user" if missing else "accept") if valid else "fail",
                requirement_results=requirement_results,
                recomputed=dict(cost_in_scope=dict(min=total_low, max=total_high), budget_limit=limit,
                                total_travel_minutes=total_travel, total_scheduled_places=sum(len(d.activities) for d in itinerary.days)))
            return ValidationReport(result, groups, recomputed)

        if itinerary.map_only_places != p.map_only_places:
            fail("input_integrity", "Map markers differ from planning input")
        routed = {a.place_id for day in itinerary.days for a in day.activities}
        routed.update(pid for day in itinerary.days for pid in (day.start_location_id, day.end_location_id))
        access = {key: point for key, point in p.road_access_points.items() if key in routed}
        if itinerary.road_access_points != access:
            fail("input_integrity", "Road access points differ from planning input")
        for key, point in access.items():
            warn("travel_time", CABLE_CAR_NOTE if point.visit_includes_cable_car
                 else f"Tuyến đường bộ đến {point.label}. Chưa tính chặng đi tàu.", pid=key)
        for name in p.routing_omissions:
            warn("travel_time", f"Đã bỏ {name} vì không tìm được đường bộ đến địa điểm này.")
        for pin in p.map_only_places:
            warn("travel_time", f"{pin.name} chỉ hiển thị trên bản đồ, chưa có trong lịch trình đường bộ.", pid=pin.place_id)
        if itinerary.status != "feasible":
            fail("input_integrity", f"No feasible itinerary to validate: {itinerary.diagnostics.native_solver_status or itinerary.status}",
                 actual=itinerary.diagnostics.native_solver_status or itinerary.status, expected="OPTIMAL/FEASIBLE có lịch trình")
        if itinerary.trip_id != p.trip_id or itinerary.currency != p.budget.currency:
            fail("input_integrity", "Trip identity or currency differs", actual=[str(itinerary.trip_id), itinerary.currency], expected=[str(p.trip_id), p.budget.currency])
        categories = budget_cost_categories(p)
        if itinerary.budget_cost_categories != categories and (
                itinerary.budget_cost_categories is not None or p.travel_cost_per_km is None):
            fail("summary_consistency", "Itinerary cost categories differ from planning input",
                 actual=itinerary.budget_cost_categories, expected=categories)
        if [(d.day, d.date) for d in itinerary.days] != [(d.day, d.date) for d in p.time_constraints.days]:
            fail("input_integrity", "Day count, numbering or dates differ", actual=[(d.day, str(d.date)) for d in itinerary.days], expected=[(d.day, str(d.date)) for d in p.time_constraints.days])
        if any(day.date is None for day in p.time_constraints.days):
            warn("opening_hours", "Chưa cung cấp ngày cụ thể; cần kiểm tra lại giờ mở cửa và ngoại lệ theo ngày khi chốt ngày đi.")
        if itinerary.price_snapshots != p.price_snapshots:
            fail("price_integrity", "Itinerary price evidence differs from the active planning input")
        for place_id, price_snapshot in p.price_snapshots.items():
            if not price_snapshot.matches_evaluation():
                fail("price_integrity", "Price snapshot differs from Agent C evidence", pid=place_id)
        route = itinerary.routing_estimate
        if itinerary.status == "feasible" and (
                (route is None) != (provenance is None) or route is not None and
                (route.provenance != provenance or route.mode != p.travel_distance_matrix.mode)):
            fail("route", "Routing estimate mode or provenance differs from the active input")
        if route is not None and (route.legs is not None or p.travel_distance_matrix.estimated_pairs):
            if route.legs != itinerary_routing_legs(p, itinerary.days):
                fail("route", "Saved routing legs differ from the active input")
        unknown = {a.place_id for day in itinerary.days for a in day.activities} - (places.keys() | hotels.keys())
        unknown |= {d.place_id for d in itinerary.dropped_places} - places.keys()
        if unknown:
            fail("candidate_scope", "IDs outside selected input: " + ", ".join(sorted(unknown)), actual=sorted(unknown), expected=sorted(places.keys() | hotels.keys()))
        hotel = hotels.get(itinerary.selected_hotel_id)
        if p.hotel_candidates and hotel is None:
            fail("hotel", "Exactly one selected candidate hotel is required", actual=itinerary.selected_hotel_id or "Không có", expected=list(hotels))
        if not p.hotel_candidates and itinerary.selected_hotel_id is not None:
            fail("candidate_scope", "Hotel was not an input candidate", actual=itinerary.selected_hotel_id, expected="Không chọn khách sạn")
        if hotel and hotel.place_id in p.avoid_place_ids:
            fail("must_visit", "Avoided hotel was selected", pid=hotel.place_id)
        if itinerary.hotel_nights != (p.hotel_nights if hotel else 0):
            fail("hotel", "Incorrect number of nights", actual=itinerary.hotel_nights, expected=p.hotel_nights if hotel else 0)
        visited = {activity.place_id for day in itinerary.days for activity in day.activities}
        unverified = [pid for pid in visited & places.keys()
                      if places[pid].data_quality and not places[pid].data_quality.opening_hours_verified]
        if unverified:
            warn("opening_hours", f"Giờ mở cửa của {len(unverified)} địa điểm trong lịch chưa được xác minh.")
        for group in p.required_place_groups:
            count = len(visited.intersection(group.place_ids))
            if count < group.min_count:
                fail("activity_count", f"Required venue group not served: {group.constraint_id}",
                     actual=count, expected=group.min_count)
        for pref in p.time_constraints.required_interests:
            try:
                tags = planning_interest(pref, p.interest_types)
            except ValueError as exc:
                fail("input_integrity", str(exc))
                continue
            if not (hotel and Taxonomy.hotel in tags) and not any(
                matches_interest(place_tags.get(activity.place_id, ()), tags)
                for day in itinerary.days for activity in day.activities
            ):
                fail("activity_count", f"Hard trip interest is not served: {pref.value}", expected=list(tags))
        if violations:
            for rule in groups:
                if groups[rule] == "PASS":
                    groups[rule] = "SKIPPED"
            return finish()

        estimated_free_total = False
        visits = Counter()
        meals_by_place = Counter()
        hotel_events = Counter()
        penalties, penalty_days, daily_metrics = [], [], []
        missing_meals, day_visits = [], []
        tickets, bought = pass_by_place(p), {}
        transport_rate = legacy_transport_rate(p)
        breakdown = {g: dict(min=0, max=0) for g in ("activities", "food", "accommodation")}
        if transport_rate is not None:
            breakdown["transport"] = dict(min=0, max=0)
        for source_day, output_day in zip(p.time_constraints.days, itinerary.days):
            num = source_day.day
            if not transport_mode_allowed(source_day, p.travel_time_matrix.mode):
                fail("route", "Routing matrix conflicts with hard transport mode", num,
                     actual=p.travel_time_matrix.mode, expected=source_day.transport_mode.value)
            left = clock_minutes(source_day.activity_window.start.value)
            right = clock_minutes(source_day.activity_window.end.value)
            available_start, available_end = day_bounds(source_day)
            actual_start, actual_end = day_endpoints(source_day, p.hotel_nights, itinerary.selected_hotel_id)
            if (output_day.start_location_id, output_day.end_location_id) != (actual_start, actual_end):
                fail("route", "Day endpoints differ from the endpoint policy", num,
                     actual=[output_day.start_location_id, output_day.end_location_id], expected=[actual_start, actual_end])
            route_ids = [actual_start, *(activity.place_id for activity in output_day.activities), actual_end]
            for pid in route_ids:
                i = locations[pid]
                if p.travel_time_matrix.values[i][i] is None:
                    fail("route", "Routing coordinates are unavailable", num, pid)
                    return finish()
            for origin, destination in zip(route_ids, route_ids[1:]):
                if p.travel_time_matrix.values[locations[origin]][locations[destination]] is None:
                    fail("route", f"Transfer from {origin} to {destination} is unavailable", num, destination)
                    return finish()
            if actual_start in VIRTUAL_IDS or actual_end in VIRTUAL_IDS:
                warn("route", OPEN_ROUTE_WARNING, num)
            previous_id = actual_start
            if actual_start not in VIRTUAL_IDS and output_day.departure_time is None:
                fail('route', 'A located day start requires its actual departure time', num)
            previous_end = clock_minutes(output_day.departure_time) if output_day.departure_time else available_start
            if previous_end < available_start or previous_end > available_end:
                fail('day_start_window', 'Day departure lies outside operational availability', num)
            if actual_start in VIRTUAL_IDS and output_day.departure_time is not None:
                fail('route', 'An open start cannot report a known departure time', num)
            gaps, busy_intervals = [], []
            categories = Counter()
            rest_deadlines = {}
            day_duration = day_travel = 0
            day_low = day_high = day_waiting = day_count = 0
            meal_counts = Counter()
            early = late = 0
            distance_before_day = distance
            estimated_free_day = False
            checkout_end, hotel_breakfast_end = None, None
            for index, activity in enumerate(output_day.activities):
                pid, kind = activity.place_id, activity.kind or "visit"
                start, end = clock_minutes(activity.start_time), clock_minutes(activity.departure_time)
                arrival = clock_minutes(activity.arrival_time)
                place = places.get(pid)
                low = high = expected_duration = 0
                if kind in {"visit", "meal"}:
                    if place is None:
                        fail("candidate_scope", "Hotel treated as an ordinary attraction/restaurant", num, pid, actual=[pid, kind], expected=list(places))
                        continue
                    if pid in p.avoid_place_ids:
                        fail("must_visit", "Avoided candidate was scheduled", num, pid, actual=pid, expected="Không có trong avoid_place_ids")
                    if (kind == "meal") != is_restaurant(place):
                        fail("meal_window", "Activity kind differs from source restaurant taxonomy", num, pid, actual=kind, expected="meal" if is_restaurant(place) else "visit")
                    low, high = place.estimated_total_cost.min, place.estimated_total_cost.max
                    expected_duration = place.visit_duration_typical
                    if (kind == "meal" and (p.meal_requirements or p.optimization.prefer_meals)
                            and requested_duration(p, pid) is None):
                        expected_duration = max(expected_duration, *(m.duration_minutes for m in source_day.meal_windows
                                                                     if m.type == activity.meal_type), 0)
                    score = meal_score(place, activity.meal_type) if kind == "meal" else place.score_places
                    if score is None:
                        fail("meal_window", "Restaurant has no compatible score for this meal", num, pid,
                             actual=activity.meal_type, expected=list(place.meal_scores))
                    else:
                        total_score += score
                        if kind == 'visit':
                            visit_score_total += score
                        else:
                            meal_score_total += score
                    windows = opening_windows(place.opening_hours, source_day.date, always_open=place.always_open)
                    if not any(left <= start <= end <= right for left, right in windows):
                        fail("opening_hours", "Activity does not fit a source opening interval", num, pid,
                             actual=[activity.start_time, activity.departure_time], expected=windows)
                    if activity.types != place.types:
                        fail("input_integrity", "Activity types differ from source", num, pid, actual=activity.types, expected=place.types)
                    if kind == "visit":
                        visits[pid] += 1
                        interests = [tags for pref in source_day.preferences if (tags := planning_interest(pref, p.interest_types))]
                        fit_penalty += visit_mismatch(place, interests)/visit_den
                        if evening_opportunity(place, windows, interests) and start >= TIME_SLOTS['evening'][0]:
                            fit_penalty -= EVENING_BONUS/visit_den
                        if category := visit_category(place):
                            categories[category] += 1
                    else:
                        meals_by_place[pid] += 1
                        if specialty := meal_specialty(place):
                            dishes_scheduled[specialty] += 1
                            dish_day_counts[specialty, num] += 1
                    day_count += 1
                    if place.price_confidence_score is not None and place.price_confidence_score < low_price_confidence:
                        warn("price_integrity", "Low price confidence", num, pid)
                else:
                    if hotel is None or pid != hotel.place_id:
                        fail("hotel", "Hotel service belongs to a hotel that was not selected", num, pid, actual=pid, expected=itinerary.selected_hotel_id or "Không có")
                        continue
                    if kind == "check_in":
                        expected_duration = hotel.service_duration(p.hotel_service_minutes)
                        low = high = hotel.nightly_cost*p.hotel_nights
                        score_hotel += hotel.score
                        if (num != 1 or start < clock_minutes(hotel.check_in)
                                or hotel.check_in_until and end > clock_minutes(hotel.check_in_until)):
                            fail("hotel", "Check-in violates its day or hotel service window", num, pid,
                                 actual=[num, activity.start_time], expected=f"Ngày 1, bắt đầu >= {hotel.check_in}")
                        hotel_events["check_in"] += 1
                    elif kind == "check_out":
                        expected_duration = hotel.service_duration(p.hotel_service_minutes)
                        checkout_end = end
                        if (num != p.hotel_nights+1 or end > clock_minutes(hotel.check_out)
                                or hotel.check_out_from and start < clock_minutes(hotel.check_out_from)):
                            fail("hotel", "Invalid checkout day or deadline", num, pid, actual=[num, activity.departure_time], expected=f"Ngày {p.hotel_nights+1}, kết thúc <= {hotel.check_out}")
                        hotel_events["check_out"] += 1
                    elif kind == "hotel_breakfast":
                        expected_duration = hotel.breakfast_duration_minutes
                        hotel_breakfast_end = end
                        if not hotel.breakfast_included or not 2 <= num <= p.hotel_nights+1 or not (
                            clock_minutes(hotel.breakfast_start) <= start and end <= clock_minutes(hotel.breakfast_end)):
                            fail("hotel", "Hotel breakfast entitlement/service window violated", num, pid,
                                 actual=[num, activity.start_time, activity.departure_time, hotel.breakfast_included],
                                 expected=f"Có quyền ăn sáng, ngày 2..{p.hotel_nights+1}, trong {hotel.breakfast_start}–{hotel.breakfast_end}")
                        if activity.meal_type != "breakfast":
                            fail("meal_window", "Hotel breakfast has incorrect meal type", num, pid, actual=activity.meal_type or "Không có", expected="breakfast")
                        day_count += 1
                    else:
                        fail("input_integrity", "Unknown activity kind", num, pid, actual=kind, expected="visit, meal, hotel_breakfast, check_in, check_out")
                if end-start != expected_duration:
                    fail("visit_duration", "Duration differs from source typical/service duration", num, pid, actual=end-start, expected=expected_duration)
                day_duration += end-start
                if kind in REST_ORIGINS:
                    rest_deadlines[end] = (max((z for a, z in windows if a <= start <= end <= z), default=end)
                                           if kind == 'visit' else available_end)
                busy_intervals.append((start, end))
                preferred = preferred_node_window(activity, source_day, hotels, p.meal_requirements)
                if preferred:
                    time_penalty += (max(0, preferred[0]-start)+max(0, start-preferred[1]))/(TIME_SCALE*len(itinerary.days))
                if kind == 'visit' and place.suitable_time_slots and not any(
                        TIME_SLOTS[slot][0] <= start and end <= TIME_SLOTS[slot][1] for slot in place.suitable_time_slots):
                    time_penalty += 1/len(itinerary.days)
                if start < available_start or end > available_end:
                    fail('day_start_window' if start < available_start else 'day_end_window',
                         'Activity lies outside operational availability', num, pid)
                fare_low, fare_high = low, high
                ticket = tickets.get(pid) if kind == "visit" else None
                if covered_by_pass(ticket, num-1, bought):
                    low = high = 0
                if activity.shared_pass_key != (ticket.product_key if ticket else None):
                    fail("price_integrity", "Shared ticket differs from the planning input", num, pid,
                         actual=activity.shared_pass_key or "Không có",
                         expected=ticket.product_key if ticket else "Không có")
                if activity.estimated_total_cost is None or (activity.estimated_total_cost.min, activity.estimated_total_cost.max) != (low, high):
                    fail("price_integrity", "Activity cost differs from source min/max", num, pid,
                         actual=activity.estimated_total_cost.model_dump() if activity.estimated_total_cost else "Không có", expected=[low, high])
                evidence = p.price_snapshots.get(pid)
                if p.price_snapshots and kind in {"visit", "meal", "check_in"}:
                    charge = evidence.group_cost() if evidence else None
                    if kind == "check_in":
                        rate = hotel.room_rate
                        matches = (charge is not None and rate is not None and charge == rate.group_per_night
                                   and high == charge.max * p.hotel_nights
                                   and rate.price_status == evidence.evaluated_status)
                    else:
                        matches = charge is not None and (fare_low, fare_high) == (charge.min, charge.max)
                    if not matches or evidence.currency != itinerary.currency:
                        fail("price_integrity", "Activity charge differs from normalized price evidence", num, pid)
                expected_status = activity_cost_status(p, pid, kind, low, high)
                estimated_free_day |= (expected_status == "ESTIMATED_FREE"
                                       and cost_in_scope(p.budget, cost_group(kind, place.budget_category
                                                                            if place else None)))
                if activity.price_status != expected_status:
                    fail("price_integrity", "Incorrect activity price status", num, pid, actual=activity.price_status, expected=expected_status)
                if kind in {"meal", "hotel_breakfast"}:
                    meal_counts[activity.meal_type] += 1
                    windows = [m for m in source_day.meal_windows if m.type == activity.meal_type]
                    if not windows or not any(clock_minutes(w.start) <= start and end <= clock_minutes(w.end) for w in windows):
                        fail("meal_window", "Meal does not fit its configured window", num, pid,
                             actual=[activity.meal_type, activity.start_time, activity.departure_time], expected=[(w.type, w.start, w.end) for w in source_day.meal_windows])
                elif activity.meal_type is not None:
                    fail("meal_window", "Non-meal activity carries a meal type", num, pid, actual=activity.meal_type, expected="Không có meal_type")
                i, j = locations[previous_id], locations[pid]
                travel = p.travel_time_matrix.values[i][j]
                meters = p.travel_distance_matrix.values[i][j]
                if index and road:
                    long_legs_m += max(0, meters-road.leg_soft_meters)
                open_start = previous_id in VIRTUAL_IDS
                expected_leg = None if open_start else travel
                expected_arrival = start if open_start or index else previous_end+travel
                if activity.travel_minutes_from_previous != expected_leg or arrival != expected_arrival:
                    fail("travel_time", "Recorded arrival or travel differs from the expected leg", num, pid,
                         actual=[activity.travel_minutes_from_previous, arrival], expected=[expected_leg, expected_arrival])
                if start < previous_end+travel:
                    fail("overlap", "Insufficient transfer time or overlapping activity", num, pid, actual=start, expected=f">= {previous_end+travel} phút")
                if not open_start:
                    day_waiting += max(0, start-previous_end-travel)
                    gaps.append((previous_end, start-travel))
                    busy_intervals.append((start-travel, start))
                day_travel += travel
                if start < left:
                    if source_day.activity_window.start.is_hard:
                        fail("day_start_window", "Activity starts before hard boundary", num, pid, actual=start, expected=f">= {left} phút")
                    early = max(early, left-start)
                if end > right:
                    if source_day.activity_window.end.is_hard:
                        fail("day_end_window", "Activity ends after hard boundary", num, pid, actual=end, expected=f"<= {right} phút")
                    late = max(late, end-right)
                group = cost_group(kind, place.budget_category if place is not None else None)
                breakdown[group]["min"] += low
                breakdown[group]["max"] += high
                if cost_in_scope(p.budget, group):
                    day_low += low
                    day_high += high
                if transport_rate is not None:
                    transport = (meters * transport_rate + 999) // 1000
                    breakdown["transport"]["min"] += transport
                    breakdown["transport"]["max"] += transport
                    day_low += transport
                    day_high += transport
                total_travel += travel
                distance += meters
                previous_id, previous_end = pid, end
            i, j = locations[previous_id], locations[actual_end]
            travel = p.travel_time_matrix.values[i][j]
            meters = p.travel_distance_matrix.values[i][j]
            return_time = previous_end+travel
            day_travel += travel
            busy_intervals.append((previous_end, return_time))
            if return_time > available_end:
                fail('day_end_window', 'Return lies outside operational availability', num)
            open_return = previous_id in VIRTUAL_IDS or actual_end in VIRTUAL_IDS
            expected_leg = None if open_return else travel
            expected_time = None if open_return else return_time
            reported_time = clock_minutes(output_day.return_time) if output_day.return_time is not None else None
            if (output_day.return_travel_minutes, reported_time) != (expected_leg, expected_time):
                fail("route", "Return time or travel differs from the expected leg", num,
                     actual=[output_day.return_travel_minutes, reported_time], expected=[expected_leg, expected_time])
            if return_time > right and source_day.activity_window.end.is_hard:
                fail("day_end_window", "Return occurs after hard boundary", num, actual=return_time, expected=f"<= {right} phút")
            late = max(late, return_time-right)
            total_travel += travel
            distance += meters
            if road:
                road_excess_m += max(0, distance-distance_before_day-road.daily_soft_meters)
            if distance_limit is not None:
                day_distance = distance - distance_before_day
                if day_distance > distance_limit:
                    fail("distance", "Daily transfer distance exceeds the configured limit", num,
                         actual=day_distance, expected=distance_limit)
            if transport_rate is not None:
                transport = (meters * transport_rate + 999) // 1000
                breakdown["transport"]["min"] += transport
                breakdown["transport"]["max"] += transport
                day_low += transport
                day_high += transport
            if hotel and num == p.hotel_nights+1 and checkout_end is not None:
                checkout_start = checkout_end - hotel.service_duration(p.hotel_service_minutes)
                if hotel_breakfast_end is not None and hotel_breakfast_end > checkout_start:
                    fail("hotel", "Included breakfast must precede checkout", num, actual=hotel_breakfast_end, expected=f"<= {checkout_start} phút")
            restaurant_counts = Counter(a.place_id for a in output_day.activities if a.kind == "meal")
            for place_id, count in restaurant_counts.items():
                repeat_limit = same_day_meal_limit(p.meal_requirements, num, place_id, len(p.time_constraints.days))
                if count > repeat_limit:
                    fail("meal_repeat", "Restaurant repeated on the same day", num, pid=place_id,
                         actual=count, expected=f"<= {repeat_limit}")
            for meal in source_day.meal_windows:
                count = meal_counts[meal.type]
                if (meal.required and count != 1) or count > 1:
                    fail("meal_window", f"Meal {meal.type} has {count} services", num, actual=count, expected="= 1" if meal.required else "<= 1")
                elif not count and p.optimization.prefer_meals:
                    meal_start = max(available_start, clock_minutes(meal.start))
                    meal_end = min(available_end, clock_minutes(meal.end))
                    options = [
                        place for place in p.candidate_places
                        if place.place_id not in p.avoid_place_ids and is_restaurant(place)
                        and meal_score(place, meal.type) is not None
                        and any(min(meal_end, close) - max(meal_start, start) >= max(place.visit_duration_typical, meal.duration_minutes)
                                for start, close in opening_windows(place.opening_hours, source_day.date, always_open=place.always_open))
                    ]
                    included = (meal.type == "breakfast" and hotel is not None and hotel.breakfast_included
                                and 2 <= num <= p.hotel_nights + 1 and min(meal_end, clock_minutes(hotel.breakfast_end))
                                - max(meal_start, clock_minutes(hotel.breakfast_start)) >= hotel.breakfast_duration_minutes)
                    missing_meals.append((num, meal.type, options, included))
            counts = source_day.target_activity_count
            if (counts.min.is_hard and day_count < counts.min.value or
                    counts.max.is_hard and day_count > counts.max.value or
                    counts.target.is_hard and day_count != counts.target.value):
                fail("activity_count", "Activity count violates hard limit", num, actual=day_count, expected=[counts.min.value, counts.max.value])
            category_days.update(categories.keys())
            for category, count in categories.items():
                rule = variety[category]
                fit_penalty += rule.daily_cost(count)/visit_den
                if rule.daily_step and count > rule.daily_allowed:
                    warn('diversity', f'Loại trải nghiệm {category} xuất hiện {count} lần trong ngày, vượt mức ưu tiên {rule.daily_allowed}.', num)
            day_rest = bounded_blocks = 0
            breaks = {}
            previous_block_end = available_start
            for block in output_day.time_blocks:
                a = clock_minutes(block.start_time)
                z = clock_minutes(block.end_time) if block.end_time is not None else None
                if a < previous_block_end or a < available_start or a > available_end:
                    fail('rest_time', 'Time blocks overlap or lie outside availability', num)
                if z is None:
                    if block.kind != 'free_time' or a != return_time or (open_return and output_day.activities):
                        fail('rest_time', 'Unbounded free time must begin at a known route end or on a free day', num)
                    previous_block_end = available_end
                    continue
                previous_block_end = z
                if z <= a or z > available_end or not any(x <= a <= z <= y for x, y in gaps):
                    fail('rest_time', 'Bounded rest/free time must fit an actual waiting gap', num)
                if any(a < y and z > x for x, y in busy_intervals):
                    fail('overlap', 'Rest/free time overlaps travel or an activity', num)
                bounded_blocks += z-a
                if block.kind == 'rest':
                    if z > rest_deadlines.get(a, -1):
                        fail('rest_time', 'Rest must follow a visit within opening hours or an active hotel service', num)
                    breaks[a] = z-a
                    if z-a < min(15, source_day.rest_minutes.value):
                        fail('rest_time', 'Rest block is shorter than its scheduling minimum', num)
                    day_rest += z-a
            for begin, finish_gap in gaps:
                idle = finish_gap-begin-breaks.get(begin, 0)
                long_gaps += EXCESS_GAP_WEIGHT * max(0, idle-gap_allowance(source_day))
                if idle > LONG_GAP_MINUTES:
                    long_gaps += LONG_GAP_WEIGHT * (idle-LONG_GAP_MINUTES)
                    warn('waiting', f'Long unscheduled interval ({idle} minutes)', num)
            if check_in := next((a for a in output_day.activities if a.kind == 'check_in'), None):
                after_check_in = breaks.get(clock_minutes(check_in.departure_time), 0)
                deviation = max(0, check_in_rest_target(source_day)-after_check_in, after_check_in-CHECK_IN_REST_MAX)
                time_penalty += CHECK_IN_REST_WEIGHT*deviation/(TIME_SCALE*len(itinerary.days))
            if bounded_blocks != day_waiting:
                fail('waiting', 'Rest/free blocks do not account for actual waiting time', num,
                     actual=bounded_blocks, expected=day_waiting)
            if (source_day.rest_minutes.is_hard and output_day.activities and day_rest < source_day.rest_minutes.value
                    or day_rest > source_day.rest_minutes.value):
                fail('rest_time', 'Allocated rest differs from its scheduling constraint', num,
                     actual=day_rest, expected=source_day.rest_minutes.value)
            total_rest += day_rest
            soft_misses = []
            for pref in source_day.preferences:
                try:
                    types = planning_interest(pref, p.interest_types)
                except ValueError as exc:
                    fail("input_integrity", str(exc), num)
                    continue
                match = (hotel and num <= p.hotel_nights + 1 and Taxonomy.hotel in types) or any(
                    matches_interest(place_tags.get(a.place_id, ()), types) for a in output_day.activities
                )
                if pref.is_hard and not match:
                    fail("activity_count", "Hard daily interest is not served", num,
                         actual=[list(place_tags.get(a.place_id, ())) for a in output_day.activities], expected=list(types))
                if not pref.is_hard:
                    if not types:
                        warn("activity_count", f"Unmapped optional interest: {pref.value}", num)
                    soft_misses.append(int(not match))
            def norm(value, denominator):
                return 0 if denominator <= 0 else min(1, max(0, value)/denominator)
            visit_count = sum((a.kind or "visit") == "visit" for a in output_day.activities)
            count_penalty = (norm(abs(visit_count-p.target_activities_per_day), counts.max.value-counts.min.value)
                             if p.target_activities_per_day is not None else 0)
            window_penalty = norm(early+max(0, late), right-left)
            rest_penalty = norm(max(0, source_day.rest_minutes.value*bool(output_day.activities)-day_rest),
                                0 if source_day.rest_minutes.is_hard else source_day.rest_minutes.value)
            target, preferred_max, busy_budget = visit_preferences(source_day, p.target_activities_per_day)
            if p.optimization.prefer_meals and full_day(left, right):
                day_visits.append((source_day, visit_count, target))
            if (full_day(left, right) and visit_count >= 3 and not any(
                    a.kind == 'visit' and clock_minutes(a.start_time) < 720 for a in output_day.activities)):
                pace_penalty += 1/(8*len(itinerary.days))
            if target is not None and p.target_activities_per_day is None:
                if target > 0 and full_day(left, right) and p.optimization.prefer_meals:
                    pace_penalty += shortfall_weight*max(0, target-visit_count)/(target*len(itinerary.days))
                    desired = [tags for pref in source_day.preferences if (tags := planning_interest(pref, p.interest_types))]
                    if len(itinerary.days) > 1 and not desired:
                        pace_penalty += max(0, target-1-visit_count)/(target*len(itinerary.days))
                    if not any((a.kind or "visit") == "visit" and a.place_id in places
                               and not visit_mismatch(places[a.place_id], desired) for a in output_day.activities):
                        pace_penalty += 1/len(itinerary.days)
                        warn("pace", "Ngày này chưa có điểm tham quan phù hợp với sở thích.", num)
                pace_penalty += max(0, visit_count-target)/(max(1, target)*len(itinerary.days))
            if preferred_max is not None:
                pace_penalty += 2*max(0, visit_count-preferred_max)/(max(1, preferred_max)*len(itinerary.days))
            if busy_budget:
                pace_penalty += max(0, day_duration+day_travel-busy_budget)/(busy_budget*len(itinerary.days))
            daily_metrics.append(dict(day=num, pace=source_day.pace.value, visit_target=target,
                preferred_visit_max=preferred_max, preferred_busy_minutes=busy_budget, visits=visit_count,
                busy_minutes=day_duration+day_travel, rest_minutes=day_rest, waiting_minutes=day_waiting,
                availability=[clock(available_start),clock(available_end)], departure_time=output_day.departure_time,
                route_end=clock(return_time)))
            preference_penalty = norm(sum(soft_misses), len(soft_misses))
            penalties.extend([count_penalty, window_penalty, rest_penalty, preference_penalty])
            penalty_days.append(dict(day=num, visit_count=visit_count, target=p.target_activities_per_day,
                count=count_penalty, window=window_penalty, rest=rest_penalty, preferences=preference_penalty))
            if output_day.day_total_cost is None or (output_day.day_total_cost.min, output_day.day_total_cost.max) != (day_low, day_high):
                fail("summary_consistency", "Day cost does not equal independently recomputed scope", num,
                     actual=output_day.day_total_cost.model_dump() if output_day.day_total_cost else "Không có", expected=[day_low, day_high])
            expected_day_status = money_status(day_low, day_high, estimated_free=estimated_free_day)
            if output_day.price_status != expected_day_status:
                fail("price_integrity", "Incorrect day price status", num,
                     actual=output_day.price_status, expected=expected_day_status)
            estimated_free_total |= estimated_free_day
            total_low += day_low
            total_high += day_high
            waiting += day_waiting
        for pid, count in meals_by_place.items():
            trip_limit = trip_meal_limit(p, pid)
            if trip_limit is not None and count > trip_limit:
                fail("meal_repeat", "Restaurant repeated across days without the user's request", pid=pid,
                     actual=count, expected=f"<= {trip_limit}")
        def affordable(place):
            return (limit is None or not cost_in_scope(p.budget, cost_group("meal" if is_restaurant(place) else "visit", place.budget_category))
                    or place.estimated_total_cost.max <= limit-total_high)
        for num, role, options, included in missing_meals:
            def exhausted(place):
                allowed = trip_meal_limit(p, place.place_id)
                return allowed is not None and meals_by_place[place.place_id] >= allowed
            if not options and not included:
                cause = "no_eligible_provider"
            elif (len(itinerary.days) > 1 and any(map(exhausted, options))
                    and not included and not any(affordable(place) and not exhausted(place) for place in options)):
                cause = "repeat_not_allowed"
            else:
                cause = "combination_not_found"
            warn("meal_coverage", f"No service scheduled for {role}", num, actual=role, expected=cause)
        fullest = max((count for _, count, _ in day_visits), default=0)
        for source_day, count, target in day_visits:
            if not (rule := visit_gap_rule(count, target, fullest)):
                continue
            desired = [tags for pref in source_day.preferences if (tags := planning_interest(pref, p.interest_types))]
            unused = any(key not in visits and key not in p.avoid_place_ids and not is_restaurant(place)
                         and p.travel_time_matrix.values[locations[key]][locations[key]] is not None
                         and not visit_mismatch(place, desired) and visit_fits_day(place, source_day) and affordable(place)
                         for key, place in places.items())
            warn(rule, {
                "empty_day": f"Ngày này chưa có điểm tham quan nào, mục tiêu là {target} điểm.",
                "day_balance": f"Ngày này chỉ có {count} điểm tham quan, ngày nhiều nhất có {fullest} điểm.",
                "visit_shortage": f"Ngày này có {count} điểm tham quan, thấp hơn mục tiêu {target} điểm.",
            }[rule], source_day.day, actual=count, expected="unused_candidates" if unused else "no_eligible_candidate")
        mandatory = set(p.must_visit_place_ids)
        if not p.optimization.allow_optional_places_to_be_skipped:
            mandatory |= {pid for pid, place in places.items() if not is_restaurant(place)}
        for pid in mandatory:
            if is_restaurant(places[pid]):
                if not meals_by_place[pid]:
                    fail("must_visit", "Mandatory restaurant is missing", pid=pid, actual=0, expected=">= 1 meal")
            elif pid not in p.revisit_counts and visits[pid] != 1:
                fail("must_visit", "Mandatory attraction/cafe is missing or repeated", pid=pid, actual=visits[pid], expected=1)
        if any(count > 1 for pid, count in visits.items() if pid not in p.revisit_counts):
            fail("must_visit", "Attraction/cafe repeated", actual=dict(visits), expected="Mỗi địa điểm <= 1 lần")
        for pid, expected in p.revisit_counts.items():
            actual = visits[pid] + meals_by_place[pid]
            if actual != expected:
                fail("must_visit", "Requested revisit count differs", pid=pid, actual=actual, expected=expected)
        if hotel and hotel_events != {"check_in": 1, "check_out": 1}:
            fail("hotel", "Exactly one check-in and one checkout are required", actual=dict(hotel_events), expected={"check_in":1,"check_out":1})
        scheduled = {a.place_id for day in itinerary.days for a in day.activities}
        for requirement in p.meal_requirements:
            matching = [activity
                for day in itinerary.days for activity in day.activities
                if activity.kind in {"meal", "hotel_breakfast"}
                and meal_matches(requirement, day.day, activity.meal_type, activity.place_id,
                                 place_tags.get(activity.place_id, (Taxonomy.hotel,) if activity.kind == "hotel_breakfast" else ()))]
            timed = [a for a in matching if requirement.earliest_start is None or
                     (requirement.earliest_start <= a.start_time and
                      (requirement.latest_end is None or a.departure_time <= requirement.latest_end))]
            if requirement.is_hard and len(timed) != len(matching):
                fail('meal_window', 'Meal violates its explicit required clock window',
                     pid=requirement.place_id, expected=[requirement.earliest_start, requirement.latest_end])
            count = len(timed)
            met = count >= requirement.minimum_count
            requirement_results[requirement.requirement_id] = "satisfied" if met else "violated"
            if not met:
                label = "Required" if requirement.is_hard else "Preferred"
                message = f"{label} {requirement.role} is missing ({requirement.requirement_id})"
                if requirement.is_hard:
                    fail("meal_window", message, pid=requirement.place_id,
                         actual=count, expected=requirement.minimum_count)
                else:
                    warn("meal_window", message, pid=requirement.place_id)
        performed = {(day.day, a.place_id, a.kind or "visit", a.meal_type): a
                     for day in itinerary.days for a in day.activities if (a.kind or "visit") in {"visit", "meal"}}
        change_penalty = 0
        for requirement in p.visit_requirements:
            count = 0
            for (day, pid, _, _), activity in performed.items():
                if matches_visit(requirement, day, pid, place_tags.get(pid, ())):
                    start = clock_minutes(activity.start_time)
                    low, high = start_bounds(requirement, clock_minutes(activity.departure_time) - start)
                    count += low <= start <= high
            met = count >= requirement.minimum_count
            requirement_results[requirement.requirement_id] = "satisfied" if met else "violated"
            if not met:
                target = requirement.place_reference or requirement.service_tag or requirement.taxonomy
                message = f"Requested visit time for {target} is not met"
                if requirement.is_hard:
                    fail("visit_requirement", message, requirement.day, requirement.place_id,
                         actual=count, expected=requirement.minimum_count)
                else:
                    warn("visit_requirement", message, requirement.day, requirement.place_id)
                    change_penalty += float(UNMET_PREFERRED_VISIT) * (requirement.minimum_count - count)
        if baseline := p.baseline:
            accepted = {slot_key(item): item for item in baseline.activities}
            for key, item in accepted.items():
                activity = performed.get(key)
                if item.keep and (activity is None or item.keep == "time" and activity.start_time != item.start_time):
                    fail("keep_itinerary", "A kept activity was removed or moved", item.day, item.place_id,
                         actual=activity.start_time if activity else "Không có", expected=item.start_time)
                if activity is None:
                    change_penalty += float(change_weight(baseline, item.day))
                elif item.day not in baseline.adaptable_days:
                    change_penalty += float(TIME_SHIFT_PER_MINUTE) * abs(
                        clock_minutes(activity.start_time) - clock_minutes(item.start_time))
            for key in performed.keys() - accepted.keys():
                day, pid, kind, _ = key
                if day in baseline.fixed_days:
                    fail("keep_itinerary", "A kept day received a new activity", day, pid)
                if is_replaced(baseline, *key):
                    fail("keep_itinerary", "A replaced activity is still scheduled", day, pid)
                if kind == "visit" and day not in baseline.adaptable_days:
                    change_penalty += float(change_weight(baseline, day))
            for item in baseline.replacements:
                if item.with_place_id is not None and not any(
                        (day, pid) == (item.day, item.with_place_id) for day, pid, _, _ in performed):
                    fail("keep_itinerary", "The named replacement is missing", item.day, item.with_place_id)
            for group, items in replacement_groups(baseline).items():
                count = sum(fills_replacement(baseline, group, *key, place_tags.get(key[1], ())) for key in performed)
                if count < len(items):
                    fail("keep_itinerary", "A replaced activity has no replacement", group[0],
                         actual=count, expected=len(items))
            served = {(day, meal) for day, _, kind, meal in performed if kind == "meal"}
            served.update((day.day, "breakfast") for day in itinerary.days for a in day.activities
                          if a.kind == "hotel_breakfast")
            offered = {(day.day, meal.type) for day in p.time_constraints.days for meal in day.meal_windows}
            change_penalty += float(LOST_MEAL) * len((baseline_meals(baseline) & offered) - served)
            if baseline.hotel_id is not None and itinerary.selected_hotel_id != baseline.hotel_id:
                change_penalty += float(HOTEL_CHANGE)
                if baseline.keep_hotel:
                    fail("keep_itinerary", "The kept hotel was changed", pid=baseline.hotel_id,
                         actual=itinerary.selected_hotel_id or "Không có", expected=baseline.hotel_id)
        for cap in p.price_limits:
            targets = {key for key in scheduled if price_target_matches(
                cap, key, place_tags.get(key, (Taxonomy.hotel,) if key in hotels else ()))}
            statuses = {key: snapshot_limit_status(cap, p.price_snapshots.get(key)) for key in sorted(targets)}
            valid = sum(status == "MET" for status in statuses.values())
            failed = (cap.quantifier == "all" and valid != len(targets) or
                      (cap.quantifier == "at_least" or cap.place_reference) and valid < cap.minimum_count)
            if failed:
                unknown = any(status in {"UNKNOWN", "INSUFFICIENT_EVIDENCE"} for status in statuses.values())
                requirement_results[f"price:{cap.id}"] = "unknown" if unknown else "violated"
                message = f"Price limit {cap.id} is not satisfied"
                if cap.is_hard:
                    fail("price_integrity", message, actual=statuses,
                         expected=f"{cap.comparison} {cap.amount} {cap.unit}")
                else:
                    warn("price_integrity", message)
            else:
                requirement_results[f"price:{cap.id}"] = "satisfied" if targets else "not_applicable"
        dropped = [d.place_id for d in itinerary.dropped_places]
        if len(dropped) != len(set(dropped)) or set(dropped) != places.keys()-scheduled:
            fail("candidate_scope", "Dropped-place list does not match unscheduled candidates", actual=dropped, expected=sorted(places.keys()-scheduled))
        if limit is not None and total_high > limit:
            fail("budget", "Max cost exceeds hard budget including permitted overrun", actual=total_high, expected=f"<= {limit} VND")
        expected_twice = total_low + total_high
        if hotel and cost_in_scope(p.budget, cost_group("check_in")):
            stay = hotel.nightly_cost * p.hotel_nights
            expected_twice += room_midpoints_twice(p).get(hotel.place_id, 2*stay) - 2*stay
        floor = budget_floor_twice(p)
        if (floor is not None and expected_twice < floor and p.baseline is None and p.optimization.target_budget_percent is None
                and p.optimization.budget_profile in {"utilization", "economical"}):
            cause = budget_cause(itinerary)
            used = f"{50*expected_twice/p.budget.amount:.1f}%".replace(".", ",")
            warn("budget_target", f"Chi phí kỳ vọng đạt {used} ngân sách, dưới mức 90%: {BUDGET_CAUSE_TEXT[cause]}.",
                 actual=used, expected=cause)
        summary = itinerary.summary
        if summary.total_cost is None or (summary.total_cost.min, summary.total_cost.max) != (total_low, total_high):
            fail("summary_consistency", "Total cost differs from independent recomputation",
                 actual=summary.total_cost.model_dump() if summary.total_cost else "Không có", expected=[total_low, total_high])
        if summary.total_travel_minutes != total_travel or summary.total_scheduled_places != sum(len(d.activities) for d in itinerary.days):
            fail("summary_consistency", "Travel or activity total differs", actual=[summary.total_travel_minutes, summary.total_scheduled_places],
                 expected=[total_travel, sum(len(d.activities) for d in itinerary.days)])
        expected_summary_status = money_status(total_low, total_high, estimated_free=estimated_free_total)
        if summary.price_status != expected_summary_status:
            fail("price_integrity", "Incorrect summary price status",
                 actual=summary.price_status, expected=expected_summary_status)
        if route is not None and route.total_distance_m != distance:
            fail("distance", "Reported route distance differs from selected legs",
                 actual=route.total_distance_m, expected=distance)
        travel_den = sum(clock_minutes(d.activity_window.end.value)-clock_minutes(d.activity_window.start.value) for d in p.time_constraints.days)
        cost_den = p.budget.amount if p.budget.amount is not None else unlimited_cost_reference(p)
        overrun = norm(max(0, total_high-p.budget.amount), limit-p.budget.amount) if p.budget.amount is not None else 0
        soft = (sum(penalties)+len(itinerary.days)*overrun)/(5*len(itinerary.days))
        target_twice = budget_target_twice(p)
        cost = total_low+total_high
        if target_twice is not None:
            cost = abs(cost-target_twice)
        components = dict(S_places=.75*visit_score_total/visit_den + .2*meal_score_total/meal_score_den
                          + (.05*score_hotel/hotel_den if hotel_den else 0),
            T_travel=norm(total_travel, travel_den), C_total=cost/(2*cost_den) if cost_den else 0, P_soft=soft,
            P_pace=pace_penalty, P_time=time_penalty, P_fit=fit_penalty,
            W_idle=(IDLE_MINUTE_WEIGHT*(waiting-total_rest)+long_gaps)/travel_den)
        allowed_days = type_day_allowance(len(p.time_constraints.days))
        for category, count in category_days.items():
            rule = variety[category]
            fit_penalty += rule.trip_cost(count)/visit_den
            if count > rule.days_allowed and not rule.preferred:
                warn('diversity', f'Loại trải nghiệm {category} xuất hiện trong {count} ngày, vượt mức ưu tiên {rule.days_allowed}.')
        components["P_fit"] = fit_penalty
        w = p.weights
        cost_weight = 0 if target_twice is None and p.optimization.budget_profile in {"utilization", "no_target"} else w.gamma
        utility = (w.alpha*components["S_places"]-w.beta*components["T_travel"]-cost_weight*components["C_total"]
                   -w.delta*(components['P_soft']+pace_penalty+time_penalty+fit_penalty)-IDLE_WEIGHT*components['W_idle'])
        if p.baseline is not None or any(not item.is_hard for item in p.visit_requirements):
            components["P_change"] = change_penalty
            utility -= change_penalty
        if major := major_attractions(p):
            components["P_major"] = int(not any(
                (a.kind or "visit") == "visit" and a.place_id in major for day in itinerary.days for a in day.activities))
            utility -= MAJOR_ATTRACTION_WEIGHT*components["P_major"]
        if p.optimization.prefer_meals:
            if road:
                components["D_road"] = (road.distance_weight_per_km*distance
                                        + road.leg_excess_weight_per_km*long_legs_m
                                        + road.daily_excess_weight_per_km*road_excess_m)/(1000*travel_den)
                utility -= w.beta*components["D_road"]
            included = sum(a.kind in {"meal", "hotel_breakfast"} for day in itinerary.days for a in day.activities)
            opportunities = sum(len(day.meal_windows) for day in p.time_constraints.days)
            meal_den = len(MEALS)*len(p.time_constraints.days)
            components["M_missing"] = (opportunities-included)/meal_den
            for key, count in meals_by_place.items():
                if count > 1:
                    warn("meal", f"Lịch có {count} bữa tại cùng một quán.", pid=key)
            components["M_repeat"] = sum(count-1 for count in meals_by_place.values())/meal_den
            allowed_dishes = dish_allowance(len(p.time_constraints.days))
            dish_excess = {dish: max(0, count-allowed_dishes,
                sum(max(0,n-1) for (name,day),n in dish_day_counts.items() if name == dish))
                for dish,count in dishes_scheduled.items()}
            components['M_dish_repeat'] = sum(dish_excess.values())/meal_den
            utility -= DISH_REPEAT_WEIGHT*components['M_dish_repeat']
            components['M_dish_within'] = sum(count-1-dish_excess[dish]
                                              for dish,count in dishes_scheduled.items())/meal_den
            utility -= WITHIN_ALLOWANCE_WEIGHT*components['M_dish_within']
            families = Counter()
            for dish in dishes_scheduled:
                if family := DISH_FAMILY.get(dish):
                    families[family] += 1
            components["M_related"] = sum(max(0, n-allowed_days) for n in families.values())/meal_den
            utility -= RELATED_DISH_WEIGHT*components["M_related"]
            for dish, count in dishes_scheduled.items():
                if dish_excess[dish]:
                    warn('meal', f'Nhóm món {dish} còn lặp trong ngày hoặc vượt mức ưu tiên toàn chuyến. Đã xếp {count} bữa, mức ưu tiên toàn chuyến là {allowed_dishes} bữa.')
            utility -= MISSED_MEAL_WEIGHT*components["M_missing"] + REPEATED_RESTAURANT_WEIGHT*components["M_repeat"]
        if summary.objective_value is None or not isclose(summary.objective_value, utility, abs_tol=1e-9):
            fail("summary_consistency", "Utility differs from independently recomputed components", actual=summary.objective_value if summary.objective_value is not None else "Không có", expected=utility)
        recomputed.update(total_cost=dict(min=total_low, max=total_high), total_score_places=total_score,
            hotel_score=score_hotel if hotel else None, travel_minutes=total_travel, distance_m=distance,
            waiting_minutes=waiting, objective_components=components, utility=utility, breakdown=breakdown,
            soft_penalties_by_day=penalty_days, budget_overrun_penalty=overrun)
        recomputed['expected_cost'] = expected_twice/2
        recomputed['rest_minutes'] = total_rest
        recomputed['days'] = daily_metrics
        if metrics:
            for name, rule in [("total_score_places", "score"), ("distance_m", "distance"), ("waiting_minutes", "waiting"),
                               ("total_cost", "summary_consistency"), ("expected_cost", "summary_consistency"), ("travel_minutes", "travel_time"),
                               ("hotel_score", "hotel"), ("breakdown", "price_integrity"), ('rest_minutes','rest_time'), ('days','summary_consistency')]:
                if metrics.get(name) != recomputed[name]:
                    fail(rule, f"Reported {name} differs from independent recomputation", actual=metrics.get(name), expected=recomputed[name])
            reported_utility = metrics.get("utility")
            if not isinstance(reported_utility, (int, float)) or not isclose(reported_utility, utility, abs_tol=1e-9):
                fail("summary_consistency", "Reported metrics utility differs from recomputation", actual=reported_utility if reported_utility is not None else "Không có", expected=utility)
            routes, edges = [], []
            for day in itinerary.days:
                keys = [a.place_id if (a.kind or "visit") == "visit" else
                        f"{a.place_id}:{a.meal_type if a.kind in {'meal', 'hotel_breakfast'} else a.kind}"
                        for a in day.activities]
                routes.append([day.start_location_id, *keys, day.end_location_id])
                route_nodes = ["START", *keys, "END"]
                edges.append([list(pair) for pair in zip(route_nodes, route_nodes[1:])])
            if metrics.get("routes") != routes:
                fail("route", "Reported route/edges differ from the ordered activities and endpoints", actual=metrics.get("routes"), expected=routes)
            elif metrics.get("selected_edges") != edges:
                fail("route", "Reported route/edges differ from the ordered activities and endpoints", actual=metrics.get("selected_edges"), expected=edges)
        return finish()
