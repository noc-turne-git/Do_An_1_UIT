"""Free public forecast and basic search. No paid endpoint or provider fallback."""
import asyncio
import logging
import math
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from time import monotonic
from urllib.parse import urlparse

import httpx
from ai.agents.destination.catalog import AREA_CITIES, AREA_COORDINATES, area_key
from ai.schemas.place_contracts import PlaceDetailsArgs, PlaceDetailField
from ai.schemas.travel_information import TravelInformationArgs, TravelInformationResult
from ai.tools.places.get_place_details import PlaceDetailsTool

logger = logging.getLogger(__name__)

TOOL_NAME = 'get_travel_information'
FORECAST = 'https://api.open-meteo.com/v1/forecast'
GEOCODE = 'https://geocoding-api.open-meteo.com/v1/search'
SEARCH = 'https://api.tavily.com/search'
GEONAMES = 'https://www.geonames.org/'


@contextmanager
def log_duration(step):
    # Logged on failure and cancellation too, so a timeout shows which request was slow.
    started, outcome = monotonic(), 'failed'
    try:
        yield
        outcome = 'completed'
    finally:
        logger.info('travel_information.%s outcome=%s duration_ms=%d', step, outcome, (monotonic() - started) * 1000)


def failure(code, message, status='FAILED'):
    return TravelInformationResult(status=status, error_code=code, message=message)


class TravelInformationTool:
    def __init__(self, context, settings, reader=None, resolver=None, *, transport=None):
        self.context, self.settings, self.transport = context, settings, transport
        self.places = PlaceDetailsTool(context, reader, resolver) if reader and resolver else None
        self.result = None
        self.completed = []

    async def execute(self, args: TravelInformationArgs):
        try:
            async with asyncio.timeout(self.settings.travel_information_timeout_seconds):
                async with httpx.AsyncClient(timeout=self.settings.travel_information_timeout_seconds,
                                             transport=self.transport) as client:
                    result = await (self._weather(client, args) if args.kind == 'weather'
                                    else self._search(client, args))
        except (TimeoutError, httpx.TimeoutException):
            result = failure('TRAVEL_INFORMATION_TIMEOUT', 'Nguồn thông tin phản hồi quá chậm. Bạn vui lòng thử lại.')
        except httpx.HTTPStatusError as exc:
            quota = exc.response.status_code in {402, 429, 432, 433}
            result = failure('QUOTA_EXCEEDED' if quota else 'PROVIDER_UNAVAILABLE',
                'Nguồn thông tin đã hết hạn mức hoặc đang giới hạn truy cập.' if quota
                else 'Chưa truy cập được nguồn thông tin. Bạn vui lòng thử lại.')
        except httpx.RequestError:
            result = failure('PROVIDER_UNAVAILABLE', 'Chưa kết nối được nguồn thông tin. Bạn vui lòng thử lại.')
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            result = failure('INVALID_PROVIDER_DATA', 'Nguồn thông tin chưa trả về dữ liệu hợp lệ.')
        if result.status == 'COMPLETED':
            result = TravelInformationResult(**{**result.model_dump(), 'response_mode': args.response_mode})
            self.completed.append(result)
        self.result = (TravelInformationResult(status='COMPLETED',
            facts={'results': [item.facts for item in self.completed],
                   'sources': [source for item in self.completed for source in item.facts['sources']]},
            warnings=[warning for item in self.completed for warning in item.warnings])
            if result.status == 'COMPLETED' and len(self.completed) > 1 else result)
        return result

    async def _search(self, client, args):
        key = self.settings.tavily_api_key
        if key is None or not key.get_secret_value().strip():
            return failure('TAVILY_NOT_CONFIGURED', 'Dịch vụ tìm kiếm thông tin chưa được cấu hình.')
        response = await client.post(SEARCH, headers={'Authorization': f'Bearer {key.get_secret_value()}'},
            json={'query': args.query, 'search_depth': 'basic', 'auto_parameters': False,
                  'max_results': 5, 'include_answer': False, 'include_raw_content': False})
        response.raise_for_status()
        rows = response.json().get('results', [])
        sources = []
        for row in rows:
            url, content = row.get('url'), row.get('content')
            if not isinstance(url, str) or urlparse(url).scheme not in {'https', 'http'} or not urlparse(url).netloc:
                continue
            if not isinstance(content, str) or not content.strip():
                continue
            sources.append({'title': row.get('title'), 'url': url, 'excerpt': content,
                            'published_date': row.get('published_date')})
        if not sources:
            return failure('NO_DATA', 'Chưa tìm được dữ liệu có nguồn cho yêu cầu này.')
        return TravelInformationResult(status='COMPLETED', facts={'query': args.query, 'sources': sources,
            'retrieved_at': datetime.now(timezone.utc).isoformat()},
            warnings=['Kết quả tìm kiếm là trích đoạn; chỉ khẳng định điều được nguồn hỗ trợ.'])

    async def _weather(self, client, args):
        today = self.context.current_date
        if args.start_date < today or args.end_date > today + timedelta(days=15):
            return failure('FORECAST_RANGE_UNAVAILABLE',
                'Chỉ có thể lấy dự báo từ hôm nay đến 15 ngày tới; chưa có dự báo cho đầy đủ khoảng bạn hỏi.')
        sources = []
        if args.place is not None:
            if self.places is None:
                return failure('LOCATION_UNAVAILABLE', 'Chưa truy cập được danh mục địa điểm.')
            raw = await self.places.execute(PlaceDetailsArgs(**args.place.model_dump(), fields=[PlaceDetailField.COORDINATES]))
            if raw.validation_error is not None:
                detail = raw.validation_error
                return TravelInformationResult(status='FAILED', error_code=raw.error_code,
                    validation_error=detail.model_dump(mode='json') if hasattr(detail, 'model_dump') else detail,
                    message='Tham chiếu địa điểm chưa hợp lệ.')
            if raw.status != 'FOUND':
                return failure('LOCATION_UNRESOLVED', 'Bạn cho mình tên địa điểm và khu vực cụ thể nhé.', 'NEEDS_INPUT')
            location = raw.place
            name, lat, lon = location.name, location.latitude, location.longitude
            if lat is None or lon is None:
                return failure('MISSING_COORDINATES', 'Địa điểm chưa có tọa độ đã xác minh.')
        elif (key := area_key(args.city)) in AREA_COORDINATES and args.country_code in {None, 'VN'}:
            name = AREA_CITIES[key]
            geoname_id, lat, lon = AREA_COORDINATES[key]
            sources.append({'title': 'GeoNames', 'url': f'{GEONAMES}{geoname_id}'})
        else:
            name = AREA_CITIES.get(key, args.city)
            params = {'name': name, 'count': 100, 'language': 'vi', 'format': 'json'}
            country = args.country_code
            if country:
                params['countryCode'] = country
            with log_duration('geocoding'):
                response = await client.get(GEOCODE, params=params)
                response.raise_for_status()
            rows = response.json().get('results', [])
            # Only exact normalized names qualify; never choose the first fuzzy match.
            rows = [row for row in rows if area_key(row['name']) == area_key(name)
                    and (country is None or row.get('country_code') == country)]
            if len(rows) != 1:
                return failure('LOCATION_UNRESOLVED', 'Bạn cho mình tên thành phố kèm quốc gia/khu vực cụ thể nhé.', 'NEEDS_INPUT')
            row = rows[0]
            name, lat, lon = row['name'], row['latitude'], row['longitude']
            sources.append({'title': 'Open-Meteo Geocoding', 'url': str(response.url)})
        variables = ['weather_code', 'temperature_2m_max', 'temperature_2m_min', 'precipitation_probability_max']
        if any(type(value) not in {int, float} or not math.isfinite(value) for value in (lat, lon)) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return failure('INVALID_PROVIDER_DATA', 'Nguồn địa điểm chưa trả về tọa độ hợp lệ.')
        with log_duration('forecast'):
            response = await client.get(FORECAST, params={'latitude': lat, 'longitude': lon,
                'start_date': args.start_date.isoformat(), 'end_date': args.end_date.isoformat(),
                'daily': ','.join(variables), 'timezone': 'auto'})
            response.raise_for_status()
        data = response.json()
        daily = data.get('daily', {})
        dates = daily.get('time', [])
        expected = [(args.start_date + timedelta(days=i)).isoformat()
                    for i in range((args.end_date - args.start_date).days + 1)]
        if dates != expected or any(len(daily.get(key, [])) != len(dates) for key in variables):
            return failure('NO_DATA', 'Nguồn chưa có đủ dữ liệu cho khoảng ngày được yêu cầu.')
        days = [dict(date=day, **{key: daily[key][i] for key in variables}) for i, day in enumerate(dates)]
        if any(value is not None and (type(value) not in {int, float} or not math.isfinite(value))
               for day in days for key, value in day.items() if key != 'date'):
            return failure('INVALID_PROVIDER_DATA', 'Nguồn chưa trả về số liệu thời tiết hợp lệ.')
        if not any(day[key] is not None for day in days for key in variables):
            return failure('NO_DATA', 'Nguồn chưa có dữ liệu dự báo cho khoảng ngày này.')
        sources.append({'title': 'Weather data by Open-Meteo', 'url': str(response.url)})
        return TravelInformationResult(status='COMPLETED', facts={'location': name, 'latitude': lat,
            'longitude': lon, 'timezone': data.get('timezone'), 'daily': days,
            'units': data.get('daily_units', {}), 'sources': sources,
            'retrieved_at': datetime.now(timezone.utc).isoformat()},
            warnings=['Dự báo có thể thay đổi; null là dữ liệu còn thiếu. Mã weather_code theo WMO.'])
