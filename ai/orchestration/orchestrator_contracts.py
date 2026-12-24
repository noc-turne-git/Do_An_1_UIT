"""Structured decisions and presentation output from the chat agents."""
from typing import Literal

from pydantic import Field, model_validator
from shared.contracts import Model, NonEmpty


class FinishDecision(Model):
    kind: Literal['conversation', 'information', 'compose_results', 'destination_next_step']
    response_instruction: str = Field(max_length=4000)
    reply: NonEmpty | None = Field(default=None, max_length=6000)

    @model_validator(mode='after')
    def conversation_reply(self):
        if self.kind == 'compose_results' and not self.response_instruction.strip():
            raise ValueError('compose_results requires nonblank response_instruction')
        if self.kind in {'conversation', 'information'} and (self.reply is None or not self.reply.strip()):
            raise ValueError('conversation/information requires a nonblank reply')
        if self.kind not in {'conversation', 'information'} and self.reply is not None:
            raise ValueError('reply is only supported for conversation/information')
        return self


class ComposerOutput(Model):
    text: NonEmpty = Field(max_length=6000)


class PlaceAnswerOutput(Model):
    text: NonEmpty = Field(max_length=600)
