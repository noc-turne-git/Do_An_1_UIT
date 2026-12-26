"""The context budget must measure exactly what the provider receives."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ConfigDict, TypeAdapter

from ai.agents.contracts import AgentContext, AgentDefinition, ExecutionLimits
from ai.agents.llm import LLMRequest, MockLLMAdapter, tokens
from ai.agents.llm.openai import OpenAILLMAdapter
from ai.agents.llm.payload import measured_payload
from ai.agents.runtime.harness import AgentHarness
from ai.agents.tools import ToolDefinition, ToolRegistry
from ai.config import AISettings
from ai.orchestration.orchestrator_contracts import FinishDecision
from ai.prompts import orchestrator as prompts
from ai.schemas.chat_memory import CONTEXT_TARGET_BYTES
from ai.tools.registry import business_tools

TOOLS = ('recommend_destination', 'get_place_details', 'estimate_route', 'manage_favorite_places',
         'manage_travel_preferences', 'get_travel_information', 'estimate_place_cost', 'search_places',
         'analyze_itinerary')


async def handler(args):
    raise AssertionError('No tool runs in a payload test')


class ExtraArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')
    query: str


def full_registry():
    """Every registered business tool, padded to the 12 of the design with copies of the largest one."""
    registry = ToolRegistry()
    available = business_tools(handler, timeout=10, **dict.fromkeys(TOOLS, handler)).list()
    largest = max(available, key=lambda tool: len(json.dumps(TypeAdapter(tool.input_schema).json_schema())))
    for tool in available:
        registry.register(tool)
    for index in range(12 - len(available)):
        registry.register(ToolDefinition(name=f'future_tool_{index}', description=largest.description,
            input_schema=largest.input_schema, output_schema=largest.output_schema, handler=handler,
            timeout=10))
    return registry



def orchestrator_request(registry, llm, **input_data):
    prompt = ''.join(value for name, value in vars(prompts).items()
                     if name.endswith('PROMPT') and isinstance(value, str))
    limits = ExecutionLimits(max_model_context_tokens=AISettings(_env_file=None).chat_model_context_tokens)
    definition = AgentDefinition(name='test', description='test', system_prompt=prompt, output_schema=FinishDecision,
                                 allowed_tools={tool.name for tool in registry.list()}, limits=limits)
    captured = []

    async def capture(request, index):
        captured.append(request)
        return request
    result = asyncio.run(AgentHarness(llm, registry).run(definition, AgentContext(
        request_id='test', input_data=input_data), prepare_request=capture))
    return captured[0], result


def test_twelve_tools_reach_the_model_without_output_schemas():
    registry = full_registry()
    assert len(registry.list()) == 12
    llm = MockLLMAdapter([dict(kind='final', output=dict(
        kind='conversation', response_instruction='Chào', reply='Chào bạn'))])
    request, result = orchestrator_request(registry, llm, content='Ngày 2 di chuyển mất bao lâu?', padding='đ' * 8000)
    assert result.error is None and len(llm.requests) == 1
    assert all(set(tool) == {'name', 'description', 'input_schema'} for tool in request.tools)
    # Tool schemas already exceed the soft target. They count toward the hard limits only.
    assert request.context_bytes() > CONTEXT_TARGET_BYTES > request.conversation_bytes()
    assert request.estimated_input_tokens() + request.max_output_tokens < 131072
    # Runtime validation still owns the full output contract.
    assert all(tool.output_schema is not None for tool in registry.list())


def test_measured_payload_equals_the_body_the_adapter_sends():
    sent = []

    class Responses:
        async def create(self, **payload):
            sent.append(payload)
            raise ValueError('stop after capture')

    llm = OpenAILLMAdapter(model='test-model', client=SimpleNamespace(responses=Responses()))
    request, result = orchestrator_request(full_registry(), llm, content='Xin chào')
    assert result.error.code == 'LLM_ADAPTER_ERROR'
    transport = {'model', 'store', 'stream', 'max_output_tokens'}
    assert {key: value for key, value in sent[0].items() if key not in transport} == measured_payload(request)


def test_estimate_covers_messages_tools_schema_and_provider_reserve():
    tool = {'name': 'find', 'description': 'Find a place', 'input_schema': ExtraArgs.model_json_schema()}
    base = LLMRequest(messages=[{'role': 'user', 'content': 'Xin chào'}], tools=[], output_schema={'type': 'object',
                      'properties': {}, 'additionalProperties': False})
    sizes = [request.estimated_input_tokens() for request in (
        base,
        base.model_copy(update={'messages': [*base.messages, {'role': 'user', 'content': 'Đà Lạt ' * 20}]}),
        base.model_copy(update={'tools': [tool]}),
        base.model_copy(update={'output_schema': ExtraArgs.model_json_schema()}))]
    assert sizes[0] > tokens.PROVIDER_RESERVE_TOKENS
    assert all(size > sizes[0] for size in sizes[1:])


def test_known_model_uses_its_encoder_and_other_models_use_the_fallback(monkeypatch):
    monkeypatch.setattr(tokens, '_encoders', {})
    text = 'Đà Lạt {"day":2}'
    fallback = tokens.count_tokens(text, 'cx/gpt-5.6-sol')
    assert fallback == tokens.count_tokens(text) == tokens.count_tokens(text, 'unknown-model')
    monkeypatch.setitem(tokens._encoders, 'o200k_base', SimpleNamespace(encode_ordinary=str.split))
    assert tokens.count_tokens(text, 'cx/gpt-5.6-sol') == 3
    assert tokens.estimator_name('cx/gpt-5.6-sol') == 'o200k_base'
    assert tokens.count_tokens(text, 'unknown-model') == fallback
    assert tokens.estimator_name('unknown-model') == 'fallback'


def test_tokenizer_failure_keeps_the_fallback(monkeypatch):
    tiktoken = pytest.importorskip('tiktoken')
    monkeypatch.setattr(tokens, '_encoders', {'o200k_base': None})

    def offline(name):
        raise OSError('offline')
    monkeypatch.setattr(tiktoken, 'get_encoding', offline)
    tokens.load_encoder('o200k_base')
    assert tokens.estimator_name('gpt-5') == 'fallback'
    assert tokens.count_tokens('abcd', 'gpt-5') == 2


def test_hard_token_limit_still_stops_an_oversized_request_before_the_model():
    llm = MockLLMAdapter([])
    _, result = orchestrator_request(full_registry(), llm, content='đ' * 60000)
    assert result.error.code == 'MAX_MODEL_CONTEXT'
    assert llm.requests == []
