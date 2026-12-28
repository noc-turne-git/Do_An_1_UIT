"""Collect current graph evidence for the interaction policy."""
from ai.agents.budget.contracts import BudgetEvaluation
from ai.agents.destination.catalog import area_key
from ai.workflows.planning.budget_interactions import (
    budget_questions, identity_question, must_visit_conflict_question, scope_question,
    standalone_ticket_questions,
)
from ai.workflows.planning.dependency_invalidation import fingerprint
from ai.schemas.interaction_contracts import (
    RecommendationCode, ReferenceEvidence, RouteReason, ScopeEvidence, SearchArea, SearchPurpose, SearchTarget, SearchUsage,
)
from ai.workflows.planning.interaction_policy import PolicyInput, SearchOpportunity, select_route
from ai.workflows.planning.search_quota import reserve_search
from ai.workflows.planning.search_targets import (
    build_search_targets, empty_pool_target, solver_search_targets, supply_gap_targets, work_key,
)


def collect_interactions(run, budget_input, agent, limits, *, shared_purchase_limit=False, solver_replan=False,
                         child_ages_asked=False):
    interaction = run.interaction
    refs = run.state.artifacts
    outputs = run.outputs
    revision = interaction.input_revision
    pending = next((item for item in run.pending_questions if item.status == "open"), None)
    evaluation = outputs.get("budget_module")
    if not isinstance(evaluation, BudgetEvaluation):
        evaluation = None
    drafts = []
    targets = []
    issues = list(interaction.recommendation_issues)
    capability_port = getattr(agent, "supplemental_capabilities", None)
    capabilities = capability_port() if capability_port is not None else set()
    usage_port = getattr(agent, "supplemental_usage", None)
    search_usage = (usage_port(limits.targets_per_batch) if usage_port and capabilities
                    else SearchUsage(catalog_queries=limits.targets_per_batch if capabilities else 0))
    destination = outputs.get("destination_agent")
    request = outputs.get("request_parser")
    if (request and request.trip.timezone and destination and destination.selected_region
        and refs.destination_result_id and refs.time_constraints_id and refs.candidates_id):
        area = SearchArea(destination_artifact_id=refs.destination_result_id,
                          area_id=area_key(destination.selected_region.city), region=destination.selected_region,
                          timezone=request.trip.timezone, approved_subarea_ids=interaction.approved_subarea_ids)
        scope_key = fingerprint((area.area_id, area.region, area.timezone, area.approved_subarea_ids))
        for issue in list(issues):
            if issue.code == RecommendationCode.SCOPE_EXTENSION_REQUIRED and isinstance(issue.evidence, ScopeEvidence):
                proposed = sorted(set(issue.evidence.proposed_area_ids) - set(interaction.approved_subarea_ids))
                if not proposed:
                    issues.remove(issue)
                    continue
                draft = scope_question(run.state.request_id, revision,
                                       ScopeEvidence(current_area_id=area.area_id, proposed_area_ids=proposed),
                                       basis=scope_key)
                if draft.opportunity.basis in interaction.closed_question_bases:
                    issues.remove(issue)
                else:
                    drafts.append(draft)
            if issue.code == RecommendationCode.MUST_VISIT_AVOID_CONFLICT and issue.reference:
                avoid_references = issue.evidence.avoid_references if isinstance(issue.evidence, ReferenceEvidence) else []
                draft = must_visit_conflict_question(run.state.request_id, revision, issue.reference, request,
                                                     avoid_references=avoid_references)
                if draft:
                    drafts.append(draft)
        if solver_replan:
            targets.extend(solver_search_targets(
                outputs["planning_engine"], outputs["constraint_planner"], outputs["place_agent"], area,
                revision, capabilities, aliases=interaction.aliases,
                findings=(findings := outputs["validator"].warnings if "validator" in outputs else ()),
            ))
            if evaluation and any(item.rule == "budget_target" and item.expected == "candidates" for item in findings):
                targets.extend(supply_gap_targets(evaluation, budget_input, area, revision, capabilities,
                                                  aliases=interaction.aliases, limit=limits.targets_per_batch))
        elif not outputs["place_agent"]:
            targets.append(empty_pool_target(revision, area, capabilities))
        if evaluation and not solver_replan:
            if shared_purchase_limit:
                drafts.extend(standalone_ticket_questions(run.state.request_id, revision, evaluation, budget_input))
            drafts.extend(budget_questions(
                run.state.request_id, revision, evaluation, budget_input,
                child_ages_asked=child_ages_asked or interaction.child_ages_asked,
                shared_purchase_limit=shared_purchase_limit,
            ))
            targets.extend(build_search_targets(evaluation, budget_input, area, revision, capabilities,
                                                aliases=interaction.aliases))
            targets.extend(supply_gap_targets(evaluation, budget_input, area, revision, capabilities,
                                              aliases=interaction.aliases, limit=limits.targets_per_batch))
            if interaction.approved_subarea_ids:
                for area_id in interaction.approved_subarea_ids:
                    approved = area.model_copy(update={"area_id": area_id})
                    targets.extend(build_search_targets(evaluation, budget_input, approved, revision, capabilities,
                                                        aliases=interaction.aliases))
        unresolved = {ref for ref, identifier in (evaluation.must_visit_resolutions.items() if evaluation else ())
                      if identifier is None}
        blocked_issues = {RecommendationCode.UNRESOLVED_MUST_VISIT, RecommendationCode.BLOCKED_MUST_VISIT}
        unresolved.update(issue.reference for issue in interaction.recommendation_issues
                          if issue.code in blocked_issues and issue.reference
                          and not interaction.budget_facts.must_visit_resolutions.get(issue.reference))
        for reference in sorted(unresolved):
            ids = sorted({identifier for issue in interaction.recommendation_issues
                          if issue.reference == reference for identifier in issue.place_ids})
            key = work_key(revision, SearchPurpose.RESOLVE_MUST_VISIT, None, "must_visit",
                           None, None, area, reference)
            targets.append(SearchOpportunity(
                work_key=key, reason=RouteReason.MUST_VISIT_RESOLUTION,
                supported=(SearchPurpose.RESOLVE_MUST_VISIT, "must_visit") in capabilities,
                target=SearchTarget(target_id=key, purpose=SearchPurpose.RESOLVE_MUST_VISIT,
                                    role="must_visit", requested_count=3, required=True, area=area,
                                    must_visit_reference=reference),
            ))
            lookup_available = targets[-1].supported and key not in interaction.closed_work_keys and bool(
                reserve_search(limits, interaction.search_charges, revision, [targets[-1].target], capability=search_usage))
            draft = identity_question(run.state.request_id, revision, reference, ids, outputs["place_agent"],
                                      basis=scope_key, can_lookup=lookup_available)
            if draft is not None:
                drafts.append(draft)
    else:
        scope_key = ""
    reserved_targets = [
        item for item in targets if item.supported and item.work_key not in interaction.closed_work_keys
        and reserve_search(limits, interaction.search_charges, revision, [item.target], capability=search_usage)
    ]
    # A shortage that remains after its single search is reported by the handoff, not as a quota failure.
    required_work = [item for item in targets if item.reason != RouteReason.SUPPLY_GAP]
    stale_cost = bool(evaluation and any(
        question.reason == RouteReason.REQUIRED_COST_CONFLICT and question.basis in interaction.closed_question_bases
        for question in (draft.opportunity for draft in drafts)
    ))
    phase = interaction.phase
    decision = select_route(PolicyInput(
        input_revision=revision, dependency_refs=refs, open_question_id=pending.question_id if pending else None,
        technical_failure=run.state.status == "failed",
        blocked_upstream=phase == "BLOCKED_UPSTREAM",
        pending_operation_id=interaction.pending_search.operation_id if interaction.pending_search else None,
        recommendation_issues=issues,
        scope_revalidation_available=bool(scope_key and scope_key not in interaction.scope_checks),
        required_cost=evaluation.required_cost if evaluation is not None else None, budget_conflict_retained=stale_cost,
        questions=[draft.opportunity for draft in drafts], closed_question_bases=interaction.closed_question_bases,
        questions_remaining=interaction.planning_question_limit - interaction.planning_question_round,
        search=reserved_targets, closed_work_keys=interaction.closed_work_keys,
        max_targets=limits.targets_per_batch, batches_remaining=int(bool(reserved_targets)),
        optional_batches_remaining=int(any(i.reason == RouteReason.OPTIONAL_REFERENCE for i in reserved_targets)),
        search_stop=interaction.search_stop or (
            RouteReason.QUOTA_EXHAUSTED if any(item.supported and item.work_key not in interaction.closed_work_keys
                                               for item in required_work) and not reserved_targets else
            RouteReason.UNSUPPORTED if required_work and all(not item.supported for item in required_work) else None),
    ))
    return decision, drafts, targets, scope_key, search_usage
