"""Business artifacts and application graph snapshots; not a LangGraph checkpointer."""
from contextlib import contextmanager, nullcontext
from uuid import uuid4
from sqlalchemy import select
from app.db.models import (ClarificationRoundRecord, PendingItemRecord, SolverAttemptRecord,
    WorkflowErrorRecord, WorkflowArtifactRecord)
from shared.contracts import BudgetResult, PlaceCandidates
from app.repositories.workflows import OwnedRepository, RequestRepository
from app.repositories.artifacts import ArtifactRepository
from app.repositories.results import ResultRepository
from app.repositories.places import PlaceRepository
from ai.logging import log_execution
from shared.clarification_config import destination_question_allowed

TYPES = dict(request_parser='trip_request', destination_agent='destination_result',
    constraint_planner='time_constraints', place_agent='candidates', budget_module='costed_candidates',
    planning_input_builder='planning_input', planning_engine='itinerary', validator='validation_result')


class WorkflowPersistence(OwnedRepository):
    _tool_active = False
    _graph_active = False

    @contextmanager
    def tool_transaction(self):
        # Roll back partial tool writes before timeout/error conversion in ToolExecutor.
        if self._tool_active or self._graph_active:
            raise RuntimeError('A turn is already running on this session')
        with self.session.begin_nested():
            self._tool_active = True
            try:
                yield
            finally:
                self._tool_active = False

    @contextmanager
    def graph_transaction(self):
        """One atomic turn. Chat already owns a savepoint through answer acceptance."""
        if self._graph_active:
            raise RuntimeError('A graph is already running on this session')
        with nullcontext() if self._tool_active else self.session.begin_nested():
            self._graph_active = True
            try:
                yield
            finally:
                self._graph_active = False

    def _clarifications(self):
        from app.repositories.clarifications import ClarificationRepository
        return ClarificationRepository(self.session, self.user_id, defer_snapshot=self._graph_active)

    def configure_destination_limit(self, run, maximum):
        """The orchestrator supplies the current setting under the issuance lock."""
        repo = self._clarifications()
        with self.session.begin_nested():
            request = self.request(run.state.request_id, lock=True)
            request.max_destination_rounds = maximum
            episode = None
            if request.active_episode_id:
                row = repo._episode(request)
                row.max_destination_rounds = maximum
                episode = repo.contract(row)
            self.session.flush()
            if request.active_episode_id:
                repo._snapshot(request)
            elif not self._graph_active and request.graph_snapshot:
                from copy import deepcopy
                snapshot = deepcopy(request.graph_snapshot)
                snapshot['state']['max_destination_rounds'] = maximum
                request.graph_snapshot = snapshot
                self.session.flush()
            return episode

    def prepare_turn(self, request, previous, *, trip_id=None, request_id=None):
        from app.repositories.workflows import TripRepository
        if previous:
            row = self.request(previous.state.request_id, lock=True, snapshot=False)
            if row.status == 'completed':
                row.status = 'parsing'
                self.session.flush()
            log_execution(run_id=row.request_id, trip_id=row.trip_id, step='persistence.prepare_turn',
                event_type='database.workflow', phase='read_update', result={
                    'operation': 'resume_workflow', 'workflow_id': row.request_id,
                    'previous_status': previous.state.status, 'status_reset': row.status == 'parsing',
                    'previous_run': previous, 'request': request})
            return row.trip_id, row.request_id
        if request_id is None:
            if trip_id is None:
                trip_id = TripRepository(self.session, self.user_id).create(title=request.destination.city,
                    destination=request.destination.city, start_date=request.trip.start_date,
                    end_date=request.trip.end_date, budget=request.budget.amount, currency=request.budget.currency).trip_id
            request_id = RequestRepository(self.session, self.user_id).create(
                trip_id, schema_version=request.schema_version).request_id
        log_execution(run_id=request_id, trip_id=trip_id, step='persistence.prepare_turn',
            event_type='database.workflow', phase='created', result={
                'operation': 'create_workflow', 'workflow_id': request_id, 'trip_created': trip_id is not None,
                'request': request})
        return trip_id, request_id

    def ensure_episode(self, run, policy):
        repo = self._clarifications()
        row = self.request(run.state.request_id, lock=True, snapshot=False)
        if row.active_episode_id:
            episode = repo._episode(row)
            if episode.max_destination_rounds != run.state.max_destination_rounds:
                return self.configure_destination_limit(run, run.state.max_destination_rounds)
            return repo.contract(episode)
        RequestRepository(self.session, self.user_id).update_projection(run.state)
        return repo.start_episode(row.request_id, policy)

    def new_workflow_after_failed(self, previous, request):
        return self._clarifications().new_workflow_after_failed(
            previous.state.request_id, request.destination, raw_prompt=request.meta.raw_prompt,
            updated_request=request)

    def supersede_questions(self, run):
        self._clarifications().supersede_questions(run.state.request_id)

    def restart_completed_episode(self, run, request):
        from shared.contracts import SelectionPolicy
        repo = self._clarifications()
        if run.state.destination_episode and run.state.destination_episode.status == 'active':
            repo.close_episode(run.state.request_id, run.state.destination_episode.episode_id, status='completed')
        return repo.start_episode(run.state.request_id, SelectionPolicy.model_validate(
            request.destination.model_dump(include=set(SelectionPolicy.model_fields))))

    def refresh_episode(self, run):
        from app.repositories.clarifications import ClarificationRepository
        repo = ClarificationRepository(self.session, self.user_id)
        return repo.contract(repo.episode(run.state.request_id))

    def update_episode_policy(self, run, policy):
        # The graph already holds the workflow lock. The final canonical
        # comparison also guards against drift when there is no policy change.
        episode = run.state.destination_episode
        if self._graph_active and episode.status == 'active' and all(
                getattr(episode, key) == getattr(policy, key) for key in type(policy).model_fields):
            return episode
        return self._clarifications().update_policy(
            run.state.request_id, episode.episode_id, policy)

    def claim_final_resolve(self, run, operation_id):
        from app.repositories.clarifications import ClarificationRepository
        return ClarificationRepository(self.session, self.user_id).claim_final_resolve(
            run.state.request_id, run.state.destination_episode.episode_id, operation_id)

    def complete_final_resolve(self, run, operation_id, result):
        from app.repositories.clarifications import ClarificationRepository
        return ClarificationRepository(self.session, self.user_id).complete_final_resolve(
            run.state.request_id, run.state.destination_episode.episode_id, operation_id, result)

    def answer_question(self, run, answer):
        return self._clarifications().answer(run.state.request_id, answer)

    def issue_question(self, run, draft, trip_request, *, question_id=None):
        """Bind identity and persist issuance in one transaction.

        The repository row lock and trigger serialize competing issuers. Delivery
        retries reuse the open question ID; a new ID is never minted for them.
        """
        from ai.orchestration.clarification_questions import attach_identity
        from app.repositories.clarifications import conflict
        from shared.contracts import SelectionPolicy

        repo = self._clarifications()
        with self.session.begin_nested():
            request = self.request(run.state.request_id, lock=True, snapshot=not self._graph_active)
            if request.active_episode_id is None:
                # The graph factory owns the configured limits for a new run.
                RequestRepository(self.session, self.user_id).update_projection(run.state)
                repo.start_episode(request.request_id, SelectionPolicy.model_validate(
                    trip_request.destination.model_dump(include=set(SelectionPolicy.model_fields))))
            episode_row = repo._episode(request)
            episode = repo.contract(episode_row)
            open_questions = repo._questions(request, open_only=True)
            if open_questions:
                existing = open_questions[0]
                if question_id is not None and existing.question_id == question_id and (
                        existing.question, existing.fields, existing.items, existing.kind, existing.options,
                        existing.constraint_proposal) == (
                        draft.question, draft.fields, draft.items, draft.kind, draft.options,
                        draft.constraint_proposal):
                    return existing, episode, request.clarification_round
                conflict('An issued question is still open')
            counter = (episode.destination_round if draft.counter_group == 'destination'
                       else request.clarification_round)
            maximum = (episode.max_destination_rounds if draft.counter_group == 'destination'
                       else request.max_clarification_rounds)
            if not destination_question_allowed(draft.kind, counter, maximum):
                conflict('Question budget exhausted')
            issued = attach_identity(draft, question_id=question_id or uuid4(),
                episode_id=episode.episode_id, intent_snapshot=episode.selection_intent,
                round=counter + 1)
            issued = repo._issue_locked(request, episode_row, issued.require_actionable(),
                                        open_questions=open_questions)
            # _issue_locked refreshes the counters changed by the insert trigger.
            return issued, repo.contract(episode_row), request.clarification_round

    def save_graph(self, run):
        row = self.request(run.state.request_id, lock=True)
        if row.trip_id != run.state.trip_id or row.status != run.state.status:
            from shared.errors import ApplicationError
            raise ApplicationError('planning_input_inconsistent', 'Snapshot and persisted workflow differ; failed is terminal')
        if row.active_episode_id:
            self._validate_canonical(run, row)
        row.graph_snapshot = run.model_dump(mode="json")
        self._stage_links(run)
        self.session.flush()
        self._log_snapshot(run, row)

    def _stage_links(self, run):
        """Conversation persistence adds its links to the same flush."""

    def _log_snapshot(self, run, row):
        log_execution(run_id=run.state.request_id, trip_id=run.state.trip_id, step='persistence.save_graph',
            event_type='database.write', phase='flushed', result={'operation': 'graph_snapshot',
                'status': run.state.status, 'completed_steps': run.state.completed_steps,
                'graph_snapshot': row.graph_snapshot})

    def load_graph(self, request_id):
        return self._load_graph(self.request(request_id))

    def _load_graph(self, row):
        from ai.orchestration.graph_workflow import GraphRun
        from shared.errors import ApplicationError
        request_id = row.request_id
        if row.graph_snapshot is None:
            raise ApplicationError("not_found", "No graph snapshot; legacy sequential requests cannot resume as graphs")
        run = GraphRun.model_validate(row.graph_snapshot)
        if run.state.request_id != request_id or run.state.trip_id != row.trip_id or run.state.status != row.status:
            raise ApplicationError("planning_input_inconsistent", "Graph snapshot and request differ")
        if row.active_episode_id:
            self._validate_canonical(run, row)
        # Legacy snapshots can still contain questions for decisions now known
        # to be closed. Retire the entire wording, including grouped questions,
        # without refunding either counter or changing destination-agent choices.
        from ai.orchestration.clarification_questions import askable_fields
        collected = run.outputs.get('request_parser')
        if collected is not None and run.state.status == 'clarifying' and any(
                askable_fields(collected, question.kind, question.fields,
                    constraint_proposal=question.constraint_proposal,
                    parser=run.state.current_step == 'request_parser') != tuple(question.fields)
                for question in run.pending_questions):
            from ai.orchestration.workflow_state import StateMachine
            if row.active_episode_id:
                self.supersede_questions(run)
            StateMachine(run).update(status='parsing', pending_questions=[], pending_fields=[])
            run.route_provider, run.route_reason = 'request_parser', 'collection_state_migration'
            self.finish_graph(run)
        log_execution(run_id=request_id, trip_id=row.trip_id, step='persistence.load_graph',
            event_type='database.read', phase='completed', result={'operation': 'graph_snapshot',
                'workflow_id': request_id, 'status': row.status, 'has_active_episode': bool(row.active_episode_id),
                'graph_snapshot': row.graph_snapshot, 'run': run})
        return run

    def _validate_canonical(self, run, request):
        from app.repositories.clarifications import ClarificationRepository, conflict
        repo = ClarificationRepository(self.session, self.user_id)
        episode, questions, answers = repo._canonical(request)
        if run.state.destination_episode != episode or run.state.clarification_round != request.clarification_round:
            conflict('Snapshot differs from persisted canonical budget/episode')
        if run.pending_questions != questions:
            conflict('Snapshot differs from issued question snapshot')
        fields = list(dict.fromkeys(f for q in run.pending_questions for f in q.fields))
        if run.state.pending_fields != fields or (fields and run.state.status != 'clarifying'):
            conflict('Snapshot pending state differs from issued questions')
        canonical_answers = [a for a in run.answers_history if a.question_id is not None]
        if canonical_answers != answers:
            conflict('Snapshot differs from persisted canonical answers')

    def save(self, run, step, value, artifact_id):
        # A node is atomic even when Python mapping raises before DB commit.
        try:
            with self.session.begin_nested():
                self._save(run, step, value, artifact_id)
            log_execution(run_id=run.state.request_id, trip_id=run.state.trip_id, step='persistence.save',
                event_type='database.write', phase='savepoint_committed', result={'operation': 'artifact_save',
                    'node': step, 'artifact_id': artifact_id, 'artifact_type': TYPES[step],
                    'artifact_value': value, 'run_state': run.state})
        except Exception as exc:
            log_execution(run_id=run.state.request_id, trip_id=run.state.trip_id, step='persistence.save',
                event_type='database.write', phase='savepoint_rolled_back',
                result={'operation': 'artifact_save', 'node': step}, error=exc)
            raise

    def _save(self, run, step, value, artifact_id):
        request_id = run.state.request_id
        if step == 'place_agent':
            PlaceRepository(self.session, self.user_id).save_candidates(request_id, value)
        if step == 'budget_module' and isinstance(value, BudgetResult):
            PlaceRepository(self.session, self.user_id).save_costs(request_id, value)
        payload = (PlaceCandidates(places=value, recommendation=run.recommendation_report)
                   if step == 'place_agent' else value)
        artifact = ArtifactRepository(self.session, self.user_id).add(
            request_id, TYPES[step], payload, artifact_id=artifact_id)
        results = ResultRepository(self.session, self.user_id)
        if step == 'planning_engine':
            results.itinerary(request_id, artifact, value, len(run.attempts) + 1)
        if step == 'validator':
            results.validation(request_id, artifact, run.state.artifacts.itinerary_id, value)

    def finish_graph(self, run):
        """Stage projection, snapshot, attempts and chat links at one graph exit."""
        self._persist(run, snapshot=True)

    def sync(self, run):
        """Projection-only entry for the sequential WorkflowRun contract."""
        self._persist(run, snapshot=False)

    def _persist(self, run, *, snapshot):
        in_graph = self._graph_active
        try:
            with nullcontext() if in_graph else self.session.begin_nested():
                row = self._sync(run, snapshot=snapshot)
                if snapshot:
                    self._log_snapshot(run, row)
            log_execution(run_id=run.state.request_id, trip_id=run.state.trip_id, step='persistence.sync',
                event_type='database.write', phase='flushed' if in_graph else 'savepoint_committed',
                result={'operation': 'workflow_sync', 'includes_snapshot': snapshot,
                    'status': run.state.status, 'attempts': len(run.attempts), 'errors': len(run.errors),
                    'pending_questions': len(run.pending_questions), 'run': run})
        except Exception as exc:
            log_execution(run_id=run.state.request_id, trip_id=run.state.trip_id, step='persistence.sync',
                event_type='database.write', phase='failed' if in_graph else 'savepoint_rolled_back',
                result={'operation': 'workflow_sync'}, error=exc)
            raise

    def _sync(self, run, *, snapshot):
        # Close the episode before the workflow becomes immutable/terminal.
        if run.state.status in {'completed', 'failed'} and run.state.destination_episode:
            from ai.orchestration.workflow_state import StateMachine
            repo = self._clarifications()
            episode = repo.contract(repo.episode(run.state.request_id))
            if episode.status == 'active':
                episode = repo.close_episode(run.state.request_id, episode.episode_id,
                                             status=run.state.status, defer_projection=True)
                StateMachine(run).update(destination_episode=episode, pending_questions=[], pending_fields=[])
        # The database freezes a failed workflow. Its final snapshot, counters
        # and status must be written in the same UPDATE, even on a resumed turn.
        include = snapshot or (run.state.status == 'failed' and hasattr(run, 'outputs'))
        payload = run.model_dump(mode='json') if include else None
        row = RequestRepository(self.session, self.user_id).update_projection(run.state, graph_snapshot=payload)
        if run.state.destination_episode:
            self._validate_canonical(run, row)
        else:
            self._sync_legacy_questions(run)
        self._sync_attempts_errors(run)
        if snapshot:
            self._stage_links(run)
        self.session.flush()
        return row

    def _sync_legacy_questions(self, run):
        request_id = run.state.request_id
        if any(q.status != 'legacy' for q in run.pending_questions) or any(a.question_id for a in run.answers_history):
            raise ValueError('Canonical questions require explicit issuance and episode ownership')
        rounds = {(r.kind, r.round): r for r in self.session.scalars(select(ClarificationRoundRecord).where(
            ClarificationRoundRecord.request_id == request_id))}
        question_kinds = {question.kind for question in run.pending_questions}
        if len(question_kinds) > 1:
            raise ValueError('A clarification batch must have one question kind')
        question_kind = next(iter(question_kinds), 'trip_request')
        question_round = (run.state.destination_round if question_kind in {'destination_choice', 'destination_info'}
                          else run.state.clarification_round)
        round_key = (question_kind, question_round)
        if run.state.status == 'clarifying' and round_key not in rounds:
            row = ClarificationRoundRecord(id=uuid4(), request_id=request_id,
                kind=question_kind, round=question_round, asked_fields=run.state.pending_fields,
                question=' '.join(q.question for q in run.pending_questions))
            self.session.add(row)
            rounds[(row.kind, row.round)] = row
        for answer in run.answers_history:
            row = rounds[(answer.kind, answer.round)]
            row.answer_raw = answer.answer_raw
            row.resolved_fields = answer.resolved_fields
            row.declared_unknown_fields = answer.declared_unknown_fields
        pending = list(self.session.scalars(select(PendingItemRecord).where(
            PendingItemRecord.request_id == request_id)))
        unknown = {f for a in run.answers_history for f in a.declared_unknown_fields}
        for row in pending:
            row.status = 'open' if row.field_path in run.state.pending_fields else 'unknown' if row.field_path in unknown else 'resolved'
        for question in run.pending_questions:
            for field in question.fields:
                if not any(p.field_path == field for p in pending):
                    row = PendingItemRecord(id=uuid4(), request_id=request_id,
                        field_path=field, question=question.question, status='open')
                    self.session.add(row)
                    pending.append(row)
    def _sync_attempts_errors(self, run):
        request_id = run.state.request_id
        stored_attempts = set(self.session.scalars(select(SolverAttemptRecord.attempt_no).where(
            SolverAttemptRecord.request_id == request_id))) if run.attempts else set()
        for attempt in run.attempts:
            if attempt.attempt not in stored_attempts:
                self.session.add(SolverAttemptRecord(id=uuid4(), request_id=request_id,
                    attempt_no=attempt.attempt, **attempt.model_dump(exclude={'attempt'})))
        # Count only the prefix already persisted; request-level lock serializes writers.
        stored_errors = list(self.session.scalars(select(WorkflowErrorRecord).where(
            WorkflowErrorRecord.request_id == request_id))) if run.errors else []
        for error in run.errors[len(stored_errors):]:
            self.session.add(WorkflowErrorRecord(id=uuid4(), request_id=request_id, **error.model_dump()))

    def load(self, request_id):
        from shared.contracts import WorkflowState, ArtifactReferences, AnswerHistory, Attempt, WorkflowError
        from ai.orchestration.workflow_state import WorkflowRun, STEPS, REFS
        request = self.request(request_id, lock=True)
        episode = None
        canonical_questions = []
        canonical_answers = []
        if request.active_episode_id:
            from app.repositories.clarifications import ClarificationRepository
            canonical = ClarificationRepository(self.session, self.user_id)
            episode = canonical.contract(canonical.episode(request_id))
            canonical_questions = canonical.questions(request_id, open_only=True)
            canonical_answers = canonical.answers(request_id)
        artifacts = list(self.session.scalars(select(WorkflowArtifactRecord).where(
            WorkflowArtifactRecord.request_id == request_id)))
        latest = {a.artifact_type: a.artifact_id for a in artifacts if a.is_latest}
        refs = {ref: latest[TYPES[step]] for step, ref in zip(STEPS, REFS)
                if ref and TYPES[step] in latest}
        pending = list(self.session.scalars(select(PendingItemRecord).where(
            PendingItemRecord.request_id == request_id, PendingItemRecord.status == 'open')))
        rounds = list(self.session.scalars(select(ClarificationRoundRecord).where(
            ClarificationRoundRecord.request_id == request_id).order_by(
                ClarificationRoundRecord.kind, ClarificationRoundRecord.round)))
        open_round_kinds = {round_.kind for round_ in rounds if round_.answer_raw is None}
        if pending and len(open_round_kinds) > 1:
            raise ValueError('Open pending items map to multiple clarification kinds')
        pending_kind = next(iter(open_round_kinds), 'trip_request')
        run = WorkflowRun(state=WorkflowState(request_id=request_id, trip_id=request.trip_id,
            schema_version=request.schema_version, status=request.status, current_step=request.current_step,
            completed_steps=[step for step in STEPS if step in TYPES and TYPES[step] in latest],
            artifacts=ArtifactReferences(**refs), clarification_round=request.clarification_round,
            max_clarification_rounds=request.max_clarification_rounds, destination_round=request.destination_round,
            max_destination_rounds=request.max_destination_rounds, destination_episode=episode,
            retry_count=request.retry_count, pending_fields=(list(dict.fromkeys(f for q in canonical_questions for f in q.fields))
                if episode else [p.field_path for p in pending])),
            artifacts={a.artifact_id: a.payload for a in artifacts},
            pending_questions=(canonical_questions if episode else
                [dict(question=p.question, fields=[p.field_path], kind=pending_kind) for p in pending]),
            answers_history=[AnswerHistory(round=r.round, kind=r.kind, asked_fields=r.asked_fields, question=r.question,
                answer_raw=r.answer_raw, resolved_fields=r.resolved_fields or [],
                declared_unknown_fields=r.declared_unknown_fields or []) for r in rounds if r.answer_raw is not None] + canonical_answers)
        run.attempts = [Attempt(attempt=a.attempt_no, step=a.step, random_seed=a.random_seed,
            time_limit_seconds=a.time_limit_seconds, result=a.result, violations=a.violations,
            itinerary_id=a.itinerary_id, validation_result_id=a.validation_result_id)
            for a in self.session.scalars(select(SolverAttemptRecord).where(
                SolverAttemptRecord.request_id == request_id).order_by(SolverAttemptRecord.attempt_no))]
        run.errors = [WorkflowError(step=e.step, code=e.code, message=e.message, retryable=e.retryable)
            for e in self.session.scalars(select(WorkflowErrorRecord).where(
                WorkflowErrorRecord.request_id == request_id).order_by(WorkflowErrorRecord.created_at))]
        return run
