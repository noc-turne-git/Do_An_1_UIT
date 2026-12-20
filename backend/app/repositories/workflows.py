"""Owner checks are mandatory: admin DB connections bypass RLS.

user_id must come from verified authentication. Caller owns the transaction.
"""
from uuid import UUID, uuid4
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer
from shared.errors import ApplicationError
from app.db.models import TripRecord, WorkflowRequestRecord


def try_chat_turn_lock(executor, conversation_id):
    # The two-integer advisory lock namespace is separate from the existing
    # bigint input-id and Google usage locks.
    high = int.from_bytes(conversation_id.bytes[:4], 'big', signed=True)
    low = int.from_bytes(conversation_id.bytes[4:8], 'big', signed=True)
    return executor.scalar(select(func.pg_try_advisory_xact_lock(high, low)))


class OwnedRepository:
    def __init__(self, session: Session, user_id: UUID):
        self.session = session
        self.user_id = UUID(str(user_id))

    def trip(self, trip_id: UUID) -> TripRecord:
        row = self.session.scalar(select(TripRecord).where(
            TripRecord.trip_id == trip_id, TripRecord.user_id == self.user_id))
        if row is None:
            raise ApplicationError("not_found", "Trip not found")
        return row

    def request(self, request_id: UUID, *, lock: bool = False, snapshot: bool = True, share: bool = False) -> WorkflowRequestRecord:
        query = select(WorkflowRequestRecord).join(TripRecord).where(
            WorkflowRequestRecord.request_id == request_id, TripRecord.user_id == self.user_id)
        if not snapshot:
            query = query.options(defer(WorkflowRequestRecord.graph_snapshot))
        if lock or share:
            query = query.with_for_update(of=WorkflowRequestRecord, read=share).execution_options(populate_existing=True)
        row = self.session.scalar(query)
        if row is None:
            raise ApplicationError("not_found", "Request not found")
        return row


class TripRepository(OwnedRepository):
    def create(self, *, title: str | None = None, trip_id: UUID | None = None, **fields) -> TripRecord:
        row = TripRecord(trip_id=trip_id or uuid4(), user_id=self.user_id, title=title, **fields)
        self.session.add(row)
        self.session.flush()
        return row

    def get(self, trip_id: UUID) -> TripRecord:
        return self.trip(trip_id)


class RequestRepository(OwnedRepository):
    def create(self, trip_id: UUID, *, schema_version: str = "1.0") -> WorkflowRequestRecord:
        self.trip(trip_id)
        row = WorkflowRequestRecord(request_id=uuid4(), trip_id=trip_id, schema_version=schema_version)
        self.session.add(row)
        self.session.flush()
        return row

    def get(self, request_id: UUID) -> WorkflowRequestRecord:
        return self.request(request_id)

    def update_projection(self, state, *, graph_snapshot=None) -> WorkflowRequestRecord:
        row = self.request(state.request_id, lock=True, snapshot=False)
        if row.trip_id != state.trip_id:
            raise ApplicationError("planning_input_inconsistent", "Trip and request differ")
        if row.status == 'failed' and state.status != 'failed':
            raise ApplicationError('planning_input_inconsistent', 'Failed workflow is terminal')
        if state.status == 'failed' and row.status != 'failed':
            # The former checkpoint describes a resumable state. The database
            # allows the first terminal snapshot to be written after this update.
            row.graph_snapshot = None
        if row.active_episode_id:
            from app.repositories.clarifications import ClarificationRepository
            repo = ClarificationRepository(self.session, self.user_id)
            episode = repo.contract(repo._episode(row))
            if state.destination_episode != episode or state.clarification_round != row.clarification_round:
                raise ApplicationError('planning_input_inconsistent', 'Canonical state must match persisted episode and issuance budget')
        for field in ("status", "current_step", "clarification_round", "max_clarification_rounds",
                       "destination_round", "max_destination_rounds", "retry_count"):
            setattr(row, field, getattr(state, field))
        if graph_snapshot is not None:
            row.graph_snapshot = graph_snapshot
        self.session.flush()
        return row
