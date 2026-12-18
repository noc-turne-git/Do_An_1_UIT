"""Vietnamese run reports rendered from inputs, callbacks and validated outputs."""
from datetime import timedelta

from ai.planning.constraints import VIRTUAL_START, VIRTUAL_END, clock, legacy_transport_rate
from ai.planning.mock_data import MockPlace
from ai.planning.utils.travel_matrix import edge_cost

FILES = ("01_Input.md", "02_Processing.md", "03_Result.md")
KINDS = {"visit": "Tham quan/cafe", "meal": "Ăn uống", "hotel_breakfast": "Ăn sáng tại khách sạn",
         "check_in": "Nhận phòng", "check_out": "Trả phòng"}
MEAL_NAMES = {"breakfast": "Sáng", "lunch": "Trưa", "dinner": "Tối"}
RULE_NAMES = {"input_integrity": "Đầu vào và danh tính chuyến đi", "price_integrity": "Khoảng giá và nguồn chi phí",
    "travel_time": "Thời gian di chuyển", "overlap": "Không chồng lấn", "opening_hours": "Giờ mở cửa",
    "visit_duration": "Thời lượng", "day_start_window": "Giờ bắt đầu ngày", "day_end_window": "Giờ kết thúc ngày",
    "meal_window": "Bữa ăn", "activity_count": "Giới hạn số hoạt động", "rest_time": "Thời gian nghỉ",
    "must_visit": "Địa điểm bắt buộc, không lặp", "budget": "Ngân sách cứng", "summary_consistency": "Số liệu tổng kết và Utility",
    "candidate_scope": "Phạm vi ID đã nhập", "route": "Tuyến liên thông và đầu mút", "hotel": "Lưu trú và ăn sáng khách sạn",
    "score": "Tổng điểm", "distance": "Khoảng cách", "waiting": "Thời gian chờ"}
STATUS = {"OPTIMAL": "Đã chứng minh tối ưu theo mô hình và trọng số hiện tại.",
    "FEASIBLE": "Có lời giải khả thi; chưa chứng minh tối ưu toàn cục.",
    "INFEASIBLE": "Đã chứng minh không có lời giải đáp ứng toàn bộ ràng buộc của phase.",
    "UNKNOWN": "Chưa tìm được lời giải/kết luận trong giới hạn; không đồng nghĩa vô nghiệm.",
    "MODEL_INVALID": "Mô hình không hợp lệ; xem dữ liệu kỹ thuật, không có lịch được trích xuất."}


def cell(value):
    if value is None:
        return "N/A"
    if isinstance(value, float):
        value = str(int(value)) if value.is_integer() else f"{value:.10g}"
    return str(value).replace("|", "\\|").replace("\n", "<br>")


def table(headers, rows):
    return "\n".join(["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |",
                       *("| " + " | ".join(cell(v) for v in row) + " |" for row in rows)]) + "\n"


def phase_name(name):
    return "Phase 1 — Lịch nháp" if name == "phase_1_draft" else "Phase 2 — Lưu trú và tối ưu lại"


def location(value):
    return {VIRTUAL_START: "Điểm xuất phát ảo", VIRTUAL_END: "Điểm kết thúc ảo"}.get(value, value)


def route_text(routes):
    def label(node):
        if ":" in node:
            pid, kind = node.split(":", 1)
            return f"{pid} ({MEAL_NAMES.get(kind, KINDS.get(kind, kind))})"
        return location(node)
    return "\n".join(f"Ngày {i+1}: " + " → ".join(label(v) for v in route) for i, route in enumerate(routes))


def cost_text(cost):
    return f"{cost['min']}–{cost['max']}" if cost is not None else "N/A"


class MarkdownReports:
    def __init__(self, root):
        self.root = root
        self.objectives = {}
        self.inputs = {}
        self.summaries = {}
        for name, title in zip(FILES, ("Đầu vào chuyến đi", "Quá trình xử lý", "Kết quả lập lịch")):
            (root/name).write_text(f"# {title}\n\n", encoding="utf-8")

    def append(self, text):
        with (self.root/FILES[1]).open("a", encoding="utf-8") as stream:
            stream.write(text+"\n\n")

    def input(self, dataset, must_visit, optional_places, options, selected=()):
        lines = ["# Đầu vào chuyến đi", "", "## Yêu cầu người dùng", "",
            table(["Thông tin", "Giá trị"], [("Địa điểm bắt buộc (must_visit)", must_visit or "Không có"),
                ("Ứng viên đề xuất (optional_places)", optional_places or "Không có"), ("Số ngày", options.days),
                ("Ngày bắt đầu", options.start_date), ("Số đêm lưu trú", options.stay_nights),
                ("Ngân sách VND", options.budget if options.budget is not None else "Không giới hạn"),
                ("Bữa ăn bắt buộc mỗi ngày", ", ".join(MEAL_NAMES.get(m, m) for m in options.meals) or "Không có"),
                ("Số điểm tham quan/cafe mong muốn mỗi ngày", options.target_activities_per_day
                 if options.target_activities_per_day is not None else "Không cấu hình — không phạt số điểm")]),
            table(["Ngày", "Ngày lịch", "Khung hoạt động"], [(i+1, options.start_date+timedelta(days=i), f"{a}–{b}")
                for i, (a, b) in enumerate(options.daily_windows or [(options.day_start, options.day_end)]*options.days)]),
            "## Cấu hình kỹ thuật nội bộ", "",
            table(["Thông số", "Giá trị"], list(options.solver_config.model_dump().items())+list(options.weights.model_dump().items())),
            "Trọng số mặc định: U = 1.0 × S − 0.3 × T − 0.2 × C − 0.5 × P. Không suy trọng số bằng LLM.",
            "", f"Nguồn mock: `{dataset.path.resolve()}`. SHA-256: `{dataset.sha256}`.",
            "Mọi giá trị là mock; chi phí cho một nhóm kiểm thử cố định/một phòng, không tự nhân số người.", "",
            "## Những ứng viên thực sự được nhập", ""]
        places = [r for r in selected if isinstance(r, MockPlace)]
        hotels = [r for r in selected if not isinstance(r, MockPlace)]
        lines += [table(["ID", "Tên", "Category", "Types", "Vĩ độ", "Kinh độ", "Cluster"],
            [(r.place_id, r.name, r.category, ", ".join(r.place.types), r.place.latitude, r.place.longitude, r.place.cluster_id) for r in places]),
            table(["ID", "Thời lượng (phút)", "Điểm địa điểm", "Múi giờ", "Lịch mở cửa đầy đủ"],
            [(r.place_id, r.place.visit_duration_typical, r.place.score_places, r.place.opening_hours.timezone, self.hours(r.place.opening_hours)) for r in places]),
            table(["ID", "Giá min", "Giá max", "Tiền tệ", "Trạng thái giá", "Độ tin cậy", "score_budget (chỉ hiển thị)"],
            [(r.place_id, r.place.estimated_total_cost.min, r.place.estimated_total_cost.max, r.place.estimated_total_cost.currency,
              r.place.price_status, r.place.price_confidence_score, r.score_budget) for r in places]),
            "### Khách sạn đầu vào", "",
            table(["ID", "Tên", "Vĩ độ", "Kinh độ", "Điểm", "Giá/đêm", "Tiền tệ"],
            [(h.place_id, h.name, h.latitude, h.longitude, h.score, h.nightly_cost, h.currency) for h in hotels]),
            table(["ID", "Giờ nhận phòng từ", "Hạn trả phòng", "Bao gồm sáng", "Giờ ăn sáng", "Phút ăn sáng"],
            [(h.place_id, h.check_in, h.check_out, "Có" if h.breakfast_included else "Không",
              f"{h.breakfast_start}–{h.breakfast_end}", h.breakfast_duration_minutes) for h in hotels]),
            "Nhà hàng/khách sạn là ứng viên dịch vụ trong optional_places; nhà hàng được chọn theo bữa, khách sạn theo nhu cầu lưu trú."]
        (self.root/FILES[0]).write_text("\n".join(lines)+"\n", encoding="utf-8")

    @staticmethod
    def hours(hours):
        groups = {}
        for h in hours.weekly_schedule:
            text = "Đóng cửa" if h.is_closed else f"{h.open}–{h.close}"
            groups.setdefault(text, []).append(str(h.weekday))
        rows = [f"Thứ ISO {','.join(days)}: {text}" for text, days in groups.items()]
        rows += [f"Ngoại lệ {h.date}: {'Đóng cửa' if h.is_closed else str(h.open)+'–'+str(h.close)}; {h.note or ''}" for h in hours.special_hours]
        return "\n".join(rows)+"\nNgày không có trong lịch: đóng cửa."

    def matrices(self, name, p):
        lines = [f"## Ma trận thực sự dùng cho {phase_name(name)}", "",
            "Cạnh ảo bằng 0 trong mô hình; chi phí/thời gian đến đầu mút ảo ngoài thực tế chưa xác định.",
            f"Phương tiện: {p.travel_time_matrix.mode}. Nhận/trả phòng: {p.hotel_service_minutes} phút mỗi hoạt động khi có lưu trú.", ""]
        matrices = [("Thời gian (phút)", p.travel_time_matrix.values),
                    ("Khoảng cách (mét)", p.travel_distance_matrix.values)]
        if (rate := legacy_transport_rate(p)) is not None:
            matrices.append(("Chi phí di chuyển (VND)",
                             [[edge_cost(v, rate) for v in row] for row in p.travel_distance_matrix.values]))
        for title, values in matrices:
            lines += [f"### {title}", "", table(["Từ / Đến", *p.travel_time_matrix.locations],
                [(pid, *row) for pid, row in zip(p.travel_time_matrix.locations, values)])]
        with (self.root/FILES[0]).open("a", encoding="utf-8") as stream:
            stream.write("\n"+"\n".join(lines)+"\n")

    def model(self, name, summary, objective, planning):
        self.objectives[name], self.inputs[name] = objective, planning
        self.summaries[name] = summary
        days = planning["time_constraints"]["days"]
        maxima = [d["target_activity_count"]["max"]["value"] for d in days]
        windows = [d["activity_window"]["start"]["value"]+"–"+d["activity_window"]["end"]["value"] for d in days]
        scope = planning["budget"]
        text = [f"## {phase_name(name)}", "", "### Khởi tạo mô hình CP-SAT", "",
            table(["Nhóm biến", "Số lượng", "Ý nghĩa"], [(key, summary["counts"][key], desc) for key, desc in
                [("visit", "Chọn hoạt động trong ngày"), ("meal", "Chọn nguồn cho từng bữa"), ("start", "Thời điểm bắt đầu"),
                 ("next", "Cạnh nối liên tiếp"), ("hotel", "Chọn một khách sạn")]]),
            f"Tổng {summary['total_variables']} biến và {summary['total_constraints']} ràng buộc. Danh sách chi tiết ở `raw/{name}/model_summary.json` và `model.pbtxt`.", "",
            table(["Nhóm ràng buộc", "Điều kiện áp dụng"], [
                ("Bắt buộc/đề xuất", f"Phải ghé đúng một lần: {', '.join(planning['must_visit_place_ids']) or 'không có'}; các điểm khác được phép bỏ."),
                ("Phạm vi", f"{len(summary['candidate_ids'])} ứng viên hoạt động, {len(summary['hotel_candidate_ids'])} khách sạn; không thêm ID ngoài input."),
                ("Tuyến đường", "Circuit liên thông mỗi ngày; self-loop bỏ node không dùng; cạnh khép vòng ảo không có thời gian/chi phí."),
                ("Thời gian", "start[j] ≥ start[i] + duration[i] + travel[i,j]; đủ ca mở cửa, không chồng lấn, tôn trọng biên ngày cứng."),
                ("Bữa ăn và nghỉ", "Đủ bữa bắt buộc trong cửa sổ tương ứng; nghỉ cứng đủ số phút giữa các hoạt động."),
                ("Ngân sách", f"Chi phí max ≤ {objective['budget_limit'] if objective['budget_limit'] is not None else 'không có trần'}; includes={scope['includes']}, excludes={scope['excludes']}."),
                ("Khách sạn", "Chọn đúng một từ input; nhận/trả phòng và quyền ăn sáng theo ngày lưu trú." if summary["hotel_candidate_ids"] else "N/A — phase chưa mô hình hóa khách sạn.")]),
            "### Công thức chuẩn hóa", "",
            table(["Thành phần", "Công thức", "Mẫu số thực tế và nguồn"], [
                ("S", "min(1, tổng score / mẫu số)", f"{objective['score_denominator']} = 100 × tổng max_activity_count {maxima}; điểm nhà hàng mỗi lần dùng, khách sạn một lần."),
                ("T", "min(1, tổng phút di chuyển / mẫu số)", f"{objective['travel_denominator_minutes']} phút từ các khung ngày {windows}; gồm các chặng từ/về khách sạn được mô hình hóa."),
                ("C", "midpoint(tổng cost min, max) / mẫu số", f"{objective['cost_denominator']} — " + ("ngân sách gốc người dùng, không dùng trần overrun." if objective['cost_denominator_source'] == 'user_budget_amount' else
                    "tham chiếu cố định từ mọi ứng viên đầu vào của phase: tổng max visit + số bữa × max giá quán + max giá phòng × đêm + max giá cạnh × cận số cạnh; chỉ cộng khoản trong phạm vi.")),
                ("P", "Tổng 5 nhóm tỷ lệ qua các ngày / (5 × số ngày)", f"{objective['soft_penalty_mean_denominator']}; nhóm không áp dụng góp 0, không đổi mẫu số trung bình.")]),
            table(["Nhóm phạt", "Quy tắc và mẫu số"], [
                ("Số điểm", "Không áp dụng (0): chưa có target_activities_per_day." if objective['target_activities_per_day'] is None else
                 f"min(1, abs(số visit tham quan/cafe − {objective['target_activities_per_day']}) / (max_count−min_count)); mẫu số từng ngày {objective['count_penalty_denominators']}. Không đếm bữa ăn hay dịch vụ phòng."),
                ("Biên ngày mềm", "Tổng phần vượt hai biên mềm / độ dài khung ngày; chặn trên 1."),
                ("Thiếu nghỉ mềm", f"Phút thiếu / phút nghỉ yêu cầu từng ngày {[d['rest_minutes']['value'] for d in days]}; nghỉ cứng không bị phạt thêm."),
                ("Overrun", f"max(0, cost_max−amount)/(B−amount), với amount={scope['amount']}, B={objective['budget_limit']}." if scope['amount'] is not None and objective['budget_limit'] > scope['amount'] else "N/A — không có khoảng overrun; góp 0."),
                ("Sở thích mềm", f"Số sở thích chưa đáp ứng / số sở thích mềm; mẫu số ngày {[sum(not pref['is_hard'] for pref in d['preferences']) for d in days]}.")]),
            "Mẫu số bằng 0 đóng góp 0. Cố định các mẫu số trước solve, không tính lại theo tập đã được solver chọn. score_budget không tham gia objective.",
            f"Hệ số hữu tỷ nhân LCM={objective['integer_utility_scale']}. Native objective = (LCM × U) × {objective['tie_multiplier']} − tổng start; giờ bắt đầu chỉ phá hòa Utility bằng nhau.",
            "", "### Các solution callback thực tế", "",
            "Đây là những lời giải callback ghi nhận, không phải toàn bộ phương án/nhánh solver đã xét.", "",
            table(["#", "Giây", "Tuyến từng ngày", "Điểm địa điểm", "Phút đi", "Chi phí min–max", "S", "T", "C", "P", "Utility"], [])]
        if name == 'phase_2_final' and 'phase_1_draft' in self.summaries:
            draft = self.summaries['phase_1_draft']
            extra = "\n".join(["### Phần bổ sung so với Phase 1", "", table(["Nhóm biến", "Phase 1", "Phase 2", "Chênh lệch"],
                [(key, draft['counts'][key], summary['counts'][key], summary['counts'][key]-draft['counts'][key]) for key in summary['counts']]),
                f"Khách sạn được xét: {', '.join(summary['hotel_candidate_ids'])}; {planning['hotel_nights']} đêm. Bổ sung chọn đúng một khách sạn, nhận/trả phòng, các chặng khách sạn và quyền ăn sáng. Lịch nháp chỉ là hint, không cố định bất kỳ quyết định nào."])
            text[2:2] = [extra, ""]
        self.append("\n".join(text[:-1]))
        with (self.root/FILES[1]).open("a", encoding="utf-8") as stream:
            stream.write(text[-1])

    def solution(self, record):
        m = record["metrics"]
        values = [record["solution_index"], record["elapsed_seconds"], route_text(m["routes"]), m["total_score_places"],
            m["travel_minutes"], cost_text(m["total_cost"]), *(m["objective_components"][key] for key in ("S_places", "T_travel", "C_total", "P_soft")), m["utility"]]
        # Appended directly to the current phase's callback table.
        with (self.root/FILES[1]).open("a", encoding="utf-8") as stream:
            stream.write("| " + " | ".join(cell(v) for v in values) + " |\n")

    def phase_complete(self, name, result, report, *, elapsed_seconds=None):
        stats = result.statistics
        text = ["", "### Kết thúc phase", "", table(["Trạng thái", "Mục tiêu nguyên", "Cận tốt nhất", "Giây solver", "Giây xử lý đến khi kiểm định", "Số callback", "Validator"],
            [(result.native_status, stats["objective_value"], stats["best_objective_bound"], stats["wall_time_seconds"], elapsed_seconds, stats["callback_solutions"],
              "PASS" if report.validation.is_valid else "FAIL")]), STATUS[result.native_status]]
        if result.metrics:
            m, o = result.metrics, result.objective
            c = m["objective_components"]
            w = o["weights"]
            text += ["", "### Thay số của lời giải tốt nhất trong phase", "",
                table(["Ngày", "Số điểm tham quan/cafe", "Mục tiêu", "Phạt số điểm", "Phạt biên giờ", "Phạt thiếu nghỉ", "Phạt sở thích"],
                    [(d['day'], d['visit_count'], d['target'], d['count'], d['window'], d['rest'], d['preferences'])
                     for d in report.metrics.get('soft_penalties_by_day', [])]),
                f"Phạt overrun = {report.metrics.get('budget_overrun_penalty', 0):.10g} cho mỗi ngày; cộng các ô phạt trong bảng và overrun từng ngày, rồi chia {o['soft_penalty_mean_denominator']} để được P.",
                table(["S", "T", "C", "P", "Utility"], [[c['S_places'], c['T_travel'], c['C_total'], c['P_soft'], m['utility']]]),
                f"S = min(1, {m['total_score_with_hotel']} / {o['score_denominator']}); T = min(1, {m['travel_minutes']} / {o['travel_denominator_minutes']}).",
                (f"C = (({m['total_cost']['min']} + {m['total_cost']['max']}) / 2) / {o['cost_denominator']}." if o['cost_denominator'] else
                 "Mẫu số chi phí bằng 0: C=0 theo quy tắc; không thực hiện phép chia."),
                f"U = {w['alpha']} × {c['S_places']:.10g} − {w['beta']} × {c['T_travel']:.10g} − {w['gamma']} × {c['C_total']:.10g} − {w['delta']} × {c['P_soft']:.10g} = **{m['utility']:.10g}**."]
        else:
            text += ["Không có lời giải để trích xuất; không đọc biến hoặc tạo lịch giả."]
        self.append("\n".join(text))

    def hotels(self, rows):
        self.append("## Phân tích khách sạn sau lịch nháp\n\n" + table(
            ["ID", "Giá/đêm", "Tổng phòng", "Điểm", "Ăn sáng", "Ước tính đi/về hoạt động", "Tổng max dự kiến", "Ngân sách còn lại"],
            [(r['hotel_id'], r['nightly_cost'], r['accommodation_cost'], r['score'], "Có" if r['breakfast_included'] else "Không",
              "\n".join(f"Ngày {d['day']}: tới đầu {d['to_first_minutes']} phút, về từ cuối {d['from_last_minutes']} phút" for d in r['estimated_legs']) or "N/A — chưa có draft",
              r['estimated_total_max'], r['estimated_remaining_budget']) for r in rows]) +
            "\nĐây là phân tích sơ bộ từ draft, không loại hoặc chọn khách sạn. Phase 2 giải lại toàn bộ; hint draft không phải ràng buộc cứng.")

    def results(self, phases, must_ids, optional_ids, options, final, *, error=None, names=None):
        names = names or {}
        lines = ["# Kết quả lập lịch", "", "## Tổng quan", "",
            "Có lịch hoàn chỉnh đã qua validator." if final is not None and not error else "Chưa có lịch hoàn chỉnh đáp ứng yêu cầu; các lịch nháp có sẵn vẫn được giữ.", ""]
        if error:
            lines += [f"Lỗi xử lý: {error}. Chi tiết kỹ thuật ở `raw/error.txt`.", ""]
        lines.append(table(["Phase", "Trạng thái", "Ý nghĩa", "Validator"], [(phase_name(name), r.native_status, STATUS[r.native_status],
            "PASS" if v.validation.is_valid else "FAIL") for name, r, v, _ in phases]))
        for name, r, v, p in phases:
            lines += [f"## {phase_name(name)}", ""]
            if not r.metrics:
                lines += [STATUS[r.native_status], "Không có lịch trình để trình bày.", ""]
            else:
                if not options.stay_nights:
                    lines += ["Không lưu trú: Final sử dụng Draft, Phase 2 N/A; lịch chỉ trình bày một lần.", ""]
                for day in r.itinerary.days:
                    rows = []
                    previous = location(day.start_location_id)
                    previous_id = day.start_location_id
                    indices = {pid: i for i, pid in enumerate(p.travel_distance_matrix.locations)}
                    for index, a in enumerate(day.activities):
                        arrival = int(a.arrival_time[:2])*60+int(a.arrival_time[3:])
                        meters = p.travel_distance_matrix.values[indices[previous_id]][indices[a.place_id]]
                        if a.travel_minutes_from_previous or meters:
                            rows.append((clock(arrival-a.travel_minutes_from_previous), a.arrival_time, "Di chuyển", f"{previous} → {a.place_id}",
                                a.travel_minutes_from_previous, edge_cost(meters, legacy_transport_rate(p))))
                        if a.start_time != a.arrival_time:
                            wait = int(a.start_time[:2])*60+int(a.start_time[3:])-arrival
                            rows.append((a.arrival_time, a.start_time, "Chờ" if index else "Đệm đầu mút mô hình", a.place_id, wait, "N/A"))
                        duration = int(a.departure_time[:2])*60+int(a.departure_time[3:])-int(a.start_time[:2])*60-int(a.start_time[3:])
                        rows.append((a.start_time, a.departure_time, KINDS[a.kind], f"{a.place_id} — {names.get(a.place_id, '')}", duration,
                                     f"{a.estimated_total_cost.min}–{a.estimated_total_cost.max}"))
                        previous = a.place_id
                        previous_id = a.place_id
                    meters = p.travel_distance_matrix.values[indices[previous_id]][indices[day.end_location_id]]
                    if day.return_travel_minutes or meters:
                        end = int(day.return_time[:2])*60+int(day.return_time[3:])
                        rows.append((clock(end-day.return_travel_minutes), day.return_time, "Di chuyển về", location(day.end_location_id),
                                     day.return_travel_minutes, edge_cost(meters, legacy_transport_rate(p))))
                    lines += [f"### Ngày {day.day} — {day.date}", "", table(["Bắt đầu", "Kết thúc", "Hoạt động", "Địa điểm", "Phút", "Chi phí VND"], rows)]
                m = r.metrics
                used = {a.place_id for d in r.itinerary.days for a in d.activities}
                lines += ["### Lựa chọn địa điểm", "", table(["Nhóm", "Được chọn", "Không được chọn"], [
                    ("Bắt buộc", ", ".join(i for i in must_ids if i in used) or "Không có", ", ".join(i for i in must_ids if i not in used) or "Không có"),
                    ("Đề xuất và ứng viên dịch vụ", ", ".join(i for i in optional_ids if i in used) or "Không có", ", ".join(i for i in optional_ids if i not in used) or "Không có")]),
                    "### Thời gian và chi phí", "", table(["Chỉ số", "Giá trị"], [("Phút tham quan/cafe", m['visit_minutes']),
                        ("Phút ăn uống", m['meal_minutes']), ("Phút di chuyển", m['travel_minutes']), ("Phút chờ giữa hoạt động", m['waiting_minutes']),
                        ("Phút dịch vụ phòng", m['hotel_service_minutes']), ("Khoảng cách mét (không phải mục tiêu tối ưu)", m['distance_m']),
                        ("Điểm địa điểm", m['total_score_places']), ("Khách sạn / số đêm", f"{m['hotel_id']} / {m['hotel_nights']}" if m['hotel_id'] else "N/A")]),
                    table(["Khoản chi", "Min–max VND"], [(label, cost_text(m['breakdown'][key])) for key, label in
                        [('activities', 'Tham quan/cafe'), ('food', 'Ăn uống'), ('transport', 'Di chuyển'), ('accommodation', 'Lưu trú')] if key in m['breakdown']]+
                        [("Tổng trong phạm vi ngân sách", cost_text(m['total_cost'])), ("Ngân sách còn lại (trừ cost max)", options.budget-m['total_cost']['max'] if options.budget is not None else "N/A — không giới hạn")]),
                    "Thời gian/chi phí đi đến hoặc rời đầu mút ảo chưa xác định; tổng chờ không tính khoảng đệm tại đầu ngày.", ""]
            lines += ["### Kiểm định độc lập", "", table(["Nhóm kiểm tra", "Kết quả"],
                [(RULE_NAMES.get(rule, rule), "N/A — chưa kiểm tra" if status == "SKIPPED" else status) for rule, status in v.groups.items()])]
            if v.validation.violations:
                lines += [table(["Điều kiện bị vi phạm", "Giá trị thực tế", "Giá trị/điều kiện yêu cầu", "Ngày / ID"],
                    [(RULE_NAMES.get(f.rule, f.rule), f.actual if f.actual is not None else self.actual_context(f, r),
                      f.expected if f.expected is not None else self.expected_context(f, p), f"{f.day or 'N/A'} / {f.place_id or 'N/A'}") for f in v.validation.violations])]
        if len(phases) == 2:
            lines += ["## So sánh Draft và Final", "", "Hai phase có phạm vi lưu trú khác nhau; chi phí/di chuyển tăng không tự có nghĩa chất lượng tối ưu giảm.", ""]
            _, a, av, _ = phases[0]
            _, b, bv, _ = phases[1]
            if a.metrics and b.metrics:
                rows = [(label, a.metrics[key], b.metrics[key], b.metrics[key]-a.metrics[key]) for key, label in
                    [('visit_minutes', 'Phút tham quan/cafe'), ('meals_scheduled', 'Số bữa'), ('travel_minutes', 'Phút di chuyển'),
                     ('waiting_minutes', 'Phút chờ'), ('distance_m', 'Mét'), ('total_score_places', 'Điểm địa điểm')]]
                rows.append(('Số điểm tham quan/cafe', len(a.metrics['visited_ids']), len(b.metrics['visited_ids']), len(b.metrics['visited_ids'])-len(a.metrics['visited_ids'])))
                for group, label in [('accommodation', 'Phòng'), ('food', 'Ăn uống'), ('transport', 'Di chuyển')]:
                    if group not in a.metrics['breakdown'] or group not in b.metrics['breakdown']:
                        continue
                    rows.append((label+' (max)', a.metrics['breakdown'][group]['max'], b.metrics['breakdown'][group]['max'],
                                 b.metrics['breakdown'][group]['max']-a.metrics['breakdown'][group]['max']))
                for bound in ('min', 'max'):
                    x, y = a.metrics['total_cost'][bound], b.metrics['total_cost'][bound]
                    rows.append(('Tổng chi '+bound, x, y, y-x))
                if options.budget is not None:
                    x, y = options.budget-a.metrics['total_cost']['max'], options.budget-b.metrics['total_cost']['max']
                    rows.append(('Ngân sách còn lại', x, y, y-x))
                rows += [("Giây solver", a.statistics['wall_time_seconds'], b.statistics['wall_time_seconds'], b.statistics['wall_time_seconds']-a.statistics['wall_time_seconds']),
                         ("Validator", "PASS" if av.validation.is_valid else "FAIL", "PASS" if bv.validation.is_valid else "FAIL", "N/A")]
                lines += [table(["Chỉ số", "Draft", "Final", "Chênh lệch"], rows), "Tuyến Draft: "+route_text(a.metrics['routes']), "", "Tuyến Final: "+route_text(b.metrics['routes'])]
            else:
                lines += ["N/A cho các số liệu chưa có lời giải; không tạo bảng số liệu giả."]
        (self.root/FILES[2]).write_text("\n".join(lines)+"\n", encoding="utf-8")

    @staticmethod
    def actual_context(finding, result):
        for day in result.itinerary.days:
            if finding.day is not None and day.day != finding.day:
                continue
            for a in day.activities:
                if a.place_id == finding.place_id:
                    return f"{a.place_id}: {a.start_time}–{a.departure_time}; chặng trước {a.travel_minutes_from_previous} phút; giá {a.estimated_total_cost}"
        return f"Trạng thái {result.native_status}; {result.itinerary.summary.model_dump(mode='json')}"

    @staticmethod
    def expected_context(finding, p):
        place = next((x for x in p.candidate_places if x.place_id == finding.place_id), None)
        if place:
            return f"Thời lượng {place.visit_duration_typical} phút; giá {place.estimated_total_cost.min}–{place.estimated_total_cost.max}; " + MarkdownReports.hours(place.opening_hours)
        if finding.rule == 'input_integrity':
            return "Cần lời giải khả thi; trip_id, tiền tệ, ngày và ID phải khớp input."
        return RULE_NAMES.get(finding.rule, finding.rule)+" phải khớp dữ liệu trong 01_Input.md và kết quả tính lại độc lập."
