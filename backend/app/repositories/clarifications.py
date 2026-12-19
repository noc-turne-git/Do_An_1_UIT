"""Canonical persistence operations. Caller commits the enclosing transaction.

Graph/Chat adoption is deliberately separate: legacy sync never invents identity.
Historical final-resolve data remains readable but cannot authorize a decision.
"""
from copy import deepcopy
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by

from app.db.models import (DestinationEpisodeRecord, ClarificationQuestionRecord,
    ClarificationAnswerRecord)
from app.repositories.workflows import OwnedRepository, RequestRepository
from shared.contracts import (DestinationEpisode, SelectionPolicy, PendingQuestion,
    AnswerHistory, DestinationResult, Destination, TripRequest)
from shared.errors import ApplicationError
from shared.clarification_config import destination_question_allowed


def conflict(message):
    raise ApplicationError('planning_input_inconsistent', message)


class ClarificationRepository(OwnedRepository):
    def __init__(self, session, user_id, *, defer_snapshot=False):
        super().__init__(session, user_id)
        # Only a graph turn with an enclosing rollback boundary can defer this.
        self.defer_snapshot = defer_snapshot

    def episode(self, request_id, episode_id=None):
        return self._episode(self.request(request_id, snapshot=False), episode_id)

    def _lock_request(self, request_id):
        return self.request(request_id, lock=True, snapshot=not self.defer_snapshot)

    def _episode(self, request, episode_id=None):
        """Private reads take a workflow already authorized in the same transaction."""
        identifier = episode_id or request.active_episode_id
        row = self.session.scalar(select(DestinationEpisodeRecord).where(
            DestinationEpisodeRecord.request_id == request.request_id,
            DestinationEpisodeRecord.episode_id == identifier).execution_options(populate_existing=True))
        if row is None:
            conflict('No canonical episode; legacy snapshots are read-only for selection')
        return row

    def _canonical(self, request):
        """Read a consistent episode, open question and ordered answer history in one round trip."""
        q, a, ep = ClarificationQuestionRecord, ClarificationAnswerRecord, DestinationEpisodeRecord
        # clarification_questions_open_idx permits at most one open item per episode.
        pending = select(q.payload).where(q.request_id == request.request_id,
            q.episode_id == request.active_episode_id, q.status == 'open').scalar_subquery()
        history = select(func.jsonb_agg(aggregate_order_by(a.payload, a.created_at, a.answer_id))).where(
            a.request_id == request.request_id).scalar_subquery()
        row = self.session.execute(select(ep, pending, history).where(
            ep.request_id == request.request_id, ep.episode_id == request.active_episode_id
        ).execution_options(populate_existing=True)).one_or_none()
        if row is None:
            conflict('No canonical episode; legacy snapshots are read-only for selection')
        episode, question, answers = row
        return (self.contract(episode),
                [PendingQuestion.model_validate(question)] if question is not None else [],
                [AnswerHistory.model_validate(answer) for answer in answers or ()])

    @staticmethod
    def contract(row):
        return DestinationEpisode(episode_id=row.episode_id, request_id=row.request_id,
            status=row.status, destination_round=row.destination_round,
            max_destination_rounds=row.max_destination_rounds,
            final_resolve_status=row.final_resolve_status, final_resolve_id=row.final_resolve_id,
            final_resolve_result=row.final_resolve_result, **row.selection_policy)

    def _active(self, request, episode):
        if request.status in {'failed', 'completed'} or request.active_episode_id != episode.episode_id or episode.status != 'active':
            conflict('Stale or terminal workflow episode')

    def start_episode(self, request_id, policy: SelectionPolicy, *, episode_id=None):
        policy = SelectionPolicy.model_validate(policy.model_dump())
        with self.session.begin_nested():
            request = self._lock_request(request_id)
            if request.status == 'failed':
                conflict('Failed workflow requires a new workflow identity')
            identifier = episode_id or uuid4()
            existing = self.session.get(DestinationEpisodeRecord, identifier)
            if existing:
                if existing.request_id != request_id or existing.selection_policy != policy.model_dump(mode='json'):
                    conflict('Episode identity reused with different ownership or intent')
                return self.contract(existing)
            if request.active_episode_id:
                previous = self._episode(request)
                if previous.status == 'active':
                    conflict('Close the current episode before starting another')
            # Legacy adoption preserves its already-consumed budget. Later episodes
            # start at zero only after the previous episode was explicitly closed.
            consumed = request.destination_round if request.active_episode_id is None else 0
            value = DestinationEpisode(episode_id=identifier, request_id=request_id,
                destination_round=consumed, max_destination_rounds=request.max_destination_rounds,
                **policy.model_dump())
            row = DestinationEpisodeRecord(episode_id=identifier, request_id=request_id,
                destination_round=value.destination_round, max_destination_rounds=value.max_destination_rounds,
                selection_policy=policy.model_dump(mode='json'))
            self.session.add(row)
            self.session.flush()
            request.active_episode_id = identifier
            request.destination_round = consumed
            if request.status == 'completed':
                request.status = 'parsing'
            self.session.flush()
            self._snapshot(request)
            return self.contract(row)

    def questions(self, request_id, *, open_only=False):
        return self._questions(self.request(request_id, snapshot=False), open_only=open_only)

    def _questions(self, request, *, open_only=False):
        query = select(ClarificationQuestionRecord).where(ClarificationQuestionRecord.request_id == request.request_id)
        if open_only:
            query = query.where(ClarificationQuestionRecord.episode_id == request.active_episode_id,
                                ClarificationQuestionRecord.status == 'open')
        return [PendingQuestion.model_validate(r.payload) for r in self.session.scalars(
            query.order_by(ClarificationQuestionRecord.created_at, ClarificationQuestionRecord.question_id))]

    def answers(self, request_id):
        self.request(request_id, snapshot=False)
        query = select(ClarificationAnswerRecord).join(ClarificationQuestionRecord,
            ClarificationAnswerRecord.question_id == ClarificationQuestionRecord.question_id).where(
            ClarificationAnswerRecord.request_id == request_id).order_by(
                ClarificationAnswerRecord.created_at, ClarificationAnswerRecord.answer_id)
        return [AnswerHistory.model_validate(r.payload) for r in self.session.scalars(query)]

    def issue(self, request_id, question: PendingQuestion):
        question = question.require_actionable()
        with self.session.begin_nested():
            request = self._lock_request(request_id)
            episode = self._episode(request, question.episode_id)
            return self._issue_locked(request, episode, question)

    def _issue_locked(self, request, episode, question, *, open_questions=None):
        """Caller holds the authorized workflow lock and a savepoint."""
        request_id = request.request_id
        self._active(request, episode)
        existing = self.session.get(ClarificationQuestionRecord, question.question_id)
        if existing:
            original = dict(existing.payload, status='open')
            if existing.request_id != request_id or original != question.model_dump(mode='json'):
                conflict('Question ID retry has different content')
            return PendingQuestion.model_validate(existing.payload)
        if question.intent_snapshot != episode.selection_policy['selection_intent']:
            conflict('Question intent snapshot differs from episode')
        if episode.final_resolve_status != 'not_started' and not (
                question.kind == 'planning_interaction' and episode.final_resolve_status == 'completed'):
            conflict('Final resolve has already been claimed')
        if open_questions is None:
            open_questions = self._questions(request, open_only=True)
        if open_questions:
            conflict('An issued question is still open')
        consumed = episode.destination_round if question.counter_group == 'destination' else request.clarification_round
        maximum = episode.max_destination_rounds if question.counter_group == 'destination' else request.max_clarification_rounds
        if question.counter_group == 'planning_interaction':
            consumed, maximum = request.planning_question_round, 3
        if question.round != consumed + 1 or not destination_question_allowed(question.kind, consumed, maximum):
            conflict('Question round is stale or budget exhausted')
        self.session.add(ClarificationQuestionRecord(question_id=question.question_id,
            request_id=request_id, episode_id=question.episode_id, kind=question.kind,
            counter_group=question.counter_group, round=question.round, status='open',
            payload=question.model_dump(mode='json')))
        self.session.flush()  # DB trigger consumes the shared budget atomically.
        if self.defer_snapshot:
            # Refresh only what issue_canonical_question changed. The final
            # projection includes status alongside the new snapshot.
            if question.counter_group == 'destination':
                self.session.refresh(request, ['destination_round'])
                self.session.refresh(episode, ['destination_round'])
            elif question.counter_group == 'planning_interaction':
                self.session.refresh(request, ['planning_question_round'])
            else:
                self.session.refresh(request, ['clarification_round'])
        else:
            self.session.refresh(request)
            self.session.refresh(episode)
            request.status = 'clarifying'
            self.session.flush()
        self._snapshot(request)
        return question

    def rebind_planning_question(self, request_id, question_id, *, fingerprint, input_revision):
        with self.session.begin_nested():
            request = self.request(request_id, lock=True)
            row = self.session.get(ClarificationQuestionRecord, question_id, populate_existing=True)
            if (row is None or row.request_id != request_id or row.episode_id != request.active_episode_id
                    or row.status != 'open' or row.kind != 'planning_interaction'):
                conflict('No open planning question for workflow')
            interaction = row.payload['interaction']
            if (interaction['dependency_fingerprint'] != fingerprint
                    or interaction['input_revision'] > input_revision):
                conflict('Planning question evidence changed')
            row.payload = row.payload | {'interaction': interaction | {'input_revision': input_revision}}
            self.session.flush()
            return PendingQuestion.model_validate(row.payload)

    def answer(self, request_id, answer: AnswerHistory):
        answer = AnswerHistory.model_validate(answer.model_dump())
        with self.session.begin_nested():
            request = self._lock_request(request_id)
            episode = self._episode(request, answer.episode_id)
            self._active(request, episode)
            existing = self.session.scalar(select(ClarificationAnswerRecord).where(
                ClarificationAnswerRecord.question_id == answer.question_id))
            if existing:
                if existing.request_id != request_id or existing.payload != answer.model_dump(mode='json'):
                    conflict('Question already answered with different content/identity')
                return AnswerHistory.model_validate(existing.payload)
            row = self.session.get(ClarificationQuestionRecord, answer.question_id)
            if row is None or row.request_id != request_id:
                conflict('Unknown question for workflow')
            answer.validate_for(PendingQuestion.model_validate(row.payload))
            self.session.add(ClarificationAnswerRecord(answer_id=answer.answer_id,
                request_id=request_id, episode_id=answer.episode_id, question_id=answer.question_id,
                payload=answer.model_dump(mode='json')))
            self.session.flush()
            if self.defer_snapshot:
                self.session.expire(row)
                self.session.expire(request, ['status'])
            else:
                self.session.refresh(row)
                self.session.refresh(request)
            self._snapshot(request)
            return answer

    def close_episode(self, request_id, episode_id, *, status, defer_projection=False):
        if status not in {'completed', 'failed'}:
            raise ValueError('Episode closure must be terminal')
        with self.session.begin_nested():
            request = self._lock_request(request_id)
            episode = self._episode(request, episode_id)
            if episode.status == status:
                return self.contract(episode)
            self._active(request, episode)
            for row in self.session.scalars(select(ClarificationQuestionRecord).where(
                    ClarificationQuestionRecord.episode_id == episode_id, ClarificationQuestionRecord.status == 'open')):
                row.status = 'cancelled'
                row.payload = dict(row.payload, status='cancelled')
            episode.status = status
            self.session.flush()
            self._snapshot(request)
            if status == 'failed' and not defer_projection:
                request.status = 'failed'
                if request.graph_snapshot:
                    snapshot = deepcopy(request.graph_snapshot)
                    snapshot['state']['status'] = 'failed'
                    request.graph_snapshot = snapshot
                self.session.flush()
            return self.contract(episode)

    def claim_final_resolve(self, request_id, episode_id, operation_id):
        conflict('Question exhaustion no longer authorizes final destination resolution')

    def update_policy(self, request_id, episode_id, policy: SelectionPolicy):
        policy = SelectionPolicy.model_validate(policy.model_dump())
        with self.session.begin_nested():
            request = self._lock_request(request_id)
            episode = self._episode(request, episode_id)
            payload = policy.model_dump(mode='json')
            if payload == episode.selection_policy:
                return self.contract(episode)
            self._active(request, episode)
            if payload != episode.selection_policy:
                if self._questions(request, open_only=True):
                    conflict('Cannot change intent while a question or final resolve is open')
                episode.selection_policy = payload
                self.session.flush()
                self._snapshot(request)
            return self.contract(episode)

    def supersede_questions(self, request_id):
        with self.session.begin_nested():
            request = self._lock_request(request_id)
            self._active(request, self._episode(request))
            for row in self.session.scalars(select(ClarificationQuestionRecord).where(
                    ClarificationQuestionRecord.request_id == request_id,
                    ClarificationQuestionRecord.episode_id == request.active_episode_id,
                    ClarificationQuestionRecord.status == 'open')):
                row.status = 'superseded'
                row.payload = dict(row.payload, status='superseded')
            self.session.flush()
            self._snapshot(request)

    def complete_final_resolve(self, request_id, episode_id, operation_id, result: DestinationResult):
        conflict('Automatic destination defaults are no longer authorized')

    def _snapshot(self, request):
        if self.defer_snapshot or request.graph_snapshot is None:
            return
        snapshot = deepcopy(request.graph_snapshot)
        episode, questions, answers = self._canonical(request)
        snapshot['state'].update(status=request.status, clarification_round=request.clarification_round,
            destination_round=episode.destination_round, max_destination_rounds=episode.max_destination_rounds,
            destination_episode=episode.model_dump(mode='json'),
            pending_fields=list(dict.fromkeys(f for q in questions for f in q.fields)))
        snapshot['pending_questions'] = [q.model_dump(mode='json') for q in questions]
        legacy = [a for a in snapshot.get('answers_history', []) if not a.get('question_id')]
        snapshot['answers_history'] = legacy + [a.model_dump(mode='json') for a in answers]
        request.graph_snapshot = snapshot
        self.session.flush()

    def new_workflow_after_failed(self, request_id, destination: Destination, *, raw_prompt: str,
                                  updated_request: TripRequest | None = None):
        from app.repositories.artifacts import ArtifactRepository
        destination = Destination.model_validate(destination.model_dump())
        if destination.selection_intent != 'EXPLICIT' or destination.selection_authority != 'USER' or destination.selection_mode != 'explicit' or not destination.city or not destination.city.strip():
            conflict('A new explicit user destination is required')
        with self.session.begin_nested():
            old = self.request(request_id, lock=True, snapshot=False)
            if old.status != 'failed':
                conflict('Lifecycle B factory requires a failed workflow')
            artifacts = ArtifactRepository(self.session, self.user_id)
            seed = artifacts.latest(request_id, 'trip_request')
            if seed is None:
                conflict('No validated TripRequest available to seed the new workflow')
            from ai.orchestration.turns import seed_after_failed
            baseline = (TripRequest.model_validate(seed.payload) if updated_request is None
                        else TripRequest.model_validate(updated_request.model_dump()))
            value = seed_after_failed(baseline, destination, raw_prompt)
            new = RequestRepository(self.session, self.user_id).create(old.trip_id, schema_version=value.schema_version)
            policy = SelectionPolicy.model_validate(destination.model_dump(include=set(SelectionPolicy.model_fields)))
            episode = self.start_episode(new.request_id, policy)
            artifacts.add(new.request_id, 'trip_request', value)
            return new.request_id, episode, value
