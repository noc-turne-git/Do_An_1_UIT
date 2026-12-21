"""Compare soft-preference and travel weights on identical frozen road data."""
import json
import sys
from pathlib import Path
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'backend'), str(ROOT)]
from shared.contracts import PlanningInput, clock_minutes
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.validator import ItineraryValidator
from ai.planning import scheduling_policy
from scripts.compare_nhatrang_policy import artifact


def main():
    source = ROOT/'logs/planning engine/meal-policy-comparison/after/input.json'
    output = ROOT/'logs/planning engine/route-weight-comparison'
    output.mkdir(parents=True, exist_ok=True)
    original = PlanningInput.model_validate_json(source.read_text(encoding='utf8'))
    names = {x['place_id']: x['candidate']['name'] for x in artifact(425)['budget_evaluation']['places']}
    summary = {}
    for label, mismatch, beta in [('before', 220, .3), ('after', 100, .4)]:
        p = original.model_copy(deep=True)
        p.weights.beta = beta
        scheduling_policy.CULTURAL_INTEREST_PENALTY = mismatch
        result = CPSATPlanningEngine().solve(p, artifacts=output/label)
        validation = ItineraryValidator().check(result.itinerary, p, metrics=result.metrics)
        assert validation.validation.is_valid, validation.as_dict()
        it = result.itinerary
        categories = {x.place_id: x.primary_taxonomy for x in p.candidate_places}
        visits = Counter(categories[a.place_id] for d in it.days for a in d.activities if a.kind == 'visit')
        summary[label] = dict(status=result.native_status, kilometers=it.routing_estimate.total_distance_m/1000,
            travel_minutes=it.summary.total_travel_minutes, cost=it.summary.total_cost.model_dump(),
            visit_types=dict(visits), meals=sum(a.kind == 'meal' for d in it.days for a in d.activities),
            free_minutes=sum(clock_minutes(b.end_time)-clock_minutes(b.start_time) for d in it.days
                             for b in d.time_blocks if b.kind == 'free_time' and b.end_time),
            days=[[(a.start_time, names[a.place_id]) for a in d.activities] for d in it.days])
    scheduling_policy.CULTURAL_INTEREST_PENALTY = 100
    (output/'comparison.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
