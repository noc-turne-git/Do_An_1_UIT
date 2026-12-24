"""Display costs derived from an itinerary's existing accounting entries."""
from shared.contracts import Itinerary


def project_itinerary_costs(itinerary):
    payload = itinerary.model_dump() if isinstance(itinerary, Itinerary) else itinerary
    scope = payload.get("budget_cost_categories")
    hotel_id = payload.get("selected_hotel_id")
    if not hotel_id or (scope is not None and "accommodation" not in scope):
        return {}

    accommodation = {"min": 0, "max": 0}
    flexible = {}
    charges = []
    for day in payload["days"]:
        activities = day.get("activities", [])
        check_ins = [a for a in activities if a.get("kind") == "check_in" and a["place_id"] == hotel_id]
        charges.extend(check_ins)
        total = day.get("day_total_cost")
        if not check_ins:
            continue
        if len(check_ins) != 1 or total is None or check_ins[0].get("estimated_total_cost") is None:
            return {}
        if scope is None and (any(a.get("estimated_total_cost") is None for a in activities)
                              or any(sum(a["estimated_total_cost"][bound] for a in activities) != total[bound]
                                     for bound in total)):
            return {}
        cost = check_ins[0]["estimated_total_cost"]
        remainder = {bound: total[bound] - cost[bound] for bound in accommodation}
        if not 0 <= remainder["min"] <= remainder["max"]:
            return {}
        flexible[day["day"]] = remainder
        for bound in accommodation:
            accommodation[bound] += cost[bound]
    if len(charges) != 1:
        return {}
    for day in payload["days"]:
        flexible.setdefault(day["day"], day.get("day_total_cost"))
    return {"accommodation_total": accommodation, "accommodation_nights": payload.get("hotel_nights"),
            "daily_flexible_costs": flexible, "accommodation_price_status": charges[0]["price_status"]}
