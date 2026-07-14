"""Template-driven generic comment extractor.

One of the three generic fallback strategies (alongside
:mod:`generic_selector` and :mod:`generic_structured`). This one
infers a "comment row" template by clustering siblings that share
class signatures and engagement markers, then yields the rows whose
shape best matches a typical review/comment card. Useful for sites
whose comment containers do not match the broad selectors used by
``generic_selector`` but do present a clearly repeating template.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from bs4 import BeautifulSoup

from ...config.scraper_models import CommentItem
from ...utils.scraper_utils import clean_text, dedupe_comments
from .generic_common import (
    GENERIC_GROUP_ROOT_SELECTORS,
    GENERIC_ITEM_HINT_RE,
    extract_best_comment_body,
    extract_generic_author,
    extract_generic_timestamp,
    find_generic_review_roots,
    generic_debug,
    looks_like_generic_non_comment_element,
    looks_like_main_post_or_article_body,
    looks_like_navigation_or_taxonomy_text,
    looks_like_aggregated_thread_text,
    looks_like_promotional_or_ui_text,
    reconcile_generic_body_and_author,
    has_explicit_engagement_marker,
    has_explicit_review_card_marker,
    has_review_body_descendant,
    numeric_author_value,
    looks_like_ui_overlay_element,
    node_signature,
    score_generic_comment_item,
)
from .generic_engagement import extract_generic_engagement_score


def extract_generic_template_comments(soup: BeautifulSoup, max_comments: int) -> list[CommentItem]:
    candidate_groups = _find_generic_candidate_groups(soup)
    if not candidate_groups:
        generic_debug("template_groups", group_count=0)
        return []

    scored_groups: list[tuple[float, str, list[CommentItem]]] = []
    group_debug_rows: list[dict[str, Any]] = []
    for root, label in candidate_groups:
        comments, group_debug = _extract_comments_from_generic_group(root, label=label, max_comments=max_comments)
        group_debug_rows.append(group_debug)
        if len(comments) < 2:
            continue
        scored_groups.append((_score_generic_group(root, comments), label, comments))

    if not scored_groups:
        generic_debug("template_groups", group_count=len(candidate_groups), viable_group_count=0)
        return []

    scored_groups.sort(key=lambda item: item[0], reverse=True)
    best_score, best_label, best_comments = scored_groups[0]
    group_debug_rows.sort(key=lambda item: (item.get("accepted_count", 0), item.get("candidate_count", 0)), reverse=True)
    generic_debug(
        "template_groups",
        group_count=len(candidate_groups),
        viable_group_count=len(scored_groups),
        selected_label=best_label,
        selected_score=round(best_score, 3),
        selected_count=len(best_comments),
        group_diagnostics=group_debug_rows[:5],
        sample=[clean_text(comment.text)[:120] for comment in best_comments[:3]],
    )
    return dedupe_comments(best_comments)[:max_comments]


def _find_generic_candidate_groups(soup: BeautifulSoup) -> list[tuple[Any, str]]:
    groups: list[tuple[Any, str]] = []
    seen: set[int] = set()

    def add_group(node, label: str) -> None:
        if not node:
            return
        if looks_like_ui_overlay_element(node):
            return
        node_id = id(node)
        if node_id in seen:
            return
        seen.add(node_id)
        groups.append((node, label))

    for root in find_generic_review_roots(soup):
        add_group(root, "review_root")

    for selector in GENERIC_GROUP_ROOT_SELECTORS:
        for root in soup.select(selector):
            if looks_like_main_post_or_article_body(root):
                continue
            if looks_like_ui_overlay_element(root):
                continue
            if len(clean_text(root.get_text(" ", strip=True))) < 80:
                continue
            add_group(root, f"group_selector:{selector}")

    for parent in soup.find_all(True):
        if parent.name in {"html", "body", "main"}:
            continue
        repeated_children = _find_repeated_item_children(parent)
        if len(repeated_children) >= 3:
            add_group(parent, f"repeat:{parent.name}.{node_signature(parent)}")

    return groups


def _find_repeated_item_children(parent) -> list[Any]:
    direct_children = [child for child in parent.find_all(True, recursive=False) if getattr(child, "name", None)]
    if len(direct_children) < 2:
        return []
    if looks_like_ui_overlay_element(parent):
        return []

    by_signature: dict[str, list[Any]] = {}
    for child in direct_children:
        if child.name in {"script", "style", "noscript"}:
            continue
        signature = node_signature(child)
        if not signature:
            continue
        by_signature.setdefault(signature, []).append(child)

    best_children: list[Any] = []
    best_score = 0.0
    for signature, nodes in by_signature.items():
        if len(nodes) < 2:
            continue

        comment_like_nodes: list[Any] = []
        total_text_len = 0
        for node in nodes:
            if looks_like_ui_overlay_element(node):
                continue
            if looks_like_generic_non_comment_element(node, signature):
                continue
            text = extract_best_comment_body(node)
            if not text:
                continue
            if looks_like_navigation_or_taxonomy_text(text):
                continue
            comment_like_nodes.append(node)
            total_text_len += len(text)

        if len(comment_like_nodes) < 2:
            continue

        avg_len = total_text_len / max(1, len(comment_like_nodes))
        score = len(comment_like_nodes) * min(avg_len, 220) / 80
        if GENERIC_ITEM_HINT_RE.search(signature):
            score += 1.5

        if score > best_score:
            best_score = score
            best_children = comment_like_nodes

    return best_children


def _score_generic_group(root, comments: list[CommentItem]) -> float:
    if looks_like_ui_overlay_element(root):
        return -999.0

    unique_authors = {
        clean_text((comment.user or {}).get("display_name") or "").lower()
        for comment in comments
        if clean_text((comment.user or {}).get("display_name") or "")
    }
    avg_len = sum(len(clean_text(comment.text)) for comment in comments) / max(1, len(comments))
    avg_signal = (
        sum(float((comment.metadata or {}).get("comment_signal_score") or 0.0) for comment in comments)
        / max(1, len(comments))
    )

    score = float(len(comments)) + min(avg_len, 220) / 60
    if GENERIC_ITEM_HINT_RE.search(node_signature(root)):
        score += 2.0
    if looks_like_navigation_or_taxonomy_text(clean_text(root.get_text(" ", strip=True))[:500]):
        score -= 6.0
    if len(unique_authors) >= max(2, len(comments) // 3):
        score += 1.5
    if any(comment.likes for comment in comments):
        score += 0.8
    score += min(avg_signal, 5.0)
    return score


def _extract_comments_from_generic_group(root, label: str, max_comments: int) -> tuple[list[CommentItem], dict[str, Any]]:
    items = _find_repeated_item_children(root)
    if not items:
        return [], {
            "label": label,
            "candidate_count": 0,
            "accepted_count": 0,
            "rejected_reasons": {},
            "accepted_sample": [],
            "rejected_sample": [],
        }

    comments: list[CommentItem] = []
    rejected_reasons: Counter[str] = Counter()
    rejected_sample: list[dict[str, Any]] = []
    accepted_sample: list[dict[str, Any]] = []
    for item in items:
        comment, debug = _build_generic_comment_from_item(item, label=label)
        if comment:
            comments.append(comment)
            if len(accepted_sample) < 3:
                accepted_sample.append(debug)
        else:
            reason = str(debug.get("reason") or "unknown")
            rejected_reasons[reason] += 1
            if len(rejected_sample) < 3:
                rejected_sample.append(debug)
        if len(comments) >= max_comments:
            break
    return comments, {
        "label": label,
        "candidate_count": len(items),
        "accepted_count": len(comments),
        "rejected_reasons": dict(rejected_reasons.most_common(5)),
        "accepted_sample": accepted_sample,
        "rejected_sample": rejected_sample,
    }


def _normalize_template_engagement_value(
    item,
    engagement: int,
    author: str | None,
    timestamp: str | None,
) -> int:
    engagement = int(engagement or 0)
    if engagement <= 0:
        return 0

    has_marker = has_explicit_engagement_marker(item, expected_value=engagement)
    author_num = numeric_author_value(author)
    if author_num is not None and engagement == author_num:
        generic_debug(
            "template_engagement_normalized",
            reason="numeric_author_collision",
            engagement=engagement,
            author=author,
            timestamp=timestamp,
            signature=node_signature(item),
        )
        return 0

    timestamp_num = None
    if timestamp:
        match = re.search(r"\b(\d{1,4})\b", timestamp)
        if match:
            timestamp_num = int(match.group(1))
    if timestamp_num is not None and engagement == timestamp_num and not has_marker:
        generic_debug(
            "template_engagement_normalized",
            reason="timestamp_number_collision",
            engagement=engagement,
            author=author,
            timestamp=timestamp,
            signature=node_signature(item),
        )
        return 0

    if (has_explicit_review_card_marker(item) or has_review_body_descendant(item)) and not has_marker:
        generic_debug(
            "template_engagement_normalized",
            reason="review_card_without_numeric_engagement_marker",
            engagement=engagement,
            author=author,
            timestamp=timestamp,
            signature=node_signature(item),
        )
        return 0

    return engagement


def _build_generic_comment_from_item(item, label: str) -> tuple[CommentItem | None, dict[str, Any]]:
    debug: dict[str, Any] = {
        "label": label,
        "signature": node_signature(item),
        "reason": "unknown",
    }
    if looks_like_ui_overlay_element(item):
        debug["reason"] = "ui_overlay"
        return None, debug
    if looks_like_main_post_or_article_body(item):
        debug["reason"] = "main_post_or_article_body"
        return None, debug

    text = extract_best_comment_body(item)
    if not text:
        debug["reason"] = "no_viable_body"
        return None, debug
    if looks_like_navigation_or_taxonomy_text(text):
        debug["reason"] = "navigation_or_taxonomy_text"
        return None, debug
    if looks_like_aggregated_thread_text(text):
        debug["reason"] = "aggregated_thread_text"
        return None, debug
    if looks_like_promotional_or_ui_text(text):
        debug["reason"] = "promotional_or_ui_text"
        return None, debug

    engagement = extract_generic_engagement_score(
        item,
        text=text,
        node_signature_fn=node_signature,
        generic_debug_fn=generic_debug,
    )
    author = extract_generic_author(item)
    text, author, reconciliation = reconcile_generic_body_and_author(text, author)
    if not text or looks_like_aggregated_thread_text(text) or looks_like_promotional_or_ui_text(text):
        debug["reason"] = "body_invalid_after_reconcile"
        return None, debug

    timestamp = extract_generic_timestamp(item)
    engagement = _normalize_template_engagement_value(
        item,
        engagement=engagement,
        author=author,
        timestamp=timestamp,
    )
    signal_score = score_generic_comment_item(item, text=text, author=author, timestamp=timestamp, engagement=engagement)
    debug.update({
        "text_preview": clean_text(text)[:120],
        "author": author,
        "timestamp": timestamp,
        "likes": engagement,
        "signal_score": round(signal_score, 2),
        "author_reconciled": bool(reconciliation.get("changed")),
    })

    min_signal_score = 2.5
    if has_explicit_review_card_marker(item) or has_review_body_descendant(item):
        min_signal_score = 1.7

    if signal_score < min_signal_score:
        debug["reason"] = "signal_score_too_low"
        return None, debug

    debug["reason"] = "accepted"
    return CommentItem(
        source_comment_id=(
            item.get("data-review-id")
            or item.get("data-bv-review-id")
            or item.get("data-comment-id")
            or item.get("data-id")
            or item.get("id")
        ),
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
            "platform": "Generic",
            "source": "template",
            "group_label": label,
            "signature": node_signature(item),
            "comment_signal_score": round(signal_score, 2),
            "author_reconciled": bool(reconciliation.get("changed")),
        },
    ), debug

