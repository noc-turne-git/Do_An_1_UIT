"""Chat copy for an independently validated itinerary or a recoverable planning stop."""

from shared.planning_endpoints import CABLE_CAR_NOTE, VIRTUAL_IDS
from shared.contracts import CostRange, clock_minutes
from ai.planning.cost_projection import project_itinerary_costs
from ai.planning.place_references import untyped_must_do


PLANNING_MESSAGES = {
    "shared_purchase_unsupported": (
        "Mình chưa có đủ giá hoặc phạm vi của vé dùng chung cho điểm này. "
        "Bạn có thể giữ yêu cầu hoặc chọn điểm có giá vé riêng."
    ),
    "boat_transit_unsupported": (
        "Điểm này phải đi tàu và mình chưa có thời gian đi tàu để xếp vào lịch trình. "
        "Bạn có thể giữ yêu cầu hoặc chọn điểm đi được bằng đường bộ."
    ),
    "blocked": ("Chưa đủ dữ liệu để lập lịch trình cho yêu cầu này. "
                "Bạn có thể bổ sung thông tin hoặc điều chỉnh yêu cầu chuyến đi."),
    "infeasible": ("Không tìm được lịch trình đáp ứng đồng thời các ràng buộc hiện tại. "
                   "Bạn có thể điều chỉnh ngân sách, khung giờ hoặc các điểm bắt buộc."),
    "timeout": ("Đã hết thời gian tìm kiếm lịch trình phù hợp. "
                "Bạn có thể yêu cầu lập lại lịch trình hoặc điều chỉnh yêu cầu chuyến đi."),
    "validation_failed": ("Lịch trình tìm được không vượt qua bước kiểm tra. "
                          "Bạn có thể điều chỉnh yêu cầu chuyến đi để lập lịch lại."),
    "error": "Hệ thống gặp lỗi khi lập lịch trình. Yêu cầu chuyến đi đã được giữ lại.",
}

PLANNING_FAILURE_MESSAGES = {
    "activity_count_conflict": "Số hoạt động hoặc bữa ăn tối thiểu vượt giới hạn của một ngày.",
    "visit_capacity_conflict": "Các điểm bắt buộc trùng những ngày có quá ít chỗ cho hoạt động sau khi xếp các bữa bắt buộc.",
    "visit_time_conflict": "Tổng thời lượng của các điểm bắt buộc vượt số phút còn lại sau giờ nghỉ của ngày có thể ghé.",
    "budget_conflict": "Chi phí dùng để kiểm tra ngân sách của các điểm bắt buộc đã vượt trần hiện tại.",
    "must_visit_unavailable": "Có điểm bắt buộc không đủ thời gian phục vụ trong các khung giờ của chuyến đi.",
    "routing_unavailable": "Không có đường đi qua các điểm cần thiết trong ma trận và khung giờ hiện tại.",
    "hotel_unavailable": "Chưa có khách sạn đáp ứng cả khung nhận phòng, trả phòng và tuyến đi.",
    "meal_provider_missing": "Chưa có đủ địa điểm phục vụ các bữa bắt buộc trong khung giờ và tuyến đi hiện tại.",
    "meal_price_missing": "Có quán phù hợp khung giờ của bữa bắt buộc nhưng chưa có giá để tính vào ngân sách.",
    "interest_provider_missing": "Chưa có đủ địa điểm có thể xếp lịch cho sở thích bắt buộc.",
    "feature_provider_missing": "Chưa có đủ địa điểm có thể xếp lịch với đặc tính bắt buộc.",
    "price_provider_missing": "Chưa có đủ địa điểm có thể xếp lịch và có giá đáp ứng giới hạn.",
    "candidate_shortage": "Danh mục chưa có đủ địa điểm có thể xếp lịch cho yêu cầu của chuyến đi.",
    "required_place_unmodelable": "Có địa điểm bắt buộc chưa đủ dữ liệu giá hoặc điểm đánh giá để xếp lịch.",
    "required_place_unresolved": "Chưa xác định được một địa điểm bắt buộc trong danh mục.",
    "hard_requirement_unsupported": "Có điều kiện bắt buộc mà bước xếp lịch chưa kiểm tra được.",
    "adaptation_deadline": "Đã hết thời gian chuẩn bị dữ liệu cho lịch trình.",
    "solver_deadline": "Đã hết thời gian dành cho bước lập lịch.",
    "validator_deadline": "Đã hết thời gian dành cho bước kiểm tra lịch trình.",
    "validator_exception": "Có lỗi hệ thống khi kiểm tra lịch trình.",
}


MEAL_LABELS = {"breakfast": "bữa sáng", "lunch": "bữa trưa", "dinner": "bữa tối"}


def meal_conflict_text(conflicts):
    """State which meal clashes with which hours, then the choices the user has."""
    def clock(minutes):
        return f"{minutes // 60:02}:{minutes % 60:02}"

    groups = {}
    for item in conflicts:
        days = groups.setdefault(tuple(item.model_dump(exclude={"day"}).values()), (item, []))[1]
        if item.day not in days:
            days.append(item.day)
    statements, changes = [], []
    for item, days in groups.values():
        opens, closes = clock_minutes(item.meal_start), clock_minutes(item.meal_end)
        earliest_end, latest_start = opens + item.duration_minutes, closes - item.duration_minutes
        if latest_start < opens:
            reason, change = "nhưng khung này quá ngắn", "đổi khung giờ của bữa"
        elif clock_minutes(item.activity_end) < earliest_end:
            reason = f"nhưng lịch kết thúc lúc {item.activity_end}"
            change = f"kết thúc muộn hơn (từ {clock(earliest_end)} trở đi)"
        elif clock_minutes(item.activity_start) > latest_start:
            reason = f"nhưng lịch bắt đầu lúc {item.activity_start}"
            change = f"bắt đầu sớm hơn (chậm nhất {clock(latest_start)})"
        else:
            reason = f"nhưng lịch chỉ từ {item.activity_start} đến {item.activity_end}"
            change = "nới khung giờ hoạt động"
        label = MEAL_LABELS[item.role]
        statements.append(f"{label[0].upper()}{label[1:]} ngày {', '.join(map(str, sorted(days)))} cần {item.duration_minutes} phút "
                          f"trong khung {item.meal_start}–{item.meal_end}, {reason}.")
        changes.append(change)
    meals = ", ".join(dict.fromkeys(MEAL_LABELS[item.role] for item in conflicts))
    return " ".join(statements), f"Bạn muốn bỏ {meals} khỏi lịch, hay {' và '.join(dict.fromkeys(changes))}?"


def _format_cost(cost, currency):
    low = f"{cost.min:,}".replace(",", ".")
    high = f"{cost.max:,}".replace(",", ".")
    amount = low if low == high else f"{low}–{high}"
    return f"{amount} {currency}"


def _activity_cost(activity, currency):
    cost = activity.estimated_total_cost
    if cost is None or activity.price_status == "UNKNOWN":
        return "Chưa có giá"
    if activity.price_status == "ESTIMATED_FREE":
        return "Ước tính miễn phí"
    if activity.shared_pass_key and cost.max == 0:
        return "Đã gồm trong vé chung"
    if activity.price_status == "VERIFIED_FREE":
        return {"check_out": "Không tính thêm", "hotel_breakfast": "Đã bao gồm"}.get(
            activity.kind, "Miễn phí")
    return _format_cost(cost, currency)


def _road_access_notes(points, names):
    """One note per kind of access. A schedule with both kinds names the places of each note."""
    groups = [(note, [names.get(key, point.label) for key, point in points.items()
                      if point.visit_includes_cable_car is cable_car])
              for note, cable_car in (("Lịch chỉ tính đường bộ đến điểm tiếp cận, chưa bao gồm hành trình đi tàu.", False),
                                      (CABLE_CAR_NOTE, True))]
    groups = [(note, places) for note, places in groups if places]
    if len(groups) == 1:
        return [groups[0][0]]
    return [f"{note} Áp dụng cho: {', '.join(dict.fromkeys(places))}." for note, places in groups]


def render_itinerary(handoff, planning_input, itinerary):
    names = {item.place_id: item.candidate.name for item in handoff.budget_evaluation.places}
    endpoints = {**names, **{key: point.label for key, point in itinerary.road_access_points.items()}}
    labels = {"check_in": "Nhận phòng", "check_out": "Trả phòng",
              "meal": "Ăn uống", "hotel_breakfast": "Ăn sáng", "visit": "Tham quan"}
    meal_labels = {"breakfast": "Ăn sáng", "lunch": "Ăn trưa", "dinner": "Ăn tối"}
    costs = project_itinerary_costs(itinerary)
    lines = ["Lịch trình chuyến đi"]
    if all(day.date is None for day in itinerary.days) and handoff.request.trip.timing_note:
        lines.append(f"Thời gian dự kiến · {handoff.request.trip.timing_note}")
    if itinerary.selected_hotel_id:
        lodging = f"Lưu trú {itinerary.hotel_nights} đêm tại {names[itinerary.selected_hotel_id]}"
        if costs:
            lodging += f" · {_format_cost(CostRange(**costs['accommodation_total']), itinerary.currency)}"
        lines.append(lodging + ".")
    for day in itinerary.days:
        date_label = day.date.strftime('%d/%m/%Y') if day.date else 'chưa cung cấp'
        lines.extend(["", f"Ngày {day.day} · {date_label}"])
        flexible = costs.get("daily_flexible_costs", {}).get(day.day)
        if flexible is not None:
            lines.append(f"Chi phí linh hoạt · {_format_cost(CostRange(**flexible), itinerary.currency)}")
        if day.start_location_id and day.start_location_id not in VIRTUAL_IDS:
            when = f" lúc {day.departure_time}" if day.departure_time else ""
            lines.append(f"Điểm xuất phát · {endpoints.get(day.start_location_id, day.start_location_id)}{when}")
        for activity in day.activities:
            label = labels.get(activity.kind, "Hoạt động")
            if activity.kind == "meal":
                label = meal_labels.get(activity.meal_type, label)
            line = (f"• {activity.start_time}–{activity.departure_time} · "
                    f"{label} tại {names.get(activity.place_id, activity.place_id)}")
            if activity.kind != "check_in" or not costs:
                line += f" · Chi phí: {_activity_cost(activity, itinerary.currency)}"
            lines.append(line)
        if not day.activities:
            lines.append("Không có hoạt động được xếp lịch.")
        if day.end_location_id and day.end_location_id not in VIRTUAL_IDS:
            name = endpoints.get(day.end_location_id, day.end_location_id)
            lines.append(f"{day.return_time} · Đến {name}" if day.return_time else f"Điểm kết thúc · {name}")
    lines.extend(_road_access_notes(itinerary.road_access_points, names))
    cost = itinerary.summary.total_cost
    if cost is not None:
        label = "Chi phí ước tính trong phạm vi ngân sách"
        if itinerary.budget_cost_categories is not None and "local_transport" not in itinerary.budget_cost_categories:
            label += " (chưa bao gồm chi phí di chuyển)"
        lines.extend(["", f"{label} · {_format_cost(cost, itinerary.currency)}"])
    if itinerary.routing_estimate is not None:
        route = itinerary.routing_estimate
        modes = {"walking": "đi bộ", "bicycle": "xe đạp", "motorbike": "xe máy",
                 "car": "ô tô", "public_transport": "phương tiện công cộng"}
        lines.append(f"Di chuyển bằng {modes.get(route.mode, route.mode)} · Ước tính "
                     f"{itinerary.summary.total_travel_minutes} phút, {route.total_distance_m / 1000:.1f} km "
                     "cho các chặng có dữ liệu tọa độ.")
        if route.mode == "public_transport":
            lines.append("Chưa xác minh tuyến, trạm dừng, vùng phục vụ và lịch chạy thực tế.")
        if any(leg.method == "HAVERSINE" for leg in route.legs or []):
            lines.append("Một số chặng dùng ước tính từ khoảng cách đường chim bay.")
        if route.mode == "motorbike" and getattr(route.provenance, "network_mode", None) == "car":
            lines.append("Tuyến và thời gian xe máy đang tham khảo mạng đường ô tô; chưa xác minh hạn chế dành riêng cho xe máy.")
    if skipped := untyped_must_do(handoff.request):
        lines.append(f"Chưa áp dụng yêu cầu cũ chưa được mô tả đủ cụ thể: {'; '.join(skipped)}.")
    if any(key in VIRTUAL_IDS for day in itinerary.days for key in (day.start_location_id, day.end_location_id)):
        lines.append("Thời gian di chuyển qua đầu mở chưa được xác định.")
    if itinerary.selected_hotel_id:
        lines.append("Tình trạng phòng chưa được xác nhận.")
    if planning_input.optimization.prefer_meals:
        days_by_number = {day.day: day for day in planning_input.time_constraints.days}
        for day in itinerary.days:
            scheduled = {activity.meal_type for activity in day.activities
                         if activity.kind in {"meal", "hotel_breakfast"}}
            missing = [meal_labels[meal.type].lower() for meal in days_by_number[day.day].meal_windows
                       if meal.type not in scheduled]
            if missing:
                lines.append(f"Bữa ăn chưa xếp được ngày {day.day} · {', '.join(missing)}.")
    return "\n".join(lines)
