"""Build and render deterministic questions from validated business requirements."""
import json
from dataclasses import dataclass
from copy import deepcopy
from uuid import UUID

from shared.contracts import (ConstraintProposal, DestinationResult, PendingQuestion, QuestionItem,
                              QuestionKind, QuestionOption, SelectionIntent, TRIP_COLLECTION_FIELDS)


def askable_fields(request, kind, fields, *, constraint_proposal=None, parser=False):
    """Gate collection without changing destination choices or recovery proposals."""
    if kind == 'destination_choice' or constraint_proposal is not None:
        return tuple(fields)
    # With a known duration, a batch asking for the departure date already
    # collects the one calendar anchor needed to infer the end date.
    if ('trip.start_date' in fields and request.trip.start_date is None
            and request.trip.duration_days is not None and request.should_ask('trip.start_date')):
        fields = tuple(path for path in fields if path != 'trip.end_date')
    def askable(path):
        if parser or kind == 'trip_request' or path in TRIP_COLLECTION_FIELDS:
            return request.should_ask(path)
        if path in {'destination.city', 'destination.selection_mode', 'destination.selection_intent'}:
            return request.should_ask(path)
        if path in request.meta.field_decisions:
            return False
        value = request.model_dump()
        try:
            for part in path.split('.'):
                value = value[int(part)] if isinstance(value, list) else value[part]
        except (KeyError, TypeError, ValueError, IndexError):
            return False
        return value is None or value == '' or value == []
    return tuple(path for path in fields if askable(path))


@dataclass(frozen=True)
class QuestionSpec:
    kind: QuestionKind
    fields: tuple[str, ...]
    options: tuple[QuestionOption, ...] = ()
    constraint_proposal: ConstraintProposal | None = None
    wording: str | None = None
    resolves_conflict: bool = False  # Settled answers contradict each other, so they may be asked about again.

    def __post_init__(self):
        if not self.fields or any(not field.strip() for field in self.fields):
            raise ValueError('Question needs assigned fields')
        if len(set(self.fields)) != len(self.fields):
            raise ValueError('Assigned fields must be unique')
        if self.kind == 'destination_choice' and not self.options:
            raise ValueError('Choice needs canonical candidates')
        if self.kind != 'destination_choice' and self.options:
            raise ValueError('Only choice may contain candidates')
        if self.kind == 'destination_choice':
            for key in ('option_id', 'candidate_id', 'rank'):
                values = [getattr(option, key) for option in self.options]
                if any(value is None or value == '' for value in values) or len(set(values)) != len(values):
                    raise ValueError('Choice needs unique canonical IDs and ranks')
            if any(not option.reason or not option.reason.strip() for option in self.options):
                raise ValueError('Choice needs canonical reasons')
        if self.constraint_proposal and (self.kind not in {'destination_info', 'trip_request'} or
                not set(self.constraint_proposal.fields) <= set(self.fields)):
            raise ValueError('Constraint proposal does not match requested fields')
        if self.constraint_proposal and self.constraint_proposal.current_values is None:
            raise ValueError('Constraint proposal needs the unchanged current values')


def specifications(result: DestinationResult) -> list[QuestionSpec]:
    """Route one purpose at a time from structured Agent A output."""
    result.require_canonical_recovery()
    if result.selection_status == 'needs_user_choice':
        return [QuestionSpec('destination_choice', ('destination.city',), tuple(
            QuestionOption(option_id=c.candidate_id, candidate_id=c.candidate_id,
                city=c.city, province=c.province, country=c.country, rank=c.rank,
                reason=c.reason) for c in result.candidate_regions))]
    if result.selection_status == 'needs_more_info':
        return [QuestionSpec(info.purpose, tuple(info.fields))
                for info in result.information_requests]
    if result.selection_status == 'no_valid_candidate':
        recovery = result.recovery
        if recovery is None:
            return []
        return [QuestionSpec('destination_info', tuple(recovery.fields),
                             constraint_proposal=recovery.constraint_proposal)]
    return []


LABELS = {
    'destination.selection_mode': 'Bạn muốn đi đâu hay muốn mình gợi ý điểm đến?',
    'destination.selection_intent': 'Bạn đã chọn điểm đến hay cần mình gợi ý?',
    'destination.city': 'Bạn muốn đến thành phố nào?',
    'destination.province': 'Bạn muốn đến tỉnh nào?',
    'destination.country': 'Bạn muốn đến quốc gia nào?',
    'destination.preferred_areas': 'Bạn muốn ưu tiên khu vực nào?',
    'destination.candidate_cities': 'Bạn đang cân nhắc những thành phố nào?',
    'destination.must_visit': 'Bạn muốn ghé những nơi nào?',
    'destination.avoid_places': 'Bạn muốn tránh những địa điểm nào?',
    'trip.start_date': 'Bạn dự định khởi hành ngày nào?',
    'trip.end_date': 'Bạn đi đến ngày nào hoặc trong bao nhiêu ngày?',
    'trip.duration_days': 'Chuyến đi kéo dài bao nhiêu ngày?',
    'travelers.adults': 'Có bao nhiêu người lớn đi cùng, tính cả bạn?',
    'travelers.children': 'Có bao nhiêu trẻ em đi cùng (nếu không có, bạn có thể trả lời 0)?',
    'travelers.children_ages': 'Từng trẻ em trong đoàn bao nhiêu tuổi (ví dụ: 4, 7)?',
    'budget.amount': 'Bạn dự kiến chi bao nhiêu cho chuyến đi?',
    'budget.scope': 'Ngân sách này dành cho cả nhóm hay mỗi người?',
    'preferences.interests': 'Bạn thích những hoạt động nào?',
    'preferences.pace': 'Bạn muốn đi thư thả, cân bằng hay tham gia nhiều hoạt động?',
    'preferences.transport_modes': 'Bạn muốn di chuyển bằng phương tiện nào?',
    'additional_constraints': 'Bạn muốn điều chỉnh thêm yêu cầu nào cho lịch trình?',
}


CONSTRAINT_NAMES = {
    'budget.amount': 'ngân sách', 'budget.scope': 'phạm vi ngân sách',
    'trip.start_date': 'ngày đi', 'trip.end_date': 'ngày về',
    'trip.duration_days': 'số ngày', 'travelers.adults': 'số người lớn',
    'travelers.children': 'số trẻ em', 'destination.must_visit': 'nơi bắt buộc ghé',
    'destination.avoid_places': 'nơi cần tránh', 'additional_constraints': 'điều kiện bổ sung',
    'preferences.transport_modes': 'phương tiện', 'preferences.pace': 'nhịp độ',
}


def _proposal_text(proposal):
    def display(value):
        if value is None:
            return 'chưa xác định'
        if isinstance(value, str):
            return ' '.join(value.splitlines())
        if isinstance(value, list):
            return ', '.join(map(display, value)) or 'không có'
        return json.dumps(value, ensure_ascii=False)

    changes = [f'{CONSTRAINT_NAMES.get(path, path)} từ {display(proposal.current_values[path])} '
               f'thành {display(proposal.proposed_values[path])}' for path in proposal.fields]
    return 'Bạn có đồng ý đổi ' + ', '.join(changes) + '?'


COLLECTION_GROUPS = (
    (('travelers.adults', 'travelers.children'),
     'Chuyến đi có bao nhiêu người lớn (tính cả bạn) và bao nhiêu trẻ em?'),
    (('budget.amount', 'budget.scope'),
     'Bạn dự kiến ngân sách bao nhiêu, bằng đơn vị tiền nào, cho cả nhóm hay mỗi người?'),
)


def collection_groups(fields):
    """Keep related missing fields in the same numbered item."""
    groups, assigned = [], set()
    for path in fields:
        if path in assigned:
            continue
        related, wording = next(((paths, text) for paths, text in COLLECTION_GROUPS if path in paths),
                                ((path,), LABELS.get(path, f'Bạn có thể bổ sung thông tin về {path} không?')))
        members = tuple(field for field in fields if field in related)
        assigned.update(members)
        text = wording if len(members) > 1 else LABELS.get(path, wording)
        groups.append((members, text))
        if len(groups) == 3:
            break
    return groups


def prepare_question(spec: QuestionSpec) -> PendingQuestion:
    """One immutable issuance with up to three independently answerable items."""
    if spec.wording is not None:
        groups = [(spec.fields, spec.wording)]
    elif spec.kind == 'destination_choice':
        groups = [(spec.fields, 'Bạn muốn chọn điểm đến nào, nhờ mình chọn hay xem gợi ý khác?')]
    elif spec.constraint_proposal:
        groups = [(spec.fields, _proposal_text(spec.constraint_proposal))]
    elif spec.kind == 'trip_request':
        groups = collection_groups(spec.fields)
    else:
        groups = [((path,), LABELS.get(path, f'Bạn có thể bổ sung thông tin về {path} không?'))
                  for path in spec.fields[:3]]
    items = [QuestionItem(no=no, fields=list(fields), text=text)
             for no, (fields, text) in enumerate(groups, 1)]
    # A single question reads better without a number. Its item keeps no=1 for answer binding.
    wording = items[0].text if len(items) == 1 else '\n'.join(f'{i.no}. {i.text}' for i in items)
    return PendingQuestion(question=wording,
        fields=[path for i in items for path in i.fields], items=items, kind=spec.kind,
        options=deepcopy(list(spec.options)), constraint_proposal=deepcopy(spec.constraint_proposal),
        resolves_conflict=spec.resolves_conflict)


def render_question(question: PendingQuestion) -> str:
    """Deliver the stored wording, never regenerate an issued snapshot on retry."""
    options = sorted(question.options, key=lambda option: option.rank)
    choices = [f'{option_label(index)}. **{o.city}** — {o.reason or ""}'
               for index, o in enumerate(options)]
    return '\n'.join([question.question, *choices])


def option_label(index):
    return chr(ord('A') + index) if index < 26 else str(index + 1)


def attach_identity(question: PendingQuestion, *, question_id: UUID, episode_id: UUID,
                    intent_snapshot: SelectionIntent, round: int) -> PendingQuestion:
    """Only CODE calls this when issuing the already validated question."""
    if question.status != 'legacy' or question.question_id is not None:
        raise ValueError('Question already has an identity')
    return PendingQuestion.model_validate(question.model_dump() | dict(
        question_id=question_id, episode_id=episode_id, intent_snapshot=intent_snapshot,
        round=round, status='open'))
