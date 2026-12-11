"""Two-phase test harness around the same reusable PlanningEngine."""
from dataclasses import dataclass
import time
from uuid import uuid4

from ai.planning.engine import CPSATPlanningEngine
from ai.planning.mock_data import build_input, candidate_groups, select_candidates
from ai.planning.reporting import LOG_ROOT, RunLog, compare_text, itinerary_text, matrix_text, write_json
from ai.planning.markdown_reports import FILES as MARKDOWN_FILES
from ai.planning.validator import ItineraryValidator


@dataclass
class RunResult:
    path: object
    draft: object = None
    final: object = None
    phase_2: object = None
    error: str | None = None


def analyze_hotels(selected, options, planning_input, draft):
    """Only estimates against the draft. Never reject or select a hotel here."""
    indices = {pid: i for i, pid in enumerate(planning_input.travel_time_matrix.locations)}
    rows = []
    for hotel in planning_input.hotel_candidates:
        legs = []
        for day in draft.itinerary.days if draft.metrics else []:
            if not day.activities:
                continue
            first, last = day.activities[0].place_id, day.activities[-1].place_id
            legs.append(dict(day=day.day,
                to_first_minutes=planning_input.travel_time_matrix.values[indices[hotel.place_id]][indices[first]],
                from_last_minutes=planning_input.travel_time_matrix.values[indices[last]][indices[hotel.place_id]],
                start_from_hotel=2 <= day.day <= planning_input.hotel_nights+1,
                end_at_hotel=day.day <= planning_input.hotel_nights))
        extra_transport = 0
        for day in draft.itinerary.days if draft.metrics else []:
            if not day.activities:
                continue
            pairs = []
            if 2 <= day.day <= planning_input.hotel_nights+1:
                pairs.append((hotel.place_id, day.activities[0].place_id))
            if day.day <= planning_input.hotel_nights:
                pairs.append((day.activities[-1].place_id, hotel.place_id))
            extra_transport += sum((planning_input.travel_distance_matrix.values[indices[a]][indices[b]]*
                planning_input.travel_cost_per_km+999)//1000 for a, b in pairs)
        stay = hotel.nightly_cost*planning_input.hotel_nights
        projected = draft.metrics["total_cost"]["max"]+stay+extra_transport if draft.metrics else None
        rows.append(dict(hotel_id=hotel.place_id, nightly_cost=hotel.nightly_cost, accommodation_cost=stay,
            score=hotel.score, breakfast_included=hotel.breakfast_included, estimated_legs=legs,
            estimated_extra_transport_cost=extra_transport if draft.metrics else None,
            estimated_total_max=projected,
            estimated_remaining_budget=options.budget-projected if options.budget is not None and projected is not None else None,
            decision="Analysis only; retained in Phase 2, which freely reschedules all activities"))
    return rows


def execute_run(dataset, must_visit, options, *, optional_places="", log_root=LOG_ROOT, emit=print, engine=None):
    log = RunLog(log_root, emit)
    outcome = RunResult(log.path)
    engine = engine or CPSATPlanningEngine()
    raw = log.raw_path
    required = set(MARKDOWN_FILES) | {"raw/"+name for name in ("00_run_info.json", "00_mock_source.json", "01_user_input.json", "02_selected_mock_data.json",
        "02_candidate_scope.json", "03_planning_input.json", "04_travel_matrices.json", "pipeline.log", "summary.json", "summary.txt")}
    allow_empty = set()
    phases, must_ids, optional_ids, names = [], [], [], {}
    try:
        log.message(f"Run started; log directory: {log.path}", console=f"Log directory: {log.path}")
        write_json(raw/"01_user_input.json", dict(must_visit=must_visit, optional_places=optional_places,
            trip=options.model_dump(mode="json", exclude={"solver_config", "weights"}),
            configuration=dict(solver=options.solver_config, weights=options.weights)))
        log.report.input(dataset, must_visit, optional_places, options)
        log.message(f"Loaded mock dataset: {dataset.path}; {len(dataset.records)} records; sha256={dataset.sha256}",
            step=True, console=f"Mock dataset loaded ({len(dataset.records)} places)")
        write_json(raw/"00_mock_source.json", dict(path=str(dataset.path), sha256=dataset.sha256))
        selected, must_ids, optional_ids = select_candidates(dataset, must_visit, optional_places)
        groups = candidate_groups(selected)
        excluded = sorted(dataset.records.keys()-{p.place_id for p in selected})
        log.message(f"Filtering candidates: {[p.place_id for p in selected]}; groups={groups}; excluded={excluded}",
            step=True, console="Selected candidates filtered")
        write_json(raw/"02_selected_mock_data.json", selected)
        write_json(raw/"02_candidate_scope.json", dict(must_visit=must_ids, optional_places=optional_ids, groups=groups, excluded_ids=excluded))
        options.validate_for(selected)
        log.message(f"Input validation PASS; options={options.model_dump(mode='json')}", step=True, console="Input validation PASS")
        trip_id = uuid4()
        draft_input = build_input(selected, options, dataset.travel, must_visit_ids=must_ids, trip_id=trip_id)
        log.report.input(dataset, must_visit, optional_places, options, selected)
        log.report.matrices("phase_1_draft", draft_input)
        write_json(raw/"03_planning_input.json", draft_input)
        write_json(raw/"04_travel_matrices.json", dict(time=draft_input.travel_time_matrix, distance=draft_input.travel_distance_matrix))
        log.message("Preparing Phase 1 matrices (selected activities + virtual boundaries only)", step=True, console="Travel matrices prepared")
        log.message(matrix_text(draft_input.travel_time_matrix))
        log.message(matrix_text(draft_input.travel_distance_matrix))
        names = {p.place_id: p.name for p in selected}
        validator = ItineraryValidator()

        def phase(name, planning, hint=None):
            phase_started = time.monotonic()
            folder = raw/name
            folder.mkdir()
            write_json(folder/"planning_input.json", planning)
            write_json(folder/"travel_matrices.json", dict(time=planning.travel_time_matrix, distance=planning.travel_distance_matrix))
            log.message(f"Building and solving {name} CP-SAT model", step=True, console=True)
            result = engine.solve(planning, artifacts=folder, progress=log.progress(name), hint=hint)
            log.message(f"Validating {name} independently", step=True, console=True)
            report = validator.check(result.itinerary, planning, metrics=result.metrics)
            write_json(folder/"validation.json", report.as_dict())
            text = itinerary_text(result, report, names=names, budget=options.budget)
            (folder/"itinerary.txt").write_text(text+"\n", encoding="utf-8")
            log.message(text)
            elapsed = time.monotonic()-phase_started
            write_json(folder/"processing_result.json", dict(elapsed_seconds=elapsed, solver_wall_seconds=result.statistics['wall_time_seconds'],
                native_status=result.native_status, validation_pass=report.validation.is_valid))
            log.report.phase_complete(name, result, report, elapsed_seconds=elapsed)
            phases.append((name, result, report, planning))
            log.message(f"[{name}] Validation {'PASS' if report.validation.is_valid else 'FAIL'}", console=True)
            required.update(f"raw/{name}/{filename}" for filename in (
                "planning_input.json", "travel_matrices.json", "model_summary.json", "constraints.log", "objective.json",
                "model.pbtxt", "solver.log", "solutions.jsonl", "solver_result.json", "processing_result.json", "itinerary.json", "itinerary.txt", "validation.json"))
            if not result.statistics.get("callback_solutions"):
                allow_empty.add(f"raw/{name}/solutions.jsonl")
            return result, report

        draft, draft_report = phase("phase_1_draft", draft_input)
        outcome.draft = draft
        if options.stay_nights:
            log.message("Hotel analysis: only selected hotel IDs", step=True, console="Analyzing hotel candidates")
            final_input = build_input(selected, options, dataset.travel, must_visit_ids=must_ids, with_hotels=True, trip_id=trip_id)
            log.report.matrices("phase_2_final", final_input)
            hotel_folder = raw/"hotel_analysis"
            hotel_folder.mkdir()
            analysis = analyze_hotels(selected, options, final_input, draft)
            write_json(hotel_folder/"candidates.json", analysis)
            required.add("raw/hotel_analysis/candidates.json")
            log.report.hotels(analysis)
            for row in analysis:
                log.message(str(row))
            log.message("Phase 2 reoptimizes hotel, activities and meals; draft decisions are not fixed", step=True, console="Starting Phase 2")
            final, final_report = phase("phase_2_final", final_input, hint=draft.itinerary if draft_report.validation.is_valid else None)
            outcome.phase_2 = final
            comparison = compare_text(draft, final, draft_report, final_report, options.budget)
            (raw/"comparison.txt").write_text(comparison+"\n", encoding="utf-8")
            required.add("raw/comparison.txt")
            log.message(comparison)
            if final_report.validation.is_valid:
                outcome.final = final
            else:
                log.message(f"No complete itinerary satisfying accommodation. Phase 2={final.native_status}; draft retained.",
                    console=f"Phase 2 {final.native_status}; draft retained, no valid final itinerary")
        else:
            log.message("Hotel analysis SKIPPED: hotel selection disabled", step=True, console=True)
            log.message("Phase 2 SKIPPED: no hotel requested", step=True, console=True)
            log.report.append("## Phase 2: N/A\n\nKhông có lưu trú; dùng lịch nháp đã qua validator làm Final.")
            if draft_report.validation.is_valid:
                outcome.final = draft
        log.message("Generating final result", step=True, console=True)
        summary = dict(draft_status=draft.native_status,
            phase_2_status=outcome.phase_2.native_status if outcome.phase_2 else "SKIPPED",
            final_valid=outcome.final is not None, final_metrics=outcome.final.metrics if outcome.final else None,
            selected_ids=[p.place_id for p in selected], log_directory=str(log.path))
        log.report.results(phases, must_ids, optional_ids, options, outcome.final, names=names)
        write_json(raw/"summary.json", summary)
        (raw/"summary.txt").write_text(str(summary)+"\n", encoding="utf-8")
        log.message("Checking written log files", step=True, console=True)
        count = log.verify_files(required, allow_empty=allow_empty)
        log.message(f"Logs saved and verified ({count} files): {log.path}; final_valid={summary['final_valid']}", console=True)
    except Exception as exc:
        outcome.error = f"{type(exc).__name__}: {exc}"
        import traceback
        details = traceback.format_exc()
        log._emit(f"Run FAILED ({type(exc).__name__}); log directory: {log.path}")
        try:
            log.message("FAILED: "+outcome.error)
            (raw/"error.txt").write_text(details, encoding="utf-8")
            log.report.append("## Xử lý lỗi\n\n"+outcome.error+"\n\nChi tiết trong `raw/error.txt`.")
            log.report.results(phases, must_ids, optional_ids, options, None, error=outcome.error, names=names)
            write_json(raw/"summary.json", dict(error=outcome.error, final_valid=False, log_directory=str(log.path)))
            (raw/"summary.txt").write_text("FAILED: "+outcome.error+"\n", encoding="utf-8")
            count = log.verify_files(set(MARKDOWN_FILES) | {"raw/"+name for name in ("00_run_info.json", "pipeline.log", "error.txt", "summary.json", "summary.txt")})
            log.message(f"Failure logs saved and verified ({count} files): {log.path}", console=True)
        except Exception as log_error:
            outcome.error += f"; logging failed: {log_error}"
            log._emit(f"Log verification FAILED: {log_error}; directory: {log.path}")
    return outcome
