"""Internal defaults, separate from trip requests and candidate selection."""
from shared.contracts import Optimization, SolverConfig, Weights


def default_weights():
    return Weights(alpha=1.0, beta=0.4, gamma=0.2, delta=0.5, normalized=True)


def default_solver_config():
    return SolverConfig(time_limit_seconds=10, num_workers=1, random_seed=42, max_retries=0)


def chat_solver_config():
    return SolverConfig(time_limit_seconds=30, num_workers=4, random_seed=42, max_retries=0)


def default_optimization():
    return Optimization(objective="maximize_total_utility", allow_optional_places_to_be_skipped=True,
                        cost_basis_hard_limit="max", cost_basis_objective="midpoint")


def chat_optimization(budget):
    optimization = default_optimization().model_copy(update={"prefer_meals": True, "budget_profile": budget_profile(budget)})
    return default_weights(), optimization


def budget_profile(budget):
    if (budget.preferences or {}).get("spending_style") == "economical":
        return "economical"
    return "utilization" if budget.amount else "no_target"
