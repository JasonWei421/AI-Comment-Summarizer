"""
Bilibili-specific deep-scrape helpers.

Lives outside the generic adaptive scraper because the API endpoint
(`api.bilibili.com/x/v2/reply/main`) and the cursor pagination protocol are
unique to Bilibili. The generic adaptive layer detects relevant follow-up
URLs and dispatches to `fetch_bilibili_reply_pages` only when the platform is
Bilibili — every other site short-circuits to an empty list without touching
network.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from ...config.scraper_models import CommentItem, DEFAULT_HEADERS
from ...utils.scraper_utils import apply_rank, clean_text, dedupe_comments

logger = logging.getLogger(__name__)


def _first_query_value(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key) or []
    if not values:
        return None
    value = clean_text(values[0])
    return value or None


def fetch_bilibili_reply_pages(
    response_url: str,
    *,
    max_comments: int,
    platform: str,
    referer: str,
    cancel_event=None,
    extract_comment_items_from_json,
    check_cancelled,
) -> list[CommentItem]:
    """
    Page through `api.bilibili.com/x/v2/reply/main` for the given oid/type seed.

    `extract_comment_items_from_json` and `check_cancelled` are injected from
    the adaptive module to avoid a circular import — both live there.
    """
    check_cancelled(cancel_event, "bilibili_reply_pages_start")
    parsed = urlparse(response_url)
    if "api.bilibili.com" not in parsed.netloc or "/x/v2/reply/" not in parsed.path:
        return []

    query = parse_qs(parsed.query)
    oid = _first_query_value(query, "oid")
    reply_type = _first_query_value(query, "type") or "1"
    if not oid:
        return []

    items: list[CommentItem] = []
    next_value = "0"
    mode = "2"
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept-Language": DEFAULT_HEADERS.get("Accept-Language", "en-US,en;q=0.9"),
        "Referer": referer,
        "Origin": "https://www.bilibili.com",
    }
    max_pages = min(25, max(1, (max_comments // 12) + 4))

    for _page_idx in range(max_pages):
        check_cancelled(cancel_event, f"bilibili_reply_page_{_page_idx}_start")
        params = {
            "oid": oid,
            "type": reply_type,
            "mode": mode,
            "next": next_value,
        }
        url = f"https://api.bilibili.com/x/v2/reply/main?{urlencode(params)}"
        try:
            response = requests.get(url, headers=headers, timeout=20)
            response.raise_for_status()
            payload: Any = response.json()
        except Exception:
            break
        check_cancelled(cancel_event, f"bilibili_reply_page_{_page_idx}_after_request")
        if isinstance(payload, dict) and payload.get("code") not in (0, None):
            break

        page_items = extract_comment_items_from_json(
            payload,
            max_comments=max_comments - len(items),
            platform=platform,
            source_url=url,
        )
        if page_items:
            items = dedupe_comments(items + page_items)[:max_comments]

        cursor = ((payload.get("data") or {}).get("cursor") or {}) if isinstance(payload, dict) else {}
        next_raw = cursor.get("next")
        is_end = bool(cursor.get("is_end"))
        if is_end or next_raw in (None, "", 0, "0") or len(items) >= max_comments:
            break
        next_value = str(next_raw)

    return apply_rank(items[:max_comments])
