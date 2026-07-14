"""Selector-driven generic comment extractor.

One of the three fallback strategies the generic parser cycles
through (alongside :mod:`generic_template` and
:mod:`generic_structured`). This module walks the DOM using the
broad selector list in ``GENERIC_COMMENT_SELECTORS``, scores each
candidate node against the helpers in :mod:`generic_common`, and
returns a deduplicated list of :class:`CommentItem` records. Best
suited for sites whose comments live directly under a stable parent
container but do not match any platform-specific scraper.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from ...config.scraper_models import CommentItem, GENERIC_COMMENT_SELECTORS
from ...utils.scraper_utils import clean_text
from .generic_common import (
    extract_best_comment_body,
    extract_generic_author,
    extract_generic_timestamp,
    find_generic_review_roots,
    generic_attr_blob,
    generic_debug,
    has_explicit_engagement_marker,
    has_explicit_review_card_marker,
    has_review_body_descendant,
    looks_like_generic_non_comment_element,
    looks_like_main_post_or_article_body,
    looks_like_aggregated_thread_text,
    looks_like_promotional_or_ui_text,
    looks_like_profile_or_action_bundle,
    node_signature,
    numeric_author_value,
    reconcile_generic_body_and_author,
    score_generic_comment_item,
)
from .generic_engagement import extract_generic_engagement_score


_GENERIC_ROOT_PROMOTION_DEBUG_BUDGET = 20


def _normalize_engagement_value(
    root,
    engagement: int,
    author: str | None,
    timestamp: str | None,
    *,
    explicit_review_card: bool,
    review_body_descendant: bool,
) -> int:
    engagement = int(engagement or 0)
    if engagement <= 0:
        return 0

    has_marker = has_explicit_engagement_marker(root, expected_value=engagement)
    author_num = numeric_author_value(author)

    timestamp_num = None
    if timestamp:
        match = re.search(r"\b(\d{1,4})\b", timestamp)
        if match:
            timestamp_num = int(match.group(1))

    if author_num is not None and engagement == author_num:
        generic_debug(
            "engagement_normalized",
            reason="numeric_author_collision",
            engagement=engagement,
            author=author,
            timestamp=timestamp,
            has_marker=has_marker,
            signature=node_signature(root),
        )
        return 0

    if timestamp_num is not None and engagement == timestamp_num and (explicit_review_card or review_body_descendant or not has_marker):
        generic_debug(
            "engagement_normalized",
            reason="timestamp_number_collision",
            engagement=engagement,
            author=author,
            timestamp=timestamp,
            has_marker=has_marker,
            signature=node_signature(root),
        )
        return 0

    if (explicit_review_card or review_body_descendant) and not has_marker:
        generic_debug(
            "engagement_normalized",
            reason="review_card_without_numeric_engagement_marker",
            engagement=engagement,
            author=author,
            timestamp=timestamp,
            signature=node_signature(root),
        )
        return 0

    return engagement


def extract_generic_selector_comments(soup, max_comments: int) -> list[CommentItem]:
    selector_comments: list[CommentItem] = []
    rejected_reasons: Counter[str] = Counter()
    rejected_sample: list[dict[str, Any]] = []
    emitted_roots: set[int] = set()
    evaluated_roots: dict[int, tuple[CommentItem | None, dict[str, Any]]] = {}
    for element, selector in _iter_generic_selector_elements(soup):
        root, promotion_debug = _promote_to_comment_root(element)
        root_id = id(root)

        if root_id in emitted_roots:
            rejected_reasons["duplicate_promoted_root"] += 1
            continue

        cached = evaluated_roots.get(root_id)
        if cached is None:
            comment, debug = _evaluate_generic_selector_root(root, selector)
            debug["promotion"] = promotion_debug
            evaluated_roots[root_id] = (comment, debug)
        else:
            comment, debug = cached

        if comment is None:
            rejected_reasons[str(debug.get("reason") or "unknown")] += 1
            if len(rejected_sample) < 3:
                sample = {
                    "selector": selector,
                    "signature": debug.get("signature"),
                    "text_preview": debug.get("text_preview"),
                    "author": debug.get("author"),
                    "timestamp": debug.get("timestamp"),
                    "likes": debug.get("likes"),
                    "signal_score": debug.get("signal_score"),
                    "reason": debug.get("reason"),
                }
                if "promotion" in debug:
                    sample["promotion"] = debug["promotion"]
                rejected_sample.append(sample)
            continue

        selector_comments.append(comment)
        emitted_roots.add(root_id)
        if len(selector_comments) >= max_comments:
            break

    generic_debug(
        "selector_comments",
        count=len(selector_comments),
        rejected_reasons=dict(rejected_reasons.most_common(5)),
        rejected_sample=rejected_sample,
        sample=[clean_text(comment.text)[:120] for comment in selector_comments[:3]],
    )
    return selector_comments


def _evaluate_generic_selector_root(root, selector: str) -> tuple[CommentItem | None, dict[str, Any]]:
    debug: dict[str, Any] = {
        "selector": selector,
        "signature": node_signature(root),
    }
    root_analysis = _analyze_comment_root_candidate(root)
    explicit_review_card = has_explicit_review_card_marker(root)
    review_body_descendant = has_review_body_descendant(root)
    debug["root_analysis"] = {
        "score": round(float(root_analysis["score"]), 2),
        "text_len": root_analysis["text_len"],
        "direct_comment_cards": root_analysis["direct_comment_cards"],
        "thread_like": root_analysis["thread_like"],
        "single_comment_like": root_analysis["single_comment_like"],
    }
    debug["explicit_review_card"] = explicit_review_card

    if root_analysis["thread_like"]:
        debug["reason"] = "thread_like_root"
        return None, debug

    if looks_like_generic_non_comment_element(root, selector):
        debug["reason"] = "generic_non_comment_element"
        return None, debug
    if looks_like_main_post_or_article_body(root):
        debug["reason"] = "main_post_or_article_body"
        return None, debug
    if not _is_probable_comment_leaf(root):
        debug["reason"] = "not_probable_comment_leaf"
        return None, debug

    text = extract_best_comment_body(root)
    debug["text_preview"] = clean_text(text)[:120]
    if not text:
        debug["reason"] = "no_viable_body"
        return None, debug
    if looks_like_aggregated_thread_text(text):
        debug["reason"] = "aggregated_thread_text"
        return None, debug
    if looks_like_promotional_or_ui_text(text):
        debug["reason"] = "promotional_or_ui_text"
        return None, debug

    engagement = extract_generic_engagement_score(
        root,
        text=text,
        node_signature_fn=node_signature,
        generic_debug_fn=generic_debug,
    )
    author = extract_generic_author(root)
    text, author, reconciliation = reconcile_generic_body_and_author(text, author)
    if reconciliation.get("changed"):
        generic_debug(
            "body_author_reconciled",
            selector=selector,
            signature=node_signature(root),
            inferred_author=reconciliation.get("inferred_author"),
            author=author,
            before=(reconciliation.get("original_text") or "")[:140],
            after=text[:140],
        )
        debug["author_reconciled"] = True
        debug["author_inferred_from_text"] = bool(reconciliation.get("inferred_author"))
        debug["text_preview"] = clean_text(text)[:120]

    if not text or looks_like_aggregated_thread_text(text) or looks_like_promotional_or_ui_text(text):
        debug["reason"] = "body_invalid_after_reconcile"
        return None, debug

    timestamp = extract_generic_timestamp(root)
    engagement = _normalize_engagement_value(
        root,
        engagement=engagement,
        author=author,
        timestamp=timestamp,
        explicit_review_card=explicit_review_card,
        review_body_descendant=review_body_descendant,
    )
    signal_score = score_generic_comment_item(
        root,
        text=text,
        author=author,
        timestamp=timestamp,
        engagement=engagement,
    )

    min_signal_score = 2.5
    if explicit_review_card:
        min_signal_score = 1.4 if (author or timestamp or engagement > 0 or review_body_descendant) else 1.8
    elif review_body_descendant or selector == "[explicit_review_root]":
        min_signal_score = 1.8
    elif root_analysis["score"] >= 5.0 and len(clean_text(text).split()) >= 12:
        min_signal_score = 2.0

    debug.update({
        "author": author,
        "timestamp": timestamp,
        "likes": engagement,
        "signal_score": round(signal_score, 2),
        "min_signal_score": round(min_signal_score, 2),
    })
    if signal_score < min_signal_score:
        debug["reason"] = "signal_score_too_low"
        return None, debug

    source_comment_id = (
        root.get("data-review-id")
        or root.get("data-bv-review-id")
        or root.get("data-comment-id")
        or root.get("data-id")
        or root.get("id")
    )

    debug["reason"] = "accepted"
    return CommentItem(
        source_comment_id=source_comment_id,
        text=text,
        timestamp=timestamp,
        likes=engagement,
        score=engagement,
        user={
            "display_name": author,
            "account_age_days": None,
            "country": None,
        },
        metadata={
            "selector": selector,
            "platform": "Generic",
            "source": "selector",
            "comment_signal_score": round(signal_score, 2),
            "root_signature": node_signature(root),
            "explicit_review_card": explicit_review_card,
            "review_body_descendant": review_body_descendant,
            "author_inferred_from_text": bool(debug.get("author_inferred_from_text")),
        },
    ), debug

def _iter_generic_selector_elements(soup):
    seen: set[int] = set()

    for root in find_generic_review_roots(soup):
        if has_explicit_review_card_marker(root) and _is_promising_selector_element(root):
            root_id = id(root)
            if root_id not in seen:
                seen.add(root_id)
                yield root, "[explicit_review_root]"

        for selector in GENERIC_COMMENT_SELECTORS:
            for element in root.select(selector):
                if not _is_promising_selector_element(element):
                    continue
                element_id = id(element)
                if element_id in seen:
                    continue
                seen.add(element_id)
                yield element, selector

    for selector in GENERIC_COMMENT_SELECTORS:
        for element in soup.select(selector):
            if not _is_promising_selector_element(element):
                continue
            element_id = id(element)
            if element_id in seen:
                continue
            seen.add(element_id)
            yield element, selector


def _is_promising_selector_element(element) -> bool:
    signature = node_signature(element)
    text = clean_text(element.get_text(" ", strip=True))
    explicit_review_card = has_explicit_review_card_marker(element)
    review_body_descendant = has_review_body_descendant(element)

    if looks_like_profile_or_action_bundle(text):
        return False
    if looks_like_promotional_or_ui_text(text[:500]):
        return False

    if _looks_like_real_comment_card(element):
        return True

    if re.search(
        r"comment-box|texteditor|emoji|sort-order|dropdown|detour|trigger|composer|editor|image-link|avatar-image|avatar\\b|button\\b|pagination|filter|sort",
        signature,
        re.IGNORECASE,
    ):
        return False

    role = clean_text(element.get("role") or "").lower()
    if role in {"button", "navigation", "menu", "dialog", "search"} and not explicit_review_card:
        return False

    if len(text) < 3 and not re.search(r"comment|reply|review", signature, re.IGNORECASE):
        return False

    if len(text) > 3500 and not explicit_review_card:
        return False

    direct_cards = _count_direct_comment_card_children(element)
    if direct_cards >= 2 and not explicit_review_card:
        return False

    if review_body_descendant or explicit_review_card:
        return True

    return True

def _promote_to_comment_root(element, max_depth: int = 6):
    global _GENERIC_ROOT_PROMOTION_DEBUG_BUDGET

    current = element
    best = element
    best_analysis = _analyze_comment_root_candidate(element)
    forced_review_card = _find_explicit_review_card_ancestor(element, max_depth=max_depth + 2)
    chain: list[dict[str, Any]] = []
    depth = 0

    while getattr(current, "name", None) and depth <= max_depth:
        analysis = _analyze_comment_root_candidate(current)
        chain.append({
            "depth": depth,
            "signature": analysis["signature"],
            "score": round(float(analysis["score"]), 2),
            "text_len": analysis["text_len"],
            "direct_comment_cards": analysis["direct_comment_cards"],
            "commentish_children": analysis["commentish_children"],
            "thread_like": analysis["thread_like"],
        })

        if analysis["score"] > best_analysis["score"]:
            best = current
            best_analysis = analysis
        elif (
            analysis["score"] >= best_analysis["score"] - 0.05
            and _should_prefer_review_card_root(current, best)
        ):
            best = current
            best_analysis = analysis

        parent = getattr(current, "parent", None)
        if not getattr(parent, "name", None):
            break

        parent_analysis = _analyze_comment_root_candidate(parent)
        if parent_analysis["thread_like"]:
            if analysis["score"] >= best_analysis["score"] - 0.5:
                best = current
                best_analysis = analysis
            break

        if (
            analysis["single_comment_like"]
            and analysis["score"] >= 4.5
            and parent_analysis["score"] <= analysis["score"] + 0.4
        ):
            best = current
            best_analysis = analysis
            break

        current = parent
        depth += 1

    if forced_review_card is not None:
        forced_analysis = _analyze_comment_root_candidate(forced_review_card)
        if not forced_analysis["thread_like"] and forced_analysis["text_len"] <= max(best_analysis["text_len"] + 220, 1600):
            best = forced_review_card
            best_analysis = forced_analysis
            chain.append({
                "depth": "forced",
                "signature": forced_analysis["signature"],
                "score": round(float(forced_analysis["score"]), 2),
                "text_len": forced_analysis["text_len"],
                "direct_comment_cards": forced_analysis["direct_comment_cards"],
                "commentish_children": forced_analysis["commentish_children"],
                "thread_like": forced_analysis["thread_like"],
            })

    if _GENERIC_ROOT_PROMOTION_DEBUG_BUDGET > 0:
        _GENERIC_ROOT_PROMOTION_DEBUG_BUDGET -= 1
        generic_debug(
            "root_promotion",
            original_signature=node_signature(element),
            promoted_signature=node_signature(best),
            promoted_score=round(float(best_analysis["score"]), 2),
            chain=chain[:6],
        )

    return best, {
        "original_signature": node_signature(element),
        "promoted_signature": node_signature(best),
        "promoted_score": round(float(best_analysis["score"]), 2),
    }


def _should_prefer_review_card_root(candidate, current_best) -> bool:
    candidate_is_review_card = has_explicit_review_card_marker(candidate) or _looks_like_real_comment_card(candidate)
    best_is_review_card = has_explicit_review_card_marker(current_best) or _looks_like_real_comment_card(current_best)

    if candidate_is_review_card and not best_is_review_card:
        return True

    candidate_text_len = len(clean_text(candidate.get_text(" ", strip=True)))
    best_text_len = len(clean_text(current_best.get_text(" ", strip=True)))

    candidate_rank = _explicit_review_card_rank(candidate, _analyze_comment_root_candidate(candidate), 0)
    best_rank = _explicit_review_card_rank(current_best, _analyze_comment_root_candidate(current_best), 0)
    if candidate_rank > best_rank:
        return True

    if candidate_is_review_card and best_is_review_card and candidate_text_len > best_text_len + 40:
        return True

    return False

def _analyze_comment_root_candidate(node) -> dict[str, Any]:
    if not getattr(node, "attrs", None):
        return {
            "signature": "",
            "score": -999.0,
            "text_len": 0,
            "direct_comment_cards": 0,
            "commentish_children": 0,
            "thread_like": False,
            "single_comment_like": False,
        }

    signature = node_signature(node)
    text = clean_text(node.get_text(" ", strip=True))
    score = 0.0
    text_len = len(text)
    direct_comment_cards = _count_direct_comment_card_children(node)

    strong_entity = re.search(r"comment[s-].*entity|comment-entity|reply-entity|review-entity", signature, re.IGNORECASE)
    explicit_review_card = has_explicit_review_card_marker(node)

    if re.search(r"comment|reply|review", signature, re.IGNORECASE):
        score += 4.0
    if explicit_review_card:
        score += 2.8
    if strong_entity:
        score += 2.4
    if re.search(r"entity|item|card|message", signature, re.IGNORECASE):
        score += 1.2
    if node.name in {"article", "li"}:
        score += 1.5
    elif explicit_review_card and node.name in {"section", "div"}:
        score += 1.0
    if 30 <= text_len <= 1600:
        score += min(text_len, 500) / 250
    elif text_len > 2200:
        score -= 3.0
    if looks_like_main_post_or_article_body(node):
        score -= 4.0
    if looks_like_profile_or_action_bundle(text):
        score -= 2.5
    if re.search(r"meta|description|header|sort|dropdown|editor|emoji|box|input|composer|trigger|detour", signature, re.IGNORECASE):
        score -= 3.2
    if re.search(r"update-v2|social-activity|feed-shared|feed-update|poll-option", signature, re.IGNORECASE):
        score -= 5.0

    commentish_children = 0
    for child in node.find_all(True, recursive=False):
        child_sig = node_signature(child)
        child_text = clean_text(child.get_text(" ", strip=True))
        if re.search(r"comment|reply|review|content|body|text|footer|action", child_sig, re.IGNORECASE):
            commentish_children += 1
        elif 20 <= len(child_text) <= 800:
            commentish_children += 0.5
    score += min(commentish_children, 4)

    if direct_comment_cards >= 2:
        score -= 6.0
    elif direct_comment_cards == 1:
        score -= 0.8

    if re.search(r"feed|thread|list|poll|update-components|posts?", signature, re.IGNORECASE):
        score -= 2.5

    thread_like = direct_comment_cards >= 2 or (
        re.search(r"feed|thread|list|posts?", signature, re.IGNORECASE)
        and commentish_children >= 2
    )
    single_comment_like = (
        direct_comment_cards == 0
        and not thread_like
        and re.search(r"comment|reply|review", signature, re.IGNORECASE) is not None
        and 20 <= text_len <= 1600
    )

    return {
        "signature": signature,
        "score": score,
        "text_len": text_len,
        "direct_comment_cards": direct_comment_cards,
        "commentish_children": commentish_children,
        "thread_like": thread_like,
        "single_comment_like": single_comment_like,
    }


def _count_direct_comment_card_children(node) -> int:
    count = 0
    for child in node.find_all(True, recursive=False):
        child_text = clean_text(child.get_text(" ", strip=True))
        if len(child_text) < 20:
            continue
        if _looks_like_real_comment_card(child):
            count += 1
    return count


def _looks_like_real_comment_card(node) -> bool:
    signature = node_signature(node)
    if not signature:
        return False
    if has_explicit_review_card_marker(node):
        return True
    if re.search(r"meta|description|header|sort|dropdown|editor|emoji|box|input|composer|trigger|detour", signature, re.IGNORECASE):
        return False
    if re.search(r"comment[s-].*entity|comment-entity|reply-entity|review-entity", signature, re.IGNORECASE):
        return True
    if node.name in {"article", "li"} and re.search(r"comment|reply|review", signature, re.IGNORECASE):
        return True
    return False


def _is_probable_comment_leaf(element) -> bool:
    analysis = _analyze_comment_root_candidate(element)
    if analysis["thread_like"]:
        return False
    if _looks_like_real_comment_card(element):
        return True
    if has_explicit_review_card_marker(element):
        return True

    comment_like_children = 0
    text_like_children = 0

    for child in element.find_all(True, recursive=False):
        if _looks_like_real_comment_card(child):
            comment_like_children += 1

        child_text = clean_text(child.get_text(" ", strip=True))
        if 20 <= len(child_text) <= 1200:
            text_like_children += 1

    if comment_like_children >= 2:
        return False
    if text_like_children >= 4:
        return False
    return True


def _explicit_review_card_rank(node, analysis: dict[str, Any], depth: int) -> tuple[int, int, int, int, int]:
    signature = node_signature(node)
    attrs_blob = generic_attr_blob(node)
    context = f"{signature} {attrs_blob}"

    has_bv_review_id = 1 if re.search(r"\bbv-review-\d+\b", context, re.IGNORECASE) else 0
    has_data_review_id = 1 if re.search(r"\bdata-bv-review-id=\S+|\bdata-review-id=\S+", context, re.IGNORECASE) else 0
    section_bonus = 1 if getattr(node, "name", "") == "section" else 0
    body_bonus = 1 if has_review_body_descendant(node) else 0

    return (
        has_bv_review_id,
        section_bonus,
        has_data_review_id,
        int(round(float(analysis["score"]) * 100)),
        depth + body_bonus,
    )


def _find_explicit_review_card_ancestor(element, max_depth: int = 8):
    current = element
    depth = 0
    best = None
    best_rank = None

    while getattr(current, "name", None) and depth <= max_depth:
        if has_explicit_review_card_marker(current):
            analysis = _analyze_comment_root_candidate(current)
            if not analysis["thread_like"]:
                rank = _explicit_review_card_rank(current, analysis, depth)
                if best_rank is None or rank > best_rank:
                    best = current
                    best_rank = rank
        current = getattr(current, "parent", None)
        depth += 1
    return best

