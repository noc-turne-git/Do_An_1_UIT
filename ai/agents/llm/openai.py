"""Responses transport only; the shared harness owns execution and retry policy."""
import json
from copy import deepcopy

from openai import (AsyncOpenAI, APIConnectionError, APITimeoutError,
                    APIError, APIStatusError, AuthenticationError, RateLimitError)

from ai.agents.llm import LLMResponse, ToolCall, TransientLLMError, ProviderError
from ai.logging import log_execution, traced


def strict_schema(schema, *, omit_titles=False):
    # Reject dynamic maps before the SDK can silently close them.
    def check(value, path):
        if isinstance(value, dict):
            # Pydantic labels repeat field names. Preserve properties named
            # "title", whose values are themselves schema objects.
            if omit_titles and isinstance(value.get('title'), str):
                value.pop('title')
            object_shape = (value.get('type') == 'object' or 'properties' in value or
                            'patternProperties' in value or 'additionalProperties' in value)
            if object_shape and value.get('additionalProperties') is not False:
                raise ValueError(f'Incompatible strict JSON Schema at {path}: '
                                 'object requires additionalProperties=false')
            for key, child in value.items():
                check(child, f'{path}/{key}')
        elif isinstance(value, list):
            for index, child in enumerate(value):
                check(child, f'{path}/{index}')

    result = deepcopy(schema)
    check(result, '$')
    # SDK's conversion preserves $refs and makes optional fields required.
    from openai.lib._pydantic import _ensure_strict_json_schema
    return _ensure_strict_json_schema(result, path=(), root=result)


def _model_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def tool_parameters(schema):
    parameters = strict_schema(schema, omit_titles=True)
    # Responses strict mode cannot express a discriminated union at the root.
    # Keep every branch constraint and the original runtime validator intact.
    if parameters.get('oneOf') and parameters.get('discriminator'):
        definitions = parameters.get('$defs', {})
        branches = [definitions.get(item.get('$ref', '').removeprefix('#/$defs/'), item)
                    for item in parameters['oneOf']]
        if all(branch.get('type') == 'object' for branch in branches):
            parameters['type'] = 'object'
            return parameters, False
    return parameters, True


class OpenAILLMAdapter:
    def __init__(self, *, model, api_key=None, timeout=30, client=None, base_url=None,
                 include_encrypted_reasoning=False):
        self.model = model
        self.include_encrypted_reasoning = include_encrypted_reasoning
        self._owns_client = client is None
        source = client if client is not None else AsyncOpenAI(
            api_key=api_key, timeout=timeout, max_retries=0, base_url=base_url)
        # Even injected real SDK clients must not retry below the harness.
        options = {'max_retries': 0}
        if base_url is not None:
            options['base_url'] = base_url
        self.client = source.with_options(**options) if hasattr(source, 'with_options') else source

    async def aclose(self):
        if self._owns_client:
            await self.client.close()

    @traced('llm.provider')
    async def respond(self, request):
        items = []
        for message in request.messages:
            role = message['role']
            if role == 'assistant' and 'provider_items' in message:
                items.extend(deepcopy(message['provider_items']))
            elif role == 'assistant' and 'tool_calls' in message:
                items.extend(dict(type='function_call', call_id=c['id'], name=c['name'],
                                  arguments=_model_json(c['arguments'])) for c in message['tool_calls'])
            elif role == 'tool':
                result = {'trust': 'untrusted_tool_result', 'output': message['output'], 'error': message['error']}
                if message.get('argument_issues'):
                    result['argument_issues'] = message['argument_issues']
                items.append(dict(type='function_call_output', call_id=message['call_id'],
                                  output=_model_json(result)))
            else:
                content = message.get('content', '')
                items.append(dict(role=role, content=content if isinstance(content, str) else _model_json(content)))
        try:
            payload = dict(
                model=self.model, input=items, store=False, stream=True,
                text={'format': {'type': 'json_schema', 'name': 'agent_output',
                                 'schema': strict_schema(request.output_schema, omit_titles=True), 'strict': True}},
                max_output_tokens=request.max_output_tokens)
            # Empty tools and encrypted reasoning are optional Responses features.
            # Omitting them improves compatibility with OpenAI-compatible gateways.
            if request.tools:
                if request.parallel_tool_calls is not None:
                    payload['parallel_tool_calls'] = request.parallel_tool_calls
                payload['tools'] = []
                for tool in request.tools:
                    parameters, strict = tool_parameters(tool['input_schema'])
                    payload['tools'].append(dict(type='function', name=tool['name'],
                        description=tool['description'], parameters=parameters, strict=strict))
            if self.include_encrypted_reasoning:
                payload['include'] = ['reasoning.encrypted_content']
            log_execution(step='llm.provider', event_type='llm.provider_request', phase='sent',
                input={'provider_payload': payload}, result={'provider': 'openai-compatible', 'model': self.model})
            response = None
            stream = await self.client.responses.create(**payload)
            async with stream:
                async for event in stream:
                    raw = event.model_dump(mode='json')
                    log_execution(step='llm.provider', event_type='llm.provider_stream_event',
                        phase='received', result={'event': raw})
                    if event.type == 'error':
                        raise ProviderError('LLM_RESPONSE_FAILED', diagnostic={'event': raw})
                    if event.type in {'response.completed', 'response.failed', 'response.incomplete'}:
                        response = event.response
                        break
            if response is None:
                raise ProviderError('LLM_INCOMPLETE_RESPONSE', diagnostic={'reason': 'stream_ended_without_terminal_response'})
        except AuthenticationError as exc:
            raise ProviderError('LLM_AUTHENTICATION_ERROR', diagnostic=_diagnostic(exc)) from None
        except APITimeoutError:
            raise TimeoutError() from None
        except APIConnectionError:
            raise TransientLLMError('Provider temporarily unavailable') from None
        except APIStatusError as exc:
            if isinstance(exc, RateLimitError) or exc.status_code >= 500 or exc.status_code in (408, 409):
                raise TransientLLMError('Provider temporarily unavailable', status_code=exc.status_code) from None
            raise ProviderError('LLM_REQUEST_ERROR', diagnostic=_diagnostic(exc)) from None
        except APIError as exc:
            raise ProviderError('LLM_PROVIDER_ERROR', diagnostic=_diagnostic(exc)) from None
        except (AttributeError, TypeError, ValueError) as exc:
            # SDK/API-shape incompatibilities must not be collapsed into the
            # harness's opaque LLM_EXECUTION_ERROR.
            raise ProviderError('LLM_ADAPTER_ERROR', diagnostic=_diagnostic(exc)) from None
        log_execution(step='llm.provider', event_type='llm.provider_raw_response', phase='received',
            result={'provider': 'openai-compatible', 'model': self.model,
                    'response': response.model_dump(mode='json') if hasattr(response, 'model_dump') else str(response)})
        if response.status != 'completed':
            diagnostic = {
                'status': response.status,
                'provider_response_id': getattr(response, 'id', None),
                'error_code': getattr(getattr(response, 'error', None), 'code', None),
                'reason': getattr(getattr(response, 'incomplete_details', None), 'reason', None),
            }
            code = 'LLM_RESPONSE_FAILED' if response.status == 'failed' else 'LLM_INCOMPLETE_RESPONSE'
            raise ProviderError(code, diagnostic={k: v for k, v in diagnostic.items() if v is not None})
        output = [item.model_dump(mode='json', exclude_none=True) for item in response.output]
        usage_object = getattr(response, 'usage', None)
        usage_payload = (usage_object.model_dump(mode='json') if hasattr(usage_object, 'model_dump') else
                         {key: getattr(usage_object, key, None)
                          for key in ('input_tokens', 'output_tokens', 'total_tokens')}
                         if usage_object is not None else None)
        log_execution(step='llm.provider', event_type='llm.provider_response', phase='received',
            result={'model': self.model, 'status': response.status,
                    'provider_response_id': getattr(response, 'id', None),
                    'raw_output_items': output,
                    'usage': usage_payload})
        if len(json.dumps(output).encode()) > request.max_output_bytes:
            raise ProviderError('MAX_OUTPUT_BYTES')
        usage = response.usage
        tokens = {key: getattr(usage, key, 0) for key in ('input_tokens', 'output_tokens', 'total_tokens')} if usage else {}
        calls, texts = [], []
        try:
            for item in output:
                if item['type'] == 'function_call':
                    calls.append(ToolCall(id=item['call_id'], name=item['name'],
                                          arguments=json.loads(item['arguments'])))
                elif item['type'] == 'message':
                    for content in item.get('content', []):
                        if content['type'] == 'refusal':
                            raise ProviderError('LLM_REFUSAL')
                        if content['type'] == 'output_text':
                            texts.append(content['text'])
            if calls:
                return LLMResponse(kind='tools', tool_calls=calls, provider_items=output, token_usage=tokens)
            return LLMResponse(kind='final', output=json.loads(''.join(texts)), token_usage=tokens)
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError('INVALID_LLM_RESPONSE', diagnostic={
                'issue': str(exc), 'output': output, 'token_usage': tokens}) from None


def _diagnostic(exc):
    """Provider error evidence; central logging redacts credentials if present."""
    result = {'exception_type': type(exc).__name__}
    result['message'] = str(exc)
    if isinstance(getattr(exc, 'body', None), dict):
        result['body'] = exc.body
    status = getattr(exc, 'status_code', None)
    if isinstance(status, int):
        result['status_code'] = status
    request_id = getattr(exc, 'request_id', None)
    if isinstance(request_id, str) and request_id:
        result['request_id'] = request_id[:200]
    return result
