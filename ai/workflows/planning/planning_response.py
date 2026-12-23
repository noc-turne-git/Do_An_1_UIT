"""Chat copy for an independently validated itinerary or a recoverable planning stop."""

from shared.planning_endpoints import VIRTUAL_IDS


PLANNING_MESSAGES = {
    "shared_purchase_unsupported": (
        "Phiên bản này chưa tính được chi phí của một vé dùng chung cho nhiều điểm. "
        "Bạn có thể giữ yêu cầu hoặc chọn điểm có giá vé riêng."
    ),
    "blocked": ("Chưa đủ dữ liệu để lập lịch trình cho yêu cầu này. "
                "Bạn có thể bổ sung thông tin hoặc điều chỉnh yêu cầu chuyến đi."),
    "infeasible": ("Không tìm được lịch trình đáp ứng đồng thời các ràng buộc hiện tại. "
                   "Bạn có thể điều chỉnh ngân sách, khung giờ hoặc các điểm bắt buộc."),
    "timeout": ("Đã hết thời gian tìm kiếm lịch trình phù hợp. "
                "Bạn có thể yêu cầu lập lại lịch trình hoặc điều chỉnh yêu cầu chuyến đi."),
    "validation_failed": ("Lịch trình tìm được không vượt qua bước kiểm tra. "
                          "Bạn có thể điều chỉnh yêu cầu chuyến đi để lập lịch lại."),
    "error": ("Có lỗi khi lập lịch trình. Bạn có thể điều chỉnh yêu cầu chuyến đi để lập lịch lại."),
}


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
    if activity.price_status == "VERIFIED_FREE":
        return {"check_out": "Không tính thêm", "hotel_breakfast": "Đã bao gồm"}.get(
            activity.kind, "Miễn phí")
    return _format_cost(cost, currency)


def render_itinerary(handoff, planning_input, itinerary):
    names = {item.place_id: item.candidate.name for item in handoff.budget_evaluation.places}
    endpoints = {**names, **{key: point.label for key, point in itinerary.road_access_points.items()}}
    labels = {"check_in": "Nhận phòng", "check_out": "Trả phòng",
              "meal": "Ăn uống", "hotel_breakfast": "Ăn sáng", "visit": "Tham quan"}
    meal_labels = {"breakfast": "Ăn sáng", "lunch": "Ăn trưa", "dinner": "Ăn tối"}
    lines = ["Lịch trình chuyến đi"]
    if all(day.date is None for day in itinerary.days) and handoff.request.trip.timing_note:
        lines.append(f"Thời gian dự kiến · {handoff.request.trip.timing_note}")
    if itinerary.selected_hotel_id:
        lines.append(f"Lưu trú {itinerary.hotel_nights} đêm tại {names[itinerary.selected_hotel_id]}.")
    for day in itinerary.days:
        date_label = day.date.strftime('%d/%m/%Y') if day.date else 'chưa cung cấp'
        lines.extend(["", f"Ngày {day.day} · {date_label}"])
        if day.start_location_id and day.start_location_id not in VIRTUAL_IDS:
            when = f" lúc {day.departure_time}" if day.departure_time else ""
            lines.append(f"Điểm xuất phát · {endpoints.get(day.start_location_id, day.start_location_id)}{when}")
        for activity in day.activities:
            label = labels.get(activity.kind, "Hoạt động")
            if activity.kind == "meal":
                label = meal_labels.get(activity.meal_type, label)
            lines.append(f"• {activity.start_time}–{activity.departure_time} · "
                         f"{label} tại {names.get(activity.place_id, activity.place_id)} · "
                         f"Chi phí: {_activity_cost(activity, itinerary.currency)}")
        if not day.activities:
            lines.append("Không có hoạt động được xếp lịch.")
        if day.end_location_id and day.end_location_id not in VIRTUAL_IDS:
            name = endpoints.get(day.end_location_id, day.end_location_id)
            lines.append(f"{day.return_time} · Đến {name}" if day.return_time else f"Điểm kết thúc · {name}")
    if itinerary.road_access_points:
        lines.append("Lịch chỉ tính đường bộ đến điểm tiếp cận, chưa bao gồm hành trình đi tàu.")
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
