"""Replay deterministic calculations on frozen Nha Trang evidence, without new LLM output."""
import json
import sys
from pathlib import Path
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT)]
from sqlalchemy import text
from ai.agents.budget.agent import BudgetAgent
from ai.agents.budget.contracts import BudgetInput, Price
from ai.agents.budget.demand import day_limits, normalize_input
from ai.agents.budget.prices import profile
from ai.agents.budget.scoring import complete_visit_references, evaluate_places
from ai.workflows.planning.planning_handoff import PlanningHandoff, prepare_planning_handoff
from ai.planning.handoff_adapter import build_planning_input
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.validator import ItineraryValidator
from shared.contracts import PlanningInput
from scripts.agent_b_qwen_local import target_engine

FOLDER = ROOT / 'ai/logs/conversations/conversation030/runs/run004'
OUT = ROOT / 'logs/planning engine/meal-policy-comparison'


def unpack(value):
    if isinstance(value, dict):
        if '$payload' in value:
            return unpack(json.loads((FOLDER/'payloads'/(value['$payload']+'.json')).read_text(encoding='utf8')))
        return {k: unpack(v) for k, v in value.items()}
    return [unpack(v) for v in value] if isinstance(value, list) else value


def artifact(sequence):
    event = next(x for x in map(json.loads, (FOLDER/'events.jsonl').read_text(encoding='utf8').splitlines())
                 if x['sequence'] == sequence)
    result = unpack(event['result'])
    return result.get('output', result)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    old = PlanningInput.model_validate(artifact(433))
    h = PlanningHandoff.model_validate(artifact(425))
    names = {x.place_id: x.candidate.name for x in h.budget_evaluation.places}
    with target_engine().connect() as db:
        rows = {r['place_id']: r for r in db.execute(text(
            'SELECT place_id,supported_meals,dish_types FROM public.places')).mappings()}
    candidates = [x.candidate.model_copy(update={
        'supported_meals': rows[x.place_id]['supported_meals'], 'dish_types': rows[x.place_id]['dish_types']})
        for x in h.budget_evaluation.places]
    data = BudgetInput(request=h.request, destination=h.destination, time_constraints=h.time_constraints,
                       places=candidates, accommodation_nights=0,
                       recommendation_report=h.budget_evaluation.recommendation_report)
    context = normalize_input(data)
    prices = {x.place_id: Price.model_validate(x.model_dump(include=set(Price.model_fields)))
              for x in h.budget_evaluation.places}
    profiles = {x.place_id: profile(x.primary_taxonomy or x.category, x.types, x.name,
                                  published=prices[x.place_id].published_price) for x in candidates}
    refs = complete_visit_references(h.budget_evaluation.trip_budget.references, profiles)
    meals = {x.place_id: BudgetAgent._meals_for(x, data, day_limits(data)) for x in candidates}
    evaluation = h.budget_evaluation.model_copy(deep=True)
    evaluation.places = evaluate_places(candidates, profiles, prices, refs, context,
                                       set(h.must_visit_place_ids), meals)
    evaluation.trip_budget.references = refs
    fresh = prepare_planning_handoff(h.trip_id, data, evaluation, h.place_score_ceiling, h.score_weights)
    cached = OUT/'new-input.json'
    if cached.exists():
        new = PlanningInput.model_validate_json(cached.read_text(encoding='utf8'))
    else:
        new = build_planning_input(fresh, weights=old.weights, optimization=old.optimization,
                                  solver_config=old.solver_config)
    assert new.time_constraints == old.time_constraints
    assert fresh.request == h.request
    (OUT/'new-input.json').write_text(new.model_dump_json(indent=2), encoding='utf8')
    # Re-solve both versions with the same seed, worker count and time budget.
    results = {}
    for label, p in [('before', old), ('after', new)]:
        import ai.planning.objectives as objective
        import ai.planning.validator as validator
        for module in (objective, validator):
            module.REPEAT_PENALTY = 90 if label == 'before' else 300
            module.CROSS_DAY_REPEAT_PENALTY = 0 if label == 'before' else 120
        result = CPSATPlanningEngine().solve(p, artifacts=OUT/label)
        report = ItineraryValidator().check(result.itinerary, p, metrics=result.metrics)
        assert report.validation.is_valid, report.as_dict()
        visits = Counter(a.types[0] for d in result.itinerary.days for a in d.activities if a.kind == 'visit')
        results[label] = dict(status=result.native_status, kilometers=result.metrics['distance_m']/1000,
            travel_minutes=result.metrics['travel_minutes'], visits=dict(visits),
            meals=sum(a.kind == 'meal' for d in result.itinerary.days for a in d.activities),
            time_blocks=[b.model_dump() for d in result.itinerary.days for b in d.time_blocks],
            days=[[(a.start_time, names.get(a.place_id,a.place_id)) for a in d.activities] for d in result.itinerary.days])
    (OUT/'comparison.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
