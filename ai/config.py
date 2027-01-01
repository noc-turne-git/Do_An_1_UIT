"""AI configuration independent of FastAPI and backend database settings."""
from pathlib import Path
from typing import Literal
from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from ai.workflows.planning.score_aggregation import ScoreWeights
from ai.workflows.planning.search_quota import SearchLimits
from shared.clarification_config import DEFAULT_MAX_DESTINATION_ROUNDS
from ai.workflows.clarification.clarification_policy import (
    ApprovedPreferenceDefaults, ClarificationPolicy, TripRequestDefaults,
)

class AISettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)
    graph_max_clarifications: int = Field(default=10, ge=0)
    max_destination_rounds: int = Field(default=DEFAULT_MAX_DESTINATION_ROUNDS, ge=0,
        validation_alias=AliasChoices('MAX_DESTINATION_ROUNDS', 'GRAPH_MAX_DESTINATION_ROUNDS',
                                     'max_destination_rounds'))
    max_planning_questions: int = Field(default=3, ge=0, le=3)
    clarification_defaults: TripRequestDefaults = Field(default_factory=TripRequestDefaults)
    clarification_preference_defaults: ApprovedPreferenceDefaults | None = None
    default_budget_vnd_per_person_per_day: int = Field(default=1_000_000, gt=0)
    graph_max_revisions: int = Field(default=8, ge=0)
    graph_max_repair_rounds: int = Field(default=3, ge=0)
    graph_max_retries: int = Field(default=3, ge=0)
    graph_max_transitions: int = Field(default=80, ge=1)
    graph_max_candidates: int = Field(default=400, ge=100)
    planning_interactions_enabled: bool = False
    planning_search_limits: SearchLimits = Field(default_factory=SearchLimits)
    score_aggregation_weights: ScoreWeights = Field(default_factory=ScoreWeights)
    llm_provider: str = "mock"
    agent_runtime_enabled: bool = False
    llm_model: str = "mock-model"
    llm_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    openai_model: str | None = None
    openai_include_encrypted_reasoning: bool = False
    llm_timeout_seconds: float = Field(default=30, gt=0)
    # One answer covers every candidate city, so it streams far longer than other calls.
    destination_advice_timeout_seconds: float = Field(default=100, gt=0)
    disable_execution_timeouts: bool = False
    orchestrator_timeout_seconds: float = Field(default=330, gt=0)
    plan_trip_timeout_seconds: float = Field(default=300, gt=0)
    composer_timeout_seconds: float = Field(default=30, gt=0)
    tavily_api_key: SecretStr | None = None
    travel_information_timeout_seconds: float = Field(default=12, gt=0, le=25)
    chat_memory_enabled: bool = True
    chat_long_term_memory_enabled: bool = True
    place_score_favorite_bonus: float = Field(default=0.05, ge=0, le=1, allow_inf_nan=False)
    chat_summarizer_call_timeout_seconds: float = Field(default=10, gt=0, allow_inf_nan=False)
    chat_model_context_tokens: int = Field(default=131072, gt=0)
    osrm_base_url: str = "https://router.project-osrm.org"
    osrm_walking_base_url: str = "https://routing.openstreetmap.de/routed-foot"
    osrm_bicycle_base_url: str = "https://routing.openstreetmap.de/routed-bike"
    osrm_motorbike_base_url: str | None = None
    osrm_timeout_seconds: float = Field(default=12, gt=0, le=40)

    place_recommendation_enabled: bool = False
    google_maps_api_key: SecretStr | None = None
    google_maps_rate_limit_per_minute: int = Field(default=30, gt=0, le=30)
    google_maps_monthly_limit: int = Field(default=900, gt=0, le=900)
    google_maps_monthly_warning: int = Field(default=800, gt=0, le=800)
    places_response_cache: bool = False
    places_cache_dir: Path = Path(".places-cache")
    places_environment: Literal["development", "production"] = "production"
    place_score_w1: float = Field(default=.40, ge=0, le=1)
    place_score_w2: float = Field(default=.20, ge=0, le=1)
    place_score_w3: float = Field(default=.25, ge=0, le=1)
    place_score_w4: float = Field(default=.15, ge=0, le=1)
    place_score_must_visit_bonus: float = Field(default=.1, ge=0, allow_inf_nan=False)
    place_score_m: float = Field(default=50, gt=0, allow_inf_nan=False)
    place_score_c: float = Field(default=4.2, ge=4.2, le=4.2)
    place_score_v_cap_floor: int = Field(default=500, gt=0)
    place_score_percentile: float = Field(default=.95, ge=0, le=1)
    place_pool_alpha: float = Field(default=.8, gt=0, le=1)
    place_pool_single_day_alpha: float = Field(default=1., gt=0, le=1)
    place_min_rating: float = Field(default=3., ge=0, le=5)
    min_avg_per_group: int = Field(default=4, ge=1)
    place_embedding_model: str = Field(default="qwen3-embedding:0.6b", min_length=1)
    place_embedding_base_url: str | None = "http://127.0.0.1:11434/v1"
    place_embedding_api_key: SecretStr | None = "ollama"
    place_embedding_dimensions: Literal[1024] = 1024
    place_embedding_query_language: Literal["vi", "en"] = "vi"
    places_destination_viewport: tuple[tuple[float, float], tuple[float, float]] | None = None

    @field_validator("place_embedding_dimensions", mode="before")
    @classmethod
    def parse_place_embedding_dimensions(cls, value):
        # Environment variables and dotenv entries supply the dimension as text.
        return 1024 if value == "1024" else value

    @property
    def place_score_weights(self):
        return self.place_score_w1, self.place_score_w2, self.place_score_w3, self.place_score_w4

    @model_validator(mode="after")
    def validate_recommendation(self):
        if abs(sum(self.place_score_weights) - 1) > 1e-6:
            raise ValueError("PLACE_SCORE_W1 through PLACE_SCORE_W4 must sum to 1")
        if self.google_maps_monthly_warning > self.google_maps_monthly_limit:
            raise ValueError("GOOGLE_MAPS_MONTHLY_WARNING must be within the monthly limit")
        if self.places_response_cache and self.places_environment != "development":
            raise ValueError("PLACES_RESPONSE_CACHE requires PLACES_ENVIRONMENT=development")
        if self.place_min_rating * 2 != round(self.place_min_rating * 2):
            raise ValueError("PLACE_MIN_RATING must use increments of 0.5")
        if self.places_destination_viewport:
            (south, west), (north, east) = self.places_destination_viewport
            if not (-90 <= south < north <= 90 and -180 <= west <= 180 and -180 <= east <= 180 and west != east):
                raise ValueError("PLACES_DESTINATION_VIEWPORT requires valid southwest and northeast coordinates")
        if self.place_recommendation_enabled:
            key = self.openai_api_key or self.llm_api_key
            if self.llm_provider != "openai" or not key or not key.get_secret_value().strip():
                raise ValueError("Recommendation B requires LLM_PROVIDER=openai and OPENAI_API_KEY or LLM_API_KEY")
            if not (self.openai_model or self.llm_model) or (self.openai_model or self.llm_model) == "mock-model":
                raise ValueError("Recommendation B requires OPENAI_MODEL or LLM_MODEL")
        return self

    def execution_timeout(self, seconds: float) -> float | None:
        return None if self.disable_execution_timeouts else seconds

    def build_routing_provider(self, mode: str):
        from ai.planning.road_routing import OSRMRoutingMatrix

        return OSRMRoutingMatrix(
            mode=mode, base_url=self.osrm_base_url, walking_base_url=self.osrm_walking_base_url,
            bicycle_base_url=self.osrm_bicycle_base_url, motorbike_base_url=self.osrm_motorbike_base_url,
            timeout_seconds=self.osrm_timeout_seconds,
        )

    def build_clarification_policy(self) -> ClarificationPolicy:
        # Revalidate and detach configuration, including nested values.
        return ClarificationPolicy.model_validate(dict(
            max_clarification_rounds=self.graph_max_clarifications,
            max_destination_rounds=self.max_destination_rounds,
            max_planning_questions=self.max_planning_questions,
            default_budget_vnd_per_person_per_day=self.default_budget_vnd_per_person_per_day,
            trip_request_defaults=self.clarification_defaults.model_dump(by_alias=True),
            preference_defaults=(self.clarification_preference_defaults.model_dump()
                                 if self.clarification_preference_defaults is not None else None)))

    @field_validator('openai_base_url', 'openai_model', 'place_embedding_base_url', mode='before')
    @classmethod
    def optional_openai_setting(cls, value):
        return value.strip() or None if isinstance(value, str) else value

    @field_validator('llm_provider', mode='before')
    @classmethod
    def normalize_llm_provider(cls, value):
        return value.strip().lower() if isinstance(value, str) else value
