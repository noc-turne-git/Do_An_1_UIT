"""Offline acceptance using real SDK models/transport; live access is opt-in."""
import asyncio
import json
import os
from types import SimpleNamespace

import httpx
import pytest
from openai import AsyncOpenAI
from openai.types.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from ai.agents.contracts import AgentContext, AgentDefinition, AgentStatus
from ai.agents.llm import LLMRequest
from ai.agents.llm.openai import OpenAILLMAdapter
from ai.agents.runtime.factory import create_agent_harness
from ai.agents.skills import SkillLoader, SkillRegistry
from ai.agents.tools import ToolDefinition, ToolRegistry
from ai.config import AISettings as Settings


class Value(BaseModel):
    model_config = ConfigDict(extra='forbid')
    value: int = Field(ge=0)


def response(items, status='completed'):
    return Response.model_validate(dict(id='resp_test', object='response', created_at=0,
        model='test-model', status=status, output=items, parallel_tool_calls=True,
        tool_choice='auto', tools=[], usage=dict(input_tokens=10, output_tokens=5, total_tokens=15,
            input_tokens_details={'cached_tokens': 0, 'cache_write_tokens': 0},
            output_tokens_details={'reasoning_tokens': 0})))


def final(value=3):
    return response([dict(type='message', id='msg_1', role='assistant', status='completed',
        content=[dict(type='output_text', text=json.dumps({'value': value}), annotations=[])])])


def call(identity, value=1):
    return dict(type='function_call', id='fc_' + identity, call_id=identity,
                name='echo', arguments=json.dumps({'value': value}), status='completed')


class FakeClient:
    def __init__(self, script):
        self.script, self.requests = iter(script), []
        self.responses = self

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        item = next(self.script)
        if isinstance(item, BaseException):
            raise item
        if kwargs.get('stream'):
            return FakeStream([SimpleNamespace(type='response.' + item.status, response=item,
                model_dump=lambda **kw: {'type': 'response.' + item.status,
                                         'response': item.model_dump(**kw)})])
        return item


class FakeStream:
    def __init__(self, events):
        self.events, self.closed = events, False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def __aiter__(self):
        for event in self.events:
            yield event


def setup(client=None, **limits):
    tools, skills = ToolRegistry(), SkillRegistry()
    effects = []
    async def echo(value):
        effects.append(value.value)
        return value
    tools.register(ToolDefinition(name='echo', description='Mock echo', input_schema=Value,
                                  output_schema=Value, handler=echo, side_effects=True))
    skills.register(SkillLoader.from_markdown('---\n{"name":"sample","description":"Mock skill","required_tools":["echo"]}\n---\nUse echo for data, then return the schema.'))
    definition = AgentDefinition(name='generic', description='Acceptance', system_prompt='Use tools.',
        allowed_tools={'echo'}, allowed_skills={'sample'}, output_schema=Value, limits=limits)
    settings = Settings(_env_file=None, llm_provider='openai', llm_model='test-model')
    harness = create_agent_harness(definition, settings, tools=tools, skills=skills, client=client)
    return definition, harness, effects


def test_generic_multistep_multiple_calls_and_reasoning_continuity():
    reasoning = dict(type='reasoning', id='rs_1', summary=[], encrypted_content='opaque')
    client = FakeClient([response([reasoning, call('a'), call('b', 2)]),
                         response([call('a'), call('c', 3)]), final()])
    definition, harness, effects = setup(client)
    result = asyncio.run(harness.run(definition, AgentContext(request_id='correlation', input_data={}), skills=['sample']))
    assert result.status == AgentStatus.SUCCESS and result.output == Value(value=3)
    assert effects == [1, 2, 3]  # a is cached, never executed twice
    assert result.token_usage['total_tokens'] == 45
    sent = client.requests[-1]
    assert reasoning in sent['input']
    outputs = [i for i in sent['input'] if i.get('type') == 'function_call_output']
    assert [i['call_id'] for i in outputs] == ['a', 'b', 'a', 'c']
    assert json.loads(outputs[0]['output'])['trust'] == 'untrusted_tool_result'
    assert sent['text']['format']['schema']['additionalProperties'] is False
    assert sent['tools'][0]['parameters']['required'] == ['value']
    assert sent['store'] is False
    assert 'include' not in sent


@pytest.mark.parametrize('item,code', [
    (response([], 'failed'), 'LLM_RESPONSE_FAILED'),
    (response([], 'incomplete'), 'LLM_INCOMPLETE_RESPONSE'),
    (response([dict(type='message', id='msg', role='assistant', status='completed',
                   content=[dict(type='refusal', refusal='No')])]), 'LLM_REFUSAL'),
    (response([dict(type='message', id='msg', role='assistant', status='completed',
                   content=[dict(type='output_text', text='bad json', annotations=[])])]), 'INVALID_LLM_RESPONSE'),
    (final(-1), 'INVALID_AGENT_OUTPUT'),
    (response([dict(call('a'), arguments='[]')]), 'INVALID_LLM_RESPONSE'),
])
def test_invalid_responses(item, code):
    definition, harness, _ = setup(FakeClient([item]))
    result = asyncio.run(harness.run(definition, AgentContext(request_id='r', input_data={})))
    assert result.error.code == code


@pytest.mark.parametrize('status,code,count', [
    (401, 'LLM_AUTHENTICATION_ERROR', 1), (400, 'LLM_REQUEST_ERROR', 1),
    (429, 'LLM_TRANSIENT_ERROR', 2), (503, 'LLM_TRANSIENT_ERROR', 2),
])
def test_real_sdk_http_mapping_and_no_nested_retries(status, code, count):
    async def check():
        requests = []
        async def handle(request):
            requests.append(json.loads(request.content))
            return httpx.Response(status, json={'error': {'message': 'secret credential', 'type': 'test'}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            async with AsyncOpenAI(api_key='fake', http_client=http, max_retries=7) as client:
                definition, harness, _ = setup(client, max_retries=1, retry_backoff=0)
                result = await harness.run(definition, AgentContext(request_id='r', input_data={}))
                assert result.error.code == code
                assert len(requests) == count
                assert 'secret credential' not in result.model_dump_json()
    asyncio.run(check())


def test_skill_cannot_expand_tools():
    client = FakeClient([])
    definition, harness, _ = setup(client)
    definition.allowed_tools = frozenset()
    result = asyncio.run(harness.run(definition, AgentContext(request_id='r', input_data={}), skills=['sample']))
    assert result.error.code == 'SKILL_TOOL_PERMISSION_CONFLICT' and not client.requests


def test_openai_cancellation_propagates():
    async def check():
        started, cleaned = asyncio.Event(), asyncio.Event()
        class Slow(FakeClient):
            async def create(self, **kwargs):
                started.set()
                try:
                    await asyncio.sleep(10)
                finally:
                    cleaned.set()
        definition, harness, _ = setup(Slow([]))
        task = asyncio.create_task(harness.run(definition, AgentContext(request_id='r', input_data={})))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned.is_set()
    asyncio.run(check())


def test_root_favorite_union_keeps_runtime_contract():
    from pydantic import TypeAdapter, ValidationError
    from ai.schemas.favorite_places import FavoriteArgs
    from ai.agents.llm.openai import tool_parameters
    adapter = TypeAdapter(FavoriteArgs)
    schema, strict = tool_parameters(adapter.json_schema())
    assert schema['type'] == 'object' and strict is False
    assert len(schema['oneOf']) == 4
    assert schema['discriminator']['propertyName'] == 'action'
    assert adapter.validate_python({'action': 'delete', 'target': {'place_id': 'p1'}}).action == 'delete'
    with pytest.raises(ValidationError):
        adapter.validate_python({'action': 'delete', 'target': {'place_id': 'p1'}, 'note': 'extra'})
    assert tool_parameters(Value.model_json_schema())[1] is True


@pytest.mark.parametrize('ending,expected', [('completed', None), ('error', 'LLM_PROVIDER_ERROR'),
                                            ('truncated', 'LLM_INCOMPLETE_RESPONSE')])
def test_real_sdk_stream_requires_terminal_response_and_preserves_error(ending, expected):
    async def check():
        initial = {'type': 'response.created', 'response': response([], 'in_progress').model_dump(mode='json')}
        events = [initial]
        if ending == 'completed':
            events.append({'type': 'response.completed', 'response': final().model_dump(mode='json')})
        elif ending == 'error':
            events.append({'type': 'error', 'error': {'message': 'Invalid schema: oneOf unsupported',
                           'type': 'invalid_request_error', 'code': 'invalid_function_parameters'}})
        body = ''.join('data: ' + json.dumps(event) + '\n\n' for event in events) + 'data: [DONE]\n\n'
        async def handle(request):
            assert json.loads(request.content)['stream'] is True
            return httpx.Response(200, headers={'Content-Type': 'text/event-stream'}, content=body)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            async with AsyncOpenAI(api_key='fake', http_client=http) as client:
                definition, harness, effects = setup(client)
                result = await harness.run(definition, AgentContext(request_id='r', input_data={}))
                assert effects == []
                if expected:
                    assert result.error.code == expected
                else:
                    assert result.output.value == 3
    asyncio.run(check())
