"""Interactive PowerShell CLI and equivalent flags for repeatable experiments."""
import argparse
from datetime import date
from pathlib import Path
import sys

from ai.planning.mock_data import DEFAULT_MOCK, RunOptions, load_mock, select_candidates
from ai.planning.configuration import default_solver_config
from shared.contracts import SolverConfig
from ai.planning.reporting import LOG_ROOT
from ai.planning.standalone import execute_run


def prompt_value(title, parse, *, default=None, input_fn=input, emit=print):
    while True:
        raw = input_fn(title+": ").strip()
        if not raw and default is not None:
            return default
        try:
            return parse(raw)
        except (ValueError, TypeError) as exc:
            emit("Invalid input: "+str(exc))


def yes_no(value):
    value = value.lower()
    if value in {"y", "yes", "1"}:
        return True
    if value in {"n", "no", "0"}:
        return False
    raise ValueError("Use y or n")


def positive(value):
    number = int(value)
    if number < 1:
        raise ValueError("Must be at least 1")
    return number


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise ValueError("Must be nonnegative")
    return number


def meal_list(value):
    return [] if value.strip().lower() in {"", "none", "disabled"} else [v.strip().lower() for v in value.split(",")]


def interactive_options(dataset, *, input_fn=input, emit=print):
    def selection(value):
        if value.strip():
            dataset.select(value)
        return value
    while True:
        try:
            must_visit = prompt_value("Địa điểm bắt buộc must_visit (Enter = không có)", selection, input_fn=input_fn, emit=emit)
            optional = prompt_value("Địa điểm đề xuất optional_places (gồm ứng viên quán ăn/khách sạn)", selection, input_fn=input_fn, emit=emit)
            selected, _, _ = select_candidates(dataset, must_visit, optional)
            days = prompt_value("Số ngày", positive, input_fn=input_fn, emit=emit)
            defaults = prompt_value("Dùng cấu hình chuyến đi mặc định? [Y/n]", yes_no, default=True, input_fn=input_fn, emit=emit)
            if defaults:
                options = RunOptions(days=days)
                options.validate_for(selected)
                return must_visit, optional, options
            def ask(title, parse=str, default=""):
                return prompt_value(title, parse, default=default, input_fn=input_fn, emit=emit)
            budget_raw = ask("Ngân sách VND (Enter = không giới hạn)")
            budget = None if budget_raw == "" else nonnegative(budget_raw)
            start = ask("Ngày bắt đầu YYYY-MM-DD [2026-12-14]", date.fromisoformat, date(2026, 12, 14))
            windows = []
            for day in range(1, days+1):
                left = ask(f"Ngày {day} giờ bắt đầu [08:00]", str, "08:00")
                right = ask(f"Ngày {day} giờ kết thúc [21:00]", str, "21:00")
                windows.append((left, right))
            meals = [meal for meal, label in (("breakfast", "ăn sáng"), ("lunch", "ăn trưa"), ("dinner", "ăn tối"))
                     if ask(f"Bắt buộc {label}? [y/N]", yes_no, False)]
            nights = ask(f"Số đêm lưu trú [{days-1}]", nonnegative, days-1)
            target_raw = ask("Số điểm tham quan/cafe mong muốn mỗi ngày (Enter = không áp dụng)")
            options = RunOptions(days=days, budget=budget, start_date=start, daily_windows=windows,
                meals=meals, nights=nights, target_activities_per_day=None if target_raw == "" else nonnegative(target_raw))
            options.validate_for(selected)
            return must_visit, optional, options
        except ValueError as exc:
            emit("Cấu hình không hợp lệ: "+str(exc)+". Vui lòng nhập lại.")


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--mock", type=Path, default=DEFAULT_MOCK)
    p.add_argument("--log-root", type=Path, default=LOG_ROOT, help=f"Log directory (default: {LOG_ROOT})")
    p.add_argument("--must-visit", help='Địa điểm tham quan/cafe bắt buộc, ví dụ "A B C"')
    p.add_argument("--optional-places", help='Ứng viên đề xuất, gồm nhà hàng/khách sạn; ALL chọn cả kho')
    p.add_argument("--days", type=positive)
    p.add_argument("--budget", type=nonnegative)
    p.add_argument("--start-date", type=date.fromisoformat, default=date(2026, 12, 14))
    p.add_argument("--day-start", default="08:00")
    p.add_argument("--day-end", default="21:00")
    p.add_argument("--daily-windows", help="Per-day windows, e.g. 08:00-21:00,09:00-18:00")
    p.add_argument("--meals", type=meal_list, default=[])
    p.add_argument("--nights", type=nonnegative)
    p.add_argument("--target-activities-per-day", type=nonnegative)
    technical = p.add_argument_group("Cấu hình kỹ thuật phục vụ kiểm thử (không hỏi trong CLI tương tác)")
    technical.add_argument("--time-limit", type=positive)
    technical.add_argument("--seed", type=int)
    technical.add_argument("--workers", type=positive, help="CP-SAT workers (1-64)")
    return p


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    args = parser().parse_args(argv)
    try:
        dataset = load_mock(args.mock)
        print(f"Mock dataset loaded ({len(dataset.records)} places). Detailed data is recorded in the run logs.")
        config = default_solver_config().model_dump()
        for flag, field in ((args.time_limit, "time_limit_seconds"), (args.seed, "random_seed"), (args.workers, "num_workers")):
            if flag is not None:
                config[field] = flag
        solver_config = SolverConfig(**config)
        if args.must_visit is not None or args.optional_places is not None or args.days is not None:
            if args.days is None:
                raise ValueError("--days is required with --must-visit/--optional-places")
            options = RunOptions(days=args.days, budget=args.budget, start_date=args.start_date,
                day_start=args.day_start, day_end=args.day_end,
                daily_windows=[tuple(v.split("-")) for v in args.daily_windows.split(",")] if args.daily_windows else [],
                meals=args.meals, nights=args.nights, target_activities_per_day=args.target_activities_per_day, solver_config=solver_config)
            outcome = execute_run(dataset, args.must_visit or "", options, optional_places=args.optional_places or "", log_root=args.log_root)
            return 0 if outcome.final is not None and outcome.error is None else 1
        while True:
            must_visit, optional, options = interactive_options(dataset)
            options.solver_config = solver_config.model_copy(deep=True)
            outcome = execute_run(dataset, must_visit, options, optional_places=optional, log_root=args.log_root)
            if not prompt_value("Chay tiep? [y/N]", yes_no, default=False):
                return 0 if outcome.final is not None and outcome.error is None else 1
    except (ValueError, OSError) as exc:
        print("Input error: "+str(exc))
        return 2
    except (EOFError, KeyboardInterrupt):
        print("\nStopped by user. Existing logs are retained.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
