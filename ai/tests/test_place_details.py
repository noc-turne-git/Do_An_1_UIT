import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import TypeAdapter, ValidationError

from ai.agents.llm.openai import OpenAILLMAdapter, strict_schema
from ai.agents.llm import MockLLMAdapter
from ai.agents.tools import ToolExecutor
from ai.schemas.place_contracts import (
    BATCH_LIMIT, PlaceDetailsArgs, PlaceDetailsResult, PlacePrice, PlaceReference, PlaceResolution,
)
from ai.orchestration.place_response import render_details
from app.services.place_identity_resolver import PlaceIdentityResolver
from orchestrator_support import chat, finish, planning_call
from shared.errors import ApplicationError
from test_graph_workflow import workflow
from test_openai_infrastructure import FakeClient, response


def test_place_details_strict_schema_accepts_opaque_ids():
    adapter = TypeAdapter(PlaceDetailsArgs)
    schema = strict_schema(adapter.json_schema())
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["additionalProperties"] is False
    assert adapter.validate_python({"place_id": "Src:Abc/001"}).place_id == "Src:Abc/001"


@pytest.mark.parametrize("args", [
    {"place_id": "x", "place_name": "y"}, {"reference_id": "x", "area": "y"},
    {"place_id": " "}, {"place_id": "x\x00"}, {"fields": []},
    {"fields": ["price", "price"]}, {"fields": ["address"] * 11}, {"extra": True},
    {"place_name": "x", "place_id_evidence": "x"},
    {"place_id": "Case", "place_id_evidence": "case"},
])
def test_place_details_rejects_invalid_arguments(args):
    with pytest.raises(ValidationError):
        PlaceDetailsArgs.model_validate(args)


def test_place_result_preserves_sparse_data_and_price_provenance():
    found = PlaceDetailsResult(status="FOUND", place={"name": "Fixture", "place_id": "fixture"},
                               requested_fields=["opening_hours"], missing_fields=["opening_hours"])
    assert found.place.opening_hours is None
    assert found.place.opening_hours_verified is None
    with pytest.raises(ValidationError):
        PlaceDetailsResult(status="NOT_FOUND", error_code="PLACE_NOT_FOUND", place=found.place)
    unknown = PlacePrice(min=None, max=None, currency=None, source_status="UNKNOWN")
    assert unknown.model_dump()["min"] is None
    with pytest.raises(ValidationError):
        PlacePrice(min=0, max=0, currency=None, source_status="UNKNOWN")
    price = PlacePrice(min=100, max=200, currency="VND", unit="ROOM_NIGHT",
                       source_status="ESTIMATED", original_amount={"min": 2, "max": 4, "currency": "USD"})
    assert price.original_amount.currency == "USD"


@pytest.mark.parametrize("area_id", ["da_lat", "Đà Lạt", "DaLat"])
def test_place_reply_uses_plain_language_for_opening_hours(area_id):
    result = PlaceDetailsResult(
        status="FOUND", requested_fields=["opening_hours", "price"], missing_fields=["price"],
        place={
            "name": "Thác Datanla", "place_id": "fixture", "area_id": area_id,
            "business_status": "OPERATIONAL", "catalog_source": "csv",
            "opening_hours": {
                "timezone": "Asia/Ho_Chi_Minh",
                "weekly_schedule": [{"weekday": 1, "open": "07:00", "close": "17:00", "is_closed": False}],
            },
        },
    )
    reply = render_details(result)
    assert reply.startswith("## Thông tin địa điểm — Thác Datanla")
    assert "Khu vực — Đà Lạt" in reply and "Thứ 2 — 07:00–17:00" in reply
    assert "Múi giờ — giờ Việt Nam." in reply
    assert "chưa có thông tin xác minh" in reply and "chưa xác nhận" in reply
    assert "Mình chưa có đủ thông tin về giá." in reply
    assert all(text not in reply.lower() for text in ("catalog", "nguồn bản ghi", "csv", "đang hoạt động"))


def place_call(call_id="place-call", **arguments):
    return dict(kind="tools", tool_calls=[dict(id=call_id, name="get_place_details", arguments=arguments)])


def fixtures(monkeypatch):
    graph = workflow()
    graph.run_turn = AsyncMock(side_effect=AssertionError("Tool 05 reached LangGraph"))
    executed = []
    execute = ToolExecutor.execute

    async def count(executor, name, arguments, **kwargs):
        executed.append((name, arguments))
        return await execute(executor, name, arguments, **kwargs)

    monkeypatch.setattr(ToolExecutor, "execute", count)

    async def read(place_id, fields):
        return PlaceDetailsResult(status="FOUND", requested_fields=fields,
            place={"place_id": place_id, "name": "Fixture", "address": "Đường thử nghiệm", "catalog_source": "csv"})

    reader = SimpleNamespace(read_details=AsyncMock(side_effect=read))
    resolver = SimpleNamespace(resolve=AsyncMock(return_value=PlaceResolution(place_id="p:001")))
    return graph, reader, resolver, executed


@pytest.mark.parametrize("selector", ["id", "name", "reference"])
def test_place_success_is_terminal_and_requires_a_single_decision(monkeypatch, selector):
    graph, reader, resolver, executed = fixtures(monkeypatch)
    ref = PlaceReference(place_id="p:001", name="Fixture", source="choice", reference_id="choice:valid", position=1)
    args = {
        "id": {"place_id": "p:001", "place_id_evidence": "p:001", "fields": ["address"]},
        "name": {"place_name": "Fixture", "fields": ["address"]},
        "reference": {"reference_id": ref.reference_id},
    }[selector]
    llm = MockLLMAdapter([place_call(**args)])
    composer = MockLLMAdapter([])
    text = {"id": "Cho mình địa chỉ của p:001.", "name": "Fixture ở đâu?", "reference": "Địa điểm 1"}[selector]
    turn = chat(graph, text, llm=llm, composer=composer, place_reader=reader, place_resolver=resolver,
                place_refs=(ref,) if selector == "reference" else (), place_choice_fields=["address"])
    assert turn.tool_status == "FOUND" and turn.error is None and not turn.planning
    assert "Đường thử nghiệm" in turn.reply and turn.place_lookup.recent.place_id == "p:001"
    reader.read_details.assert_awaited_once_with("p:001", ["address"])
    assert resolver.resolve.await_count == (selector != "id")
    assert len(executed) == len(llm.requests) == 1 and not composer.requests
    assert {tool["name"] for tool in llm.requests[0].tools} == {"plan_trip", "get_place_details", "estimate_route", "get_travel_information"}
    graph.run_turn.assert_not_called()


@pytest.mark.parametrize(("replies", "expected_answer", "expected_error"), [
    ([{"text": "Lịch hiện có chưa ghi giờ mở cửa vào thứ Hai."}],
     "Lịch hiện có chưa ghi giờ mở cửa vào thứ Hai.", None),
    ([{"text": "x" * 601}, {"text": "Lịch hiện có chưa ghi giờ mở cửa vào thứ Hai."}],
     "Lịch hiện có chưa ghi giờ mở cửa vào thứ Hai.", None),
    ([{"text": "x" * 601}, {"text": " "}],
     "Mình đã lấy được thông tin địa điểm ở trên, nhưng chưa thể trả lời câu hỏi cụ thể.", "COMPOSER_FAILED"),
])
def test_specific_place_question_appends_answer_after_catalog_card(monkeypatch, replies, expected_answer, expected_error):
    graph, reader, resolver, executed = fixtures(monkeypatch)
    reader.read_details.side_effect = None
    reader.read_details.return_value = PlaceDetailsResult(
        status="FOUND", requested_fields=["opening_hours"],
        place={"place_id": "p:001", "name": "Fixture", "opening_hours": {
            "weekly_schedule": [{"weekday": 2, "open": "08:00", "close": "17:00", "is_closed": False}],
        }},
    )
    focus = "Bảo tàng có mở cửa vào thứ Hai không?"
    llm = MockLLMAdapter([place_call(place_name="Fixture", fields=["opening_hours"], answer_focus=focus)])
    composer = MockLLMAdapter([dict(kind="final", output=reply) for reply in replies])
    turn = chat(graph, "Fixture thứ hai mở cửa ko?", llm=llm, composer=composer,
                place_reader=reader, place_resolver=resolver)
    card, answer = turn.reply.split("\n\n---\n\n")
    assert "Thứ 3 — 08:00–17:00" in card
    if expected_error:
        assert answer.startswith(expected_answer)
    else:
        assert answer == expected_answer
    assert turn.tool_status == "FOUND" and turn.error == expected_error
    assert len(executed) == len(llm.requests) == reader.read_details.await_count == 1
    assert len(composer.requests) == len(replies) and not composer.requests[0].tools
    data = composer.requests[0].messages[-1]["content"]
    assert data["response_instruction"] == focus
    assert [day["weekday"] for day in data["facts"]["place"]["opening_hours"]["weekly_schedule"]] == [2]
    if len(replies) > 1:
        assert composer.requests[1].messages[-1]["content"]["previous_output"] == replies[0]


@pytest.mark.parametrize("bad, issue", [
    ({"place_id": "p:001", "place_name": "Fixture"}, "schema"),
    ({"place_id": "p:001", "place_id_evidence": "p:001"}, "binding"),
])
def test_place_retry_feeds_original_output_and_checks_new_call(monkeypatch, bad, issue):
    graph, reader, resolver, executed = fixtures(monkeypatch)
    fixed = {"place_name": "Fixture", "fields": ["address"]}
    llm = MockLLMAdapter([place_call(**bad), place_call("retry", **fixed)])
    turn = chat(graph, "Fixture p:001-extra ở đâu?", llm=llm, place_reader=reader, place_resolver=resolver)
    assert turn.tool_status == "FOUND"
    assert executed == [("get_place_details", bad), ("get_place_details", fixed)]
    sent = llm.requests[1]
    assert sent.messages[-2]["tool_calls"][0]["arguments"] == bad
    assert [tool["name"] for tool in sent.tools] == ["get_place_details"]
    if issue == "schema":
        assert sent.messages[-1]["argument_issues"][0]["type"] == "value_error"
    else:
        assert sent.messages[-1]["output"]["validation_error"]["field"] == "place_id"
    assert reader.read_details.await_count == resolver.resolve.await_count == 1
    graph.run_turn.assert_not_called()


@pytest.mark.parametrize("retry, code", [
    (planning_call(), "PLACE_DETAILS_RETRY_REQUIRED"),
    (place_call(place_name="Fixture"), "TOOL_CALL_ID_CONFLICT"),
    (place_call(place_id="p:001"), "INVALID_PLACE_BINDING"),
    (place_call("retry_again", place_id="p:001"), "INVALID_PLACE_BINDING"),
    (finish("information"), "INVALID_PLACE_BINDING"),
])
def test_place_retry_stops_without_publishing_invalid_data(monkeypatch, retry, code):
    graph, reader, resolver, executed = fixtures(monkeypatch)
    llm = MockLLMAdapter([place_call(place_id="p:001"), retry])
    composer = MockLLMAdapter([])
    turn = chat(graph, "Tra cứu Fixture", llm=llm, composer=composer, place_reader=reader, place_resolver=resolver)
    assert turn.error == code and turn.place_lookup is not None and turn.place_lookup.recent is None
    assert len(llm.requests) == 2 and not composer.requests
    assert len(executed) == (2 if retry.get("tool_calls", [{}])[0].get("id") == "retry_again" else 1)
    reader.read_details.assert_not_called()
    resolver.resolve.assert_not_called()
    graph.run_turn.assert_not_called()


@pytest.mark.parametrize("failure, code", [
    (TimeoutError(), "TOOL_TIMEOUT"),
    (ApplicationError("CATALOG_UNAVAILABLE", "fixture"), "CATALOG_UNAVAILABLE"),
    ({"status": "FOUND"}, "INVALID_STORED_PLACE"),
    (None, "PLACE_NOT_FOUND"),
])
def test_place_reader_failures_are_terminal(monkeypatch, failure, code):
    graph, reader, resolver, executed = fixtures(monkeypatch)
    reader.read_details.side_effect = failure if isinstance(failure, Exception) else None
    reader.read_details.return_value = failure
    llm = MockLLMAdapter([place_call(place_id="p:001", place_id_evidence="p:001")])
    composer = MockLLMAdapter([])
    turn = chat(graph, "p:001", llm=llm, composer=composer, place_reader=reader, place_resolver=resolver)
    assert turn.error == code and not turn.planning
    assert len(executed) == len(llm.requests) == reader.read_details.await_count == 1
    assert not composer.requests
    graph.run_turn.assert_not_called()


def test_native_place_retry_carries_validation_issues_and_only_place_tool(monkeypatch):
    graph, reader, resolver, executed = fixtures(monkeypatch)
    bad = dict(place_id="p:001", place_name="Fixture")
    corrected = dict(place_name="Fixture", fields=["address"])
    client = FakeClient([
        response([dict(type="function_call", id=f"fc_{index}", call_id=f"call_{index}",
                       name="get_place_details", arguments=json.dumps(args), status="completed")])
        for index, args in enumerate((bad, corrected))
    ])
    llm = OpenAILLMAdapter(model="test-model", client=client)
    turn = chat(graph, "Fixture ở đâu?", llm=llm, place_reader=reader, place_resolver=resolver)
    assert turn.tool_status == "FOUND" and len(executed) == 2
    original = next(item for item in client.requests[1]["input"] if item.get("type") == "function_call")
    evidence = next(item for item in client.requests[1]["input"] if item.get("type") == "function_call_output")
    assert json.loads(original["arguments"]) == bad
    feedback = json.loads(evidence["output"])
    assert feedback["error"]["code"] == "INVALID_TOOL_ARGUMENTS" and feedback["argument_issues"][0]["loc"] == []
    assert [tool["name"] for tool in client.requests[1]["tools"]] == ["get_place_details"]
    published = next(tool for tool in client.requests[0]["tools"] if tool["name"] == "get_place_details")
    assert published["strict"] and set(published["parameters"]["required"]) == set(PlaceDetailsArgs.model_fields)
    graph.run_turn.assert_not_called()


def test_cancellation_leaves_place_tool_and_graph_without_a_result(monkeypatch):
    graph, reader, resolver, executed = fixtures(monkeypatch)
    reader.read_details.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        chat(graph, "p:001", place_call(place_id="p:001", place_id_evidence="p:001"),
             place_reader=reader, place_resolver=resolver)
    assert len(executed) == reader.read_details.await_count == 1
    graph.run_turn.assert_not_called()


def batch_fixtures(monkeypatch):
    graph, reader, _, executed = fixtures(monkeypatch)
    rows = {
        'A': dict(place_id='A', name='Vườn A', area_id='da_lat'),
        'B': dict(place_id='B', name='Vườn B', area_id='da_lat'),
        'C': dict(place_id='C', name='Vườn B', area_id='da_nang'),
    }

    async def identities(keys, *, limit):
        return {key: ([row for row in rows.values() if row['name'] == key[0]
                       and key[1] in (None, row['area_id'])][:limit], True, False) for key in keys}

    async def details(ids, fields):
        return {key: PlaceDetailsResult(status='FOUND', requested_fields=fields,
            missing_fields=fields if key == 'B' else [], place=dict(rows[key], catalog_source='csv',
                price={'min': 20, 'max': 30, 'currency': 'VND', 'unit': 'VND_PER_PERSON',
                       'source_status': 'VERIFIED_PRICE', 'source_urls': ['https://example.test/ticket']}
                if key != 'B' and 'price' in fields else None)) for key in reversed(ids) if key in rows}

    reader.find_identities_batch = AsyncMock(side_effect=identities)
    reader.read_details_batch = AsyncMock(side_effect=details)
    return graph, reader, PlaceIdentityResolver(reader), executed


def test_batch_names_areas_partial_results_and_deduplication(monkeypatch):
    graph, reader, resolver, executed = batch_fixtures(monkeypatch)
    selectors = [{'place_name': 'Vườn B', 'area': 'Đà Lạt'}, {'place_name': 'Không tồn tại'},
                 {'place_name': 'Vườn B'}, {'place_name': 'Vườn A'}, {'place_id': 'B', 'place_id_evidence': 'B'}]
    model = MockLLMAdapter([place_call(places=selectors, fields=['price'], answer_focus='Giá vé')])
    composer = MockLLMAdapter([dict(kind='final', output=dict(text='Đây là thông tin giá hiện có.'))])
    turn = chat(graph, 'Xem giá vé các vườn và mã B.', llm=model, composer=composer,
                place_reader=reader, place_resolver=resolver)
    assert turn.tool_status == 'PARTIAL' and turn.error is None and not turn.planning
    assert [ref.place_id for ref in turn.place_lookup.recent_places] == ['B', 'A']
    assert [ref.place_id for ref in turn.place_lookup.choices] == ['B', 'C']
    assert turn.reply.index('Thông tin địa điểm — Vườn B') < turn.reply.index('Không tồn tại')
    assert turn.reply.index('Địa điểm 2') < turn.reply.index('Thông tin địa điểm — Vườn A')
    assert 'chưa có đủ thông tin về giá' in turn.reply
    facts = composer.requests[0].messages[-1]['content']['facts']
    assert [item['place']['place_id'] for item in facts] == ['B', 'A']
    assert facts[0]['place']['price'] is None and facts[0]['missing_fields'] == ['price']
    assert facts[1]['place']['price']['source_urls'] == ['https://example.test/ticket']
    assert facts[1]['place']['price']['unit'] == 'VND_PER_PERSON'
    assert facts[1]['place']['price']['source_status'] == 'VERIFIED_PRICE'
    reader.find_identities_batch.assert_awaited_once()
    reader.read_details_batch.assert_awaited_once_with(['B', 'A'], ['price'])
    assert len(executed) == len(model.requests) == len(composer.requests) == 1
    graph.run_turn.assert_not_called()


@pytest.mark.parametrize('content, day, ids, field', [
    ('cả 3', None, ['C', 'A', 'B'], 'opening_hours'),
    ('cả hai', None, ['C', 'A'], 'price'),
    ('tất cả những chỗ đó', None, ['A', 'C', 'B'], 'price'),
    ('Tất cả địa điểm tham quan ngày 3 mở cửa lúc mấy giờ?', 3, ['C', 'A'], 'opening_hours'),
    ('Giá vé của các địa điểm ngày 2 là bao nhiêu?', 2, ['A', 'B'], 'price'),
])
def test_batch_references_use_one_model_decision(content, day, ids, field, monkeypatch):
    graph, reader, resolver, executed = batch_fixtures(monkeypatch)
    refs = tuple(PlaceReference(place_id=key, name=f'Điểm {key}', reference_id=f'ref:{key}',
               source='itinerary' if day else 'catalog', day=day, position=index,
               activity_kind='visit' if day else None) for index, key in enumerate(ids, 1))
    model = MockLLMAdapter([place_call(places=[{'reference_id': ref.reference_id} for ref in refs], fields=[field])])
    turn = chat(graph, content, llm=model, place_reader=reader, place_resolver=resolver, place_refs=refs,
                history=[{'role': 'assistant', 'content': ', '.join(ref.name for ref in refs)}])
    assert turn.tool_status == 'FOUND' and turn.error is None and not turn.planning
    assert [ref.place_id for ref in turn.place_lookup.recent_places] == ids
    assert [ref['place_id'] for ref in model.requests[0].messages[-1]['content']['place_refs']] == ids
    assert len(executed) == len(model.requests) == 1
    reader.find_identities_batch.assert_not_called()
    reader.read_details_batch.assert_awaited_once_with(ids, [field])
    graph.run_turn.assert_not_called()


def test_oversized_batch_uses_schema_feedback_without_catalog_reads(monkeypatch):
    graph, reader, resolver, executed = batch_fixtures(monkeypatch)
    oversized = [{'place_name': f'Điểm {index}'} for index in range(BATCH_LIMIT + 1)]
    model = MockLLMAdapter([place_call(places=oversized), place_call('retry', places=oversized)])
    turn = chat(graph, 'Xem tất cả các điểm.', llm=model, place_reader=reader, place_resolver=resolver)
    assert turn.error == 'INVALID_TOOL_ARGUMENTS'
    assert model.requests[1].messages[-1]['argument_issues'][0]['loc'] == ['places']
    assert len(model.requests) == len(executed) == 2
    reader.find_identities_batch.assert_not_called()
    reader.read_details_batch.assert_not_called()
    graph.run_turn.assert_not_called()


def test_batch_binding_validation_blocks_catalog_and_reports_index(monkeypatch):
    graph, reader, resolver, executed = batch_fixtures(monkeypatch)
    model = MockLLMAdapter([place_call(places=[{'place_name': 'Vườn A'}, {'reference_id': 'stale'}]),
        place_call('retry', places=[{'place_name': 'Vườn A'}, {}], fields=['price'])])
    turn = chat(graph, 'Xem giá vé Vườn A và chỗ đó.', llm=model, place_reader=reader, place_resolver=resolver)
    assert turn.tool_status == 'PARTIAL'
    assert model.requests[1].messages[-1]['output']['validation_error']['request_index'] == 2
    assert 'Bạn cho mình biết tên chính xác' in turn.reply
    assert len(executed) == 2
    reader.find_identities_batch.assert_awaited_once()
    reader.read_details_batch.assert_awaited_once_with(['A'], ['price'])
    graph.run_turn.assert_not_called()


def test_policy_still_rejects_multiple_independent_calls(monkeypatch):
    graph, reader, resolver, executed = batch_fixtures(monkeypatch)
    separate = [place_call(key, place_name=f'Điểm {key}')['tool_calls'][0] for key in ['A', 'B', 'C']]
    model = MockLLMAdapter([dict(kind='tools', tool_calls=separate)])
    turn = chat(graph, 'Chi tiết các địa điểm', llm=model, place_reader=reader, place_resolver=resolver)
    assert turn.error == 'MULTIPLE_TOOL_CALLS' and len(model.requests) == 1 and not executed
    reader.read_details_batch.assert_not_called()
    graph.run_turn.assert_not_called()
