"""Provider-independent conversation boundary and scripted offline adapter."""
from typing import Any, Literal, Protocol
from pydantic import Field, model_validator
from ai.agents.contracts import Contract
from ai.agents.llm.payload import input_items, measured_payload, model_json, model_text
from ai.agents.llm.tokens import PROVIDER_RESERVE_TOKENS, count_tokens

class ToolCall(Contract):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments: dict[str, Any]

class ToolPlan(Contract):
    """One model decision: independent calls, followed by wording or another decision."""
    calls: list[ToolCall] = Field(min_length=1, max_length=3)
    after_tools: Literal['compose', 'continue']

class LLMResponse(Contract):
    kind: Literal['final', 'tools', 'needs_input']
    output: Any = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    pending_fields: list[str] = Field(default_factory=list)
    provider_items: list[dict[str, Any]] = Field(default_factory=list)
    token_usage: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode='after')
    def consistent(self):
        if (self.kind == 'tools') != bool(self.tool_calls):
            raise ValueError('Tool calls required only for tools response')
        if (self.kind == 'needs_input') != bool(self.pending_fields):
            raise ValueError('Pending fields required only for needs_input')
        if self.kind != 'final' and self.output is not None:
            raise ValueError('Only final may have output')
        return self

class LLMRequest(Contract):
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    parallel_tool_calls: bool | None = None
    output_schema: dict[str, Any]
    model: str | None = None
    max_output_tokens: int = 4096
    max_output_bytes: int = 65536

    def context_bytes(self) -> int:
        return len(model_json(measured_payload(self)).encode('utf-8'))

    def conversation_bytes(self) -> int:
        """Size without the system prompt and schemas, which no history selection can reduce."""
        return len(model_json(input_items([message for message in self.messages
            if message['role'] not in {'system', 'developer'}])).encode('utf-8'))

    def estimated_input_tokens(self) -> int:
        return count_tokens(model_text(measured_payload(self)), self.model) + PROVIDER_RESERVE_TOKENS

class LLMAdapter(Protocol):
    async def respond(self, request: LLMRequest) -> LLMResponse: ...

class TransientLLMError(Exception):
    """Adapter explicitly signals a retryable provider failure; message is never logged."""

    def __init__(self, message: str, *, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message)

class ProviderError(Exception):
    """Safe stable code plus non-sensitive diagnostic metadata for internal logs."""
    def __init__(self, code, *, diagnostic=None):
        self.code = code
        self.diagnostic = diagnostic or {}
        super().__init__(code)

class MockLLMAdapter:
    """Scripted response stream. Create one instance per invocation."""
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    async def respond(self, request):
        self.requests.append(request.model_copy(deep=True))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return LLMResponse.model_validate(response)

