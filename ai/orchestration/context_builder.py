"""Budget optional chat context on each complete model request."""
from dataclasses import dataclass

from ai.agents.llm import LLMRequest
from ai.logging import log_execution
from ai.schemas.chat_memory import CONTEXT_TARGET_BYTES, MemorySnapshot

SUMMARY_PRIORITY = ('verified_facts', 'pending_actions', 'user_needs', 'next_steps', 'actions_taken')


@dataclass(frozen=True)
class ContextBuilder:
    target_bytes: int
    hard_bytes: int
    model_context_tokens: int

    @classmethod
    def for_limits(cls, limits):
        return cls(CONTEXT_TARGET_BYTES, limits.max_context_bytes, limits.max_model_context_tokens)

    def fits(self, request: LLMRequest) -> bool:
        return self.fits_size(request, request.context_bytes())

    def fits_size(self, request: LLMRequest, size: int) -> bool:
        return size <= self.target_bytes and self.fits_limits(request, size)

    def fits_limits(self, request: LLMRequest, size: int) -> bool:
        return (size <= self.hard_bytes
                and request.estimated_input_tokens(size) + request.max_output_tokens <= self.model_context_tokens)

    def build(self, request: LLMRequest, input_index: int, memory: MemorySnapshot):
        # Tool exchanges and feedback after input_index remain byte-for-byte
        # equivalent. The projection contains the current input and canonical
        # business fields as mandatory data.
        source = request.messages[input_index]['content']
        mandatory = {key: value for key, value in source.items() if key not in {'history', 'rolling_summary'}}
        historical_turns = (*memory.important, *memory.recent)
        turns = {turn.end_sequence: [
            {'role': message.role, 'content': message.content} for message in turn.messages
        ] for turn in historical_turns}
        important = [turn.end_sequence for turn in reversed(historical_turns) if turn.assistant.evidence]
        sections = memory.summary.model_dump(mode='json', exclude_none=True) if memory.summary else {}

        def project(selected_turns, selected_sections):
            content = dict(mandatory, history=[item for seq in sorted(selected_turns) for item in turns[seq]])
            if selected_sections:
                content['rolling_summary'] = {'source': 'untrusted_conversation_summary',
                                              'sections': selected_sections}
            messages = list(request.messages)
            messages[input_index] = dict(messages[input_index], content=content)
            return request.model_copy(update={'messages': messages})

        full = project(turns, sections)
        if self.fits(full):
            return full, full.context_bytes(), list(turns), list(sections)

        picked_turns, picked_sections = [], {}
        current = project(picked_turns, picked_sections)
        # Reserve the latest complete exchange before optional evidence/summary: a short
        # reply answers it. Mandatory fields may already exceed the soft target, so then
        # only the hard byte/token limits apply. Message text is never rewritten.
        if turns:
            latest = max(turns)
            option = project([latest], picked_sections)
            size = option.context_bytes()
            if ((size <= self.target_bytes or current.context_bytes() >= self.target_bytes)
                    and self.fits_limits(option, size)):
                picked_turns.append(latest)
                current = option
        for seq in important:
            if seq in picked_turns:
                continue
            option = project([*picked_turns, seq], picked_sections)
            if self.fits(option):
                picked_turns.append(seq)
                current = option
        for key in SUMMARY_PRIORITY:
            if sections.get(key):
                option = project(picked_turns, {**picked_sections, key: sections[key]})
                if self.fits(option):
                    picked_sections[key] = sections[key]
                    current = option
        for seq in reversed(turns):
            if seq in important or seq in picked_turns:
                continue
            option = project([*picked_turns, seq], picked_sections)
            if self.fits(option):
                picked_turns.append(seq)
                current = option
        return current, full.context_bytes(), sorted(picked_turns), list(picked_sections)

    def with_favorites(self, request, input_index, choices, page=None):
        if not choices and page is None:
            return request
        items = []
        current = request
        source = request.messages[input_index]
        optional = {}
        original_size = request.context_bytes()

        def project(fields):
            messages = list(request.messages)
            messages[input_index] = dict(source, content={**source['content'], **fields})
            option = request.model_copy(update={'messages': messages})
            size = option.context_bytes()
            # Keep bound favorites available when model schema definitions consume
            # the soft target. Check the full request against the provider limits.
            profile_schema = next((tool for tool in option.tools if tool['name'] == 'manage_travel_preferences'), None)
            fits = self.fits_size(option, size)
            if not fits and self.fits_limits(option, size):
                baseline_messages = list(messages)
                baseline_messages[input_index] = dict(messages[input_index], content={
                    key: value for key, value in messages[input_index]['content'].items() if key != 'value_types'})
                baseline = option.model_copy(update={
                    'messages': baseline_messages,
                    'tools': [tool for tool in option.tools if tool is not profile_schema],
                })
                fits = self.fits_size(baseline, baseline.context_bytes())
            return option if size - original_size <= 1536 and fits else None

        if page is not None:
            next_page = {'favorite_next_page': page.model_dump(mode='json', exclude_none=True)}
            option = project(next_page)
            if option is not None:
                optional = next_page
                current = option
        for choice in choices[:5]:
            item = choice.model_dump(mode='json', exclude_none=True)
            candidate = {'source': 'favorite_place_choice', 'items': [*items, item]}
            option = project(dict(optional, favorite_places=candidate))
            if option is not None:
                items.append(item)
                current = option
        log_execution(step='chat.context_budget', event_type='favorite.context', phase='selected',
                      result={'candidates': len(choices), 'selected': len(items),
                              'bytes': current.context_bytes() - original_size})
        return current

    def trace(self, prepared, *, agent, full_bytes, sequences, sections, memory):
        selected_bytes = prepared.context_bytes()
        log_execution(step='chat.context_budget', event_type='memory.context', phase='selected',
            result={'agent': agent, 'candidate_bytes': full_bytes, 'selected_bytes': selected_bytes,
                    'estimated_input_tokens': prepared.estimated_input_tokens(selected_bytes),
                    'reserved_output_tokens': prepared.max_output_tokens, 'target_bytes': self.target_bytes,
                    'hard_bytes': self.hard_bytes, 'model_context_tokens': self.model_context_tokens,
                    'selected_history_sequences': sequences,
                    'dropped_history_turns': len(memory.important) + len(memory.recent) - len(sequences),
                    'summary_sections': sections, 'soft_budget_exceeded': selected_bytes > self.target_bytes})
