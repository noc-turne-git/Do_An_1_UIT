"""Vietnamese display of sourced forecast fields; no user-text classification."""
from datetime import date
import re

# Provider's WMO display codes: https://open-meteo.com/en/docs#weathervariables
CONDITIONS = {
    0: 'Trời quang', 1: 'Ít mây', 2: 'Có mây rải rác', 3: 'Nhiều mây',
    45: 'Sương mù', 48: 'Sương mù đóng băng',
    51: 'Mưa phùn nhẹ', 53: 'Mưa phùn vừa', 55: 'Mưa phùn dày',
    56: 'Mưa phùn đóng băng nhẹ', 57: 'Mưa phùn đóng băng dày',
    61: 'Mưa nhẹ', 63: 'Mưa vừa', 65: 'Mưa to',
    66: 'Mưa đóng băng nhẹ', 67: 'Mưa đóng băng to',
    71: 'Tuyết rơi nhẹ', 73: 'Tuyết rơi vừa', 75: 'Tuyết rơi dày', 77: 'Tuyết hạt',
    80: 'Mưa rào nhẹ', 81: 'Mưa rào vừa', 82: 'Mưa rào rất to',
    85: 'Mưa tuyết nhẹ', 86: 'Mưa tuyết to', 95: 'Dông',
    96: 'Dông kèm mưa đá nhẹ', 97: 'Dông mạnh', 99: 'Dông kèm mưa đá lớn',
}


def _text(value):
    return re.sub(r'([\\`*_{}\[\]<>#+!|~()-])', r'\\\1', ' '.join(str(value).splitlines()))


def render_weather(result):
    facts = result.facts
    day = facts['daily'][0]
    units = facts.get('units', {})

    def number(key):
        value = day.get(key)
        if value is None:
            return 'Chưa có dữ liệu'
        unit = units.get(key)
        text = str(value).replace('.', ',')
        return text + (_text(unit) if unit else ' (chưa có đơn vị)')

    code = day.get('weather_code')
    condition = CONDITIONS.get(code, 'Chưa có mô tả thời tiết')
    when = date.fromisoformat(day['date']).strftime('%d/%m/%Y')
    sources = []
    for item in facts['sources']:
        if item['title'] != 'Weather data by Open-Meteo':
            continue
        url = item['url'].replace('(', '%28').replace(')', '%29')
        sources.append(f'[Open-Meteo](<{url}>)')
    timezone = _text(facts.get('timezone') or 'chưa có múi giờ')
    return (
        f"**Dự báo {_text(facts['location'])} · {when}**\n\n"
        f"{condition}\n\n"
        f"- **Thấp nhất:** {number('temperature_2m_min')}\n"
        f"- **Cao nhất:** {number('temperature_2m_max')}\n"
        f"- **Xác suất mưa cao nhất trong ngày:** {number('precipitation_probability_max')}\n\n"
        f"Dự báo theo ngày, có thể thay đổi; chưa có giờ mưa cụ thể.\n\n"
        f"Nguồn: {' · '.join(sources)} · Múi giờ: {timezone}."
    )
