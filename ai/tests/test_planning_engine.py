"""Independent small-instance oracles, constraint failures and artifact integrity."""
import asyncio
from copy import deepcopy
from datetime import date
from itertools import permutations
import json
from pathlib import Path
from types import SimpleNamespace

from ortools.sat.python import cp_model
import pytest
from pydantic import ValidationError

from ai.planning.cli import interactive_options
from ai.planning.constraints import VIRTUAL_IDS, budget_limit
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.extraction import extract_itinerary
from ai.planning.mock_data import DEFAULT_MOCK, RunOptions, build_input, candidate_groups, load_mock, select_candidates
from ai.planning.solvers.cp_sat import build_model
from ai.planning.standalone import execute_run
from ai.planning.utils.travel_matrix import submatrix
from ai.planning.validator import ItineraryValidator
from shared.contracts import Constraint, PlanningInput, WeeklyHours


@pytest.fixture(scope="module")
def dataset():
    return load_mock()


def problem(dataset, ids="A B C", *, optional_places="", with_hotels=False, **kwargs):
    selected, must_ids, _ = select_candidates(dataset, ids, optional_places)
    days = kwargs.pop("days", 1)
    if not with_hotels:
        kwargs.setdefault("nights", 0)
    return build_input(selected, RunOptions(days=days, **kwargs), dataset.travel,
                       must_visit_ids=must_ids, with_hotels=with_hotels)


def solve(p):
    result = CPSATPlanningEngine().solve(p)
    if result.metrics:
        report = ItineraryValidator().check(result.itinerary, p, metrics=result.metrics)
        assert report.validation.is_valid, report.as_dict()
    return result


def weights(p, a=0, b=1, c=0, d=0):
    p.weights.alpha, p.weights.beta, p.weights.gamma, p.weights.delta = a, b, c, d


def test_markdown_is_the_real_source(dataset, tmp_path):
    assert len(dataset.records) == 30
    assert len(select_candidates(dataset, "", "ALL")[0]) == 30
    assert {k: len(v) for k, v in candidate_groups(list(dataset.records.values())).items()} == dict(attractions=16, restaurants=8, cafes=2, hotels=4)
    altered = tmp_path/"edited.md"
    altered.write_text(DEFAULT_MOCK.read_text(encoding="utf-8").replace("| 60 | 88 | 1 |", "| 70 | 89 | 1 |", 1), encoding="utf-8")
    edited = load_mock(altered)
    assert edited.records["A"].place.visit_duration_typical == 70
    assert edited.records["A"].place.score_places == 89
    assert edited.sha256 != dataset.sha256


@pytest.mark.parametrize("raw", ["a b c", "A B C", "a,b,c", " A, b C "])
def test_selection_formats(dataset, raw):
    assert [r.place_id for r in dataset.select(raw)] == ["A", "B", "C"]


@pytest.mark.parametrize("raw", ["", "a A", "a,b,a", "A INVALID", "ALL A"])
def test_selection_rejects_invalid(dataset, raw):
    with pytest.raises(ValueError):
        dataset.select(raw)


@pytest.mark.parametrize("options", [dict(days=0), dict(days=1, budget=-1),
    dict(days=1, solver_config=dict(time_limit_seconds=0, random_seed=42, max_retries=0)), dict(days=1, day_start="25:00")])
def test_option_schema_errors(options):
    with pytest.raises(ValidationError):
        RunOptions(**options)


@pytest.mark.parametrize("options", [dict(day_start="21:00", day_end="08:00"), dict(nights=1), dict(nights=2), dict(meals=["lunch"])])
def test_semantic_input_errors(dataset, options):
    with pytest.raises(ValueError):
        RunOptions(days=1, **options).validate_for(dataset.select("A B C"))


def test_exact_scope_and_virtual_nodes(dataset):
    p = problem(dataset)
    b = build_model(p)
    assert [v.place_id for v in p.candidate_places] == ["A", "B", "C"]
    assert set(p.travel_time_matrix.locations) == {"A", "B", "C"} | VIRTUAL_IDS
    assert b.summary()["counts"] == dict(visit=3, next=13, start=3, meal=0, hotel=0)
    assert not b.hotel_vars
    assert all(n.place_id in {"A", "B", "C"} for nodes in b.nodes for n in nodes)
    assert submatrix(p.travel_time_matrix, ["A", "B", "C"]).values == [[0, 5, 20], [5, 0, 18], [20, 18, 0]]
    with pytest.raises(ValueError):
        submatrix(p.travel_time_matrix, ["A", "D"])
    assert not any("count_deviation" in name for name in b.summary()["variables"])


@pytest.mark.parametrize("ids,restaurants,hotels", [("A B C Q R", {"Q", "R"}, set()), ("A B C H1 H3", set(), {"H1", "H3"})])
def test_classified_scope(dataset, ids, restaurants, hotels):
    groups = candidate_groups(dataset.select(ids))
    assert set(groups["restaurants"]) == restaurants
    assert set(groups["hotels"]) == hotels
    p = problem(dataset, "A B C", optional_places=" ".join([*groups['restaurants'], *groups['hotels']]), days=2, with_hotels=bool(hotels))
    assert set(build_model(p).hotel_vars) == hotels
    with pytest.raises(ValueError, match="duplicated between"):
        select_candidates(dataset, "A", "a")
    with pytest.raises(ValueError, match="belong in optional_places"):
        select_candidates(dataset, "H1", "A")


def test_abc_six_permutation_oracle(dataset):
    p = problem(dataset)
    weights(p)
    indices = {pid: i for i, pid in enumerate(p.travel_time_matrix.locations)}
    ground_truth = {order: sum(p.travel_time_matrix.values[indices[a]][indices[b]] for a, b in zip(order, order[1:]))
                    for order in permutations(["A", "B", "C"])}
    assert sorted(ground_truth.values()) == [23, 23, 25, 25, 38, 38]
    result = solve(p)
    assert result.native_status == "OPTIMAL"
    assert result.metrics["travel_minutes"] == min(ground_truth.values()) == 23
    assert tuple(result.metrics["visited_ids"]) in {order for order, value in ground_truth.items() if value == 23}
    assert result.itinerary.summary.objective_value == pytest.approx(-23/780)
    assert result.metrics["objective_components"]["P_soft"] == 0


def test_asymmetric_matrix_oracle(dataset):
    p = problem(dataset)
    weights(p)
    for i, a in enumerate(p.travel_time_matrix.locations):
        for j, z in enumerate(p.travel_time_matrix.locations):
            if a in "ABC" and z in "ABC" and a != z:
                p.travel_time_matrix.values[i][j] = {("A", "B"): 1, ("B", "C"): 2}.get((a, z), 30)
    result = solve(p)
    assert result.metrics["visited_ids"] == ["A", "B", "C"]
    assert result.metrics["travel_minutes"] == 3


@pytest.mark.parametrize("ids,days", [("A", 1), ("A B C", 2), ("A", 3)])
def test_single_multiday_and_empty_days(dataset, ids, days):
    result = solve(problem(dataset, ids, days=days))
    assert len(result.itinerary.days) == days
    assert set(result.metrics["visited_ids"]) == set(ids.split())


@pytest.mark.parametrize("ids,options", [("I", {}), ("C", dict(start_date=date(2026, 12, 25))), ("A", dict(day_end="08:45")),
                                         ("A", dict(optional_places="S", meals=["breakfast"]))])
def test_infeasible_time_and_meals(dataset, ids, options):
    result = solve(problem(dataset, ids, **options))
    assert result.native_status == "INFEASIBLE"
    assert not result.itinerary.days and result.metrics is None


def test_transfer_time_prevents_impossible_schedule(dataset):
    p = problem(dataset, "A B", day_end="09:45")
    for place, a, z in zip(p.candidate_places, ["08:00", "09:00"], ["09:00", "09:45"]):
        place.opening_hours.weekly_schedule = [WeeklyHours(weekday=1, open=a, close=z, is_closed=False)]
    p = PlanningInput.model_validate(p.model_dump())
    assert solve(p).native_status == "INFEASIBLE"


def test_waiting_and_multiple_windows(dataset):
    result = solve(problem(dataset, "E F"))
    assert result.metrics["waiting_minutes"] > 0
    p = problem(dataset, "G", day_start="13:00", day_end="16:00")
    result = solve(p)
    assert result.itinerary.days[0].activities[0].start_time == "15:00"


def test_unknown_or_overnight_hours_rejected(dataset):
    p = problem(dataset, "A")
    for opening in p.candidate_places[0].opening_hours.weekly_schedule:
        opening.open = None
    with pytest.raises(ValueError, match="Unknown opening"):
        build_model(p)
    for opening in p.candidate_places[0].opening_hours.weekly_schedule:
        opening.open, opening.close = "21:00", "06:00"
    with pytest.raises(ValueError, match="Overnight"):
        build_model(p)


def test_hard_budget_uses_max_and_objective_uses_midpoint(dataset):
    assert solve(problem(dataset, "C", budget=70000)).native_status == "INFEASIBLE"
    p = problem(dataset, "C", budget=100000)
    weights(p, b=0, c=1)
    result = solve(p)
    assert result.metrics["total_cost"] == dict(min=60000, max=80000)
    assert result.metrics["objective_components"]["C_total"] == .7
    assert result.metrics["utility"] == -.7


def test_estimated_cost_with_zero_lower_bound(dataset):
    data = problem(dataset, "C", budget=70000).model_dump()
    data["candidate_places"][0]["estimated_total_cost"]["min"] = 0
    assert solve(PlanningInput.model_validate(data)).native_status == "INFEASIBLE"

    data["budget"]["amount"] = 80000
    result = solve(PlanningInput.model_validate(data))
    activity, = result.itinerary.days[0].activities
    assert activity.price_status == "ESTIMATED"
    assert result.metrics["total_cost"] == dict(min=0, max=80000)


def test_hard_transport_mode_accepts_vietnamese_motorbike_name(dataset):
    p = problem(dataset, "A")
    assert p.travel_time_matrix.mode == "motorbike"
    day, = p.time_constraints.days
    day.transport_mode.value = ["Xe máy"]
    assert solve(p).itinerary.status == "feasible"

    day.transport_mode.value = ["car"]
    with pytest.raises(ValueError, match="hard transport mode"):
        build_model(p)


def test_optional_subset_free_and_zero_budget(dataset):
    result = solve(problem(dataset, "A", optional_places="P", budget=0))
    assert result.metrics["visited_ids"] == ["A"]
    assert result.metrics["total_cost"] == dict(min=0, max=0)
    assert result.itinerary.summary.price_status == "VERIFIED_FREE"


def test_optional_empty_route(dataset):
    result = solve(problem(dataset, "", optional_places="C", budget=0))
    assert result.native_status == "OPTIMAL"
    assert result.metrics["visited_ids"] == []
    assert result.metrics["travel_minutes"] == 0


def test_budget_overrun_scope_and_soft_terms(dataset):
    p = problem(dataset, "C", budget=60000)
    p.budget.flexibility, p.budget.max_overrun_percent = "flexible", 40
    weights(p, b=0, c=1, d=1)
    result = solve(p)
    assert budget_limit(p.budget) == 84000
    assert result.metrics["objective_components"]["P_soft"] == pytest.approx((20000/24000)/5)
    assert result.metrics["objective_components"]["C_total"] == pytest.approx(70000/60000)
    p = problem(dataset, "A C", budget=15000)
    p.budget.excludes = ["activities"]
    result = solve(p)
    assert result.metrics["total_cost"] == dict(min=13000, max=13000)


@pytest.mark.parametrize("hard", [True, False])
def test_rest_and_soft_window(dataset, hard):
    p = problem(dataset, "A B")
    p.time_constraints.days[0].rest_minutes.value = 40
    p.time_constraints.days[0].rest_minutes.is_hard = hard
    result = solve(p)
    assert result.metrics["waiting_minutes"] >= 40
    p = problem(dataset, "F", day_end="14:15")
    p.time_constraints.days[0].activity_window.end.is_hard = False
    assert solve(p).itinerary.days[0].activities[0].departure_time == "14:30"


def test_configured_hard_and_soft_interests(dataset):
    p = problem(dataset, "", optional_places="A B")
    p.interest_types = {"sea": ["beach"]}
    p.time_constraints.days[0].preferences = [Constraint[str](value="sea", is_hard=True)]
    p = PlanningInput.model_validate(p.model_dump())
    assert "A" in solve(p).metrics["visited_ids"]


@pytest.mark.parametrize("days,meals", [(1, ["lunch"]), (1, ["lunch", "dinner"]), (2, ["lunch", "dinner"])])
def test_restaurant_repeated_per_meal_and_day(dataset, days, meals):
    result = solve(problem(dataset, "A", optional_places="S", days=days, meals=meals,
                           target_activities_per_day=1 if days == 1 else None))
    assert result.metrics["meals_scheduled"] == len(meals)*days
    assert result.metrics["breakdown"]["food"] == dict(min=50000*len(meals)*days, max=70000*len(meals)*days)
    assert all(a.place_id in {"A", "S"} for d in result.itinerary.days for a in d.activities)
    assert result.metrics["objective_components"]["P_soft"] == 0


def test_all_three_meals_and_disabled_food_candidates(dataset):
    result = solve(problem(dataset, "A B C", optional_places="Q R S X", meals=["breakfast", "lunch", "dinner"]))
    assert result.metrics["meals_scheduled"] == 3
    assert all(a.place_id in {"A", "B", "C", "Q", "R", "S", "X"} for d in result.itinerary.days for a in d.activities)
    result = solve(problem(dataset, "A", optional_places="Q S"))
    assert result.metrics["meals_scheduled"] == 0


def test_hotel_selection_and_physical_boundaries(dataset):
    p = problem(dataset, "A", optional_places="H1 H2", days=2, with_hotels=True, target_activities_per_day=0)
    weights(p)
    result = solve(p)
    assert result.metrics["hotel_id"] == "H2"
    first, last = result.itinerary.days
    assert first.start_location_id in VIRTUAL_IDS and first.end_location_id == "H2"
    assert last.start_location_id == "H2" and last.end_location_id in VIRTUAL_IDS
    assert result.metrics["breakdown"]["accommodation"]["max"] == 650000
    assert result.metrics["hotel_nights"] == 1
    width = p.time_constraints.days[0].target_activity_count.max.value
    assert result.metrics["objective_components"]["P_soft"] == pytest.approx(1/(width*10))


def test_included_breakfast_can_rescue_infeasible_draft(dataset):
    p = problem(dataset, "A", optional_places="H2", days=2, with_hotels=True, meals=["breakfast"])
    p.time_constraints.days[0].meal_windows = []
    draft = p.model_copy(deep=True)
    draft.hotel_candidates, draft.hotel_nights = [], 0
    assert solve(draft).native_status == "INFEASIBLE"
    result = solve(p)
    breakfast = [a for d in result.itinerary.days for a in d.activities if a.kind == "hotel_breakfast"]
    assert len(breakfast) == 1 and breakfast[0].place_id == "H2"
    assert breakfast[0].estimated_total_cost.max == 0


def test_no_hotel_breakfast_on_arrival_day(dataset):
    p = problem(dataset, "A", optional_places="H2", days=2, with_hotels=True, meals=["breakfast"])
    assert solve(p).native_status == "INFEASIBLE"


@pytest.mark.parametrize("mutation", ["outside", "duplicate", "missing", "duration", "travel", "cost", "summary", "return", "score", "distance", "waiting",
                                     "metric_cost", "metric_travel", "metric_utility", "metric_route", "metric_edges"])
def test_validator_rejects_corrupted_output(dataset, mutation):
    p = problem(dataset)
    result = solve(p)
    itinerary = result.itinerary.model_copy(deep=True)
    metrics = deepcopy(result.metrics)
    activities = itinerary.days[0].activities
    if mutation == "outside":
        activities[0].place_id = "D"
    elif mutation == "duplicate":
        activities.append(activities[0].model_copy())
    elif mutation == "missing":
        activities.pop()
    elif mutation == "duration":
        activities[0].departure_time = "08:50"
    elif mutation == "travel":
        activities[1].travel_minutes_from_previous = 0
    elif mutation == "cost":
        activities[-1].estimated_total_cost.max = 1
    elif mutation == "summary":
        itinerary.summary.total_cost.max += 1
    elif mutation == "return":
        itinerary.days[0].end_location_id = "A"
    elif mutation == "metric_cost":
        metrics["total_cost"]["max"] += 1
    elif mutation in {"metric_travel", "metric_utility"}:
        metrics["travel_minutes" if mutation == "metric_travel" else "utility"] += 1
    elif mutation in {"metric_route", "metric_edges"}:
        metrics["routes" if mutation == "metric_route" else "selected_edges"] = []
    else:
        metrics[{"score": "total_score_places", "distance": "distance_m", "waiting": "waiting_minutes"}[mutation]] += 1
    assert not ItineraryValidator().check(itinerary, p, metrics=metrics).validation.is_valid


@pytest.mark.parametrize("native", ["INFEASIBLE", "UNKNOWN", "MODEL_INVALID"])
def test_no_variable_reads_without_solution(dataset, native):
    built = build_model(problem(dataset))
    def forbidden(*args):
        raise AssertionError("Variables must not be read without a solution")
    output, metrics = extract_itinerary(built, SimpleNamespace(value=forbidden), native)
    assert output.days == [] and metrics is None
    assert output.diagnostics.native_solver_status == native
    assert output.status == ("infeasible" if native == "INFEASIBLE" else "error")


def test_artifacts_increment_scope_and_real_callbacks(dataset, tmp_path):
    first = execute_run(dataset, "a,b,c", RunOptions(days=1), log_root=tmp_path, emit=None)
    second = execute_run(dataset, "C", RunOptions(days=1, budget=0), log_root=tmp_path, emit=None)
    assert first.path.name == "lan_1" and second.path.name == "lan_2"
    assert first.final and second.draft.native_status == "INFEASIBLE"
    assert {p.name for p in first.path.iterdir()} == {"01_Input.md", "02_Processing.md", "03_Result.md", "raw"}
    data = json.loads((first.path/"raw"/"02_selected_mock_data.json").read_text(encoding="utf-8"))
    assert [p["place_id"] for p in data] == ["A", "B", "C"]
    phase = first.path/"raw"/"phase_1_draft"
    records = [json.loads(line) for line in (phase/"solutions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert records and all(r["metrics"]["travel_minutes"] >= 23 for r in records)
    assert "Starting CP-SAT" in (phase/"solver.log").read_text(encoding="utf-8")
    assert not (first.path/"raw"/"phase_2_final").exists()
    assert "SKIPPED" in (first.path/"raw"/"pipeline.log").read_text(encoding="utf-8")
    processing = (first.path/"02_Processing.md").read_text(encoding="utf-8")
    assert "Các solution callback thực tế" in processing and "Thay số" in processing
    assert len([line for line in processing.splitlines() if line.startswith('| ') and 'Ngày 1:' in line]) == len(records)
    third = execute_run(dataset, "A", RunOptions(days=1), log_root=tmp_path, emit=None)
    assert third.path.name == "lan_3" and (phase/"itinerary.json").exists()


def test_draft_retained_when_accommodation_exceeds_budget(dataset, tmp_path):
    result = execute_run(dataset, "A", RunOptions(days=2, budget=100000), optional_places="H1 H2", log_root=tmp_path, emit=None)
    assert result.error is None and result.draft.metrics
    assert result.phase_2.native_status == "INFEASIBLE" and result.final is None
    assert (result.path/"raw"/"phase_1_draft"/"validation.json").exists()
    assert {row["hotel_id"] for row in json.loads((result.path/"raw"/"hotel_analysis"/"candidates.json").read_text(encoding="utf-8"))} == {"H1", "H2"}


def test_invalid_input_logs_are_preserved(dataset, tmp_path):
    result = execute_run(dataset, "A B C", RunOptions(days=1, meals=["lunch"]), log_root=tmp_path, emit=None)
    assert "Missing selected restaurant" in result.error
    assert (result.path/"raw"/"error.txt").exists()
    assert not (result.path/"raw"/"phase_1_draft").exists()


def test_unknown_status_is_a_real_timeout_and_is_logged(dataset, tmp_path, monkeypatch):
    original = cp_model.CpSolver.solve
    def timed_out(self, model, callback=None):
        self.parameters.max_time_in_seconds = 1e-9
        return original(self, model, callback)
    monkeypatch.setattr(cp_model.CpSolver, "solve", timed_out)
    result = execute_run(dataset, "A B C", RunOptions(days=1), log_root=tmp_path, emit=None)
    assert result.error is None and result.final is None
    assert result.draft.native_status == "UNKNOWN"
    assert not result.draft.itinerary.days
    assert "UNKNOWN" in (result.path/"raw"/"phase_1_draft"/"solver.log").read_text(encoding="utf-8")


def test_real_model_invalid_status_is_preserved(dataset, tmp_path, monkeypatch):
    from ai.planning import engine as engine_module
    original = engine_module.build_model
    def invalid_model(p):
        built = original(p)
        var = built.model.new_int_var(0, 1, "invalid_test_domain")
        built.model.proto.variables[var.index].domain[0] = 2
        return built
    monkeypatch.setattr(engine_module, "build_model", invalid_model)
    result = execute_run(dataset, "A", RunOptions(days=1), log_root=tmp_path, emit=None)
    assert result.error is None and result.draft.native_status == "MODEL_INVALID"
    assert result.draft.itinerary.status == "error" and result.final is None


def test_failed_validation_is_logged_and_never_accepted(dataset, tmp_path):
    class CorruptedOutputEngine(CPSATPlanningEngine):
        def solve(self, *args, **kwargs):
            result = super().solve(*args, **kwargs)
            result.itinerary.summary.total_cost.max += 1
            return result
    result = execute_run(dataset, "A B C", RunOptions(days=1), log_root=tmp_path, emit=None, engine=CorruptedOutputEngine())
    report = json.loads((result.path/"raw"/"phase_1_draft"/"validation.json").read_text(encoding="utf-8"))
    assert not report["validation"]["is_valid"] and result.final is None
    finding = next(f for f in report['validation']['violations'] if f['rule'] == 'summary_consistency')
    assert finding['actual'] is not None and finding['expected'] is not None


def test_interactive_reprompts_invalid_ids_and_days(dataset):
    responses = iter(["A UNKNOWN", "a,b,c", "", "0", "1", ""])
    errors, prompts = [], []
    def answer(prompt):
        prompts.append(prompt)
        return next(responses)
    required, optional, options = interactive_options(dataset, input_fn=answer, emit=errors.append)
    assert required == "a,b,c" and optional == "" and options.days == 1
    assert not any(word in p.lower() for p in prompts for word in ('solver', 'workers', 'seed', 'mode'))
    assert len([line for line in errors if "Invalid input" in line]) == 2


def test_engine_matches_async_protocol_and_preserves_input(dataset):
    p = problem(dataset, "A")
    before = p.model_dump()
    output = asyncio.run(CPSATPlanningEngine().plan(p))
    assert p.model_dump() == before
    assert asyncio.run(ItineraryValidator().validate(output, p)).is_valid
