"""Recover structured requirements from legacy requests and recorded parser output."""
import re
from hashlib import sha256

from ai.planning.place_references import place_key
from shared.contracts import MealRequirement, PriceLimit, RequirementProvenance, RoomRequirement, TripRequest
from shared.taxonomy import TERMS


PRICE_LIMIT_TYPES = {
    "attraction_ticket_price_cap", "admission_price_cap", "meal_price_cap", "tour_price_cap", "price_cap",
}
PRICE_WORDS = ("price_cap", "cost_cap", "price_limit", "cost_limit")
MEAL_WORDS = {"breakfast": ("an sang", "breakfast"), "lunch": ("an trua", "lunch"),
              "dinner": ("an toi", "dinner")}
CAP = re.compile(r"(toi da|khong qua|khong vuot qua|duoi|at most|under|<=|<)\s*"
                 r"(\d+(?:[., ]\d{3})*)(?:\s*)(vnd|dong|nghin|ngan|k)\b")
HARD_WORDS = ("bat buoc", "phai ", "must ", "required")
ADMISSION_WORDS = ("gia ve", "ticket", "admission")
ROOM_NIGHT = re.compile(
    r"(?:khach san )?(?P<vi_rooms>[1-9]\d*) phong (?:trong )?(?P<vi_nights>[1-9]\d*) dem"
    r"|(?:hotel )?(?P<en_rooms>[1-9]\d*) rooms? for (?P<en_nights>[1-9]\d*) nights?"
)
ROOM_NIGHT_HINT = re.compile(
    r"\b(?:\d+|mot|hai|ba|bon|nam|one|two|three|four|five)\s+(?:rooms?|phong|nights?|dem)\b"
    r"|\b(?:room count|so phong|number of rooms|so dem|number of nights)\b"
)
ROOM_CLARIFICATION = "lodging_requirement_needs_clarification"


def legacy_room_nights(constraint):
    """Only the complete, exact legacy booking clause can establish counts."""
    if constraint.type != "lodging_requirement" or not constraint.is_hard:
        return None
    match = ROOM_NIGHT.fullmatch(place_key(constraint.description))
    if match:
        return (int(match["vi_rooms"] or match["en_rooms"]),
                int(match["vi_nights"] or match["en_nights"]))
    return None


def room_booking_clauses(request):
    return [legacy_room_nights(item) for item in request.additional_constraints
            if item.type == "lodging_requirement" and item.is_hard
            and ROOM_NIGHT_HINT.search(place_key(item.description))]


def _room_booking(request):
    clauses = room_booking_clauses(request)
    if not clauses or None in clauses or len(set(clauses)) != 1:
        return None
    rooms, nights = clauses[0]
    trip = request.trip
    if trip.lodging_required is False or trip.lodging_nights != nights:
        return None
    if trip.duration_days is not None and nights >= trip.duration_days:
        return None
    travelers = request.travelers
    if travelers.adults is not None and travelers.children is not None:
        if rooms > travelers.adults + travelers.children:
            return None
    return rooms, nights


def unresolved_room_booking(request):
    if not room_booking_clauses(request):
        return False
    booking = _room_booking(request)
    requirement = request.trip.room_requirement
    if not booking or requirement is None:
        return True
    rooms = requirement.room_count or len(requirement.occupancies)
    travelers = request.travelers
    return (rooms != booking[0] or
            travelers.adults is not None and travelers.children is not None
            and not requirement.fits_party(travelers.adults + travelers.children))


def is_price_limit(constraint):
    kind = constraint.type.casefold()
    return kind in PRICE_LIMIT_TYPES or any(word in kind for word in PRICE_WORDS)


def _legacy_id(constraint):
    digest = sha256(constraint.description.encode("utf-8")).hexdigest()[:12]
    return f"legacy-price-{constraint.type}-{digest}"


def _price_clauses(text):
    for sentence in re.split(r"(?<!\d)[.!?\n]+|\.(?=\s)", text):
        line = place_key(sentence)
        if CAP.search(line) and any(word in line for word in ADMISSION_WORDS):
            yield line, sentence.strip()


def _legacy_caps(request, text):
    for constraint in request.additional_constraints:
        if not is_price_limit(constraint):
            continue
        description = place_key(constraint.description)
        targets = [tag for tag, (vi, en, aliases) in TERMS.items()
                   if any(re.search(rf"\b{re.escape(place_key(word))}\b", description)
                          for word in (vi, en, *aliases))]
        target = targets[0] if len(targets) == 1 else None
        line, evidence = next((
            (line, evidence) for line, evidence in _price_clauses(text)
            if not target or any(place_key(word) in line for word in TERMS[target][:2])
        ), (description, constraint.description))
        match = CAP.search(description) or CAP.search(line)
        if not match or not any(word in line for word in ("nguoi", "per person")):
            continue
        references = [ref for ref in request.destination.must_visit if place_key(ref) in line]
        if not (target or len(references) == 1) or not any(
                word in f"{description} {line}" for word in ADMISSION_WORDS):
            continue
        # Legacy descriptions often omit the quantifier. Only infer it from the
        # request or from a single expressly named target.
        all_targets = bool(re.search(r"\b(tat ca|all|every)\b", line) or target and
                           re.search(rf"\bmoi {re.escape(place_key(TERMS[target][0]))}\b", line))
        count = re.search(r"\b(it nhat|at least)\s+(mot|one|\d+)\b", line)
        if not (count or all_targets or len(references) == 1):
            continue
        amount = int(re.sub(r"\D", "", match[2])) * (1000 if match[3] in {"nghin", "ngan", "k"} else 1)
        yield PriceLimit(
            id=_legacy_id(constraint),
            taxonomy=target, place_reference=references[0] if len(references) == 1 else None,
            service_scope="admission", amount=amount, currency="VND", unit="VND_PER_PERSON_VISIT",
            comparison="lt" if match[1] in {"duoi", "under", "<"} else "lte",
            quantifier="all" if all_targets else "at_least",
            minimum_count=int(count[2]) if count and count[2].isdigit() else 1,
            is_hard=constraint.is_hard, provenance=RequirementProvenance(source="user", evidence=evidence),
        )


def legacy_meal_clauses(request, text):
    for sentence in re.split(r"[.!?\n]+", text):
        line = place_key(sentence)
        if not any(marker in line for marker in HARD_WORDS):
            continue
        for role, aliases in MEAL_WORDS.items():
            if not any(alias in line for alias in aliases):
                continue
            refs = [ref for ref in request.destination.must_visit if place_key(ref) in line]
            # A date or recurrence needs a typed parser decision.
            if len(refs) == 1 and not re.search(r"\b(ngay|day|moi ngay|every)\b", line):
                yield MealRequirement(
                    role=role, place_reference=refs[0], is_hard=True,
                    provenance=RequirementProvenance(source="user", evidence=sentence.strip()),
                ), sentence.strip()
            else:
                yield None, sentence.strip()


def normalize_requirement_intent(request: TripRequest, content=None, *, explicit=()):
    text = request.meta.raw_prompt if content is None else content
    explicit = set(explicit)
    sources = dict(request.meta.field_sources)
    # A clear is authoritative for the saved turn. A later unparsed mandatory
    # clause needs its own decision, even if the collection was previously empty.
    if content is not None and content != request.meta.raw_prompt:
        if ("meal_requirements" not in explicit and not request.meal_requirements
                and list(legacy_meal_clauses(request, content))):
            sources.pop("meal_requirements", None)
        if ("price_limits" not in explicit and not request.price_limits
                and any(any(marker in line for marker in HARD_WORDS) for line, _ in _price_clauses(content))):
            sources.pop("price_limits", None)
    explicit |= sources.keys()
    changes = {}
    if request.trip.room_requirement is None and (booking := _room_booking(request)):
        changes["trip"] = request.trip.model_copy(update={
            "room_requirement": RoomRequirement(room_count=booking[0]),
        })
        sources["trip.room_requirement"] = "user"
    if sources != request.meta.field_sources:
        changes["meta"] = request.meta.model_copy(update={"field_sources": sources})
    if not request.price_limits and "price_limits" not in explicit:
        limits = list(_legacy_caps(request, text))
        if limits:
            changes["price_limits"] = limits
    if not request.meal_requirements and "meal_requirements" not in explicit:
        recovered = {clause: item for item, clause in legacy_meal_clauses(request, text) if item}
        if recovered:
            changes["meal_requirements"] = list(recovered.values())
    return request.model_copy(update=changes) if changes else request


def unresolved_requirements(request):
    if unresolved_room_booking(request):
        return ROOM_CLARIFICATION
    sources = request.meta.field_sources
    if request.price_limits or sources.get("price_limits") != "user":
        legacy_prices = [item for item in request.additional_constraints if item.is_hard and is_price_limit(item)]
        hard_caps = [limit for limit in request.price_limits if limit.is_hard]
        if any(not any(cap.id == _legacy_id(item) or
                       place_key(item.description) in place_key(cap.provenance.evidence)
                       for cap in hard_caps) for item in legacy_prices):
            return "price_limit_needs_clarification"
        if any(any(marker in line for marker in HARD_WORDS) and not any(
                place_key(cap.provenance.evidence) in line for cap in hard_caps
        ) for line, _ in _price_clauses(request.meta.raw_prompt)):
            return "price_limit_needs_clarification"
    if request.meal_requirements or sources.get("meal_requirements") != "user":
        for meal, clause in legacy_meal_clauses(request, request.meta.raw_prompt):
            if not any(item.is_hard and (
                (meal and item.role == meal.role and item.place_reference and
                 place_key(item.place_reference) == place_key(meal.place_reference))
                or place_key(item.provenance.evidence) in place_key(clause)
            ) for item in request.meal_requirements):
                return "meal_requirement_needs_clarification"
    return None
