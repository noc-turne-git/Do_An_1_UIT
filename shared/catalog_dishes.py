"""Literal dish labels found in catalog names or descriptions, never user intent."""
import re
import unicodedata

# Preserve Vietnamese accents: "phố" must never match "phở".
LABELS = {
    'bánh cống': 'banh_cong', 'bánh xèo': 'banh_xeo', 'bún mắm': 'bun_mam',
    'bún nước lèo': 'bun_nuoc_leo', 'cháo cá lóc': 'fish_porridge',
    'hủ tiếu mực': 'squid_hu_tieu', 'hủ tiếu chay': 'vegetarian_hu_tieu',
    'hủ tiếu nam vang': 'nam_vang_noodle', 'hủ tiếu': 'hu_tieu',
    'lẩu mắm': 'fermented_fish_hotpot', 'nem nướng': 'grilled_pork_roll',
    'cá tai tượng chiên xù': 'fried_elephant_ear_fish', 'cá nướng trui': 'grilled_fish',
    'bánh căn': 'banh_can', 'bánh mì xíu mại': 'banh_mi_xiu_mai', 'bánh mì': 'banh_mi',
    'bánh tráng nướng': 'grilled_rice_paper', 'bánh ướt lòng gà': 'banh_uot',
    'cơm niêu': 'claypot_rice', 'buffet bbq': 'barbecue', 'bbq': 'barbecue',
    'lẩu bò': 'beef_hotpot', 'lẩu cá tầm': 'sturgeon_hotpot', 'lẩu dê': 'goat_hotpot',
    'lẩu gà': 'chicken_hotpot', 'mì quảng': 'mi_quang', 'tiệm nướng': 'barbecue',
    'nậm nướng': 'barbecue', 'quán nướng': 'barbecue', 'thịt nướng': 'barbecue',
    'quán cơm': 'rice_meal', 'tiệm cơm': 'rice_meal', 'cơm bắc': 'rice_meal',
    'bánh bèo': 'banh_beo', 'bánh tráng cuốn thịt heo': 'pork_rice_paper_roll',
    'bún chả cá': 'fish_noodle', 'bún cá': 'fish_noodle', 'bún sứa': 'jellyfish_noodle',
    'cơm gà': 'chicken_rice', 'hải sản': 'seafood', 'bún bề bề': 'mantis_shrimp_noodle',
    'bún cù kỳ': 'stone_crab_noodle', 'chả mực': 'squid_cake', 'sữa chua': 'yogurt',
    'bánh cuốn': 'banh_cuon', 'bánh tôm': 'shrimp_cake', 'bún bò nam bộ': 'bun_bo_nam_bo',
    'bún bò huế': 'bun_bo', 'bún bò': 'bun_bo', 'bún chả': 'bun_cha',
    'bún đậu': 'bun_dau', 'bún ngan': 'duck_noodle', 'bún ốc': 'snail_noodle',
    'bún riêu': 'bun_rieu', 'bún thang': 'bun_thang', 'chả cá': 'cha_ca',
    'kem': 'ice_cream', 'miến lươn': 'eel_glass_noodle', 'ngan cháy tỏi': 'garlic_duck',
    'phở cuốn': 'pho_roll', 'phở gà': 'chicken_pho', 'phở bò': 'beef_pho', 'phở': 'pho',
    'xôi': 'sticky_rice', 'cơm tấm': 'broken_rice', 'phá lấu': 'pha_lau',
    'ốc': 'snails', 'cao lầu': 'cao_lau', 'bánh bao bánh vạc': 'white_rose_dumpling',
    'bánh bao, nậm': 'banh_nam', 'bánh nậm': 'banh_nam', 'bánh lọc': 'banh_bot_loc',
    'bánh canh chả cá': 'banh_canh', 'bánh canh': 'banh_canh', 'bánh ép': 'banh_ep', 'bánh khoái': 'banh_khoai',
    'nem lụi': 'nem_lui', 'cơm hến': 'clam_rice', 'bánh quai vạc': 'banh_quai_vac',
    'lẩu thả': 'lau_tha', 'mực một nắng': 'grilled_dried_squid', 'bún kèn': 'bun_ken',
    'bún quậy': 'bun_quay', 'ghẹ hấp': 'steamed_crab', 'ghẹ hàm ninh': 'steamed_crab',
    'gỏi cá trích': 'herring_salad', 'pizza': 'pizza', 'pizzeria': 'pizza',
    'pasta': 'pasta', 'cá hồi': 'salmon', 'thịt lợn cắp nách': 'mountain_pork',
    'lẩu cá đuối': 'stingray_hotpot', 'cháo lòng': 'offal_porridge',
    'bò lá lốt': 'beef_betel_leaf', 'bánh khọt': 'banh_khot',
    'dê tái chanh': 'goat_meat', 'dê nướng': 'goat_meat', 'thịt dê': 'goat_meat',
    'dê núi': 'goat_meat', 'cơm cháy': 'crispy_rice', 'lẩu': 'hotpot',
}


def literal_dishes(name, description=''):
    matches = {}
    # Prefer the main dish in the venue name to incidental accompaniments.
    for field, value in [('name', name), ('description', description or '')]:
        value = unicodedata.normalize('NFC', value).lower()
        for term, dish in sorted(LABELS.items(), key=lambda pair: -len(pair[0])):
            pattern = r'(?<!\w)' + re.escape(term) + r'(?!\w)'
            if re.search(pattern, value):
                matches.setdefault(dish, {'field': field, 'phrase': term})
                value = re.sub(pattern, ' ', value)
        if field == 'name' and matches:
            break
    return sorted(matches), matches
