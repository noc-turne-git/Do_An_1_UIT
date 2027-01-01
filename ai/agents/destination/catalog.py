"""Canonical names for supported Vietnamese place-catalog area IDs."""
import re

from ai.planning.place_references import place_key
from shared.contracts import Region


AREA_CITIES = {
    "can_tho": "Cần Thơ",
    "da_lat": "Đà Lạt",
    "da_nang": "Đà Nẵng",
    "ha_long": "Hạ Long",
    "ha_noi": "Hà Nội",
    "ho_chi_minh": "Hồ Chí Minh",
    "hoi_an": "Hội An",
    "hue": "Huế",
    "nha_trang": "Nha Trang",
    "ninh_binh": "Ninh Bình",
    "phan_thiet": "Phan Thiết",
    "phu_quoc": "Phú Quốc",
    "sa_pa": "Sa Pa",
    "vung_tau": "Vũng Tàu",
}
# City centers copied from GeoNames (geonameid, latitude, longitude), CC BY 4.0, checked on 2026-12-31.
# Geocoding by name is ambiguous for these cities. GeoNames lists the city of Ninh Bình as "Hoa Lư".
AREA_COORDINATES = {
    "can_tho": (1586203, 10.03711, 105.78825),
    "da_lat": (1584071, 11.94646, 108.44193),
    "da_nang": (1583992, 16.06778, 108.22083),
    "ha_long": (1580410, 20.95045, 107.07336),
    "ha_noi": (1581130, 21.0245, 105.84117),
    "ho_chi_minh": (1566083, 10.82302, 106.62965),
    "hoi_an": (1580541, 15.87944, 108.335),
    "hue": (1580240, 16.4619, 107.59546),
    "nha_trang": (1572151, 12.24507, 109.19432),
    "ninh_binh": (1571968, 20.25809, 105.97965),
    "phan_thiet": (1571058, 10.92889, 108.10208),
    "phu_quoc": (8531735, 10.22409, 103.97156),
    "sa_pa": (1568043, 22.34023, 103.84415),
    "vung_tau": (1562414, 10.34599, 107.08426),
}
ALIASES = {
    "dalat": "da_lat",
    "danang": "da_nang",
    "halong": "ha_long",
    "hanoi": "ha_noi",
    "hoian": "hoi_an",
    "hcm": "ho_chi_minh",
    "hcmc": "ho_chi_minh",
    "ho_chi_minh_city": "ho_chi_minh",
    "saigon": "ho_chi_minh",
    "sai_gon": "ho_chi_minh",
    "sapa": "sa_pa",
    "tp_hcm": "ho_chi_minh",
}
PROVINCES = {
    "can_tho": {"can_tho"},
    "da_lat": {"lam_dong"},
    "da_nang": {"da_nang"},
    "ha_long": {"quang_ninh"},
    "ha_noi": {"ha_noi"},
    "ho_chi_minh": {"ho_chi_minh"},
    "hoi_an": {"quang_nam", "da_nang"},
    "hue": {"thua_thien_hue", "hue"},
    "nha_trang": {"khanh_hoa"},
    "ninh_binh": {"ninh_binh"},
    "phan_thiet": {"binh_thuan", "lam_dong"},
    "phu_quoc": {"kien_giang", "an_giang"},
    "sa_pa": {"lao_cai"},
    "vung_tau": {"ba_ria_vung_tau", "ho_chi_minh"},
}


def area_key(value):
    # Some providers spell Đ/đ with the look-alike Ð/ð (eth); place_key only folds the former.
    key = re.sub(r"[^a-z0-9]+", "_", place_key(value).replace("ð", "d")).strip("_")
    bare = re.sub(r"^(?:thanh_pho|tp|tinh)_", "", key)
    return ALIASES.get(key, ALIASES.get(bare, bare))


def catalog_region(area_id):
    return Region(city=AREA_CITIES[area_id], country="Việt Nam")


def vietnam(value):
    return area_key(value) in {"viet_nam", "vietnam", "vn"}
