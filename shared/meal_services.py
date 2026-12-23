"""Main meals supported by menu or service evidence, independent of opening hours."""

# Explicit evidence takes precedence over general menu suitability.
MAIN_MEAL_SCOPES = frozenset({"main_dish_meal", "shared_dish_meal", "shared_seafood_meal",
                               "assembled_shared_dish_meal", "buffet_meal"})


def supported_meals(place_id, scope):
    if place_id in MEAL_SERVICES:
        return list(MEAL_SERVICES[place_id][0])
    # A documented main meal is suitable for lunch/dinner. Breakfast requires
    # explicit evidence. Opening windows are intersected separately by C.
    return ["lunch", "dinner"] if scope in MAIN_MEAL_SCOPES else []


MEAL_SERVICES = {
    "candidate-da_lat-76d333e69a46": (
        ("lunch", "dinner"), "https://queolua.vn/dia-diem/quan-lau-bo-din?lang=vi"),
    "curated-da_lat-0b979b893269": (
        ("breakfast",), "https://dalat.vn/vi/banhmixiumaihoangdieu"),
    "curated-da_lat-d0dba3087348": (
        ("breakfast",), "https://www.vietnamairlines.com/go/vi/plan-book/travel/travel-guide/an-sang-da-lat"),
    "curated-da_lat-6398e499642f": (
        ("lunch", "dinner"), "https://hdvlocal.com/blogs/du-lich/lau-ga-la-e-tao-ngo-phu-yen-da-lat"),
    "candidate-da_nang-c6cec497cc96": (
        ("lunch", "dinner"), "https://www.foodtourdanang.vn/hai-san-be-man?food=54"),
    "curated-da_nang-6d8caf44837b": (
        ("breakfast", "lunch", "dinner"), "https://foodtourdanang.vn/bun-cha-ca-109"),
    "candidate-nha_trang-2c5bba78343e": (
        ("breakfast", "dinner"), "https://nhatrangfood.vn/kham-pha/cam-nang-nha-trang/banh-can-ut-nam-nha-trang/"),
    "candidate-nha_trang-b93aaf4ac215": (
        ("lunch", "dinner"), "https://nhatrangfood.vn/kham-pha/cam-nang-nha-trang/com-ga-tram-anh-nha-trang/"),
    "curated-nha_trang-bd1ff74293f1": (
        ("dinner",), "https://govietnam.travel/food/bo-nuong-lac-canh-anh-huong-2/"),
    "est-nha_trang-3580121256b0": (
        ("breakfast",), "https://www.tripadvisor.com.vn/Restaurant_Review-g293928-d7047705-Reviews-Nguyen_Loan_Fish_Noodle-Nha_Trang_Khanh_Hoa_Province.html"),
}
