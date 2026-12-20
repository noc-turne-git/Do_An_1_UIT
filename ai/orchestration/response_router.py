"""Map verified outcomes to exactly one response path."""
from ai.agents.contracts import AgentStatus
from ai.orchestration.clarification_questions import render_question
from ai.orchestration.composer import compose
from ai.orchestration.destination_response import render_confirmation
from ai.orchestration.turns import TurnResult
from ai.logging import log_execution, trace_span

DESTINATION_NEXT_STEP = ('Bạn muốn mình lên lịch trình, tìm hiểu thêm về điểm đến, '
                         'điều chỉnh lựa chọn hay giúp việc khác?')


def _route(branch, reason, **data):
    log_execution(step='response_router', event_type='response.route', phase='selected',
                  result={'branch': branch, 'reason_code': reason, **data})


def _error_message(code):
    if code == 'PAST_DATE':
        return 'Ngày bạn nhập đã qua rồi. Nếu chưa chốt ngày mới, bạn có thể cho mình biết khoảng thời gian dự kiến.'
    if code == 'INVALID_DATE':
        return 'Ngày bạn nhập có vẻ chưa hợp lệ. Bạn có thể gửi ngày theo dạng ngày/tháng/năm hoặc cho mình biết khoảng thời gian dự kiến.'
    if code == 'NOT_IMPLEMENTED':
        return 'Tính năng này chưa được triển khai. Mình chưa thực hiện thao tác này.'
    if code == 'INVALID_ANSWER':
        return 'Mình chưa xác định được thay đổi bạn muốn. Bạn có thể ghi rõ lại thông tin.'
    if code in {'TOOL_TIMEOUT', 'AGENT_TIMEOUT', 'LLM_TIMEOUT'}:
        return 'Yêu cầu đã hết thời gian xử lý. Bạn vui lòng thử lại.'
    return 'Mình chưa thể xử lý tin nhắn này. Bạn vui lòng thử lại.'


def _planning_notice(run, result):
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
    if run and run.errors and '[missing_required_fields]' in run.errors[-1].message:
        request = run.outputs.get('request_parser')
        if request and request.calendar_deferred:
            return _timing_acknowledgement(request) + (
                ' Khi nào chốt được ngày đi, bạn có thể nhắn mình để tiếp tục xếp lịch.')
        return 'Chưa thể lập lịch vì thiếu dữ liệu bắt buộc. Mình đã giữ các lựa chọn của bạn.'
    if run and any(e.message.startswith('[place_reference_conflict]') for e in run.errors):
        return 'Có địa điểm vừa được yêu cầu ghé vừa nằm trong danh sách cần tránh.'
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


async def route_response(settings, context, agent, tool, *, composer_llm=None):
    turn = tool.turn or TurnResult(context.request, run=context.previous, planning=False)
    result = tool.result
    terminal = agent.terminal_tool_result
    if turn.error in {'PAST_DATE', 'INVALID_DATE'}:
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
        if result.status == 'NEEDS_INPUT':
            _route('question_builder', 'pending_question', composer_skipped=True)
            question = turn.run.pending_questions[0]
            prefix = turn.run.destination_confirmation if not turn.error and turn.run is not context.previous else None
            if tool.needs_item_number:
                prefix = 'Bạn ghi kèm số câu để mình biết thông tin nào còn bỏ ngỏ, ví dụ “1. chưa biết”.'
            elif result.validation_error:
                prefix = 'Mình chưa xử lý được lựa chọn này. Bạn có thể trả lời lại câu hỏi bên dưới.'
            with trace_span('question_builder.render'):
                turn.reply = ((prefix + '\n\n') if prefix else '') + render_question(question)
                if (not turn.error and turn.request.calendar_deferred
                        and (not context.request.calendar_deferred
                             or turn.request.trip.timing_note != context.request.trip.timing_note)):
                    turn.reply = _timing_acknowledgement(turn.request) + '\n\n' + turn.reply
            log_execution(step='question_builder', event_type='question.rendered', phase='completed',
                result={'question_id': question.question_id, 'episode_id': question.episode_id,
                        'items': question.items, 'text': turn.reply, 'composer_called': False})
            return turn
        if turn.error:
            _route('notice', turn.error)
            turn.reply = _error_message(turn.error)
            return turn
        if result.status == 'DESTINATION_RESOLVED':
            _route('question_builder', 'destination_next_step', composer_skipped=True)
            confirmation = render_confirmation(turn.request, turn.run.resolved_destination,
                                               itinerary_requested=False)
            turn.reply = confirmation + '\n\n' + DESTINATION_NEXT_STEP
            return turn
        if result.status != 'COMPLETED':
            _route('notice', result.status)
            turn.reply = _planning_notice(turn.run, result)
            turn.error = result.error_code
            return turn
        # A successful write remains authoritative if a later model step fails.
        purpose = 'compose_results'
    elif (decision and decision.kind == 'destination_next_step' and context.previous
          and context.previous.resolved_destination and not context.previous.itinerary_requested):
        _route('question_builder', 'destination_next_step', composer_skipped=True)
        turn.reply = DESTINATION_NEXT_STEP
        return turn
    elif decision and decision.kind in {'conversation', 'information'}:
        purpose = decision.kind
    else:
        _route('notice', agent.error.code if agent.error else 'NO_VERIFIED_TOOL_RESULT')
        turn.error = agent.error.code if agent.error else 'NO_VERIFIED_TOOL_RESULT'
        turn.reply = _error_message(turn.error)
        return turn

    _route('llm_composer', purpose)
    turn.reply = await compose(settings, context, purpose=purpose, result=result,
                               focus=decision.focus if decision else '', llm=composer_llm)
    if not turn.reply:
        if result:
            turn.reply = 'Lịch trình đã được kiểm tra và chấp nhận.'
        else:
            turn.error = 'COMPOSER_FAILED'
            turn.reply = _error_message(turn.error)
    return turn
