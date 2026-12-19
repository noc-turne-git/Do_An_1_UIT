from uuid import UUID, uuid4
from sqlalchemy import String, and_, or_, select
from app.db.models import ArtifactRecord, SolverAttemptRecord, TripRecord, ValidationResultRecord, WorkflowRequestRecord
from shared.contracts import Contract
from app.repositories.workflows import OwnedRepository


class ArtifactRepository(OwnedRepository):
    """Append-only API. Caller owns the transaction; no implicit commits.

    Database also rejects UPDATE/DELETE so a stored result ID stays immutable.
    """

    def add(self, request_id: UUID, artifact_type: str, payload: Contract,
            *, artifact_id: UUID | None = None) -> ArtifactRecord:
        self.request(request_id, lock=True, snapshot=False)
        latest = self.session.scalar(select(ArtifactRecord).where(
            ArtifactRecord.request_id == request_id, ArtifactRecord.artifact_type == artifact_type,
            ArtifactRecord.is_latest.is_(True)).execution_options(populate_existing=True))
        record = ArtifactRecord(artifact_id=artifact_id or uuid4(), request_id=request_id,
                                artifact_type=artifact_type, is_latest=True,
                                parent_artifact_id=latest.artifact_id if latest else None,
                                schema_version=payload.schema_version,
                                payload=payload.model_dump(mode="json"))
        self.session.add(record)
        self.session.flush()
        if latest is not None:
            # Canonical INSERT trigger retired this marker; refresh ORM state lazily.
            self.session.expire(latest)
        return record

    def get(self, artifact_id: UUID) -> ArtifactRecord | None:
        return self.session.scalar(select(ArtifactRecord)
            .join(WorkflowRequestRecord, ArtifactRecord.request_id == WorkflowRequestRecord.request_id)
            .join(TripRecord, WorkflowRequestRecord.trip_id == TripRecord.trip_id)
            .where(ArtifactRecord.artifact_id == artifact_id, TripRecord.user_id == self.user_id))

    def latest(self, request_id: UUID, artifact_type: str) -> ArtifactRecord | None:
        self.request(request_id)
        return self.session.scalar(select(ArtifactRecord).where(
            ArtifactRecord.request_id == request_id, ArtifactRecord.artifact_type == artifact_type,
            ArtifactRecord.is_latest.is_(True)))

    def latest_itinerary_for_trip(self, trip_id: UUID) -> ArtifactRecord | None:
        self.trip(trip_id)
        return self.session.scalar(select(ArtifactRecord)
            .join(WorkflowRequestRecord, ArtifactRecord.request_id == WorkflowRequestRecord.request_id)
            .where(WorkflowRequestRecord.trip_id == trip_id,
                   # Never publish an unsuccessful solver attempt. Historical
                   # imported itineraries have no GraphRun snapshot.
                   (WorkflowRequestRecord.graph_snapshot.is_(None) |
                    (WorkflowRequestRecord.status == 'completed')),
                   ArtifactRecord.payload['status'].astext == 'feasible',
                   ArtifactRecord.artifact_type == 'itinerary', ArtifactRecord.is_latest.is_(True))
            .order_by(ArtifactRecord.created_at.desc(), ArtifactRecord.artifact_id.desc())
            .limit(1))

    def accepted_itinerary_for_trip(self, trip_id: UUID, *, artifact_id: UUID | None = None):
        self.trip(trip_id)
        workflow = WorkflowRequestRecord
        snapshot = workflow.graph_snapshot
        refs = snapshot["state"]["artifacts"]
        validation = ValidationResultRecord
        attempt = SolverAttemptRecord
        accepted_attempt = select(attempt.id).where(
            attempt.request_id == validation.request_id,
            attempt.itinerary_id == validation.itinerary_id,
            attempt.validation_result_id == validation.validation_result_id,
            attempt.result == "accepted",
        ).exists()
        accepted = select(validation.validation_result_id).where(
            validation.request_id == workflow.request_id,
            validation.itinerary_id == ArtifactRecord.artifact_id,
            validation.is_valid.is_(True),
            validation.suggested_action == "accept",
            or_(accepted_attempt,
                and_(workflow.status == "completed", snapshot["final_result"].astext.is_not(None),
                     ArtifactRecord.artifact_id.cast(String) == refs["itinerary_id"].astext,
                     validation.validation_result_id.cast(String) == refs["validation_result_id"].astext)),
        ).exists()
        return self.session.execute(select(ArtifactRecord, snapshot)
            .join(workflow, ArtifactRecord.request_id == workflow.request_id)
            .where(workflow.trip_id == trip_id, ArtifactRecord.artifact_type == "itinerary",
                   ArtifactRecord.artifact_id == artifact_id if artifact_id is not None else True,
                   or_(
                       and_(snapshot.is_(None), workflow.active_episode_id.is_(None),
                            workflow.status.in_(("parsing", "completed")), ArtifactRecord.is_latest.is_(True),
                            ArtifactRecord.payload["status"].astext == "feasible"),
                       accepted,
                   ))
            .order_by(ArtifactRecord.created_at.desc(), ArtifactRecord.artifact_id.desc())
            .limit(1)).one_or_none()
