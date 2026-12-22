"""Durable supplemental search claims. Caller owns each short transaction."""
from sqlalchemy import select

from ai.workflows.planning.dependency_invalidation import fingerprint
from ai.schemas.interaction_contracts import SupplementalSearchRequest, SupplementalSearchResult
from ai.workflows.planning.search_quota import SearchCharge, reserve_search
from app.db.models import SupplementalOperationRecord
from app.repositories.workflows import OwnedRepository
from shared.errors import ApplicationError


def _active(snapshot, batch):
    if not snapshot:
        return False
    interaction = snapshot.get("interaction") or {}
    state = snapshot["state"]
    refs = state["artifacts"]
    return (
        state["request_id"] == str(batch.workflow_id)
        and interaction.get("input_revision") == batch.input_revision
        and refs.get("candidates_id") == str(batch.pool_artifact_id)
        and refs.get("time_constraints_id") == str(batch.time_constraints_artifact_id)
        and all(refs.get("destination_result_id") == str(target.area.destination_artifact_id)
                for target in batch.targets)
    )


class SupplementalOperationRepository(OwnedRepository):
    def charges(self, workflow_id):
        self.request(workflow_id)
        rows = self.session.scalars(select(SupplementalOperationRecord).where(
            SupplementalOperationRecord.request_id == workflow_id,
        ).order_by(SupplementalOperationRecord.input_revision, SupplementalOperationRecord.operation_id))
        return [SearchCharge.model_validate(row.charge | {"operation_id": row.operation_id}) for row in rows]

    def claim(self, draft, limits, *, capability):
        request = self.request(draft.workflow_id, lock=True)
        signature = fingerprint((draft.time_constraints_artifact_id, sorted(draft.targets, key=lambda t: t.target_id)))
        query = select(SupplementalOperationRecord).where(
            SupplementalOperationRecord.request_id == draft.workflow_id,
        ).execution_options(populate_existing=True)
        records = list(self.session.scalars(query))
        previous = next((row for row in records if (
            row.input_revision, row.pool_artifact_id, row.signature
        ) == (draft.input_revision, draft.pool_artifact_id, signature)), None)
        if previous:
            return previous, False
        if not _active(request.graph_snapshot, draft):
            raise ApplicationError("stale_turn", "Supplemental search uses stale input artifacts")
        charge = reserve_search(limits, [SearchCharge.model_validate(row.charge) for row in records],
                                draft.input_revision, draft.targets, capability=capability)
        if charge is None:
            return None, False
        charge = charge.model_copy(update={"operation_id": draft.operation_id})
        payload = draft.model_dump(mode="json")
        payload["quota"] = charge.allowance.model_dump(mode="json")
        row = SupplementalOperationRecord(
            operation_id=draft.operation_id, request_id=draft.workflow_id,
            input_revision=draft.input_revision, pool_artifact_id=draft.pool_artifact_id,
            signature=signature, status="reserved", payload=payload, charge=charge.model_dump(mode="json"),
        )
        self.session.add(row)
        self.session.flush()
        return row, True

    def _locked(self, workflow_id, operation_id):
        request = self.request(workflow_id, lock=True)
        row = self.session.scalar(select(SupplementalOperationRecord).where(
            SupplementalOperationRecord.request_id == workflow_id,
            SupplementalOperationRecord.operation_id == operation_id,
        ).execution_options(populate_existing=True))
        if row is None:
            raise ApplicationError("not_found", "Supplemental operation not found")
        return request, row

    def start(self, workflow_id, operation_id):
        """Return the batch only to the caller with the right to dispatch it."""
        request, row = self._locked(workflow_id, operation_id)
        if row.status != "reserved":
            return None
        batch = SupplementalSearchRequest.model_validate(row.payload)
        if not _active(request.graph_snapshot, batch):
            row.status = "stale"
            row.charge = row.charge | {"state": "stale", "usage": {}}
            self.session.flush()
            return None
        row.status = "sending"
        self.session.flush()
        return batch

    def mark_ambiguous(self, workflow_id, operation_id, *, known_not_sent=False):
        _, row = self._locked(workflow_id, operation_id)
        if row.status != "sending":
            return row.status
        charge = SearchCharge.model_validate(row.charge)
        if known_not_sent and charge.technical_retries == 0:
            row.status = "reserved"
            row.charge = row.charge | {"technical_retries": 1}
        else:
            row.status = "reconciling"
            row.charge = row.charge | {"state": "reconciling"}
        self.session.flush()
        return row.status

    def finish(self, workflow_id, result: SupplementalSearchResult, *, activate):
        """Persist the receipt and apply an active delta in the same transaction."""
        with self.session.begin_nested():
            request, row = self._locked(workflow_id, result.operation_id)
            batch = SupplementalSearchRequest.model_validate(row.payload)
            result.validate_for(batch)
            dump = result.model_dump(mode="json")
            if row.result is not None:
                if row.result != dump:
                    raise ApplicationError("planning_input_inconsistent", "Operation result differs from its receipt")
                return row.status
            if row.status not in {"sending", "reconciling"}:
                raise ApplicationError("planning_input_inconsistent", "Operation was not dispatched")
            status = "committed" if _active(request.graph_snapshot, batch) else "stale"
            if status == "committed":
                activate(batch, result)
            row.result = dump
            row.status = status
            row.charge = row.charge | {"state": status, "usage": result.usage.model_dump(mode="json")}
            self.session.flush()
            return status
