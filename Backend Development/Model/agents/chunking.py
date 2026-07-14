"""
Handling long comment contexts.

This provides:
- Token/char safe chunking of comment lists.
- A Map-Reduce helper to run an agent over chunks and reduce results.

"""

from __future__ import annotations
from dataclasses import dataclass
from typing import Callable, Iterable, List, Sequence, TypeVar, Optional

T = TypeVar("T")
R = TypeVar("R")


@dataclass(frozen=True)
class ChunkingConfig:
    # Standard estimate: 1 token ~ 4 chars in English.
    chars_per_token: int = 4
    # Budget for input context to leave room for instructions + output.
    max_input_tokens: int = 4000
    min_comments_per_chunk: int = 10
    max_comment_chars: int = 350

# -- Helper --

def _estimate_tokens(text: str, chars_per_token: int) -> int:
    if not text:
        return 0
    return max(1, (len(text) + chars_per_token - 1) // chars_per_token)


def _normalize_comment(c: dict, max_comment_chars: int) -> dict:
    text = (c.get("text") or "").strip()
    if len(text) > max_comment_chars:
        text = text[: max_comment_chars - 1].rstrip() + "…"
    out = dict(c)
    out["text"] = text
    return out

# -- Chunking logic --

def chunk_comments(
    comments: Sequence[dict],
    *,
    config: ChunkingConfig = ChunkingConfig(),
    prompt_overhead_tokens: int = 400,
) -> List[List[dict]]:
    """Split comments into chunks that fit an approximate token budget.
    Process:
    1. Normalize and truncate large comments to max_comment_chars.
    2. Iterate through comments, accumulating into current chunk until adding another would exceed budget.
    3. If a single comment exceeds the budget, put it in its own chunk to ensure progress.
    4. Continue until all comments are chunked.
    Args:
        comments: list of comment dicts with at least a 'text' key
        config: chunking config
        prompt_overhead_tokens: reserved tokens for instructions, themes, etc.
    Returns:
        list of comment chunks
    """

    normalized = [_normalize_comment(c, config.max_comment_chars) for c in comments]
    budget = max(200, config.max_input_tokens - max(0, prompt_overhead_tokens))

    chunks: List[List[dict]] = []
    cur: List[dict] = []
    cur_tokens = 0

    for c in normalized:
        t = _estimate_tokens(c.get("text", ""), config.chars_per_token) + 6

        # too large comment -> put in its own chunk
        if not cur and t >= budget:
            chunks.append([c])
            continue

        if cur and (cur_tokens + t > budget) and (len(cur) >= config.min_comments_per_chunk):
            chunks.append(cur)
            cur = []
            cur_tokens = 0

        cur.append(c)
        cur_tokens += t

    if cur:
        chunks.append(cur)

    return chunks


def map_reduce(
    items: Sequence[T],
    *,
    map_fn: Callable[[T], R],
    reduce_fn: Callable[[List[R]], R],
) -> R:
    """
    Map-reduce helper: applies map_fn to each item, then reduce_fn to the list of results.
    This function is used to run an agent over each chunk of comments, then aggregate the outputs.
    """
    mapped: List[R] = [map_fn(i) for i in items]
    return reduce_fn(mapped)


def reduce_majority_vote(labels: Iterable[str]) -> str:
    """
    Aggregate categorical outputs (sentiment labels) from multiple chunks.

    Args:
        - labels: iterable of string labels (e.g. "positive", "negative", "neutral")
    Returns:
        - The label that appears most frequently. If tie or no labels, returns "neutral".
    """
    counts: dict[str, int] = {}
    for l in labels:
        if not l:
            continue
        counts[l] = counts.get(l, 0) + 1
    if not counts:
        return "neutral"
    return max(counts.items(), key=lambda kv: kv[1])[0]


_SENTIMENT_TONES = ("positive", "neutral", "negative")


def _normalize_tone_distribution(dist: dict[str, float]) -> dict[str, float]:
    values: dict[str, float] = {}
    present: set[str] = set()

    for key in _SENTIMENT_TONES:
        if key not in dist:
            continue
        try:
            value = float(dist.get(key, 0.0))
        except Exception:
            continue
        if value < 0:
            continue
        values[key] = value / 100.0 if value > 1 else value
        present.add(key)

    if not values:
        return {"positive": 0.0, "neutral": 1.0, "negative": 0.0}

    total = sum(values.values())

    if len(present) >= 2 and "neutral" not in present and 0 < total < 1:
        values["neutral"] = 1 - total
        total = 1.0
    elif len(present) >= 2 and "negative" not in present and 0 < total < 1:
        values["negative"] = 1 - total
        total = 1.0
    elif len(present) >= 2 and "positive" not in present and 0 < total < 1:
        values["positive"] = 1 - total
        total = 1.0
    elif present == {"positive"} and 0 < values["positive"] < 1:
        values["negative"] = 1 - values["positive"]
        total = 1.0

    for key in _SENTIMENT_TONES:
        values.setdefault(key, 0.0)

    if total <= 0:
        return {"positive": 0.0, "neutral": 1.0, "negative": 0.0}

    return {key: values[key] / total for key in _SENTIMENT_TONES}


def reduce_weighted_distribution(dists: Iterable[dict[str, float]]) -> dict[str, float]:
    """
    Aggregate weighted distribution outputs (sentiment tone distributions) from multiple chunks.
    Args:
        - dists: iterable of dicts mapping category to float (e.g. {"positive": 0.7, "negative": 0.2, "neutral": 0.1})
    Returns:
        - A single dict with the same keys, where values are averaged and normalized to sum to 1.0.
          If no valid distributions, returns {"positive": 0.0, "negative": 0.0, "neutral": 1.0}.
    """
    totals: dict[str, float] = {key: 0.0 for key in _SENTIMENT_TONES}
    n = 0
    for d in dists:
        if not d:
            continue
        normalized = _normalize_tone_distribution(d)
        n += 1
        for k, v in normalized.items():
            totals[k] = totals.get(k, 0.0) + v
    if n == 0:
        return {"positive": 0.0, "negative": 0.0, "neutral": 1.0}
    # average and normalize
    avg = {k: v / n for k, v in totals.items()}
    s = sum(avg.values())
    if s <= 0:
        return {"positive": 0.0, "negative": 0.0, "neutral": 1.0}
    return {key: avg.get(key, 0.0) / s for key in _SENTIMENT_TONES}

