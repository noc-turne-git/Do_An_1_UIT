"""Internal defaults, separate from trip requests and candidate selection."""
from shared.contracts import Optimization, SolverConfig, Weights


def default_weights():
    return Weights(alpha=1.0, beta=0.3, gamma=0.2, delta=0.5, normalized=True)


def default_solver_config():
    return SolverConfig(time_limit_seconds=10, num_workers=1, random_seed=42, max_retries=0)


def chat_solver_config():
    return SolverConfig(time_limit_seconds=30, num_workers=4, random_seed=42, max_retries=0)


def default_optimization():
    return Optimization(objective="maximize_total_utility", allow_optional_places_to_be_skipped=True,
                        cost_basis_hard_limit="max", cost_basis_objective="midpoint")


def chat_optimization(budget):
    economical = (budget.preferences or {}).get("spending_style") == "economical"
    optimization = default_optimization().model_copy(update={
        "prefer_meals": True, "target_budget_percent": None if economical else 90,
    })
    weights = default_weights()
    if budget.amount and not economical:
        weights.gamma = 2.0
    return weights, optimization
