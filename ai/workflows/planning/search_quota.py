"""Reserve supplemental work before dispatch and charge actual usage on settlement."""
from typing import Literal
from uuid import UUID

from pydantic import Field

from ai.schemas.interaction_contracts import SearchAllowance, SearchPurpose, SearchUsage
from shared.contracts import Minutes, Model, PositiveInt


class SearchLimits(Model):
    batches_per_revision: Minutes = 2
    batches_per_workflow: Minutes = 4
    targets_per_batch: PositiveInt = 3
    new_candidates_per_batch: PositiveInt = 20
    optional_batches: Minutes = 1
    supply_gap_batches_per_revision: Minutes = 1
    catalog_queries_per_workflow: Minutes = 12
    provider_attempts_per_workflow: Minutes = 12
    llm_attempts_per_workflow: Minutes = 0


class SearchCharge(Model):
    operation_id: UUID | None = None
    input_revision: Minutes
    optional: bool
    supply_gap: bool = Field(default=False, exclude_if=lambda value: not value)
    allowance: SearchAllowance
    usage: SearchUsage | None = None
    state: Literal["reserved", "committed", "reconciling", "stale"] = "reserved"
    technical_retries: Minutes = Field(default=0, le=1)

    def spent(self):
        if self.usage is not None and self.state in {"committed", "stale"}:
            return self.usage
        return SearchUsage(provider_attempts=self.allowance.provider_attempts_remaining,
                           catalog_queries=self.allowance.catalog_queries_remaining,
                           llm_attempts=self.allowance.llm_attempts_remaining)


def reserve_search(limits, charges, revision, targets, *, capability):
    """Return an allowance, or None if there is no remaining eligible operation."""
    if not targets or len(targets) > limits.targets_per_batch:
        return None
    optional = all(target.purpose == SearchPurpose.WITHIN_REFERENCE and not target.required for target in targets)
    supply_gap = all(target.purpose == SearchPurpose.SUPPLY_GAP for target in targets)
    # Supply gaps have their own allowance, so they never use up a required search.
    regular = [charge for charge in charges if not charge.supply_gap]
    if supply_gap:
        if (sum(charge.supply_gap and charge.input_revision == revision for charge in charges)
                >= limits.supply_gap_batches_per_revision):
            return None
    elif (len(regular) >= limits.batches_per_workflow
        or sum(charge.input_revision == revision for charge in regular) >= limits.batches_per_revision
        or (optional and sum(charge.optional for charge in charges) >= limits.optional_batches)):
        return None
    spent = [charge.spent() for charge in charges]
    provider = min(capability.provider_attempts, limits.provider_attempts_per_workflow
                   - sum(item.provider_attempts for item in spent))
    catalog = min(capability.catalog_queries, limits.catalog_queries_per_workflow
                  - sum(item.catalog_queries for item in spent))
    llm = min(capability.llm_attempts, limits.llm_attempts_per_workflow
              - sum(item.llm_attempts for item in spent))
    if max(provider, catalog) <= 0:
        return None
    return SearchCharge(input_revision=revision, optional=optional, supply_gap=supply_gap, allowance=SearchAllowance(
        max_new_candidates=limits.new_candidates_per_batch, provider_attempts_remaining=max(0, provider),
        catalog_queries_remaining=max(0, catalog), llm_attempts_remaining=max(0, llm),
    ))
