"""Read the editable Markdown source, then project only selected B/C records."""
from dataclasses import dataclass
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4

from pydantic import Field, StrictInt
from shared.contracts import (Clock, CurrencyCostRange, Model, OpeningHours, PlanningHotel,
                              PlanningInput, PlanningPlace, SolverConfig, TimeConstraints, Weights, clock_minutes)
from ai.planning.configuration import default_solver_config, default_weights
from ai.planning.constraints import (CAFE_TYPES, DINING_TYPES, MEALS, VIRTUAL_END, VIRTUAL_START)
from ai.planning.utils.travel_matrix import build_matrices

DEFAULT_MOCK = Path(__file__).with_name("mock_planing_engine.md")


class MockPlace(Model):
    place_id: str
    name: str
    category: str
    place: PlanningPlace
    score_budget: float | None


class RunOptions(Model):
    days: StrictInt = Field(ge=1)
    start_date: date = date(2026, 12, 14)
    day_start: Clock = "08:00"
    day_end: Clock = "21:00"
    daily_windows: list[tuple[Clock, Clock]] = Field(default_factory=list)
    budget: StrictInt | None = Field(default=None, ge=0)
    meals: list[str] = Field(default_factory=list)
    nights: StrictInt | None = Field(default=None, ge=0)
    target_activities_per_day: StrictInt | None = Field(default=None, ge=0)
    solver_config: SolverConfig = Field(default_factory=default_solver_config)
    weights: Weights = Field(default_factory=default_weights)

    @property
    def stay_nights(self):
        return self.days-1 if self.nights is None else self.nights

    def validate_for(self, selected):
        windows = self.daily_windows or [(self.day_start, self.day_end)] * self.days
        if len(windows) != self.days or any(clock_minutes(a) >= clock_minutes(b) for a, b in windows):
            raise ValueError("Each day needs an ordered, nonempty activity window")
        if len(set(self.meals)) != len(self.meals) or set(self.meals) - MEALS.keys():
            raise ValueError("Meals must be unique breakfast/lunch/dinner")
        hotels = [p for p in selected if isinstance(p, PlanningHotel)]
        nights = self.stay_nights
        if not 0 <= nights < self.days:
            raise ValueError("Nights must satisfy 0 <= nights < days")
        if nights and not hotels:
            raise ValueError("Hotel required: select hotel candidates and 1 <= nights < days")
        if self.meals and not any(isinstance(p, MockPlace) and p.category in DINING_TYPES for p in selected):
            if not (self.meals == ["breakfast"] and nights and any(h.breakfast_included for h in hotels)):
                raise ValueError("Missing selected restaurant candidates for required meals")


@dataclass
class MockDataset:
    path: Path
    sha256: str
    records: dict[str, MockPlace | PlanningHotel]
    travel: dict

    def select(self, text):
        ids = [v.upper() for v in re.split(r"[\s,]+", text.strip()) if v]
        if ids == ["ALL"]:
            ids = list(self.records)
        if not ids:
            raise ValueError("Select at least one ID")
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate IDs are not allowed")
        unknown = set(ids) - self.records.keys()
        if unknown:
            raise ValueError("Unknown IDs: " + " ".join(sorted(unknown)))
        return [self.records[i] for i in ids]


def select_candidates(dataset, must_visit, optional_places):
    """Validate both lists together before exposing their union to the adapter."""
    required = dataset.select(must_visit) if must_visit.strip() else []
    optional = dataset.select(optional_places) if optional_places.strip() else []
    required_ids = [p.place_id for p in required]
    optional_ids = [p.place_id for p in optional]
    overlap = set(required_ids) & set(optional_ids)
    if overlap:
        raise ValueError("IDs duplicated between must_visit and optional_places: " + " ".join(sorted(overlap)))
    if not required and not optional:
        raise ValueError("Enter at least one ID in must_visit or optional_places")
    services = [p.place_id for p in required if isinstance(p, PlanningHotel) or p.category in DINING_TYPES]
    if services:
        raise ValueError("Restaurant/hotel candidates belong in optional_places; must_visit accepts attractions/cafes: " + " ".join(services))
    return required+optional, required_ids, optional_ids


def _tables(text):
    lines = text.splitlines()
    tables = []
    index = 0
    while index < len(lines):
        if lines[index].startswith("|"):
            rows = []
            while index < len(lines) and lines[index].startswith("|"):
                rows.append([x.strip() for x in lines[index].strip().strip("|").split("|")])
                index += 1
            if len(rows) < 2:
                raise ValueError("Malformed Markdown table")
            headers = rows[0]
            data = []
            for row in rows[2:]:
                if len(row) != len(headers):
                    raise ValueError(f"Wrong column count in table {headers}")
                data.append(dict(zip(headers, row)))
            tables.append((headers, data))
        else:
            index += 1
    return tables


def load_mock(path=DEFAULT_MOCK):
    path = Path(path)
    raw = path.read_bytes()
    content = raw.decode("utf-8-sig")
    blocks = re.findall(r"```json\s*\n(.*?)\n```", content, re.S)
    if len(blocks) != 1:
        raise ValueError("Mock Markdown needs exactly one travel configuration JSON block")
    travel = json.loads(blocks[0])
    place_rows, costs, hotel_rows, policies = {}, {}, {}, {}
    weekly, special = {}, {}
    for headers, rows in _tables(content):
        for row in rows:
            pid = row.get("place_id")
            if "typical_minutes" in headers:
                target = place_rows
            elif "price_status" in headers:
                target = costs
            elif "nightly_cost" in headers:
                target = hotel_rows
            elif "check_in" in headers:
                target = policies
            elif "weekdays" in headers:
                for day in row["weekdays"].split(","):
                    weekly.setdefault(pid, []).append(dict(weekday=int(day), open=row["open"], close=row["close"], is_closed=False))
                continue
            elif "is_closed" in headers:
                if row["is_closed"] not in {"true", "false"}:
                    raise ValueError("is_closed must be true or false")
                special.setdefault(pid, []).append(dict(date=row["date"],
                    open=None if row["open"] == "null" else row["open"],
                    close=None if row["close"] == "null" else row["close"],
                    is_closed=row["is_closed"] == "true", note=row["note"]))
                continue
            else:
                continue
            if pid in target:
                raise ValueError(f"Duplicate record {pid}")
            target[pid] = row
    alphabet = {chr(i) for i in range(65, 91)}
    if set(place_rows) != alphabet or set(costs) != alphabet or set(hotel_rows) != {"H1", "H2", "H3", "H4"} or set(policies) != set(hotel_rows):
        raise ValueError("Dataset must contain exactly A-Z and H1-H4 with matching costs/policies")
    if set(weekly) != alphabet or set(special) - alphabet:
        raise ValueError("Opening hours must reference exactly the A-Z source records")
    records = {}
    for pid, row in place_rows.items():
        cost = costs[pid]
        types = row["types"].split(",")
        if row["category"] not in types:
            raise ValueError("Mock types must include the Agent B taxonomy used for classification")
        p = PlanningPlace(place_id=pid, types=types, score_places=int(row["score_places"]),
            budget_category="food" if row["category"] in CAFE_TYPES | DINING_TYPES else "attraction_tickets",
            visit_duration_typical=int(row["typical_minutes"]), latitude=float(row["latitude"]),
            longitude=float(row["longitude"]), cluster_id=None if row["cluster_id"] == "null" else int(row["cluster_id"]),
            estimated_total_cost=CurrencyCostRange(min=int(cost["min"]), max=int(cost["max"]), currency=cost["currency"]),
            price_status=cost["price_status"], price_confidence_score=None if cost["price_confidence_score"] == "null" else float(cost["price_confidence_score"]),
            opening_hours=OpeningHours(timezone=travel["timezone"], weekly_schedule=weekly[pid], special_hours=special.get(pid, [])))
        records[pid] = MockPlace(place_id=pid, name=row["name"], category=row["category"], place=p,
                                 score_budget=None if cost["score_budget"] == "null" else float(cost["score_budget"]))
    for pid, row in hotel_rows.items():
        policy = policies[pid]
        if policy["breakfast_included"] not in {"true", "false"}:
            raise ValueError("breakfast_included must be true or false")
        records[pid] = PlanningHotel(**(row | policy | dict(latitude=float(row["latitude"]), longitude=float(row["longitude"]),
            score=int(row["score"]), nightly_cost=int(row["nightly_cost"]), breakfast_included=policy["breakfast_included"] == "true",
            breakfast_duration_minutes=int(policy["breakfast_duration_minutes"]))))
    return MockDataset(path, hashlib.sha256(raw).hexdigest(), records, travel)


def candidate_groups(selected):
    groups = {key: [] for key in ("attractions", "restaurants", "cafes", "hotels")}
    for p in selected:
        key = "hotels" if isinstance(p, PlanningHotel) else (
            "restaurants" if p.category in DINING_TYPES else "cafes" if p.category in CAFE_TYPES else "attractions")
        groups[key].append(p.place_id)
    return groups


def build_input(selected, options, travel, *, must_visit_ids=(), with_hotels=False, trip_id=None):
    """Selected records only: this adapter never receives the full catalog."""
    options.validate_for(selected)
    places = [p.place.model_copy(deep=True) for p in selected if isinstance(p, MockPlace)]
    hotels = [h.model_copy(deep=True) for h in selected if isinstance(h, PlanningHotel)] if with_hotels else []
    visit_ids = {p.place_id for p in places if not DINING_TYPES.intersection(p.types)}
    if not set(must_visit_ids) <= visit_ids or len(must_visit_ids) != len(set(must_visit_ids)):
        raise ValueError("must_visit IDs must be unique selected attractions/cafes")
    windows = options.daily_windows or [(options.day_start, options.day_end)] * options.days
    max_count = max(1, len(places)+len(options.meals), options.target_activities_per_day or 0)
    days = []
    for index, (left, right) in enumerate(windows):
        day_number = index + 1
        days.append(dict(day=day_number, date=options.start_date+timedelta(days=index),
            activity_window=dict(start=dict(value=left, is_hard=True), end=dict(value=right, is_hard=True)),
            target_activity_count=dict(min=dict(value=0, is_hard=True), target=dict(value=0, is_hard=False),
                                       max=dict(value=max_count, is_hard=True)),
            pace=dict(value="mock", is_hard=False), transport_mode=dict(value=[travel["mode"]], is_hard=True),
            meal_windows=[dict(type=m, start=MEALS[m][0], end=MEALS[m][1], duration_minutes=MEALS[m][2], required=True) for m in options.meals],
            rest_minutes=dict(value=0, is_hard=True), preferences=[],
            start_location_id=None if hotels and 2 <= day_number <= options.stay_nights + 1 else VIRTUAL_START,
            end_location_id=None if hotels and day_number <= options.stay_nights else VIRTUAL_END))
    coordinates = {p.place_id: (p.latitude, p.longitude) for p in [*places, *hotels]}
    coordinates.update({VIRTUAL_START: None, VIRTUAL_END: None})
    times, distances = build_matrices(coordinates, travel)
    return PlanningInput(trip_id=trip_id or uuid4(), budget=dict(amount=options.budget, currency="VND", scope="trip",
        includes=["activities", "food", "accommodation"], excludes=[], flexibility="strict", max_overrun_percent=0),
        candidate_places=places, must_visit_place_ids=list(must_visit_ids),
        avoid_place_ids=[], time_constraints=TimeConstraints(days=days), travel_time_matrix=times, travel_distance_matrix=distances,
        weights=options.weights.model_copy(deep=True),
        optimization=dict(objective="maximize_total_utility", allow_optional_places_to_be_skipped=True,
                          cost_basis_hard_limit="max", cost_basis_objective="midpoint"),
        solver_config=options.solver_config.model_copy(deep=True),
        hotel_candidates=hotels, hotel_nights=options.stay_nights if hotels else 0,
        target_activities_per_day=options.target_activities_per_day)
