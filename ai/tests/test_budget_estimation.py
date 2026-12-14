from ai.agents.budget.config import BudgetConfig
from ai.agents.budget.contracts import Price, PriceEstimate, Unit
from ai.agents.budget.estimation import Reference, accept_estimate, select_samples
from test_budget_prices import record, snapshot


def test_estimate_requires_matching_price_evidence(snapshot):
    rows = [r for r in snapshot.rows.values() if r["primary_taxonomy"] == "museum"][:3]
    target = record(rows[0]).model_copy(update={"name": "Museum A", "category": "museum"})
    samples = [
        Reference(record(row).model_copy(update={"name": name}),
                  Price(price_min=10000, price_max=50000, price_unit=Unit.VISIT, price_status="VERIFIED",
                        source_urls=["https://example.test/tariff"], confidence=1), "admission")
        for row, name in zip(rows[1:], ["Museum B", "Museum C"])
    ]
    config = BudgetConfig()
    chosen = select_samples(target, target, Unit.VISIT, "admission", samples, config)
    assert len(chosen) == 2
    result = PriceEstimate(place_id=target.place_id, reference_place_ids=list(chosen), similarity=.7,
                           estimated_price_min=20000, estimated_price_max=40000, price_unit=Unit.VISIT,
                           reasoning="Both are basic museum admission.", estimation_status="ESTIMATED")
    assert accept_estimate(result, chosen, Unit.VISIT, config).confidence == .7
    for change in ({"reference_place_ids": ["fabricated", next(iter(chosen))]}, {"estimated_price_min": 9999},
                   {"estimated_price_max": 50001}, {"estimated_price_max": 19999}, {"price_unit": Unit.MEAL},
                   {"similarity": 1}, {"similarity": .1}, {"estimation_status": "INSUFFICIENT_EVIDENCE"}):
        assert accept_estimate(result.model_copy(update=change), chosen, Unit.VISIT, config) is None
    assert not select_samples(target, target, Unit.VISIT, "cafe_visit", samples, config)
