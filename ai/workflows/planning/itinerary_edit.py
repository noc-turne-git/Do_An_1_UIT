"""One edit of an accepted itinerary: what it keeps, what it swaps and how it is undone."""
import json

from pydantic import Field

from ai.planning.constraints import budget_cost_categories, opening_windows
from ai.planning.itinerary_edits import slot_key
from ai.planning.place_references import match_place_references, place_key, required_place_references
from ai.schemas.itinerary_edits import EditInstructions
from ai.workflows.request_updates import Change, RequestPatch
from shared.contracts import (
    BaselineActivity, BaselineReplacement, Itinerary, ItineraryBaseline, Model, NonEmpty, PlanningInput,
)
from shared.errors import ApplicationError


class ReplacementIntent(BaselineReplacement):
    with_reference: NonEmpty | None = None


class EditPlan(Model):
    """Instructions bound to the slots of the accepted itinerary."""
    kept: list[BaselineActivity] = Field(default_factory=list)
    fixed_days: list[int] = Field(default_factory=list)
    keep_hotel: bool = False
    replacements: list[ReplacementIntent] = Field(default_factory=list)


class ItineraryEdit(Model):
    accepted: dict[str, object]  # Restored unchanged when the edit does not finish.
    plan: EditPlan = Field(default_factory=EditPlan)


class EditFailure(Model):
    code: str
    explanation: str


RUN_FIELDS = ("outputs", "solver_input", "final_result", "explanation", "planning_outcome", "planning_failure_code",
              "recommendation_report", "resolved_destination", "destination_conversation", "itinerary_requested",
              "candidate_limit", "exclude_place_ids")
STATE_FIELDS = ("status", "current_step", "completed_steps", "artifacts")
INTERACTION_FIELDS = ("input_revision", "phase", "decision", "budget_facts", "recommendation_issues", "aliases",
                      "approved_subarea_ids", "search_stop", "pending_progress")


def is_accepted(run):
    return bool(run is not None and run.state.status == "completed" and run.planning_outcome == "completed"
                and run.final_result is not None and run.solver_input is not None)


def snapshot_accepted(run):
    include = {*RUN_FIELDS, "state", "interaction"}
    data = run.model_dump(mode="json", include=include)
    saved = {"run": {name: data.get(name) for name in RUN_FIELDS},
             "state": {name: data["state"][name] for name in STATE_FIELDS}}
    if data.get("interaction"):
        saved["interaction"] = {name: data["interaction"][name] for name in INTERACTION_FIELDS}
    return saved


def restore_accepted(run):
    """Return the accepted state. Audit history, counters and issued questions stay as they are."""
    saved = run.edit.accepted
    data = run.model_dump(mode="json")
    data.update(saved["run"])
    data["state"].update(saved["state"], pending_fields=[])
    data.update(pending_questions=[], edit=None, route_provider=None, route_reason=None)
    if run.interaction is not None and "interaction" in saved:
        revision = saved["interaction"]["input_revision"]
        interaction = data["interaction"]
        # Work of the abandoned revisions must not be mistaken for that of a later edit.
        data["highest_revision"] = max(run.highest_revision, run.interaction.input_revision)
        interaction.update(saved["interaction"], pending_search=None)
        interaction["lineage"] = {key: row for key, row in interaction["lineage"].items()
                                  if row["input_revision"] <= revision}
    return type(run).model_validate(data)


def accepted_itinerary(run):
    """The itinerary an edit starts from, also while a question of that edit is open."""
    if is_accepted(run):
        return run.final_result, run.outputs["place_agent"], run.outputs["request_parser"], run.solver_input
    if run is None or run.edit is None:
        return None
    outputs = run.edit.accepted["run"]["outputs"]
    restored = type(run).restore_outputs({key: outputs[key] for key in ("place_agent", "request_parser")})
    return (Itinerary.model_validate(run.edit.accepted["run"]["final_result"]), restored["place_agent"],
            restored["request_parser"], PlanningInput.model_validate(run.edit.accepted["run"]["solver_input"]))


def bind_instructions(run, instructions: EditInstructions):
    """Resolve instructions against the accepted itinerary. ValueError lists what is scheduled."""
    accepted = accepted_itinerary(run)
    if accepted is None:
        raise ValueError("keep and replace need an accepted itinerary; plan the trip first")
    itinerary, places, _, _ = accepted
    names = {place.place_id: place.name for place in places}
    slots = [(day.day, activity) for day in itinerary.days for activity in day.activities
             if (activity.kind or "visit") in {"visit", "meal"}]
    days = {day.day for day in itinerary.days}
    scheduled = {activity.place_id for _, activity in slots} | {itinerary.selected_hotel_id}
    candidates = [place for place in places if place.place_id in scheduled]

    def locate(reference, day):
        if day is not None and day not in days:
            raise ValueError(f"day {day} is outside the accepted itinerary")
        if reference is None:
            return None
        matches = match_place_references([reference], candidates)[reference]
        if len(matches) != 1:
            listed = "; ".join(f"day {number}: {names[a.place_id]}" for number, a in slots)
            raise ValueError(f"{reference} does not name one scheduled venue. Scheduled: {listed}")
        return matches[0]

    kept, fixed, keep_hotel = {}, set(), False
    for part in instructions.keep:
        place_id = locate(part.place_reference, part.day)
        if part.lodging or place_id is not None and place_id == itinerary.selected_hotel_id:
            if itinerary.selected_hotel_id is None:
                raise ValueError("The accepted itinerary has no lodging to keep")
            keep_hotel = True
            continue
        if place_id is None:
            fixed.add(part.day)
        found = [(day, a) for day, a in slots
                 if part.day in (None, day) and place_id in (None, a.place_id)]
        if place_id is not None and not found:
            raise ValueError(f"{part.place_reference} is not scheduled on day {part.day}")
        for day, activity in found:
            key = day, activity.place_id, activity.kind or "visit", activity.meal_type
            level = "time" if part.keep_times or key in kept and kept[key].keep == "time" else "day"
            kept[key] = BaselineActivity(day=day, place_id=activity.place_id, kind=key[2], meal_type=key[3],
                                         start_time=activity.start_time, keep=level)
    replacements = {}
    for item in instructions.replace:
        place_id = locate(item.place_reference, item.day)
        found = [(day, a) for day, a in slots if a.place_id == place_id and item.day in (None, day)]
        if not found:
            raise ValueError(f"{item.place_reference} is not a visit or meal to replace; change lodging with trip fields")
        for day, activity in found:
            key = day, place_id, activity.kind or "visit", activity.meal_type
            if key in replacements:
                raise ValueError(f"{item.place_reference} is replaced twice")
            if key in kept:
                raise ValueError(f"{item.place_reference} on day {day} is both kept and replaced")
            replacements[key] = ReplacementIntent(
                day=day, place_id=place_id, kind=key[2], meal_type=key[3], with_reference=item.with_place_reference,
                taxonomy=item.with_taxonomy, service_tag=item.with_service_tag)
    return EditPlan(kept=list(kept.values()), fixed_days=sorted(fixed), keep_hotel=keep_hotel,
                    replacements=list(replacements.values()))


def replacement_changes(run, request, plan: EditPlan):
    """Lasting request changes implied by a replacement: the old visit leaves and a named venue is required."""
    _, places, _, _ = accepted_itinerary(run)
    by_id = {place.place_id: place for place in places}
    gone = [by_id[key] for key in dict.fromkeys(item.place_id for item in plan.replacements)]
    # A replaced restaurant may still serve another meal, so only visits are avoided.
    visits = [by_id[key] for key in dict.fromkeys(item.place_id for item in plan.replacements if item.kind == "visit")]

    def names_old(reference):
        return reference is not None and any(match_place_references([reference], gone)[reference])

    updates = {}
    destination = request.destination
    avoid = [*destination.avoid_places, *(place.name for place in visits if not any(
        match_place_references([ref], [place])[ref] for ref in destination.avoid_places))]
    must = [ref for ref in destination.must_visit if not names_old(ref)]
    must.extend(ref for ref in dict.fromkeys(item.with_reference for item in plan.replacements)
                if ref is not None and place_key(ref) not in {place_key(value) for value in must})
    for path, before, after in (("destination.avoid_places", destination.avoid_places, avoid),
                                ("destination.must_visit", destination.must_visit, must)):
        if before != after:
            updates[path] = after
    for path in ("visit_requirements", "revisits"):
        before = getattr(request, path)
        after = [item for item in before if not names_old(item.place_reference)]
        if before != after:
            updates[path] = [item.model_dump(mode="json") for item in after]
    if any(names_old(item.place_reference) for item in request.meal_requirements):
        # The requested meal and its time stay. Only the venue is open again.
        updates["meal_requirements"] = [
            item.model_dump(mode="json") | ({"place_reference": None} if names_old(item.place_reference) else {})
            for item in request.meal_requirements]
    return updates


def reference_conflicts(request):
    """The same reference cannot be both required and avoided."""
    avoided = {place_key(ref) for ref in request.destination.avoid_places}
    return [ref for ref in required_place_references(request) if place_key(ref) in avoided]


def edit_patch(updates):
    return RequestPatch(changes=[Change(path=path, value_json=json.dumps(value, ensure_ascii=False),
                                        decision="SPECIFIED") for path, value in updates.items()])


def with_accepted_places(run, pool, *, max_pool):
    """Keep the venues of the accepted itinerary in a refreshed pool for the same destination."""
    from ai.workflows.planning.candidate_pool import merge_candidates

    itinerary, places, before, _ = accepted_itinerary(run)
    request = run.outputs["request_parser"]
    if place_key(before.destination.city or "") != place_key(request.destination.city or ""):
        return pool
    used = {activity.place_id for day in itinerary.days for activity in day.activities}
    present = {place.place_id for place in pool}
    missing = [place for place in places if place.place_id in used - present]
    if not missing:
        return pool
    return merge_candidates(pool, missing, max_pool=max_pool, max_new=len(missing), must_ids=used,
                            avoid_refs=request.destination.avoid_places).candidates


def raised_spending_target(itinerary, before, request, old_input, planning_input):
    """Scale the expected cost with a budget raise for the same group, dates and cost scope."""
    old, new, cost = old_input.budget.amount, planning_input.budget.amount, itinerary.summary.total_cost
    if (not old or not new or new <= old or cost is None or before.travelers != request.travelers
            or len(old_input.time_constraints.days) != len(planning_input.time_constraints.days)
            or budget_cost_categories(old_input) != budget_cost_categories(planning_input)):
        return None
    # Nine tenths is the spending floor of a new plan. Beyond it, more spending has no value.
    return min((cost.min + cost.max) * new // (2 * old), 9 * new // 10) or None


def apply_baseline(run, planning_input, handoff):
    """Attach the accepted itinerary to a solver input built for the edited request."""
    itinerary, places, before, old_input = accepted_itinerary(run)
    request, plan = handoff.request, run.edit.plan
    if place_key(before.destination.city or "") != place_key(request.destination.city or ""):
        if plan.kept or plan.fixed_days or plan.keep_hotel or plan.replacements:
            raise ApplicationError("kept_part_unavailable", "Không thể giữ hoặc thay địa điểm cũ khi đổi điểm đến.")
        return planning_input
    names = {place.place_id: place.name for place in places}
    days = {day.day: day for day in planning_input.time_constraints.days}
    candidates = {place.place_id for place in planning_input.candidate_places}
    kept = {slot_key(item): item for item in plan.kept}
    lost = [f"{names.get(item.place_id, item.place_id)} (ngày {item.day})" for item in plan.kept
            if item.day not in days or item.place_id not in candidates]
    lost.extend(f"ngày {day}" for day in plan.fixed_days if day not in days)
    if lost:
        raise ApplicationError("kept_part_unavailable",
                               f"Không giữ được {', '.join(lost)} vì mâu thuẫn với yêu cầu mới hoặc thiếu dữ liệu để xếp lịch.")
    replaced = {slot_key(item) for item in plan.replacements}
    activities = []
    for day in itinerary.days:
        for activity in day.activities:
            key = day.day, activity.place_id, activity.kind or "visit", activity.meal_type
            if key[2] in {"visit", "meal"} and day.day in days and activity.place_id in candidates and key not in replaced:
                activities.append(kept.get(key) or BaselineActivity(
                    day=day.day, place_id=activity.place_id, kind=key[2], meal_type=key[3], start_time=activity.start_time))
    replacements = []
    for item in plan.replacements:
        if item.day not in days:
            continue
        target = handoff.must_visit_resolutions.get(item.with_reference) if item.with_reference else None
        if item.with_reference and target not in candidates:
            raise ApplicationError("kept_part_unavailable", f"Chưa thể xếp {item.with_reference} vào lịch vì thiếu dữ liệu phù hợp.")
        replacements.append(BaselineReplacement(**item.model_dump(exclude={"with_reference", "with_place_id"}),
                                                with_place_id=target))
    hotels = {hotel.place_id for hotel in planning_input.hotel_candidates}
    hotel = itinerary.selected_hotel_id if itinerary.selected_hotel_id in hotels else None
    if plan.keep_hotel and hotel is None:
        raise ApplicationError("kept_part_unavailable", "Không giữ được khách sạn hiện tại với yêu cầu mới.")

    def lodging(value):
        return {key: item for key, item in value.trip.model_dump().items()
                if key.startswith("lodging_") and key != "lodging_nights"}

    if not plan.keep_hotel and lodging(before) != lodging(request):
        hotel = None
    # Meal windows are excluded: a new meal does not call for new attractions.
    old_days = {day.day: day.model_dump(exclude={"date", "meal_windows"}) for day in old_input.time_constraints.days}
    retune = (before.preferences != request.preferences or before.budget != request.budget)
    adaptable = [number for number, day in days.items() if number not in plan.fixed_days and (
        retune or old_days.get(number) != day.model_dump(exclude={"date", "meal_windows"}))]
    baseline = ItineraryBaseline(activities=activities, replacements=replacements, fixed_days=plan.fixed_days,
                                 adaptable_days=adaptable, hotel_id=hotel, keep_hotel=plan.keep_hotel,
                                 spending_target_vnd=raised_spending_target(
                                     itinerary, before, request, old_input, planning_input))
    # Assign through validation so the baseline is checked against this input.
    return PlanningInput.model_validate(planning_input.model_dump() | {"baseline": baseline.model_dump()})


MEAL_LABELS = {"breakfast": "bữa sáng", "lunch": "bữa trưa", "dinner": "bữa tối"}
SLOT_LABELS = {"morning": "buổi sáng", "afternoon": "buổi chiều", "evening": "buổi tối"}


UNNAMED_PLACE = "địa điểm đã chọn"  # Internal IDs never reach the user.


def _describe(key, planning_input, names):
    kind, _, rest = key.partition(":")
    if key == "budget":
        return f"giữ chi phí trong ngân sách {planning_input.budget.amount:,} VND".replace(",", ".")
    if key == "keep_hotel":
        return "giữ khách sạn hiện tại"
    if kind == "keep_day":
        return f"giữ nguyên ngày {rest}"
    if kind in {"keep", "replace"}:
        day, _, place_id = rest.partition(":")
        return f"{'giữ' if kind == 'keep' else 'thay'} {names.get(place_id, UNNAMED_PLACE)} trong ngày {day}"
    if kind == "must_visit":
        return f"ghé {names.get(rest, UNNAMED_PLACE)}"
    item = next((item for item in [*planning_input.visit_requirements, *planning_input.meal_requirements]
                 if item.requirement_id == key), None)
    if item is None:
        return None
    target = item.place_reference or item.taxonomy or getattr(item, "service_tag", None)
    if kind == "meal":
        days = f"ngày {item.first_day}" + (f"–{item.last_day}" if item.last_day not in (None, item.first_day) else "")
        parts = [MEAL_LABELS.get(item.role, "bữa ăn"), f"tại {target}" if target else None,
                 days if item.first_day else None,
                 f"từ {item.earliest_start}" if item.earliest_start else None,
                 f"xong trước {item.latest_end}" if item.latest_end else None]
    else:
        parts = [f"ghé {target}", f"trong {item.duration_minutes} phút" if item.duration_minutes else None,
                 f"ngày {item.day}" if item.day else None, SLOT_LABELS.get(item.time_slot),
                 f"từ {item.earliest_start}" if item.earliest_start else None,
                 f"bắt đầu muộn nhất {item.latest_start}" if item.latest_start else None,
                 f"xong trước {item.latest_end}" if item.latest_end else None]
    return " ".join(part for part in parts if part)


def _opening_note(key, planning_input):
    item = next((item for item in planning_input.visit_requirements if item.requirement_id == key), None)
    place = next((p for p in planning_input.candidate_places if item and p.place_id == item.place_id), None)
    day = next((d for d in planning_input.time_constraints.days if item and d.day == item.day), None)
    if place is None or day is None or place.always_open or not place.hours_known:
        return ""
    windows = opening_windows(place.opening_hours, day.date, always_open=place.always_open)
    hours = ", ".join(f"{a // 60:02d}:{a % 60:02d}–{b // 60:02d}:{b % 60:02d}" for a, b in windows)
    return f" Giờ mở cửa ngày {day.day}: {hours}." if hours else f" Địa điểm này đóng cửa ngày {day.day}."


def _replacement_already_kept(keys, planning_input, names):
    """Explain a swap whose new venue is already held on another day. None for any other conflict."""
    baseline = planning_input.baseline
    for item in baseline.replacements if baseline else ():
        target = item.with_place_id
        if target is None or target in planning_input.revisit_counts or not {target, item.place_id} <= names.keys():
            continue
        for held in baseline.activities:
            if held.place_id != target or held.keep is None or held.day == item.day:
                continue
            whole_day = held.day in baseline.fixed_days
            keep = f"keep_day:{held.day}" if whole_day else f"keep:{held.day}:{target}"
            if set(keys) == {f"must_visit:{target}", keep, f"replace:{item.day}:{item.place_id}"}:
                wish = f"giữ nguyên ngày {held.day}" if whole_day else "giữ địa điểm này ở đó"
                return (f"{names[target]} đã có ở ngày {held.day}, mà bạn muốn {wish}, nên chưa thể thay "
                        f"{names[item.place_id]} ở ngày {item.day}. Bạn muốn chọn điểm khác không?")
    return None


def conflict_explanation(planning_input, itinerary, names):
    """Name the requests that cannot hold together, from the solver's conflict diagnosis."""
    if planning_input is None or itinerary is None:
        return None
    prefix = "edit_conflict: "
    keys = [detail[len(prefix):] for detail in itinerary.diagnostics.unsatisfied_constraints if detail.startswith(prefix)]
    if reason := _replacement_already_kept(keys, planning_input, names):
        return reason
    described = [(key, text) for key in keys if (text := _describe(key, planning_input, names))]
    if not described:
        return None
    if len(described) == 1:
        key, text = described[0]
        return f"Không xếp được yêu cầu {text}." + _opening_note(key, planning_input)
    return "Các yêu cầu sau không thể cùng đáp ứng: " + "; ".join(text for _, text in described) + "."
