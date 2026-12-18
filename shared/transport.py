"""Canonical local transport vocabulary shared by request and routing contracts."""
from enum import StrEnum
import unicodedata


class TransportMode(StrEnum):
    WALKING = "walking"
    BICYCLE = "bicycle"
    MOTORBIKE = "motorbike"
    CAR = "car"
    PUBLIC_TRANSPORT = "public_transport"


_ALIASES = {
    TransportMode.WALKING: "walking|walk|on foot|đi bộ|bộ hành",
    TransportMode.BICYCLE: "bicycle|bike|cycling|cycle|xe đạp|đạp xe|đi xe đạp",
    TransportMode.MOTORBIKE: "motorbike|motorcycle|motor scooter|scooter|xe máy|xe mô tô|mô tô|xe gắn máy|đi xe máy",
    TransportMode.CAR: "car|automobile|driving|private car|taxi|ô tô|xe ô tô|xe hơi|đi ô tô|đi xe hơi|xe con",
    TransportMode.PUBLIC_TRANSPORT: "public transport|public transportation|public transit|transit|bus|metro|subway|tram|commuter rail|phương tiện công cộng|giao thông công cộng|xe buýt|xe bus|buýt|tàu điện|tàu điện ngầm|đi xe buýt",
}


def _key(value: str) -> str:
    text = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(text.replace("_", " ").replace("-", " ").split())


_MODES = {_key(alias): mode for mode, aliases in _ALIASES.items() for alias in aliases.split("|")}


def transport_mode(value: str) -> TransportMode | None:
    key = _key(value)
    for prefix in ("di bang ", "di chuyen bang "):
        if key.startswith(prefix):
            return _MODES.get(key.removeprefix(prefix))
    return _MODES.get(key)


def selected_transport(values: list[str] | None) -> TransportMode | None:
    modes = {transport_mode(value) for value in values or ()}
    return next(iter(modes)) if len(modes) == 1 else None
