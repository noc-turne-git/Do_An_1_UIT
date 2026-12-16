"""Internal defaults, separate from trip requests and candidate selection."""
from shared.contracts import SolverConfig, Weights


def default_weights():
    return Weights(alpha=1.0, beta=0.3, gamma=0.2, delta=0.5, normalized=True)


def default_solver_config():
    return SolverConfig(time_limit_seconds=10, num_workers=1, random_seed=42, max_retries=0)
