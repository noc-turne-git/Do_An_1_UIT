"""Live acceptance probe from synthetic Vietnamese chat through Agent B."""
import argparse
import asyncio
import json
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import text

from ai.interface import build_orchestrator, empty_request, recommend_places, run_turn
from ai.logging import configure_ai_logging, diagnostic_scope, diagnostic_snapshot, runtime_trace
from ai.orchestration.clarification_questions import attach_identity
from ai.planning.place_references import resolve_places
from app.core.config import Settings
from app.db.session import Database
from app.repositories.place_catalog import PlaceCatalog
from shared.contracts import DestinationEpisode, PlaceCandidates, TripRequest
from shared.errors import ApplicationError


BASE = ("Lập lịch du lịch ngày 20/12/2026 trong 1 ngày, 2 người lớn và 0 trẻ em. "
        "Ngân sách 3 triệu VND cho cả nhóm, gồm ăn uống và vé tham quan. "
        "Thích thiên nhiên và ẩm thực địa phương, nhịp thư thả, di chuyển bằng xe máy. ")
CASES = {
    "01_explicit": (BASE + "Đi Đà Lạt. Múi giờ Asia/Ho_Chi_Minh.",),
    "02_preferences": ("Mình muốn lập lịch đi trekking nhẹ và ngắm thác, bạn chọn giúp điểm đến.",
                       BASE + "Mình vẫn muốn bạn chọn khu vực, ưu tiên trekking nhẹ và ngắm thác."),
    "03_profile": (BASE + "Chọn giúp khu vực có thiên nhiên và ẩm thực hợp ngân sách và chỉ một ngày.",),
    "04_excluded": (BASE + "Bạn chọn giúp điểm đến, tuyệt đối không đi Đà Lạt.",),
    "05_choice": (BASE + "Phân vân giữa Đà Lạt và Nha Trang. Hãy đề xuất để mình tự chốt.",
                  "Mình chốt phương án Nha Trang."),
    "06_change": (BASE + "Đi Đà Lạt.", "Đổi sang Hội An, đổi sở thích sang chụp ảnh."),
    "07_timezone": (BASE + "Đi Nha Trang.",),
    "08_must": (BASE + "Đi Đà Lạt và bắt buộc ghé Chợ Đà Lạt.",),
    "09_avoid": (BASE + "Đi Đà Lạt và tránh Chợ đêm Đà Lạt.",),
    "10_conflict": (BASE + "Đi Đà Lạt. Chợ Đà Lạt vừa nằm trong must_visit vừa trong avoid_places. "
                    "Giữ nguyên cả hai yêu cầu để báo xung đột.",),
    "11_unsupported": (BASE + "Đi Atlantis.",),
    "12_shortage": (BASE + "Đi Đà Lạt, bắt buộc ghé địa điểm tên Đài Thiên Văn Zeta-999.",),
    "13_combined": (BASE + "Đi Đà Lạt. Phải ghé Chợ Đà Lạt, tránh Chợ đêm Đà Lạt. "
                    "Ngày 1 chỉ tham quan từ 09:00 đến 16:00.",),
}
EXPECTED_CITY = {"01": "Đà Lạt", "05": "Nha Trang", "06": "Hội An", "07": "Nha Trang",
                 "08": "Đà Lạt", "09": "Đà Lạt", "12": "Đà Lạt", "13": "Đà Lạt"}


class ConversationMemory:
    """Keep workflow question identity in memory so the probe cannot write chat data."""
    def prepare_turn(self, request, previous, *, trip_id=None, request_id=None):
        if previous:
            return previous.state.trip_id, previous.state.request_id
        return trip_id, request_id

    def ensure_episode(self, run, policy):
        return DestinationEpisode(request_id=run.state.request_id, episode_id=uuid4(),
            max_destination_rounds=run.state.max_destination_rounds, **policy.model_dump())

    def update_episode_policy(self, run, policy):
        return DestinationEpisode.model_validate(run.state.destination_episode.model_dump() | policy.model_dump())

    def issue_question(self, run, draft, request, *, question_id=None):
        episode = run.state.destination_episode
        destination = draft.kind != "trip_request"
        round_number = (episode.destination_round if destination else run.state.clarification_round) + 1
        issued = attach_identity(draft, question_id=question_id or uuid4(), episode_id=episode.episode_id,
                                 round=round_number, intent_snapshot=episode.selection_intent)
        if destination:
            episode = episode.model_copy(update={"destination_round": round_number})
        return issued, episode, run.state.clarification_round if destination else round_number

    def save(self, *args):
        pass

    sync = save
    save_graph = save
    supersede_questions = save
    answer_question = save


class ObservedCatalog(PlaceCatalog):
    """Record real repository calls and IDs, without logging connection information."""
    def __init__(self, engine):
        super().__init__(engine)
        self.events = []

    async def list_areas(self):
        areas = await super().list_areas()
        self.events.append({"operation": "list_areas", "area_ids": areas})
        return areas

    async def fetch_references(self, city, timezone, references):
        records = await super().fetch_references(city, timezone, references)
        self.events.append({"operation": "fetch_references", "city": city, "refs": references,
                            "matches": [[p.place_id, p.name] for p in records]})
        return records

    async def fetch_candidates_by_taxonomy(self, city, timezone, taxonomy, **kwargs):
        records = await super().fetch_candidates_by_taxonomy(city, timezone, taxonomy, **kwargs)
        vector = kwargs["embedding"]
        self.events.append({"operation": "fetch_candidates", "city": city, "taxonomy": taxonomy,
                            "embedding_dimensions": len(vector) if vector is not None else None,
                            "matches": [[p.place_id, p.name] for p in records]})
        return records


def output(place_result, report):
    artifact = PlaceCandidates(places=place_result, recommendation=report)
    return PlaceCandidates.model_validate_json(artifact.model_dump_json()).model_dump(mode="json")


def provider_blocked(code):
    return any(part in str(code).lower() for part in (
        "timeout", "provider", "not_configured", "unavailable", "authentication", "llm_request_error",
        "api_connection", "operationalerror"))


def capture_turn(turn, start):
    run = turn.run
    capture = {"reply": turn.reply, "error": turn.error, "tool_status": turn.tool_status, "planning_intent": turn.planning}
    if run is None or run.transitions == start:
        return capture
    events = run.history[-(run.transitions - start):]
    parsed = next((e.get("refs_after", {}).get("trip_request_id") for e in events
                   if e.get("step") == "request_parser"), None)
    capture.update(request_artifact=run.artifacts.get(UUID(parsed)) if parsed else None,
        workflow_id=str(run.state.request_id), nodes=[e.get("step", e.get("event")) for e in events],
        handoff=run.outputs["request_parser"].model_dump(mode="json"),
        errors=[error.model_dump(mode="json") for error in run.errors],
        questions=[q.model_dump(mode="json") for q in run.pending_questions],
        answers=[a.model_dump(mode="json") for a in run.answers_history])
    for step, key in (("destination_agent", "destination"), ("constraint_planner", "time_constraints")):
        if step in run.outputs:
            capture[key] = run.outputs[step].model_dump(mode="json")
    if "place_agent" in run.outputs:
        capture["output"] = output(run.outputs["place_agent"], run.recommendation_report)
    return capture


async def verify_candidates(catalog, request, city, places, *, require_must=True):
    handoff = request.destination
    assert all(p.data_quality.source == "places_db" for p in places)
    assert not any(resolve_places(handoff.avoid_places, places).values())
    if require_must:
        assert all(resolve_places(handoff.must_visit, places).values())
    refs = [p.place_id for p in places]
    rows = await catalog.fetch_references(city, request.trip.timezone, refs)
    assert {p.place_id for p in rows} == set(refs)


async def chat_case(case, messages, settings, catalog, *, stop_after="place_agent"):
    graph = build_orchestrator(settings, place_catalog=catalog, persistence=ConversationMemory(),
                               stop_after=stop_after)
    conversation_id = "synthetic-" + case + "-" + str(uuid4())
    previous, history, turns = None, [], []
    result = {"case": case, "turns": turns, "status": "FAIL"}
    number = case.split("_")[0]
    try:
        for content in messages:
            start = previous.transitions if previous else 0
            catalog.events.clear()
            with runtime_trace(enabled=True):
                turn = await run_turn(settings, graph=graph, current_date=date(2026, 12, 11),
                    conversation_id=conversation_id, history=history, content=content, previous=previous)
            capture = capture_turn(turn, start)
            capture.update(input=content, catalog=list(catalog.events), trace_run_id=turn.diagnostic_run_id)
            turns.append(capture)
            assert "budget_module" not in capture.get("nodes", [])
            if turn.error:
                result.update(status="UNVERIFIED" if provider_blocked(turn.error) else "FAIL", error=turn.error)
                return result
            if any(provider_blocked(e["message"]) for e in capture.get("errors", [])):
                result.update(status="UNVERIFIED", error="provider_or_database_error")
                return result
            previous = turn.run
            history.extend(({"role": "user", "content": content}, {"role": "assistant", "content": turn.reply}))

        if number == "11":
            assert capture["destination"]["selection_status"] == "no_valid_candidate"
            assert "place_agent" not in capture["nodes"]
        elif number == "10":
            assert any("[place_reference_conflict]" in e["message"] for e in capture["errors"])
            assert "output" not in capture
        else:
            selected = previous.outputs["destination_agent"]
            city = selected.selected_region.city
            assert city == EXPECTED_CITY.get(number, city)
            assert any(event["operation"] == "list_areas" for event in capture["catalog"])
            if number in {"02", "03", "04"}:
                assert selected.selection_method == "AGENT_DELEGATED"
            if number == "02":
                assert turns[0]["questions"] and "destination_agent" not in turns[0]["nodes"]
            if number == "03":
                assert turn.request.budget.amount == 3_000_000 and turn.request.trip.duration_days == 1
                assert turn.request.preferences.interests
            if number == "04" or stop_after == "destination_agent":
                assert city != "Đà Lạt"
            if number == "05":
                question = turns[0]["questions"][0]
                assert question["kind"] == "destination_choice"
                assert all(option["city"] in turns[0]["reply"] for option in question["options"])
                assert selected.selection_method == "USER_CHOICE" and not capture["questions"]
            if number == "06":
                assert any(item in turn.request.preferences.interests for item in ("photography", "chụp ảnh"))
            assert turn.request.trip.timezone == "Asia/Ho_Chi_Minh"
            if number == "07":
                assert turn.request.meta.field_sources["trip.timezone"] == "inferred"
            if stop_after == "place_agent":
                if any(w in previous.recommendation_report.warnings for w in ("embedding_fallback", "embedding_missing")):
                    result.update(status="UNVERIFIED", error="real_semantic_retrieval_not_observed")
                    return result
                assert any(e.get("embedding_dimensions") == 1024 for e in capture["catalog"])
                places = previous.outputs["place_agent"]
                await verify_candidates(catalog, turn.request, city, places, require_must=number != "12")
                if number in {"08", "13"}:
                    assert "Chợ Đà Lạt" in turn.request.destination.must_visit
                if number in {"09", "13"}:
                    assert "Chợ đêm Đà Lạt" in turn.request.destination.avoid_places
                if number == "12":
                    assert any(w.startswith("unresolved_must_visit") for w in previous.recommendation_report.warnings)
                else:
                    assert places
                if number == "13":
                    window = previous.outputs["constraint_planner"].days[0].activity_window
                    assert (window.start.value, window.end.value) == ("09:00", "16:00")
                    assert window.start.is_hard and window.end.is_hard
                capture["catalog"] = list(catalog.events)
        result["status"] = "PASS"
    except (AssertionError, AttributeError, IndexError, KeyError, TypeError) as exc:
        result.update(error=type(exc).__name__, failed_line=exc.__traceback__.tb_lineno)
    except ApplicationError as exc:
        result.update(error=exc.code, status="UNVERIFIED" if provider_blocked(exc.code) else "FAIL")
    return result


async def independent_b(settings, catalog):
    data = empty_request().model_dump(mode="json")
    data["destination"].update(city="Đà Lạt", selection_intent="EXPLICIT", selection_mode="explicit",
        selection_authority="USER", destination_source="user", must_visit=["Chợ Đà Lạt"],
        avoid_places=["Chợ đêm Đà Lạt"])
    data["trip"].update(start_date="2026-12-20", end_date="2026-12-20", duration_days=1,
        timezone="Asia/Ho_Chi_Minh")
    data["travelers"].update(adults=2, children=0)
    data["budget"].update(amount=3000000, scope="total", includes=["food", "tickets"])
    data["preferences"].update(interests=["nature", "food"], pace="relaxed", transport_modes=["motorbike"])
    data["meta"]["field_sources"].update({
        f"preferences.{field}": "user" for field in data["preferences"]})
    data["meta"]["raw_prompt"] = BASE + "Đi Đà Lạt, ghé Chợ Đà Lạt, tránh Chợ đêm Đà Lạt."
    result = {"case": "independent_b", "input": data, "catalog": catalog.events, "status": "FAIL"}
    try:
        request = TripRequest.model_validate(data)
        run_id = uuid4()
        result["trace_run_id"] = str(run_id)
        with runtime_trace(enabled=True), diagnostic_scope(conversation_id="synthetic-independent-b", run_id=run_id):
            places = await recommend_places(settings, request, place_catalog=catalog)
        result["output"] = output(places, places.report)
        await verify_candidates(catalog, request, request.destination.city, places)
        result["status"] = ("PASS" if any(e.get("embedding_dimensions") == 1024 for e in catalog.events)
                            else "UNVERIFIED")
    except (ApplicationError, ValueError, AssertionError) as exc:
        code = getattr(exc, "code", type(exc).__name__)
        result.update(error=code, status="UNVERIFIED" if provider_blocked(code) else "FAIL")
        if hasattr(exc, "as_dict"):
            result["details"] = exc.as_dict()
    return result


async def run(args):
    configure_ai_logging(args.output.resolve().parent / "travelio_agent_ab_traces")
    report = {"data": "synthetic chat text and public place catalog", "transaction_read_only": None, "cases": []}
    db = None
    try:
        settings = Settings(place_recommendation_enabled=True, places_response_cache=False)
        if settings.llm_provider != "openai":
            raise ApplicationError("live_llm_not_configured", "A real OpenAI-compatible provider is required")
        db = Database(settings)
        engine = db.engine.execution_options(postgresql_readonly=True)
        with engine.connect() as connection:
            report["transaction_read_only"] = connection.execute(text("SHOW transaction_read_only")).scalar_one()
        if report["transaction_read_only"] != "on":
            raise RuntimeError("Expected PostgreSQL READ ONLY")
        if args.stage == "a":
            report["cases"].append(await chat_case("independent_a", CASES["04_excluded"],
                settings, ObservedCatalog(engine), stop_after="destination_agent"))
        elif args.stage == "b":
            report["cases"].append(await independent_b(settings, ObservedCatalog(engine)))
        else:
            for name, messages in CASES.items():
                if args.case is None or name.startswith(args.case):
                    checked = await chat_case(name, messages, settings, ObservedCatalog(engine))
                    report["cases"].append(checked)
                    print(name, checked["status"], flush=True)
                    write_report(args.output, report)
    except Exception as exc:
        code = getattr(exc, "code", type(exc).__name__)
        report["blocker"] = code
        status = "UNVERIFIED" if provider_blocked(code) else "FAIL"
        targets = [name for name in CASES if args.case is None or name.startswith(args.case)]
        if args.stage != "ab":
            targets = ["independent_" + args.stage]
        completed = {case["case"] for case in report["cases"]}
        report["cases"].extend({"case": name, "status": status, "error": code,
            "inputs": CASES.get(name)} for name in targets if name not in completed)
    finally:
        if db:
            db.dispose()
        write_report(args.output, report)
    for case in report["cases"]:
        print(case["case"], case["status"], case.get("error", ""))
    return 0 if report["cases"] and all(c["status"] == "PASS" for c in report["cases"]) else 1


def write_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(diagnostic_snapshot(report), ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=["a", "b", "ab"], default="ab")
    parser.add_argument("--case", choices=[name[:2] for name in CASES])
    parser.add_argument("--output", type=Path, required=True)
    raise SystemExit(asyncio.run(run(parser.parse_args())))
