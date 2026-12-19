import csv
from pathlib import Path

import pytest

from ai.agents.budget.contracts import CatalogPrice, PriceSelection, Unit
from ai.agents.budget.prices import load_metadata, normalize_price, profile


METADATA = Path(__file__).resolve().parents[2] / "backend/app/data/agent_c_price_normalized_2026-12-11-v1.csv"


@pytest.fixture(scope="module")
def snapshot():
    return load_metadata(METADATA, "2026-12-11-v1")


def record(row, **price_changes):
    return CatalogPrice(
        place_id=row["place_id"], name="Catalog place", area_id=row["area_id"], category=None,
        primary_taxonomy=row["primary_taxonomy"], taxonomy_tags=[row["primary_taxonomy"]], types=[],
        price=dict({"min": row["price_min_vnd"], "max": row["price_max_vnd"],
                    "price_status": row["price_status_db"], "currency": row["currency_db"]}, **price_changes),
    )


def test_snapshot_direct_rows_and_drift(snapshot):
    resolved = set()
    for row in snapshot.rows.values():
        if row["agent_c_price_route"] != "DIRECT":
            continue
        item = record(row)
        _, role, unit = profile(item.primary_taxonomy, item.types, item.name, row)
        price = normalize_price(item, row, role, unit, children=0)
        assert (price.price_min, price.price_max) == (row["normalized_min_vnd"], row["normalized_max_vnd"])
        resolved.add(price.price_status)
        assert normalize_price(record(row, max=987654321), row, role, unit, children=0).price_status == "UNKNOWN"
        assert normalize_price(item, row, "night", Unit.NIGHT, children=0).confidence == 0
    assert resolved == {"VERIFIED_FREE", "ESTIMATED"}


def test_missing_metadata_and_explicit_compatible_unit(snapshot):
    row = next(iter(snapshot.rows.values()))
    assert normalize_price(record(row), None, "museum", Unit.VISIT, children=0).price_status == "UNKNOWN"
    explicit = record(row, min=15000, max=15000, unit=Unit.VISIT, scope="admission")
    price = normalize_price(explicit, None, "museum", Unit.VISIT, children=0)
    assert (price.price_min, price.confidence, price.price_status) == (15000, .5, "UNVERIFIED")
    assert normalize_price(record(row, min=0, max=0, unit=Unit.VISIT, scope="admission"),
                           None, "museum", Unit.VISIT, children=0).price_status == "UNKNOWN"


def test_product_requires_match_and_tariff_requires_confirmation(snapshot):
    row = next(r for r in snapshot.rows.values() if r["agent_c_price_route"] == "MATCH_PRODUCT")
    selected = PriceSelection(service_scope=row["phase2_reported_scope"], rate_index=0)
    for confirmed in (False, True):
        selection = selected.model_copy(update={"conditions_confirmed": confirmed})
        price = normalize_price(record(row), row, "island_boat_tour", Unit.VISIT, selection=selection)
        assert (price.price_status == "ESTIMATED") is confirmed
    free = next(r for r in snapshot.rows.values() if r["agent_c_price_route"] == "MATCH_SOURCE_TARIFF")
    selected = PriceSelection(service_scope="admission", rate_index=2, conditions_confirmed=True)
    price = normalize_price(record(free), free, "museum", Unit.VISIT, selection=selected)
    assert (price.price_min, price.confidence) == (0, 1)
    selected.service_scope = "guided_tour"
    assert normalize_price(record(free), free, "museum", Unit.VISIT, selection=selected).price_min is None


def test_calculation_and_shared_pass(snapshot):
    row = next(r for r in snapshot.rows.values() if r["calculation_json"].get("operation") == "DIVIDE_TIER_AMOUNT")
    selected = PriceSelection(conditions_confirmed=True, calculation_inputs={
        "actual_riders_on_boat": 3, "tariff_confirmed": True, "service_kind": "hand_rowed_boat",
    })
    price = normalize_price(record(row), row, "tour", Unit.VISIT, selection=selected, party_size=3)
    assert (price.price_min, price.booking_total_vnd) == (50000, 150000)
    assert normalize_price(record(row), row, "tour", Unit.VISIT, selection=selected, party_size=4).price_min == 50000
    assert normalize_price(record(row), row, "tour", Unit.VISIT, selection=selected, party_size=2).price_min is None
    rows = [r for r in snapshot.rows.values() if r["agent_c_price_route"] == "RESOLVE_PARENT_PASS"][:2]
    selection = PriceSelection(conditions_confirmed=True, service_scope=rows[0]["shared_cost_key_candidate"],
                               pass_purchase={"min": 200000, "max": 200000, "product_key": "purchase-1",
                                              "covered_place_ids": [r["place_id"] for r in rows], "source": "ticket"})
    for row in rows:
        assert normalize_price(record(row), row, "museum", Unit.VISIT).price_status == "UNKNOWN"
        price = normalize_price(record(row), row, "museum", Unit.VISIT, selection=selection)
        assert (price.price_min, price.shared_cost_key, price.confidence) == (200000, "purchase-1", 1)


def test_sources_require_valid_booking_and_monument_ticket(snapshot):
    formulas = {row["calculation_json"]["operation"]: row for row in snapshot.rows.values()
                if row["calculation_json"]}
    row = formulas["DIVIDE"]
    inputs = {"actual_riders": 3, "route": "Pier to market", "pier": "Pier A",
              "boat_capacity": 2, "boat_count": 2, "booking_total_vnd": 200000}
    booking = PriceSelection(conditions_confirmed=True, calculation_inputs=inputs)
    result = normalize_price(record(row), row, "tour", Unit.VISIT, selection=booking, party_size=4)
    assert result.price_min == 200000 / 3 and result.booking_total_vnd == 200000
    booking.calculation_inputs["boat_count"] = 1
    assert normalize_price(record(row), row, "tour", Unit.VISIT, selection=booking, party_size=4).price_min is None
    row = formulas["MULTIPLY"]
    selection = PriceSelection(conditions_confirmed=True, calculation_inputs={
        "selected_paid_monuments": 3, "ticket_kind": "single_monument",
        "eligible_audience": True, "tariff_confirmed": True,
    })
    assert normalize_price(record(row), row, "tour", Unit.VISIT, selection=selection).price_min == 60000
    selection.calculation_inputs["ticket_kind"] = "route_pass"
    assert normalize_price(record(row), row, "tour", Unit.VISIT, selection=selection).price_min is None


def published_payload(**changes):
    rate = {
        "min_vnd": 40000, "max_vnd": 80000, "currency": "VND", "unit": "VND_PER_PERSON_MEAL",
        "service_scope": "main_dish_meal", "price_status": "ESTIMATED", "confidence": "LOW",
        "evidence_type": "COMPARABLE_PLACES_ESTIMATE", "source_urls": ["https://example.com/menu"],
        "references": [{"id": "sample", "place": "Comparable place"}], "reason": "Comparable meal",
        "conditions": "One standard adult serving", "requires_conditions": False,
        "shared_cost_key": None, "catalog_warning": None,
    }
    return dict(
        schema_version=1, dataset_sha256="b" * 64, normalization_version="test", snapshot_as_of="2026-12-16",
        audit_cohort="FOLLOWUP_678", default_rate=rate | changes,
        resolution=dict(route="LLM_ESTIMATE_IF_NEEDED", llm_estimation_policy="WHEN_NEEDED",
                        reported_scope=None, shared_cost_key_candidate=None, target_unit="VND_PER_PERSON_MEAL",
                        note="fixture", conditional_rates=[], calculation={}, normalized_conditions=[],
                        normalized_source_urls=[], review_source_urls=[], same_place_sample_conditions=[]),
    )


@pytest.mark.parametrize("status,amounts", [
    ("ESTIMATED", (40000, 80000)), ("DOCUMENTED_PRICE", (40000, 80000)),
    ("VERIFIED_PRICE", (60000, 60000)), ("VERIFIED_FREE", (0, 0)), ("ESTIMATED_FREE", (0, 0)),
])
def test_published_range_status_and_provenance_override_drift(snapshot, status, amounts):
    row = next(iter(snapshot.rows.values()))
    payload = published_payload(price_status=status, min_vnd=amounts[0], max_vnd=amounts[1])
    price = normalize_price(record(row, max=9999, agent_c_budget=payload), row, "meal", Unit.MEAL, children=0)
    assert (price.price_min, price.price_max, price.price_status, price.confidence) == (*amounts, status, .5)
    assert price.price_source == "SUPABASE" and price.price_fallback_reason is None
    assert price.published_price.model_dump() == payload


def test_published_eligibility_and_unknown_keep_bounds_null(snapshot):
    row = next(r for r in snapshot.rows.values() if r["agent_c_price_route"] == "DIRECT")
    rate = published_payload(requires_conditions=True)
    item = record(row, agent_c_budget=rate)
    selection = PriceSelection(service_scope="main_dish_meal", conditions_confirmed=True)
    assert normalize_price(item, row, "meal", Unit.MEAL, children=0).price_min is None
    assert normalize_price(item, row, "meal", Unit.MEAL, selection=selection, children=1).price_min == 40000
    assert normalize_price(item, row, "cafe", Unit.VISIT, selection=selection, children=0).price_min is None
    rate["default_rate"].update(min_vnd=None, max_vnd=None, price_status="UNKNOWN", unit="UNIT_UNKNOWN",
                                confidence="NONE", service_scope="availability_or_identity_unresolved")
    price = normalize_price(record(row, agent_c_budget=rate), row, "meal", Unit.MEAL, children=0)
    assert price.price_min is price.price_max is None
    assert price.warnings == ["published_price_unknown"]


def test_invalid_published_data_falls_back_and_reports_reason(snapshot):
    row = next(r for r in snapshot.rows.values() if r["agent_c_price_route"] == "DIRECT")
    _, role, unit = profile(row["primary_taxonomy"], [], "", row)
    payload = published_payload(min_vnd=True)
    price = normalize_price(record(row, agent_c_budget=payload), row, role, unit, children=0)
    assert price.price_min == row["normalized_min_vnd"] and price.price_source == "LEGACY"
    assert "price_fallback:published_price_invalid" in price.warnings
    payload["schema_version"] = 2
    assert normalize_price(record(row, agent_c_budget=payload), row, role, unit, children=0).price_source == "LEGACY"


def test_published_detailed_units_are_preserved(snapshot):
    row = next(iter(snapshot.rows.values()))
    cafe = published_payload(unit="VND_PER_PERSON_DRINK", service_scope="cafe_visit")
    price = normalize_price(record(row, agent_c_budget=cafe), row, "cafe", Unit.VISIT, children=0)
    assert (price.price_unit, price.comparison_unit) == (Unit.DRINK, Unit.VISIT)
    tour = published_payload(unit="VND_PER_PERSON_TOUR", service_scope="shared_bay_itinerary")
    price = normalize_price(record(row, agent_c_budget=tour), row, "tour", Unit.VISIT, children=0)
    assert price.price_min is None and "published_conditions_required" in price.warnings


def test_published_shared_price_requires_a_confirmed_covered_purchase(snapshot):
    row = next(iter(snapshot.rows.values()))
    payload = published_payload(
        price_status="VERIFIED_PRICE", min_vnd=200000, max_vnd=200000, unit="VND_PER_PERSON_VISIT",
        service_scope="hue_citadel_shared_admission", shared_cost_key="hue_citadel_admission",
        requires_conditions=True, confidence="HIGH",
    )
    payload["resolution"]["shared_cost_key_candidate"] = "hue_imperial_city_admission"
    item = record(row, agent_c_budget=payload)
    selection = PriceSelection(conditions_confirmed=True, service_scope="hue_imperial_city_admission")
    assert normalize_price(item, row, "museum", Unit.VISIT, children=0, selection=selection).price_min is None
    selection = PriceSelection.model_validate(selection.model_dump() | {
        "pass_purchase": {"min": 200000, "max": 200000, "product_key": "purchase-1",
                          "covered_place_ids": [row["place_id"]], "source": "ticket"},
    })
    price = normalize_price(item, row, "museum", Unit.VISIT, children=0, selection=selection)
    assert (price.price_min, price.shared_cost_key, price.shared_product_key) == (
        200000, "purchase-1", "hue_citadel_admission",
    )
