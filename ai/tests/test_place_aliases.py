"""Public names that differ from the catalog name still find the same record."""
import pytest

from ai.planning.place_references import match_place_references, reference_keys, resolve_places
from ai.workflows.planning.candidate_pool import merge_candidates
from test_planning_handoff import candidate

PARK = "curated-nha_trang-be36e430c0b9"


def place(identifier, name):
    return candidate(name).model_copy(update={"place_id": identifier, "name": name})


@pytest.mark.parametrize("reference", ["VinWonders Nha Trang", "vinwonders  nha trang", "Vinpearl Nha Trang", PARK])
def test_names_of_the_same_park_resolve_to_one_record(reference):
    places = [place(PARK, "Vinpearl Nha Trang"), place("other", "Tháp Bà Ponagar")]
    assert resolve_places([reference], places) == {reference: PARK}
    assert places[0].name == "Vinpearl Nha Trang"


@pytest.mark.parametrize("reference", ["VinWonders", "VinWonders Phú Quốc", "Vinpearl"])
def test_an_alias_covers_only_its_full_name(reference):
    assert match_place_references([reference], [place(PARK, "Vinpearl Nha Trang")]) == {reference: []}


def test_a_record_with_the_same_public_name_stays_ambiguous():
    places = [place(PARK, "Vinpearl Nha Trang"), place("twin", "VinWonders Nha Trang")]
    assert match_place_references(["VinWonders Nha Trang"], places)["VinWonders Nha Trang"] == [PARK, "twin"]


def test_an_avoided_alias_keeps_the_record_out_of_new_candidates():
    assert PARK in reference_keys(["VinWonders Nha Trang"])
    merged = merge_candidates([], [place(PARK, "Vinpearl Nha Trang"), place("other", "Other")], max_pool=5, max_new=5,
                              avoid_refs=["VinWonders Nha Trang"])
    assert [item.place_id for item in merged.candidates] == ["other"]
