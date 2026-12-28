"""Bounded Tavily basic retrieval. Cached sources are never treated as verified events."""
import asyncio
from collections import OrderedDict
from datetime import datetime, timezone
from hashlib import sha256
from time import monotonic
from urllib.parse import urlsplit

import httpx
from ai.logging import trace_span, log_execution
from ai.schemas.destination_showcase import EventSource
from ai.tools.travel_information import SEARCH

_cache = OrderedDict()
CACHE_SECONDS = 6 * 60 * 60


def web_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        url = urlsplit(value)
        if url.scheme in {'http', 'https'} and url.hostname and not url.username and not url.password:
            return value
    except ValueError:
        pass
    return None


async def event_sources(settings, area_id, city, start, end, *, timing_note=None, transport=None):
    if not settings.tavily_api_key:
        return [], ['Chưa có nguồn tìm kiếm sự kiện.']
    key = (area_id, str(start), str(end), timing_note)
    cached = _cache.get(key)
    if cached and monotonic() - cached[0] < CACHE_SECONDS:
        _cache.move_to_end(key)
        return list(cached[1]), []
    query = (f'Lịch lễ hội sự kiện tại {city} từ {start} đến {end}. '
             f'{timing_note or ""} Ngày tổ chức địa điểm chương trình chính thức du lịch.')
    try:
        with trace_span('destination.events'):
            log_execution(step='destination.events', event_type='destination.source', phase='requested',
                          input={'area_id': area_id, 'query': query})
            timeout = settings.travel_information_timeout_seconds
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
                    response = await client.post(SEARCH,
                        headers={'Authorization': f'Bearer {settings.tavily_api_key.get_secret_value()}'},
                        json={'query': query, 'search_depth': 'basic', 'auto_parameters': False,
                              'max_results': 5, 'include_answer': False, 'include_raw_content': False,
                              'include_images': True, 'include_image_descriptions': True})
                    response.raise_for_status()
                    raw = response.json()
                    log_execution(step='destination.events', event_type='destination.source', phase='received',
                                  result={'area_id': area_id, 'provider_response': raw})
                    rows = raw.get('results', [])
            sources = []
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, dict) or not web_url(row.get('url')) or not isinstance(row.get('content'), str):
                    continue
                images = []
                # Top-level images are query-wide and cannot establish a source association.
                for item in row.get('images', []) if isinstance(row.get('images'), list) else []:
                    item = {'url': item} if isinstance(item, str) else item
                    if isinstance(item, dict) and web_url(item.get('url')):
                        images.append({'url': item['url'], 'description': str(item.get('description') or '')[:300]})
                sources.append(EventSource(source_id=area_id + '-' + sha256(row['url'].encode()).hexdigest()[:16],
                    area_id=area_id, title=str(row.get('title') or city)[:500], url=row['url'],
                    excerpt=row['content'][:6000], published_date=row.get('published_date'),
                    retrieved_at=datetime.now(timezone.utc), images=images[:5]))
            # Identical search hits are provider data, not LLM output.
            sources = list({s.source_id: s for s in sources}.values())[:5]
            if sources:
                _cache[key] = (monotonic(), tuple(sources))
                while len(_cache) > 128:
                    _cache.popitem(last=False)
            return sources, [] if sources else [f'{city}: chưa tìm được nguồn sự kiện phù hợp.']
    except (TimeoutError, httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        log_execution(step='destination.events', event_type='destination.source', phase='failed',
                      result={'area_id': area_id}, error=type(exc).__name__)
        return [], [f'{city}: chưa truy cập được thông tin sự kiện, bạn có thể xem các địa điểm bên dưới.']
