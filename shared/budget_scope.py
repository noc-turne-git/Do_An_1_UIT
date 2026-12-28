"""Canonical budget categories and amount scopes for requests and planning."""
import re
import unicodedata
from typing import Literal

BudgetScope = Literal["whole_trip", "per_person", "group_per_day", "per_person_per_day"]
PLANNING_COST_CATEGORIES = ("food", "accommodation", "attraction_tickets")
ALIASES = {
    "food": {"food", "dining", "meal", "meals", "coffee", "cafe", "an uong", "an", "ca phe"},
    "accommodation": {"accommodation", "lodging", "hotel", "hotels", "stay", "luu tru", "khach san", "tien phong"},
    "attraction_tickets": {"attraction tickets", "sightseeing", "tickets", "ticket", "admission",
                           "activities", "entertainment", "attractions", "tham quan", "ve tham quan", "vui choi",
                           "hoat dong"},
    "local_transport": {"local transport", "transport", "transportation", "travel", "di chuyen",
                        "di lai", "van chuyen", "chi phi di lai", "chi phi di chuyen",
                        "xe", "thue xe", "ve may bay", "ve tau", "ve xe", "xang", "fuel", "flights", "car rental"},
}
PERSON = {"person", "individual", "per person", "per traveler", "per traveller", "per capita",
          "moi nguoi", "theo dau nguoi", "tren dau nguoi", "mot nguoi", "tren nguoi", "nguoi"}
GROUP = {"group", "per group", "party", "per party", "doan", "ca doan", "nhom", "ca nhom",
         "tong", "tong doan", "tong nhom", "total", "total group", "group total", "total party"}
GROUP_WITH_COUNT = r"(?:tong cho )?ca (?:[0-9]+|hai|ba|bon|nam|sau|bay|tam|chin|muoi) nguoi"
DAY = r"per day|each day|every day|daily|moi ngay|theo ngay|mot ngay|ngay"
TRIP = (r"for the entire trip|for the whole trip|entire trip|whole trip|per trip|trip|"
        r"toan bo chuyen di|toan bo chuyen|toan chuyen di|ca chuyen di|toan chuyen|ca chuyen")


def budget_label(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold().replace("đ", "d"))
    value = "".join(char for char in value if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", value))


def budget_category(value: str) -> str | None:
    label = budget_label(value)
    return next((category for category, aliases in ALIASES.items() if label in aliases), None)


def category_selected(budget, category, *, default=True):
    included = {budget_category(value) or value for value in budget.includes}
    excluded = {budget_category(value) or value for value in budget.excludes}
    return ((not included and default) or 'all' in included or category in included) and not (
        'all' in excluded or category in excluded)


def requests_transport_cost(budget):
    return category_selected(budget, "local_transport", default=False)


def requests_only_transport_cost(budget):
    """Transport is never priced, so this budget leaves nothing for planning to spend on."""
    return requests_transport_cost(budget) and not any(
        category_selected(budget, category) for category in PLANNING_COST_CATEGORIES)


def canonical_budget_scope(value: str | None) -> BudgetScope | None:
    if value is None:
        return None
    label = budget_label(value)
    daily, trip = re.findall(rf"\b(?:{DAY})\b", label), re.findall(rf"\b(?:{TRIP})\b", label)
    if (daily and trip) or len(daily) > 1 or len(trip) > 1:
        return None
    basis = re.sub(rf"\b(?:{DAY}|{TRIP})\b", "", label).strip()
    basis = re.sub(r"(?:^cho\s+|\s+cho$)", "", basis)
    if basis in PERSON:
        return "per_person_per_day" if daily else "per_person"
    if basis in GROUP or re.fullmatch(GROUP_WITH_COUNT, basis) or (not basis and (trip or daily)):
        return "group_per_day" if daily else "whole_trip"
    return None
