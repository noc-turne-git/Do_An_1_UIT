"""Budget optional chat context on each complete model request."""
from dataclasses import dataclass

from ai.agents.llm import LLMRequest
from ai.agents.llm.tokens import estimator_name
from ai.logging import log_execution
from ai.schemas.chat_memory import COMPACTION_MIN_HISTORY_BYTES, CONTEXT_TARGET_BYTES, MemorySnapshot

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
        return request.conversation_bytes() <= self.target_bytes and self.fits_limits(request)

    def fits_limits(self, request: LLMRequest) -> bool:
        return (request.context_bytes() <= self.hard_bytes
                and request.estimated_input_tokens() + request.max_output_tokens <= self.model_context_tokens)

    @staticmethod
    def _projector(request, input_index, memory):
        # Tool exchanges and feedback after input_index remain byte-for-byte
        # equivalent. The projection contains the current input and canonical
        # business fields as mandatory data.
        source = request.messages[input_index]['content']
        mandatory = {key: value for key, value in source.items() if key not in {'history', 'rolling_summary'}}
        turns = {turn.end_sequence: [
            {'role': message.role, 'content': message.content} for message in turn.messages
        ] for turn in (*memory.important, *memory.recent)}
        sections = memory.summary.model_dump(mode='json', exclude_none=True) if memory.summary else {}

        def project(selected_turns, selected_sections):
            content = dict(mandatory, history=[item for seq in sorted(selected_turns) for item in turns[seq]])
            if selected_sections:
                content['rolling_summary'] = {'source': 'untrusted_conversation_summary',
                                              'sections': selected_sections}
            messages = list(request.messages)
            messages[input_index] = dict(messages[input_index], content=content)
            return request.model_copy(update={'messages': messages})
        return project, turns, sections

    def compaction_reason(self, request: LLMRequest, input_index: int, memory: MemorySnapshot):
        """Why summarizing the oldest turns would help this request, or None when it would not."""
        if not memory.oldest:
            return None
        project, turns, sections = self._projector(request, input_index, memory)
        base = project([], {})
        if not self.fits_limits(base):
            return None  # Prompt, tools and business state alone exceed the limit.
        if memory.threshold_reached:
            return 'threshold'  # Older turns leave the recent window, so the summary preserves them.
        full = project(turns, sections)
        if self.fits(full) or not self.fits(base):
            return None
        oldest = {turn.end_sequence for turn in memory.oldest}
        remaining = project([seq for seq in turns if seq not in oldest], sections)
        reclaimable = full.conversation_bytes() - remaining.conversation_bytes()
        return 'context_budget' if reclaimable >= COMPACTION_MIN_HISTORY_BYTES else None

    def build(self, request: LLMRequest, input_index: int, memory: MemorySnapshot):
        project, turns, sections = self._projector(request, input_index, memory)
        important = [turn.end_sequence for turn in reversed((*memory.important, *memory.recent))
                     if turn.assistant.evidence]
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
            if ((option.conversation_bytes() <= self.target_bytes
                    or current.conversation_bytes() >= self.target_bytes) and self.fits_limits(option)):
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
            # Keep bound favorites available when taxonomy values consume the
            # soft target. Check the full request against the provider limits.
            fits = self.fits(option)
            if not fits and self.fits_limits(option):
                baseline_messages = list(messages)
                baseline_messages[input_index] = dict(messages[input_index], content={
                    key: value for key, value in messages[input_index]['content'].items() if key != 'value_types'})
                fits = self.fits(option.model_copy(update={'messages': baseline_messages}))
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
        conversation_bytes = prepared.conversation_bytes()
        log_execution(step='chat.context_budget', event_type='memory.context', phase='selected',
            result={'agent': agent, 'candidate_bytes': full_bytes, 'selected_bytes': selected_bytes,
                    'conversation_bytes': conversation_bytes,
                    'estimated_input_tokens': prepared.estimated_input_tokens(),
                    'token_estimator': estimator_name(prepared.model),
                    'reserved_output_tokens': prepared.max_output_tokens, 'target_bytes': self.target_bytes,
                    'hard_bytes': self.hard_bytes, 'model_context_tokens': self.model_context_tokens,
                    'selected_history_sequences': sequences,
                    'dropped_history_turns': len(memory.important) + len(memory.recent) - len(sequences),
                    'summary_sections': sections, 'soft_budget_exceeded': conversation_bytes > self.target_bytes})
