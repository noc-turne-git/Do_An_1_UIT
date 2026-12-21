"""Offline PlanningEngine implementation; callers own presentation and phase policy."""
import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import threading
import time

from ortools.sat.python import cp_model

from ai.planning.extraction import extract_itinerary, snapshot
from ai.planning.scheduling_policy import LONG_GAP_MINUTES, meal_specialty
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
        self.offset = 0
        self.global_bound = None

    def on_solution_callback(self):
        self.count += 1
        days, metrics = snapshot(self.built, self.value)
        record = dict(solution_index=self.count, elapsed_seconds=self.offset+self.wall_time,
            objective_value=self.objective_value,
            best_bound=self.best_objective_bound if self.global_bound is None else self.global_bound,
            metrics=metrics, days=[d.model_dump(mode="json") for d in days])
        if self.stream:
            self.stream.write(json.dumps(record, ensure_ascii=False)+"\n")
            self.stream.flush()
        if self.progress:
            self.progress({"event": "solution", **record})


def improve_days(built, incumbent, deadline, callback):
    """Reoptimize one day at a time, retaining all trip constraints and the global bound."""
    attempts = []
    def longest_gap(index):
        return max((incumbent.value(n.start-n.earliest_arrival-n.rest)
                    for n in built.nodes[index]), default=0)

    order = sorted(range(len(built.nodes)), key=longest_gap, reverse=True)
    places = {p.place_id: p for p in built.input.candidate_places}
    callback.global_bound = incumbent.best_objective_bound
    for pos, index in enumerate(order):
        if time.monotonic() >= deadline:
            break
        model = built.model.clone()
        model.clear_hints()
        selected = [n for nodes in built.nodes for n in nodes if n.kind == 'meal' and incumbent.value(n.present)]
        daily_dishes = [meal_specialty(places[n.place_id]) for n in built.nodes[index]
                        if n.kind == 'meal' and incumbent.value(n.present)]
        for other, nodes in enumerate(built.nodes):
            if other == index:
                # Keep a diverse meal assignment when repairing a large gap.
                # Times, visit choices and route order remain free to move.
                if longest_gap(index) > LONG_GAP_MINUTES:
                    for node in nodes:
                        if node.kind != 'meal' or not incumbent.value(node.present):
                            continue
                        dish = meal_specialty(places[node.place_id])
                        if (sum(n.place_id == node.place_id for n in selected) == 1
                                and (not dish or daily_dishes.count(dish) == 1)):
                            model.add(node.present == 1)
                continue
            for node in nodes:
                model.add(node.present == incumbent.value(node.present))
                if incumbent.value(node.present):
                    model.add(node.start == incumbent.value(node.start))
                    model.add(node.rest == incumbent.value(node.rest))
        model.add(built.utility > incumbent.value(built.utility))
        local = cp_model.CpSolver()
        local.parameters.copy_from(incumbent.parameters)
        local.log_callback = incumbent.log_callback
        remaining = deadline-time.monotonic()
        if remaining <= 0:
            break
        local.parameters.max_time_in_seconds = remaining/(len(order)-pos)
        callback.offset = built.input.solver_config.time_limit_seconds-remaining
        status = local.solve(model, callback)
        improved = status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
        attempts.append(dict(day=index+1, status=local.status_name(status), improved=improved,
                             seconds=local.wall_time, response=local.response_stats()))
        if improved:
            incumbent = local
    return incumbent, attempts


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
        # Reserve workers for route and neighborhood improvements on large trips.
        refine = (planning_input.optimization.prefer_meals and len(built.nodes) >= 2
                  and sum(map(len, built.nodes)) >= 60 and solver.parameters.num_search_workers >= 4
                  and planning_input.solver_config.time_limit_seconds >= 15)
        if refine:
            solver.parameters.num_full_subsolvers = solver.parameters.num_search_workers // 2
            solver.parameters.max_time_in_seconds *= .75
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
        refinements = []
        thread.start()
        try:
            deadline = time.monotonic()+planning_input.solver_config.time_limit_seconds
            status = solver.solve(built.model, callback)
            global_solver = solver
            if refine and status == cp_model.FEASIBLE:
                solver, refinements = improve_days(built, solver, deadline, callback)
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
        stats = dict(status=native_status, wall_time_seconds=global_solver.wall_time+sum(r["seconds"] for r in refinements),
            refinements=refinements, conflicts=global_solver.num_conflicts,
            build_time_seconds=build_seconds, total_time_seconds=time.monotonic()-started,
            branches=global_solver.num_branches, callback_solutions=callback.count,
            objective_value=solver.objective_value if has_solution else None,
            best_objective_bound=global_solver.best_objective_bound if native_status != "MODEL_INVALID" else None,
            model_validation=built.model.validate(), response=global_solver.response_stats())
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
