"""LLM client construction + runtime guardrails.


Responsibilities:

- Choose the provider implementation based on `settings.LLM_PROVIDER`.
- Enforce **process-wide concurrency limits** so multiple requests do not exceed
  provider rate limits.
- Provide **retry/backoff** for transient failures (5xx/timeouts). We treat 429
  (rate limiting) as non-transient by default so callers can surface a clear
  error instead of extending latency indefinitely.

"""

import asyncio
import os
import random
import time
import threading
from typing import Any, Optional

from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from langchain_core.runnables import Runnable

from ..config.settings import settings
from .llm_utils import extract_http_status


def _build_llm():
    """Instantiate the underlying LangChain chat model for the configured provider."""
    provider = (settings.LLM_PROVIDER or "gemini").lower()

    if provider == "gemini":
        if not settings.GOOGLE_API_KEY:
            raise ValueError("GOOGLE_API_KEY is missing in .env")

        # Disable google-genai internal retries to implement retry logic in _RetryingLLM.
        os.environ.setdefault("GOOGLE_GENAI_DISABLE_RETRIES", "1")
        os.environ.setdefault("GENAI_DISABLE_RETRIES", "1")
        os.environ.setdefault("GOOGLE_API_RETRY", "0")

        return ChatGoogleGenerativeAI(
            model=settings.GEMINI_MODEL,
            google_api_key=settings.GOOGLE_API_KEY,
            temperature=0.2,
            max_retries=0,
        )

    if provider == "qwen":
        if not settings.DASHSCOPE_API_KEY:
            raise ValueError("DASHSCOPE_API_KEY is missing in .env")

        # Qwen is OpenAI-compatible via DashScope.
        return ChatOpenAI(
            model=settings.QWEN_MODEL,
            api_key=settings.DASHSCOPE_API_KEY,
            base_url=settings.QWEN_BASE_URL,
            temperature=0.2,
            max_retries=0,
            extra_body={
                "enable_thinking": settings.QWEN_ENABLE_THINKING,
            },
        )

    raise ValueError(f"Unsupported LLM_PROVIDER: {settings.LLM_PROVIDER}")


_base_llm = _build_llm()

# Global concurrency gates (sync + async)
_sync_llm_semaphore = threading.Semaphore(max(1, int(settings.LLM_MAX_CONCURRENCY)))
_async_llm_semaphore = asyncio.Semaphore(max(1, int(settings.LLM_MAX_CONCURRENCY)))


def _is_transient_llm_error(exc: BaseException) -> bool:
    """
    Determine if an exception is likely a transient error that should be retried.
    """
    status = extract_http_status(exc)
    if status in {500, 502, 503, 504}:
        return True
    if status == 429:
        return False

    msg = str(exc).lower()

    transient_markers = [
        "503",
        "unavailable",
        "service unavailable",
        "high demand",
        "overload",
        "overloaded",
        "server busy",
        "try again",
        "temporarily",
        "timeout",
        "timed out",
        "deadline exceeded",
        "gateway timeout",
        "connection reset",
        "econnreset",
        "connection aborted",
        "connection refused",
        "broken pipe",
        "remote end closed",
        "bad gateway",
    ]

    throttling_markers = [
        "rate limit",
        "too many requests",
        "throttle",
        "throttl",
        "limit exceeded",
    ]

    if any(m in msg for m in transient_markers):
        return True

    return any(m in msg for m in throttling_markers)


def _sleep_with_jitter(delay_s: float) -> None:
    jitter = random.uniform(0.0, float(settings.LLM_RETRY_JITTER_S or 0.0))
    time.sleep(max(0.0, delay_s + jitter))


def _next_delay(attempt: int) -> float:
    base = float(settings.LLM_RETRY_INITIAL_DELAY_S)
    cap = float(settings.LLM_RETRY_MAX_DELAY_S)
    return min(cap, base * (2 ** (attempt - 1)))


class _RetryingLLM(Runnable):
    """LangChain Runnable wrapper with concurrency + retries."""

    def __init__(self, inner: Any):
        self._inner = inner

    def invoke(self, input: Any, config: Optional[dict] = None, **kwargs: Any) -> Any:
        """Synchronous invocation with retries and a global semaphore."""
        attempts = max(1, int(settings.LLM_RETRY_MAX_ATTEMPTS))
        last_exc: Optional[BaseException] = None

        _sync_llm_semaphore.acquire()
        try:
            for attempt in range(1, attempts + 1):
                try:
                    return self._inner.invoke(input, config=config, **kwargs)
                except BaseException as e:
                    last_exc = e
                    if attempt >= attempts or not _is_transient_llm_error(e):
                        raise
                    _sleep_with_jitter(_next_delay(attempt))

            raise last_exc
        finally:
            _sync_llm_semaphore.release()

    async def ainvoke(self, input: Any, config: Optional[dict] = None, **kwargs: Any) -> Any:
        """Async invocation with retries and a global asyncio semaphore."""
        attempts = max(1, int(settings.LLM_RETRY_MAX_ATTEMPTS))
        last_exc: Optional[BaseException] = None

        async with _async_llm_semaphore:
            for attempt in range(1, attempts + 1):
                try:
                    return await self._inner.ainvoke(input, config=config, **kwargs)
                except BaseException as e:
                    last_exc = e
                    if attempt >= attempts or not _is_transient_llm_error(e):
                        raise
                    await asyncio.sleep(
                        _next_delay(attempt)
                        + random.uniform(0.0, float(settings.LLM_RETRY_JITTER_S or 0.0))
                    )

        raise last_exc

    def __getattr__(self, item: str) -> Any:
        return getattr(self._inner, item)


# Final LLM client
llm = _RetryingLLM(_base_llm)
