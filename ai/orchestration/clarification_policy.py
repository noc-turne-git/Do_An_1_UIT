"""Canonical configuration only: no request state, routing or default application."""
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StrictInt

from shared.contracts import Model, NonEmpty, QuestionKind, TRIP_NEVER_DEFAULT
from shared.clarification_config import DEFAULT_MAX_DESTINATION_ROUNDS


DESTINATION_NEVER_DEFAULT = frozenset({'destination.city'})  # explicit destination branch
NEVER_DEFAULT = TRIP_NEVER_DEFAULT | DESTINATION_NEVER_DEFAULT
PREFERENCE_FIELDS = frozenset({'preferences.interests', 'preferences.pace'})


class FrozenConfig(Model):
    model_config = ConfigDict(extra='forbid', frozen=True)


class TripRequestDefaults(FrozenConfig):
    """Closed table: never-default and destination fields cannot be configured here.

    Monetary defaults are calculated separately from party size and trip days.
    """
    children: Annotated[StrictInt, Field(ge=0, le=0)] = Field(default=0, alias='travelers.children')


class ApprovedPreferenceDefaults(FrozenConfig):
    approved_by: NonEmpty
    interests: Annotated[tuple[NonEmpty, ...], Field(min_length=1)]
    pace: NonEmpty
    # Accepted when loading legacy settings. Local transport requires a trip-level choice.
    transport_modes: Annotated[tuple[NonEmpty, ...], Field(min_length=1)] | None = None


class ClarificationPolicy(FrozenConfig):
    max_clarification_rounds: Annotated[StrictInt, Field(ge=0)] = 3
    max_destination_rounds: Annotated[StrictInt, Field(ge=0)] = DEFAULT_MAX_DESTINATION_ROUNDS
    max_planning_questions: Annotated[StrictInt, Field(ge=0, le=3)] = 3
    trip_request_defaults: TripRequestDefaults = Field(default_factory=TripRequestDefaults)
    preference_defaults: ApprovedPreferenceDefaults | None = None
    declined_pace: NonEmpty = 'thư thả'
    default_budget_vnd_per_person_per_day: Annotated[StrictInt, Field(gt=0)] = 1_000_000

    @staticmethod
    def counter_for(kind: QuestionKind) -> Literal['clarification_round', 'destination_round', 'planning_question_round']:
        if kind == 'trip_request':
            return 'clarification_round'
        if kind in {'destination_choice', 'destination_info'}:
            return 'destination_round'
        if kind == 'planning_interaction':
            return 'planning_question_round'
        raise ValueError(f'Unknown question kind: {kind}')

    def limit_for(self, kind: QuestionKind) -> int:
        if kind == 'planning_interaction':
            return self.max_planning_questions
        return (self.max_clarification_rounds if self.counter_for(kind) == 'clarification_round'
                else self.max_destination_rounds)

    @property
    def unconfigured_defaults(self) -> frozenset[str]:
        return PREFERENCE_FIELDS if self.preference_defaults is None else frozenset()

    @property
    def default_table(self) -> dict[str, object]:
        """A fresh export each time; callers cannot mutate shared policy data."""
        table = self.trip_request_defaults.model_dump(mode='json', by_alias=True)
        if self.preference_defaults is not None:
            table.update({f'preferences.{key}': value for key, value in
                self.preference_defaults.model_dump(mode='json', exclude={'approved_by', 'transport_modes'}).items()})
        return table
