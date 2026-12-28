"""Local search over stops, days, order, restaurants and lodging.

The search ranks route orders with a close estimate of the planning utility. It
never returns a schedule: CP-SAT times the chosen order in the real model, checks
every hard constraint and decides whether the result replaces the incumbent.
"""
from collections import Counter, defaultdict
from math import exp, inf
import random
import time

import numpy as np
from numpy.lib.stride_tricks import as_strided

from ai.planning.constraints import (
    MEALS, MISSED_MEAL_WEIGHT, REPEATED_RESTAURANT_WEIGHT, budget_floor_twice, budget_limit,
    covered_by_pass, legacy_transport_rate, pass_by_place, unlimited_cost_reference,
)
from ai.planning.objectives import EARLY_BUDGET_WEIGHT, EARLY_TRAVEL_WEIGHT, PREFERENCE_COVERAGE_WEIGHT
from ai.planning.meal_requirements import meal_matches, same_day_meal_limit, trip_meal_limit
from ai.planning.price_limits import price_target_matches, snapshot_limit_status
from ai.planning.scheduling_policy import (
    CHECK_IN_REST_MAX, CHECK_IN_REST_WEIGHT, DISH_REPEAT_WEIGHT, EVENING_BONUS,
    EXCESS_GAP_WEIGHT, IDLE_MINUTE_WEIGHT, IDLE_WEIGHT, LONG_GAP_MINUTES, LONG_GAP_WEIGHT,
    REST_ORIGINS, TIME_SCALE, TIME_SLOTS,
    MAJOR_ATTRACTION_WEIGHT, WITHIN_ALLOWANCE_WEIGHT, check_in_rest_target, day_bounds, dish_allowance, eligible_visit_count,
    evening_opportunity, full_day, gap_allowance, major_attractions, meal_specialty, preferred_node_window,
    repeat_rules, road_policy, score_denominators, visit_category, visit_mismatch, visit_preferences,
    visit_shortfall_weight,
)
from shared.contracts import clock_minutes
from shared.planning_endpoints import day_endpoints
from shared.taxonomy import Taxonomy, matches_interest, planning_interest, planning_place_tags

STEP = 5  # Minutes per cell of the timing estimate. Transfers round up.
MAX_GAP_CELLS = 36
MAX_CACHED_PREFIXES = 20_000  # About 3 KB each on a full day.


# One broken hard rule outweighs every quality term. Orders may cross a rule on
# the way to a better one, and CP-SAT rejects any that still break it.
VIOLATION = 10.
# Meals rank ahead of distinct restaurants, and both ahead of quality. One missing
# meal outweighs every possible repeat, as in the solver's `meal_priority`.
REPEAT_RANK = .5
MAX_REPAIRS = 6


def supported(p):
    """Leave price-per-kilometre inputs, exact revisit counts and itinerary edits to the full model."""
    return (p.optimization.prefer_meals and legacy_transport_rate(p) is None
            and not p.revisit_counts and not p.visit_requirements and p.baseline is None and p.optimization.allow_optional_places_to_be_skipped)


class RouteSearch:
    def __init__(self, built, seed=42):
        p = self.p = built.input
        self.random = random.Random(seed)
        self.days = p.time_constraints.days
        self.nodes = [{node.key: node for node in nodes} for nodes in built.nodes]
        self.places = {place.place_id: place for place in p.candidate_places}
        self.hotels = {hotel.place_id: hotel for hotel in p.hotel_candidates
                       if hotel.place_id not in built.dominated_hotels}
        self.index = {key: i for i, key in enumerate(p.travel_time_matrix.locations)}
        self.minutes = p.travel_time_matrix.values
        self.meters = p.travel_distance_matrix.values
        self.road = road_policy(p.travel_distance_matrix.mode)
        self.limit, self.floor = budget_limit(p.budget), budget_floor_twice(p)
        self.cost_reference = p.budget.amount or unlimited_cost_reference(p) or 1
        self.window_total = sum(right-left for left, right in built.windows)
        supply = eligible_visit_count(p)
        self.visit_den, self.meal_den, _ = score_denominators(p, supply)
        self.shortfall = visit_shortfall_weight(p, supply)
        self.count = len(self.days)
        self.tickets = pass_by_place(p)
        self.utilization = p.optimization.budget_profile == "utilization"
        self.variety = repeat_rules(p)
        self.major = major_attractions(p)
        self.meal_slots = sum(len(day.meal_windows) for day in self.days)
        self.missing_rank = REPEAT_RANK*(self.meal_slots+1)
        self.violation = VIOLATION+self.missing_rank  # Skipping a meal never excuses a broken rule.
        # Entries a user or a hard rule asked for stay wherever the incumbent put them.
        self.locked = (set(p.must_visit_place_ids)
                       | {rule.place_id for rule in [*p.meal_requirements, *p.price_limits]
                          if rule.is_hard and rule.place_id}
                       | {pid for group in p.required_place_groups for pid in group.place_ids})
        self.tags = {key: planning_place_tags(place) for key, place in self.places.items()}
        self.tags |= {hotel.place_id: (Taxonomy.hotel,) for hotel in p.hotel_candidates}
        self.banned = {key for key, tags in self.tags.items() for cap in p.price_limits
                       if cap.is_hard and (cap.quantifier == "all" or cap.place_reference)
                       and price_target_matches(cap, key, tags)
                       and snapshot_limit_status(cap, p.price_snapshots.get(key)) != "MET"}
        self.banned |= built.dominated_hotels
        self.distance_limit = (p.travel_distance_matrix.provenance.daily_distance_limit_m
                               if p.travel_distance_matrix.provenance else None)
        self.coverage = self._coverage_rules()
        self.trip_limits = {key: trip_meal_limit(p, key) for key in self.places}
        self.specialty = {key: meal_specialty(place) for key, place in self.places.items()}
        self.category = {key: visit_category(place) for key, place in self.places.items()}
        self.timing_cache, self.prefix_cache, self.fixed_cache, self.day_data = {}, {}, {}, []
        for di, day in enumerate(self.days):
            self.day_data.append(self._prepare_day(di, day, built.windows[di]))

    def _coverage_rules(self):
        """Hard minimums as (required count, day and node test, count each place once)."""
        p, rules = self.p, []
        for key in p.must_visit_place_ids:
            rules.append((1, lambda day, node, key=key: node.place_id == key, True))
        for group in p.required_place_groups:
            rules.append((group.min_count, lambda day, node, ids=frozenset(group.place_ids): node.place_id in ids, True))
        for pref in p.time_constraints.required_interests:
            types = planning_interest(pref, p.interest_types)
            rules.append((1, lambda day, node, types=types: matches_interest(self.tags[node.place_id], types), True))
        for meal in p.meal_requirements:
            if meal.is_hard:
                rules.append((meal.minimum_count, lambda day, node, meal=meal: bool(node.meal) and meal_matches(
                    meal, day.day, node.meal, node.place_id, self.tags[node.place_id]), False))
        for cap in p.price_limits:
            if cap.is_hard and (cap.quantifier == "at_least" or cap.place_reference):
                rules.append((cap.minimum_count or 1, lambda day, node, cap=cap: price_target_matches(
                    cap, node.place_id, self.tags[node.place_id]) and snapshot_limit_status(
                        cap, p.price_snapshots.get(node.place_id)) == "MET", True))
        return rules

    def _prepare_day(self, di, day, window):
        p, tags = self.p, self.tags
        first, last = day_bounds(day)
        cells = (last-first)//STEP + 1
        starts = first + STEP*np.arange(cells)
        interests = [types for pref in day.preferences if (types := planning_interest(pref, p.interest_types))]
        delta, options, costs, mismatch = p.weights.delta, defaultdict(list), {}, {}
        unavailable = set(p.avoid_place_ids) | self.banned
        for key, node in self.nodes[di].items():
            i = self.index[node.place_id]
            if node.place_id in unavailable or self.minutes[i][i] is None:
                continue
            cost = np.full(cells, inf)
            for opening, closing in node.windows:
                cost[(starts >= max(opening, first)) & (starts+node.duration <= min(closing, last))] = 0.
            for meal in p.meal_requirements:
                if meal.is_hard and meal.earliest_start is not None and node.meal and meal_matches(
                        meal, day.day, node.meal, node.place_id, tags[node.place_id]):
                    cost[starts < clock_minutes(meal.earliest_start)] = inf
                    if meal.latest_end is not None:
                        cost[starts+node.duration > clock_minutes(meal.latest_end)] = inf
            if not np.isfinite(cost).any():
                continue
            if preferred := preferred_node_window(node, day, self.hotels, p.meal_requirements):
                early, late = preferred
                cost += delta*(np.maximum(0, early-starts)+np.maximum(0, starts-late))/(TIME_SCALE*self.count)
            place = self.places.get(node.place_id)
            if node.kind == "visit" and place:
                mismatch[key] = visit_mismatch(place, interests)
                if place.suitable_time_slots:
                    suitable = np.zeros(cells, bool)
                    for slot in place.suitable_time_slots:
                        a, z = TIME_SLOTS[slot]
                        suitable |= (starts >= a) & (starts+node.duration <= z)
                    cost += np.where(suitable, 0., delta/self.count)
                if evening_opportunity(place, node.windows, interests):
                    cost -= np.where(starts >= TIME_SLOTS["evening"][0], delta*EVENING_BONUS/self.visit_den, 0.)
            costs[key] = cost
            if node.kind in {"visit", "meal"}:
                options[node.meal].append(key)
        rest = day.rest_minutes.value
        gaps = STEP*np.arange(min(MAX_GAP_CELLS, cells))
        def idle_cost(idle):
            return IDLE_WEIGHT*(IDLE_MINUTE_WEIGHT*idle + EXCESS_GAP_WEIGHT*np.maximum(0, idle-gap_allowance(day))
                                + LONG_GAP_WEIGHT*np.maximum(0, idle-LONG_GAP_MINUTES))/self.window_total
        taken = np.where(gaps >= 15, np.minimum(gaps, rest), 0)
        missing = delta/(5*self.count)
        target = check_in_rest_target(day) if di == 0 and p.hotel_nights else 0
        after = CHECK_IN_REST_WEIGHT*delta/(TIME_SCALE*self.count)
        resting = idle_cost(gaps-taken) + (missing*(rest-taken)/rest if rest else 0)
        start_id, end_id = day_endpoints(day, p.hotel_nights)
        goal, maximum, busy = visit_preferences(day, p.target_activities_per_day)
        wanted = [(pref.is_hard, planning_interest(pref, p.interest_types)) for pref in day.preferences]
        serves = {key: frozenset(n for n, (_, types) in enumerate(wanted) if matches_interest(tags.get(node.place_id, ()), types))
                  for key, node in self.nodes[di].items()}
        soft = sum(not hard for hard, _ in wanted)
        lodging = {n for n, (_, types) in enumerate(wanted) if Taxonomy.hotel in types and day.day <= p.hotel_nights+1}
        return dict(first=first, cells=cells, costs=costs, options=options, mismatch=mismatch,
                    idle=idle_cost(gaps)[::-1], resting=resting[::-1],
                    resting_after=(resting+after*(np.maximum(0, target-taken)
                                                   + np.maximum(0, taken-CHECK_IN_REST_MAX)))[::-1],
                    no_rest=(missing if rest else 0.), no_check_in_rest=after*target, rest=rest,
                    start=start_id, end=end_id, goal=goal, maximum=maximum, busy=busy, soft=soft,
                    wanted=wanted, serves=serves, lodging=lodging, counts=day.target_activity_count,
                    full=full_day(*window), interests=interests,
                    order={slot.type: n for n, slot in enumerate(sorted(day.meal_windows, key=lambda m: m.start))})

    def route(self, di, hotel, keys):
        data, nodes = self.day_data[di], self.nodes[di]
        return [self.index[hotel if data["start"] is None else data["start"]],
                *(self.index[nodes[key].place_id] for key in keys),
                self.index[hotel if data["end"] is None else data["end"]]]

    def fixed_cost(self, di, hotel, keys):
        """Everything about one day that does not depend on the clock."""
        cached = self.fixed_cache.get((di, hotel, keys))
        if cached is not None:
            return cached
        p, data, nodes = self.p, self.day_data[di], self.nodes[di]
        w, stops = p.weights, self.route(di, hotel, keys)
        travel = distance = long_legs = 0
        for position, (a, z) in enumerate(zip(stops, stops[1:])):
            leg = self.minutes[a][z]
            if leg is None:
                self.fixed_cache[di, hotel, keys] = inf
                return inf
            travel += leg
            distance += self.meters[a][z]
            if self.road and 0 < position < len(stops)-2:
                long_legs += max(0, self.meters[a][z]-self.road.leg_soft_meters)
        cost = (w.beta + (float(EARLY_TRAVEL_WEIGHT) if self.utilization else 0))*travel/self.window_total
        if self.road:
            cost += w.beta*(self.road.distance_weight_per_km*distance + self.road.leg_excess_weight_per_km*long_legs
                            + self.road.daily_excess_weight_per_km*max(0, distance-self.road.daily_soft_meters)
                            )/(1000*self.window_total)
        if self.distance_limit is not None and distance > self.distance_limit:
            cost += self.violation
        chosen = [nodes[key] for key in keys]
        activities = sum(node.kind in {"visit", "meal", "hotel_breakfast"} for node in chosen)
        counts = data["counts"]
        cost += self.violation*(counts.min.is_hard*max(0, counts.min.value-activities)
                           + counts.max.is_hard*max(0, activities-counts.max.value)
                           + counts.target.is_hard*abs(activities-counts.target.value))
        visits = [node for node in chosen if node.kind == "visit"]
        cost -= w.alpha*(.75*sum(n.score for n in visits)/self.visit_den
                         + .2*sum(n.score for n in chosen if n.meal)/self.meal_den)
        pace, goal = 0., data["goal"]
        if goal is not None and data["full"]:
            relevant = sum(not data["mismatch"][n.key] for n in visits)
            pace += (goal > 0 and not relevant)/self.count
            if goal > 1 and self.count > 1 and not data["interests"]:
                pace += max(0, goal-1-len(visits))/(goal*self.count)
            difference = len(visits)-goal
            pace += max(difference, -difference*self.shortfall)/(max(1, goal)*self.count)
        elif goal is not None:
            pace += max(0, len(visits)-goal)/(max(1, goal)*self.count)
        if data["maximum"] is not None:
            pace += 2*max(0, len(visits)-data["maximum"])/(max(1, data["maximum"])*self.count)
        if data["busy"]:
            busy = travel+sum(node.duration for node in chosen)
            pace += max(0, busy-data["busy"])/(data["busy"]*self.count)
        fit = sum(data["mismatch"][n.key] for n in visits)
        for category, uses in Counter(self.category[n.place_id] for n in visits).items():
            if category:
                fit += self.variety[category].daily_cost(uses)
        cost += w.delta*(pace+fit/self.visit_den)
        served = data["lodging"].union(*(data["serves"][key] for key in keys))
        for n, (hard, _) in enumerate(data["wanted"]):
            if n in served:
                continue
            cost += self.violation if hard else (w.delta/(data["soft"]*5*self.count)
                                            + (float(PREFERENCE_COVERAGE_WEIGHT)/sum(d["soft"] for d in self.day_data)
                                               if self.utilization else 0))
        self.fixed_cache[di, hotel, keys] = cost
        return cost

    def timing_state(self, di, hotel, keys):
        """Cheapest cost of starting the last stop at each time, before and after a break.

        Moves mostly change the tail of a route, so every prefix is reused.
        """
        cached = self.prefix_cache.get((di, hotel, keys), self)
        if cached is not self:
            return cached
        data, nodes = self.day_data[di], self.nodes[di]
        services, state = data["costs"].get(keys[-1]), None
        cells = data["cells"]
        here = self.index[nodes[keys[-1]].place_id]
        if services is None:
            pass
        elif len(keys) == 1:
            origin = self.index[hotel if data["start"] is None else data["start"]]
            state = np.full((2, cells), inf)
            begin = -(-self.minutes[origin][here]//STEP)
            state[0, begin:] = services[begin:]
        elif (before := self.timing_state(di, hotel, keys[:-1])) is not None:
            previous = nodes[keys[-2]]
            shift = -(-(previous.duration+self.minutes[self.index[previous.place_id]][here])//STEP)
            width = len(data["idle"])
            if shift < cells:
                padded = np.full((2, cells+width-1), inf)
                padded[:, width-1+shift:] = before[:, :cells-shift]
                # reached[layer, start, k] has a gap of width-1-k cells.
                reached = as_strided(padded, (2, cells, width), (*padded.strides, padded.strides[1]))
                state = (reached+data["idle"]).min(axis=2)
                if previous.kind == "check_in":
                    state += data["no_check_in_rest"]
                if data["rest"] and previous.kind in REST_ORIGINS:
                    resting = data["resting_after"] if previous.kind == "check_in" else data["resting"]
                    np.minimum(state[1], (reached[0]+resting).min(axis=1), out=state[1])
                state += services
                if state.min() == inf:
                    state = None
        self.prefix_cache[di, hotel, keys] = state
        return state

    def timing_cost(self, di, hotel, keys):
        """Cheapest service times for one order, with at most one break for the day."""
        if not keys:
            return 0.
        cached = self.timing_cache.get((di, hotel, keys))
        if cached is not None:
            return cached
        data, last, result = self.day_data[di], self.nodes[di][keys[-1]], inf
        if (state := self.timing_state(di, hotel, keys)) is not None:
            end = self.index[hotel if data["end"] is None else data["end"]]
            back = -(-(last.duration+self.minutes[self.index[last.place_id]][end])//STEP)
            free, rested = state[:, :max(0, data["cells"]-back)].min(axis=1, initial=inf)
            result = float(min(free+data["no_rest"], rested))
            if last.kind == "check_in":
                result += data["no_check_in_rest"]
        self.timing_cache[di, hotel, keys] = result
        return result

    def trip_cost(self, hotel, days):
        """Return the quality terms that couple the days, and the money terms."""
        p, w = self.p, self.p.weights
        restaurants, dishes, categories = Counter(), Counter(), Counter()
        expected = high = meals = daily_dishes = 0
        violations, bought = 0., {}
        served_nodes = [(self.days[di], self.nodes[di][key]) for di, keys in enumerate(days) for key in keys
                        ] if self.coverage else ()
        for di, keys in enumerate(days):
            types, served, venues = set(), Counter(), Counter()
            for key in keys:
                node = self.nodes[di][key]
                if not (self.tickets and covered_by_pass(self.tickets.get(node.place_id), di, bought)):
                    expected += node.expected_twice
                    high += node.cost_high
                meals += bool(node.meal)
                if node.kind == "meal":
                    venues[node.place_id] += 1
                    if dish := self.specialty[node.place_id]:
                        served[dish] += 1
                elif node.kind == "visit" and self.category[node.place_id]:
                    types.add(self.category[node.place_id])
            for place_id, uses in venues.items():
                if uses > 1:
                    violations += max(0, uses-same_day_meal_limit(
                        p.meal_requirements, self.days[di].day, place_id, self.count))
            restaurants.update(venues)
            categories.update(types)
            dishes.update(served)
            daily_dishes += sum(n-1 for n in served.values())
        violations += sum(max(0, uses-limit) for key, uses in restaurants.items()
                          if (limit := self.trip_limits[key]) is not None)
        for minimum, matches, distinct in self.coverage:
            found = [node.place_id for day, node in served_nodes if matches(day, node)]
            violations += max(0, minimum-len(set(found) if distinct else found))
        meal_den = len(MEALS)*self.count
        major_missed = self.major and not any(
            self.nodes[di][key].kind == "visit" and self.nodes[di][key].place_id in self.major
            for di, keys in enumerate(days) for key in keys)
        cost = (self.meal_slots-meals)*(MISSED_MEAL_WEIGHT/meal_den+self.missing_rank)
        cost += self.violation*violations
        cost += MAJOR_ATTRACTION_WEIGHT*bool(major_missed)
        if self.limit is not None and high > self.limit:
            cost += self.violation*(1+(high-self.limit)/self.limit)
        cost += sum(n-1 for n in restaurants.values())*(REPEATED_RESTAURANT_WEIGHT/meal_den+REPEAT_RANK)
        excess = max(sum(max(0, n-dish_allowance(self.count)) for n in dishes.values()), daily_dishes)
        cost += DISH_REPEAT_WEIGHT*excess/meal_den
        cost += WITHIN_ALLOWANCE_WEIGHT*max(0, sum(n-1 for n in dishes.values())-excess)/meal_den
        fit = sum(self.variety[category].trip_cost(uses) for category, uses in categories.items())
        cost += w.delta*fit/self.visit_den
        if hotel is not None:
            cost -= w.alpha*.05*self.hotels[hotel].score/100
        amount, money = 2*self.cost_reference, 0.
        gap = max(0, self.floor-expected)/amount if self.floor is not None else 0.
        if p.budget.amount and p.optimization.target_budget_percent is not None:
            money += w.gamma*abs(expected/amount-p.optimization.target_budget_percent/100)
        elif p.optimization.budget_profile not in {"utilization", "no_target"}:
            money += w.gamma*expected/amount
            # Below the floor, spending is neither charged nor rewarded.
            money += min(float(EARLY_BUDGET_WEIGHT), w.gamma)*gap
        elif self.utilization:
            money += float(EARLY_BUDGET_WEIGHT)*gap
        return cost, money

    def cost(self, hotel, days, ceiling=inf):
        """Skip the timing estimate once the other terms already exceed the ceiling."""
        total = sum(self.trip_cost(hotel, days))
        for di, keys in enumerate(days):
            total += self.fixed_cost(di, hotel, keys)
        # Evening bonuses are the only negative timing term.
        if total > ceiling+.05:
            return inf
        for di, keys in enumerate(days):
            total += self.timing_cost(di, hotel, keys)
        return total

    def upper_cost(self, days):
        """Group cost at the top of every price range, the basis of the hard cap."""
        total, bought = 0, {}
        for di, keys in enumerate(days):
            for key in keys:
                node = self.nodes[di][key]
                if not (self.tickets and covered_by_pass(self.tickets.get(node.place_id), di, bought)):
                    total += node.cost_high
        return total

    def fit_budget(self, days):
        """Pay for a move by trading other services down until the trip fits the hard cap.

        A dearer hotel or one more meal often needs several cheaper choices at once.
        Single moves cannot reach that trade because each step alone breaks the cap.
        """
        for _ in range(MAX_REPAIRS):
            excess = self.upper_cost(days)-self.limit
            if excess <= 0:
                return days
            used = Counter(self.nodes[i][key].place_id for i, keys in enumerate(days) for key in keys)
            options = []
            for di, keys in enumerate(days):
                today = {self.nodes[di][key].place_id for key in keys}
                for position, key in enumerate(keys):
                    node = self.nodes[di][key]
                    if node.kind not in {"visit", "meal"} or not node.cost_high or node.place_id in self.locked:
                        continue
                    if node.kind == "visit":
                        if node.place_id in self.major and sum(used[key] for key in self.major) == 1:
                            continue  # Pay for the only major attraction with other services.
                        options.append((False, node.score, node.cost_high, di, position, None))
                    for option in self.day_data[di]["options"][node.meal]:
                        other = self.nodes[di][option]
                        saving = node.cost_high-other.cost_high
                        repeated = bool(used[other.place_id])
                        if saving > 0 and other.place_id not in today and not (repeated and node.kind == "visit"):
                            options.append((repeated, node.score-other.score, saving, di, position, option))
            if not options:
                return None
            enough = [item for item in options if item[2] >= excess]
            # Distinct venues first, then the smallest loss of score. With no single
            # trade large enough, take the largest savings.
            ranked = (sorted(enough, key=lambda item: item[:3]) if enough
                      else sorted(options, key=lambda item: (item[0], -item[2])))
            *_, di, position, option = ranked[min(int(self.random.expovariate(1/3)), len(ranked)-1)]
            route = (*days[di][:position], *((option,) if option else ()), *days[di][position+1:])
            days = (*days[:di], route, *days[di+1:])
        return None

    def with_hotel(self, hotel, days):
        """Swap lodging services, dropping a breakfast the new hotel does not serve."""
        moved = []
        for di, keys in enumerate(days):
            route = []
            for key in keys:
                node = self.nodes[di][key]
                if node.kind in {"check_in", "check_out", "hotel_breakfast"}:
                    key = f"{hotel}:{key.rsplit(':', 1)[1]}"
                    if key not in self.day_data[di]["costs"]:
                        if node.kind == "hotel_breakfast":
                            continue
                        return None
                route.append(key)
            moved.append(tuple(route))
        return tuple(moved)

    def insertions(self, di, keys, key):
        return [(*keys[:i], key, *keys[i:]) for i in range(len(keys)+1)]

    def best_insertion(self, hotel, days, di, key):
        """Rank positions by road cost and time them until a few fit the clock."""
        base = days[di]
        choices = sorted((self.fixed_cost(di, hotel, route), route) for route in self.insertions(di, base, key))
        best, chosen, fitting = inf, None, 0
        for fixed, route in choices:
            if fixed >= best+.05 or fitting == 4:
                break
            value = fixed+self.timing_cost(di, hotel, route)
            fitting += value < inf
            if value < best:
                best, chosen = value, route
        return chosen and (*days[:di], chosen, *days[di+1:])

    def near(self, di, keys, options):
        """Prefer candidates with a small detour from the day's stops."""
        stops = [self.index[self.nodes[di][key].place_id] for key in keys]
        def detour(key):
            row = self.meters[self.index[self.nodes[di][key].place_id]]
            return min((row[stop] for stop in stops if row[stop] is not None), default=0)
        ranked = sorted(options, key=lambda key: (detour(key), key))
        return ranked[min(int(self.random.expovariate(1/3)), len(ranked)-1)]

    def move(self, hotel, days):
        rng, di = self.random, self.random.randrange(self.count)
        data, keys = self.day_data[di], days[di]
        used = {self.nodes[i][key].place_id for i, route in enumerate(days) for key in route}
        served = {self.nodes[di][key].meal for key in keys}
        if (missing := [role for role in data["order"] if role not in served and data["options"][role]]) and rng.random() < .5:
            key = self.near(di, keys, data["options"][rng.choice(missing)])
            return hotel, self.best_insertion(hotel, days, di, key)
        visits = [key for key in keys if self.nodes[di][key].kind == "visit"]
        free = [key for key in visits if self.nodes[di][key].place_id not in self.locked]
        unused = [key for key in data["options"][None] if self.nodes[di][key].place_id not in used]
        without = lambda i, key: tuple(k for k in days[i] if k != key)  # noqa: E731
        def replaced(i, route):
            return (*days[:i], tuple(route), *days[i+1:])
        kind = rng.random()
        if kind < .14 and unused:
            return hotel, self.best_insertion(hotel, days, di, self.near(di, keys, unused))
        if kind < .19 and free:
            return hotel, replaced(di, without(di, rng.choice(free)))
        if kind < .36 and free and unused:
            old = rng.choice(free)
            rest = replaced(di, without(di, old))
            return hotel, self.best_insertion(hotel, rest, di, self.near(di, rest[di] or keys, unused))
        if kind < .56 and self.count > 1 and visits:
            other = rng.choice([i for i in range(self.count) if i != di])
            old = rng.choice(visits)
            moved = replaced(di, without(di, old))
            if old not in self.day_data[other]["costs"]:
                return hotel, None
            swap = [key for key in days[other] if self.nodes[other][key].kind == "visit" and key in data["costs"]]
            if swap and rng.random() < .6:
                back = rng.choice(swap)
                moved = (*moved[:other], tuple(k for k in moved[other] if k != back), *moved[other+1:])
                moved = self.best_insertion(hotel, moved, di, back)
            return hotel, moved and self.best_insertion(hotel, moved, other, old)
        if kind < .70 and len(keys) > 1:
            key = rng.choice(keys)
            return hotel, self.best_insertion(hotel, replaced(di, without(di, key)), di, key)
        if kind < .93 and data["order"]:
            role = rng.choice(list(data["order"]))
            current = next((key for key in keys if self.nodes[di][key].meal == role), None)
            if current and self.nodes[di][current].place_id in self.locked:
                return hotel, None
            choices = [key for key in data["options"][role] if key != current]
            breakfast = f"{hotel}:breakfast"
            if role == "breakfast" and breakfast in data["costs"] and breakfast != current:
                choices.append(breakfast)
            if not choices:
                return hotel, None
            others = [key for key in keys if key != current]
            key = self.near(di, others, choices) if rng.random() < .7 and others else rng.choice(choices)
            swapped = days
            # Trade restaurants when the pick already serves another day.
            for i, route in enumerate(days):
                taken = next((k for k in route if self.nodes[i][k].place_id == self.nodes[di][key].place_id
                              and self.nodes[i][k].kind == "meal"), None)
                if taken and current and i != di:
                    trade = f"{self.nodes[di][current].place_id}:{self.nodes[i][taken].meal}"
                    if trade in self.day_data[i]["costs"] and self.nodes[i][taken].place_id not in self.locked:
                        swapped = (*days[:i], tuple(trade if k == taken else k for k in route), *days[i+1:])
            if current and rng.random() < .6:
                route = tuple(key if k == current else k for k in keys)
                return hotel, (*swapped[:di], route, *swapped[di+1:])
            base = (*swapped[:di], tuple(others), *swapped[di+1:])
            return hotel, self.best_insertion(hotel, base, di, key)
        if hotel is not None and len(self.hotels) > 1:
            other = rng.choice([key for key in self.hotels if key != hotel])
            return other, self.with_hotel(other, days)
        return hotel, None

    def construct(self, hotel):
        """Insert lodging and meals, leaving visits to the search."""
        days = tuple(() for _ in self.days)
        for di, nodes in enumerate(self.nodes):
            for key, node in nodes.items():
                if node.kind in {"check_in", "check_out"} and node.place_id == hotel:
                    if key not in self.day_data[di]["costs"]:
                        return None
                    days = self.best_insertion(hotel, days, di, key) or days
        for di, data in enumerate(self.day_data):
            for role in data["order"]:
                used = {self.nodes[i][key].place_id for i, route in enumerate(days) for key in route}
                options = [key for key in data["options"][role] if self.nodes[di][key].place_id not in used]
                if options:
                    days = self.best_insertion(hotel, days, di, self.near(di, days[di], options)) or days
        for di, data in enumerate(self.day_data):
            for key in data["options"][None]:
                placed = {self.nodes[i][k].place_id for i, route in enumerate(days) for k in route}
                if self.nodes[di][key].place_id in self.p.must_visit_place_ids and self.nodes[di][key].place_id not in placed:
                    days = self.best_insertion(hotel, days, di, key) or days
        return self.with_major(hotel, days)

    def with_major(self, hotel, days):
        """Start from a major attraction. Adding one later takes several moves at once."""
        placed = {self.nodes[di][key].place_id for di, keys in enumerate(days) for key in keys}
        if not self.major or placed & self.major:
            return days
        choices = []
        for di, data in enumerate(self.day_data):
            for key in data["options"][None]:
                if self.nodes[di][key].place_id in self.major and (route := self.best_insertion(hotel, days, di, key)):
                    if self.limit is None or (route := self.fit_budget(route)):
                        choices.append((self.cost(hotel, route), route))
        return min(choices, default=(0., days))[1]

    def drop_poor_value(self, hotel, days, deadline, *, keep_ties=False):
        """Swap out services that a cheaper one replaces at no lower score or trip value.

        Trip value includes the price of missing the spending floor, so a swap
        never undoes spending that the search judged worthwhile. `keep_ties`
        leaves services alone when score and trip value are both equal.
        """
        def better(value, score, old_score):
            return value < current-1e-9 or value <= current and (score > old_score or not keep_ties)

        current = self.cost(hotel, days)
        swaps = 0
        improved = True
        while improved and time.monotonic() < deadline:
            improved = False
            for other, candidate in self.hotels.items():
                if (hotel is None or candidate.score < self.hotels[hotel].score
                        or candidate.nightly_cost >= self.hotels[hotel].nightly_cost
                        or (moved := self.with_hotel(other, days)) is None):
                    continue
                value = self.cost(other, moved)
                if better(value, candidate.score, self.hotels[hotel].score):
                    hotel, days, current, improved = other, moved, value, True
                    swaps += 1
            for di, data in enumerate(self.day_data):
                for position, key in enumerate(days[di]):
                    node = self.nodes[di][key]
                    if node.kind not in {"visit", "meal"} or node.place_id in self.locked:
                        continue
                    used = {self.nodes[i][k].place_id for i, keys in enumerate(days) for k in keys}
                    best = None
                    for option in data["options"][node.meal]:
                        other = self.nodes[di][option]
                        if (other.place_id in used or other.score < node.score
                                or other.expected_twice >= node.expected_twice):
                            continue
                        route = (*days[di][:position], option, *days[di][position+1:])
                        value = self.cost(hotel, (*days[:di], route, *days[di+1:]))
                        if better(value, other.score, node.score) and (best is None or value < best[0]):
                            best = value, route
                    if best is not None:
                        current, days = best[0], (*days[:di], best[1], *days[di+1:])
                        improved = True
                        swaps += 1
        return hotel, days, swaps

    def run(self, hotel, days, deadline, *, temperature=.04):
        """Anneal until the deadline and return the best order found."""
        started = time.monotonic()
        current = best = self.cost(hotel, days)
        state = chosen = (hotel, days)
        moves = 0
        while (now := time.monotonic()) < deadline:
            if len(self.prefix_cache) > MAX_CACHED_PREFIXES:
                self.prefix_cache.clear()
            heat = temperature*max(.02, 1-(now-started)/max(1e-3, deadline-started))**2
            for _ in range(20):
                moves += 1
                new_hotel, new_days = self.move(*state)
                if new_days is not None and self.limit is not None and self.upper_cost(new_days) > self.limit:
                    new_days = self.fit_budget(new_days)
                if new_days is None:
                    continue
                ceiling = current+heat*4 if current < inf else inf
                value = self.cost(new_hotel, new_days, ceiling)
                if value < current or value < inf and self.random.random() < exp((current-value)/heat):
                    state, current = (new_hotel, new_days), value
                    if value < best-1e-9:
                        best, chosen = value, state
        return *chosen, best, moves
