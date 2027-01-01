"""Render a validated cost estimate and keep its places and facts for follow-ups."""
from urllib.parse import urlparse

from pydantic import ValidationError

from ai.agents.destination.catalog import AREA_CITIES, area_key
from ai.orchestration.place_response import PRICE_STATUS
from ai.schemas.cost_tools import EstimatePlaceCostResult
from ai.schemas.place_contracts import PlaceDetailField, PlaceTurnState
from ai.workflows.turns import TurnResult
from shared.contracts import FREE_MEAL_BELOW_AGE

UNITS = {
    'VND_PER_PERSON_MEAL': '/người/bữa', 'VND_PER_PERSON_VISIT': '/người/lượt', 'VND_PER_PERSON_NIGHT': '/người/đêm',
    'VND_FREE': '', 'VND_PER_PERSON_DRINK': '/người/đồ uống', 'VND_PER_PERSON_SNACK': '/người/món',
    'VND_PER_PERSON_TOUR': '/người/tour', 'VND_PER_PERSON_ROUND_TRIP': '/người/khứ hồi',
    'VND_PER_PERSON_MONUMENT': '/người/điểm', 'VND_PER_PERSON_BOAT_TRIP': '/chuyến thuyền',
    'VND_PER_ROOM_NIGHT': '/phòng/đêm', 'VND_PER_GROUP_VISIT': '/nhóm/lượt',
}
SERVINGS = {'meal': 'bữa', 'cafe': 'đồ uống', 'snack': 'phần'}
SOURCES = {'user': 'bạn vừa cung cấp', 'previous': 'theo lần tính trước', 'trip': 'theo thông tin chuyến đi',
           'default': 'mặc định'}
MISSING = {
    'price': 'Mình chưa có giá dùng được của địa điểm này.',
    'child_price': 'Dữ liệu chưa có giá vé trẻ em áp dụng được cho đoàn này, nên phần này chỉ gồm người lớn.',
    'child_ages': 'Giá vé trẻ em phụ thuộc độ tuổi, nên phần này chỉ gồm người lớn. Bạn cho mình tuổi của từng bé để tính đủ nhé.',
    'room_allocation': 'Chưa đủ căn cứ để tính vì số khách mỗi phòng vượt mức áp dụng của giá đã lưu.',
    'shared_ticket': 'Nơi này dùng vé chung hoặc vé combo, mình chưa đủ căn cứ để tính riêng.',
    'service_details': 'Giá phụ thuộc loại vé hoặc dịch vụ cụ thể, nên mình chưa thể nhân cho cả đoàn.',
    'invalid_price': 'Dữ liệu giá đã lưu chưa đủ tin cậy để tính.',
    'not_found': 'Mình chưa tìm thấy địa điểm này trong danh mục.',
    'web_price': 'Nơi này chưa có trong danh mục, nên mình tra giá trên web ở phần bên dưới.',
    'web_unavailable': 'Mình chưa tìm thấy địa điểm này trong danh mục và cũng chưa tra được giá trên web.',
}
WEB_OFFER = ('Bạn có muốn mình tìm giá tham khảo trên web cho phần còn thiếu không? '
             'Giá tìm được sẽ kèm nguồn, ghi rõ là chưa xác minh và không cộng vào tổng trên.')


def _line(value):
    return ' '.join(value.splitlines())


def _money(low, high):
    amount = f'{low:,}' if low == high else f'{low:,}–{high:,}'
    return amount.replace(',', '.') + 'đ'


def _fare(fare):
    label = 'Người lớn' if fare.audience == 'adult' else 'Trẻ em'
    return (f'{label} — {_money(fare.unit_min, fare.unit_max)} × {fare.count} = '
            f'{_money(fare.unit_min * fare.count, fare.unit_max * fare.count)}')


def _party(party):
    if party.composition_assumed:
        return f'{party.total} người, tạm tính tất cả theo giá người lớn vì chưa rõ số trẻ em'
    text = f'{party.adults} người lớn'
    if party.children:
        ages = f" ({', '.join(map(str, party.children_ages))} tuổi)" if party.children_ages else ''
        text += f' và {party.children} trẻ em{ages}'
    return text


def _child_portions(party):
    free = party.total - (party.meal_payers or party.total)
    text = f'Tạm tính {free} trẻ dưới {FREE_MEAL_BELOW_AGE} tuổi không tốn suất ăn riêng.' if free else ''
    if party.children > free:
        text += f"{' ' if text else ''}{'Trẻ còn lại' if free else 'Trẻ em'} được tính như một suất vì dữ liệu giá không có mức riêng."
    return text


def _item(item, party):
    lines = []
    quantity = []
    if item.category == 'lodging':
        if item.rooms:
            quantity.append(f"{len(item.rooms)} phòng ({' + '.join(map(str, item.rooms))} khách)")
        elif item.charged_people:
            quantity.append(f'{item.charged_people} người')
        if item.nights:
            quantity.append(f'{item.nights} đêm')
    elif item.charged_people:
        group = 'người lớn' if item.status == 'PARTIAL' else 'người'
        quantity.append(f'{item.charged_people} {group}')
        if item.meals:
            quantity.append(f'{item.meals} {SERVINGS[item.category]}')
    rate = f'{_money(item.unit_min, item.unit_max)}{UNITS.get(item.unit, "")}' if item.unit_min is not None else None
    free = item.price_group == 'free'
    if item.total_min is not None:
        if item.shared_with:
            lines.append(f'Dùng chung vé với {_line(item.shared_with)}, không cộng thêm lần nữa.')
        else:
            # An incomplete audience tariff covers adults only, and its fare line below already shows their total.
            if item.status != 'PARTIAL' or not item.fares:
                label = 'Người lớn' if item.status == 'PARTIAL' else 'Thành tiền'
                lines.append(f'{label} — {"0đ (miễn phí)" if free else _money(item.total_min, item.total_max)}')
        if item.audience_tariff:
            lines.extend(_fare(fare) for fare in item.fares)
        elif not free and rate:
            lines.append(f"Cách tính — {' × '.join([rate, *quantity])}")
    elif rate:
        lines.append(f'Đơn giá tham khảo — {rate}')
    if item.missing:
        lines.append(MISSING[item.missing])
    if item.price_group != 'unknown':
        lines.append(f"Loại giá — {PRICE_STATUS.get(item.price_status, item.price_status)}.")
    if item.child_fare_estimated:
        lines.append('Chưa có giá vé riêng cho trẻ em, nên tạm tính trẻ em theo giá người lớn.')
    if item.category in {'meal', 'cafe', 'snack'} and party.children and item.total_min is not None:
        lines.append(_child_portions(party))
    if item.catalog_warning == 'hotel_estimate_inventory_unconfirmed':
        lines.append('Chưa xác nhận phòng trống, giá theo ngày ở, thuế và phụ thu.')
    lines.extend(f'Điều kiện giá — {_line(condition)}' for condition in item.conditions if condition.strip())
    if item.snapshot_as_of and item.snapshot_as_of != 'catalog_observation':
        lines.append(f'Mốc dữ liệu giá — {item.snapshot_as_of}.')
    lines.extend(f'Nguồn giá — {url}' for url in item.source_urls)
    return [f'### {_line(item.name)}', *lines]


def _closing(result, party):
    """The last sentence answers the cost question directly; web-only results are answered by the web text."""
    if result.total_min is not None:
        free = result.total_max == 0
        approximate = result.area_meals or any(item.price_group == 'estimated' for item in result.items)
        amount = 'miễn phí (0đ)' if free else _money(result.total_min, result.total_max)
        return (f"Vậy tổng chi phí là {'khoảng ' if approximate and not free else ''}{amount} "
                f'cho {_party(party)} — {SOURCES[party.source]}.')
    if result.known_min is not None:
        return (f'Phần đã biết là {_money(result.known_min, result.known_max)}. '
                'Đây chưa phải tổng chi phí vì còn khoản chưa có giá.')
    if result.web_prices:
        return None
    return 'Chưa tính được tổng chi phí vì chưa có giá phù hợp.'


def _offers_web_search(result, web_available):
    """Offer a search only for prices that this turn has not already looked up on the web."""
    return web_available and result.status == 'PARTIAL' and (result.scope == 'area' or any(
        item.missing not in {None, 'web_price', 'web_unavailable'} for item in result.items))


def web_source_list(result):
    """Fallback when the found prices could not be worded: the sources alone, without any amount."""
    links = [f'- [{urlparse(source.url).netloc}](<{source.url}>)'
             for evidence in result.web_prices for source in evidence.sources]
    return 'Mình tìm được các nguồn sau nhưng chưa tổng hợp được giá. Bạn mở nguồn để xem giúp mình nhé.\n\n' + '\n'.join(links)


def render_cost(result, *, web_available):
    if result.status == 'NEEDS_CHOICE':
        lines = ['Mình tìm thấy các địa điểm sau. Bạn muốn tính chi phí cho địa điểm nào?']
        for index, choice in enumerate(result.choices, 1):
            area = AREA_CITIES.get(area_key(choice.area_id), choice.area_id) if choice.area_id else None
            qualifier = ' · '.join(part for part in (area, choice.address) if part)
            lines.append(_line(f'Địa điểm {index} — {choice.name}' + (f' · {qualifier}' if qualifier else '')))
        return '\n\n'.join(lines)
    if result.status == 'NEEDS_INPUT':
        questions = {'place': 'tên đầy đủ của địa điểm và khu vực', 'area': 'thành phố hoặc khu vực',
                     'party': 'số người (người lớn, trẻ em)', 'nights': 'số đêm ở'}
        return f"Để tính chi phí, bạn cho mình biết thêm {', '.join(questions[need] for need in result.needs)} nhé."

    party = result.party
    lines = ['## Ước tính chi phí']
    for item in result.items:
        lines.extend(_item(item, party))
    notes = []
    if result.nights_source in {'trip', 'previous'}:
        notes.append(f'Số đêm lấy {SOURCES[result.nights_source]}.')
    if result.rooms_source == 'default' and any(item.rooms for item in result.items):
        notes.append('Số phòng tạm chia theo sức chứa của giá đã lưu. Bạn có thể cho mình số phòng khác.')
    area = result.area_meals
    if area:
        city = AREA_CITIES.get(area.area_id, area.area_id)
        if area.unit_min is None:
            notes.append(f'Mình mới có {area.sample_count} mẫu giá bữa ăn phù hợp tại {city}, '
                         f'chưa đủ {area.minimum_samples} mẫu để ước lượng.')
        else:
            notes.extend([
                f'Cách tính — {_money(area.unit_min, area.unit_max)}/người/bữa × {party.meal_payers or party.total} người × '
                f'{area.meals_per_day} bữa/ngày × {area.days} ngày',
                f'Đây là ước lượng theo khu vực, dùng trung vị của {area.sample_count} quán tại {city} '
                'có giá theo người/bữa. Giá không tách riêng bữa sáng, trưa, tối và chưa gồm đồ uống ngoài.'])
            if party.children:
                notes.append(_child_portions(party))
    closing = _closing(result, party)
    if notes or closing:
        lines.append('---')
        lines.extend(notes)
        if closing:
            lines.append(closing)
    if _offers_web_search(result, web_available):
        lines.extend(['---', WEB_OFFER])
    return '\n\n'.join(lines)


def cost_turn(context, terminal, *, web_available=False, failure=None):
    """Cost questions are read-only, so the request and workflow pass through unchanged.

    Returns the validated result too, because prices found on the web still need wording.
    """
    state = PlaceTurnState()
    turn = TurnResult(context.request, run=context.previous, consultation=context.consultation,
                      planning=False, place_lookup=state)
    result = None
    error = failure or (terminal.error.code if terminal.error else None)
    if error is None:
        try:
            result = EstimatePlaceCostResult.model_validate(terminal.output)
            error = result.error_code
        except ValidationError:
            error = 'INVALID_TOOL_OUTPUT'
    if error is not None:
        turn.error = turn.tool_status = error
        turn.reply = {
            'CATALOG_UNAVAILABLE': 'Mình chưa đọc được dữ liệu giá. Bạn thử lại sau nhé.',
            'TOOL_TIMEOUT': 'Mình tính hơi lâu và chưa có kết quả. Bạn thử lại nhé.',
            'AGENT_TIMEOUT': 'Mình tính hơi lâu và chưa có kết quả. Bạn thử lại nhé.',
        }.get(error, 'Mình chưa xác thực được yêu cầu tính chi phí. '
                     'Bạn gửi lại tên địa điểm, số người và số đêm hoặc số bữa nhé.')
        return turn, None
    turn.tool_status = result.status
    turn.reply = render_cost(result, web_available=web_available)
    state.cost = result.context
    if _offers_web_search(result, web_available):
        state.cost = result.context.model_copy(update={'pending': 'web_search'})
    references = [fact.reference for fact in result.context.places]
    if references and result.scope == 'places':
        state.recent, state.recent_places = references[-1], references
    if result.choices:
        state.fields = [PlaceDetailField.PRICE]
        state.choices = [choice.model_copy(update={'position': index})
                         for index, choice in enumerate(result.choices, 1)]
    return turn, result
