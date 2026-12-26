"""Conversation-only memory contracts. Source sequences are local to a history."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

RECENT_TURNS = 6
COMPACTION_BATCH = 3
COMPACTION_THRESHOLD = RECENT_TURNS + COMPACTION_BATCH
SUMMARY_MAX_BYTES = 4096
# A summary may take SUMMARY_MAX_BYTES, so the turns it replaces must free at least as much again.
COMPACTION_MIN_HISTORY_BYTES = 2 * SUMMARY_MAX_BYTES
SUMMARIZER_MAX_OUTPUT_TOKENS = 1200
# Soft target for the chat messages. The system prompt and tool schemas count toward the hard limits only.
CONTEXT_TARGET_BYTES = 48 * 1024
MEMORY_CATALOG_RECEIPT_KEY = '_memory_catalog_evidence'

Sequence = Annotated[int, Field(strict=True, gt=0)]


class SummaryItem(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    text: Annotated[str, Field(strict=True, min_length=1, pattern=r'\S')]
    source_seqs: Annotated[tuple[Sequence, ...], Field(min_length=1)]
    reference_id: Annotated[str, Field(strict=True, min_length=1)] | None = None
    status: Literal['pending', 'completed', 'cancelled'] | None = None

    @field_validator('source_seqs')
    @classmethod
    def unique_sources(cls, value):
        if len(set(value)) != len(value):
            raise ValueError('Source sequences must be unique')
        return value


class RollingSummary(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    user_needs: tuple[SummaryItem, ...]
    verified_facts: tuple[SummaryItem, ...]
    actions_taken: tuple[SummaryItem, ...]
    pending_actions: tuple[SummaryItem, ...]
    next_steps: tuple[SummaryItem, ...]

    @model_validator(mode='after')
    def within_byte_limit(self):
        if len(self.model_dump_json().encode('utf-8')) > SUMMARY_MAX_BYTES:
            raise ValueError('Summary exceeds 4096 UTF-8 bytes')
        return self


class ReceiptEvidence(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    reference_id: str
    fact: str | None = None
    status: Literal['pending', 'completed', 'cancelled'] | None = None


class MemoryMessage(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    sequence: Sequence
    role: Literal['user', 'assistant']
    content: str
    evidence: tuple[ReceiptEvidence, ...] = ()


class MemoryTurn(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    user: MemoryMessage
    assistant: MemoryMessage

    @model_validator(mode='after')
    def ordered_exchange(self):
        if (self.user.role != 'user' or self.assistant.role != 'assistant'
                or self.user.sequence >= self.assistant.sequence or self.user.evidence):
            raise ValueError('A memory turn requires an ordered user and assistant exchange')
        return self

    @property
    def messages(self):
        return self.user, self.assistant

    @property
    def end_sequence(self):
        return self.assistant.sequence


class MemorySnapshot(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    cursor: int = Field(ge=0)
    summary: RollingSummary | None
    recent: Annotated[tuple[MemoryTurn, ...], Field(max_length=RECENT_TURNS)]
    important: Annotated[tuple[MemoryTurn, ...], Field(max_length=RECENT_TURNS)] = ()
    oldest: Annotated[tuple[MemoryTurn, ...], Field(max_length=COMPACTION_BATCH)]
    threshold_reached: bool


class SummaryUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    expected_cursor: int = Field(ge=0)
    cursor: Sequence
    summary: RollingSummary

    @model_validator(mode='after')
    def cursor_advances(self):
        if self.cursor <= self.expected_cursor:
            raise ValueError('Summary cursor must move forward')
        return self
