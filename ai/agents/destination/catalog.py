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
