"""Freshness and conversion of explicitly accepted next-trip previews."""
from datetime import date, datetime
import json
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from shared.travel_preferences import NextTrip
from ai.workflows.request_updates import Change, RequestPatch, apply_changes


class NextTripOffer(BaseModel):
    model_config = ConfigDict(extra='forbid')
    offer_id: UUID
    revision: int
    expires_at: datetime
    destinations: list[str]
    description: str
    start_date: str | None = None
    end_date: str | None = None
    duration_days: int | None = None
    months: list[str] = []
    adults: int | None = None
    children: int | None = None
    infants: int | None = None
    pets: int | None = None
    status: Literal['pending', 'continued', 'declined', 'stale', 'expired'] = 'pending'


class NextTripAnswer(BaseModel):
    model_config = ConfigDict(extra='forbid')
    offer_id: UUID
    decision: Literal['continue', 'decline']


def fresh_preview(raw, current_date):
    try:
        plan = NextTrip.model_validate(raw)
    except ValueError:
        return None
    if plan.hasTrip is not True:
        return None
    destinations = plan.destinations if plan.destinations is not None else ([plan.destination] if plan.destination.strip() else [])
    if not destinations and not plan.description.strip():
        return None
    if plan.startDate and date.fromisoformat(plan.startDate) < current_date or plan.endDate and date.fromisoformat(plan.endDate) < current_date:
        return None
    months = [month for month in plan.flexibleMonths or [] if month >= current_date.strftime('%Y-%m')]
    if plan.dateMode == 'flexible' and plan.flexibleMonths and not months:
        return None
    return dict(destinations=destinations, description=plan.description,
        start_date=plan.startDate or None if plan.dateMode != 'flexible' else None,
        end_date=plan.endDate or None if plan.dateMode != 'flexible' else None,
        duration_days=plan.flexibleDays if plan.dateMode == 'flexible' else None,
        months=months if plan.dateMode == 'flexible' else [],
        adults=plan.adults if plan.adults > 0 else None, children=plan.children if plan.adults > 0 else None,
        infants=plan.infants, pets=plan.pets)


def apply_preview(request, preview, *, current_date):
    changes = []
    if request.trip.start_date is None and request.trip.end_date is None and request.trip.duration_days is None:
        if preview.start_date and preview.end_date:
            changes.extend([Change(path='trip.start_date', value_json=json.dumps(preview.start_date), decision='SPECIFIED'),
                            Change(path='trip.end_date', value_json=json.dumps(preview.end_date), decision='SPECIFIED')])
        elif preview.duration_days is not None:
            changes.append(Change(path='trip.duration_days', value_json=json.dumps(preview.duration_days), decision='SPECIFIED'))
    if preview.adults is not None and request.travelers.adults is None and request.travelers.children is None:
        changes.extend([Change(path='travelers.adults', value_json=json.dumps(preview.adults), decision='SPECIFIED'),
                        Change(path='travelers.children', value_json=json.dumps(preview.children), decision='SPECIFIED')])
    return apply_changes(request, RequestPatch(changes=changes), current_date=current_date)
