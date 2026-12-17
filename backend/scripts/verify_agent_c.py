"""Run the real upstream workflow and standalone Agent C on read-only PostgreSQL."""
import argparse
import asyncio
import json
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from ai.agents.budget.contracts import BudgetEvaluation, BudgetInput
from ai.interface import build_orchestrator, run_turn
from ai.logging import configure_ai_logging, diagnostic_scope, runtime_trace, trace_paths, traced
from ai.trace_view import resolve
from app.core.config import Settings
from app.db.session import Database
from app.repositories.budget_catalog import BudgetCatalog
from app.services.budget import build_budget_agent

PROMPTS = {
    "dalat": ("Lập lịch du lịch Đà Lạt ngày 20/12/2026 trong 1 ngày từ 09:00 đến 17:00. "
              "Đoàn 2 người lớn, 0 trẻ em. Ngân sách 700.000 VND tổng cho cả hai, chỉ gồm ăn uống và vé tham quan. "
              "Ưu tiên ăn uống, thích thiên nhiên và ẩm thực địa phương, nhịp thư thả, đi xe máy. Phải ghé Chợ Đà Lạt. "
              "Muốn ăn trưa và ghé quán cà phê. Múi giờ Asia/Ho_Chi_Minh."),
    "hue": ("Lập lịch đi Huế từ trưa 21/12/2026 đến 17:00 ngày 22/12/2026, 2 người lớn và 0 trẻ em. "
            "Ngân sách 900.000 VND mỗi người cho ăn uống, lưu trú, vé tham quan và đi lại. "
            "Thích lịch sử và ẩm thực Huế, nhịp thư thả, đi taxi. Phải ghé Ngọ Môn và Điện Thái Hòa. "
            "Múi giờ Asia/Ho_Chi_Minh."),
}
PROMPTS["dalat_high"] = PROMPTS["dalat"].replace("700.000 VND", "4.000.000 VND")
PROMPTS["dalat_tight"] = PROMPTS["dalat"].replace("700.000 VND", "100.000 VND")
PROMPTS["da_nang"] = (
    "Đi Đà Nẵng ngày 20/12/2026 từ 08:00 đến 19:00, 2 người lớn, 0 trẻ em, đi taxi, nhịp vừa phải. "
    "Ngân sách 1.500.000 VND mỗi người, chỉ gồm ăn uống và vé tham quan. "
    "Ưu tiên vui chơi và tham quan, thích công viên giải trí, bảo tàng và trải nghiệm văn hóa. "
    "Muốn ăn trưa món địa phương. Múi giờ Asia/Ho_Chi_Minh."
)
PROMPTS["optional_estimate"] = (
    "Đi Đà Lạt ngày 20/12/2026 từ 09:00 đến 20:00, 2 người lớn, 0 trẻ em, đi xe máy, nhịp thư thả. "
    "Ngân sách tổng đoàn 1.000.000 VND cho ăn uống và vé tham quan. Ưu tiên ăn uống, "
    "thích quán cơm gia đình và đặc sản địa phương, muốn ăn trưa và tối, ghé một quán cà phê. "
    "Phải ghé Chợ Đà Lạt. Múi giờ Asia/Ho_Chi_Minh."
)
PROMPTS["must_visit_budget"] = (
    "Đi Huế ngày 21/12/2026 từ 08:00 đến 17:00, 2 người lớn, 0 trẻ em, đi taxi, nhịp thư thả. "
    "Ngân sách cứng 50.000 VND mỗi người cho ăn uống và vé tham quan. "
    "Thích kiến trúc cung đình và món ăn Huế. Bắt buộc ghé Ngọ Môn và Điện Thái Hòa. "
    "Múi giờ Asia/Ho_Chi_Minh."
)
EXPECTED_BUDGETS = {
    "dalat": (350000, "GROUP", 0),
    "dalat_high": (2000000, "GROUP", 0),
    "dalat_tight": (50000, "GROUP", 0),
    "hue": (900000, "PERSON", 1),
    "da_nang": (1500000, "PERSON", 0),
    "optional_estimate": (500000, "GROUP", 0),
    "must_visit_budget": (50000, "PERSON", 0),
}


class ObservedCatalog(BudgetCatalog):
    def __init__(self, engine):
        super().__init__(engine)
        self.semantic_queries = []

    async def fetch_candidates_by_taxonomy(self, city, timezone, taxonomy, **kwargs):
        places = await super().fetch_candidates_by_taxonomy(city, timezone, taxonomy, **kwargs)
        if kwargs.get("embedding") is not None:
            self.semantic_queries.append({"taxonomy": taxonomy, "results": len(places),
                                          "model": kwargs["embedding_model"]})
        return places


def provider_blocked(error):
    return any(marker in str(error).lower() for marker in (
        "timeout", "not_configured", "unavailable", "authentication", "llm_request_error",
        "llm_transient_error", "api_connection",
    ))


def verify(input_data, evaluation, case):
    items = {item.place_id: item for item in evaluation.places}
    assert len(items) == len(input_data.places)
    for place in input_data.places:
        item = items[place.place_id]
        assert item.candidate == place
        assert item.place_score == (place.recommendation.score.place_score if place.recommendation else None)
        if place.source.type == "user_requested":
            assert item.must_visit
        for rating in item.ratings:
            if item.price_status == "UNKNOWN":
                assert rating.budget_score is None
    roles = {(item.group, rating.role) for item in items.values() for rating in item.ratings}
    for group, role in roles:
        ranked = sorted(
            (rating.budget_rank, -rating.budget_score,
             -(item.place_score if item.place_score is not None else float('-inf')), item.place_id)
            for item in items.values() for rating in item.ratings
            if (item.group, rating.role) == (group, role) and rating.budget_score is not None
        )
        assert [row[0] for row in ranked] == list(range(1, len(ranked) + 1))
        assert [row[1:] for row in ranked] == sorted(row[1:] for row in ranked)
    budget = evaluation.trip_budget
    expected_amount, basis, nights = EXPECTED_BUDGETS[case]
    assert (budget.total_per_person, budget.amount_basis, budget.accommodation_nights) == (
        expected_amount, basis, nights), "unexpected_budget_basis_amount_or_nights"
    assert (budget.transport_reserve_per_person > 0) == (case == "hue"), "unexpected_transport_reserve"
    assert sum(item.must_visit for item in items.values()) >= {
        "dalat": 1, "dalat_high": 1, "dalat_tight": 1, "hue": 2, "must_visit_budget": 2,
        "optional_estimate": 1,
    }.get(case, 0)
    if case == "hue":
        required = [item for item in items.values() if item.must_visit]
        assert len(required) == 2 and required[0].shared_product_key
        assert required[0].shared_product_key == required[1].shared_product_key, "shared_pass_not_detected"
    if case == "optional_estimate":
        assert any(not item.must_visit and item.price_estimation_evidence for item in items.values()), (
            "no_accepted_optional_llm_estimate")
    if case == "must_visit_budget":
        assert any(item.must_visit and any(w in item.warnings for w in (
            "must_visit_price_unknown", "must_visit_above_total_budget",
        )) for item in items.values()), "no_required_budget_warning"
    assert sum(budget.group_budgets.values()) <= budget.total_per_person
    for group, amount in budget.group_budgets.items():
        assert sum(role.count * role.reference_budget for role in budget.references if role.group == group) <= amount
    assert BudgetEvaluation.model_validate_json(evaluation.model_dump_json()) == evaluation


async def upstream(settings, catalog, prompt, conversation_id):
    graph = build_orchestrator(settings, place_catalog=catalog, stop_after="place_agent")
    turn = await run_turn(settings, graph=graph, current_date=date(2026, 12, 12),
                          conversation_id=conversation_id, content=prompt)
    run = turn.run
    if run is None:
        return None, {"error": turn.error or "no_workflow",
                      "parsed_request": turn.request.model_dump(mode="json") if turn.request else None}
    steps = [event.get("step", event.get("event")) for event in run.history]
    evidence = {"steps": steps, "errors": [error.model_dump(mode="json") for error in run.errors],
                "questions": [q.model_dump(mode="json") for q in run.pending_questions]}
    assert "budget_module" not in steps and "planner" not in steps
    required = ("request_parser", "destination_agent", "constraint_planner", "place_agent")
    evidence["outputs"] = {
        key: value.model_dump(mode="json") if key != "place_agent" else
        [place.model_dump(mode="json") for place in value]
        for key in required if (value := run.outputs.get(key)) is not None
    }
    if turn.error or any(key not in run.outputs for key in required) or not run.outputs["place_agent"]:
        if turn.error:
            evidence["error"] = turn.error
        return None, evidence
    input_data = BudgetInput(request=run.outputs["request_parser"], destination=run.outputs["destination_agent"],
                             time_constraints=run.outputs["constraint_planner"], places=run.outputs["place_agent"],
                             recommendation_report=run.recommendation_report)
    return input_data, evidence


def collect_trace(paths):
    stage_names = {
        "llm_orchestrator": "llm_orchestrator", "llm_composer": "llm_composer", "destination_agent": "agent_a",
        "constraint_planner": "time_constraint_planner", "place_agent": "agent_b", "agent_c": "agent_c",
        "budget_module": "agent_c", "planning_input_builder": "score_aggregation",
    }
    timing, calls = Counter(), Counter()
    price_outputs, provider_errors = [], []
    for path in paths:
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        spans = {event["span_id"]: event for event in events if event["event_type"] == "span"}
        for event in events:
            kind, step = event["event_type"], event["step"]
            if kind == "span" and step in stage_names and event["phase"] != "started":
                timing[stage_names[step]] += event["duration_ms"]
            if kind == "llm.provider_request":
                parent = event["parent_span_id"]
                while parent in spans and spans[parent]["step"] not in stage_names:
                    parent = spans[parent]["parent_span_id"]
                calls[stage_names[spans[parent]["step"]] if parent in spans else "unattributed"] += 1
            if kind == "llm.response" and event["phase"] == "received":
                result = resolve(event["result"], path.parent)
                if result.get("agent") == "budget_price_estimation":
                    price_outputs.append(result["output"])
            if kind == "agent.event" and event["phase"] == "llm_error":
                provider_errors.append(resolve(event["error"], path.parent)
                                       or resolve(event["result"], path.parent))
    return {"duration_ms": {key: round(value, 1) for key, value in timing.items()},
            "llm_calls": dict(calls), "llm_total": sum(calls.values()),
            "llm_price_outputs": price_outputs, "llm_errors": provider_errors}


async def run(args):
    conversation_id = f"agent-c-test-{uuid4()}"
    with TemporaryDirectory(prefix="agent-c-trace-") as trace_root:
        configure_ai_logging(trace_root)
        with runtime_trace(enabled=True), diagnostic_scope(conversation_id=conversation_id, run_id=uuid4()):
            report = await run_case(args, conversation_id)
        report["telemetry"] = collect_trace(trace_paths(conversation_id=conversation_id, root=trace_root))
    if report["status"] == "PASS" and args.mode == "live":
        calls = report["telemetry"]["llm_calls"]
        if not calls.get("llm_orchestrator") or not calls.get("agent_b") or not calls.get("agent_c"):
            report.update(status="FAIL", error="real_llm_calls_not_verified")
    return report


async def run_case(args, conversation_id):
    report = {"mode": args.mode, "transaction_read_only": None, "case": args.case,
              "input_text": PROMPTS[args.case], "status": "FAIL"}
    db = None
    stage = "configuration"
    try:
        overrides = {"llm_timeout_seconds": args.llm_timeout} if args.llm_timeout is not None else {}
        settings = Settings(place_recommendation_enabled=True, places_response_cache=False, **overrides)
        if settings.llm_provider != "openai":
            report.update(status="BLOCKED", blocker="live_llm_not_configured")
            return report
        stage = "postgres_connection"
        db = Database(settings)
        engine = db.engine.execution_options(postgresql_readonly=True)
        with engine.connect() as conn:
            report["transaction_read_only"] = conn.execute(text("SHOW transaction_read_only")).scalar_one()
            assert report["transaction_read_only"] == "on"
        catalog = ObservedCatalog(engine)
        stage = "upstream"
        data, evidence = await upstream(settings, catalog, PROMPTS[args.case], conversation_id)
        report["upstream"] = evidence
        report["semantic_queries"] = catalog.semantic_queries
        if data is None:
            report["stage"] = stage
            if provider_blocked(evidence):
                report.update(status="BLOCKED", blocker="upstream_provider_unavailable")
            return report
        report["budget_input"] = data.model_dump(mode="json")
        assert all(p.data_quality.source == "places_db" for p in data.places)
        if not catalog.semantic_queries:
            report.update(status="BLOCKED", stage=stage, blocker="real_embedding_not_used")
            return report
        stage = "live_price_projection"
        agent = build_budget_agent(settings, catalog=catalog)
        if args.mode == "integration":
            from ai.agents.budget.prices import normalize_price, profile, snapshot_matches

            rows = await catalog.fetch_prices([p.place_id for p in data.places])
            assert {row.place_id for row in rows} == {p.place_id for p in data.places}
            places = {p.place_id: p for p in data.places}
            projection = []
            for row in rows:
                meta = agent.metadata.rows.get(row.place_id)
                place = places[row.place_id]
                _, role, unit = profile(place.category, place.types, place.name, meta)
                prices = normalize_price(row, meta, role, unit, children=data.request.travelers.children)
                projection.append({"place_id": row.place_id, "raw": row.price,
                                   "snapshot_match": bool(meta and snapshot_matches(row.price or {}, meta)),
                                   "normalized": prices.model_dump(mode="json")})
            assert any(item["normalized"]["price_min"] is not None for item in projection)
            report["price_projection"] = projection
        stage = "agent_c"
        result = await traced("agent_c")(agent.evaluate)(data)
        report["budget_output"] = result.model_dump(mode="json")
        failures = [w for w in result.trip_budget.warnings
                    if w.startswith(("budget_preferences:", "spending_strategy:", "price_estimation:"))]
        if any(provider_blocked(w) or "LLM_TRANSIENT_ERROR" in w for w in failures):
            report.update(status="BLOCKED", blocker="agent_c_provider_unavailable")
        else:
            verify(data, result, args.case)
            assert result.llm_calls["budget_preferences"] == result.llm_calls["spending_strategy"] == 1
            if not failures and not any(w.endswith("_fallback") for w in result.trip_budget.warnings):
                report["status"] = "PASS"
    except OperationalError as exc:
        cause = str(exc.orig).casefold()
        category = next((kind for marker, kind in (
            ("password authentication failed", "authentication"),
            ("could not translate host", "dns"),
            ("permission denied", "network_permission"),
            ("timeout", "timeout"),
            ("timed out", "timeout"),
            ("connection refused", "refused"),
            ("network is unreachable", "network_unreachable"),
        ) if marker in cause), "connection_failure")
        report.update(status="BLOCKED", blocker=category, stage=stage)
    except Exception as exc:
        code = getattr(exc, "code", type(exc).__name__)
        report.update(stage=stage, error=code)
        if isinstance(exc, AssertionError):
            report["assertion"] = str(exc) or f"verify_agent_c.py:{exc.__traceback__.tb_next.tb_lineno}"
        if stage == "configuration" or provider_blocked(code):
            report.update(status="BLOCKED", blocker=code)
    finally:
        if db:
            db.dispose()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["integration", "live"], required=True)
    parser.add_argument("--case", choices=list(PROMPTS), required=True)
    parser.add_argument("--llm-timeout", type=float)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(run(args))
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(args.mode, args.case, result["status"], result.get("blocker", result.get("error", "")))
    raise SystemExit(0 if result["status"] == "PASS" else 2 if result["status"] == "BLOCKED" else 1)
