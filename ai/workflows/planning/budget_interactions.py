"""Project confirmed Agent C evidence into questions and validate typed replies."""
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from ai.agents.budget.hotel_prices import HOTEL_RATE_VERSION
from ai.agents.budget.contracts import Unit, confirmed_lodging_nights
from ai.agents.budget.prices import needs_boat_transit, profile, requires_shared_purchase, resolve_published_price
from ai.agents.budget.price_rules import price_rules
from ai.planning.constraints import map_only

from ai.workflows.planning.dependency_invalidation import fingerprint
from ai.schemas.interaction_contracts import (
    ApproveScope, ConfirmAccommodationNights, ConfirmIdentity, ConfirmPriceFacts, ConfirmRequestPatch,
    Decline, FactProvenance, InteractionOption, InteractionQuestion, PriceEvidence,
    ReferenceEvidence, RequiredCostEvidence, RouteReason, ScopeEvidence, Unknown,
)
from ai.workflows.planning.interaction_policy import QuestionOpportunity, confirmed_overrun
from ai.planning.place_references import match_place_references, place_key, required_place_references
from shared.contracts import CHILD_AGES_FIELD, RoomRequirement, TripRequest


@dataclass(frozen=True)
class QuestionDraft:
    prompt: str
    question: InteractionQuestion
    opportunity: QuestionOpportunity


_PRICE_FIELDS = {
    "conditions_confirmed": "điều kiện áp dụng biểu giá",
    "service_scope": "dịch vụ sẽ sử dụng",
    "rate_index": "mức giá trong biểu phí",
    "room_occupancies": "số khách trong từng phòng",
    "actual_attendees": "số khách thực tế sử dụng dịch vụ",
    "pass_purchase": "vé dùng chung đã mua",
    "children_ages": "tuổi của từng trẻ trong đoàn",
    "actual_riders": "số khách trên thuyền",
    "actual_riders_on_boat": "số khách thực tế trên thuyền",
    "boat_capacity": "sức chứa mỗi thuyền",
    "boat_count": "số thuyền",
    "selected_paid_monuments": "số di tích mua vé riêng",
    "ticket_kind": "loại vé",
    "eligible_audience": "điều kiện đối tượng",
    "tariff_confirmed": "xác nhận biểu phí",
    "service_kind": "loại dịch vụ",
    "booking_total_vnd": "tổng chi phí đặt dịch vụ",
    "route": "tuyến dịch vụ",
    "pier": "bến",
}
_BUDGET_FIELDS = ["budget.amount", "budget.max_overrun_percent"]
CHILD_AGES_PENDING_REPLY = "Mình đang chờ bạn xác nhận ở câu hỏi về vé đã gửi."
_ROOM_FIELD = "trip.room_requirement"
_COUNTS = {"actual_attendees", "actual_riders", "actual_riders_on_boat", "boat_capacity",
           "boat_count", "selected_paid_monuments", "booking_total_vnd"}
_BOOLEANS = {"eligible_audience", "tariff_confirmed"}
_TEXT = {"ticket_kind", "service_kind", "route", "pier"}
_GARDEN_TICKET_CONDITIONS = (
    "Một lượt ngắm cảnh/chụp ảnh cơ bản của người lớn, tách thuê đồ, đồ uống gọi thêm và xe đưa đón."
)


def draft_question(workflow_id, revision, issue, evidence, fields, reason, prompt, *, basis, options=(),
                   required=True, current_values=None, allow_decline=True):
    key = fingerprint((issue, basis, evidence, fields))
    identifier = uuid5(NAMESPACE_URL, f"travelio:{workflow_id}:{revision}:{key}")
    choices = list(options)
    if allow_decline:
        choices.append(InteractionOption(option_id="decline", label="Giữ nguyên", action=Decline()))
    choices.append(InteractionOption(option_id="unknown", label="Chưa biết", action=Unknown()))
    question = InteractionQuestion(
        question_id=identifier, input_revision=revision, dependency_fingerprint=key,
        issue=issue, evidence=evidence, fields=fields, options=choices, current_values=current_values or {},
    )
    return QuestionDraft(prompt, question, QuestionOpportunity(basis=key, reason=reason, required=required))


def price_context_key(request, times, destination):
    trip = request.trip.model_copy(update={"room_requirement": None})
    return fingerprint((trip, request.travelers, times, destination.selected_region))


def standalone_ticket_questions(workflow_id, revision, evaluation, data):
    context = price_context_key(data.request, data.time_constraints, data.destination)
    fields = ["conditions_confirmed", "rate_index", "service_scope"]
    for item in evaluation.places:
        published = item.published_price
        prior = item.price_selection
        if not item.must_visit or not requires_shared_purchase(item) or published is None or prior is None:
            continue
        candidate = item.candidate
        _, role, unit = profile(candidate.category, candidate.types, candidate.name, published=published)
        tariff = fingerprint(published)
        options, scopes, indexes = [], set(), []
        for index, rate in enumerate(published.resolution.conditional_rates):
            scope = rate.get("service_scope")
            if not isinstance(scope, str):
                continue
            selection = {"service_scope": scope, "rate_index": index, "conditions_confirmed": True}
            resolved = resolve_published_price(
                published, item.place_id, role, unit, prior.model_copy(update=selection | {"pass_purchase": None}),
                data.request.travelers.children, evaluation.trip_budget.party_size, required=True,
            )
            if resolved.price_min is None or requires_shared_purchase(resolved):
                continue
            scopes.add(scope)
            indexes.append(index)
            options.append(InteractionOption(
                option_id=f"standalone_ticket_{index}",
                label=f"Xác nhận dùng vé riêng {resolved.price_min:,}–{resolved.price_max:,} VND "
                      f"({' '.join(resolved.conditions)})",
                action=ConfirmPriceFacts(place_id=item.place_id, tariff_fingerprint=tariff, selection=selection),
            ))
        if options:
            yield draft_question(
                workflow_id, revision, "PRICE_FACTS",
                PriceEvidence(place_id=item.place_id, tariff_fingerprint=tariff, fact_keys=fields,
                              service_scopes=sorted(scopes), rate_indexes=indexes,
                              party_size=evaluation.trip_budget.party_size),
                fields, RouteReason.REQUIRED_PRICE_FACTS,
                f"{candidate.name} có vé chung. Bạn có đáp ứng điều kiện của một biểu giá vé riêng bên dưới không?",
                basis=context, options=options,
            )


def budget_questions(workflow_id, revision, evaluation, data, *, child_ages_asked=False, shared_purchase_limit=False):
    drafts = []
    cost = evaluation.required_cost
    if confirmed_overrun(cost):
        basis = "cho cả đoàn" if cost.basis == "GROUP" else "cho mỗi người"
        prompt = (f"Chi phí tối thiểu đã xác nhận {basis} là {cost.confirmed_min_vnd} VND, "
                  f"vượt mức được phép {cost.allowed_vnd} VND. Bạn muốn điều chỉnh ngân sách hay giữ nguyên?")
        drafts.append(draft_question(
            workflow_id, revision, "BUDGET_CONFLICT", RequiredCostEvidence(assessment=cost),
            _BUDGET_FIELDS, RouteReason.REQUIRED_COST_CONFLICT, prompt, basis=data.request.budget,
            current_values={"budget.amount": data.request.budget.amount,
                            "budget.max_overrun_percent": data.request.budget.max_overrun_percent},
        ))
    places = {place.place_id: place for place in evaluation.places}
    required_price_ids = {
        place_id for diagnostic in evaluation.diagnostics
        if diagnostic.required and diagnostic.code == "PRICE_UNAVAILABLE"
        for place_id in diagnostic.place_ids
    }
    context = price_context_key(data.request, data.time_constraints, data.destination)
    budget = evaluation.trip_budget
    if data.confirmed_nights and budget.party_size and budget.preference.room_allocation_unclear:
        drafts.append(draft_question(
            workflow_id, revision, "REQUIRED_AVAILABILITY", ReferenceEvidence(reference=_ROOM_FIELD),
            [_ROOM_FIELD], RouteReason.REQUIRED_PRICE_FACTS,
            f"Bạn muốn chia {budget.party_size} khách vào từng phòng như thế nào?",
            basis=(context, budget.preference.room_requirement, data.request.trip.lodging_preferences),
            current_values={_ROOM_FIELD: data.request.trip.model_dump(mode="json").get("room_requirement")},
            allow_decline=False,
        ))
    asked_nights = False
    for diagnostic in evaluation.diagnostics:
        if (
            not asked_nights and diagnostic.required and diagnostic.role == "night"
            and (diagnostic.code == "MISSING_CANDIDATES" or "lodging_inventory" in diagnostic.facts_to_confirm)
            and data.confirmed_nights is None and len(data.time_constraints.days) > 1
        ):
            asked_nights = True
            drafts.append(draft_question(
                workflow_id, revision, "REQUIRED_AVAILABILITY", ReferenceEvidence(reference="accommodation_nights"),
                ["accommodation_nights"], RouteReason.REQUIRED_AVAILABILITY,
                "Bạn cần Travelio tìm chỗ ở cho bao nhiêu đêm?",
                options=[InteractionOption(option_id="self_arranged", label="Tôi tự lo chỗ ở",
                                           action=ConfirmAccommodationNights(nights=0))],
                basis=context, current_values={"accommodation_nights": None},
            ))
        if diagnostic.code != "PRICE_UNAVAILABLE" or len(diagnostic.place_ids) != 1:
            continue
        place = places.get(diagnostic.place_ids[0])
        if (place is None or place.published_price is None
                or place.published_price.normalization_version == HOTEL_RATE_VERSION):
            continue
        if needs_boat_transit(place):
            continue  # The engine cannot schedule it, so a price answer would not help.
        if map_only(place.candidate) or (not diagnostic.required and place.candidate.location.road_access
                                          and requires_shared_purchase(place)):
            continue
        if not diagnostic.required and (price_rules().place(place.place_id, place.published_price).block
                                        or diagnostic.role == "meal" and place.candidate.supported_meals == []):
            continue
        fact_keys = _PRICE_FIELDS.keys() & set(diagnostic.facts_to_confirm)
        travelers = data.request.travelers
        conditional = place.published_price.resolution.conditional_rates
        shared_option = _pass_option(place, places.values()) if 'pass_purchase' in fact_keys else None
        age_required = "children_ages" in fact_keys and "published_child_ages_required" in place.warnings
        ask_age = (age_required and not child_ages_asked and place.place_id in required_price_ids
                   and data.request.should_ask(CHILD_AGES_FIELD)
                   and not (shared_purchase_limit and requires_shared_purchase(place)))
        if ask_age:
            fact_keys = {"children_ages"}
            shared_option = None
        else:
            if age_required and (shared_option is None or shared_purchase_limit):
                continue
            fact_keys.discard('children_ages')
            # A catalog omission cannot be answered by choosing an invented tariff.
            if 'rate_index' in fact_keys and not conditional:
                if shared_option is None:
                    continue
                fact_keys.discard('rate_index')
            if ("tariff_audience" in diagnostic.facts_to_confirm and travelers.children is not None
                    and len(travelers.children_ages) == travelers.children
                    and diagnostic.role == 'meal' and place.published_price.default_rate.unit == Unit.MEAL):
                # Known ages do not establish which guests use the quoted meal service.
                fact_keys.update({'actual_attendees', 'conditions_confirmed', 'service_scope'})
        if shared_option:
            fact_keys.update({"service_scope", "conditions_confirmed"})
        else:
            fact_keys.discard("pass_purchase")
        if not fact_keys:
            continue
        if "conditions_confirmed" in fact_keys:
            fact_keys.add("service_scope")
        fields = sorted(CHILD_AGES_FIELD if key == "children_ages" else key for key in fact_keys)
        tariff = fingerprint(place.published_price)
        choices = []
        if "conditions_confirmed" in fact_keys:
            selection = {"conditions_confirmed": True,
                         "service_scope": place.published_price.default_rate.service_scope}
            label = "Xác nhận đáp ứng điều kiện"
            if 'actual_attendees' in fact_keys and budget.party_size:
                payers = travelers.meal_payers if diagnostic.role == 'meal' else budget.party_size
                selection['calculation_inputs'] = {'actual_attendees': payers}
                label = (f"Áp dụng mức giá này cho cả {payers} khách" if payers == budget.party_size
                         else f"Áp dụng mức giá này cho {payers} khách tính suất ăn")
            choices.append(InteractionOption(
                option_id="confirm_conditions", label=label,
                action=ConfirmPriceFacts(place_id=place.place_id, tariff_fingerprint=tariff,
                                         selection=selection),
            ))
        if shared_option:
            choices.append(shared_option)
        labels = ", ".join(_PRICE_FIELDS[key] for key in sorted(fact_keys))
        conditions = place.published_price.default_rate.conditions
        scopes = sorted({scope for rate in conditional if isinstance(scope := rate.get("service_scope"), str)}
                        | {place.published_price.default_rate.service_scope})
        garden_ticket = (
            scopes == ["scenic_garden_admission"] and not conditional
            and "service_scope" in fact_keys and fact_keys <= {"service_scope", "rate_index"}
        )
        name = place.candidate.name
        if garden_ticket:
            prompt = f"Bạn muốn dùng vé tham quan cơ bản tại {name} chứ?"
            if conditions in {_GARDEN_TICKET_CONDITIONS,
                              _GARDEN_TICKET_CONDITIONS + " Chỉ cộng một lần cho cùng vé và cùng khách."}:
                conditions = "Vé dành cho người lớn, gồm ngắm cảnh và chụp ảnh. Thuê đồ, đồ uống và xe đưa đón tính riêng."
        elif fields == [CHILD_AGES_FIELD]:
            prompt = (f"Biểu giá tại {name} có mức vé theo độ tuổi. "
                      "Để tính tiền vé, bạn cho mình biết tuổi của từng trẻ trong đoàn được không?")
        else:
            prompt = f"Để tính chi phí tại {name}, bạn cho mình biết {labels} được không?"
        if conditions and fact_keys != {"children_ages"}:
            prompt += f"\n{conditions}"
        drafts.append(draft_question(
            workflow_id, revision, "PRICE_FACTS",
            PriceEvidence(place_id=place.place_id, tariff_fingerprint=tariff, fact_keys=sorted(fact_keys),
                          service_scopes=scopes, rate_indexes=list(range(len(conditional))),
                          party_size=evaluation.trip_budget.party_size),
            fields, RouteReason.REQUIRED_PRICE_FACTS if diagnostic.required else RouteReason.PRICED_ALTERNATIVE,
            prompt, basis=context, options=choices, required=diagnostic.required, allow_decline=not garden_ticket,
            current_values={CHILD_AGES_FIELD: data.request.travelers.children_ages}
            if "children_ages" in fact_keys else None,
        ))
    return drafts


def hotel_price_context(context, nights, budget):
    return fingerprint((context, nights, budget.scope, budget.includes, budget.excludes))


def _pass_option(place, evaluated):
    price = place.published_price
    rate = price.default_rate
    product = place.shared_product_key
    if (not product or not rate.price_status.startswith("VERIFIED_") or not rate.source_urls
        or not rate.unit.startswith("VND_PER_PERSON_") or rate.min_vnd is None or rate.max_vnd is None):
        return None
    matching = [other.place_id for other in evaluated if other.shared_product_key == product
                and other.published_price is not None and other.published_price.default_rate == rate]
    if len(matching) < 2:
        return None
    source = rate.source_urls[0]
    selection = {
        "conditions_confirmed": True, "service_scope": rate.service_scope,
        "pass_purchase": {"min": rate.min_vnd, "max": rate.max_vnd,
                          "product_key": product, "covered_place_ids": sorted(matching), "source": source},
    }
    return InteractionOption(
        option_id="confirm_shared_pass", label="Xác nhận đã mua vé dùng chung theo biểu giá công bố",
        action=ConfirmPriceFacts(place_id=place.place_id, tariff_fingerprint=fingerprint(price), selection=selection),
    )


def identity_question(workflow_id, revision, reference, ids, places, *, basis, can_lookup=False):
    candidates = {place.place_id: place for place in places}
    options = [
        InteractionOption(option_id=identifier, label=candidates[identifier].name,
                          action=ConfirmIdentity(reference=reference, place_id=identifier))
        for identifier in sorted(set(ids) & candidates.keys())
    ]
    if not options and can_lookup:
        return None
    prompt = (f"Bạn muốn ghé địa điểm nào cho yêu cầu “{reference}”?" if options else
              f"Chưa xác định được địa điểm bắt buộc “{reference}”. Bạn có thể gửi tên đầy đủ hoặc mã địa điểm.")
    return draft_question(
        workflow_id, revision, "MUST_VISIT_IDENTITY",
        ReferenceEvidence(reference=reference, match_ids=[option.option_id for option in options]),
        ["destination.must_visit"], RouteReason.MUST_VISIT_RESOLUTION,
        prompt, basis=basis, options=options,
    )


def scope_question(workflow_id, revision, evidence: ScopeEvidence, *, basis):
    from ai.agents.destination.catalog import AREA_CITIES

    choices = [InteractionOption(option_id="approve_scope", label="Đồng ý mở rộng",
                                 action=ApproveScope(area_ids=evidence.proposed_area_ids))]
    names = ", ".join(AREA_CITIES.get(key, key) for key in evidence.proposed_area_ids)
    return draft_question(
        workflow_id, revision, "SEARCH_SCOPE", evidence, ["approved_subarea_ids"], RouteReason.SCOPE_APPROVAL,
        f"Bạn có đồng ý tìm thêm địa điểm ở {names} và giữ nguyên điểm đến đã chọn không?",
        basis=basis, options=choices,
    )


def must_visit_conflict_question(workflow_id, revision, reference, request, *, avoid_references=()):
    fields = []
    choices = []
    for field, label in (("avoid_places", "Giữ trong danh sách ghé"), ("must_visit", "Giữ trong danh sách tránh")):
        current = getattr(request.destination, field)
        conflicting_keys = {place_key(item) for item in (avoid_references if field == "avoid_places"
                                                        and avoid_references else (reference,))}
        retained = [item for item in current if place_key(item) not in conflicting_keys]
        if retained != current:
            path = f"destination.{field}"
            fields.append(path)
            choices.append(InteractionOption(
                option_id=field, label=label, action=ConfirmRequestPatch(changes=[
                    {"field": path, "previous": current, "value": retained},
                ]),
            ))
    if not fields:
        return None
    return draft_question(
        workflow_id, revision, "MUST_VISIT_CONFLICT",
        ReferenceEvidence(reference=reference, avoid_references=list(avoid_references)),
        fields, RouteReason.MUST_VISIT_RESOLUTION,
        f"“{reference}” xuất hiện trong ràng buộc ghé hoặc tránh đang xung đột. Bạn muốn giữ yêu cầu nào?",
        basis=request.destination, options=choices,
    )


def apply_budget_answer(answer, issued, data, evaluation, facts, answer_id):
    answer.validate_for(issued)
    action = answer.action
    request = data.request
    if isinstance(action, (Decline, Unknown)):
        return request, facts
    facts = facts.model_copy(deep=True)
    context = price_context_key(request, data.time_constraints, data.destination)
    provenance = FactProvenance(question_id=issued.question_id, answer_id=answer_id,
                                dependency_fingerprint=context)
    if isinstance(action, ConfirmRequestPatch):
        approved = set(issued.fields)
        seen = set()
        values = request.model_dump()
        for change in action.changes:
            if change.field not in approved or change.field in seen:
                raise ValueError("request patch includes a field outside the issued question")
            seen.add(change.field)
            owner, key = change.field.split(".")
            budget_change = owner == "budget" and change.field in _BUDGET_FIELDS
            visit_change = issued.issue == "MUST_VISIT_CONFLICT" and answer.option_id is not None and (
                owner == "destination" and key in {"must_visit", "avoid_places"})
            age_change = issued.issue == "PRICE_FACTS" and change.field == CHILD_AGES_FIELD
            room_change = (issued.issue == "REQUIRED_AVAILABILITY" and change.field == _ROOM_FIELD
                           and isinstance(issued.evidence, ReferenceEvidence) and issued.evidence.reference == _ROOM_FIELD)
            if room_change:
                room = RoomRequirement.model_validate(change.value)
                if (request.trip.model_dump(mode="json").get("room_requirement") != change.previous
                        or not room.fits_party(evaluation.trip_budget.party_size)):
                    raise ValueError("Room allocation must cover the current trip party")
                values[owner][key] = room.model_dump()
                values["meta"]["field_sources"][change.field] = "user"
                values["meta"]["field_confidences"].pop(change.field, None)
                values["meta"].setdefault("field_decisions", {})[change.field] = "SPECIFIED"
                continue
            if (not (budget_change or visit_change or age_change) or values[owner][key] != change.previous
                or (budget_change and type(change.value) not in (int, float))):
                raise ValueError("request patch differs from the issued budget basis")
            if age_change and (
                not isinstance(change.value, list) or len(change.value) != request.travelers.children
                or any(type(age) is not int or not 0 <= age <= 120 for age in change.value)
            ):
                raise ValueError("ages must cover the children in the trip party")
            values[owner][key] = change.value
            values["meta"]["field_sources"][change.field] = "user"
            values["meta"]["field_confidences"].pop(change.field, None)
            values["meta"].setdefault("field_decisions", {})[change.field] = "SPECIFIED"
        return TripRequest.model_validate(values), facts
    if isinstance(action, ConfirmIdentity):
        if (action.reference not in required_place_references(request)
            or action.place_id not in {place.place_id for place in data.places}):
            raise ValueError("place is outside the requested reference or active pool")
        facts.must_visit_resolutions[action.reference] = action.place_id
        facts.must_visit_place_ids = sorted(set(facts.must_visit_resolutions.values()))
        facts.provenance[f"identity:{action.reference}"] = provenance
        return request, facts
    if isinstance(action, ConfirmAccommodationNights):
        if "accommodation_nights" not in issued.fields or action.nights >= len(data.time_constraints.days):
            raise ValueError("nights must fit the issued question and trip dates")
        facts.accommodation_nights = action.nights
        facts.provenance["accommodation_nights"] = provenance
        return request, facts
    if not isinstance(action, ConfirmPriceFacts) or not isinstance(issued.evidence, PriceEvidence):
        raise ValueError("action is outside the budget question")
    evidence = issued.evidence
    place = next((item for item in evaluation.places if item.place_id == action.place_id), None)
    if (action.place_id != evidence.place_id or action.tariff_fingerprint != evidence.tariff_fingerprint
        or place is None or place.published_price is None or fingerprint(place.published_price) != action.tariff_fingerprint):
        raise ValueError("price confirmation no longer matches the tariff")
    if place.published_price.normalization_version == HOTEL_RATE_VERSION:
        provenance.dependency_fingerprint = hotel_price_context(context, data.confirmed_nights, request.budget)
    selection = action.selection
    selected_fields = selection.model_dump(exclude_defaults=True, exclude_none=True)
    calculations = selected_fields.pop("calculation_inputs", {})
    if not selected_fields and not calculations:
        raise ValueError("price answer must confirm at least one issued fact")
    if not set(selected_fields).union(calculations) <= set(evidence.fact_keys):
        raise ValueError("price facts include fields outside the issued question")
    rates = [place.published_price.default_rate.model_dump(), *place.published_price.resolution.conditional_rates]
    if selection.service_scope is not None and selection.service_scope not in {
        rate.get("service_scope") for rate in rates
    }:
        raise ValueError("service was not present in the issued tariff")
    if selection.rate_index is not None and selection.rate_index >= len(rates) - 1:
        raise ValueError("rate index is outside the conditional tariff")
    party_size = evaluation.trip_budget.party_size
    if selection.room_occupancies and sum(selection.room_occupancies) != party_size:
        raise ValueError("room occupancy differs from the trip party")
    attendees = calculations.get("actual_attendees")
    if attendees is not None and (type(attendees) is not int or party_size is None or not 0 < attendees <= party_size):
        raise ValueError("attendance must be within the trip party")
    for field, value in calculations.items():
        valid = ((field in _COUNTS and type(value) is int and 0 < value <= 2**63 - 1)
                 or (field in _BOOLEANS and type(value) is bool)
                 or (field in _TEXT and isinstance(value, str) and bool(value.strip())))
        if not valid or (field in {"actual_riders", "actual_riders_on_boat"} and (
            party_size is None or value > party_size
        )):
            raise ValueError("calculation input is outside the issued domain")
    if selection.pass_purchase:
        option = _pass_option(place, evaluation.places)
        if answer.option_id is None or option is None or option.action != action:
            raise ValueError("shared pass must match an issued catalog option")
        for place_id in selection.pass_purchase.covered_place_ids:
            facts.price_selections[place_id] = selection
            facts.provenance[f"price:{place_id}"] = provenance
            covered = next(item for item in evaluation.places if item.place_id == place_id)
            facts.price_tariff_fingerprints[place_id] = fingerprint(covered.published_price)
        return request, facts
    previous = facts.price_selections.get(action.place_id)
    values = previous.model_dump() if previous else {}
    values.update(selected_fields)
    if answer.option_id and answer.option_id.startswith("standalone_ticket_"):
        values["pass_purchase"] = None
    if calculations:
        values["calculation_inputs"] = (previous.calculation_inputs if previous else {}) | calculations
    facts.price_selections[action.place_id] = type(selection).model_validate(values)
    facts.price_tariff_fingerprints[action.place_id] = action.tariff_fingerprint
    facts.provenance[f"price:{action.place_id}"] = provenance
    return request, facts


def effective_budget_facts(facts, request, times, destination, places):
    ids = {place.place_id for place in places}
    context = price_context_key(request, times, destination)
    nights_receipt = facts.provenance.get("accommodation_nights")
    nights = facts.accommodation_nights if nights_receipt and nights_receipt.dependency_fingerprint == context else None
    confirmed = confirmed_lodging_nights(request.trip, nights, trip_days=len(times.days))
    hotel_context = hotel_price_context(context, confirmed, request.budget)
    hotels = {place.place_id for place in places if place.category == "hotel"}
    prices = {identifier: selection for identifier, selection in facts.price_selections.items()
              if identifier in ids and (receipt := facts.provenance.get(f"price:{identifier}"))
              and (receipt.dependency_fingerprint == context or
                   identifier in hotels and receipt.dependency_fingerprint == hotel_context)}
    matches = match_place_references(required_place_references(request), places)
    resolved = {ref: ids[0] if len(ids) == 1 else None for ref, ids in matches.items()}
    resolved.update({ref: identifier for ref, identifier in facts.must_visit_resolutions.items()
                     if ref in matches and identifier in matches[ref]})
    return {
        "price_selections": prices,
        "accommodation_nights": nights,
        "must_visit_place_ids": sorted({identifier for identifier in resolved.values() if identifier}),
        "must_visit_resolutions": resolved,
    }


def discard_stale_price_facts(facts, evaluation, active_selections):
    """Scope price confirmations to the actual tariffs returned by the catalog."""
    tariffs = {item.place_id: fingerprint(item.published_price) for item in evaluation.places if item.published_price}
    stale = {identifier for identifier in active_selections
             if identifier not in tariffs or facts.price_tariff_fingerprints.get(identifier) != tariffs[identifier]}
    for identifier in list(stale):
        selection = facts.price_selections[identifier]
        if selection.pass_purchase:
            stale.update(selection.pass_purchase.covered_place_ids)
    for identifier in stale:
        facts.price_selections.pop(identifier, None)
        facts.price_tariff_fingerprints.pop(identifier, None)
        facts.provenance.pop(f"price:{identifier}", None)
    return sorted(stale)
