"""Evaluate and rank Agent B candidates without invoking downstream planning."""
from collections import defaultdict
from typing import Protocol
from uuid import uuid4

from ai.agents.contracts import AgentContext, AgentDefinition, AgentStatus, ExecutionLimits
from ai.agents.recommendation.availability import longest_overlap
from ai.agents.runtime.context import execution_identity
from ai.agents.runtime.factory import create_agent_harness
from ai.planning.place_references import resolve_places

from . import prompts
from .allocation import allocate_groups, fallback_strategy, reference_budgets, roles_by_group, strategy_roles, valid_strategy
from .config import BudgetConfig
from .contracts import (
    BudgetEvaluation, BudgetInput, CatalogPrice, Group, PreferenceAnalysis, Price, PriceEstimates, SpendingStrategy,
    TripBudget,
)
from .demand import day_limits, demand_counts, fallback_preference, normalize_input, preference_issue
from .estimation import Reference, accept_estimate, can_estimate, reference_scope, sample_stats, select_samples
from .prices import MEALS, PriceMetadata, normalize_price, profile, snapshot_matches
from .scoring import evaluate_places, must_visit_total


class BudgetRepository(Protocol):
    async def fetch_prices(self, place_ids, *, taxonomies=None) -> list[CatalogPrice]: ...


class BudgetAgent:
    def __init__(self, settings, catalog: BudgetRepository, metadata: PriceMetadata, *, config=None, llm=None):
        self.settings = settings
        self.catalog = catalog
        self.metadata = metadata
        self.config = config or BudgetConfig()
        self.llm = llm

    async def evaluate(self, data: BudgetInput) -> BudgetEvaluation:
        context = normalize_input(data)
        warnings = context.warnings
        calls = {"price_estimation": 0, "budget_preferences": 0, "spending_strategy": 0}
        required_refs = dict.fromkeys([*data.request.destination.must_visit, *data.must_visit_place_ids])
        resolved = resolve_places(required_refs, data.places)
        must = {key for key in resolved.values() if key}
        must.update(p.place_id for p in data.places if p.source.type == "user_requested")
        warnings.extend(f"unresolved_must_visit:{key}" for key, value in resolved.items() if value is None)

        records = {row.place_id: row for row in await self.catalog.fetch_prices([p.place_id for p in data.places])}
        profiles, prices = {}, {}
        selections = dict(data.price_selections)
        for selection in data.price_selections.values():
            if selection.conditions_confirmed and selection.pass_purchase:
                for covered_id in selection.pass_purchase.covered_place_ids:
                    selections.setdefault(covered_id, selection)
        children = data.request.travelers.children
        for place in data.places:
            key = place.place_id
            row = records.get(key)
            meta = self.metadata.rows.get(key)
            selection = selections.get(key)
            group, role, unit = profile(place.category, place.types, place.name, meta)
            profiles[key] = (group, role, unit)
            prices[key] = (Price(warnings=["transport_cost_not_evaluated"]) if group == Group.TRANSPORT else
                           normalize_price(row, meta, role, unit, selection=selection,
                                           children=children, party_size=context.party_size,
                                           shared_scope_in_area=bool(row and selection and row.area_id
                                               in self.metadata.pass_areas.get(selection.service_scope, ()))))
            if meta:
                prices[key].shared_product_key = meta["shared_cost_key_candidate"] or None
            if prices[key].shared_cost_key and selection:
                prices[key].shared_product_key = selection.service_scope
        limits = day_limits(data)
        durations = {}
        meal_roles = {}
        for place in data.places:
            group, role, _ = profiles[place.place_id]
            if group == Group.SIGHTSEEING:
                minutes = max(1, place.visit_duration.min_minutes)
                durations[role] = min(durations.get(role, minutes), minutes)
            if role == "meal":
                meal_roles[place.place_id] = self._meals_for(place, data, limits)

        # Price discovery is limited to the input candidates and the relevant reference taxonomies.
        # Preference analysis then decides which optional activities actually need a scored price.
        evidence = await self._reference_prices(data, records, profiles, context)
        needs = list(dict.fromkeys([*data.request.must_do,
                                    *(c.description for c in data.request.additional_constraints)]))
        preference = await self._ask(
            "budget_preferences", prompts.BUDGET_PREFERENCES, PreferenceAnalysis, {
                "destination": data.destination.selected_region.model_dump(mode="json")
                if data.destination.selected_region else None,
                "preferences": data.request.preferences.model_dump(mode="json"),
                "budget_preferences": data.request.budget.preferences,
                "locked_priorities": context.locked_priorities,
                "budget_groups": context.groups,
                "known_special_needs": needs,
                "additional_user_context": data.request.meta.raw_prompt,
                "days": [limit.payload() for limit in limits],
                "lodging_nights": context.nights,
                "lodging_nights_locked": data.accommodation_nights is not None,
                "activity_minimum_minutes": durations,
                "snack_minutes": self.config.snack_minutes,
                "cafe_minutes": self.config.cafe_minutes,
            }, calls, warnings)
        issue = preference_issue(preference, context, limits, durations, self.config,
                                 locked_nights=data.accommodation_nights) if preference else None
        if preference is None or issue:
            if issue:
                warnings.append(f"budget_preferences_rejected:{issue}")
            warnings.append("budget_preferences_fallback")
            preference = fallback_preference(context, limits, durations, needs)
            if preference_issue(preference, context, limits, durations, self.config):
                warnings.append("time_demand_constraints_unmet")
        else:
            preference = preference.model_copy(update={
                "special_needs": list(dict.fromkeys([*needs, *preference.special_needs])),
            })

        context.nights = preference.lodging_nights
        counts = demand_counts(preference, context.nights)
        grouped_roles = roles_by_group(counts)
        budgets, unallocated = allocate_groups(context, preference, grouped_roles, self.config)
        if context.per_person and unallocated:
            warnings.append("no_positive_weight_for_budget")
        if context.per_person is not None:
            await self._estimate_prices(data, records, profiles, selections, prices, evidence, counts, context,
                                        must, meal_roles, calls, warnings)
        roles = strategy_roles(context.groups, grouped_roles)
        strategy = None
        if roles and context.per_person is not None:
            strategy = await self._ask(
                "spending_strategy", prompts.SPENDING_STRATEGY, SpendingStrategy, {
                    "group_budgets_per_person": budgets,
                    "preferences": data.request.preferences.model_dump(mode="json"),
                    "special_needs": preference.special_needs,
                    "days": [limit.payload() for limit in limits],
                    "roles": [{"role": role, "count": counts[role],
                               "catalog_stats": sample_stats(evidence[role if role not in MEALS else "meal"])}
                              for role in roles],
                    "weight_limits": [self.config.min_strategy_weight, self.config.max_strategy_weight],
                }, calls, warnings)
            if strategy is None or not valid_strategy(strategy, roles, self.config):
                warnings.append("spending_strategy_fallback")
                strategy = None
        strategy = strategy or fallback_strategy(roles)
        references = reference_budgets(context, budgets, grouped_roles, counts, strategy)
        evaluated = evaluate_places(data.places, profiles, prices, references, context, must, meal_roles)
        minimum = must_visit_total(evaluated, context, warnings)
        return BudgetEvaluation(
            places=evaluated, recommendation_report=data.recommendation_report, metadata_version=self.metadata.version,
            trip_budget=TripBudget(party_size=context.party_size, amount_basis=context.amount_basis,
                                   total_per_person=context.per_person, included_groups=context.groups,
                                   group_budgets=budgets, unallocated_per_person=unallocated,
                                   transport_reserve_per_person=budgets[Group.TRANSPORT],
                                   accommodation_nights=context.nights, demand_counts=counts,
                                   known_must_visit_min_per_person=minimum,
                                   preference=preference, spending_strategy=strategy, references=references,
                                   warnings=warnings),
            llm_calls=calls,
        )

    async def _ask(self, task, prompt, schema, payload, calls, warnings):
        timeout = self.settings.llm_timeout_seconds
        definition = AgentDefinition(
            name=f"budget_{task}", description=task.replace("_", " "), system_prompt=prompt, output_schema=schema,
            limits=ExecutionLimits(max_steps=1, max_tool_calls=0, max_retries=0,
                                   timeout=timeout + 2, llm_timeout=timeout),
        )
        try:
            harness = create_agent_harness(definition, self.settings, llm=self.llm)
        except ValueError:
            warnings.append(f"{task}:llm_not_configured")
            return None
        identity = execution_identity.get() or {}
        try:
            calls[task] += 1
            result = await harness.run(definition, AgentContext(
                request_id=str(identity.get("request_id") or uuid4()), input_data=payload))
        finally:
            close = getattr(harness.llm, "aclose", None)
            if close and self.llm is None:
                await close()
        if result.status != AgentStatus.SUCCESS:
            warnings.append(f"{task}:{result.error.code if result.error else 'invalid_output'}")
            return None
        return result.output

    async def _reference_prices(self, data, candidates, profiles, context):
        evidence = ReferenceEvidence()
        taxonomies = {candidates[key].primary_taxonomy or place.category if key in candidates else place.category
                      for place in data.places for key in (place.place_id,)
                      if profiles[key][0] in context.groups and profiles[key][0] != Group.TRANSPORT}
        sample_ids = {key for taxonomy in taxonomies for key in self.metadata.direct_ids.get(taxonomy, ())}
        extra = await self.catalog.fetch_prices(sample_ids - candidates.keys(), taxonomies=taxonomies) if sample_ids else []
        pool = {**candidates, **{row.place_id: row for row in extra}}
        for key in sorted(sample_ids & pool.keys()):
            record = pool[key]
            metadata = self.metadata.rows[key]
            group, role, unit = profile(record.primary_taxonomy, record.types, record.name, metadata)
            price = normalize_price(record, metadata, role, unit, children=data.request.travelers.children)
            if price.price_min is not None:
                evidence[role].append(price)
                evidence.references.append(Reference(record, price, metadata["normalized_scope"]))
        return evidence

    async def _estimate_prices(self, data, records, profiles, selections, prices, evidence, counts, context,
                               must, meal_roles, calls, warnings):
        pending = {}
        for place in sorted(data.places, key=lambda p: p.place_id):
            key = place.place_id
            group, role, unit = profiles[key]
            price = prices[key]
            if (price.price_min is not None or group not in context.groups or group == Group.TRANSPORT
                    or (key not in must and not any(counts.get(r, 0) for r in meal_roles.get(key, [role])))):
                continue
            record = records.get(key)
            metadata = self.metadata.rows.get(key)
            # A stale snapshot can still signal a protected conditional route, but its
            # former service and price are never used as evidence for the changed price.
            selection = selections.get(key)
            if not can_estimate(metadata, selection, data.request.travelers.children):
                continue
            scope_metadata = metadata if record and metadata and snapshot_matches(record.price or {}, metadata) else None
            scope = reference_scope(role, scope_metadata, selection)
            samples = select_samples(place, record, unit, scope, evidence.references, self.config)
            if len(samples) < self.config.minimum_references:
                price.warnings.append("insufficient_comparable_price_references")
                continue
            pending[key] = (unit, samples, {
                "place_id": key, "name": place.name, "area": record.area_id if record else None,
                "taxonomy": place.category, "features": place.types, "service_scope": scope, "price_unit": unit,
                "audience": "standard adult", "references": [sample.payload(value) for sample, value in samples.values()],
            })
        keys = list(pending)
        for start in range(0, len(keys), self.config.price_batch_size):
            batch = keys[start:start + self.config.price_batch_size]
            result = await self._ask("price_estimation", prompts.PRICE_ESTIMATION, PriceEstimates,
                                     {"targets": [pending[key][2] for key in batch]}, calls, warnings)
            estimates = {p.place_id: p for p in result.places} if result else {}
            if result and (len(estimates) != len(result.places) or not estimates.keys() <= set(batch)):
                estimates = {}
                warnings.append("price_estimation:invalid_target_ids")
            for key in batch:
                unit, samples, _ = pending[key]
                estimate = accept_estimate(estimates[key], samples, unit, self.config) if key in estimates else None
                if estimate is None:
                    prices[key].warnings.append("price_estimation_insufficient_or_invalid")
                else:
                    estimate.warnings = prices[key].warnings
                    estimate.shared_product_key = prices[key].shared_product_key
                    prices[key] = estimate

    @staticmethod
    def _meals_for(place, data, limits):
        hours = place.opening_hours
        roles = set()
        for day, limit in zip(data.time_constraints.days, limits):
            for role, (start, end, duration) in limit.meal_windows.items():
                if min(end, limit.end) - max(start, limit.start) < duration:
                    continue
                if not (hours.weekly_schedule or hours.special_hours) or longest_overlap(
                    hours, day.date.isoweekday(), f"{max(start, limit.start) // 60:02d}:{max(start, limit.start) % 60:02d}",
                    f"{min(end, limit.end) // 60:02d}:{min(end, limit.end) % 60:02d}", local_date=day.date,
                ) >= duration:
                    roles.add(role)
        return [role for role in MEALS if role in roles]


class ReferenceEvidence(defaultdict):
    def __init__(self):
        super().__init__(list)
        self.references = []
