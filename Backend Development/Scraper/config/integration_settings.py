from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ScraperIntegrationSettings(BaseSettings):
    APIFY_ENABLED: bool = True
    APIFY_PRIORITIZE: bool = False
    BASIC_COMMENT_CACHE_TTL_SECONDS: int = 1800
    DEEP_COMMENT_CACHE_ENABLED: bool = True
    DEEP_COMMENT_CACHE_TTL_SECONDS: int = 86400
    DEEP_COMMENT_CACHE_PATH: Optional[str] = None
    APIFY_API_TOKEN: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("APIFY_API_TOKEN", "APIFY_TOKEN"),
    )
    APIFY_API_BASE_URL: str = "https://api.apify.com/v2"
    APIFY_COMMENT_TASK_ID: Optional[str] = None
    APIFY_COMMENT_ACTOR_ID: Optional[str] = None
    APIFY_TASK_ROUTER: Optional[str] = None
    APIFY_ASSIST_TRIGGER_COUNT: int = 100
    # Coverage ratio (0–1) of the user's `max_comments` at which Apify
    # assist is skipped on the assumption that local strategies already
    # produced "enough". Effective skip threshold is
    #   max(APIFY_ASSIST_TRIGGER_COUNT, target_max_comments * RATIO).
    # The trigger count remains an absolute floor so tiny requests
    # (e.g. max_comments=10) don't fire assist for marginal gains.
    APIFY_ASSIST_SKIP_COVERAGE_RATIO: float = 0.8
    APIFY_TIMEOUT_SECONDS: int = 180
    APIFY_DATASET_LIMIT: int = 200
    APIFY_MEMORY_MBYTES: Optional[int] = None
    APIFY_BUILD: Optional[str] = None
    APIFY_USE_CLEAN_DATASET: bool = True

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


integration_settings = ScraperIntegrationSettings()
