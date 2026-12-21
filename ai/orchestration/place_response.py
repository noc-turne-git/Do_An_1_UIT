"""Render a validated catalog result in the existing chat message."""
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from ai.agents.destination.catalog import AREA_CITIES, area_key
from ai.schemas.chat_memory import ReceiptEvidence
from ai.schemas.place_contracts import PlaceBatchResult, PlaceLookupResult, PlaceReference, PlaceTurnState
from ai.workflows.turns import TurnResult


LABELS = {
    "description": "mô tả", "classification": "phân loại", "address": "địa chỉ",
    "coordinates": "tọa độ", "photos": "ảnh", "rating": "đánh giá", "opening_hours": "giờ mở cửa",
    "visit_duration": "thời lượng tham quan", "amenities_activities": "tiện ích và hoạt động",
    "price": "giá",
}
PRICE_STATUS = {
    "UNKNOWN": "chưa rõ", "VERIFIED_PRICE": "giá đã xác minh", "VERIFIED_FREE": "miễn phí đã xác minh",
    "DOCUMENTED_PRICE": "giá có tài liệu", "ESTIMATED": "ước tính", "ESTIMATED_FREE": "ước tính miễn phí",
    "UNVERIFIED": "chưa xác minh", "VERIFIED": "đã xác minh",
}
WARNINGS = {
    "INVALID_STORED_FIELD": "một phần dữ liệu lưu không hợp lệ",
    "INVALID_STORED_PRICE": "một phần dữ liệu giá lưu không hợp lệ",
    "PLANNING_DEFAULT": "mình chưa có thời lượng tham quan riêng cho địa điểm này",
    "TRUNCATED": "đã giới hạn độ dài dữ liệu hiển thị",
}


def _hours(hours):
    if hours.is_closed:
        return "đóng cửa theo lịch"
    if hours.open is None or hours.close is None:
        return "chưa có đủ giờ mở và đóng"
    return f"{hours.open}–{hours.close}"


def _render_hours(place):
    lines = []
    hours = place.opening_hours
    if hours:
        for day in hours.weekly_schedule or ():
            day_label = "Chủ nhật" if day.weekday == 7 else f"Thứ {day.weekday + 1}"
            lines.append(f"{day_label} — {_hours(day)}")
        for special in hours.special_hours or ():
            note = f" ({special.note})" if special.note else ""
            lines.append(f"Ngoại lệ {special.date:%d/%m/%Y} — {_hours(special)}{note}")
    verification = {True: "đã xác minh", False: "chưa xác minh", None: "chưa có thông tin xác minh"}
    lines.append(f"Xác minh lịch mở cửa — {verification[place.opening_hours_verified]}.")
    timezone = hours.timezone if hours else place.opening_hours_timezone
    if timezone:
        timezone_label = "giờ Việt Nam" if timezone == "Asia/Ho_Chi_Minh" else timezone
        lines.append(f"Múi giờ — {timezone_label}.")
    elif hours:
        lines.append("Mình chưa có thông tin về múi giờ của lịch này.")
    if hours and not hours.special_hours:
        lines.append("Mình chưa có giờ mở cửa riêng cho ngày lễ hoặc các ngày đặc biệt.")
    lines.append("Mình chưa xác nhận được địa điểm có đang mở cửa ngay lúc này.")
    return lines


def _amount(amount):
    low, high = amount.min, amount.max
    if low is None and high is None:
        return "chưa có số tiền"
    if low is None:
        bounds = f"tối đa {high:,}"
    elif high is None:
        bounds = f"từ {low:,}"
    else:
        bounds = f"{low:,}" if low == high else f"{low:,}–{high:,}"
    return f"{bounds} {amount.currency or '(chưa có tiền tệ)'}"


def _render_price(price):
    if price is None:
        return []
    status = PRICE_STATUS.get(price.source_status, price.source_status) or "chưa có trạng thái"
    unit = "chưa biết đơn vị" if price.unit in {None, "UNIT_UNKNOWN"} else price.unit
    lines = [f"Giá tham khảo — {_amount(price)} · {unit} · {status}."]
    if price.original_amount:
        lines.append(f"Giá gốc đã lưu — {_amount(price.original_amount)}.")
    if price.service_scope:
        lines.append(f"Phạm vi giá — {price.service_scope}.")
    if price.conditions or price.requires_conditions:
        lines.append(f"Điều kiện giá — {price.conditions or 'chưa có thông tin cụ thể'}.")
    if price.snapshot_as_of:
        lines.append(f"Mốc dữ liệu giá — {price.snapshot_as_of}.")
    lines.extend(f"Nguồn giá — {url}" for url in price.source_urls or ())
    return lines


def render_details(result):
    place = result.place
    lines = [f"## Thông tin địa điểm — {place.name}"]
    if place.area_id:
        lines.append(f"Khu vực — {AREA_CITIES.get(area_key(place.area_id), place.area_id)}")
    for field in result.requested_fields:
        if field == "description" and place.description:
            lines.append(f"Mô tả — {place.description}")
        elif field == "classification":
            values = dict.fromkeys(value for value in (place.category, place.primary_taxonomy,
                                   *(place.types or []), *(place.taxonomy_tags or [])) if value)
            if values:
                lines.append(f"Phân loại — {', '.join(values)}")
        elif field == "address" and place.address:
            lines.append(f"Địa chỉ — {place.address}")
        elif field == "coordinates":
            if place.latitude is not None:
                lines.append(f"Vĩ độ — {place.latitude}")
            if place.longitude is not None:
                lines.append(f"Kinh độ — {place.longitude}")
        elif field == "photos":
            for photo in place.photos or ():
                link = photo.url or f"mã ảnh {photo.photo_reference}"
                attribution = f" · {', '.join(photo.attributions)}" if photo.attributions else ""
                lines.append(f"Ảnh — {link}{attribution}")
        elif field == "rating":
            if place.rating is not None:
                lines.append(f"Điểm đánh giá đã lưu — {place.rating:g}/5")
            if place.rating_count is not None:
                lines.append(f"Số lượt đánh giá đã lưu — {place.rating_count}")
        elif field == "opening_hours":
            lines.extend(_render_hours(place))
        elif field == "visit_duration" and place.visit_duration:
            duration = place.visit_duration
            label = "Thời lượng ước tính" if duration.source == "estimated" else "Thời lượng đã lưu"
            lines.append(f"{label} — thường {duration.typical_minutes} phút "
                         f"({duration.min_minutes}–{duration.max_minutes} phút) · nguồn {duration.source}")
            if duration.source_url:
                lines.append(f"Nguồn thời lượng — {duration.source_url}")
            if duration.crawled_at:
                lines.append(f"Ngày ghi nhận thời lượng — {duration.crawled_at:%d/%m/%Y}")
            if duration.reason:
                lines.append(f"Ghi chú thời lượng — {duration.reason}")
        elif field == "amenities_activities":
            if place.reservation_required is not None:
                reservation = "cần đặt trước" if place.reservation_required else "không yêu cầu đặt trước"
                lines.append(f"Đặt trước — {reservation} theo thông tin mình có.")
            lines.extend(f"Ghi chú tiếp cận — {note}" for note in place.accessibility_notes or ())
            if place.breakfast:
                lines.append(f"Chính sách bữa sáng — {place.breakfast} · nguồn {place.breakfast_source}")
        elif field == "price":
            lines.extend(_render_price(place.price))
            lines.append("Mình chưa tính tổng chi phí cho cả nhóm.")
    if result.missing_fields:
        missing = []
        for field in result.missing_fields:
            label = LABELS[field]
            if field == "rating" and (place.rating is not None or place.rating_count is not None):
                label = "số lượt đánh giá" if place.rating is not None else "điểm đánh giá"
            if field == "coordinates" and (place.latitude is not None or place.longitude is not None):
                label = "kinh độ" if place.latitude is not None else "vĩ độ"
            missing.append(label)
        lines.append(f"Mình chưa có đủ thông tin về {', '.join(missing)}.")
    lines.extend(f"{LABELS[item.field].capitalize()} — {WARNINGS[item.code]}." for item in result.warnings)
    if place.last_verified_at:
        lines.append(f"Lần kiểm tra thông tin gần nhất — {place.last_verified_at:%d/%m/%Y}.")
    # Catalog text stays inside its field paragraph in the Markdown message.
    return "\n\n".join(" ".join(line.splitlines()) for line in lines)


def place_turn(context, terminal, *, failure=None):
    metadata = PlaceTurnState()
    turn = TurnResult(context.request, run=context.previous, consultation=context.consultation,
                      planning=False, place_lookup=metadata)
    error = failure or (terminal.error.code if terminal.error else None)
    if error is None:
        try:
            result = TypeAdapter(PlaceLookupResult).validate_python(terminal.output)
        except ValidationError:
            error = "INVALID_TOOL_OUTPUT"
    if error is not None:
        turn.error = turn.tool_status = error
        if error in {"INVALID_TOOL_ARGUMENTS", "INVALID_PLACE_BINDING", "PLACE_DETAILS_RETRY_REQUIRED",
                     "TOOL_CALL_ID_CONFLICT"}:
            turn.reply = "Mình chưa xác thực được yêu cầu tra cứu. Bạn gửi lại tên hoặc mã địa điểm nhé."
        elif error in {"TOOL_TIMEOUT", "AGENT_TIMEOUT"}:
            turn.reply = "Mình tra cứu hơi lâu và chưa lấy được thông tin. Bạn thử lại nhé."
        else:
            turn.reply = "Mình chưa lấy được thông tin địa điểm. Bạn thử lại nhé."
        return turn, None

    if isinstance(result, PlaceBatchResult):
        return batch_turn(turn, result), result
    turn.tool_status = result.status
    turn.error = result.error_code
    turn.reply = render_lookup(result, metadata)
    return turn, result


def memory_catalog_evidence(result, metadata):
    """Derive evidence directly from validated fields rendered in this reply."""
    if result is None:
        return ()
    if isinstance(result, PlaceBatchResult):
        found = [item.result for item in result.items if item.result.status == 'FOUND']
        references = metadata.recent_places
    elif result.status == 'FOUND':
        found, references = [result], [metadata.recent]
    else:
        return ()
    evidence = []
    for details, reference in zip(found, references):
        place = details.place
        if reference is None or reference.place_id != place.place_id:
            continue
        unavailable = set(details.missing_fields) | {warning.field for warning in details.warnings}
        available = set(details.requested_fields) - unavailable
        fact_lines = [f'{place.name} (place_id: {place.place_id})']
        hours = place.opening_hours
        if ('opening_hours' in available and place.opening_hours_verified is True
                and hours and (hours.weekly_schedule or hours.special_hours)):
            fact_lines.append(f'{place.name} — ' + ' '.join(_render_hours(place)))
        if ('price' in available and place.price
                and place.price.source_status in {'VERIFIED_PRICE', 'VERIFIED_FREE', 'VERIFIED'}):
            # Keep the qualifications attached to the price.
            fact_lines.append(f'{place.name} — ' + ' '.join(_render_price(place.price)))
        evidence.extend(ReceiptEvidence(reference_id=reference.reference_id, fact=fact, status='completed')
                        for fact in fact_lines if len(fact.encode('utf-8')) <= 1024)
    return tuple(evidence)


def render_lookup(result, metadata):
    if result.status == "FOUND":
        place = result.place
        metadata.recent = PlaceReference(place_id=place.place_id, name=place.name, area_id=place.area_id,
            address=place.address, external_id=place.external_id, reference_id=f"catalog:{uuid4().hex}", source="catalog")
        return render_details(result)
    if result.status == "NEEDS_CHOICE":
        if result.has_more:
            return "Mình tìm thấy vài địa điểm cùng tên. Bạn cho mình biết khu vực hoặc tên đầy đủ hơn nhé."
        metadata.fields = result.requested_fields
        lines = ["Mình tìm thấy các địa điểm sau. Bạn muốn tra cứu địa điểm nào?"]
        for ref in result.choices:
            choice = ref.model_copy(update={"position": len(metadata.choices) + 1})
            metadata.choices.append(choice)
            area = AREA_CITIES.get(area_key(choice.area_id), choice.area_id) if choice.area_id else None
            qualifier = " · ".join(part for part in (area, choice.address) if part)
            lines.append(f"Địa điểm {choice.position} — {choice.name}" + (f" · {qualifier}" if qualifier else ""))
        return "\n\n".join(" ".join(line.splitlines()) for line in lines)
    if result.status == "NEEDS_INPUT":
        return {
            "AREA_REQUIRED": "Bạn cho mình biết thành phố hoặc khu vực cụ thể của địa điểm nhé.",
            "REFERENCE_REQUIRED": "Bạn đang hỏi địa điểm nào? Bạn có thể gửi tên, mã hoặc vị trí trong lịch.",
            "PLACE_NAME_REQUIRED": "Bạn cho mình biết tên chính xác của địa điểm và khu vực nếu có nhé.",
        }[result.reason]
    if result.status == "NOT_FOUND":
        return ("Đây là một mốc trong lịch trình. Mình chưa có thông tin địa điểm cho mốc này."
                if result.reason == "VIRTUAL_PLACE" else
                "Mình chưa tìm thấy địa điểm này. Bạn có thể gửi thêm tên đầy đủ hoặc khu vực nhé.")
    if result.error_code == "INVALID_PLACE_BINDING":
        return "Mình chưa xác thực được mã hoặc lựa chọn. Bạn gửi lại tên hoặc mã địa điểm nhé."
    return "Mình chưa lấy được thông tin địa điểm. Bạn thử lại nhé."


def batch_turn(turn, batch):
    metadata = turn.place_lookup
    sections = []
    statuses = set()
    for item in batch.items:
        result = item.result
        statuses.add(result.status)
        section = render_lookup(result, metadata)
        if result.status == "FOUND":
            metadata.recent_places.append(metadata.recent)
        else:
            label = " ".join(item.label.splitlines()) if item.label else f"Mục {item.request_index}"
            sections.append(f"## {label}\n\n{section}")
            continue
        sections.append(section)
    turn.reply = "\n\n---\n\n".join(sections)
    if len(statuses) == 1:
        turn.tool_status = batch.items[0].result.status
        turn.error = batch.items[0].result.error_code
    else:
        turn.tool_status = "PARTIAL" if "FOUND" in statuses else "NEEDS_INPUT"
    return turn
