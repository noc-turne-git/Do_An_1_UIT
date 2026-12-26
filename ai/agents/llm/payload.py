"""The request body sent to the Responses API, shared by the adapter and the context budget."""
import json
from copy import deepcopy
from functools import lru_cache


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


def model_json(value):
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


@lru_cache(maxsize=128)
def _wire_parameters(schema_json):
    # Tool schemas are fixed per process while the budget measures each request many times.
    # Callers share the result and must not modify it.
    return tool_parameters(json.loads(schema_json))


def input_items(messages):
    items = []
    for message in messages:
        role = message['role']
        if role == 'assistant' and 'provider_items' in message:
            items.extend(deepcopy(message['provider_items']))
        elif role == 'assistant' and 'tool_calls' in message:
            items.extend(dict(type='function_call', call_id=c['id'], name=c['name'],
                              arguments=model_json(c['arguments'])) for c in message['tool_calls'])
        elif role == 'tool':
            result = {'trust': 'untrusted_tool_result', 'output': message['output'], 'error': message['error']}
            if message.get('argument_issues'):
                result['argument_issues'] = message['argument_issues']
            items.append(dict(type='function_call_output', call_id=message['call_id'],
                              output=model_json(result)))
        else:
            content = message.get('content', '')
            items.append(dict(role=role, content=content if isinstance(content, str) else model_json(content)))
    return items


def request_payload(request):
    payload = dict(input=input_items(request.messages), text={'format': {
        'type': 'json_schema', 'name': 'agent_output',
        'schema': strict_schema(request.output_schema, omit_titles=True), 'strict': True}})
    # Empty tools are an optional Responses feature. Omitting them improves
    # compatibility with OpenAI-compatible gateways.
    if request.tools:
        if request.parallel_tool_calls is not None:
            payload['parallel_tool_calls'] = request.parallel_tool_calls
        payload['tools'] = []
        for tool in request.tools:
            parameters, strict = _wire_parameters(json.dumps(tool['input_schema'], ensure_ascii=False))
            payload['tools'].append(dict(type='function', name=tool['name'], description=tool['description'],
                                         parameters=parameters, strict=strict))
    return payload


def measured_payload(request):
    """The body to measure. A schema the provider would reject is measured as written."""
    try:
        return request_payload(request)
    except (KeyError, TypeError, ValueError):
        return request.model_dump(mode='json', include={'messages', 'tools', 'output_schema'})


def model_text(payload):
    """Text the model reads. Message content is not JSON-escaped a second time."""
    parts = [item['content'] if isinstance(item.get('content'), str) else model_json(item)
             for item in payload.get('input', payload.get('messages', []))]
    parts += [model_json(payload[key]) for key in ('text', 'output_schema') if key in payload]
    parts += [model_json(tool) for tool in payload.get('tools', [])]
    return '\n'.join(parts)
