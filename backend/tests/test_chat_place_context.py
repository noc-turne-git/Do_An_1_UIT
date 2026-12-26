from datetime import date
from concurrent.futures import ThreadPoolExecutor
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from ai.agents.runtime.harness import AgentHarness
from ai.agents.destination.agent import ExplicitDestinationAgent
from ai.agents.llm import MockLLMAdapter
from ai.agents.tools import ToolExecutor
from ai.orchestration.context import TurnContext
from ai.schemas.place_contracts import (
    CostContext, CostPlaceFact, PlaceReference, PlaceTurnState, SearchContext, SearchCriteria,
)
from app.api.auth import get_current_user_id
from app.core.config import Settings
from app.db.models import ConversationRecord, ConversationTurnRecord, PlaceRecord
from app.main import create_app
from app.services.chat_context import (
    PLACE_RECEIPT_KEY, itinerary_place_references, load_place_receipt, load_search_context, store_place_receipt,
)
from app.services.workflow_factory import get_graph_orchestrator
from orchestrator_support import change, planning_call
from test_graph_workflow import workflow
from test_place_details import place_call


def test_receipt_metadata_requires_same_conversation_revision_and_latest_assistant():
    conversation = SimpleNamespace(conversation_id=uuid4(), revision=4)
    user = SimpleNamespace(role="user", message_id=uuid4())
    assistant = SimpleNamespace(role="assistant", message_id=uuid4())
    recent = PlaceReference(place_id="recent", name="Fixture", reference_id="recent:1", source="catalog")
    choice = PlaceReference(place_id="one", name="Fixture", reference_id="choice:1", source="choice", position=1)
    lookup = PlaceTurnState(recent=recent, choices=[choice], fields=["price"])
    payload = store_place_receipt({}, conversation, assistant.message_id, lookup, None)
    session = Mock()
    session.scalar.return_value = payload[PLACE_RECEIPT_KEY]
    current = load_place_receipt(session, conversation, [assistant, user])
    assert current.choices == [choice] and current.fields == ["price"]
    conversation.revision += 1
    assert load_place_receipt(session, conversation, [assistant, user]) is None
    payload = store_place_receipt({}, conversation, assistant.message_id, None, current)
    session.scalar.return_value = payload[PLACE_RECEIPT_KEY]
    latest = load_place_receipt(session, conversation, [assistant, user])
    assert latest.recent == recent and not latest.choices and latest.fields is None
    assert load_place_receipt(session, SimpleNamespace(conversation_id=uuid4(), revision=5), [assistant, user]) is None
    assert load_place_receipt(session, conversation, [SimpleNamespace(role="assistant", message_id=uuid4()), user]) is None
    session.scalar.return_value = None
    assert load_place_receipt(session, conversation, [assistant, user]) is None


def test_cost_facts_survive_other_turns_but_their_question_does_not():
    conversation = SimpleNamespace(conversation_id=uuid4(), revision=4)
    user, assistant = (SimpleNamespace(role=role, message_id=uuid4()) for role in ("user", "assistant"))
    session = Mock()

    def next_turn(lookup, previous):
        payload = store_place_receipt({}, conversation, assistant.message_id, lookup, previous)
        session.scalar.return_value = payload[PLACE_RECEIPT_KEY]
        return load_place_receipt(session, conversation, [assistant, user])

    # A general food estimate has no place, and its receipt must still be kept.
    area = CostContext(meal_area="da_lat", meals_per_day=3, party_size=6, trip_facts="[]", pending="input")
    receipt = next_turn(PlaceTurnState(cost=area), None)
    assert receipt.cost == area and receipt.recent is None
    receipt = next_turn(None, receipt)
    assert receipt.cost == area.model_copy(update={"pending": None})
    hotel = PlaceReference(place_id="hotel", name="Hotel", reference_id="cost:hotel", source="catalog")
    stay = CostContext(places=[CostPlaceFact(reference=hotel, nights=3)], adults=4, trip_facts="[]")
    receipt = next_turn(PlaceTurnState(recent=hotel, recent_places=[hotel], cost=stay), receipt)
    museum = PlaceReference(place_id="museum", name="Museum", reference_id="catalog:1", source="catalog")
    receipt = next_turn(PlaceTurnState(recent=museum), receipt)
    assert receipt.recent == museum and receipt.cost == stay
    assert "cost" not in store_place_receipt({}, conversation, assistant.message_id,
                                             PlaceTurnState(recent=museum), None)[PLACE_RECEIPT_KEY]


def test_search_context_is_stored_once_and_read_without_the_latest_receipt():
    conversation = SimpleNamespace(conversation_id=uuid4(), revision=4)
    museum = PlaceReference(place_id="museum", name="Museum", reference_id="search:1:1", source="catalog", position=1)
    search = SearchContext(criteria=SearchCriteria(area="Đà Lạt"), shown_ids=["museum"], results=[museum])
    payload = store_place_receipt({}, conversation, uuid4(), PlaceTurnState(search=search), None)
    session = Mock()
    session.scalar.return_value = payload[PLACE_RECEIPT_KEY]["search"]
    conversation.revision = 9  # Hidden favorite turns moved the conversation on.
    assert load_search_context(session, conversation) == search
    query = str(session.scalar.call_args.args[0])
    assert "conversation_id" in query and "ORDER BY" in query
    session.scalar.return_value = {"criteria": {"unknown": 1}}
    assert load_search_context(session, conversation) is None
    lookup = PlaceTurnState(recent=museum)
    assert "search" not in store_place_receipt({}, conversation, uuid4(), lookup, None)[PLACE_RECEIPT_KEY]


def test_itinerary_context_keeps_position_separate_from_place_identity():
    trip_id = uuid4()
    visit = SimpleNamespace(place_id="fixture:pk", kind="visit")
    itinerary = SimpleNamespace(trip_id=trip_id, status="feasible", days=[
        SimpleNamespace(day=n, date=date(2027, 1, n), start_location_id="__VIRTUAL_START__",
                        activities=[visit, visit], end_location_id=None)
        for n in (1, 2)
    ])
    validation = SimpleNamespace(trip_id=trip_id, is_valid=True, suggested_action="accept")
    state = SimpleNamespace(trip_id=trip_id, status="completed",
                            artifacts=SimpleNamespace(itinerary_id=uuid4(), validation_result_id=uuid4()))
    run = SimpleNamespace(state=state, final_result=itinerary, outputs={
        "planning_engine": itinerary, "validator": validation,
    })
    refs = itinerary_place_references(run)
    assert len({ref.reference_id for ref in refs}) == 6
    assert [(ref.day, ref.position) for ref in refs if ref.place_id == visit.place_id] == [
        (1, 1), (1, 2), (2, 1), (2, 2)]
    context = TurnContext("Điểm thứ hai ngày 2", [], "test", "conversation", date(2026, 12, 20), place_refs=refs)
    assert context.model_input()["place_refs"][-1]["position"] == 2
    assert context.model_input()["place_refs"][-1]["itinerary_date"] == "2027-01-02"
    assert context.model_input()["place_refs"][-1]["activity_kind"] == "visit"
    assert refs[0].endpoint == "start"
    validation.suggested_action = "retry"
    assert not itinerary_place_references(run)


@pytest.fixture
def place_chat(database, monkeypatch, tmp_path):
    owner, outsider = uuid4(), uuid4()
    tag = uuid4().hex[:8]
    name, one, two, mock = f"Quán Mộc {tag}", f"{tag}:1", f"{tag}:2", f"{tag}:mock"
    with Session(database.engine) as session:
        for user in (owner, outsider):
            session.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": user})
        session.add_all([
            PlaceRecord(place_id=one, name=name, area_id="da_lat", source="csv", address="Đường fixture A"),
            PlaceRecord(place_id=two, name=name, area_id="da_nang", source="csv", address="Đường fixture B",
                opening_hours_verified=True, opening_hours={
                    "timezone": "Asia/Ho_Chi_Minh",
                    "weekly_schedule": [{"weekday": 1, "open": "09:00", "close": "17:00", "is_closed": False}],
                    "special_hours": [],
                }),
            PlaceRecord(place_id=mock, name=name, source="mock", address="Mock"),
        ])
        session.commit()

    graph = workflow()
    llm = MockLLMAdapter([])
    composer = MockLLMAdapter([])
    tools = []
    execute = ToolExecutor.execute

    async def measure(executor, tool, arguments, **kwargs):
        tools.append(tool)
        return await execute(executor, tool, arguments, **kwargs)

    def harness(definition, settings, *, tools, llm=None):
        return AgentHarness(llm or fixture.llm, tools)

    def composer_harness(definition, settings, *, tools=None, llm=None):
        return AgentHarness(fixture.composer, tools)

    app = create_app(Settings(_env_file=None, database_url=database.engine.url.render_as_string(hide_password=False),
                              llm_provider="mock", ai_trace_root=tmp_path / "trace"))
    app.dependency_overrides[get_current_user_id] = lambda: owner
    app.dependency_overrides[get_graph_orchestrator] = lambda: graph
    sql = []

    def count(connection, cursor, statement, parameters, context, executemany):
        sql.append(statement)

    def metrics():
        return (len(tools), len(llm.requests), len(composer.requests),
                sum(bool(re.search(r"\bFROM\s+(?:public\.)?places\b", statement, re.I)) for statement in sql),
                sum("set_config('statement_timeout'" in statement for statement in sql), len(sql))

    fixture = SimpleNamespace(app=app, graph=graph, llm=llm, composer=composer, metrics=metrics, tools=tools,
                              owner=owner, outsider=outsider, name=name, one=one, two=two, mock=mock,
                              database=database)
    monkeypatch.setattr(ToolExecutor, "execute", measure)
    monkeypatch.setattr("ai.orchestration.llm_orchestrator.create_agent_harness", harness)
    monkeypatch.setattr("ai.orchestration.composer.create_agent_harness", composer_harness)
    with TestClient(app) as client:
        for engine in (app.state.database.engine, app.state.database.chat_lock_engine):
            event.listen(engine, "before_cursor_execute", count)
        fixture.client = client
        yield fixture


def send(place_chat, content, *script, previous=None, headers=None, **refs):
    payload = dict(input_id=str(uuid4()), content=content, **refs)
    if previous is not None:
        payload.update(conversation_id=previous["conversation_id"], expected_revision=previous["revision"])
    place_chat.llm.responses = iter(script)
    before = place_chat.metrics()
    response = place_chat.client.post("/api/v1/chat/messages", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    counts = tuple(current - start for start, current in zip(before, place_chat.metrics()))
    return response.json(), payload, counts


def probe_planning(graph, monkeypatch):
    checks = [
        (graph, "run_turn"),
        (graph.components.destination_agent, "select"),
        (graph.components.place_agent, "find"),
        (graph.components.budget_module, "estimate"),
        (graph.components.constraint_planner, "build"),
        (graph.components.planning_engine, "plan"),
        (graph.components.validator, "validate"),
    ]
    spies = []
    for obj, name in checks:
        original = getattr(obj, name)
        spy = AsyncMock(wraps=original)
        monkeypatch.setattr(obj, name, spy)
        spies.append(spy)
    return spies


@pytest.mark.postgres
def test_place_chat_catalog_and_receipt_references_across_requests(place_chat, monkeypatch):
    chat = place_chat
    spies = probe_planning(chat.graph, monkeypatch)
    assert chat.client.get(f"/api/v1/places/{chat.mock}").status_code == 404
    assert chat.client.put(f"/api/v1/saved-places/{chat.mock}").status_code == 404
    assert chat.client.get(f"/api/v1/places/{chat.two}").json()["address"] == "Đường fixture B"
    assert chat.client.put(f"/api/v1/saved-places/{chat.two}").status_code == 204

    direct, _, direct_counts = send(chat, f"Mã {chat.two} có địa chỉ gì?",
        place_call(place_id=chat.two, place_id_evidence=chat.two, fields=["address"]))
    assert direct["tool_status"] == "FOUND" and "Đường fixture B" in direct["assistant"]["content"]
    exact, _, exact_counts = send(chat, f"{chat.name} tại Đà Nẵng ở đâu?",
        place_call(place_name=chat.name, area="Đà Nẵng", fields=["address"]), previous=direct)
    assert exact["tool_status"] == "FOUND" and "Đường fixture B" in exact["assistant"]["content"]
    choice, payload, choice_counts = send(chat, f"{chat.name} ở đâu?",
        place_call(place_name=chat.name, fields=["address"]), previous=exact)
    assert choice["tool_status"] == "NEEDS_CHOICE"
    assert "Địa điểm 2" in choice["assistant"]["content"]
    assert PLACE_RECEIPT_KEY not in choice
    with Session(chat.database.engine) as session:
        stored = session.get(ConversationTurnRecord, payload["input_id"]).response_payload[PLACE_RECEIPT_KEY]
    assert stored["revision"] == choice["revision"] and stored["fields"] == ["address"]
    ref = stored["choices"][1]["reference_id"]

    before = chat.metrics()
    replay = chat.client.post("/api/v1/chat/messages", json=payload)
    assert replay.status_code == 201 and replay.json() == choice
    replay_counts = tuple(current - start for start, current in zip(before, chat.metrics()))
    assert replay_counts[:5] == (0, 0, 0, 0, 0)
    history = f'/api/v1/chat/conversations/{choice["conversation_id"]}/messages'
    assert len(chat.client.get(history).json()) == 6
    chat.app.dependency_overrides[get_current_user_id] = lambda: chat.outsider
    assert chat.client.get(history).status_code == 404
    assert chat.client.post("/api/v1/chat/messages", json=payload).status_code == 404
    chat.app.dependency_overrides[get_current_user_id] = lambda: chat.owner

    selected, selected_payload, selected_counts = send(chat, "Mình hỏi địa điểm 2.",
        place_call(reference_id=ref), previous=choice)
    assert selected["tool_status"] == "FOUND" and "Đường fixture B" in selected["assistant"]["content"]
    assert "09:00" not in selected["assistant"]["content"] and selected["assistant"]["itinerary_id"] is None
    projection = next(message["content"] for message in chat.llm.requests[-1].messages if message["role"] == "user")
    assert {item["reference_id"] for item in projection["place_refs"]} >= {ref}
    with Session(chat.database.engine) as session:
        recent = session.get(ConversationTurnRecord, selected_payload["input_id"]).response_payload[PLACE_RECEIPT_KEY]["recent"]
    followup, followup_payload, followup_counts = send(chat, "Bây giờ chỗ đó còn mở không?",
        place_call(reference_id=recent["reference_id"], fields=["opening_hours"]), previous=selected)
    assert followup["tool_status"] == "FOUND" and "09:00–17:00" in followup["assistant"]["content"]
    assert "chưa xác nhận" in followup["assistant"]["content"]
    assert '_memory_catalog_evidence' not in followup
    with Session(chat.database.engine) as session:
        stored = session.get(ConversationTurnRecord, followup_payload["input_id"]).response_payload
    assert any('09:00–17:00' in item['fact'] and item['reference_id'] == stored[PLACE_RECEIPT_KEY]['recent']['reference_id']
               for item in stored['_memory_catalog_evidence'])

    stale, _, stale_counts = send(chat, "Mình chọn địa điểm 2.", place_call(reference_id=ref),
                                  place_call("retry", reference_id=ref), previous=followup)
    assert stale["error_code"] == "INVALID_PLACE_BINDING"
    for spy in spies:
        spy.assert_not_called()
    assert [metrics[:5] for metrics in (direct_counts, exact_counts, choice_counts, selected_counts, followup_counts,
                                       stale_counts)] == [
        (1, 1, 0, 1, 1), (1, 1, 0, 2, 2), (1, 1, 0, 1, 1), (1, 1, 0, 1, 1), (1, 1, 0, 1, 1), (2, 2, 0, 0, 0),
    ]
    print("tool05 metrics (tool, orchestrator, composer, catalog select, timeout config, total SQL)",
          dict(direct=direct_counts, exact=exact_counts, shortlist=choice_counts, replay=replay_counts,
               choice=selected_counts, followup=followup_counts, stale=stale_counts))

    new_choice, new_payload, _ = send(chat, f"{chat.name} ở đâu?",
        place_call(place_name=chat.name, fields=["address"]), previous=stale)
    assert new_choice["tool_status"] == "NEEDS_CHOICE"
    with Session(chat.database.engine) as session:
        receipt = session.get(ConversationTurnRecord, new_payload["input_id"])
        hidden_ref = receipt.response_payload[PLACE_RECEIPT_KEY]["choices"][1]["reference_id"]
        session.get(PlaceRecord, chat.two).source = "mock"
        session.commit()
    missing, _, missing_counts = send(chat, "Mình hỏi địa điểm 2.",
        place_call(reference_id=hidden_ref), previous=new_choice)
    assert missing["tool_status"] == "NOT_FOUND" and missing["error_code"] == "PLACE_NOT_FOUND"
    assert missing_counts[:5] == (1, 1, 0, 1, 1)
    for spy in spies:
        spy.assert_not_called()
    print("tool05 choice hidden during clarification", missing_counts)


@pytest.mark.postgres
def test_batch_chat_catalog_queries_and_followup_receipt(place_chat, monkeypatch):
    chat = place_chat
    spies = probe_planning(chat.graph, monkeypatch)
    chat.composer.responses = iter([dict(kind='final', output=dict(text='Đây là giờ mở cửa hiện có.'))] * 3)
    _, _, single_b = send(chat, f'{chat.name} ở Đà Nẵng mở cửa lúc mấy giờ?',
        place_call(place_name=chat.name, area='Đà Nẵng', fields=['opening_hours'], answer_focus='Giờ mở cửa'))
    _, _, single_a = send(chat, f'{chat.name} ở Đà Lạt mở cửa lúc mấy giờ?',
        place_call(place_name=chat.name, area='Đà Lạt', fields=['opening_hours'], answer_focus='Giờ mở cửa'))
    batch, payload, name_counts = send(chat, f'Giờ mở cửa ở cả hai chi nhánh {chat.name}?',
        place_call(places=[{'place_name': chat.name, 'area': 'Đà Nẵng'},
                           {'place_name': chat.name, 'area': 'Đà Lạt'}], fields=['opening_hours'],
                   answer_focus='Giờ mở cửa'))
    assert batch['tool_status'] == 'FOUND'
    assert batch['assistant']['content'].index('09:00–17:00') < batch['assistant']['content'].index(
        'chưa có đủ thông tin về giờ mở cửa')
    with Session(chat.database.engine) as session:
        stored = session.get(ConversationTurnRecord, payload['input_id']).response_payload[PLACE_RECEIPT_KEY]
    assert [ref['place_id'] for ref in stored['recent_places']] == [chat.two, chat.one]
    refs = [{'reference_id': ref['reference_id']} for ref in stored['recent_places']]
    chat.composer.responses = iter([dict(kind='final', output=dict(text='Đây là địa chỉ của hai chi nhánh.'))])
    followup, _, reference_counts = send(chat, 'Địa chỉ cả hai?',
        place_call(places=refs, fields=['address']), previous=batch)
    assert followup['tool_status'] == 'FOUND'
    assert followup['assistant']['content'].index('Đường fixture B') < followup['assistant']['content'].index(
        'Đường fixture A')
    missing = f'{chat.one}:missing'
    ids = [chat.two, missing, chat.one, chat.two]
    chat.composer.responses = iter([dict(kind='final', output=dict(text='Đây là các địa chỉ có trong danh mục.'))])
    partial, _, id_counts = send(chat, f'Địa chỉ các mã {chat.two}, {missing}, {chat.one}?',
        place_call(places=[{'place_id': key, 'place_id_evidence': key} for key in ids], fields=['address']),
        previous=followup)
    assert partial['tool_status'] == 'PARTIAL' and partial['error_code'] is None
    reply = partial['assistant']['content']
    assert reply.index('Đường fixture B') < reply.index('chưa tìm thấy') < reply.index('Đường fixture A')
    assert reply.count('Đường fixture B') == 1
    assert single_a[:5] == single_b[:5] == name_counts[:5] == (1, 1, 1, 2, 2)
    assert reference_counts[:5] == id_counts[:5] == (1, 1, 1, 1, 1)
    for spy in spies:
        spy.assert_not_called()
    print('Batch metrics (tool, orchestrator, composer, catalog SELECT, timeout config, total SQL)',
          dict(two_singles=tuple(map(sum, zip(single_a, single_b))), names=name_counts,
               references=reference_counts, ids=id_counts))


@pytest.mark.postgres
def test_guest_place_lookup_preserves_pending_plan_and_concurrent_revision(place_chat, monkeypatch):
    chat = place_chat
    header = {"X-Anonymous-Session-ID": chat.client.post("/api/v1/chat/anonymous-sessions").json()["anonymous_session_id"]}
    monkeypatch.setattr(chat.graph.components, "destination_agent", ExplicitDestinationAgent())
    planning = planning_call(change("destination.city", "Nha Trang"), change("trip.duration_days", 2),
                             change("travelers.children", 0))
    pending, _, _ = send(chat, "Lập lịch đi Nha Trang 2 ngày, không có trẻ em.", planning, headers=header)
    assert pending["tool_status"] == "NEEDS_INPUT"
    question, = pending["questions"]

    def snapshot():
        with Session(chat.database.engine) as session:
            row = session.get(ConversationRecord, pending["conversation_id"])
            return row.trip_request, row.guest_graph_snapshot

    before = snapshot()
    spies = probe_planning(chat.graph, monkeypatch)
    refs = dict(workflow_id=pending["workflow_id"], episode_id=pending["episode_id"],
                question_id=question["question_id"], expected_transitions=pending["transitions"])
    chat.composer.responses = iter([dict(kind='final', output=dict(text='Mình đã tìm được hai địa chỉ.'))])
    looked_up, _, counts = send(chat, f"Hai mã {chat.one} và {chat.two} nằm ở đâu?",
        place_call(places=[{'place_id': key, 'place_id_evidence': key} for key in (chat.one, chat.two)], fields=['address']),
        previous=pending, headers=header, **refs)
    assert counts[:5] == (1, 1, 1, 1, 1)
    assert looked_up["questions"] == pending["questions"] and looked_up["transitions"] == pending["transitions"]
    assert looked_up["assistant"]["itinerary_id"] is None and snapshot() == before

    # Two new input IDs can race, but only the turn owning the revision reads the catalog.
    chat.llm.responses = iter([place_call(place_id=chat.one, place_id_evidence=chat.one, fields=["address"])])
    metrics_before = chat.metrics()
    def compete(_):
        return chat.client.post("/api/v1/chat/messages", headers=header, json=dict(
            input_id=str(uuid4()), conversation_id=looked_up["conversation_id"], expected_revision=looked_up["revision"],
            content=f"Địa chỉ {chat.one}", **refs))
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(compete, range(2)))
    assert sorted(result.status_code for result in responses) == [201, 409]
    current = next(result.json() for result in responses if result.status_code == 201)
    assert tuple(value - start for value, start in zip(chat.metrics(), metrics_before))[:5] == (1, 1, 0, 1, 1)
    assert snapshot() == before
    for spy in spies:
        spy.assert_not_called()

    adult_items = [item["no"] for item in question["items"] if item["fields"] == ["travelers.adults"]]
    assert len(adult_items) == 1, question
    adult_no, = adult_items
    resumed, _, resumed_counts = send(chat, f"{adult_no}. 2 người lớn", previous=current, headers=header, **refs)
    assert resumed["trip_request"]["travelers"]["adults"] == 2
    assert resumed_counts[:5] == (1, 0, 0, 0, 0)
    spies[0].assert_awaited_once()
    print("tool05 guest metrics", dict(lookup=counts, bound_planning_resume=resumed_counts))
