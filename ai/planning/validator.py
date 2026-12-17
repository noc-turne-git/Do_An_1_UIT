"""Recompute validity from source input and ordered output; no solver/model imports."""
from collections import Counter
from dataclasses import dataclass
from math import isclose
import json

from shared.contracts import Finding, ValidationResult, clock_minutes
from shared.planning_endpoints import OPEN_ROUTE_WARNING, VIRTUAL_IDS, day_endpoints
from ai.planning.constraints import (budget_limit, cost_group, cost_in_scope,
                                     is_restaurant, unlimited_cost_reference)

RULES = ["input_integrity", "price_integrity", "travel_time", "overlap", "opening_hours", "visit_duration",
         "day_start_window", "day_end_window", "meal_window", "activity_count", "rest_time", "must_visit",
         "budget", "summary_consistency", "candidate_scope", "route", "hotel", "score", "distance", "waiting"]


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
        violations, warnings = [], []
        groups = {rule: "PASS" for rule in RULES}
        if not any(d.meal_windows for d in p.time_constraints.days):
            groups["meal_window"] = "N/A"
        if not p.hotel_candidates:
            groups["hotel"] = "N/A"
        if p.budget.amount is None:
            groups["budget"] = "N/A"
        if not any(d.rest_minutes.value for d in p.time_constraints.days):
            groups["rest_time"] = "N/A"
        places = {place.place_id: place for place in p.candidate_places}
        hotels = {h.place_id: h for h in p.hotel_candidates}
        locations = {pid: i for i, pid in enumerate(p.travel_time_matrix.locations)}
        limit = budget_limit(p.budget)
        total_low = total_high = total_travel = distance = waiting = total_score = 0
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

        def warn(rule, message, day=None, pid=None):
            warnings.append(Finding(type=rule+"_warning", rule=rule, severity="soft", message=message, day=day, place_id=pid))

        def finish():
            valid = not violations
            result = ValidationResult(trip_id=p.trip_id, is_valid=valid, violations=violations, warnings=warnings,
                checked_rules=RULES, suggested_action="accept" if valid else "fail",
                recomputed=dict(cost_in_scope=dict(min=total_low, max=total_high), budget_limit=limit,
                                total_travel_minutes=total_travel, total_scheduled_places=sum(len(d.activities) for d in itinerary.days)))
            return ValidationReport(result, groups, recomputed)

        if itinerary.status != "feasible":
            fail("input_integrity", f"No feasible itinerary to validate: {itinerary.diagnostics.native_solver_status or itinerary.status}",
                 actual=itinerary.diagnostics.native_solver_status or itinerary.status, expected="OPTIMAL/FEASIBLE có lịch trình")
        if itinerary.trip_id != p.trip_id or itinerary.currency != p.budget.currency:
            fail("input_integrity", "Trip identity or currency differs", actual=[str(itinerary.trip_id), itinerary.currency], expected=[str(p.trip_id), p.budget.currency])
        if [(d.day, d.date) for d in itinerary.days] != [(d.day, d.date) for d in p.time_constraints.days]:
            fail("input_integrity", "Day count, numbering or dates differ", actual=[(d.day, str(d.date)) for d in itinerary.days], expected=[(d.day, str(d.date)) for d in p.time_constraints.days])
        unknown = {a.place_id for day in itinerary.days for a in day.activities} - (places.keys() | hotels.keys())
        unknown |= {d.place_id for d in itinerary.dropped_places} - places.keys()
        if unknown:
            fail("candidate_scope", "IDs outside selected input: " + ", ".join(sorted(unknown)), actual=sorted(unknown), expected=sorted(places.keys() | hotels.keys()))
        hotel = hotels.get(itinerary.selected_hotel_id)
        if p.hotel_candidates and hotel is None:
            fail("hotel", "Exactly one selected candidate hotel is required", actual=itinerary.selected_hotel_id or "Không có", expected=list(hotels))
        if not p.hotel_candidates and itinerary.selected_hotel_id is not None:
            fail("candidate_scope", "Hotel was not an input candidate", actual=itinerary.selected_hotel_id, expected="Không chọn khách sạn")
        if itinerary.hotel_nights != (p.hotel_nights if hotel else 0):
            fail("hotel", "Incorrect number of nights", actual=itinerary.hotel_nights, expected=p.hotel_nights if hotel else 0)
        if violations:
            for rule in groups:
                if groups[rule] == "PASS":
                    groups[rule] = "SKIPPED"
            return finish()

        visits = Counter()
        hotel_events = Counter()
        penalties, penalty_days = [], []
        breakdown = {g: dict(min=0, max=0) for g in ("activities", "food", "accommodation", "transport")}
        for source_day, output_day in zip(p.time_constraints.days, itinerary.days):
            num = source_day.day
            left = clock_minutes(source_day.activity_window.start.value)
            right = clock_minutes(source_day.activity_window.end.value)
            actual_start, actual_end = day_endpoints(source_day, p.hotel_nights, itinerary.selected_hotel_id)
            if (output_day.start_location_id, output_day.end_location_id) != (actual_start, actual_end):
                fail("route", "Day endpoints differ from the endpoint policy", num,
                     actual=[output_day.start_location_id, output_day.end_location_id], expected=[actual_start, actual_end])
            if actual_start in VIRTUAL_IDS or actual_end in VIRTUAL_IDS:
                warn("route", OPEN_ROUTE_WARNING, num)
            previous_id = actual_start
            previous_end = left if source_day.activity_window.start.is_hard else 0
            day_low = day_high = day_waiting = day_count = 0
            meal_counts = Counter()
            early = late = 0
            checkout_end, hotel_breakfast_end = None, None
            first_nonhotel = None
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
                    total_score += place.score_places
                    special = [h for h in place.opening_hours.special_hours if h.date == source_day.date]
                    rows = special or [h for h in place.opening_hours.weekly_schedule if h.weekday == source_day.date.isoweekday()]
                    fits = any(not h.is_closed and h.open is not None and h.close is not None and
                        clock_minutes(h.open) <= start <= end <= clock_minutes(h.close) for h in rows)
                    if not fits:
                        fail("opening_hours", "Activity does not fit a source opening interval", num, pid,
                             actual=[activity.start_time, activity.departure_time], expected=[(h.open, h.close, h.is_closed) for h in rows])
                    if activity.types != place.types:
                        fail("input_integrity", "Activity types differ from source", num, pid, actual=activity.types, expected=place.types)
                    if kind == "visit":
                        visits[pid] += 1
                    day_count += 1
                    first_nonhotel = start if first_nonhotel is None else min(first_nonhotel, start)
                    if place.price_confidence_score is not None and place.price_confidence_score < low_price_confidence:
                        warn("price_integrity", "Low price confidence", num, pid)
                else:
                    if hotel is None or pid != hotel.place_id:
                        fail("hotel", "Hotel service belongs to a hotel that was not selected", num, pid, actual=pid, expected=itinerary.selected_hotel_id or "Không có")
                        continue
                    if kind == "check_in":
                        expected_duration = p.hotel_service_minutes
                        low = high = hotel.nightly_cost*p.hotel_nights
                        score_hotel += hotel.score
                        if num != 1 or index != len(output_day.activities)-1 or start < clock_minutes(hotel.check_in):
                            fail("hotel", "Check-in must end arrival-day route after allowed check-in time", num, pid,
                                 actual=[num, index, activity.start_time], expected=f"Ngày 1, hoạt động cuối, bắt đầu >= {hotel.check_in}")
                        hotel_events["check_in"] += 1
                    elif kind == "check_out":
                        expected_duration = p.hotel_service_minutes
                        checkout_end = end
                        if num != p.hotel_nights+1 or end > clock_minutes(hotel.check_out):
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
                if activity.estimated_total_cost is None or (activity.estimated_total_cost.min, activity.estimated_total_cost.max) != (low, high):
                    fail("price_integrity", "Activity cost differs from source min/max", num, pid,
                         actual=activity.estimated_total_cost.model_dump() if activity.estimated_total_cost else "Không có", expected=[low, high])
                expected_status = "VERIFIED_FREE" if low == high == 0 else "ESTIMATED"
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
                transport = (meters*p.travel_cost_per_km+999)//1000
                open_start = previous_id in VIRTUAL_IDS
                expected_leg = None if open_start else travel
                expected_arrival = start if open_start else previous_end+travel
                if activity.travel_minutes_from_previous != expected_leg or arrival != expected_arrival:
                    fail("travel_time", "Recorded arrival or travel differs from the expected leg", num, pid,
                         actual=[activity.travel_minutes_from_previous, arrival], expected=[expected_leg, expected_arrival])
                if start < previous_end+travel:
                    fail("overlap", "Insufficient transfer time or overlapping activity", num, pid, actual=start, expected=f">= {previous_end+travel} phút")
                if index:
                    day_waiting += max(0, start-previous_end-travel)
                if start < left:
                    if source_day.activity_window.start.is_hard:
                        fail("day_start_window", "Activity starts before hard boundary", num, pid, actual=start, expected=f">= {left} phút")
                    early = max(early, left-start)
                if end > right:
                    if source_day.activity_window.end.is_hard:
                        fail("day_end_window", "Activity ends after hard boundary", num, pid, actual=end, expected=f"<= {right} phút")
                    late = max(late, end-right)
                group = cost_group(kind)
                breakdown[group]["min"] += low
                breakdown[group]["max"] += high
                breakdown["transport"]["min"] += transport
                breakdown["transport"]["max"] += transport
                if cost_in_scope(p.budget, group):
                    day_low += low
                    day_high += high
                if cost_in_scope(p.budget, "transport"):
                    day_low += transport
                    day_high += transport
                total_travel += travel
                distance += meters
                previous_id, previous_end = pid, end
            i, j = locations[previous_id], locations[actual_end]
            travel = p.travel_time_matrix.values[i][j]
            meters = p.travel_distance_matrix.values[i][j]
            transport = (meters*p.travel_cost_per_km+999)//1000
            return_time = previous_end+travel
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
            breakdown["transport"]["min"] += transport
            breakdown["transport"]["max"] += transport
            if cost_in_scope(p.budget, "transport"):
                day_low += transport
                day_high += transport
            if hotel and num == p.hotel_nights+1 and checkout_end is not None:
                if first_nonhotel is not None and first_nonhotel < checkout_end:
                    fail("hotel", "Departure-day outside activities precede checkout", num, actual=first_nonhotel, expected=f">= {checkout_end} phút")
                if hotel_breakfast_end is not None and hotel_breakfast_end > checkout_end-p.hotel_service_minutes:
                    fail("hotel", "Included breakfast must precede checkout", num, actual=hotel_breakfast_end, expected=f"<= {checkout_end-p.hotel_service_minutes} phút")
            for meal in source_day.meal_windows:
                count = meal_counts[meal.type]
                if (meal.required and count != 1) or count > 1:
                    fail("meal_window", f"Meal {meal.type} has {count} services", num, actual=count, expected="= 1" if meal.required else "<= 1")
            counts = source_day.target_activity_count
            if counts.min.is_hard and day_count < counts.min.value or counts.max.is_hard and day_count > counts.max.value:
                fail("activity_count", "Activity count violates hard limit", num, actual=day_count, expected=[counts.min.value, counts.max.value])
            if source_day.rest_minutes.is_hard and day_waiting < source_day.rest_minutes.value:
                fail("rest_time", "Insufficient waiting/rest between activities", num, actual=day_waiting, expected=f">= {source_day.rest_minutes.value} phút")
            soft_misses = []
            for pref in source_day.preferences:
                match = any(set(a.types) & set(p.interest_types.get(pref.value, [])) for a in output_day.activities)
                if pref.is_hard and not match:
                    fail("activity_count", "Hard daily interest is not served", num, actual=[a.types for a in output_day.activities], expected=p.interest_types.get(pref.value, []))
                if not pref.is_hard:
                    soft_misses.append(int(not match))
            def norm(value, denominator):
                return 0 if denominator <= 0 else min(1, max(0, value)/denominator)
            visit_count = sum((a.kind or "visit") == "visit" for a in output_day.activities)
            count_penalty = (norm(abs(visit_count-p.target_activities_per_day), counts.max.value-counts.min.value)
                             if p.target_activities_per_day is not None else 0)
            window_penalty = norm(early+max(0, late), right-left)
            rest_penalty = norm(max(0, source_day.rest_minutes.value-day_waiting), 0 if source_day.rest_minutes.is_hard else source_day.rest_minutes.value)
            preference_penalty = norm(sum(soft_misses), len(soft_misses))
            penalties.extend([count_penalty, window_penalty, rest_penalty, preference_penalty])
            penalty_days.append(dict(day=num, visit_count=visit_count, target=p.target_activities_per_day,
                count=count_penalty, window=window_penalty, rest=rest_penalty, preferences=preference_penalty))
            if output_day.day_total_cost is None or (output_day.day_total_cost.min, output_day.day_total_cost.max) != (day_low, day_high):
                fail("summary_consistency", "Day cost does not equal independently recomputed scope", num,
                     actual=output_day.day_total_cost.model_dump() if output_day.day_total_cost else "Không có", expected=[day_low, day_high])
            if output_day.price_status != ("VERIFIED_FREE" if day_low == day_high == 0 else "ESTIMATED"):
                fail("price_integrity", "Incorrect day price status", num, actual=output_day.price_status, expected="VERIFIED_FREE" if day_low == day_high == 0 else "ESTIMATED")
            total_low += day_low
            total_high += day_high
            waiting += day_waiting
        mandatory = set(p.must_visit_place_ids)
        if not p.optimization.allow_optional_places_to_be_skipped:
            mandatory |= {pid for pid, place in places.items() if not is_restaurant(place)}
        for pid in mandatory:
            if visits[pid] != 1:
                fail("must_visit", "Mandatory attraction/cafe is missing or repeated", pid=pid, actual=visits[pid], expected=1)
        if any(count > 1 for count in visits.values()):
            fail("must_visit", "Attraction/cafe repeated", actual=dict(visits), expected="Mỗi địa điểm <= 1 lần")
        if hotel and hotel_events != {"check_in": 1, "check_out": 1}:
            fail("hotel", "Exactly one check-in and one checkout are required", actual=dict(hotel_events), expected={"check_in":1,"check_out":1})
        scheduled = {a.place_id for day in itinerary.days for a in day.activities}
        dropped = [d.place_id for d in itinerary.dropped_places]
        if len(dropped) != len(set(dropped)) or set(dropped) != places.keys()-scheduled:
            fail("candidate_scope", "Dropped-place list does not match unscheduled candidates", actual=dropped, expected=sorted(places.keys()-scheduled))
        if limit is not None and total_high > limit:
            fail("budget", "Max cost exceeds hard budget including permitted overrun", actual=total_high, expected=f"<= {limit} VND")
        summary = itinerary.summary
        if summary.total_cost is None or (summary.total_cost.min, summary.total_cost.max) != (total_low, total_high):
            fail("summary_consistency", "Total cost differs from independent recomputation",
                 actual=summary.total_cost.model_dump() if summary.total_cost else "Không có", expected=[total_low, total_high])
        if summary.total_travel_minutes != total_travel or summary.total_scheduled_places != sum(len(d.activities) for d in itinerary.days):
            fail("summary_consistency", "Travel or activity total differs", actual=[summary.total_travel_minutes, summary.total_scheduled_places],
                 expected=[total_travel, sum(len(d.activities) for d in itinerary.days)])
        if summary.price_status != ("VERIFIED_FREE" if total_low == total_high == 0 else "ESTIMATED"):
            fail("price_integrity", "Incorrect summary price status", actual=summary.price_status, expected="VERIFIED_FREE" if total_low == total_high == 0 else "ESTIMATED")
        score_den = 100*sum(d.target_activity_count.max.value for d in p.time_constraints.days)
        travel_den = sum(clock_minutes(d.activity_window.end.value)-clock_minutes(d.activity_window.start.value) for d in p.time_constraints.days)
        cost_den = p.budget.amount if p.budget.amount is not None else unlimited_cost_reference(p)
        overrun = norm(max(0, total_high-p.budget.amount), limit-p.budget.amount) if p.budget.amount is not None else 0
        soft = (sum(penalties)+len(itinerary.days)*overrun)/(5*len(itinerary.days))
        components = dict(S_places=norm(total_score+score_hotel, score_den),
            T_travel=norm(total_travel, travel_den), C_total=(total_low+total_high)/(2*cost_den) if cost_den else 0, P_soft=soft)
        w = p.weights
        utility = w.alpha*components["S_places"]-w.beta*components["T_travel"]-w.gamma*components["C_total"]-w.delta*components["P_soft"]
        if summary.objective_value is None or not isclose(summary.objective_value, utility, abs_tol=1e-9):
            fail("summary_consistency", "Utility differs from independently recomputed components", actual=summary.objective_value if summary.objective_value is not None else "Không có", expected=utility)
        recomputed.update(total_cost=dict(min=total_low, max=total_high), total_score_places=total_score,
            hotel_score=score_hotel if hotel else None, travel_minutes=total_travel, distance_m=distance,
            waiting_minutes=waiting, objective_components=components, utility=utility, breakdown=breakdown,
            soft_penalties_by_day=penalty_days, budget_overrun_penalty=overrun)
        if metrics:
            for name, rule in [("total_score_places", "score"), ("distance_m", "distance"), ("waiting_minutes", "waiting"),
                               ("total_cost", "summary_consistency"), ("travel_minutes", "travel_time"),
                               ("hotel_score", "hotel"), ("breakdown", "price_integrity")]:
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
