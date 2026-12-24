"""Offline scripted model at the real chat interface and tool runtime boundary."""
import asyncio
from datetime import date
import json

from ai.agents.llm import MockLLMAdapter
from ai.config import AISettings
from ai.interface import run_turn


def change(path, value, decision='SPECIFIED'):
    return dict(path=path, value_json=json.dumps(value, ensure_ascii=False), decision=decision)


def planning_call(*changes, action='itinerary_planning', call_id='p1', **kwargs):
    return dict(kind='tools', tool_calls=[dict(id=call_id, name='plan_trip',
        arguments=dict(action=action, changes=list(changes), **kwargs))])


def finish(kind='compose_results'):
    return dict(kind='final', output=dict(kind=kind, response_instruction='Tóm tắt kết quả và lưu ý bằng tiếng Việt.', reply='OK' if kind in {'conversation', 'information'} else None))


def chat(graph, text, *script, llm=None, composer=None, settings=None, **kwargs):
    return asyncio.run(run_turn(settings or AISettings(_env_file=None), graph=graph,
        current_date=date(2026, 11, 4), content=text, llm=llm or MockLLMAdapter(script),
        composer_llm=composer or MockLLMAdapter([dict(kind='final', output=dict(text='OK'))]),
        **kwargs))
