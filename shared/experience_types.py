"""Closed experience types that split broad visit taxonomies for variety.

A type describes what a traveller does at a place. It never decides eligibility,
price or opening hours. None means unknown and keeps the taxonomy behaviour.
"""
import re
from enum import Enum

from shared.taxonomy import Taxonomy, term_key


class ExperienceType(str, Enum):
    beach = "beach"
    bay_lagoon = "bay_lagoon"
    island = "island"
    boat_tour = "boat_tour"
    waterfall = "waterfall"
    stream = "stream"
    lake = "lake"
    cave = "cave"
    mountain = "mountain"
    viewpoint = "viewpoint"
    sand_dune = "sand_dune"
    nature_reserve = "nature_reserve"
    farm_garden = "farm_garden"
    urban_park = "urban_park"
    bridge = "bridge"
    square_landmark = "square_landmark"
    walking_street = "walking_street"
    village = "village"
    craft_village = "craft_village"
    pagoda_temple = "pagoda_temple"
    church = "church"
    assembly_hall = "assembly_hall"
    palace_tomb = "palace_tomb"
    old_house = "old_house"
    historic_site = "historic_site"
    museum = "museum"
    market = "market"
    shopping_center = "shopping_center"
    specialty_shop = "specialty_shop"
    theme_park = "theme_park"
    water_park = "water_park"
    hot_spring = "hot_spring"
    wildlife = "wildlife"
    cable_car = "cable_car"
    theatre_show = "theatre_show"
    sport_play = "sport_play"


E_ = ExperienceType
# A complete, named interest in one of these types lifts its variety limit.
TERMS = {
    E_.waterfall: ("thác", "thác nước", "waterfall", "waterfalls"),
    E_.bridge: ("cầu", "cây cầu", "bridge", "bridges"),
    E_.lake: ("hồ", "lake", "lakes"),
    E_.cave: ("hang động", "hang", "động", "cave", "caves"),
    E_.mountain: ("núi", "leo núi", "mountain", "mountains", "hiking", "trekking"),
    E_.viewpoint: ("ngắm cảnh", "viewpoint", "viewpoints"),
    E_.church: ("nhà thờ", "church", "churches"),
    E_.palace_tomb: ("lăng tẩm", "cung điện", "royal tombs", "palaces"),
    E_.old_house: ("nhà cổ", "old houses"),
    E_.craft_village: ("làng nghề", "craft village", "craft villages"),
    E_.village: ("bản làng", "làng quê", "village", "villages"),
    E_.farm_garden: ("vườn hoa", "nông trại", "farm", "garden", "gardens"),
    E_.urban_park: ("công viên", "park", "parks"),
    E_.walking_street: ("phố đi bộ", "walking street"),
    E_.hot_spring: ("suối khoáng nóng", "tắm khoáng", "hot spring", "hot springs"),
    E_.wildlife: ("sở thú", "động vật", "zoo", "wildlife"),
    E_.nature_reserve: ("vườn quốc gia", "national park"),
    E_.sand_dune: ("đồi cát", "sand dunes"),
}
_NAMED = {term_key(term): kind for kind, terms in TERMS.items() for term in terms}
# Taxonomies narrow enough that asking for them means asking for these types.
# Broad ones such as nature or photo spots still benefit from variety.
_FOCUSED = {
    Taxonomy.beach: (E_.beach,),
    Taxonomy.temple_religious: (E_.pagoda_temple, E_.church, E_.assembly_hall),
    Taxonomy.museum: (E_.museum,),
    Taxonomy.shopping_market: (E_.market, E_.shopping_center, E_.specialty_shop),
    Taxonomy.theme_park_entertainment: (E_.theme_park, E_.water_park),
    Taxonomy.island_boat_tour: (E_.island, E_.boat_tour),
}


def requested_types(tags, *texts) -> set[str]:
    """Types an interest targets by its structured tags or by naming the type exactly."""
    found = {kind.value for tag in tags for kind in _FOCUSED.get(tag, ())}
    found.update(_NAMED[key].value for text in texts if (key := term_key(text or "")) in _NAMED)
    return found


# Ordered name rules over accent-free words. The first match wins, so specific
# wording precedes generic words such as "park" or "hill".
NAME_RULES = tuple((re.compile(pattern), kind) for pattern, kind in (
    (r"^(bao tang|vien hai duong|nha trung bay)|museum", E_.museum),
    (r"cong vien nuoc|water park", E_.water_park),
    (r"suoi khoang|i resort|than tai", E_.hot_spring),
    (r"^cap treo", E_.cable_car),
    (r"^(nha hat|roi nuoc)|^kiss of the sea", E_.theatre_show),
    (r"^cho noi|^tour thuyen|^du thuyen|^rung dua", E_.boat_tour),
    (r"^cho |^cho$", E_.market),
    (r"plaza|mall|lotte mart|saigon centre|center$|^go |winmart|sense city", E_.shopping_center),
    (r"^(pho di bo|pho sach|duong sach|pho tay|pho ta hien|pho co|pho ca phe)", E_.walking_street),
    (r"^chua cau$|^cau ngoi", E_.bridge),
    (r"^cau (?!dat)", E_.bridge),
    (r"^(nha tho toc|nha co|nha di san)", E_.old_house),
    (r"^nha tho|^dai duc me|^tu vien|^tuong chua", E_.church),
    (r"^hoi quan", E_.assembly_hall),
    (r"^(chua|den|dinh thay|dinh ba|dinh cau|dinh van|thien vien|tinh xa|ni vien|phu tay|dien hon chen|"
     r"linh son|niet ban|thich ca|thanh duong|viet nam quoc tu|dinh (cam|duc|binh|thang|an))\b", E_.pagoda_temple),
    (r"^(lang (chu tich|gia long|khai dinh|dong khanh|minh mang|tu duc))|^(hoang thanh|dien thai|the mieu|"
     r"hien lam|ngo mon|cung an dinh|dinh bao dai|dinh i|dinh doc lap|bach dinh)\b", E_.palace_tomb),
    (r"^(lang (nghe|da|lua|gom|moc|det|theu|huong|duc|nghe)|lo hu tieu)\b", E_.craft_village),
    (r"^(lang hoa|lang rau|vuon (?!quoc gia|co|bach)|doi che|dong lua)|farm|garden", E_.farm_garden),
    (r"^(lang (co|chai)|ban )", E_.village),
    (r"^(vuon quoc gia|vuon co|khu du tru|rung)", E_.nature_reserve),
    (r"^(thac|khu du lich thac)\b", E_.waterfall),
    (r"^(hang|dong) (?!mua)", E_.cave),
    (r"^(suoi|rach)\b", E_.stream),
    (r"^(vinh|dam) (?!sen)", E_.bay_lagoon),
    (r"^ho (?!con rua|may|tram|boi)", E_.lake),
    (r"^(bau trang|doi cat)", E_.sand_dune),
    (r"^(nui|dinh ban co|dinh fansipan|deo)\b|^ngu hanh son|^doi (da phu|con heo|tinh truong|vong canh)",
     E_.mountain),
    (r"^(bai da|bai|bien|ganh)\b|^hon rom", E_.beach),
    (r"^(dao|hon|cu lao|con)\b", E_.island),
    (r"^(hai dang|mui|cong troi|sunset)|sky ?view|skydeck", E_.viewpoint),
    (r"^quang truong", E_.square_landmark),
    (r"^cong vien", E_.urban_park),
    (r"^(thanh |nha tu|dia dao|khu di tich|di tich|cot co|van mieu|co do|thap (cham|ba)|tran dia)", E_.historic_site),
))
# Taxonomies whose rows need no name evidence.
DEFAULTS = {Taxonomy.beach: E_.beach, Taxonomy.museum: E_.museum}


def classify(name, primary_taxonomy):
    """Return (type, basis, matched rule). Unknown stays None instead of a guess."""
    key = term_key(name)
    for pattern, kind in NAME_RULES:
        if pattern.search(key):
            return kind, "catalog_name_rule", pattern.pattern
    if primary_taxonomy in DEFAULTS:
        return DEFAULTS[primary_taxonomy], "taxonomy_default", None
    return None, "unknown", None
