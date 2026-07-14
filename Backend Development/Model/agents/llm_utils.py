"""Shared helpers for LLM agent modules.

- Provider error inspection helpers (status code parsing, content-filter detection)
- Output cleaning helpers (strip code fences, extract JSON object)
- Prompt formatting helpers
- A safe invoke wrapper that degrades to conservative fallbacks on provider
  content inspection errors
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeVar
import re

T = TypeVar("T")


def parse_http_status(value: Any) -> int | None:
    """Parse an HTTP status code from common shapes (int / digit string)."""
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def extract_http_status(exc: BaseException) -> int | None:
    """Try to extract an HTTP status code from a provider exception object."""
    for attr in ("status_code", "status", "code"):
        status = parse_http_status(getattr(exc, attr, None))
        if status is not None:
            return status

    response = getattr(exc, "response", None)
    if response is not None:
        for attr in ("status_code", "status"):
            status = parse_http_status(getattr(response, attr, None))
            if status is not None:
                return status

    return None


def is_content_inspection_error(exc: BaseException) -> bool:
    """Return True if this looks like a provider 'content inspection' / safety rejection."""
    status = extract_http_status(exc)
    message = str(exc).lower()

    markers = (
        "data_inspection_failed",
        "datainspectionfailed",
        "input text data may contain inappropriate content",
        "inappropriate content",
        "content inspection",
        "content_filter",
        "content policy",
    )
    return status == 400 and any(marker in message for marker in markers)


def strip_code_fences(raw: str) -> str:
    """Remove simple Markdown code fences from a model response."""
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def extract_json_object(raw: str) -> str:
    """Extract the outermost JSON object from a response that may include extra text."""
    cleaned = strip_code_fences(raw)
    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def format_comments_for_prompt(
    comments: Sequence[Mapping[str, Any]],
    *,
    include_timestamps: bool = False,
) -> str:
    """Format comments into a simple bullet list for LLM prompts."""
    if include_timestamps:
        return "\n".join(
            f"- [{comment.get('timestamp', 'no timestamp')}] {comment['text']}"
            for comment in comments
        )
    return "\n".join(f"- {comment['text']}" for comment in comments)


def invoke_with_content_filter_fallback(
    chain: Any,
    payload: Mapping[str, Any],
    *,
    agent_name: str,
    logger: Any,
    fallback: Callable[[BaseException], T],
) -> str | T:
    """Invoke a LangChain chain, falling back only on provider content-filter rejections.
    """
    try:
        return chain.invoke(dict(payload))
    except BaseException as exc:
        if not is_content_inspection_error(exc):
            raise
        logger.warning(
            "%s input was rejected by provider content inspection. "
            "Falling back to conservative output. Error: %s",
            agent_name,
            exc,
        )
        return fallback(exc)
