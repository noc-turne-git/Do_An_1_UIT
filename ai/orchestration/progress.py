"""Optional, request-scoped reporting for the user-facing planning stages."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal


PlanningStage = Literal['finding_places', 'estimating_budget', 'building_itinerary', 'checking_itinerary']
_listener: ContextVar[Callable[[PlanningStage], None] | None] = ContextVar('planning_progress', default=None)


@contextmanager
def planning_progress(listener: Callable[[PlanningStage], None] | None) -> Iterator[None]:
    token = _listener.set(listener)
    try:
        yield
    finally:
        _listener.reset(token)


def report_planning_stage(stage: PlanningStage) -> None:
    if listener := _listener.get():
        listener(stage)
