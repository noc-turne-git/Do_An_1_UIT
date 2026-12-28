"""Render validated search results and keep them for follow-up questions."""
import re

from pydantic import ValidationError

from ai.agents.destination.catalog import AREA_CITIES
from ai.orchestration.cost_response import UNITS, _money
from ai.orchestration.place_response import PRICE_STATUS
from ai.schemas.place_contracts import PlaceTurnState
from ai.schemas.search_tools import DEFAULT_RADIUS_KM, SearchPlacesResult
from ai.workflows.turns import TurnResult
from shared.taxonomy import TERMS, Taxonomy

CATEGORY_NAMES = {**{tag.value: TERMS[tag][0] for tag in Taxonomy}, 'cafe': 'Quán cà phê'}
NOTICES = {
    'EMBEDDING_UNAVAILABLE': 'Tìm kiếm theo ngữ nghĩa đang không khả dụng, nên mình tạm so khớp từ khóa. '
                             'Kết quả có thể bỏ sót nơi dùng cách diễn đạt khác.',
    'EMBEDDING_MISSING': 'Nhóm địa điểm này chưa có dữ liệu tìm theo ngữ nghĩa, nên mình so khớp từ khóa. '
                         'Kết quả có thể bỏ sót nơi dùng cách diễn đạt khác.',
    'PREFERENCES_UNAVAILABLE': 'Mình chưa có sở thích đã lưu nào áp dụng được cho lần tìm này.',
}


def _text(value):
    return re.sub(r'([\\`*_\[\]<>#|~])', r'\\\1', ' '.join(value.split()))


def _number(value):
    return f'{value:g}'.replace('.', ',')


def _price(price):
    if price is None or price.min is None or price.max is None or price.currency != 'VND':
        return 'chưa có giá'
    if price.max == 0:
        return PRICE_STATUS.get(price.source_status, 'miễn phí')
    status = PRICE_STATUS.get(price.source_status)
    return _money(price.min, price.max) + UNITS.get(price.unit, '') + (f' ({status})' if status else '')


def _item(index, item, *, show_area):
    place = item.place
    facts = [_price(place.price)]
    if place.rating is not None:
        facts.insert(0, f'{_number(place.rating)}/5' + (f' ({place.rating_count} đánh giá)' if place.rating_count else ''))
    if item.distance_km is not None:
        distance = f'{item.distance_km * 1000:.0f} m' if item.distance_km < 1 else f'{_number(round(item.distance_km, 1))} km'
        facts.append(f'cách khoảng {distance}')
    if place.business_status == 'CLOSED_TEMPORARILY':
        facts.append('đang tạm đóng cửa')
    where = [_text(place.address)] if place.address else []
    if show_area and place.area_id in AREA_CITIES and AREA_CITIES[place.area_id] not in (place.address or ''):
        where.append(AREA_CITIES[place.area_id])
    lines = [f'{index}. **{_text(place.name)}** — {" · ".join(facts)}']
    if where:
        lines.append(' · '.join(where))
    if place.description:
        lines.append(_text(place.description))
    return '\n\n   '.join(lines)


def _criteria(result):
    """Repeat the applied conditions, so a misread request is visible."""
    criteria, anchor = result.context.criteria, result.context.anchor
    parts = []
    if criteria.categories:
        parts.append(', '.join(CATEGORY_NAMES[tag].lower() for tag in criteria.categories)
                     if len(criteria.categories) <= 3 else 'nhiều nhóm địa điểm')
    if criteria.name_query:
        parts.append(f'tên hoặc địa chỉ có “{_text(criteria.name_query)}”')
    if criteria.area:
        parts.append(f'tại {_text(criteria.area)}')
    if anchor:
        parts.append(f'trong {_number(criteria.radius_km or DEFAULT_RADIUS_KM)} km quanh {_text(anchor.reference.name)}')
    if criteria.min_price_vnd is not None:
        parts.append(f'giá từ {_money(criteria.min_price_vnd, criteria.min_price_vnd)}')
    if criteria.max_price_vnd is not None:
        parts.append(f"giá {'dưới' if criteria.max_price_exclusive else 'tối đa'} "
                     f'{_money(criteria.max_price_vnd, criteria.max_price_vnd)}')
    if criteria.min_rating is not None:
        parts.append(f'đánh giá từ {_number(criteria.min_rating)}')
    if criteria.open_now:
        parts.append('đang trong giờ mở cửa theo lịch')
    elif criteria.open_on or criteria.open_time:
        parts.append('mở cửa ' + ' '.join(filter(None, (
            f'lúc {criteria.open_time}' if criteria.open_time else None,
            f'ngày {criteria.open_on:%d/%m/%Y}' if criteria.open_on else 'hôm nay'))))
    if criteria.semantic_query:
        parts.append(f'ưu tiên “{_text(criteria.semantic_query)}”')
    return ', '.join(parts)


def _gaps(result):
    return [text for count, text in (
        (result.price_straddles, f'{result.price_straddles} nơi có khoảng giá vượt ra ngoài mức bạn yêu cầu'),
        (result.price_unknown, f'{result.price_unknown} nơi chưa có giá'),
        (result.hours_unknown, f'{result.hours_unknown} nơi chưa có giờ mở cửa'),
        (result.quality_unknown, f'{result.quality_unknown} nơi '
         + ('không có từ khóa phù hợp trong mô tả' if result.mode == 'keyword' else 'chưa có thông tin về tiêu chí bạn cần')),
    ) if count]


def _interest_question(context):
    where = (f' quanh {_text(context.anchor.reference.name)}' if context.anchor
             else f' ở {_text(context.criteria.area)}' if context.criteria.area else '')
    options = '\n'.join(f'{number}. {label}' for number, label in enumerate(
        ('Tất cả', *(_text(option.label) for option in context.interest_options)), 1))
    return (f'Được chứ! Mình thấy bạn có lưu mấy sở thích này nè 😊 Lần này bạn muốn mình tìm{where} theo mục nào?'
            f'\n\n{options}\n\nBạn trả lời bằng số hay bằng tên đều được, chọn nhiều mục cũng không sao nhé!')


def render_search(result):
    if result.status == 'NEEDS_CHOICE':
        lines = ['Mình tìm thấy các địa điểm sau. Bạn muốn tìm quanh địa điểm nào?']
        for index, choice in enumerate(result.choices, 1):
            qualifier = ' · '.join(filter(None, (AREA_CITIES.get(choice.area_id, choice.area_id), choice.address)))
            lines.append(_text(f'Địa điểm {index} — {choice.name}' + (f' · {qualifier}' if qualifier else '')))
        return '\n\n'.join(lines)
    notices = [NOTICES[code] for code in result.warnings if code in NOTICES]
    if result.needs == 'interests':
        return _interest_question(result.context)
    if result.status == 'NEEDS_INPUT':
        question = {
            'area': 'Bạn muốn tìm ở thành phố nào?',
            'anchor': 'Bạn cho mình tên đầy đủ và khu vực của địa điểm muốn tìm quanh đó nhé.',
            'criteria': 'Bạn thích kiểu địa điểm nào, ví dụ quán cà phê, bảo tàng hay bãi biển?',
        }[result.needs]
        return ' '.join([*notices, question])
    if result.reason:
        return {
            'AREA_NOT_IN_CATALOG': 'Mình chưa có dữ liệu địa điểm ở khu vực này. Hiện mình tìm được tại '
                                   + ', '.join(AREA_CITIES.values()) + '.',
            'ANCHOR_NOT_FOUND': 'Mình chưa tìm thấy địa điểm bạn muốn tìm quanh đó. Bạn gửi tên đầy đủ và khu vực nhé.',
            'ANCHOR_WITHOUT_COORDINATES': 'Địa điểm này chưa có tọa độ, nên mình chưa tìm quanh đó được.',
        }[result.reason]

    context, gaps = result.context, _gaps(result)
    more = result.skipped_shown > 0
    conditions = _criteria(result)
    if result.status == 'NO_RESULTS':
        lines = [f"Mình không tìm thấy địa điểm {'nào khác ' if more else ''}phù hợp" + (f': {conditions}.' if conditions else '.')]
    else:
        lines = [f"Mình tìm được {len(result.items)} địa điểm{' khác' if more else ''}" + (f': {conditions}.' if conditions else '.')]
        lines.extend(_item(index, item, show_area=result.area_id is None) for index, item in enumerate(result.items, 1))
        if len(result.items) < result.requested_limit:
            lines.append(f"Đây là tất cả nơi {'còn lại ' if more else ''}đáp ứng điều kiện trong dữ liệu của mình.")
    if gaps:
        lines.append(f"Mình không đưa vào {', '.join(gaps)}.")
    lines.extend(notices)
    if result.items:
        notes = []
        if 'QUALITY_UNVERIFIED' in result.warnings:
            notes.append(f'“{_text(context.criteria.semantic_query)}” được xếp theo mô tả đã lưu, mình chưa xác minh thực tế.')
        if context.anchor:
            notes.append('Khoảng cách tính theo đường chim bay.')
        if context.criteria.open_now or context.criteria.open_on or context.criteria.open_time:
            notes.append('Giờ mở cửa lấy theo lịch đã lưu, bạn nên xác nhận trước khi đi.')
        if notes:
            lines.append(' '.join(notes))
        if context.has_more:
            lines.append('Bạn có thể yêu cầu xem thêm nơi khác.')
    elif not more:
        lines.append('Bạn có muốn đổi khu vực hoặc điều kiện nào không?')
    return '\n\n'.join(lines)


def search_turn(context, terminal, *, failure=None):
    """A search is read-only, so the request and workflow pass through unchanged."""
    state = PlaceTurnState()
    turn = TurnResult(context.request, run=context.previous, consultation=context.consultation,
                      planning=False, place_lookup=state)
    result = None
    error = failure or (terminal.error.code if terminal.error else None)
    if error is None:
        try:
            result = SearchPlacesResult.model_validate(terminal.output)
            error = result.error_code
        except ValidationError:
            error = 'INVALID_TOOL_OUTPUT'
    if error is not None:
        turn.error = turn.tool_status = error
        turn.reply = {
            'CATALOG_UNAVAILABLE': 'Mình chưa đọc được dữ liệu địa điểm. Bạn thử lại sau nhé.',
            'TOOL_TIMEOUT': 'Mình tìm hơi lâu và chưa có kết quả. Bạn thử lại nhé.',
            'AGENT_TIMEOUT': 'Mình tìm hơi lâu và chưa có kết quả. Bạn thử lại nhé.',
        }.get(error, 'Mình chưa xác thực được yêu cầu tìm kiếm. Bạn nói lại khu vực và loại địa điểm cần tìm nhé.')
        return turn
    turn.tool_status = result.status
    turn.reply = render_search(result)
    state.search = result.context
    state.choices = [choice.model_copy(update={'position': index}) for index, choice in enumerate(result.choices, 1)]
    return turn
