"""Exercise the catalog-backed graph through its PlanningHandoff checkpoint."""
import argparse
import asyncio
import json
from collections import defaultdict
from datetime import date
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from ai.interface import GraphRun, build_orchestrator, run_turn
from ai.logging import configure_ai_logging, runtime_trace, trace_paths
from app.core.config import Settings
from app.db.session import Database
from app.services.budget import build_budget_agent
from verify_agent_c import EXPECTED_BUDGETS, PROMPTS, ObservedCatalog, collect_trace, provider_blocked, verify


CASES = dict(zip((f"LIVE{n:02d}" for n in range(1, 9)), (
    "normal", "dalat", "dalat_high", "da_nang", "optional_estimate", "must_visit_budget", "hue", "shortage",
)))
CASES['LIVE09'] = 'budget_edit'
PROMPTS["normal"] = (
    "Lên lịch đi Huế ngày 22/12/2026 từ 09:00 đến 18:00, 2 người lớn, 0 trẻ em, "
    "đi taxi, nhịp vừa phải. Ngân sách 1.200.000 VND mỗi người cho ăn uống, vé tham quan và đi lại. "
    "Thích bảo tàng và ẩm thực Huế, muốn ăn trưa. Múi giờ Asia/Ho_Chi_Minh."
)
PROMPTS["shortage"] = PROMPTS["dalat"].replace("Muốn ăn trưa và ghé quán cà phê.",
    "Muốn ăn trưa và nhất định ghé một quán cà phê vào buổi chiều.")
PROMPTS['budget_edit'] = (
    'Tăng ngân sách chuyến Đà Lạt lên 4.000.000 VND tổng cho cả hai người, '
    'vẫn chỉ gồm ăn uống và vé tham quan. Giữ nguyên các yêu cầu khác.'
)
STEPS = ('request_parser', 'destination_agent', 'constraint_planner', 'place_agent',
         'budget_module', 'planning_input_builder')


def ranking(handoff):
    evaluations = {item.place_id: item for item in handoff.budget_evaluation.places}
    pools = defaultdict(list)
    for item in handoff.scores:
        evaluation = evaluations[item.place_id]
        for result in item.ratings:
            rating = next(rating for rating in evaluation.ratings if rating.role == result.role)
            row = result.model_dump(mode="json") | dict(
                place_id=item.place_id, name=evaluation.candidate.name, group=item.group,
                normalized_place_score=item.normalized_place_score, place_score=evaluation.place_score,
                budget_score=rating.budget_score, budget_rank=rating.budget_rank, budget_status=rating.budget_status,
                price_min=evaluation.price_min, price_max=evaluation.price_max, price_unit=evaluation.price_unit,
                price_status=evaluation.price_status, confidence=evaluation.confidence,
                price_origin=("llm_estimate" if evaluation.price_estimation_evidence else
                              "unknown" if evaluation.price_status == "UNKNOWN" else "direct"),
                must_visit=evaluation.must_visit, warnings=evaluation.warnings,
            )
            if row['final_score'] is not None:
                assert isclose(row['final_score'], .6 * row['normalized_place_score'] + .4 * row['budget_score'])
            elif rating.budget_score is not None and evaluation.place_score is not None:
                assert evaluation.price_status == 'UNKNOWN'
            pools[item.group, result.role].append(row)
    for rows in pools.values():
        for rank, row in enumerate(sorted((r for r in rows if r['place_score'] is not None),
                                           key=lambda r: (-r['place_score'], r['place_id'])), 1):
            row['place_rank'] = rank
        scored = sorted((r for r in rows if r['final_score'] is not None),
                        key=lambda r: (-r['final_score'], r['place_id']))
        assert [r['final_rank'] for r in scored] == list(range(1, len(scored) + 1))
        rows.sort(key=lambda r: (r['final_rank'] is None, r['final_rank'] or 0, r['place_id']))
    return [row for _, rows in sorted(pools.items()) for row in rows]


async def run_case(case_id, args, catalog, settings):
    case = CASES[case_id]
    report = dict(id=case_id, case=case, input_text=PROMPTS[case], status='FAIL', transaction_read_only='on')
    conversation = f'planning-handoff-{case_id}-{uuid4()}'
    graph = build_orchestrator(settings, place_catalog=catalog, budget_agent=build_budget_agent(settings, catalog=catalog))
    before = len(catalog.semantic_queries)
    stage = 'graph'
    try:
        previous = None
        if case == 'budget_edit':
            seed_conversation = f'{conversation}-seed'
            seed = await run_turn(settings, graph=graph, content=PROMPTS['dalat'],
                                  current_date=date(2026, 12, 12), conversation_id=seed_conversation)
            assert seed.run and 'planning_input_builder' in seed.run.outputs, 'initial_handoff_not_reached'
            previous = GraphRun.model_validate_json(seed.run.model_dump_json())
            report['seed'] = dict(input_text=PROMPTS['dalat'], outputs=seed.run.model_dump(mode='json')['outputs'],
                state=seed.run.state.model_dump(mode='json'), semantic_queries=catalog.semantic_queries[:],
                telemetry=collect_trace(trace_paths(conversation_id=seed_conversation, root=args.trace_root)))
            before = len(catalog.semantic_queries)
        turn = await run_turn(settings, graph=graph, content=PROMPTS[case], current_date=date(2026, 12, 12),
                              conversation_id=conversation, previous=previous)
        run = turn.run
        if run is None or turn.error:
            report['error'] = turn.error or 'no_workflow'
            if turn.request:
                report['parsed_request'] = turn.request.model_dump(mode='json')
            return report
        report['trace'] = dict(run_id=turn.diagnostic_run_id, workflow_id=str(run.state.request_id),
                               state=run.state.model_dump(mode='json'), history=run.history)
        report['outputs'] = run.model_dump(mode='json')['outputs']
        report['errors'] = [error.model_dump(mode='json') for error in run.errors]
        report['questions'] = [question.model_dump(mode='json') for question in run.pending_questions]
        stage = 'verification'
        assert tuple(run.outputs) == STEPS, 'handoff_checkpoint_not_reached'
        assert tuple(event['step'] for event in run.history if event['event'] == 'node') == STEPS * (2 if previous else 1)
        assert run.final_result is None and not run.attempts and not run.errors
        assert GraphRun.model_validate_json(run.model_dump_json()) == run
        evaluation = run.outputs['budget_module']
        handoff = run.outputs['planning_input_builder']
        upstream = graph._budget_input(run, run.outputs)
        assert handoff.budget_evaluation == evaluation
        assert all(p.data_quality.source == 'places_db' for p in upstream.places)
        assert evaluation.llm_calls['budget_preferences'] == evaluation.llm_calls['spending_strategy'] == 1
        assert not any(w.endswith('_fallback') or w.startswith(('budget_preferences:', 'spending_strategy:',
                                                                'price_estimation:'))
                       for w in evaluation.trip_budget.warnings), 'agent_c_provider_fallback'
        report['ranking'] = ranking(handoff)
        if case in EXPECTED_BUDGETS:
            verify(upstream, evaluation, case)
        if previous:
            verify(upstream, evaluation, 'dalat_high')
            assert run.state.request_id == previous.state.request_id
            assert run.outputs['request_parser'].trip == previous.outputs['request_parser'].trip
            for field in ('candidates_id', 'costed_candidates_id', 'planning_input_id'):
                old = getattr(previous.state.artifacts, field)
                assert old != getattr(run.state.artifacts, field) and previous.artifacts[old] == run.artifacts[old]
        if case == 'normal':
            assert any(row['final_rank'] for row in report['ranking']), 'no_ranked_candidates'
        if case == 'shortage':
            assert 'missing_candidates_for_role:cafe' in handoff.warnings + handoff.blockers, 'cafe_shortage_not_observed'
        if case == 'hue':
            shared = [p for p in evaluation.places if p.must_visit and p.shared_product_key]
            assert len(shared) == 2
            if all(p.price_status == 'UNKNOWN' and not p.shared_cost_key for p in shared):
                assert evaluation.trip_budget.known_must_visit_min_per_person == 0
            else:
                assert shared[0].shared_cost_key == shared[1].shared_cost_key is not None
        report['status'] = 'PASS'
    except OperationalError as exc:
        report.update(status='BLOCKED', stage=stage, blocker=connection_problem(exc))
    except Exception as exc:
        report.update(stage=stage, error=(str(exc) or 'assertion_failed') if isinstance(exc, AssertionError)
                      else type(exc).__name__)
    finally:
        report['semantic_queries'] = catalog.semantic_queries[before:]
        report['telemetry'] = collect_trace(trace_paths(conversation_id=conversation, root=args.trace_root))
        recommendation = (report.get('outputs', {}).get('budget_module', {}).get('recommendation_report') or {})
        provider_evidence = [report.get('errors'), report.get('error'), report['telemetry']['llm_errors']]
        if not report['semantic_queries'] and 'embedding_fallback' in recommendation.get('warnings', []):
            report.update(status='BLOCKED', blocker='embedding_provider_fallback_without_vector_search')
        elif provider_blocked(provider_evidence):
            report.update(status='BLOCKED', blocker='provider_unavailable')
        if report['status'] == 'PASS':
            calls = report['telemetry']['llm_calls']
            if not report['semantic_queries'] or not all(calls.get(key) for key in ('llm_orchestrator', 'agent_b', 'agent_c')):
                report.update(status='FAIL', error='real_provider_calls_not_verified')
            elif calls.get('score_aggregation'):
                report.update(status='FAIL', error='score_aggregation_called_llm')
    return report


def connection_problem(exc):
    reason = str(exc.orig).casefold()
    return next((label for message, label in (
        ('could not translate host', 'dns'), ('permission denied', 'network_permission'),
        ('password authentication failed', 'authentication'), ('timeout', 'timeout'),
        ('timed out', 'timeout'), ('connection refused', 'connection_refused'),
        ('network is unreachable', 'network_unreachable'), ('10013', 'network_permission'),
    ) if message in reason), 'postgres_connection_failure')


async def main(args):
    cases = args.case or list(CASES)
    db = None
    blocker = None
    try:
        settings = Settings(place_recommendation_enabled=True, places_response_cache=False,
                            llm_timeout_seconds=args.llm_timeout)
        if settings.llm_provider != 'openai':
            blocker = 'live_llm_not_configured'
        else:
            db = Database(settings)
            engine = db.engine.execution_options(postgresql_readonly=True)
            with engine.connect() as connection:
                if connection.execute(text('SHOW transaction_read_only')).scalar_one() != 'on':
                    blocker = 'read_only_not_verified'
    except OperationalError as exc:
        blocker = connection_problem(exc)
    except Exception as exc:
        blocker = type(exc).__name__

    statuses = []
    try:
        with TemporaryDirectory(prefix='trace-', dir=args.output_dir) as trace_dir:
            args.trace_root = Path(trace_dir)
            configure_ai_logging(args.trace_root)
            with runtime_trace(enabled=True):
                for case_id in cases:
                    report = (dict(id=case_id, case=CASES[case_id], input_text=PROMPTS[CASES[case_id]],
                                   status='BLOCKED', stage='preflight', blocker=blocker, transaction_read_only=None)
                              if blocker else await run_case(case_id, args, ObservedCatalog(engine), settings))
                    path = args.output_dir / f'orchestrator_{case_id.lower()}_2026-12-12.json'
                    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
                    print(case_id, report['status'], report.get('blocker') or report.get('error') or '', flush=True)
                    statuses.append(report['status'])
    finally:
        if db is not None:
            db.dispose()
    return 1 if 'FAIL' in statuses else 2 if 'BLOCKED' in statuses else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', action='append', choices=list(CASES))
    parser.add_argument('--llm-timeout', type=float, default=90)
    parser.add_argument('--output-dir', type=Path, default=Path('agent_results'))
    raise SystemExit(asyncio.run(main(parser.parse_args())))
