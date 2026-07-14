"""Engagement-signal extractor for the generic parser.

Reads "helpful / like / upvote / reaction" counters off a comment
node by inspecting ``aria-label`` / ``title`` attributes and nearby
text nodes that look like compact numbers ("1.2k", "342"). The
parsed score is used both by ``score_generic_comment_item`` (to
boost candidates that look like real engagement-bearing comments
rather than navigation links) and by the LLM ranking pipeline as a
``likes`` field.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable

from ...utils.scraper_utils import clean_text, parse_compact_number


logger = logging.getLogger(__name__)
_GENERIC_ENGAGEMENT_DEBUG_BUDGET = 16

ENGAGEMENT_NODE_SELECTORS = (
    "[aria-label*='helpful' i]",
    "[aria-label*='like' i]",
    "[aria-label*='upvote' i]",
    "[aria-label*='vote' i]",
    "[aria-label*='favorite' i]",
    "[aria-label*='reaction' i]",
    "[title*='helpful' i]",
    "[title*='like' i]",
    "[title*='upvote' i]",
    "[title*='vote' i]",
    "[title*='favorite' i]",
    "[title*='reaction' i]",
    "[data-testid*='helpful' i]",
    "[data-testid*='like' i]",
    "[data-testid*='favorite' i]",
    "[data-testid*='vote' i]",
    "[data-testid*='reaction' i]",
    "[class*='helpful' i]",
    "[class*='like' i]",
    "[class*='favorite' i]",
    "[class*='upvote' i]",
    "[class*='vote' i]",
    "[class*='reaction' i]",
)

ENGAGEMENT_CONTEXT_RE = re.compile(
    r"helpful|like|likes|liked|upvote|upvotes|vote|votes|favorite|favorites|reaction|reactions|thumb",
    re.IGNORECASE,
)
NEGATIVE_CONTEXT_RE = re.compile(
    r"reply|replies|comment|comments|view|views|share|shares|repost|reposts|retweet|retweets|"
    r"bookmark|bookmarks|quote|quotes|rating|stars?|review count|followers?|following",
    re.IGNORECASE,
)
NUMBER_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*([kmbw万亿]?)", re.IGNORECASE)


def extract_generic_engagement_score(
    element,
    text: str | None = None,
    node_signature_fn: Callable[[Any], str] | None = None,
    generic_debug_fn: Callable[..., None] | None = None,
) -> int:
    global _GENERIC_ENGAGEMENT_DEBUG_BUDGET

    node_signature_fn = node_signature_fn or (lambda _node: "")
    local_candidates: list[tuple[str, bool, str]] = []
    seen_nodes: set[int] = set()

    for selector in ENGAGEMENT_NODE_SELECTORS:
        for node in element.select(selector):
            node_id = id(node)
            if node_id in seen_nodes:
                continue
            seen_nodes.add(node_id)

            node_text = clean_text(node.get_text(" ", strip=True))
            context = _node_context(node)
            if len(node_text) > 120:
                continue

            # The node itself must look like an engagement control. This is the
            # key guard learned from the site-specific parsers: never parse a
            # bare number from generic footer/action containers unless the
            # node name/attrs/text explicitly says like/helpful/vote.
            if not ENGAGEMENT_CONTEXT_RE.search(context + " " + node_text):
                continue
            if NEGATIVE_CONTEXT_RE.search(context) and not ENGAGEMENT_CONTEXT_RE.search(context):
                continue

            local_candidates.extend(
                _collect_engagement_candidate_values(
                    node,
                    allow_bare_number=True,
                    source_hint="explicit_engagement_node",
                )
            )

    # Only inspect direct children when their class/id/attrs are explicitly
    # engagement-ish. Do not consume arbitrary ".action", ".footer", or bare
    # number children; those caused reply/time/rating collisions.
    for child in element.find_all(True, recursive=False):
        child_text = clean_text(child.get_text(" ", strip=True))
        if not child_text or len(child_text) > 80:
            continue

        context = _node_context(child)
        if not ENGAGEMENT_CONTEXT_RE.search(context + " " + child_text):
            continue
        if NEGATIVE_CONTEXT_RE.search(context) and not ENGAGEMENT_CONTEXT_RE.search(context):
            continue

        local_candidates.extend(
            _collect_engagement_candidate_values(
                child,
                allow_bare_number=True,
                source_hint="direct_child_engagement_node",
            )
        )

    full_text = clean_text(element.get_text(" ", strip=True))
    if full_text and len(full_text) <= 1500 and ENGAGEMENT_CONTEXT_RE.search(full_text):
        local_candidates.append((full_text, False, "element_full_text"))

    best_score = 0
    parsed_hits: list[dict[str, Any]] = []
    for candidate, allow_bare_number, source_hint in local_candidates:
        score = _parse_generic_engagement_text(
            candidate,
            allow_bare_number=allow_bare_number,
            source_hint=source_hint,
        )
        if score is not None:
            best_score = max(best_score, score)
            if len(parsed_hits) < 8:
                parsed_hits.append(
                    {
                        "source": source_hint,
                        "text": clean_text(candidate)[:80],
                        "score": score,
                    }
                )

    should_log_probe = (
        _GENERIC_ENGAGEMENT_DEBUG_BUDGET > 0
        and (
            best_score == 0
            or any(
                ENGAGEMENT_CONTEXT_RE.search(clean_text(candidate))
                for candidate, _allow_bare, _hint in local_candidates
            )
        )
    )
    if should_log_probe:
        _GENERIC_ENGAGEMENT_DEBUG_BUDGET -= 1
        payload = {
            "signature": node_signature_fn(element),
            "body_preview": clean_text(text or "")[:120],
            "full_preview": clean_text(element.get_text(" ", strip=True))[:200],
            "candidate_count": len(local_candidates),
            "candidates": [
                {
                    "source": hint,
                    "allow_bare_number": allow_bare,
                    "text": clean_text(candidate)[:80],
                }
                for candidate, allow_bare, hint in local_candidates[:10]
            ],
            "parsed_hits": parsed_hits,
            "best_score": best_score,
        }
        if generic_debug_fn:
            generic_debug_fn("engagement_probe", **payload)
        else:
            logger.info("[SCRAPER DEBUG][generic_engagement_probe] %s", payload)

    return best_score


def _node_context(node) -> str:
    if not node:
        return ""
    pieces = [getattr(node, "name", "") or ""]
    for key, value in getattr(node, "attrs", {}).items():
        if isinstance(value, list):
            value = " ".join(str(v) for v in value)
        elif value is None:
            value = ""
        pieces.append(f"{key}={value}")
    return clean_text(" ".join(pieces)).lower()


def _collect_engagement_candidate_values(
    node,
    allow_bare_number: bool = False,
    source_hint: str = "unknown",
) -> list[tuple[str, bool, str]]:
    values: list[tuple[str, bool, str]] = []

    if not node:
        return values

    for attr in (
        "aria-label",
        "title",
        "data-count",
        "data-score",
        "data-like",
        "data-likes",
        "data-vote",
        "data-votes",
        "score",
        "value",
        "pretty",
    ):
        value = node.get(attr)
        if isinstance(value, str) and clean_text(value):
            values.append((value, False, f"{source_hint}:{attr}"))

    text = clean_text(node.get_text(" ", strip=True))
    if text:
        values.append((text, allow_bare_number, f"{source_hint}:text"))

    return values


def _parse_generic_engagement_text(
    text: str,
    allow_bare_number: bool = False,
    source_hint: str = "unknown",
) -> int | None:
    lowered = clean_text(text).lower()
    if not lowered:
        return None

    normalized = re.sub(r"[\u00b7\u2022\u2027\u30fb|/]+", " ", lowered)
    normalized = normalized.replace(",", "")

    # Reject obvious non-engagement numeric contexts before looking for bare
    # numbers. If like/helpful/vote is also present, the explicit pair patterns
    # below may still parse the correct number.
    has_engagement_marker = ENGAGEMENT_CONTEXT_RE.search(normalized) is not None
    has_negative_marker = NEGATIVE_CONTEXT_RE.search(normalized) is not None

    explicit_patterns = (
        r"(\d[\d,]*(?:\.\d+)?)\s*([kmbw万亿]?)\s+(?:people|person|users?)?\s*found\s+this\s+helpful",
        r"(?:helpful|likes?|upvotes?|votes?|favorites?|reactions?|thumbs?\s*up)\s*[:：=\-]?\s*(\d[\d,]*(?:\.\d+)?)\s*([kmbw万亿]?)",
        r"(\d[\d,]*(?:\.\d+)?)\s*([kmbw万亿]?)\s*(?:likes?|upvotes?|votes?|favorites?|reactions?|thumbs?\s*up|people\s+found\s+this\s+helpful)",
        r"(?:liked\s+by|recommended\s+by)\s*(\d[\d,]*(?:\.\d+)?)\s*([kmbw万亿]?)",
    )

    if has_engagement_marker:
        for pattern in explicit_patterns:
            match = re.search(pattern, lowered, flags=re.IGNORECASE)
            if not match:
                continue
            score = _parse_number_with_unit(match.group(1), match.group(2) or "")
            if score is not None:
                return score

        if normalized.strip() in {
            "helpful",
            "like",
            "likes",
            "upvote",
            "upvotes",
            "vote",
            "votes",
            "favorite",
            "favorites",
            "reaction",
            "reactions",
        }:
            return 0

    if has_negative_marker and not has_engagement_marker:
        return None

    if allow_bare_number:
        bare = normalized.strip()
        if re.fullmatch(r"\d+(?:\.\d+)?\s*[kmbw万亿]?", bare):
            if source_hint.startswith(("explicit_engagement_node", "direct_child_engagement_node")):
                value = _parse_number_token(bare)
                if value is not None and 0 <= value <= 10_000_000:
                    return value

    return None


def _parse_number_token(text: str) -> int | None:
    match = NUMBER_RE.fullmatch(clean_text(text).replace(",", "").strip())
    if not match:
        return parse_compact_number(text)
    return _parse_number_with_unit(match.group(1), match.group(2) or "")


def _parse_number_with_unit(number: str, unit: str = "") -> int | None:
    try:
        value = float(str(number).replace(",", ""))
    except (TypeError, ValueError):
        return parse_compact_number(f"{number}{unit}") or None

    multiplier = {
        "": 1,
        "k": 1_000,
        "m": 1_000_000,
        "b": 1_000_000_000,
        "w": 10_000,
        "万": 10_000,
        "亿": 100_000_000,
    }.get((unit or "").lower(), 1)

    return int(value * multiplier)
