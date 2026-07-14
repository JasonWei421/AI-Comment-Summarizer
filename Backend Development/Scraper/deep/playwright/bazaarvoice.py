"""
Bazaarvoice-specific deep-scrape helpers.

Bazaarvoice (BV) is the rating/review widget vendor used by BestBuy, Agoda,
HomeDepot, Lowe's, and many other large retailers. Their reviews are
served via JSON endpoints (`api.bazaarvoice.com/data/reviews.json` and
similar) which we intercept directly while the page renders.

These helpers only run when `scrape_reviews` is called with a BV-like
platform (`BV_LIKE_PLATFORMS` in `core.py`) — for any other platform the
generic pipeline skips this entire module so non-BV sites don't pay for
unused listeners or selector waits.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from playwright.async_api import Page, Response

from ...utils.scraper_utils import clean_text


logger = logging.getLogger(__name__)


BAZAARVOICE_RESPONSE_HINTS = (
    "api.bazaarvoice.com",
    "/data/reviews.json",
    "reviews.json",
)


def _bv_debug(event: str, **fields: Any) -> None:
    logger.info("[BV DEBUG][%s] %s", event, fields)


def is_bazaarvoice_review_response(url: str) -> bool:
    lowered = url.lower()
    return any(token in lowered for token in BAZAARVOICE_RESPONSE_HINTS)


def extract_bazaarvoice_review_nodes(payload: Any) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if any(
                key in value
                for key in (
                    "ReviewText",
                    "UserNickname",
                    "Title",
                    "SubmissionTime",
                    "ReviewId",
                    "Id",
                )
            ):
                nodes.append(value)
                return
            for nested in value.values():
                walk(nested)
            return
        if isinstance(value, list):
            for nested in value:
                walk(nested)

    walk(payload)
    return nodes


async def _capture_bazaarvoice_response(
    response: Response,
    captured_payloads: list[dict[str, Any]],
) -> None:
    url = response.url
    if not is_bazaarvoice_review_response(url):
        return

    try:
        payload = await response.json()
    except Exception as exc:
        _bv_debug("network_fallback_capture_fail", url=url, error=str(exc))
        return

    review_nodes = extract_bazaarvoice_review_nodes(payload)
    if not review_nodes:
        _bv_debug("network_fallback_capture_skip", url=url, reason="no_review_nodes")
        return

    captured_payloads.append({"url": url, "payload": payload})
    _bv_debug(
        "network_fallback_capture_ok",
        url=url,
        review_node_count=len(review_nodes),
    )


def register_bazaarvoice_response_capture(
    page: Page,
    captured_payloads: list[dict[str, Any]],
    response_tasks: list[asyncio.Task[Any]],
) -> None:
    """
    Attach a `response` listener that buffers any BV review JSON we see.
    Caller is responsible for awaiting `response_tasks` before reading
    `captured_payloads` (use `_drain_response_tasks` from core).
    """
    def _on_response(response: Response) -> None:
        task = asyncio.create_task(_capture_bazaarvoice_response(response, captured_payloads))
        response_tasks.append(task)

        def _cleanup(done_task: asyncio.Task[Any]) -> None:
            try:
                response_tasks.remove(done_task)
            except ValueError:
                pass

        task.add_done_callback(_cleanup)

    page.on("response", _on_response)


def normalize_bazaarvoice_payload_reviews(
    captured_payloads: list[dict[str, Any]],
    page_url: str,
    platform: str,
    max_comments: int,
    *,
    parse_review_fields,
    looks_like_aggregate_block,
) -> list[dict[str, Any]]:
    """
    Convert the buffered BV JSON payloads into the same review-dict shape
    `extract_comments_from_page` produces. `parse_review_fields` and
    `looks_like_aggregate_block` are injected from core to avoid a circular
    import — both live in core.py and apply equally to DOM-extracted and
    network-extracted reviews.
    """
    results: list[dict[str, Any]] = []
    seen: set[str] = set()

    for captured in captured_payloads:
        for node in extract_bazaarvoice_review_nodes(captured.get("payload")):
            raw_text = clean_text(
                node.get("ReviewText")
                or node.get("reviewText")
                or node.get("Text")
                or ""
            )
            if len(raw_text) < 30:
                continue
            if looks_like_aggregate_block(raw_text):
                continue

            author = clean_text(
                node.get("UserNickname")
                or node.get("userNickname")
                or node.get("Author")
                or node.get("author")
                or ""
            ) or None
            title_hint = clean_text(
                node.get("Title")
                or node.get("title")
                or node.get("Headline")
                or ""
            ) or None
            timestamp_hint = clean_text(
                node.get("SubmissionTime")
                or node.get("LastModificationTime")
                or node.get("submissionTime")
                or node.get("Date")
                or ""
            ) or None

            title, timestamp, body_text = parse_review_fields(
                raw_text=raw_text,
                author_hint=author,
                title_hint=title_hint,
                timestamp_hint=timestamp_hint,
            )

            if len(body_text) < 30:
                continue

            unique_key = body_text.lower()[:500]
            if unique_key in seen:
                continue
            seen.add(unique_key)

            likes = int(
                node.get("TotalPositiveFeedbackCount")
                or node.get("HelpfulVoteCount")
                or node.get("TotalFeedbackCount")
                or 0
            )
            results.append(
                {
                    "text": body_text,
                    "author": author,
                    "timestamp": timestamp,
                    "likes": likes,
                    "title": title,
                    "sourceUrl": page_url,
                    "platform": platform,
                }
            )

            if len(results) >= max_comments:
                return results

    return results
