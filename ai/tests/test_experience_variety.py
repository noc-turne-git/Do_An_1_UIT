from collections import Counter
from types import SimpleNamespace

import pytest

from ai.agents.recommendation.contracts import Taxonomy
from ai.agents.recommendation.selection import select, split_repeats
from ai.planning.scheduling_policy import DAILY_REPEAT_STEP, REPEAT_PENALTY, repeat_rules
from shared.experience_types import ExperienceType, classify, requested_types


def venue(key, kind, score, category="photo_spot", source="agent_suggested"):
    return SimpleNamespace(
        place_id=key, experience_type=kind, category=category, taxonomy_tags=[category],
        source=SimpleNamespace(type=source),
        recommendation=SimpleNamespace(score=SimpleNamespace(place_score=score)))


def group(tag, origin="diversity", priority=.25):
    return SimpleNamespace(taxonomy=Taxonomy(tag), origin=origin, priority=priority)


BRIDGES = [venue(f"bridge-{i}", "bridge", .9 - i / 100) for i in range(5)]
DAYS = [SimpleNamespace(day=i) for i in range(3)]


def kinds(places):
    return Counter(p.experience_type for p in places)


def choose(places, groups, quotas, **options):
    quotas = {Taxonomy(tag): count for tag, count in quotas.items()}
    return select(places, groups, quotas, sum(quotas.values()), **options)


def test_repeats_make_room_for_varied_venues_of_other_groups():
    nature = [venue(f"nature-{i}", kind, .8, "nature_scenery")
              for i, kind in enumerate(["mountain", "lake", "waterfall", "beach", "stream"])]
    groups = [group("photo_spot"), group("nature_scenery")]
    chosen, quotas = choose(BRIDGES + nature, groups, {"photo_spot": 4, "nature_scenery": 2})
    assert len(chosen) == 6 and kinds(chosen)["bridge"] == 2
    assert quotas == {"photo_spot": 2, "nature_scenery": 4}


def test_a_much_better_repeat_still_beats_a_poor_alternative():
    weak = [venue(f"weak-{i}", "lake", .4, "nature_scenery") for i in range(2)]
    chosen, _ = choose(BRIDGES + weak, [group("photo_spot"), group("nature_scenery")],
                       {"photo_spot": 4, "nature_scenery": 0})
    assert kinds(chosen)["bridge"] == 4


def test_single_type_supply_keeps_the_whole_quota():
    chosen, quotas = choose(BRIDGES, [group("photo_spot")], {"photo_spot": 5})
    assert len(chosen) == 5 and quotas == {"photo_spot": 5}


def test_required_and_requested_types_are_never_dropped():
    lakes = [venue(f"lake-{i}", "lake", .85, "photo_spot") for i in range(4)]
    required = [venue(f"must-{i}", "bridge", .1, source="user_requested") for i in range(3)]
    chosen, _ = choose(required + lakes, [group("photo_spot")], {"photo_spot": 5})
    assert {p.place_id for p in required} <= {p.place_id for p in chosen}
    chosen, _ = choose(BRIDGES + lakes, [group("photo_spot")], {"photo_spot": 5}, exempt_types={"bridge"})
    assert kinds(chosen)["bridge"] == 5


def test_explicit_interest_keeps_its_slots():
    falls = [venue(f"fall-{i}", "waterfall", .6, "nature_scenery") for i in range(4)]
    others = [venue(f"museum-{i}", "museum", .9, "museum") for i in range(4)]
    chosen, _ = choose(falls + others, [group("nature_scenery", "explicit", .9), group("museum")],
                       {"nature_scenery": 4, "museum": 1})
    assert kinds(chosen) == {"waterfall": 4, "museum": 1}


def eatery(key, dishes, score):
    item = venue(key, None, score, "local_food")
    item.dish_types, item.supported_meals = dishes, ["breakfast", "lunch"]
    return item


def test_dish_families_share_the_dining_quota():
    soups = [eatery(f"soup-{i}", [dish], .9 - i / 100) for i, dish in enumerate(["bun_bo", "beef_pho", "banh_canh", "pho"])]
    others = [eatery("rice", ["chicken_rice"], .5), eatery("menu", ["bun_bo", "hotpot"], .4)]
    chosen, _ = choose(soups + others, [group("local_food")], {"local_food": 4})
    assert {p.place_id for p in chosen} == {"soup-0", "soup-1", "rice", "menu"}
    chosen, _ = choose(soups, [group("local_food")], {"local_food": 4})
    assert len(chosen) == 4


def test_untyped_venues_keep_the_previous_selection():
    places = [venue(f"v-{i}", None, .9 - i / 10) for i in range(4)]
    chosen, _ = choose(places, [group("photo_spot")], {"photo_spot": 3})
    assert [p.place_id for p in chosen] == ["v-0", "v-1", "v-2"]
    kept, held = split_repeats(places, 3, 1, Counter())
    assert len(kept) == 3 and len(held) == 1


def trip(*types, taxonomy="photo_spot", days=3, target=4, interests=()):
    preferences = [SimpleNamespace(value=text, taxonomy_ids=tags, service_tags=[]) for text, tags in interests]
    return SimpleNamespace(
        interest_types={}, avoid_place_ids=[], target_activities_per_day=target,
        candidate_places=[SimpleNamespace(
            place_id=str(i), activity_role="visit", types=[], primary_taxonomy=taxonomy,
            experience_type=ExperienceType(kind) if kind else None) for i, kind in enumerate(types)],
        time_constraints=SimpleNamespace(days=[SimpleNamespace(
            preferences=preferences, pace=SimpleNamespace(value="balanced"), visit_target=target,
            preferred_visit_max=None, preferred_busy_minutes=None)] * days))


VARIED = ["bridge"] * 2 + ["lake", "museum", "beach", "church", "village", "cave", "market", "island"]


def test_daily_repeats_cost_more_with_each_visit():
    rule = repeat_rules(trip(*VARIED))["bridge"]
    assert [rule.daily_cost(n) for n in range(1, 5)] == [
        0, REPEAT_PENALTY, 2 * REPEAT_PENALTY + 2 * DAILY_REPEAT_STEP, 3 * REPEAT_PENALTY + 6 * DAILY_REPEAT_STEP]
    assert rule.daily_cost(2) > rule.trip_cost(2) > 0


def test_scarce_or_characteristic_supply_raises_the_allowance():
    only = repeat_rules(trip(*["bridge"] * 5))["bridge"]
    assert only.daily_cost(4) == 0 and only.trip_cost(3) == 0
    heritage = repeat_rules(trip(*["palace_tomb"] * 10, *VARIED))["palace_tomb"]
    assert heritage.days_allowed == 2 and heritage.daily_allowed == 1


@pytest.mark.parametrize("interest", [("Biển", ["beach"]), ("bãi biển", ["beach"])])
def test_requested_type_is_cheaper_to_repeat(interest):
    usual, wanted = (repeat_rules(trip(*VARIED, interests=chosen))["beach"] for chosen in ((), (interest,)))
    assert wanted.preferred and wanted.daily_cost(3) < usual.daily_cost(3) and wanted.trip_cost(3) < usual.trip_cost(3)


def test_unknown_types_keep_the_taxonomy_rules():
    rules = repeat_rules(trip(*[None] * 6))
    assert list(rules) == ["photo_spot"]
    assert [rules["photo_spot"].daily_cost(n) for n in (1, 2, 3, 4)] == [0, 300, 600, 900]
    assert [rules["photo_spot"].trip_cost(n) for n in (1, 2, 3)] == [0, 240, 600]
    shops = repeat_rules(trip("market", "shopping_center", taxonomy="shopping_market"))
    assert list(shops) == ["shopping_market"] and shops["shopping_market"].daily_cost(2) == 540


@pytest.mark.parametrize("name,taxonomy,kind", [
    ("Cầu Rồng", "photo_spot", "bridge"), ("Chùa Cầu", "photo_spot", "bridge"), ("Cầu Đất Farm", "nature_scenery", "farm_garden"),
    ("Đồi chè Cầu Đất", "nature_scenery", "farm_garden"), ("Nhà thờ tộc Trần", "culture_history", "old_house"),
    ("Hồ Xuân Hương", "nature_scenery", "lake"), ("Chợ nổi Cái Răng", "island_boat_tour", "boat_tour"),
    ("Bến Nhà Rồng", "museum", "museum"), ("Biệt thự Hằng Nga", "culture_history", None)])
def test_names_classify_without_guessing(name, taxonomy, kind):
    assert classify(name, taxonomy)[0] == kind


def test_broad_interests_do_not_lift_every_limit():
    assert requested_types(["nature_scenery"], "thiên nhiên") == set()
    assert requested_types(["nature_scenery"], "thác nước") == {"waterfall"}
    assert requested_types(["beach"], "biển") == {"beach"}


def test_backfill_keeps_external_evidence_and_is_idempotent():
    from scripts.backfill_experience_types import plan
    row = dict(place_id="x", name="Cầu Rồng", area_id="da_nang", primary_taxonomy="photo_spot",
               experience_type=None, experience_evidence=None)
    (change,), _ = plan([row])
    assert change["after"]["experience_type"] == "bridge"
    assert plan([row | change["after"]])[0] == []
    assert plan([row | {"experience_type": "lake", "experience_evidence": {"producer": "curator"}}])[0] == []


def test_database_check_matches_the_closed_list():
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path
    path = Path(__file__).parents[2] / "backend/alembic/versions/20261228_experience_type.py"
    spec = spec_from_file_location("experience_migration", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.TYPES == tuple(kind.value for kind in ExperienceType)


DA_NANG = {Taxonomy(tag): types for tag, types in {
    "beach": {"beach": 4}, "photo_spot": {"bridge": 6}, "museum": {"museum": 5}, "shopping_market": {"market": 5},
    "nature_scenery": {"mountain": 3, "beach": 2, "stream": 2, "nature_reserve": 2, "urban_park": 1},
    "culture_history": {"craft_village": 1, "historic_site": 1, "village": 1},
    "temple_religious": {"pagoda_temple": 2, "church": 1}}.items()}


def beach_trip():
    from ai.tests.test_place_recommendation import fixture
    from shared.contracts import TripRequest

    data = fixture("trip_request")
    data["preferences"].update(interests=["biển"], taxonomy_interests=[
        {"text": "biển", "query": "bãi biển", "origin": "explicit", "taxonomy_ids": ["beach"], "is_hard": False}])
    return TripRequest.model_validate(data)


def test_search_groups_follow_what_the_destination_offers():
    from ai.agents.recommendation.search_plan import DEFAULT_DIVERSITY, build_groups

    request = beach_trip()
    visits = lambda **options: {g.taxonomy for g in build_groups(request, 15, 24, 4, **options)
                                if g.origin in {"explicit", "diversity"}}
    assert set(DA_NANG) <= visits(supply=DA_NANG)
    assert set(DEFAULT_DIVERSITY) <= visits() and Taxonomy.museum not in visits()
    # A short trip keeps the stated interest, then the group with the most experience types.
    short = [g.taxonomy for g in build_groups(request, 5, 6, 4, supply=DA_NANG) if g.origin in {"explicit", "diversity"}]
    assert short == [Taxonomy.beach, Taxonomy.nature_scenery]


def test_quota_follows_the_varied_supply_of_each_group():
    from ai.agents.recommendation.selection import allocate, fit_supply

    groups = [group(tag.value) for tag in DA_NANG if tag != Taxonomy.beach] + [group("beach", "explicit", .9)]
    fitted = fit_supply(groups, allocate(groups, 24), DA_NANG, 2, {"beach"})
    assert sum(fitted.values()) == 24
    assert fitted[Taxonomy.photo_spot] == 2 and fitted[Taxonomy.museum] == 2
    assert fitted[Taxonomy.beach] == 4 and fitted[Taxonomy.nature_scenery] > 2


def test_quota_uses_repeats_only_when_variety_runs_out():
    from ai.agents.recommendation.selection import fit_supply

    groups = [group("photo_spot"), group("museum")]
    supply = {Taxonomy.photo_spot: {"bridge": 6}, Taxonomy.museum: {"museum": 1}}
    quotas = {Taxonomy.photo_spot: 3, Taxonomy.museum: 3, Taxonomy.restaurant: 5}
    assert fit_supply(groups, quotas, supply, 2) == {
        Taxonomy.photo_spot: 5, Taxonomy.museum: 1, Taxonomy.restaurant: 5}
    small = fit_supply(groups, {**quotas, Taxonomy.museum: 7}, supply, 2)
    assert sum(small.values()) == 15
    assert fit_supply(groups, quotas, None, 2) is quotas


def test_a_small_quota_still_scores_the_best_rated_places():
    import asyncio
    from dataclasses import replace

    from ai.agents.recommendation import agent as recommendation
    from ai.config import AISettings
    from ai.tests.test_place_recommendation import _place

    # Semantic order puts the best-rated bridge last.
    rows = [replace(_place(), place_id=f"bridge-{i}", name=f"Bridge {i}", primary_type="photo_spot",
                    taxonomy_tags=("photo_spot",), experience_type="bridge") for i in range(6)]

    class Catalog:
        async def embedding_status(self, city, model):
            return True, None

        async def fetch_references(self, city, timezone, refs):
            return []

        async def fetch_candidates_by_taxonomy(self, city, timezone, taxonomy, *, limit, **params):
            return rows[:limit]

    agent = recommendation.GoogleRecommendationAgent(AISettings(), catalog=Catalog())
    pool = asyncio.run(agent._collect_catalog(
        "Đà Nẵng", beach_trip(), [], [group("photo_spot")], {Taxonomy.photo_spot: 2}, set(), [], min_scored=10))
    assert "bridge-5" in pool


def test_geographic_spread_moves_one_visit_and_never_the_best(monkeypatch):
    from ai.agents.recommendation import selection

    # Every central place shares one map cell. Each distant place would add a new cell.
    central = [venue(f"central-{i}", None, .9 - i / 100, "nature_scenery") for i in range(3)]
    distant = [venue(f"distant-{i}", None, .7 - i / 100, "nature_scenery") for i in range(3)]
    cells = {p.place_id: {(3, 1, "area", 0)} for p in central}
    cells.update({p.place_id: {(3, 1, "area", i + 1)} for i, p in enumerate(distant)})
    monkeypatch.setattr(selection, "coverage_keys", lambda place, days: cells[place.place_id])

    def kept(selected):
        return [p.place_id for p in selection.retain_coverage([*central, *distant], selected, set(), set(), DAYS)]

    assert kept(list(central)) == ["central-0", "central-1", "distant-0"]
    assert kept(central[:1]) == ["central-0"]
