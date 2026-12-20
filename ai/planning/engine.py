"""Offline PlanningEngine implementation; callers own presentation and phase policy."""
import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import threading
import time

from ortools.sat.python import cp_model

from ai.planning.extraction import extract_itinerary, snapshot
from ai.planning.solvers.cp_sat import build_model


@dataclass
class SolveResult:
    itinerary: object
    native_status: str
    metrics: dict | None
    statistics: dict
    model_summary: dict
    objective: dict


class SolutionRecorder(cp_model.CpSolverSolutionCallback):
    def __init__(self, built, stream, progress):
        super().__init__()
        self.built, self.stream, self.progress = built, stream, progress
        self.count = 0

    def on_solution_callback(self):
        self.count += 1
        days, metrics = snapshot(self.built, self.value)
        record = dict(solution_index=self.count, elapsed_seconds=self.wall_time,
            objective_value=self.objective_value, best_bound=self.best_objective_bound,
            metrics=metrics, days=[d.model_dump(mode="json") for d in days])
        if self.stream:
            self.stream.write(json.dumps(record, ensure_ascii=False)+"\n")
            self.stream.flush()
        if self.progress:
            self.progress({"event": "solution", **record})


class CPSATPlanningEngine:
    async def plan(self, planning_input):
        return (await asyncio.to_thread(self.solve, planning_input)).itinerary

    def solve(self, planning_input, *, artifacts=None, progress=None, hint=None):
        started = time.monotonic()
        built = build_model(planning_input)
        build_seconds = time.monotonic()-started
        if hint is not None and hint.status == "feasible":
            for di, nodes in enumerate(built.nodes):
                if di >= len(hint.days):
                    break
                activities = hint.days[di].activities
                choices = {(a.place_id, a.kind, a.meal_type): a for a in activities}
                for node in nodes:
                    if node.kind not in {"visit", "meal"}:
                        continue
                    activity = choices.get((node.place_id, node.kind, node.meal))
                    built.model.add_hint(node.present, int(activity is not None))
                    if activity:
                        hh, mm = map(int, activity.start_time.split(":"))
                        built.model.add_hint(node.start, hh*60+mm)
        summary = built.summary()
        folder = Path(artifacts) if artifacts else None
        if folder:
            folder.mkdir(parents=True, exist_ok=True)
            def save(name, data):
                (folder/name).write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
            save("model_summary.json", summary)
            save("input.json", planning_input.model_dump(mode='json'))
            save("objective.json", built.objective_info)
            (folder/"constraints.log").write_text("\n".join(built.constraint_details)+"\n", encoding="utf-8")
            built.model.export_to_file(str(folder/"model.pbtxt"))
        if progress:
            progress({"event": "model_built", "summary": summary})
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = planning_input.solver_config.time_limit_seconds
        solver.parameters.random_seed = planning_input.solver_config.random_seed
        solver.parameters.num_search_workers = planning_input.solver_config.num_workers
        # Full probing can exhaust the short API deadline on dense routing circuits
        # before the search finds its first itinerary. Keep presolve and LP enabled.
        solver.parameters.cp_model_probing_level = 0
        solver.parameters.repair_hint = hint is not None
        solver.parameters.hint_conflict_limit = 100
        solver.parameters.log_search_progress = bool(folder)
        solver.parameters.log_to_stdout = False
        stop = threading.Event()
        def heartbeat():
            while not stop.wait(2):
                if progress:
                    progress({"event": "searching", "elapsed_seconds": time.monotonic()-started})
        thread = threading.Thread(target=heartbeat, daemon=True)
        native_stream = (folder/"solver.log").open("w", encoding="utf-8") if folder else None
        solutions = (folder/"solutions.jsonl").open("w", encoding="utf-8") if folder else None
        if native_stream:
            def log_native(line):
                native_stream.write(line if line.endswith("\n") else line+"\n")
                native_stream.flush()
            solver.log_callback = log_native
        callback = SolutionRecorder(built, solutions, progress)
        thread.start()
        try:
            status = solver.solve(built.model, callback)
        finally:
            stop.set()
            thread.join()
            if solutions:
                solutions.close()
            if native_stream:
                native_stream.close()
        native_status = solver.status_name(status)
        itinerary, metrics = extract_itinerary(built, solver, native_status)
        has_solution = native_status in {"OPTIMAL", "FEASIBLE"}
        stats = dict(status=native_status, wall_time_seconds=solver.wall_time, conflicts=solver.num_conflicts,
            build_time_seconds=build_seconds, total_time_seconds=time.monotonic()-started,
            branches=solver.num_branches, callback_solutions=callback.count,
            objective_value=solver.objective_value if has_solution else None,
            best_objective_bound=solver.best_objective_bound if native_status != "MODEL_INVALID" else None,
            model_validation=built.model.validate(), response=solver.response_stats())
        if folder:
            save("solver_result.json", dict(statistics=stats, metrics=metrics,
                selected_variables={var.name: solver.value(built.model.get_int_var_from_proto_index(index))
                    for index, var in enumerate(built.model.proto.variables)
                    if has_solution and var.name.startswith(("visit[", "meal[", "hotel[", "next[", "start["))
                    and solver.value(built.model.get_int_var_from_proto_index(index)) != 0}))
            save("itinerary.json", itinerary.model_dump(mode="json"))
        if progress:
            progress({"event": "finished", **stats})
        return SolveResult(itinerary, native_status, metrics, stats, summary, built.objective_info)
