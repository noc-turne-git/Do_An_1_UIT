"""Report how many catalog places estimate_place_cost can total. Read-only.

Run from the repository root: python -B scripts/verify_place_cost_coverage.py
"""
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'backend')]

from ai.agents.budget.contracts import CatalogPrice  # noqa: E402
from ai.agents.budget.quote import MINIMUM_AREA_SAMPLES, area_meal_rate, quote_place  # noqa: E402
from ai.agents.recommendation.contracts import DINING  # noqa: E402
from ai.schemas.cost_tools import CostParty  # noqa: E402

PARTIES = {
    '2 adults': CostParty(adults=2, children=0, source='user'),
    '2 adults + 2 children (8, 10)': CostParty(adults=2, children=2, children_ages=[8, 10], source='user'),
}


def report(records, metadata):
    lines = []
    for label, party in PARTIES.items():
        outcomes, reasons = defaultdict(Counter), Counter()
        for record in records:
            item, _ = quote_place(record, metadata.get(record.place_id), party, nights=1, visit_date=date.today())
            outcomes[item.category][item.status] += 1
            if item.missing:
                reasons[f'{item.category}:{item.missing}'] += 1
        lines.append(f'== {label}')
        for category, counts in sorted(outcomes.items()):
            size = counts.total()
            lines.append(f"{category:8} {counts['PRICED']:4}/{size:<4} full ({counts['PRICED'] / size:.0%}), "
                         f"{counts['PARTIAL']} adults only, {counts['UNPRICED']} unpriced")
        lines.append('missing: ' + ', '.join(f'{key}={count}' for key, count in reasons.most_common()))
    areas = defaultdict(list)
    for record in records:
        if record.area_id and record.primary_taxonomy in DINING:
            areas[record.area_id].append(record)
    lines.append(f'== area meals (minimum {MINIMUM_AREA_SAMPLES} samples)')
    for area, rows in sorted(areas.items()):
        count, low, high = area_meal_rate(rows, metadata)
        lines.append(f'{area:12} {count:3} samples ' + (f'{low:,}-{high:,} VND' if low is not None else 'insufficient'))
    return '\n'.join(lines)


def main():
    from sqlalchemy import text

    from app.core.config import Settings
    from app.db.session import Database
    from app.services.budget import build_budget_agent

    settings = Settings()
    database = Database(settings)
    if database.engine is None:
        raise SystemExit('DATABASE_URL is not configured')
    try:
        with database.engine.connect() as connection:
            connection.execute(text('SET TRANSACTION READ ONLY'))
            rows = connection.execute(text("""
                SELECT place_id, name, area_id, primary_taxonomy, category, COALESCE(types, ARRAY[]::text[]) AS types,
                       COALESCE(taxonomy_tags, ARRAY[]::text[]) AS taxonomy_tags, price
                FROM public.places
                WHERE source IS DISTINCT FROM 'mock' AND business_status IS DISTINCT FROM 'CLOSED_PERMANENTLY'
            """)).mappings().all()
        records = [CatalogPrice.model_validate(dict(row)) for row in rows]
        agent = build_budget_agent(settings, engine=database.engine)
        print(f'{len(records)} places\n' + report(records, agent.metadata.rows))
    finally:
        database.dispose()


if __name__ == '__main__':
    main()
