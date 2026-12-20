"""Freeze road-network inputs and compare versions of the existing CP-SAT engine.

This diagnostic runner never selects a different solver or changes saved trips.
The named venues below are synthetic regression fixtures, never product data.
"""
import argparse
from collections import Counter
from copy import deepcopy
import csv
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai.workflows.planning.mock_workflow import fixture
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.road_routing import OSRMRoutingMatrix
from ai.planning.validator import ItineraryValidator
from ai.planning.scheduling_policy import visit_preferences
from shared.contracts import PlanningInput


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def spread(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    result = dict(min=values[0], max=values[-1])
    if isinstance(values[0], (int, float)):
        result['median'] = statistics.median(values)
    return result


def summarize(sample, planning_input, root, phase):
    """Keep every run, including infeasible or rejected outcomes, in the rates."""
    feasible = [r for r in sample if r.get('metrics') is not None]
    result = dict(runs=len(sample), statuses=dict(Counter(r['status'] for r in sample)),
        solver_seconds=spread(r['wall_seconds'] for r in sample),
        total_seconds=spread(r['total_seconds'] for r in sample),
        feasible_rate=len(feasible)/len(sample),
        accepted_rate=sum(r['validator_valid'] for r in sample)/len(sample), days=[])
    result['solver_p95_seconds'] = sorted(r['wall_seconds'] for r in sample)[-1]
    for key in ['travel_minutes', 'distance_m', 'waiting_minutes', 'visit_minutes', 'meal_minutes']:
        result[key] = spread(r['metrics'].get(key) for r in feasible)
    result['allocated_rest_minutes'] = spread(
        sum(int(b['end_time'][:2])*60+int(b['end_time'][3:])
            -int(b['start_time'][:2])*60-int(b['start_time'][3:])
            for d in r['days'] for b in d['time_blocks'] if b['kind']=='rest') for r in feasible)
    result['total_cost'] = {basis:spread(r['metrics']['total_cost'][basis] for r in feasible)
                            for basis in ['min','max']}
    result['visits'] = spread(sum(d['visits'] for d in r['days']) for r in feasible)
    result['activities'] = spread(sum(d['activities'] for d in r['days']) for r in feasible)
    result['native_objective_values'] = []
    result['validator_violation_counts'] = dict(Counter(
        finding['rule'] for r in sample
        for finding in json.loads((root/phase/r['case']/f"run_{r['repeat']:02}"/'validator.json').read_text(encoding='utf-8'))['validation']['violations']))
    for row in sample:
        stats = json.loads((root/phase/row['case']/f"run_{row['repeat']:02}"/'solver_result.json').read_text(encoding='utf-8'))['statistics']
        result['native_objective_values'].append(dict(repeat=row['repeat'],value=stats['objective_value'],bound=stats['best_objective_bound']))
    clock=lambda value:int(value[:2])*60+int(value[3:])
    detailed_days=[]
    for row in feasible:
        artifact=json.loads((root/phase/row['case']/f"run_{row['repeat']:02}"/'itinerary.json').read_text(encoding='utf-8'))
        for day in artifact['days']:
            travel=sum(a.get('travel_minutes_from_previous') or 0 for a in day['activities'])+(day.get('return_travel_minutes') or 0)
            busy=travel+sum(clock(a['departure_time'])-clock(a['start_time']) for a in day['activities'])
            rest=sum(clock(b['end_time'])-clock(b['start_time']) for b in day.get('time_blocks',[]) if b['kind']=='rest')
            gaps=[clock(b['end_time'])-clock(b['start_time']) for b in day.get('time_blocks',[])
                  if b['kind']=='free_time' and b.get('end_time')]
            visits=[a for a in day['activities'] if a.get('kind')=='visit']
            detailed_days.append(dict(day=day['day'],travel=travel,busy=busy,rest=rest,cost=day['day_total_cost'],
                gap=max(gaps,default=0), idle=sum(gaps), morning=sum(a['start_time']<'12:00' for a in visits),
                evening=sum(a['start_time']>='18:00' for a in visits)))
    for source in planning_input.time_constraints.days:
        days = [next(d for d in r['days'] if d['day']==source.day) for r in feasible]
        target, maximum, busy = visit_preferences(source, planning_input.target_activities_per_day)
        details=[d for d in detailed_days if d['day']==source.day]
        day = dict(day=source.day, pace=source.pace.value, preferred_visit_target=target,
                   preferred_visit_max=maximum, preferred_busy_minutes=busy,
                   first_start=spread(d['first_start'] for d in days),
                   departure_time=spread(d['departure_time'] for d in days),
                   return_time=spread(d['return_time'] for d in days),
                   visits=spread(d['visits'] for d in days), activities=spread(d['activities'] for d in days),
                   visit_excess=spread(max(0,d['visits']-target) for d in days) if target is not None else None,
                   travel_minutes=spread(d['travel'] for d in details),busy_minutes=spread(d['busy'] for d in details),
                   busy_excess_minutes=spread(max(0,d['busy']-busy) for d in details) if busy else None,
                   allocated_rest_minutes=spread(d['rest'] for d in details),
                   longest_idle_minutes=spread(d['gap'] for d in details),
                   total_idle_minutes=spread(d['idle'] for d in details),
                   morning_visits=spread(d['morning'] for d in details),
                   evening_visits=spread(d['evening'] for d in details),
                   rest_deficit_minutes=spread(max(0,source.rest_minutes.value-d['rest']) for d in details),
                   cost={basis:spread(d['cost'][basis] for d in details) for basis in ['min','max']},
                   meals={}, hotel_events={})
        for role in ['breakfast','lunch','dinner']:
            events=[m for d in days for m in d['meals'] if m['role']==role]
            day['meals'][role]=dict(scheduled_runs=len(events),start=spread(m['start'] for m in events),end=spread(m['end'] for m in events))
        for kind in ['check_in','check_out']:
            events=[m for d in days for m in d['hotel_events'] if m['kind']==kind]
            day['hotel_events'][kind]=dict(start=spread(m['start'] for m in events),end=spread(m['end'] for m in events))
        result['days'].append(day)
    return result


def compare(root, manifest):
    if not all((root/phase/'results.json').exists() for phase in ['before','after']):
        return
    rows={label:json.loads((root/label/'results.json').read_text(encoding='utf-8')) for label in ['before','after']}
    comparison=[]
    for case, expected in manifest['cases'].items():
        entry={'case':case,'source_sha256':expected,'identical_inputs':True}
        p=PlanningInput.model_validate_json((root/'sources'/(case+'.json')).read_text(encoding='utf-8'))
        for phase in ['before','after']:
            sample=[r for r in rows[phase] if r['case']==case]
            if any(r['source_sha256']!=expected for r in sample):
                raise SystemExit('Comparison source mismatch: '+case)
            entry[phase]=summarize(sample,p,root,phase)
        comparison.append(entry)
    save(root/'comparison.json', comparison)
    flat=[]
    for row in comparison:
        for phase in ['before','after']:
            value=row[phase]
            flat.append(dict(case=row['case'],phase=phase,source_sha256=row['source_sha256'],
                solver_median_seconds=value['solver_seconds']['median'],solver_p95_seconds=value['solver_p95_seconds'],
                total_median_seconds=value['total_seconds']['median'],feasible_rate=value['feasible_rate'],accepted_rate=value['accepted_rate'],
                visits_median=value['visits']['median'] if value['visits'] else None,
                travel_minutes_median=value['travel_minutes']['median'] if value['travel_minutes'] else None,
                cost_max_median=value['total_cost']['max']['median'] if value['total_cost']['max'] else None))
    with (root/'comparison.csv').open('w',newline='',encoding='utf-8') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(flat[0]));writer.writeheader();writer.writerows(flat)
    lines=['# Planning quality regression', '',
        f"{len(comparison)} frozen cases with {len(rows['before'])} baseline and {len(rows['after'])} updated runs.", '',
        'Both phases use identical input hashes, candidate pools, road matrices and solver settings. Each run uses its corresponding Validator. Utility values across versions have different scales.', '',
        '| Case | Phase | Solver median / p95 (s) | Feasible | Validated | Visits | Travel (min) | Cost max (VND) |',
        '|---|---|---:|---:|---:|---:|---:|---:|']
    for r in flat:
        lines.append(f"| {r['case']} | {r['phase']} | {r['solver_median_seconds']:.3f} / {r['solver_p95_seconds']:.3f} | {r['feasible_rate']:.0%} | {r['accepted_rate']:.0%} | {r['visits_median']} | {r['travel_minutes_median']} | {r['cost_max_median']} |")
    def interval(value):
        return '-' if not value else str(value['min']) if value['min']==value['max'] else f"{value['min']}..{value['max']}"
    for row in comparison:
        lines.extend(['',f"## {row['case']}", '', '| Phase/day | First activity | Return | Visits | Check-in | Checkout | Dinner starts |', '|---|---|---|---:|---|---|---|'])
        for phase in ['before','after']:
            for day in row[phase]['days']:
                lines.append(f"| {phase}/{day['day']} | {interval(day['first_start'])} | {interval(day['return_time'])} | {interval(day['visits'])} | {interval(day['hotel_events']['check_in']['start'])} | {interval(day['hotel_events']['check_out']['start'])} | {interval(day['meals']['dinner']['start'])} |")
    lines.extend(['', 'See comparison.json for meal and hotel windows, pace, rest, unallocated gaps, travel, costs and solver bounds. Each run includes its input, output and validation.', ''])
    (root/'report.md').write_text('\n'.join(lines),encoding='utf-8')


def prepare(root):
    target = root / 'sources'
    if (target / 'manifest.json').exists():
        raise SystemExit('Frozen inputs already exist; choose another folder rather than overwrite them.')
    ids = ['park', 'walk', 'cafe', 'market', 'food', 'hotel']
    # Real routable coordinates; venue semantics and prices are explicit test fixtures.
    coordinates = dict(zip(ids, [(11.942, 108.442), (11.94, 108.448), (11.943, 108.443),
                                (11.941, 108.444), (11.942, 108.445), (11.941, 108.442)]))
    matrices = OSRMRoutingMatrix(mode='car').build(coordinates)
    save(target / 'matrices.json', {'time': matrices.time.model_dump(mode='json'),
                                  'distance': matrices.distance.model_dump(mode='json')})
    original = fixture('planning_input')
    base = deepcopy(original)
    base.update(must_visit_place_ids=[], avoid_place_ids=[], travel_cost_per_km=None,
                travel_time_matrix=matrices.time.model_dump(mode='json'),
                travel_distance_matrix=matrices.distance.model_dump(mode='json'),
                weights=dict(alpha=1, beta=.3, gamma=.2, delta=.5, normalized=True),
                solver_config=dict(time_limit_seconds=30, num_workers=4, random_seed=42, max_retries=0),
                optimization=dict(objective='maximize_total_utility', allow_optional_places_to_be_skipped=True,
                                  cost_basis_hard_limit='max', cost_basis_objective='midpoint', prefer_meals=True),
                hotel_nights=1, hotel_candidates=[dict(place_id='hotel', name='Regression hotel',
                    latitude=coordinates['hotel'][0], longitude=coordinates['hotel'][1], score=80,
                    nightly_cost=300000, currency='VND', check_in='14:00', check_out='12:00',
                    breakfast_included=False, breakfast_start='07:00', breakfast_end='10:00', breakfast_duration_minutes=30)])
    base['budget'].update(amount=1500000, includes=['activities', 'food', 'accommodation'], excludes=[])
    places = []
    for key, types, opening, closing, duration, score in [
        ('park', ['park', 'tourist_attraction'], '07:00', '17:00', 90, 92),
        ('walk', ['park', 'tourist_attraction'], '07:00', '22:00', 60, 84),
        ('cafe', ['cafe'], '08:00', '22:00', 45, 87),
        ('market', ['shopping_market'], '18:30', '22:00', 60, 90),
        ('food', ['restaurant'], '07:00', '22:00', 45, 86),
    ]:
        place = deepcopy(original['candidate_places'][0])
        place.update(place_id=key, types=types, activity_role='meal' if key == 'food' else 'visit',
                     latitude=coordinates[key][0], longitude=coordinates[key][1],
                     visit_duration_typical=duration, score_places=score,
                     opening_hours=dict(timezone='Asia/Ho_Chi_Minh', special_hours=[], weekly_schedule=[
                         dict(weekday=d, open=opening, close=closing, is_closed=False) for d in range(1, 8)]))
        places.append(place)
    base['candidate_places'] = places
    days = []
    for i in range(2):
        day = deepcopy(original['time_constraints']['days'][0])
        day.update(day=i+1, date=str(date(2026, 12, 20)+timedelta(days=i)),
                   start_location_id=None, end_location_id=None, preferences=[],
                   transport_mode=dict(value=['car'], is_hard=True),
                   activity_window=dict(start=dict(value='08:00', is_hard=False), end=dict(value='20:00', is_hard=False)),
                   meal_windows=[dict(type=m, start=a, end=z, duration_minutes=40, required=False)
                                 for m,a,z in [('breakfast','08:00','10:00'),('lunch','11:30','14:00'),('dinner','18:00','21:00')]])
        days.append(day)
    base['time_constraints']['days'] = days
    cases = {}
    for pace in ['relaxed', 'balanced', 'active']:
        p = deepcopy(base)
        for d in p['time_constraints']['days']: d['pace']['value'] = pace
        cases['pace_' + pace] = p
    p = deepcopy(base)
    p['must_visit_place_ids'] = ['market']
    cases['evening_market'] = p
    p = deepcopy(base)
    p['candidate_places'] = [c for c in p['candidate_places'] if c['place_id'] in {'park', 'food'}]
    cases['no_evening_venue'] = p
    p = deepcopy(base)
    for d in p['time_constraints']['days']:
        d['activity_window'] = dict(start=dict(value='09:00', is_hard=True), end=dict(value='17:00', is_hard=True))
        d['meal_windows'] = [m for m in d['meal_windows'] if m['type'] != 'dinner']
    cases['explicit_early_finish'] = p
    manifest = {'fixture_only': True, 'routing_provider': 'OSRM', 'cases': {}}
    for name, payload in cases.items():
        validated = PlanningInput.model_validate(payload).model_dump(mode='json')
        save(target / (name + '.json'), validated)
        manifest['cases'][name] = hashlib.sha256((target/(name+'.json')).read_bytes()).hexdigest()
    save(target / 'manifest.json', manifest)
    print(json.dumps({'prepared': len(cases), 'folder': str(target)}))


def run(root, phase, repeats):
    sources = root/'sources'
    manifest = json.loads((sources/'manifest.json').read_text(encoding='utf-8'))
    rows = []
    for name, expected in manifest['cases'].items():
        path = sources/(name+'.json')
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise SystemExit('Frozen input changed: ' + name)
        p = PlanningInput.model_validate_json(path.read_text(encoding='utf-8'))
        for repeat in range(repeats):
            folder = root/phase/name/f'run_{repeat+1:02}'
            if (folder/'metrics.json').exists():
                rows.append(json.loads((folder/'metrics.json').read_text(encoding='utf-8')))
                continue
            started = time.perf_counter()
            result = CPSATPlanningEngine().solve(p, artifacts=folder)
            elapsed = time.perf_counter()-started
            report = ItineraryValidator().check(result.itinerary, p, metrics=result.metrics)
            save(folder/'input.json', p.model_dump(mode='json'))
            save(folder/'validator.json', report.as_dict())
            row = dict(case=name, repeat=repeat+1, source_sha256=expected, status=result.native_status,
                wall_seconds=result.statistics['wall_time_seconds'], total_seconds=elapsed,
                validator_valid=report.validation.is_valid, metrics=result.metrics,
                days=[dict(day=d.day, first_start=d.activities[0].start_time if d.activities else None,
                           departure_time=getattr(d,'departure_time',None), return_time=d.return_time,
                           activities=len(d.activities), visits=sum(a.kind=='visit' for a in d.activities),
                           meals=[dict(role=a.meal_type,start=a.start_time,end=a.departure_time) for a in d.activities if a.meal_type],
                           hotel_events=[dict(kind=a.kind,start=a.start_time,end=a.departure_time) for a in d.activities if a.kind in {'check_in','check_out'}],
                           time_blocks=[b.model_dump(mode='json') for b in getattr(d,'time_blocks',[])]) for d in result.itinerary.days])
            save(folder/'metrics.json', row)
            rows.append(row)
        print(json.dumps({'phase':phase,'case':name,'completed':repeats}),flush=True)
    save(root/phase/'results.json', rows)
    compare(root, manifest)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--prepare',action='store_true')
    parser.add_argument('--phase',choices=['before','after'])
    parser.add_argument('--repeats',type=int,default=5)
    args=parser.parse_args()
    if args.prepare: prepare(args.root)
    elif args.phase: run(args.root,args.phase,args.repeats)
    else: parser.error('Use --prepare or --phase')
