"""Analyze the accepted itinerary of a chat without touching the trip or its workflow."""
from types import SimpleNamespace

from ai.planning.itinerary_analysis import ItineraryEvidence, analyze
from ai.planning.place_references import match_place_references, place_key
from ai.schemas.analysis_tools import AnalysisNote, AnalysisValidationError, AnalyzeItineraryArgs, AnalyzeItineraryResult
from ai.workflows.planning.planning_handoff import PlanningHandoff
from shared.contracts import Itinerary, PlanningInput

TOOL_TIMEOUT_SECONDS = 10
EVIDENCE_STEPS = ('request_parser', 'place_agent', 'planning_input_builder', 'validator')


def accepted_evidence(run):
    """The accepted itinerary of a run, also while an edit of it is still open."""
    if run is None:
        return None
    if run.edit is not None:
        saved = run.edit.accepted
        outputs = type(run).restore_outputs({key: saved['run']['outputs'][key] for key in EVIDENCE_STEPS
                                             if key in saved['run']['outputs']})
        itinerary = Itinerary.model_validate(saved['run']['final_result'])
        planning = saved['run'].get('solver_input')
        solver_input = PlanningInput.model_validate(planning) if planning else None
        itinerary_id, source = saved['state']['artifacts']['itinerary_id'], 'before_edit'
    else:
        outputs, itinerary, solver_input = run.outputs, run.final_result, run.solver_input
        itinerary_id, source = run.state.artifacts.itinerary_id, 'current'
        if run.state.status != 'completed' or itinerary is None:
            return None
    validation = outputs.get('validator')
    if (itinerary_id is None or itinerary.status != 'feasible' or validation is None or not validation.is_valid
            or validation.suggested_action != 'accept'):
        return None
    places = tuple(outputs.get('place_agent') or ())
    handoff = outputs.get('planning_input_builder')
    return ItineraryEvidence(itinerary=itinerary, itinerary_id=str(itinerary_id), source=source, places=places,
        names={place.place_id: place.name for place in places}, request=outputs.get('request_parser'),
        solver_input=solver_input, handoff=handoff if isinstance(handoff, PlanningHandoff) else None,
        validation=validation)


class AnalyzeItineraryTool:
    def __init__(self, context):
        self.context = context

    async def execute(self, args: AnalyzeItineraryArgs) -> AnalyzeItineraryResult:
        evidence = accepted_evidence(self.context.previous)
        if evidence is None and self.context.earlier_itinerary is not None:
            evidence = self.context.earlier_itinerary()
        if evidence is None:
            return AnalyzeItineraryResult(status='NO_ITINERARY', message=(
                'Cuộc trò chuyện này chưa có lịch trình hoàn chỉnh để phân tích. '
                'Khi có lịch, mình sẽ xem chi phí, di chuyển và mật độ giúp bạn nhé.'))
        for ref in self.context.place_refs:
            # Old checkpoints can lack names that the chat already read from the catalog.
            if ref.name != ref.place_id:
                evidence.names.setdefault(ref.place_id, ref.name)
        days = [day.day for day in evidence.itinerary.days]
        if args.day is not None and args.day not in days:
            return AnalyzeItineraryResult(status='NEEDS_INPUT', message=(
                f'Lịch trình hiện có {len(days)} ngày, không có ngày {args.day}. Bạn muốn xem ngày nào?'))

        place_id, unknown = None, None
        if args.reference_id is not None:
            place_id = next((ref.place_id for ref in self.context.place_refs if ref.reference_id == args.reference_id), None)
            if place_id is None:
                return AnalyzeItineraryResult(status='FAILED', error_code='INVALID_PLACE_BINDING',
                    validation_error=AnalysisValidationError(code='INVALID_PLACE_BINDING', field='reference_id',
                        valid_reference_ids=[ref.reference_id for ref in self.context.place_refs]))
        elif args.place_name is not None:
            matches = self._named(evidence, args.place_name)
            if len(matches) > 1:
                names = '\n'.join(f'{i}. {evidence.name(key)}' for i, key in enumerate(matches[:5], 1))
                return AnalyzeItineraryResult(status='NEEDS_INPUT',
                                              message=f'Bạn muốn hỏi về địa điểm nào?\n\n{names}')
            place_id, unknown = (matches[0], None) if matches else (None, args.place_name)

        focuses = [focus for focus in args.focuses if focus != 'explanation'] if unknown else args.focuses
        facts, findings, suggestions, limitations = analyze(evidence, focuses, day=args.day, place_id=place_id)
        if unknown:
            limitations.insert(0, AnalysisNote(code='PLACE_NOT_RECORDED', topic='planning', message=(
                f'“{unknown}” không có trong lịch và cũng không có trong dữ liệu đã lưu khi lập lịch, '
                'nên không có căn cứ để giải thích.')))
        return AnalyzeItineraryResult(status='COMPLETED', itinerary_id=evidence.itinerary_id, source=evidence.source,
            answer_focus=args.answer_focus, facts=facts, findings=findings, suggestions=suggestions,
            limitations=limitations)

    @staticmethod
    def _named(evidence, name):
        pool = evidence.places or [SimpleNamespace(place_id=key, name=value) for key, value in evidence.names.items()]
        matches = match_place_references([name], pool)[name]
        if not matches:
            key = place_key(name)
            matches = sorted({place.place_id for place in pool if key and key in place_key(place.name)})
        scheduled = {a.place_id for day in evidence.itinerary.days for a in day.activities}
        return [key for key in matches if key in scheduled] or matches
