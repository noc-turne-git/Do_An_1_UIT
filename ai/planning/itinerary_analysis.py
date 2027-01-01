"""Pure measurements over an accepted itinerary and the snapshot saved when it was planned.

Nothing here reprices, reroutes, solves or validates. Missing artifacts only drop the facts they carry.
"""
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from ai.planning.constraints import budget_cost_categories, budget_limit, cost_group
from ai.planning.routing_matrix import itinerary_routing_legs
from ai.planning.scheduling_policy import LONG_GAP_MINUTES, road_policy, visit_preferences
from ai.schemas.analysis_tools import (
    AnalysisFacts, AnalysisNote, CategoryCost, CostFacts, DayCost, DayDensity, DayRoute, DaySchedule, LegFact,
    LodgingCost, PlaceSelection, RouteFacts, ScheduledStop, TravelerFacts,
)
from shared.budget_scope import PLANNING_COST_CATEGORIES, budget_category
from shared.contracts import CostRange, Itinerary, PlanningInput, TripRequest, ValidationResult, clock_minutes
from shared.planning_endpoints import CABLE_CAR_NOTE, VIRTUAL_IDS

EVERYTHING = {'overview', 'improvement'}
CATEGORY_NAMES = {'food': 'ăn uống', 'accommodation': 'lưu trú', 'attraction_tickets': 'vé tham quan',
                  'local_transport': 'di chuyển'}
EXPLAINED_PLACES = 20


@dataclass(frozen=True)
class ItineraryEvidence:
    itinerary: Itinerary
    itinerary_id: str
    source: Literal['current', 'before_edit', 'history']
    names: dict[str, str]
    request: TripRequest | None = None
    budget_vnd: int | None = None
    places: tuple = ()
    solver_input: PlanningInput | None = None
    handoff: object | None = None
    validation: ValidationResult | None = None

    def name(self, place_id):
        if place_id is None or place_id in VIRTUAL_IDS:
            return 'điểm đầu hoặc cuối ngày chưa xác định'
        return self.names.get(place_id, place_id)


class Notes:
    def __init__(self):
        self.findings, self.suggestions, self.limitations = [], [], []

    def find(self, code, topic, message, *, day=None, warning=True):
        self.findings.append(AnalysisNote(code=code, topic=topic, message=message, day=day,
                                          severity='warning' if warning else 'info'))

    def suggest(self, code, topic, message, *, day=None):
        self.suggestions.append(AnalysisNote(code=code, topic=topic, message=message, day=day))

    def limit(self, code, topic, message):
        self.limitations.append(AnalysisNote(code=code, topic=topic, message=message))


def _kind(activity):
    return activity.kind or 'visit'


def _add(costs):
    costs = list(costs)
    return CostRange(min=sum(cost.min for cost in costs), max=sum(cost.max for cost in costs))


def _percent(value, whole):
    return round(100 * value / whole, 1) if whole else None


def _labels(categories):
    return ', '.join(CATEGORY_NAMES.get(item, item) for item in categories)


def _schedule(evidence, day):
    return DaySchedule(day=day.day, date=day.date.isoformat() if day.date else None,
        departure_time=day.departure_time, return_time=day.return_time,
        stops=[ScheduledStop(start=a.start_time, end=a.departure_time, kind=_kind(a), name=evidence.name(a.place_id),
                             meal_type=a.meal_type, travel_minutes_before=a.travel_minutes_from_previous,
                             cost=a.estimated_total_cost, price_status=a.price_status,
                             included_in_shared_ticket=bool(a.shared_pass_key and a.estimated_total_cost
                                                            and not a.estimated_total_cost.max))
               for a in day.activities])


def _costs(evidence, notes):
    itinerary, planning = evidence.itinerary, evidence.solver_input
    scope = itinerary.budget_cost_categories
    if scope is None and planning is not None:
        scope = budget_cost_categories(planning)
    if scope is None:
        scope = list(PLANNING_COST_CATEGORIES)
        notes.limit('COST_SCOPE_NOT_RECORDED', 'budget', 'Bản lịch cũ không ghi rõ các nhóm chi phí được tính vào tổng.')
    categories = {place.place_id: place.budget_category for place in planning.candidate_places} if planning else {}
    if planning is None and any(_kind(a) == 'visit' for day in itinerary.days for a in day.activities):
        notes.limit('VISIT_CATEGORY_NOT_RECORDED', 'budget',
                    'Bản lịch cũ không còn phân loại chi tiết, nên chi phí tại quán cà phê nếu có nằm trong nhóm tham quan.')

    priced, unpriced, estimated = {}, Counter(), Counter()
    days, itemized_days = [], {}
    for day in itinerary.days:
        in_scope, without_lodging, missing = [], [], 0
        for activity in day.activities:
            group = cost_group(_kind(activity), categories.get(activity.place_id))
            category = budget_category(group) or group
            rows = priced.setdefault(category, [])
            cost = activity.estimated_total_cost
            if cost is None:
                unpriced[category] += 1
                missing += category in scope
                continue
            rows.append(cost)
            estimated[category] += activity.price_status in {'ESTIMATED', 'ESTIMATED_FREE'}
            if category in scope:
                in_scope.append(cost)
                if category != 'accommodation':
                    without_lodging.append(cost)
        itemized_days[day.day] = (_add(in_scope), missing)
        days.append(DayCost(day=day.day, total=day.day_total_cost, excluding_lodging=_add(without_lodging),
                            unpriced_items=missing))

    total = itinerary.summary.total_cost
    missing = sum(row.unpriced_items for row in days)
    transport_total = 'local_transport' in scope
    itemized = _add(cost for cost, _ in itemized_days.values())
    def matches(stored, items):
        # Unknown prices leave the stored total empty. A legacy transport charge is part of it but was never itemized.
        return stored is None or (items.max <= stored.max if transport_total else stored == items)

    reconciled = matches(total, itemized) and all(matches(row.total, itemized_days[row.day][0]) for row in days)
    usable = reconciled and not missing and total is not None
    if not reconciled:
        notes.find('COST_MISMATCH', 'budget', 'Tổng chi phí đã lưu không khớp với chi phí từng hoạt động. '
                   'Số liệu chi phí cần được kiểm tra lại nên không tính tỷ lệ và không xếp hạng ngày.')
    if missing:
        notes.find('UNPRICED_ITEMS', 'budget', f'{missing} hoạt động chưa xác định được giá và chưa có trong tổng.')

    budget = planning.budget.amount if planning else evidence.budget_vnd
    limit = budget_limit(planning.budget) if planning and budget is not None else None
    rows = [CategoryCost(category=category, included_in_total=category in scope, known_cost=_add(costs),
                unpriced_items=unpriced[category], estimated_items=estimated[category],
                percent_of_total=_percent(_add(costs).max, total.max) if usable and category in scope else None,
                percent_of_budget=_percent(_add(costs).max, budget) if usable and category in scope and budget else None)
            for category, costs in priced.items()]
    top = max((row.excluding_lodging.max for row in days), default=0) if usable and not transport_total else 0

    check_ins = [(day.day, a) for day in itinerary.days for a in day.activities if a.kind == 'check_in']
    lodging = None
    if len(check_ins) == 1:
        number, stay = check_ins[0]
        lodging = LodgingCost(name=evidence.name(stay.place_id), nights=itinerary.hotel_nights, recorded_on_day=number,
                              total=stay.estimated_total_cost, price_status=stay.price_status)
        notes.limit('LODGING_ON_CHECK_IN_DAY', 'budget', f'Toàn bộ tiền lưu trú được ghi vào ngày nhận phòng (ngày '
                    f'{number}), nên so sánh giữa các ngày dùng chi phí không gồm lưu trú.')
        if stay.price_status == 'ESTIMATED':
            notes.limit('LODGING_RATE_UNCONFIRMED', 'budget',
                        'Giá lưu trú là ước tính, chưa xác nhận phòng trống, giá theo ngày ở, thuế và phụ thu.')
    elif not check_ins:
        notes.limit('NO_LODGING', 'budget', 'Lịch không có khách sạn nên tổng chi phí chưa gồm lưu trú.')

    excluded = [name for name in (*PLANNING_COST_CATEGORIES, 'local_transport') if name not in scope]
    if excluded:
        notes.limit('COST_SCOPE', 'budget', f'Tổng chi phí chưa gồm: {_labels(excluded)}.')
    if transport_total:
        notes.limit('TRANSPORT_NOT_ITEMIZED', 'budget',
                    'Tổng đã gồm phí di chuyển nhưng bản lịch không lưu riêng khoản này, nên không so sánh được giữa các ngày.')
    if sum(estimated.values()):
        notes.limit('ESTIMATED_PRICES', 'budget', f'{sum(estimated.values())} hoạt động dùng giá ước tính tại thời điểm '
                    'lập lịch. Mua sắm và chi phí phát sinh không được tính.')
    if usable and budget:
        if total.max > budget:
            allowed = limit is not None and total.max <= limit
            notes.find('OVER_BUDGET', 'budget', 'Chi phí dự kiến cao hơn ngân sách'
                       + (' nhưng còn trong mức vượt đã cho phép.' if allowed else '.'), warning=not allowed)
            notes.suggest('REDUCE_COST', 'budget', 'Cân nhắc đổi khách sạn hoặc quán ăn có giá thấp hơn.')
        else:
            notes.find('WITHIN_BUDGET', 'budget', 'Chi phí dự kiến nằm trong ngân sách.', warning=False)
    return CostFacts(currency=itinerary.currency, reconciled=reconciled, total=total,
        included_categories=scope, excluded_categories=excluded, budget=budget, budget_limit=limit,
        remaining_budget=budget - total.max if usable and budget is not None else None,
        percent_of_budget=_percent(total.max, budget) if usable and budget else None,
        categories=rows, days=days, lodging=lodging,
        most_expensive_days_excluding_lodging=[r.day for r in days if top and r.excluding_lodging.max == top])


def _routes(evidence, notes):
    itinerary, planning = evidence.itinerary, evidence.solver_input
    estimate = itinerary.routing_estimate
    legs = estimate.legs if estimate else None
    if legs is None and planning is not None:
        legs = itinerary_routing_legs(planning, itinerary.days) or None
    distances = {(leg.day, leg.from_place_id, leg.to_place_id): leg.distance_m for leg in legs or ()}
    mode = estimate.mode if estimate else planning.travel_time_matrix.mode if planning else None
    policy = road_policy(mode) if mode else None
    days = []
    for day in itinerary.days:
        known, unknown = [], 0
        if day.activities:
            stops = [day.start_location_id, *(a.place_id for a in day.activities), day.end_location_id]
            minutes = [*(a.travel_minutes_from_previous for a in day.activities), day.return_travel_minutes]
            for start, end, duration in zip(stops, stops[1:], minutes):
                if duration is None:
                    unknown += 1
                    continue
                known.append(LegFact(from_name=evidence.name(start), to_name=evidence.name(end), minutes=duration,
                                     distance_m=distances.get((day.day, start, end))))
        distance = sum(leg.distance_m for leg in legs if leg.day == day.day) if legs is not None else None
        longest = max(known, key=lambda leg: leg.minutes, default=None)
        days.append(DayRoute(day=day.day, known_travel_minutes=sum(leg.minutes for leg in known), distance_m=distance,
                             legs_without_time=unknown, longest_leg=longest if longest and longest.minutes else None))
        if policy and distance is not None and distance > policy.daily_soft_meters:
            notes.find('LONG_DAILY_DISTANCE', 'route', f'Quãng đường ngày {day.day} khoảng {distance / 1000:.1f} km, '
                       f'vượt mức ưu tiên {policy.daily_soft_meters / 1000:g} km mỗi ngày của bộ lập lịch.', day=day.day)
            notes.suggest('GROUP_NEARBY_PLACES', 'route',
                          f'Cân nhắc thay điểm ở xa nhất của ngày {day.day} bằng điểm gần các điểm còn lại.', day=day.day)
    total = sum(row.known_travel_minutes for row in days)
    if total != itinerary.summary.total_travel_minutes:
        notes.find('TRAVEL_MISMATCH', 'route', 'Tổng thời gian di chuyển đã lưu không khớp với tổng các chặng.')
    if any(row.legs_without_time for row in days):
        notes.limit('OPEN_ENDPOINTS', 'route', 'Một số chặng ở đầu hoặc cuối ngày chưa có vị trí xác định nên chưa được '
                    'tính vào thời gian di chuyển.')
    if any(row.distance_m is None for row in days):
        notes.limit('DISTANCE_NOT_RECORDED', 'route', 'Bản lịch cũ không lưu quãng đường.')
    notes.limit('ESTIMATED_TRAVEL', 'route', 'Thời gian di chuyển là ước tính khi lập lịch, chưa tính giao thông thực tế.')
    if itinerary.map_only_places:
        notes.limit('MAP_ONLY_PLACES', 'route', 'Chỉ hiển thị trên bản đồ, chưa xếp vào lịch: '
                    + ', '.join(place.name for place in itinerary.map_only_places[:8]) + '.')
    access = itinerary.road_access_points.values()
    if any(point.visit_includes_cable_car for point in access):
        notes.limit('CABLE_CAR_IN_VISIT', 'route', CABLE_CAR_NOTE)
    if any(not point.visit_includes_cable_car for point in access):
        notes.limit('FERRY_NOT_INCLUDED', 'route', 'Một số tuyến chỉ tính đến điểm đường bộ, chưa tính chặng đi tàu.')
    most = max((row.known_travel_minutes for row in days), default=0)
    return RouteFacts(mode=mode, total_known_travel_minutes=total, days=days,
                      most_travel_days=[row.day for row in days if most and row.known_travel_minutes == most])


def _density(evidence, notes):
    planning = evidence.solver_input
    sources = {day.day: day for day in planning.time_constraints.days} if planning else {}
    rows = []
    for day in evidence.itinerary.days:
        source = sources.get(day.day)
        target, maximum, busy_limit = (visit_preferences(source, planning.target_activities_per_day)
                                       if source else (None, None, None))
        visits = sum(_kind(a) == 'visit' for a in day.activities)
        busy = (sum(clock_minutes(a.departure_time) - clock_minutes(a.start_time) + (a.travel_minutes_from_previous or 0)
                    for a in day.activities) + (day.return_travel_minutes or 0))
        blocks = [(b, clock_minutes(b.end_time) - clock_minutes(b.start_time)) for b in day.time_blocks if b.end_time]
        versus = None
        if maximum is not None and visits > maximum:
            versus = 'above_preferred_max'
        elif target is not None:
            versus = 'above_target' if visits > target else 'below_target' if visits < target else 'on_target'
        rows.append(DayDensity(day=day.day, visits=visits, versus_target=versus,
            meals=sum(a.kind in {'meal', 'hotel_breakfast'} for a in day.activities),
            pace=source.pace.value if source else None, target_visits=target, preferred_max_visits=maximum,
            busy_minutes=busy, preferred_busy_minutes=busy_limit,
            rest_minutes=sum(size for block, size in blocks if block.kind == 'rest'),
            free_minutes_between_stops=sum(size for block, size in blocks if block.kind == 'free_time'),
            first_stop_start=day.activities[0].start_time if day.activities else None,
            last_stop_end=day.activities[-1].departure_time if day.activities else None))
        for block, size in blocks:
            if block.kind == 'free_time' and size > LONG_GAP_MINUTES:
                notes.find('LONG_GAP', 'density', f'Ngày {day.day} trống {size} phút từ {block.start_time} đến '
                           f'{block.end_time}.', day=day.day, warning=False)
                notes.suggest('USE_LONG_GAP', 'density', f'Có thể thêm hoạt động nhẹ hoặc để nghỉ trong khoảng '
                              f'{block.start_time}–{block.end_time} ngày {day.day}.', day=day.day)
    if any(row.target_visits is None for row in rows):
        notes.limit('NO_PACE_TARGET', 'density', 'Bản lịch không lưu mức hoạt động mục tiêu, nên chỉ có số liệu, '
                    'chưa có căn cứ để kết luận ngày quá dày hay quá thưa.')
    lighter = [row.day for row in rows if row.versus_target == 'below_target']
    for row in rows:
        busy = row.preferred_busy_minutes is not None and row.busy_minutes > row.preferred_busy_minutes
        crowded = row.versus_target == 'above_preferred_max'
        if crowded:
            notes.find('TOO_MANY_VISITS', 'density', f'Ngày {row.day} có {row.visits} điểm tham quan, vượt mức tối đa ưu '
                       f'tiên {row.preferred_max_visits} của nhịp độ đã chọn.', day=row.day)
        if busy:
            notes.find('BUSY_DAY', 'density', f'Ngày {row.day} có {row.busy_minutes} phút hoạt động và di chuyển, vượt mức '
                       f'ưu tiên {row.preferred_busy_minutes} phút.', day=row.day)
        if crowded or busy:
            targets = ', '.join(str(day) for day in lighter if day != row.day)
            notes.suggest('LIGHTEN_DAY', 'density', f'Cân nhắc bớt một điểm tham quan của ngày {row.day}'
                          + (f' hoặc chuyển sang ngày {targets}.' if targets else '.'), day=row.day)
        elif row.versus_target == 'below_target':
            notes.find('FEWER_VISITS_THAN_TARGET', 'density', f'Ngày {row.day} có {row.visits} điểm tham quan, thấp hơn '
                       f'mục tiêu {row.target_visits}.', day=row.day, warning=False)
    return rows


def _planning_notes(evidence, notes):
    """Repeat what the validator recorded when the itinerary was accepted, by rule."""
    if evidence.validation is None:
        notes.limit('VALIDATION_NOT_AVAILABLE', 'planning',
                    'Không còn chi tiết cảnh báo của lần kiểm tra khi lập lịch.')
        return
    codes = set()
    for warning in evidence.validation.warnings:
        if warning.rule == 'opening_hours':
            notes.find('OPENING_HOURS_UNVERIFIED', 'planning', warning.message)
        elif warning.rule == 'meal_coverage':
            notes.find('MEAL_NOT_SCHEDULED', 'planning', f'Ngày {warning.day} chưa xếp được bữa '
                       f'{ {"breakfast": "sáng", "lunch": "trưa", "dinner": "tối"}.get(warning.actual, warning.actual)}.',
                       day=warning.day)
        elif warning.rule == 'pace':
            notes.find('NO_MATCHING_VISIT', 'planning', warning.message, day=warning.day)
        elif warning.rule == 'diversity' and 'diversity' not in codes:
            notes.find('REPEATED_EXPERIENCE', 'planning', 'Có loại trải nghiệm lặp lại nhiều hơn mức ưu tiên.')
        elif warning.rule == 'meal' and 'meal' not in codes:
            notes.find('REPEATED_MEAL', 'planning', 'Có quán ăn hoặc nhóm món lặp lại nhiều hơn mức ưu tiên.')
        codes.add(warning.rule)
    if 'opening_hours' in codes:
        notes.suggest('CONFIRM_OPENING_HOURS', 'planning', 'Kiểm tra lại giờ mở cửa của các địa điểm trước khi đi.')
    if 'meal_coverage' in codes:
        notes.suggest('ADD_MISSING_MEAL', 'planning', 'Bổ sung quán ăn cho các bữa chưa xếp.')
    if codes & {'diversity', 'meal'}:
        notes.suggest('VARY_EXPERIENCES', 'planning', 'Cân nhắc thay một điểm hoặc quán bị lặp loại để lịch đa dạng hơn.')


def _travelers(evidence, notes, *, asked):
    request = evidence.request
    travelers = request.travelers if request else None
    if asked:
        notes.limit('NO_CHILD_SUITABILITY_DATA', 'planning', 'Dữ liệu địa điểm không có đánh giá về độ tuổi hay mức phù hợp '
                    'với trẻ nhỏ, nên chỉ có thể nêu dữ kiện về thời gian, di chuyển và nghỉ ngơi, chưa thể kết luận.')
        if travelers is None or not travelers.children:
            notes.limit('NO_CHILDREN_RECORDED', 'planning', 'Yêu cầu chuyến đi chưa ghi nhận trẻ em, nên lịch và chi phí '
                        'chưa được lập cho trẻ.')
        elif not travelers.children_ages:
            notes.limit('CHILD_AGES_UNKNOWN', 'planning', 'Yêu cầu chuyến đi chưa có tuổi của trẻ.')
    if request is None:
        return None
    return TravelerFacts(adults=travelers.adults, children=travelers.children, children_ages=travelers.children_ages,
        interests=request.preferences.interests or [],
        stated_conditions=[item.description for item in request.additional_constraints])


def _selection(evidence, place_id):
    planning, handoff = evidence.solver_input, evidence.handoff
    slots = [(day.day, a) for day in evidence.itinerary.days for a in day.activities if a.place_id == place_id]
    candidate = next((place for place in evidence.places if place.place_id == place_id), None)
    hotels = planning.hotel_candidates if planning else []
    hotel = next((item for item in hotels if item.place_id == place_id), None)
    kinds = {_kind(a) for _, a in slots}
    is_lodging = hotel is not None or bool(kinds & {'check_in', 'check_out'})
    result = PlaceSelection(name=evidence.name(place_id), scheduled=bool(slots),
        scheduled_at=[f'Ngày {day} {a.start_time}–{a.departure_time} ({a.meal_type or _kind(a)})' for day, a in slots],
        role='lodging' if is_lodging else 'meal' if 'meal' in kinds else 'visit' if kinds else None,
        in_candidate_pool=candidate is not None if evidence.places else None)
    charge = next((a for _, a in slots if a.kind not in {'check_out', 'hotel_breakfast'}), None)
    if charge is not None:
        result.cost, result.price_status = charge.estimated_total_cost, charge.price_status
    if candidate is not None:
        result.rating, result.rating_count = candidate.rating, candidate.user_rating_count
        result.matched_interests = candidate.suitability.matched_interests
    if planning is not None:
        result.required_by_user = place_id in planning.must_visit_place_ids
        result.avoided_by_user = place_id in planning.avoid_place_ids
        baseline = planning.baseline
        if baseline is not None and slots:
            result.kept_from_previous_version = (baseline.keep_hotel and baseline.hotel_id == place_id if is_lodging else
                                                 any(a.place_id == place_id for a in baseline.activities))
    if handoff is not None:
        result.required_by_user = result.required_by_user or place_id in handoff.must_visit_place_ids
        scores = {score.place_id: score for score in handoff.scores}
        ratings = [r for r in scores[place_id].ratings if r.final_rank] if place_id in scores else []
        if ratings:
            best = min(ratings, key=lambda rating: rating.final_rank)
            result.suitability_rank = best.final_rank
            result.suitability_compared = sum(any(r.role == best.role and r.final_rank for r in score.ratings)
                                              for score in handoff.scores if score.group == scores[place_id].group)
    if hotel is not None:
        result.nightly_cost = hotel.nightly_cost
        result.nightly_cost_rank_from_cheapest = 1 + sum(item.nightly_cost < hotel.nightly_cost for item in hotels)
        result.lodging_options_compared = len(hotels)
    return result


def _selections(evidence, notes, *, day, place_id):
    if place_id is not None:
        chosen = [place_id]
    else:
        days = [item for item in evidence.itinerary.days if day in (None, item.day)]
        chosen = list(dict.fromkeys(
            [pid for pid in [evidence.itinerary.selected_hotel_id if day is None else None] if pid]
            + [a.place_id for item in days for a in item.activities if _kind(a) in {'visit', 'meal', 'check_in'}]))
    if len(chosen) > EXPLAINED_PLACES:
        notes.limit('PLACES_OMITTED', 'planning', f'Chỉ nêu dữ kiện của {EXPLAINED_PLACES}/{len(chosen)} địa điểm.')
    rows = [_selection(evidence, pid) for pid in chosen[:EXPLAINED_PLACES]]
    notes.limit('SOLVER_REASON_NOT_RECORDED', 'planning', 'Hệ thống tối ưu đồng thời điểm phù hợp, chi phí, di chuyển và '
                'thời gian nhưng không lưu lý do riêng cho từng địa điểm được chọn hoặc bị loại. Chỉ có thể nêu các dữ '
                'kiện đã ghi nhận, không thể khẳng định yếu tố nào quyết định.')
    if any(row.in_candidate_pool is None for row in rows):
        notes.limit('SELECTION_DATA_NOT_AVAILABLE', 'planning',
                    'Bản lịch cũ không còn danh sách ứng viên, điểm xếp hạng và giá so sánh.')
    return rows


def analyze(evidence, focuses, *, day=None, place_id=None):
    """Return typed facts and notes. The caller checks that day exists in the itinerary."""
    focuses, notes = set(focuses), Notes()
    wide = bool(focuses & EVERYTHING)
    itinerary = evidence.itinerary
    if evidence.source == 'before_edit':
        notes.limit('EDIT_IN_PROGRESS', 'planning', 'Đang có yêu cầu sửa lịch chưa hoàn tất. Phân tích dùng bản lịch đã '
                    'chấp nhận trước khi sửa.')
    elif evidence.source == 'history':
        notes.limit('EARLIER_ITINERARY', 'planning', 'Kế hoạch hiện tại chưa có lịch hoàn chỉnh. Phân tích dùng lịch hoàn '
                    'tất gần nhất trong hội thoại, với phần dữ liệu còn lưu.')
    wants_people = 'suitability' in focuses
    cost = _costs(evidence, notes) if wide or 'budget' in focuses else None
    route = _routes(evidence, notes) if wide or focuses & {'route', 'suitability'} else None
    density = _density(evidence, notes) if wide or focuses & {'density', 'suitability'} else None
    travelers = _travelers(evidence, notes, asked=wants_people) if wide or wants_people else None
    if wide:
        _planning_notes(evidence, notes)
    if wide and not all(item.date for item in itinerary.days):
        notes.suggest('SET_TRAVEL_DATES', 'planning', 'Chốt ngày đi để kiểm tra lại giờ mở cửa và giá theo ngày.')
    places = (_selections(evidence, notes, day=day, place_id=place_id)
              if 'explanation' in focuses or place_id is not None else [])
    facts = AnalysisFacts(total_days=len(itinerary.days), asked_day=day, checked_when_planned=True,
        # One place already lists its own slots.
        schedule=[] if focuses == {'explanation'} and place_id is not None else [
            _schedule(evidence, item) for item in itinerary.days if day in (None, item.day)],
        cost=cost, route=route, density=density, travelers=travelers, places=places)

    def relevant(items):
        return [item for item in items if day is None or item.day in (None, day)]

    return facts, relevant(notes.findings), relevant(notes.suggestions), notes.limitations
