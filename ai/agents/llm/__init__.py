"""Provider-independent conversation boundary and scripted offline adapter."""
from typing import Any, Literal, Protocol
from pydantic import Field, model_validator
from ai.agents.contracts import Contract

class ToolCall(Contract):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments: dict[str, Any]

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
    max_output_tokens: int = 4096
    max_output_bytes: int = 65536

    def context_bytes(self) -> int:
        return len(self.model_dump_json().encode('utf-8'))

    def estimated_input_tokens(self, context_bytes: int) -> int:
        # Byte-based bound for unknown provider tokenizers, including framing.
        return context_bytes + 64 + 16 * (len(self.messages) + len(self.tools))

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

