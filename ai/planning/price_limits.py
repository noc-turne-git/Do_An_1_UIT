"""Match hard caps against the selected service's normalized charge evidence."""
from shared.contracts import PriceLimitStatus


def price_target_matches(limit, place_id, tags):
    return ((not limit.place_reference or limit.place_id == place_id)
            and (limit.taxonomy is None or limit.taxonomy in tags))


def check_price_limit(limit, evidence, *, currency, status, maximum, booking_max) -> PriceLimitStatus:
    unit = evidence.get("charge_unit")
    if currency != limit.currency or (unit and unit not in {limit.unit, "VND_FREE"}):
        return "INCOMPATIBLE_UNIT"
    if status == "UNKNOWN" or maximum is None:
        return "UNKNOWN"
    if (not unit or evidence.get("charge_scope") != limit.service_scope
            or evidence.get("shared_cost_key") or evidence.get("shared_product_key")
            or not evidence.get("source_urls") or evidence.get("price_source") not in {"LEGACY", "SUPABASE"}
            or status not in {"VERIFIED", "VERIFIED_PRICE", "VERIFIED_FREE", "DOCUMENTED_PRICE",
                              "ESTIMATED", "ESTIMATED_FREE"}):
        return "INSUFFICIENT_EVIDENCE"
    if unit != evidence.get("price_unit") and unit != "VND_FREE":
        if unit not in {"VND_PER_GROUP_VISIT"} or booking_max is None:
            return "INSUFFICIENT_EVIDENCE"
        maximum = booking_max
    elif evidence.get("per_diner_max_vnd") is not None:
        maximum = evidence["per_diner_max_vnd"]
    met = maximum <= limit.amount if limit.comparison == "lte" else maximum < limit.amount
    return "MET" if met else "ABOVE_LIMIT"


def snapshot_limit_status(limit, snapshot):
    if not snapshot or not snapshot.matches_evaluation():
        return "UNKNOWN"
    return check_price_limit(
        limit, snapshot.evidence, currency=snapshot.currency, status=snapshot.evaluated_status,
        maximum=snapshot.normalized_max, booking_max=snapshot.booking_cost.max if snapshot.booking_cost else None,
    )
