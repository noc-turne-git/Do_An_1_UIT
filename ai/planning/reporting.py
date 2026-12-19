"""Formatting and run artifacts only; no scheduling decisions."""
from datetime import datetime
import json
from pathlib import Path
import platform
import sys
import threading
import time
from zoneinfo import ZoneInfo

import ortools

from ai.planning.constraints import VIRTUAL_END, VIRTUAL_START, clock
from ai.planning.markdown_reports import FILES as MARKDOWN_FILES, MarkdownReports

LOG_ROOT = Path(__file__).resolve().parents[2]/"logs"/"planning engine"


def json_value(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Not serializable: {type(value).__name__}")


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2, default=json_value)+"\n", encoding="utf-8")


class RunLog:
    def __init__(self, root=LOG_ROOT, emit=print):
        root = Path(root).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        existing = [int(p.name[4:]) for p in root.iterdir() if p.is_dir() and p.name.startswith("lan_") and p.name[4:].isdigit()]
        number = max(existing, default=0)+1
        while True:
            self.path = root/f"lan_{number}"
            try:
                self.path.mkdir()
                break
            except FileExistsError:
                number += 1
        self.emit = emit
        self.started = time.monotonic()
        self.lock = threading.Lock()
        self.step = 0
        self.raw_path = self.path/"raw"
        self.raw_path.mkdir()
        self.report = MarkdownReports(self.path)
        write_json(self.raw_path/"00_run_info.json", dict(timestamp=datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(),
            ortools_version=ortools.__version__, python_version=platform.python_version(), log_directory=str(self.path)))

    def _emit(self, text):
        if self.emit:
            try:
                self.emit(text)
            except UnicodeEncodeError:
                encoding = sys.stdout.encoding or "utf-8"
                self.emit(text.encode(encoding, errors="backslashreplace").decode(encoding))

    def message(self, text, *, step=False, console=False):
        """Keep full details on disk; console output is explicitly selected."""
        with self.lock:
            terminal = text if console is True else console if isinstance(console, str) else None
            if step:
                self.step += 1
                text = f"[{self.step:02}] {text}"
                if terminal is not None:
                    terminal = f"[{self.step:02}] {terminal}"
            timestamp = datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(timespec="milliseconds")
            line = f"{timestamp} [+{time.monotonic()-self.started:.3f}s] {text}"
            with (self.raw_path/"pipeline.log").open("a", encoding="utf-8") as stream:
                stream.write(line+"\n")
            if terminal is not None:
                self._emit(terminal)

    def verify_files(self, required, *, allow_empty=()):
        """Read the artifacts back before a caller announces successful logging."""
        required = set(required)
        allow_empty = set(allow_empty)
        files = []
        for path in sorted(self.path.rglob("*")):
            if path.is_file() and path != self.raw_path/"artifacts.json":
                # Reading checks both existence and accessibility, rather than
                # inferring success from the requested output path.
                data = path.read_bytes()
                name = path.relative_to(self.path).as_posix()
                if name in required and not data and name not in allow_empty:
                    raise OSError(f"Required log file is empty: {path}")
                files.append(dict(file=name, bytes=len(data)))
        found = {entry["file"] for entry in files}
        missing = required-found
        if missing:
            raise OSError("Missing required log files: " + ", ".join(str(self.path/name) for name in sorted(missing)))
        manifest = dict(verified=True, verified_at=datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(),
            log_directory=str(self.path), files=files, allowed_empty_files=sorted(allow_empty))
        target = self.raw_path/"artifacts.json"
        write_json(target, manifest)
        if not target.is_file() or not target.stat().st_size or json.loads(target.read_text(encoding="utf-8")) != manifest:
            raise OSError(f"Cannot verify log manifest: {target}")
        if {p.name for p in self.path.iterdir()} != {*MARKDOWN_FILES, "raw"}:
            raise OSError("Run directory must contain exactly three Markdown reports and raw/")
        return len(files)+1

    def progress(self, phase):
        def handle(record):
            event = record["event"]
            if event == "model_built":
                summary = record["summary"]
                folder = self.raw_path/phase
                self.report.model(phase, summary, json.loads((folder/"objective.json").read_text(encoding="utf-8")),
                                  json.loads((folder/"planning_input.json").read_text(encoding="utf-8")))
                self.message(f"[{phase}] Model built: activity candidates={len(summary['candidate_ids'])}; hotel candidates={len(summary['hotel_candidate_ids'])}; "
                    f"{summary['counts']}; total variables={summary['total_variables']}; constraints={summary['total_constraints']}",
                    console=f"[{phase}] Model built; solving...")
            elif event == "solution":
                metrics = record["metrics"]
                self.report.solution(record)
                self.message(f"[{phase}][+{record['elapsed_seconds']:.3f}s] Solution #{record['solution_index']} "
                    f"objective={record['objective_value']:.0f}; utility={metrics['utility']:.7f}; "
                    f"travel={metrics['travel_minutes']} min; routes={metrics['routes']}")
            elif event == "searching":
                self.message(f"[{phase}] Searching... elapsed={record['elapsed_seconds']:.1f}s", console=True)
            elif event == "finished":
                self.message(f"[{phase}] Solver finished: {record['status']}; wall={record['wall_time_seconds']:.3f}s; best bound={record['best_objective_bound']}",
                    console=f"[{phase}] {record['status']} ({record['wall_time_seconds']:.3f}s)")
        return handle


def matrix_text(matrix):
    ids = matrix.locations
    width = max(6, max(map(len, ids), default=0)+1)
    rows = [f"{matrix.unit} ({matrix.mode})", "FROM/TO".ljust(width)+"".join(i.rjust(width) for i in ids)]
    rows.extend(origin.ljust(width)+"".join(str(v).rjust(width) for v in row) for origin, row in zip(ids, matrix.values))
    return "\n".join(rows)


def display_id(pid):
    return {VIRTUAL_START: "VIRTUAL_START", VIRTUAL_END: "VIRTUAL_END"}.get(pid, pid)


def itinerary_text(result, validation=None, *, names=None, budget=None):
    names = names or {}
    lines = [f"CP-SAT status: {result.native_status}"]
    if not result.metrics:
        return "\n".join(lines+["No itinerary extracted. UNKNOWN is not proof of infeasibility."])
    for day in result.itinerary.days:
        lines.extend(["", f"DAY {day.day} {day.date}"])
        previous = display_id(day.start_location_id)
        for activity in day.activities:
            if activity.travel_minutes_from_previous:
                arrival = activity.arrival_time
                from_min = int(arrival[:2])*60+int(arrival[3:])-activity.travel_minutes_from_previous
                lines.append(f"  {clock(from_min)} - {arrival} TRAVEL {previous} -> {activity.place_id} ({activity.travel_minutes_from_previous} min)")
            if activity.start_time > activity.arrival_time:
                lines.append(f"  {activity.arrival_time} - {activity.start_time} WAIT (modeled boundary if first activity)")
            cost = activity.estimated_total_cost
            lines.append(f"  {activity.start_time} - {activity.departure_time} {activity.kind.upper():16} "
                f"{activity.place_id} {names.get(activity.place_id, '')} "
                f"{activity.meal_type or ''} cost={cost.min}-{cost.max}")
            previous = activity.place_id
        if day.return_travel_minutes:
            lines.append(f"  RETURN -> {display_id(day.end_location_id)}: {day.return_travel_minutes} min; arrival {day.return_time}")
        route = result.metrics["routes"][day.day-1]
        lines.append("  Route: " + " -> ".join(display_id(pid) for pid in route))
    metrics = result.metrics
    lines.extend(["", f"Visited: {metrics['visited_ids']}; meals={metrics['meals_scheduled']}; hotel={metrics['hotel_id'] or 'N/A'}; nights={metrics['hotel_nights']}",
        f"Unscheduled candidates: {[p.place_id for p in result.itinerary.dropped_places]}",
        f"Visit={metrics['visit_minutes']} min; meals={metrics['meal_minutes']} min; travel={metrics['travel_minutes']} min; waiting between activities={metrics['waiting_minutes']} min",
        f"Distance={metrics['distance_m']} m (measured; not an objective component)",
        f"Place score={metrics['total_score_places']}; hotel score={metrics['hotel_score'] if metrics['hotel_score'] is not None else 'N/A'}; score_budget=N/A (design section 7.3)",
        f"Modeled cost in scope={metrics['total_cost']['min']}-{metrics['total_cost']['max']} {result.itinerary.currency}; breakdown={metrics['breakdown']}",
        f"Remaining budget (max basis)={budget-metrics['total_cost']['max'] if budget is not None else 'N/A (unlimited)'}",
        f"Utility={metrics['utility']:.7f}; components={metrics['objective_components']}",
        f"Native objective={result.statistics['objective_value']}; best bound={result.statistics['best_objective_bound']}; wall={result.statistics['wall_time_seconds']:.3f}s",
        "Virtual first/last transfers are unknown in reality; model edges are zero."])
    if validation:
        lines.append("Validation: " + ("PASS" if validation.validation.is_valid else "FAIL"))
        lines.append("Rule groups: " + str(validation.groups))
        lines.extend("  " + f.message for f in validation.validation.violations)
    return "\n".join(lines)


def compare_text(draft, final, draft_validation, final_validation, budget):
    lines = ["Draft and final have different hotel/boundary scopes.", "Metric | Draft | Final | Difference"]
    if not draft.metrics or not final.metrics:
        return "\n".join(lines+[f"Status | {draft.native_status} | {final.native_status} | N/A"])
    values = [("Attractions/cafes visited", len(draft.metrics["visited_ids"]), len(final.metrics["visited_ids"])),
        *[(key, draft.metrics[key], final.metrics[key]) for key in ("meals_scheduled", "travel_minutes", "distance_m", "waiting_minutes", "total_score_places")],
        *[(group+" cost max", draft.metrics["breakdown"][group]["max"], final.metrics["breakdown"][group]["max"])
          for group in ("accommodation", "food", "transport")
          if group in draft.metrics["breakdown"] and group in final.metrics["breakdown"]],
        ("Total cost max", draft.metrics["total_cost"]["max"], final.metrics["total_cost"]["max"]),
        ("Solver wall seconds", draft.statistics["wall_time_seconds"], final.statistics["wall_time_seconds"])]
    if budget is not None:
        values.append(("Remaining budget", budget-draft.metrics["total_cost"]["max"], budget-final.metrics["total_cost"]["max"]))
    lines.extend(f"{key} | {a} | {b} | {b-a}" for key, a, b in values)
    lines.extend([f"Validation | {draft_validation.validation.is_valid} | {final_validation.validation.is_valid} | N/A",
                  f"Draft routes: {draft.metrics['routes']}", f"Final routes: {final.metrics['routes']}"])
    return "\n".join(lines)
