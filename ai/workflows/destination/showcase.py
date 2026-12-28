"""Collect bounded facts, validate Agent A, then attach a presentation to a new offer."""
import asyncio
from datetime import datetime, timedelta, timezone

from ai.agents.destination.showcase import advise
from ai.logging import trace_span, log_execution
from ai.schemas.destination_showcase import DestinationShowcase
from ai.workflows.destination.event_sources import event_sources


def event_window(request, today, args=None):
    start = getattr(args, 'event_window_start', None)
    end = getattr(args, 'event_window_end', None)
    if start is not None and end is not None:
        return start, end, 'requested'
    trip = request.trip
    if trip.start_date:
        end = trip.end_date or trip.start_date + timedelta(days=(trip.duration_days or 1) - 1)
        return trip.start_date, end, 'trip'
    return today, today + timedelta(days=29), 'reference'


def validate_advice(output, options, places, sources, start, end, today):
    """Only schema, issued IDs, field consistency and explicit limits are checked."""
    expected = [o.option_id for o in options]
    if [d.area_id for d in output.destinations] != expected:
        raise ValueError('Return the issued area_ids once each, in their original order')
    by_place = {p.place_id: p for p in places}
    by_source = {s.source_id: s for s in sources}
    for destination in output.destinations:
        ids = [p.place_id for p in destination.highlights]
        if len(ids) != len(set(ids)) or any(
                key not in by_place or by_place[key].area_id != destination.area_id for key in ids):
            raise ValueError(f'Invalid or duplicate place_id for {destination.area_id}')
        if not ids and any(p.area_id == destination.area_id for p in places):
            raise ValueError('Include at least one supplied place when available')
        event_keys = []
        for event in destination.events:
            source = by_source.get(event.source_id)
            if source is None or source.area_id != destination.area_id:
                raise ValueError('Event source_id must belong to the same area')
            if event.evidence not in source.excerpt:
                raise ValueError('Event evidence must be an exact excerpt of its source')
            if event.end_date < today or event.start_date > end or event.end_date < start:
                raise ValueError('Event dates must overlap the event window and not be expired')
            if event.image_index is not None and event.image_index >= len(source.images):
                raise ValueError('Event image_index must reference that source')
            event_keys.append((event.source_id, event.name, event.start_date))
        if len(event_keys) != len(set(event_keys)):
            raise ValueError('Duplicate events')
    for row in output.comparison:
        ids = [v.area_id for v in row.values]
        if len(ids) != len(set(ids)) or set(ids) != set(expected):
            raise ValueError('Each comparison must include each issued area_id exactly once')


class DestinationShowcaseService:
    def __init__(self, settings, context, reader, *, llm=None, events=event_sources):
        self.settings, self.context, self.reader = settings, context, reader
        self.llm, self.events = llm, events

    async def enrich(self, turn, args=None):
        if turn.error:
            return
        question = (turn.consultation.question if turn.consultation else
                    next((q for q in turn.run.pending_questions if q.kind == 'destination_choice'), None)
                    if turn.run else None)
        if not question or question.kind != 'destination_choice' or question.question_id == getattr(self.context.question, 'question_id', None):
            return
        options = sorted(question.options, key=lambda o: o.rank)
        start, end, kind = event_window(turn.request, self.context.current_date, args)
        async def events(option):
            if end < self.context.current_date:
                return [], [f'{option.city}: khoảng ngày đã qua, chưa có sự kiện sắp diễn ra trong khoảng này.']
            return await self.events(self.settings, option.option_id, option.city, start, end,
                                     timing_note=turn.request.trip.timing_note)

        with trace_span('destination.facts'):
            results = await asyncio.gather(self.reader.read_destination_candidates(
                [o.option_id for o in options], turn.request,
                preferred_place_ids=[p.place_id for p in self.context.favorite_places]), *(events(o) for o in options))
        places = results[0]
        sources = [s for result, _ in results[1:] for s in result]
        warnings = list(dict.fromkeys(w for _, messages in results[1:] for w in messages))
        request_facts = turn.request.model_dump(mode='json', exclude={'meta', 'missing_fields'})
        payload = dict(trip=request_facts, today=str(self.context.current_date),
            traveler_messages=self.context.destination_messages(),
            saved_place_ids=[p.place_id for p in self.context.favorite_places],
            event_window=dict(start=str(start), end=str(end), kind=kind),
            destinations=[dict(area_id=o.option_id, city=o.city, reason=o.reason,
                places=[p.model_facts() for p in places if p.area_id == o.option_id],
                sources=[s.model_facts() for s in sources if s.area_id == o.option_id]) for o in options])
        with trace_span('destination.advice'):
            output = await advise(self.settings, self.context, payload,
                lambda output: validate_advice(output, options, places, sources, start, end, self.context.current_date),
                llm=self.llm)
        selected = {p.place_id for d in output.destinations for p in d.highlights}
        used_sources = {e.source_id for d in output.destinations for e in d.events}
        turn.destination_showcase = DestinationShowcase(question_id=str(question.question_id),
            episode_id=str(question.episode_id), generated_at=datetime.now(timezone.utc),
            window_start=start, window_end=end, window_kind=kind, content=output,
            cities={o.option_id: o.city for o in options},
            places=[p for p in places if p.place_id in selected],
            sources=[s for s in sources if s.source_id in used_sources], warnings=warnings)
        log_execution(step='destination.showcase', event_type='destination.presentation', phase='completed',
                      result={'question_id': question.question_id, 'area_ids': [o.option_id for o in options],
                              'place_ids': sorted(selected), 'source_ids': sorted(used_sources)})


def render_showcase(showcase):
    """Render accepted fields verbatim, attaching source facts by validated IDs."""
    places = {p.place_id: p for p in showcase.places}
    sources = {s.source_id: s for s in showcase.sources}
    content = showcase.content
    parts = [content.introduction]
    for i, destination in enumerate(content.destinations):
        parts.extend([f'### {chr(65 + i)}. {destination.headline}', destination.description, destination.why_it_fits])
        parts.extend(f'**{places[p.place_id].name}** — {p.experience}' for p in destination.highlights)
        for event in destination.events:
            source = sources[event.source_id]
            parts.append(f'**{event.name}** · {event.start_date} – {event.end_date} · {event.location}\n\n'
                         f'{event.experience}\n\n[Nguồn sự kiện]({source.url})')
        parts.append(destination.considerations)
    parts.extend([content.recommendation, content.follow_up_question])
    return '\n\n'.join(parts)
