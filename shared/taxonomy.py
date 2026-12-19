"""Travelio catalog taxonomy and compatibility with older workflow artifacts."""
import re
import unicodedata
from enum import Enum


class Taxonomy(str, Enum):
    local_food = "local_food"
    restaurant = "restaurant"
    beach = "beach"
    nature_scenery = "nature_scenery"
    island_boat_tour = "island_boat_tour"
    culture_history = "culture_history"
    temple_religious = "temple_religious"
    museum = "museum"
    shopping_market = "shopping_market"
    theme_park_entertainment = "theme_park_entertainment"
    photo_spot = "photo_spot"
    hotel = "hotel"


# Vietnamese label, English label, additional synonyms.
TERMS = {
    Taxonomy.local_food: ("Ẩm thực địa phương", "Local food", ("đặc sản", "món địa phương", "street food", "đồ ăn đường phố")),
    Taxonomy.restaurant: ("Nhà hàng", "Restaurant", ("quán ăn", "dining", "restaurants")),
    Taxonomy.beach: ("Bãi biển", "Beach", ("biển", "tắm biển", "seaside", "beaches")),
    Taxonomy.nature_scenery: ("Thiên nhiên và phong cảnh", "Nature and scenery", ("thiên nhiên", "phong cảnh", "nature", "scenery")),
    Taxonomy.island_boat_tour: ("Đảo và tour thuyền", "Island and boat tour", ("đảo", "đi thuyền", "tour đảo", "island", "boat tour")),
    Taxonomy.culture_history: ("Văn hóa và lịch sử", "Culture and history", ("di tích", "di sản", "lịch sử", "history", "heritage")),
    Taxonomy.temple_religious: ("Đền chùa và tâm linh", "Temples and religious sites", ("chùa", "đền", "tâm linh", "temple", "pagoda")),
    Taxonomy.museum: ("Bảo tàng", "Museum", ("viện bảo tàng", "museums")),
    Taxonomy.shopping_market: ("Mua sắm và chợ", "Shopping and markets", ("mua sắm", "chợ", "shopping", "market")),
    Taxonomy.theme_park_entertainment: ("Công viên giải trí", "Theme park and entertainment", ("khu vui chơi", "theme park", "amusement park")),
    Taxonomy.photo_spot: ("Điểm chụp ảnh", "Photo spot", ("chụp ảnh", "check in", "photography")),
    Taxonomy.hotel: ("Khách sạn", "Hotel", ("lưu trú", "accommodation", "hotels")),
}

CANONICAL_IDS = frozenset(tag.value for tag in Taxonomy)


class ServiceTag(str, Enum):
    """Only expose services with a retrieval path and a planning predicate."""
    cafe = "cafe"


SERVICE_TYPES = {ServiceTag.cafe: ("cafe", "coffee_shop")}


def place_services(place):
    return tuple(tag for tag, types in SERVICE_TYPES.items() if set(types).intersection(place.types))
DINING = frozenset({Taxonomy.local_food, Taxonomy.restaurant})

# Historical recommendation groups. These remain provider/service labels.
LEGACY_GROUPS = ("seafood_dining", "street_food", "cafe", "scenic_cafe", "wellness_spa",
                 "nightlife", "adventure_sport")
LEGACY_PLACE_TAGS = {
    "seafood_dining": Taxonomy.restaurant,
    "street_food": Taxonomy.local_food,
    "lodging": Taxonomy.hotel,
}
LEGACY_DINING = DINING | {"seafood_dining", "street_food"}
PLANNING_TAXONOMIES = frozenset(Taxonomy) | set(LEGACY_GROUPS) | LEGACY_PLACE_TAGS.keys()


def term_key(value: str) -> str:
    normalized = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    ascii_words = "".join(c for c in normalized if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", ascii_words))


_INTERESTS = {term_key(alias): (tag,) for tag, (vi, en, aliases) in TERMS.items()
              for alias in (tag.value, vi, en, *aliases)}
_INTERESTS.update({
    term_key(alias): tags
    for aliases, tags in (
        (("food", "ăn uống", "ẩm thực", "cuisine"), (Taxonomy.local_food, Taxonomy.restaurant)),
        (("văn hóa", "culture"), (Taxonomy.culture_history, Taxonomy.temple_religious, Taxonomy.museum)),
        (("relaxation", "thư giãn", "nghỉ dưỡng", "nhẹ nhàng"), (Taxonomy.nature_scenery, Taxonomy.beach)),
        (("giải trí", "entertainment"), (Taxonomy.theme_park_entertainment, Taxonomy.shopping_market)),
    ) for alias in aliases
})
_INTERESTS.update({term_key(name): (tag,) for name, tag in LEGACY_PLACE_TAGS.items()})


def interest_taxonomies(value: str) -> tuple[Taxonomy, ...]:
    """Recognize a complete interest. A broad interest uses OR across its tags."""
    return _INTERESTS.get(term_key(value), ())


def place_taxonomies(primary: str | None, tags) -> tuple[Taxonomy, ...]:
    """Project canonical IDs from canonical tags or historical provider types."""
    canonical = []
    for value in (primary, *tags):
        if value in CANONICAL_IDS:
            canonical.append(Taxonomy(value))
        elif value in LEGACY_PLACE_TAGS:
            canonical.append(LEGACY_PLACE_TAGS[value])
    return tuple(dict.fromkeys(canonical))


def planning_interest(preference, overrides):
    """Resolve an interest, including exact legacy mappings from PlanningInput."""
    canonical = [*getattr(preference, "taxonomy_ids", ()), *getattr(preference, "service_tags", ())]
    if preference.value in overrides:
        tags = overrides[preference.value]
        if not set(tags) <= PLANNING_TAXONOMIES:
            raise ValueError(f"Invalid taxonomy mapping for {preference.value}")
        return canonical or tuple(LEGACY_PLACE_TAGS.get(tag, tag) for tag in tags)
    return canonical or interest_taxonomies(preference.value)


def planning_place_tags(place):
    legacy = tuple(tag for tag in place.types if tag in LEGACY_GROUPS) if not place.primary_taxonomy else ()
    legacy = tuple(dict.fromkeys((*legacy, *place_services(place))))
    if place.taxonomy_tags or place.primary_taxonomy:
        return (*place_taxonomies(place.primary_taxonomy, place.taxonomy_tags), *legacy)
    return (*place_taxonomies(None, place.types), *legacy)


def matches_interest(place_tags, interest_tags) -> bool:
    return bool(set(place_tags).intersection(interest_tags))


def prompt_terms() -> str:
    return ", ".join(f"{tag.value} ({vi} / {en})" for tag, (vi, en, _) in TERMS.items())
