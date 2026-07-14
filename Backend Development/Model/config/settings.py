from pathlib import Path
from typing import List, Literal, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    # App
    APP_ENV: str = "development"
    LOG_LEVEL: str = "INFO"
    MAX_TOKENS_PER_CHUNK: int = 3000
    TOP_K_COMMENTS: int = 30
    CORS_ORIGINS: List[str] = ["*"]

    # provider switch
    LLM_PROVIDER: Literal["gemini", "qwen"] = "gemini"

    # Gemini
    GOOGLE_API_KEY: Optional[str] = None
    GEMINI_MODEL: str = "gemini-2.5-flash-lite"

    # Qwen
    DASHSCOPE_API_KEY: Optional[str] = None
    QWEN_MODEL: str = "qwen3.5-flash"
    QWEN_BASE_URL: str = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    QWEN_ENABLE_THINKING: bool = False

    # LLM resilience / throttling controls
    LLM_MAX_CONCURRENCY: int = 2
    LLM_RETRY_MAX_ATTEMPTS: int = 3
    LLM_RETRY_INITIAL_DELAY_S: float = 1.0
    LLM_RETRY_MAX_DELAY_S: float = 30.0
    LLM_RETRY_JITTER_S: float = 0.25

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
