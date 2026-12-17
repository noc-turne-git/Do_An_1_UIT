"""Chat copy for an independently validated itinerary or a recoverable planning stop."""

from shared.planning_endpoints import VIRTUAL_IDS


PLANNING_MESSAGES = {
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


def render_itinerary(handoff, planning_input, itinerary):
    names = {item.place_id: item.candidate.name for item in handoff.budget_evaluation.places}
    labels = {"check_in": "Nhận phòng", "check_out": "Trả phòng",
              "meal": "Ăn uống", "hotel_breakfast": "Ăn sáng", "visit": "Tham quan"}
    lines = ["Lịch trình chuyến đi"]
    if itinerary.selected_hotel_id:
        lines.append(f"Lưu trú {itinerary.hotel_nights} đêm tại {names[itinerary.selected_hotel_id]}.")
    for day in itinerary.days:
        lines.extend(["", f"Ngày {day.day} · {day.date:%d/%m/%Y}"])
        if day.start_location_id and day.start_location_id not in VIRTUAL_IDS:
            lines.append(f"Điểm xuất phát · {names.get(day.start_location_id, day.start_location_id)}")
        for activity in day.activities:
            label = labels.get(activity.kind, "Hoạt động")
            lines.append(f"• {activity.start_time}–{activity.departure_time} · "
                         f"{label} tại {names.get(activity.place_id, activity.place_id)}")
        if not day.activities:
            lines.append("Không có hoạt động được xếp lịch.")
        if day.end_location_id and day.end_location_id not in VIRTUAL_IDS:
            name = names.get(day.end_location_id, day.end_location_id)
            lines.append(f"{day.return_time} · Đến {name}" if day.return_time else f"Điểm kết thúc · {name}")
    cost = itinerary.summary.total_cost
    if cost is not None:
        low = f"{cost.min:,}".replace(",", ".")
        high = f"{cost.max:,}".replace(",", ".")
        amount = low if low == high else f"{low}–{high}"
        lines.extend(["", f"Chi phí ước tính trong phạm vi ngân sách · {amount} {itinerary.currency}"])
    if planning_input.travel_time_matrix.provenance is not None:
        lines.append("Thời gian di chuyển được ước tính từ tọa độ.")
    if any(key in VIRTUAL_IDS for day in itinerary.days for key in (day.start_location_id, day.end_location_id)):
        lines.append("Thời gian di chuyển qua đầu mở chưa được xác định.")
    if itinerary.selected_hotel_id:
        lines.append("Tình trạng phòng chưa được xác nhận.")
    return "\n".join(lines)
