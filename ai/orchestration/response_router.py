"""Map verified outcomes to exactly one response path."""
import json
import re
from pydantic import TypeAdapter, ValidationError
from ai.agents.contracts import AgentStatus
from ai.workflows.clarification.clarification_questions import LABELS, render_question
from ai.workflows.planning.budget_interactions import CHILD_AGES_FIELD, CHILD_AGES_PENDING_REPLY
from ai.orchestration.composer import compose
from ai.orchestration.weather_response import render_weather
from ai.workflows.destination.response import render_confirmation
from ai.schemas.place_contracts import PlaceBatchResult
from ai.schemas.travel_preferences import ManagementResult, TOOL_NAME as PREFERENCES
from ai.schemas.favorite_places import (
    FavoriteFailure, FavoriteList, FavoriteNeedsInput, FavoritePending, FavoriteResult,
    FavoriteUnchanged, ListFavorites, TOOL_NAME as FAVORITES,
)
from ai.orchestration.cost_response import cost_turn, web_source_list
from ai.schemas.analysis_tools import AnalyzeItineraryResult, TOOL_NAME as ANALYSIS
from ai.schemas.cost_tools import TOOL_NAME as COST
from ai.orchestration.place_response import memory_catalog_evidence, place_turn
from ai.orchestration.search_response import search_turn
from ai.schemas.search_tools import TOOL_NAME as SEARCH
from ai.tools.places.get_place_details import TOOL_NAME
from ai.tools.routing.estimate_route import TOOL_NAME as ROUTE_TOOL
from ai.schemas.route_tools import EstimateRouteResult
from ai.workflows.turns import TurnResult
from ai.logging import log_execution, trace_span

DESTINATION_NEXT_STEP = ('Bạn muốn mình lên lịch trình, tìm hiểu thêm về điểm đến, '
                         'điều chỉnh lựa chọn hay giúp việc khác?')


EDIT_KEPT_NOTICE = 'Mình chưa áp dụng thay đổi. Lịch trình và yêu cầu trước đó vẫn được giữ nguyên.'


def _route(branch, reason, **data):
    log_execution(step='response_router', event_type='response.route', phase='selected',
                  result={'branch': branch, 'reason_code': reason, **data})


def _error_message(code):
    if code == 'DESTINATION_ADVICE_FAILED':
        return 'Mình chưa hoàn tất phần tư vấn điểm đến. Thông tin và lựa chọn đã lưu vẫn được giữ nguyên. Bạn thử lại nhé.'
    if code == 'PAST_DATE':
        return 'Ngày bạn nhập đã qua rồi. Nếu chưa chốt ngày mới, bạn có thể cho mình biết khoảng thời gian dự kiến.'
    if code == 'INVALID_DATE':
        return 'Ngày bạn nhập có vẻ chưa hợp lệ. Bạn có thể gửi ngày theo dạng ngày/tháng/năm hoặc cho mình biết khoảng thời gian dự kiến.'
    if code == 'place_embedding_not_configured':
        return ('Chưa thể tìm địa điểm vì dịch vụ tìm kiếm chưa được cấu hình. '
                'Quản trị viên cần bổ sung PLACE_EMBEDDING_API_KEY và PLACE_EMBEDDING_BASE_URL. '
                'Yêu cầu chuyến đi đã được lưu.')
    if code in {'place_embedding_unavailable', 'places_db_unavailable'}:
        return 'Dịch vụ tìm kiếm địa điểm đang không khả dụng. Yêu cầu đã được lưu, bạn vui lòng thử lại sau.'
    if code == 'no_valid_candidate':
        return 'Mình chưa tìm thấy điểm đến phù hợp trong danh mục. Bạn muốn điều chỉnh yêu cầu nào?'
    if code == 'NOT_IMPLEMENTED':
        return 'Tính năng này chưa được triển khai. Mình chưa thực hiện thao tác này.'
    if code == 'INVALID_ANSWER':
        return 'Mình chưa xác định được thay đổi bạn muốn. Bạn có thể ghi rõ lại thông tin.'
    if code in {'TOOL_TIMEOUT', 'AGENT_TIMEOUT', 'LLM_TIMEOUT'}:
        return 'Yêu cầu đã hết thời gian xử lý. Bạn vui lòng thử lại.'
    return 'Mình chưa thể xử lý tin nhắn này. Bạn vui lòng thử lại.'


def _budget_category_notice(result):
    try:
        detail = json.loads(result.validation_error or 'null')
    except (TypeError, ValueError):
        detail = None
    if isinstance(detail, dict) and detail.get('code') == 'invalid_budget_categories':
        return ('Chưa thể ghi nhận phạm vi ngân sách vì hệ thống chưa nhận diện được nhóm chi phí. '
                'Các nhóm được hỗ trợ gồm ăn uống, lưu trú, vé tham quan và di chuyển. '
                'Thông tin chuyến đi đã lưu được giữ nguyên.')
    return None


def _transport_cost_notice(result):
    """Plans never price transport, so say so whichever way the composer words the result."""
    categories = result.facts.get('budget_categories')
    if categories is None or 'local_transport' in categories.split(', '):
        return None
    return 'Lưu ý: Chi phí trong lịch trình chưa bao gồm tiền di chuyển.'


def _planning_notice(run, result):
    budget_notice = _budget_category_notice(result)
    if budget_notice:
        return budget_notice
    latest = run.errors[-1] if run and run.errors else None
    # WorkflowError preserves a code envelope for compatibility with stored runs.
    # Show only known notices, never provider payloads or exception text.
    reason = latest.message.partition(']')[0].removeprefix('[') if latest else None
    if reason in {'place_embedding_not_configured', 'place_embedding_unavailable', 'places_db_unavailable'}:
        return _error_message(reason)
    if reason == 'missing_required_fields':
        request = getattr(run, 'outputs', {}).get('request_parser')
        if request and request.calendar_deferred:
            return _timing_acknowledgement(request) + (
                ' Khi nào chốt được ngày đi, bạn có thể nhắn mình để tiếp tục xếp lịch.')
        prefix = '[missing_required_fields] No authorized value/default for: '
        paths = latest.message.removeprefix(prefix).split(', ') if latest.message.startswith(prefix) else []
        questions = [LABELS[path] for path in paths if path in LABELS]
        if questions:
            return ('Chưa thể lập lịch vì còn thiếu thông tin và chưa có giá trị mặc định phù hợp. '
                    'Bạn có thể bổ sung để tiếp tục.\n\n' + '\n'.join(questions))
        return 'Chưa thể lập lịch vì thiếu dữ liệu bắt buộc. Bạn có thể bổ sung thông tin để tiếp tục.'
    if result.status == 'HANDOFF_READY':
        return 'Đã chuẩn bị danh sách địa điểm và chi phí. Cần dữ liệu di chuyển để xếp lịch.'
    if result.status == 'BLOCKED':
        if result.error_code == 'NO_PLANNING_RESULT':
            return 'Chưa có kết quả lập lịch trong cuộc trò chuyện này.'
        if result.conflicts:
            return 'Chưa thể xếp lịch vì có xung đột giữa địa điểm, yêu cầu hoặc ngân sách.'
        if 'per_person_budget_unavailable' in result.blockers:
            return 'Chưa đủ dữ liệu để tính ngân sách theo người bằng VND.'
        return 'Chưa đủ dữ liệu về địa điểm, thời gian hoặc giá để xếp lịch.'
    if result.status == 'CHECKPOINT':
        return 'Đã lưu tiến độ lập lịch.'
    if reason == 'place_reference_conflict':
        return 'Có địa điểm vừa được yêu cầu ghé vừa nằm trong danh sách cần tránh.'
    if result.status == 'FAILED' and run and run.planning_outcome == 'error' and run.explanation:
        return run.explanation
    if result.status == 'AWAITING_RELAXATION':
        if run.explanation:
            return run.explanation
        destination = run.outputs.get('destination_agent')
        if destination and destination.selection_status == 'no_valid_candidate':
            return destination.selection_reason
        return 'Chưa tìm được lịch phù hợp. Mình sẽ giữ các ràng buộc cho đến khi bạn điều chỉnh.'
    return 'Không thể hoàn tất lập lịch. Bạn có thể gửi một điểm đến mới để bắt đầu lại.'


def _timing_acknowledgement(request):
    if request.trip.timing_note:
        return f'Mình đã ghi nhận thời gian dự kiến là “{request.trip.timing_note}”.'
    return 'Mình đã ghi nhận là bạn chưa chốt ngày đi.'


def _favorite_text(value):
    return re.sub(r'([\\`*_{}\[\]<>#+.!|~()-])', r'\\\1', ' '.join(value.splitlines()))


def favorite_turn(context, result):
    turn = TurnResult(context.request, run=context.previous, consultation=context.consultation,
                      planning=False, favorite_turn=True)
    if result.error:
        turn.error = turn.tool_status = result.error.code
        turn.reply = _error_message(turn.error)
        return turn
    outcome = TypeAdapter(FavoriteResult).validate_python(result.output)
    turn.tool_status = outcome.status
    if isinstance(outcome, FavoriteList):
        lines = [f'- {_favorite_text(item.name)}' + (f' — {_favorite_text(item.note)}' if item.note else '')
                 for item in outcome.items]
        if lines:
            turn.reply = '\n'.join(lines)
        elif outcome.filter.q or outcome.filter.area_id or outcome.filter.category:
            turn.reply = ('Mình chưa tìm thấy địa điểm đã lưu nào phù hợp với yêu cầu của bạn. '
                          'Bạn có thể thử đổi tiêu chí tìm hoặc xem tất cả địa điểm đã lưu nhé.')
        else:
            turn.reply = ('Hiện không có địa điểm đã lưu nào để hiển thị. '
                          'Bạn có thể lưu lại những nơi bạn thích để xem sau nhé.')
        if outcome.next_offset is not None:
            turn.favorite_page = ListFavorites(action='list', offset=outcome.next_offset,
                                               filter=outcome.filter, limit=outcome.limit)
            turn.reply += '\n\nBạn có thể yêu cầu xem tiếp.'
    elif isinstance(outcome, FavoritePending):
        turn.favorite_proposal = outcome.proposal
        turn.favorite_card = outcome.proposal.card
        turn.reply = 'Bạn kiểm tra thay đổi trước khi xác nhận nhé.'
    elif isinstance(outcome, FavoriteNeedsInput):
        turn.favorite_choices = tuple(outcome.choices)
        turn.favorite_choices_saved_only = outcome.saved_only
        turn.reply = ('Bạn chọn địa điểm và nhắc lại thao tác muốn thực hiện nhé.\n\n' + '\n'.join(
            f'{i}. {_favorite_text(item.name)}' + (f' ({_favorite_text(item.area_id)})' if item.area_id else '')
            for i, item in enumerate(outcome.choices, 1))) if outcome.choices else 'Bạn cho mình tên và khu vực của địa điểm nhé.'
    elif isinstance(outcome, FavoriteUnchanged):
        name = _favorite_text(outcome.place_name)
        turn.reply = (f'{name} đã có trong danh sách yêu thích.' if outcome.outcome == 'already_saved'
                      else f'Ghi chú của {name} đã có nội dung này.')
    elif isinstance(outcome, FavoriteFailure):
        turn.error = outcome.error_code
        turn.reply = {
            'MEMORY_DISABLED': 'Bộ nhớ dài hạn đang tắt. Bạn vẫn có thể quản lý địa điểm trong Saved Places.',
            'FAVORITE_NOT_FOUND': 'Mình chưa tìm thấy địa điểm phù hợp trong phạm vi thao tác này.',
        }.get(turn.error, _error_message(turn.error))
    return turn


def preference_turn(request, previous, consultation, outcome):
    turn = TurnResult(request, run=previous, consultation=consultation, planning=False,
                      travel_preferences_turn=True, error=outcome.error_code, tool_status=outcome.status,
                      travel_preferences_card=outcome.card)
    if outcome.status == 'LISTED' and outcome.card and outcome.card.group == 'nextTrip':
        turn.reply = 'Đây là mục chuyến đi dự kiến của bạn.'
        return turn
    turn.reply = {
        'LISTED': 'Đây là sở thích du lịch của bạn.',
        'NEEDS_CONFIRMATION': 'Bạn kiểm tra thay đổi trước khi xác nhận nhé.',
        'UNCHANGED': 'Sở thích này đã được lưu.',
    }.get(outcome.status, {
        'MEMORY_DISABLED': 'Bộ nhớ dài hạn đang tắt hoặc chưa khả dụng cho tài khoản này.',
        'LEGACY_REVIEW_REQUIRED': (
            'Mình chưa lưu được thay đổi này vì có một nhóm sở thích cũ cần bạn xem lại. '
            'Bạn vào Account → Personalization, chọn những mục muốn giữ rồi xác nhận nhé.'
        ),
        'PREFERENCE_CONFLICT': 'Thay đổi này không còn áp dụng được. Bạn có thể nhắn “Xem sở thích của tôi” để mở danh sách mới.',
        'PREFERENCE_NOT_FOUND': 'Mình chưa tìm thấy sở thích đó. Bạn có thể xem danh sách và chọn mục cần sửa.',
    }.get(outcome.error_code, 'Mình chưa thể thực hiện thao tác với sở thích du lịch.'))
    return turn


async def analysis_turn(settings, context, terminal, *, failure=None, composer_llm=None, render_only=False):
    """Itinerary questions are read-only, so the request and workflow pass through unchanged."""
    turn = TurnResult(context.request, run=context.previous, consultation=context.consultation, planning=False)
    error = failure or (terminal.error.code if terminal.error else None)
    if error is None:
        try:
            result = AnalyzeItineraryResult.model_validate(terminal.output)
            error = result.error_code
        except ValidationError:
            error = 'INVALID_TOOL_OUTPUT'
    if error is not None:
        turn.error = turn.tool_status = error
        turn.reply = ('Mình chưa xác định được địa điểm bạn hỏi trong lịch trình. Bạn ghi rõ tên địa điểm giúp mình nhé.'
                      if error == 'INVALID_PLACE_BINDING' else _error_message(error))
    else:
        turn.tool_status, turn.reply = result.status, result.message
    completed = error is None and result.status == 'COMPLETED'
    _route('analyze_itinerary', turn.tool_status, composer_skipped=not completed)
    if completed and not render_only:
        turn.reply = await compose(settings, context, purpose='itinerary_analysis', result=result,
                                   response_instruction=result.answer_focus, llm=composer_llm)
        if not turn.reply:
            turn.error = 'COMPOSER_FAILED'
            turn.reply = 'Mình đã phân tích lịch trình nhưng chưa thể viết câu trả lời. Bạn thử lại nhé.'
    return turn


async def route_response(settings, context, agent, tool, *, composer_llm=None, place_rejection=None,
                         favorite_rejection=None, preference_rejection=None, travel_result=None, cost_rejection=None,
                         search_rejection=None, analysis_rejection=None, render_only=False):
    if not render_only and agent.status == AgentStatus.SUCCESS and agent.tool_results:
        from ai.orchestration.tool_policy import ChatToolPolicy
        policy = ChatToolPolicy()
        valid_results = [result for result in agent.tool_results if not policy.validation_rejected(result)]
        if ((len(valid_results) > 1
             or getattr(agent.output, 'tool_plan', None) is not None)
                and not (agent.terminal_tool_result and policy.validation_rejected(agent.terminal_tool_result))
                and all(result.tool_name in ChatToolPolicy.read_tools for result in agent.tool_results)):
            from ai.orchestration.tool_response import route_tool_results
            return await route_tool_results(settings, context, agent, tool, composer_llm=composer_llm)
    terminal = agent.terminal_tool_result
    if (render_only and terminal and terminal.tool_name == 'get_travel_information'
            and travel_result is not None and travel_result.status == 'COMPLETED'):
        turn = TurnResult(context.request, run=context.previous, consultation=context.consultation,
                          planning=False, tool_status='COMPLETED')
        if len(travel_result.facts.get('daily', [])) == 1:
            turn.reply = render_weather(travel_result)
        return turn
    if (terminal and terminal.tool_name == PREFERENCES) or (terminal is None and preference_rejection is not None):
        result = terminal or preference_rejection
        outcome = (ManagementResult(status='FAILED', error_code=result.error.code) if result.error
                   else ManagementResult.model_validate(result.output))
        return preference_turn(context.request, context.previous, context.consultation, outcome)
    if (terminal and terminal.tool_name == 'get_travel_information' and travel_result is not None
            and travel_result.status == 'COMPLETED' and travel_result.response_mode == 'brief_weather'):
        turn = TurnResult(context.request, run=context.previous, consultation=context.consultation,
                          planning=False, tool_status='COMPLETED')
        turn.reply = render_weather(travel_result)
        _route('weather_template', 'brief_weather', composer_skipped=True)
        return turn
    if travel_result is not None and travel_result.status != 'COMPLETED':
        turn = TurnResult(context.request, run=context.previous, planning=False,
                          consultation=context.consultation,
                          tool_status=travel_result.status, error=travel_result.error_code)
        turn.reply = travel_result.message
        _route('travel_information_notice', travel_result.error_code, composer_skipped=True)
        return turn
    if terminal and terminal.tool_name == ROUTE_TOOL:
        turn = TurnResult(context.request, run=context.previous, consultation=context.consultation,
                          planning=False, tool_status='FAILED')
        if terminal.error:
            turn.error = turn.tool_status = terminal.error.code
            turn.reply = _error_message(turn.error)
            _route('estimate_route', turn.error)
            return turn
        try:
            route = EstimateRouteResult.model_validate(terminal.output)
        except Exception:
            route = EstimateRouteResult(status='FAILED', error_code='INVALID_TOOL_OUTPUT')
        turn.route_result = route if route.status == 'COMPLETED' else None
        turn.tool_status = route.status
        turn.error = route.error_code if route.status in {'FAILED', 'NOT_FOUND'} else None
        if route.status == 'COMPLETED':
            labels = {'car': 'Ô tô', 'motorbike': 'Xe máy', 'bicycle': 'Xe đạp', 'walking': 'Đi bộ'}
            turn.reply = '\n'.join(
                f"{labels.get(option.mode, option.mode)}: khoảng {option.duration_minutes} phút, "
                f"{option.distance_m / 1000:.2f} km."
                + (' Có chặng được ước tính theo vị trí hai điểm, chưa xác minh theo đường bộ.'
                   if option.estimated else '')
                for option in route.options)
            if any(leg.method == 'OSRM' and leg.geometry is None
                   for option in route.options for leg in option.legs):
                turn.reply += '\nKhoảng cách và thời gian lấy theo đường bộ; chưa tải được đường đi trên bản đồ.'
            turn.reply += '\nThời gian tham khảo, không bao gồm tình hình giao thông trực tiếp.'
        elif route.status == 'NEEDS_CHOICE' and route.choices:
            choices = '\n'.join(f"{index}. {choice.get('name', 'Địa điểm')}"
                + (f" ({choice.get('area_id')})" if choice.get('area_id') else '')
                for index, choice in enumerate(route.choices, 1))
            turn.reply = f"{route.message or 'Bạn chọn đúng địa điểm giúp mình nhé.'}\n{choices}"
        else:
            turn.reply = route.message or 'Mình cần thêm thông tin địa điểm để ước tính tuyến.'
        _route('estimate_route', route.status, structured_route=route.status == 'COMPLETED')
        return turn
    if (terminal and terminal.tool_name == COST) or (terminal is None and cost_rejection is not None):
        turn, result = cost_turn(context, terminal or cost_rejection, web_available=settings.tavily_api_key is not None,
                                 failure=agent.error.code if agent.error else None)
        from_web = result is not None and bool(result.web_prices)
        _route('estimate_place_cost', turn.error or turn.tool_status, composer_skipped=not from_web)
        if from_web:
            answer = await compose(settings, context, purpose='web_price', result=result,
                                   response_instruction=result.answer_focus or '', llm=composer_llm)
            if answer is None:
                turn.error, answer = 'COMPOSER_FAILED', web_source_list(result)
            turn.reply += '\n\n---\n\n' + answer
        return turn
    if (terminal and terminal.tool_name == SEARCH) or (terminal is None and search_rejection is not None):
        turn = search_turn(context, terminal or search_rejection, failure=agent.error.code if agent.error else None)
        _route('search_places', turn.error or turn.tool_status, composer_skipped=True)
        return turn
    if (terminal and terminal.tool_name == ANALYSIS) or (terminal is None and analysis_rejection is not None):
        return await analysis_turn(settings, context, terminal or analysis_rejection, composer_llm=composer_llm,
                                   failure=agent.error.code if agent.error else None, render_only=render_only)
    if (terminal and terminal.tool_name == FAVORITES) or (terminal is None and favorite_rejection is not None):
        turn = favorite_turn(context, terminal or favorite_rejection)
        _route('favorite_places', turn.error or turn.tool_status, composer_skipped=True)
        return turn
    if (terminal and terminal.tool_name == TOOL_NAME) or (terminal is None and place_rejection is not None):
        turn, details = place_turn(context, terminal or place_rejection, failure=agent.error.code if agent.error else None)
        if context.memory is not None:
            turn.memory_catalog_evidence = memory_catalog_evidence(details, turn.place_lookup)
        answer_requested = (any(item.result.status == 'FOUND' for item in details.items)
                            if isinstance(details, PlaceBatchResult)
                            else details is not None and details.answer_focus is not None)
        _route('catalog_place_details', turn.error or turn.tool_status, composer_skipped=not answer_requested)
        if answer_requested and not render_only:
            answer = await compose(settings, context, purpose='place_answer', place_details=details, llm=composer_llm)
            if answer is None:
                turn.error = 'COMPOSER_FAILED'
                answer = 'Mình đã lấy được thông tin địa điểm ở trên, nhưng chưa thể trả lời câu hỏi cụ thể. Bạn thử lại nhé.'
            turn.reply += '\n\n---\n\n' + answer
        return turn
    turn = tool.turn or TurnResult(context.request, run=context.previous,
                                  consultation=context.consultation, planning=False)
    result = tool.result
    if turn.error in {'PAST_DATE', 'INVALID_DATE', 'DESTINATION_ADVICE_FAILED'}:
        _route('notice', turn.error)
        turn.tool_status = turn.error
        turn.reply = _error_message(turn.error)
        return turn
    if terminal and terminal.error:
        _route('notice', terminal.error.code)
        turn.error = terminal.error.code
        turn.tool_status = turn.error
        turn.reply = _error_message(turn.error)
        return turn
    decision = agent.output if agent.status == AgentStatus.SUCCESS else None
    if result:
        turn.tool_status = result.status
        turn.handoff_id = result.handoff_id
        budget_notice = _budget_category_notice(result)
        if budget_notice:
            _route('notice', 'invalid_budget_categories')
            turn.reply = budget_notice
            return turn
        if result.status in {'PREFERENCE_SUGGESTIONS', 'NEXT_TRIP_OFFER'}:
            return turn
        if result.status == 'NEEDS_INPUT':
            _route('question_builder', 'pending_question', composer_skipped=True)
            question = turn.consultation.question if turn.consultation else turn.run.pending_questions[0]
            if turn.destination_showcase is not None:
                from ai.workflows.destination.showcase import render_showcase
                turn.reply = render_showcase(turn.destination_showcase)
                _route('destination_showcase', 'sourced_destination_advice', composer_skipped=True)
                return turn
            prefix = (turn.run.destination_confirmation
                      if turn.run and not turn.error and turn.run is not context.previous else None)
            if tool.needs_item_number:
                prefix = 'Bạn ghi kèm số câu để mình biết thông tin nào còn bỏ ngỏ, ví dụ “1. chưa biết”.'
            elif result.validation_error:
                prefix = ('Mình chưa xử lý được lựa chọn này. Bạn có thể trả lời lại câu hỏi bên dưới.'
                          if question.kind == 'destination_choice'
                          else 'Mình chưa xử lý được câu trả lời này. Bạn có thể thử lại theo các mục bên dưới.')
            with trace_span('question_builder.render'):
                already_asked_for_ages = question.kind == 'planning_interaction' and CHILD_AGES_FIELD in question.fields and context.previous and any(
                    pending.question_id == question.question_id for pending in context.previous.pending_questions
                )
                wording = CHILD_AGES_PENDING_REPLY if already_asked_for_ages else render_question(question)
                turn.reply = ((prefix + '\n\n') if prefix else '') + wording
                if (not turn.error and turn.request.calendar_deferred
                        and (not context.request.calendar_deferred
                             or turn.request.trip.timing_note != context.request.trip.timing_note)):
                    turn.reply = _timing_acknowledgement(turn.request) + '\n\n' + turn.reply
            log_execution(step='question_builder', event_type='question.rendered', phase='completed',
                result={'question_id': question.question_id, 'episode_id': question.episode_id,
                        'items': question.items, 'text': turn.reply, 'composer_called': False})
            return turn
        if turn.edit_failure is not None:
            _route('notice', turn.edit_failure.code, composer_skipped=True)
            turn.reply = f'{turn.edit_failure.explanation}\n\n{EDIT_KEPT_NOTICE}'
            return turn
        if turn.error:
            _route('notice', turn.error)
            turn.reply = (_planning_notice(turn.run, result) if turn.run and result.status == 'FAILED'
                          else _error_message(turn.error))
            return turn
        if result.status == 'DESTINATION_RESOLVED':
            _route('question_builder', 'destination_next_step', composer_skipped=True)
            resolved = turn.consultation.resolved if turn.consultation else turn.run.resolved_destination
            confirmation = render_confirmation(turn.request, resolved,
                                               itinerary_requested=False)
            turn.reply = confirmation + '\n\n' + DESTINATION_NEXT_STEP
            return turn
        if result.status != 'COMPLETED':
            _route('notice', result.error_code or result.facts.get('planning_failure_code') or result.status)
            turn.reply = _planning_notice(turn.run, result)
            if turn.request.meta.field_sources.get('budget.amount') == 'default' and 'budget' in result.facts:
                turn.reply = f"Mình đang dùng ngân sách {result.facts['budget']}.\n\n" + turn.reply
            turn.error = result.error_code
            return turn
        # A successful write remains authoritative if a later model step fails.
        purpose = 'compose_results'
    elif (decision and decision.kind == 'destination_next_step' and (
          (context.consultation and context.consultation.resolved) or
          (context.previous and context.previous.resolved_destination and not context.previous.itinerary_requested))):
        _route('question_builder', 'destination_next_step', composer_skipped=True)
        turn.reply = DESTINATION_NEXT_STEP
        return turn
    elif travel_result is not None and decision and decision.kind == 'compose_results':
        purpose = 'travel_information'
        result = travel_result
        turn.tool_status = result.status
    elif decision and decision.kind in {'conversation', 'information'}:
        _route('orchestrator_reply', 'conversation', composer_skipped=True)
        turn.reply = decision.reply
        return turn
    else:
        _route('notice', agent.error.code if agent.error else 'NO_VERIFIED_TOOL_RESULT')
        turn.error = agent.error.code if agent.error else 'NO_VERIFIED_TOOL_RESULT'
        turn.reply = _error_message(turn.error)
        return turn

    _route('llm_composer', purpose)
    turn.reply = await compose(settings, context, purpose=purpose, result=result,
                               response_instruction=decision.response_instruction if decision else '', llm=composer_llm,
                               itinerary=turn.run.final_result if turn.itinerary_card else None)
    if not turn.reply:
        if result and purpose == 'compose_results':
            turn.reply = 'Lịch trình đã được kiểm tra và chấp nhận.'
        else:
            turn.error = 'COMPOSER_FAILED'
            turn.reply = _error_message(turn.error)
    if purpose == 'compose_results' and (notice := _transport_cost_notice(result)):
        turn.reply += '\n\n' + notice
    return turn
