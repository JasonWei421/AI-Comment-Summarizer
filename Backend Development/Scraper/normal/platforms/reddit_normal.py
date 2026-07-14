"""
Reddit-specific normal/basic scraping helpers.

Fixed version focuses on:
1. More robust Reddit JSON payload handling.
2. Safe score parsing for hidden/string/compact values.
3. DOM extraction that avoids nested-comment text pollution.
4. In-loop dedupe so duplicates do not fill max_comments before final dedupe.
5. Avoiding a second DOM fetch in merge_reddit_basic_sources when HTML is already supplied.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlparse, urlunparse

import requests
from bs4 import BeautifulSoup, Tag

from ...config.scraper_models import CommentItem, DEFAULT_HEADERS
from ...utils.scraper_utils import (
    apply_rank,
    clean_text,
    count_reddit_replies,
    dedupe_comments,
    fetch_html,
    looks_like_comment,
    looks_like_noise_text,
    normalize_timestamp,
    parse_compact_number,
)
from ..shared.common import select_first_text

logger = logging.getLogger(__name__)

REDDIT_COMMENT_CONTAINERS = (
    "shreddit-comment",
    "div[data-testid='comment']",
)

REDDIT_TEXT_SELECTORS = (
    "[slot='comment'] p",
    "[slot='comment']",
    "div[data-testid='comment'] p",
    "div[data-testid='comment']",
    ".md p",
    ".md",
    "[id*='t1_'] .md",
)

REDDIT_AUTHOR_SELECTORS = (
    "a[href*='/user/']",
    "a[href*='/u/']",
    "[data-testid='comment_author_link']",
    "[author]",
)

REDDIT_TIME_SELECTORS = (
    "time",
    "a[data-click-id='timestamp']",
    "faceplate-timeago",
)

REDDIT_SCORE_SELECTORS = (
    "[score]",
    "faceplate-number[pretty]",
    "[data-testid*='vote']",
    "[id*='vote']",
    "[aria-label*='upvote' i]",
    "[aria-label*='score' i]",
)

REDDIT_DOM_TEXT_CLEAN_SELECTORS = (
    "script",
    "style",
    "svg",
    "button",
    "faceplate-tracker",
    "faceplate-dropdown-menu",
    "shreddit-comment-action-row",
    "[slot='commentMeta']",
    "[slot='actionRow']",
    "[data-testid='comment_author_link']",
    "a[data-click-id='timestamp']",
    "time",
    "faceplate-timeago",
)

REDDIT_REMOVED_TEXTS = {"[deleted]", "[removed]", "deleted", "removed"}


def _reddit_debug(stage: str, **fields: Any) -> None:
    logger.info("[REDDIT DEBUG][%s] %s", stage, fields)


def scrape_reddit_comments(
    page_url: str,
    max_comments: int = 100,
    timeout: int = 20,
) -> list[CommentItem]:
    if not page_url or max_comments <= 0:
        return []

    _reddit_debug(
        "comments_start",
        page_url=page_url,
        max_comments=max_comments,
        timeout=timeout,
    )
    comments = _scrape_reddit_comments_via_json(page_url, max_comments=max_comments, timeout=timeout)
    if comments:
        _reddit_debug(
            "comments_json_hit",
            page_url=page_url,
            count=len(comments),
        )
        return comments[:max_comments]

    try:
        html = fetch_html(page_url, timeout=timeout)
        _reddit_debug(
            "comments_dom_fetch_ok",
            page_url=page_url,
            html_bytes=len(html or ""),
        )
    except Exception as exc:
        _reddit_debug(
            "comments_dom_fetch_error",
            page_url=page_url,
            error_type=type(exc).__name__,
            error=str(exc),
        )
        return []

    if _looks_like_reddit_verification_page(html):
        _reddit_debug(
            "comments_verification_blocked",
            page_url=page_url,
            html_bytes=len(html or ""),
        )
        return []

    dom_comments = scrape_reddit_dom_comments(html, max_comments=max_comments)
    _reddit_debug(
        "comments_dom_done",
        page_url=page_url,
        count=len(dom_comments),
    )
    return dom_comments[:max_comments]


def _scrape_reddit_comments_via_json(
    page_url: str,
    max_comments: int = 100,
    timeout: int = 20,
) -> list[CommentItem]:
    if not page_url or max_comments <= 0:
        return []

    comments: list[CommentItem] = []
    json_candidates = _build_reddit_json_candidates(page_url, max_comments=max_comments)
    _reddit_debug(
        "json_candidates",
        page_url=page_url,
        candidates=json_candidates,
    )

    for json_url in json_candidates:
        try:
            response = requests.get(
                json_url,
                headers={
                    **DEFAULT_HEADERS,
                    "Accept": "application/json,text/javascript,*/*;q=0.9",
                },
                timeout=timeout,
            )
            _reddit_debug(
                "json_response",
                page_url=page_url,
                json_url=json_url,
                status_code=response.status_code,
                content_type=response.headers.get("Content-Type"),
            )
            response.raise_for_status()
            data = response.json()
        except Exception as exc:
            _reddit_debug(
                "json_request_error",
                page_url=page_url,
                json_url=json_url,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            continue

        children = _extract_reddit_comment_children(data)
        _reddit_debug(
            "json_children_extracted",
            page_url=page_url,
            json_url=json_url,
            children_count=len(children),
            payload_type=type(data).__name__,
        )
        if not children:
            continue

        comments.clear()
        seen_ids: set[str] = set()
        _walk_reddit_children(
            children,
            comments,
            max_comments,
            page_url=page_url,
            json_url=json_url,
            seen_ids=seen_ids,
        )
        _reddit_debug(
            "json_walk_done",
            page_url=page_url,
            json_url=json_url,
            comment_count=len(comments),
        )
        if comments:
            return apply_rank(dedupe_comments(comments)[:max_comments])

    _reddit_debug(
        "json_empty",
        page_url=page_url,
        candidate_count=len(json_candidates),
    )
    return []


def _build_reddit_json_candidates(page_url: str, max_comments: int) -> list[str]:
    parsed = urlparse(page_url)
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc or "www.reddit.com"
    base_path = (parsed.path or "/").rstrip("/") or "/"

    if not base_path.endswith(".json"):
        base_path = f"{base_path}.json"

    query = f"limit={max(1, min(max_comments, 500))}&sort=top&raw_json=1"
    standard = urlunparse((scheme, netloc, base_path, "", "", ""))
    old_reddit_host = _to_old_reddit_host(netloc)
    old_reddit = urlunparse((scheme, old_reddit_host, base_path, "", "", ""))

    candidates = [f"{standard}?{query}"]
    if old_reddit != standard:
        candidates.append(f"{old_reddit}?{query}")
    return candidates


def _extract_reddit_comment_children(data: Any) -> list[dict[str, Any]]:
    # Classic /r/.../comments/...json payload: [post_listing, comment_listing]
    if isinstance(data, list) and len(data) >= 2:
        listing = data[1]
        if isinstance(listing, dict):
            children = listing.get("data", {}).get("children", []) or []
            return [node for node in children if isinstance(node, dict)]

    if isinstance(data, dict):
        # Some new Reddit bootstrapped payloads expose comments as a model map.
        comments = data.get("comments")
        if isinstance(comments, dict):
            models = comments.get("models", {}).get("comments", {})
            if isinstance(models, dict):
                return [_model_comment_to_listing_node(model) for model in models.values() if isinstance(model, dict)]
            if isinstance(models, list):
                return [_model_comment_to_listing_node(model) for model in models if isinstance(model, dict)]

        page_props = data.get("props", {}).get("pageProps", {})
        post_data = page_props.get("post", {}) if isinstance(page_props, dict) else {}
        if isinstance(post_data, dict):
            comment_tree = post_data.get("commentTree")
            if isinstance(comment_tree, list):
                return [node for node in comment_tree if isinstance(node, dict)]

    return []


def _model_comment_to_listing_node(model: dict[str, Any]) -> dict[str, Any]:
    if model.get("kind") == "t1" and isinstance(model.get("data"), dict):
        return model

    cid = model.get("id") or model.get("commentId") or model.get("name")
    data = {
        "id": str(cid).replace("t1_", "") if cid else None,
        "name": model.get("name") or (f"t1_{cid}" if cid and not str(cid).startswith("t1_") else cid),
        "author": model.get("author") or model.get("authorName") or model.get("userName"),
        "body": model.get("body") or model.get("bodyText") or model.get("text") or model.get("content"),
        "body_html": model.get("bodyHtml") or model.get("body_html"),
        "score": model.get("score") or model.get("upvotes") or model.get("voteCount"),
        "created_utc": model.get("createdUtc") or model.get("created_utc") or model.get("created"),
        "permalink": model.get("permalink"),
        "subreddit": model.get("subreddit"),
        "replies": model.get("replies") or model.get("children"),
        "depth": model.get("depth") or 0,
    }
    return {"kind": "t1", "data": data}


def _looks_like_reddit_verification_page(html: str) -> bool:
    lowered = clean_text(html).lower()
    if not lowered:
        return False

    markers = (
        "reddit - please wait for verification",
        "please wait for verification",
        "requestsubmit()",
        "elements.nameditem(\"solution\")",
        "www.reddit.com/login",
        "blocked by network security",
    )
    return any(marker in lowered for marker in markers)


def _to_old_reddit_host(netloc: str) -> str:
    lowered = (netloc or "").lower()
    if lowered in {"reddit.com", "www.reddit.com", "old.reddit.com"}:
        return "old.reddit.com"
    if lowered.endswith(".reddit.com"):
        return "old.reddit.com"
    return "old.reddit.com"


def _walk_reddit_children(
    nodes: list[dict[str, Any]],
    comments: list[CommentItem],
    max_comments: int,
    parent_id: str | None = None,
    depth: int = 0,
    page_url: str | None = None,
    json_url: str | None = None,
    seen_ids: set[str] | None = None,
):
    if seen_ids is None:
        seen_ids = set()

    for node in nodes:
        if len(comments) >= max_comments:
            return
        if not isinstance(node, dict):
            continue

        kind = node.get("kind")
        if kind and kind != "t1":
            continue

        comment_data = node.get("data", node)
        if not isinstance(comment_data, dict):
            continue

        text = _extract_reddit_json_text(comment_data)
        if not text or text.lower() in REDDIT_REMOVED_TEXTS:
            continue
        if not looks_like_comment(text) or looks_like_noise_text(text):
            continue

        cid = _normalize_reddit_comment_id(
            comment_data.get("name")
            or comment_data.get("id")
            or comment_data.get("commentId")
        )
        dedupe_key = cid or clean_text(text).lower()
        if dedupe_key in seen_ids:
            continue
        seen_ids.add(dedupe_key)

        score = _parse_reddit_score(comment_data.get("score") or comment_data.get("ups") or comment_data.get("upvotes"))
        created = (
            comment_data.get("created_utc")
            or comment_data.get("createdUtc")
            or comment_data.get("created")
        )
        actual_depth = _safe_int(comment_data.get("depth"), default=depth)

        comments.append(CommentItem(
            source_comment_id=cid,
            parent_comment_id=parent_id,
            text=text,
            timestamp=normalize_timestamp(created),
            likes=score,
            replies_count=count_reddit_replies(comment_data.get("replies")),
            score=score,
            is_reply=actual_depth > 0,
            reply_depth=actual_depth,
            user={
                "display_name": comment_data.get("author") or comment_data.get("authorName"),
                "account_age_days": None,
                "country": None,
            },
            metadata={
                "platform": "Reddit",
                "permalink": comment_data.get("permalink"),
                "subreddit": comment_data.get("subreddit"),
                "source": "json-api",
                "source_url": page_url,
                "json_url": json_url,
            },
        ))

        replies = comment_data.get("replies")
        reply_children = _extract_reply_children(replies)
        if reply_children:
            _walk_reddit_children(
                reply_children,
                comments,
                max_comments,
                parent_id=cid,
                depth=actual_depth + 1,
                page_url=page_url,
                json_url=json_url,
                seen_ids=seen_ids,
            )


def _extract_reddit_json_text(comment_data: dict[str, Any]) -> str:
    raw_text = comment_data.get("body") or comment_data.get("bodyText") or comment_data.get("text")
    if raw_text:
        return clean_text(str(raw_text))

    body_html = comment_data.get("body_html") or comment_data.get("bodyHtml")
    if body_html:
        return clean_text(BeautifulSoup(str(body_html), "html.parser").get_text(" ", strip=True))

    return ""


def _normalize_reddit_comment_id(value: Any) -> str | None:
    if value is None:
        return None
    text = clean_text(str(value))
    if not text:
        return None
    if text.startswith("t1_"):
        return text[3:]
    return text


def _parse_reddit_score(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)

    text = clean_text(str(value)).lower()
    if not text or text in {"score hidden", "hidden", "vote", "votes", "upvote", "upvotes"}:
        return 0

    text = text.replace(",", "").replace("，", "")
    parsed = parse_compact_number(text)
    if parsed is not None:
        return parsed

    match = re.search(r"(-?\d+(?:\.\d+)?\s*[kmb]?)", text)
    if not match:
        return 0
    parsed = parse_compact_number(match.group(1))
    return parsed if parsed is not None else 0


def _safe_int(value: Any, *, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _extract_reply_children(replies: Any) -> list[dict[str, Any]]:
    if not replies:
        return []
    if isinstance(replies, dict):
        if "data" in replies:
            children = replies.get("data", {}).get("children", []) or []
            return [node for node in children if isinstance(node, dict)]
        children = replies.get("children", [])
        if isinstance(children, list):
            return [node if node.get("kind") else _model_comment_to_listing_node(node) for node in children if isinstance(node, dict)]
    if isinstance(replies, list):
        return [node if node.get("kind") else _model_comment_to_listing_node(node) for node in replies if isinstance(node, dict)]
    return []


def scrape_reddit_dom_comments(html: str, max_comments: int = 100) -> list[CommentItem]:
    if not html or max_comments <= 0:
        return []

    soup = BeautifulSoup(html, "html.parser")
    comments: list[CommentItem] = []
    selector_hits: dict[str, int] = {}
    seen_keys: set[str] = set()
    skipped_duplicate_count = 0
    skipped_promoted_count = 0
    skipped_noise_count = 0

    for selector in REDDIT_COMMENT_CONTAINERS:
        elements = soup.select(selector)
        selector_hits[selector] = len(elements)
        for element in elements:
            if len(comments) >= max_comments:
                break
            if not isinstance(element, Tag):
                continue

            if _is_promoted_reddit_comment(element):
                skipped_promoted_count += 1
                continue

            text = _extract_reddit_dom_text(element)
            if not text or text.lower() in REDDIT_REMOVED_TEXTS:
                skipped_noise_count += 1
                continue
            if not looks_like_comment(text) or looks_like_noise_text(text):
                skipped_noise_count += 1
                continue

            author = _extract_reddit_dom_author(element) or None
            timestamp_text = _extract_reddit_dom_timestamp(element)
            likes = _extract_reddit_dom_score(element)

            source_comment_id = _normalize_reddit_comment_id(
                element.get("thingid")
                or element.get("data-fullname")
                or element.get("id")
                or element.get("data-comment-id")
                or element.get("comment-id")
            )

            stable_key = "|".join(
                filter(
                    None,
                    [
                        source_comment_id or "",
                        clean_text(author).lower() if author else "",
                        clean_text(text).lower(),
                        clean_text(timestamp_text).lower(),
                    ],
                )
            )
            dedupe_key = stable_key or f"node-{id(element)}"
            if dedupe_key in seen_keys:
                skipped_duplicate_count += 1
                continue
            seen_keys.add(dedupe_key)

            reply_depth = _extract_reddit_dom_depth(element)
            is_reply = reply_depth > 0

            comments.append(CommentItem(
                source_comment_id=source_comment_id,
                text=text,
                timestamp=normalize_timestamp(timestamp_text) if timestamp_text else None,
                likes=likes,
                score=likes,
                is_reply=is_reply,
                reply_depth=reply_depth,
                user={
                    "display_name": author,
                    "account_age_days": None,
                    "country": None,
                },
                metadata={
                    "platform": "Reddit",
                    "source": "dom",
                    "selector": selector,
                },
            ))

        if len(comments) >= max_comments:
            break

    _reddit_debug(
        "dom_done",
        max_comments=max_comments,
        selector_hits=selector_hits,
        extracted_count=len(comments),
        skipped_duplicate_count=skipped_duplicate_count,
        skipped_promoted_count=skipped_promoted_count,
        skipped_noise_count=skipped_noise_count,
    )
    return apply_rank(dedupe_comments(comments)[:max_comments])


def _extract_reddit_dom_text(element: Tag) -> str:
    # For shreddit-comment, prefer the direct slot='comment' child so nested
    # replies are not concatenated into the parent comment body.
    direct_slot = element.find(attrs={"slot": "comment"}, recursive=False)
    if isinstance(direct_slot, Tag):
        text = _clean_reddit_dom_text_node(direct_slot)
        if text:
            return text

    # Remove nested comments before fallback extraction.
    fragment = BeautifulSoup(str(element), "html.parser")
    root = fragment.find(element.name, attrs=_copy_identifying_attrs(element)) or fragment.find(element.name)
    if not isinstance(root, Tag):
        root = fragment

    for nested in list(root.select("shreddit-comment, div[data-testid='comment']")):
        if nested is root:
            continue
        nested.decompose()

    for selector in REDDIT_TEXT_SELECTORS:
        node = root.select_one(selector) if isinstance(root, Tag) else None
        if not isinstance(node, Tag):
            continue
        text = _clean_reddit_dom_text_node(node)
        if text:
            return text

    return ""


def _copy_identifying_attrs(element: Tag) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for key in ("thingid", "data-fullname", "id", "data-comment-id", "comment-id"):
        value = element.get(key)
        if isinstance(value, str) and value:
            attrs[key] = value
    return attrs


def _clean_reddit_dom_text_node(node: Tag) -> str:
    fragment = BeautifulSoup(str(node), "html.parser")
    for selector in REDDIT_DOM_TEXT_CLEAN_SELECTORS:
        for noisy in fragment.select(selector):
            noisy.decompose()
    text = clean_text(fragment.get_text(" ", strip=True))
    if text.lower() in REDDIT_REMOVED_TEXTS:
        return ""
    return text


def _extract_reddit_dom_author(element: Tag) -> str:
    author_attr = element.get("author") or element.get("data-author")
    if isinstance(author_attr, str) and clean_text(author_attr):
        return clean_text(author_attr)

    author = select_first_text(element, REDDIT_AUTHOR_SELECTORS)
    if author.lower().startswith("u/"):
        return author[2:]
    return author


def _extract_reddit_dom_timestamp(element: Tag) -> str:
    for selector in REDDIT_TIME_SELECTORS:
        node = element.select_one(selector)
        if not isinstance(node, Tag):
            continue
        value = (
            node.get("datetime")
            or node.get("timestamp")
            or node.get("ts")
            or node.get("title")
            or node.get_text(" ", strip=True)
        )
        value = clean_text(value)
        if value:
            return value
    return ""


def _extract_reddit_dom_depth(element: Tag) -> int:
    for attr in ("depth", "data-depth", "comment-depth", "aria-level"):
        value = element.get(attr)
        if value is None:
            continue
        depth = _safe_int(value, default=0)
        if attr == "aria-level" and depth > 0:
            return max(0, depth - 1)
        return max(0, depth)

    parent_count = 0
    parent = element.find_parent("shreddit-comment")
    while isinstance(parent, Tag):
        parent_count += 1
        parent = parent.find_parent("shreddit-comment")
    return parent_count


def _is_promoted_reddit_comment(element: Tag) -> bool:
    marker_text = clean_text(element.get_text(" ", strip=True)).lower()
    if "promoted" in marker_text and len(marker_text) < 300:
        return True

    author = _extract_reddit_dom_author(element).lower()
    if author in {"promoted", "u/promoted"}:
        return True

    labels = " ".join(
        str(v) for k, v in element.attrs.items()
        if k in {"aria-label", "data-testid", "class", "slot"}
    ).lower()
    if "promoted" in labels or "advertisement" in labels:
        return True

    return False


def _extract_reddit_dom_score(element: Tag) -> int:
    direct_score = (
        element.get("score")
        or element.get("data-score")
        or element.get("upvotes")
        or element.get("data-upvotes")
    )
    parsed = _parse_reddit_score(direct_score)
    if parsed != 0:
        return parsed

    best = 0
    for selector in REDDIT_SCORE_SELECTORS:
        for candidate in element.select(selector):
            if not isinstance(candidate, Tag):
                continue
            values = [
                candidate.get("score"),
                candidate.get("pretty"),
                candidate.get("aria-label"),
                candidate.get("title"),
                candidate.get_text(" ", strip=True),
            ]
            for value in values:
                parsed = _parse_reddit_score(value)
                best = max(best, parsed)
    return best


def merge_reddit_basic_sources(
    html: str,
    page_url: str,
    max_comments: int = 100,
) -> list[CommentItem]:
    dom_comments = scrape_reddit_dom_comments(html, max_comments=max_comments)
    if len(dom_comments) >= max_comments:
        return dom_comments[:max_comments]

    try:
        # HTML is already supplied by the caller, so only try the JSON endpoint here.
        api_comments = _scrape_reddit_comments_via_json(page_url, max_comments=max_comments)
    except Exception as exc:
        _reddit_debug(
            "merge_json_error",
            page_url=page_url,
            error_type=type(exc).__name__,
            error=str(exc),
        )
        api_comments = []

    if not api_comments:
        return dom_comments[:max_comments]

    merged = dedupe_comments(dom_comments + api_comments)
    return apply_rank(merged[:max_comments])
