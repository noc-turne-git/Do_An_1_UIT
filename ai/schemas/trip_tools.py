"""Closed model-facing schemas. Workflow IDs, counters and provenance stay server-side."""
from typing import Literal
from pydantic import Field, StrictBool, StrictInt, model_validator

from ai.workflows.request_updates import RequestPatch
from ai.agents.destination.agent import RankedArea
from shared.contracts import DestinationAction, Model, NonEmpty


class AnswerBinding(Model):
    item_no: StrictInt = Field(ge=1, le=3)
    paths: list[NonEmpty] = Field(min_length=1)
    evidence: NonEmpty


class ProposalResponse(Model):
    proposal_id: NonEmpty
    confirmed: StrictBool


class RecommendDestinationArgs(RequestPatch):
    ranked_areas: list[RankedArea] = Field(max_length=3)
    destination_action: Literal['none', 'suggest_again', 'refine']


class PlanTripArgs(RequestPatch):
    action: Literal['itinerary_planning', 'itinerary_modification', 'destination_recommendation',
                    'destination_selection', 'selection_delegation', 'read_result']
    destination_action: DestinationAction = Field(default_factory=lambda: 'none')
    bindings: list[AnswerBinding] = Field(default_factory=list, max_length=3)
    selected_option_id: NonEmpty | None = None
    proposal_response: ProposalResponse | None = None

    @model_validator(mode='after')
    def read_only(self):
        if self.action == 'read_result' and (self.changes or self.bindings or self.selected_option_id
                or self.proposal_response or self.destination_action != 'none'):
            raise ValueError('Reading a result cannot change a workflow')
        return self


class PlanTripResult(Model):
    status: Literal['NEEDS_INPUT', 'HANDOFF_READY', 'BLOCKED', 'AWAITING_RELAXATION',
                    'DESTINATION_RESOLVED', 'COMPLETED', 'FAILED', 'CHECKPOINT', 'PREFERENCE_SUGGESTIONS', 'NEXT_TRIP_OFFER']
    workflow_status: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    pending_fields: list[str] = Field(default_factory=list)
    facts: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    error_code: str | None = None
    validation_error: str | None = None
    handoff_id: str | None = None
    accepted_itinerary_id: str | None = None

