"""Per-comment importance scoring used to guide LLM attention.

Mirrors the frontend `commentRanking.js` Q × (1+L) formula but skips
sentiment-aware factors (since LLM sentiment is computed downstream) and
burst-time factors (which require platform-specific timestamp parsing
and aren't critical for ranking signal). The score is purely intrinsic to
each comment: text quality, authenticity, and engagement (likes).

The output is fed into summary / aggregator agents so the LLM knows which
comments to anchor its analysis on.
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence


_FIRST_PERSON_OPENER = re.compile(
    r"^(i|we|they|he|she|it|this|that|honestly|personally)\b",
    re.IGNORECASE,
)
_SENTENCE_PUNCT = re.compile(r"[.!?。！？]")
_COMMA_LIKE = re.compile(r"[,，:：;；]")
_DOMAIN_MENTION = re.compile(r"\b(from|via)\s+[a-z0-9-]+\.[a-z]{2,}\b", re.IGNORECASE)
_TRAILING_NUMBERS = re.compile(r"(?:\s\d+(?:\.\d+)?[kmb]?){3,}\s*$", re.IGNORECASE)
_HEY_OPENER = re.compile(r"^hey[,! ]+[a-z0-9&/ \-]{3,40}[!:]", re.IGNORECASE)
_INTRO_OPENER = re.compile(
    r"^(introducing|announcing|presenting|meet|launching)\b",
    re.IGNORECASE,
)
_AT_HANDLE = re.compile(r"@\w{2,}")
_TIME_INDICATOR = re.compile(r"(?:·\s*)?\b\d+\s*(?:s|m|h|d|w)\b", re.IGNORECASE)


_MARKETING_MARKERS = (
    "try it now", "free during beta", "beta access", "official online editor",
    "official editor", "full support for", "track your model", "track your",
    "easily create", "with various templates", "various templates", "download now",
    "install now", "get started", "join now", "join beta", "launch your own",
    "available now", "made with", "turn ideas into", "official app",
    "official website", "social media agent", "approve the ai posts",
    "publish and analyze posts",
)

_ANNOUNCEMENT_MARKERS = (
    "our next step", "towards unified general intelligence",
    "towards general intelligence", "first unified", "official model",
    "official release", "now available", "coming soon", "we're excited",
    "we are excited", "our latest model", "our new model", "our new editor",
    "our platform", "our app", "our product",
)

_SOCIAL_BAD_MARKERS = (
    "translated from", "show original", "show translation", "translate post",
    "promoted", "sponsored", "privacy policy", "terms of service", "cookie policy",
)

_PROMO_PENALTY_WORDS = (
    "sign up", "cancel anytime", "sponsored", "promoted",
    "social media agent", "publish and analyze", "approve the ai posts",
    "free during beta", "official online editor", "full support for",
    "track your", "easily create", "templates", "download",
    "install", "join now", "get started", "introducing",
    "announcing", "official model", "our next step",
)

_UI_PENALTY_WORDS = ("translated from", "show original", "show translation")


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _has_action_and_product_words(lowered: str) -> bool:
    actions = (
        "download", "install", "join", "sign up", "get started",
        "learn more", "check it out", "available now",
    )
    products = (
        "beta", "official", "support", "templates", "create",
        "editor", "model", "platform", "app", "product",
    )
    has_action = any(re.search(rf"\b{a}\b", lowered) for a in actions)
    has_product = any(re.search(rf"\b{p}\b", lowered) for p in products)
    return has_action and has_product


def _looks_like_marketing_copy(text: str) -> bool:
    t = _normalize_text(text).lower()
    if not t:
        return False
    if any(m in t for m in _MARKETING_MARKERS):
        return True
    if _DOMAIN_MENTION.search(t):
        return True
    if _has_action_and_product_words(t):
        return True
    if _HEY_OPENER.search(t):
        return True
    return False


def _looks_like_announcement_copy(text: str) -> bool:
    t = _normalize_text(text).lower()
    if not t:
        return False
    if _INTRO_OPENER.search(t):
        return True
    hits = sum(1 for m in _ANNOUNCEMENT_MARKERS if m in t)
    if hits >= 2:
        return True
    has_thing = any(re.search(rf"\b{p}\b", t) for p in (
        "model", "editor", "platform", "app", "product", "release", "beta",
    ))
    has_marker = any(re.search(rf"\b{m}\b", t) for m in (
        "official", "latest", "new", "first", "unified", "launch",
        "introducing", "announcing",
    ))
    return has_thing and has_marker


def _looks_like_social_card(text: str) -> bool:
    t = _normalize_text(text)
    lowered = t.lower()
    if not lowered:
        return True
    if any(m in lowered for m in _SOCIAL_BAD_MARKERS):
        return True
    if _AT_HANDLE.search(t) and _TIME_INDICATOR.search(lowered):
        return True
    if _TRAILING_NUMBERS.search(lowered):
        return True
    if _DOMAIN_MENTION.search(lowered):
        return True
    if _looks_like_marketing_copy(t) or _looks_like_announcement_copy(t):
        return True
    return False


def _compute_authenticity_boost(text: str) -> float:
    t = _normalize_text(text)
    lowered = t.lower()
    boost = 0.0
    word_count = len([w for w in t.split() if w])
    if word_count >= 8:
        boost += 0.08
    if word_count >= 15:
        boost += 0.06
    if _SENTENCE_PUNCT.search(t):
        boost += 0.08
    if _COMMA_LIKE.search(t):
        boost += 0.04
    if _FIRST_PERSON_OPENER.search(lowered):
        boost += 0.08
    if (
        _looks_like_marketing_copy(t)
        or _looks_like_social_card(t)
        or _looks_like_announcement_copy(t)
    ):
        boost -= 0.20
    return max(-0.20, min(0.25, boost))


def _compute_text_quality_penalty(text: str) -> float:
    t = _normalize_text(text)
    lowered = t.lower()
    penalty = 0.0

    length = len(t)
    if length > 320:
        penalty += 0.08
    if length > 500:
        penalty += 0.12
    if length > 700:
        penalty += 0.15

    promo_hits = sum(1 for m in _PROMO_PENALTY_WORDS if m in lowered)
    penalty += promo_hits * 0.12

    ui_hits = sum(1 for m in _UI_PENALTY_WORDS if m in lowered)
    penalty += ui_hits * 0.18

    if _looks_like_marketing_copy(t):
        penalty += 0.55
    if _looks_like_social_card(t):
        penalty += 0.55
    if _looks_like_announcement_copy(t):
        penalty += 0.65
    if _DOMAIN_MENTION.search(lowered):
        penalty += 0.20
    if _TRAILING_NUMBERS.search(lowered):
        penalty += 0.20

    return min(0.95, penalty)


def _safe_int(value: Any, fallback: int = 0) -> int:
    if value is None:
        return fallback
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return fallback


def score_one(text: str, likes: int = 0) -> float:
    """Score a single comment using Q × (1 + L) form."""
    text = (text or "").strip()
    if not text:
        return 0.03

    ell = min(1.0, len(text) / 260.0)
    boost = _compute_authenticity_boost(text)
    penalty = _compute_text_quality_penalty(text)
    # s defaults to 0.5 since LLM sentiment is computed downstream
    quality_base = max(0.03, 0.50 * ell + 0.15 * 0.5 + 0.20 + boost - penalty)
    likes_weight = math.log10(max(0, likes) + 1)
    return quality_base * (1.0 + likes_weight)


def score_comments(comments: Sequence[Mapping[str, Any]]) -> list[float]:
    """Compute per-comment importance scores in input order.

    Returns list[float] with len == len(comments). Empty-text comments
    receive the floor score of 0.03 so they never reach top-K.
    """
    return [score_one(c.get("text", ""), _safe_int(c.get("likes", 0))) for c in comments]


def compute_top_k(n: int) -> int:
    """Adaptive top-K: min(10, ceil(n/3)). Returns 0 if n <= 0."""
    if n <= 0:
        return 0
    return min(10, max(1, math.ceil(n / 3)))


def select_top_k_indices(scores: Sequence[float]) -> list[int]:
    """Return indices of the top-K comments sorted by score descending."""
    n = len(scores)
    k = compute_top_k(n)
    if k == 0:
        return []
    indexed = sorted(enumerate(scores), key=lambda pair: pair[1], reverse=True)
    return [idx for idx, _ in indexed[:k]]


def split_high_other(
    comments: Sequence[Mapping[str, Any]],
    scores: Sequence[float],
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]], int]:
    """Partition comments into (high_importance, other, k).

    Order within each group is descending by score for `high`, original
    order for `other` (preserves authoring chronology in OTHER context).
    """
    if not comments or not scores or len(comments) != len(scores):
        return list(comments), [], 0

    n = len(comments)
    k = compute_top_k(n)
    if k == 0:
        return [], list(comments), 0

    sorted_indices = sorted(range(n), key=lambda i: scores[i], reverse=True)
    high_indices_set = set(sorted_indices[:k])
    high = [comments[i] for i in sorted_indices[:k]]
    other = [comments[i] for i in range(n) if i not in high_indices_set]
    return high, other, k
