"""Normalizer for Apify dataset items returned from store Actors.

Each downstream Apify store Actor (axesso_data Amazon, streamers
YouTube, clearpath Reddit, ...) returns its own dataset shape. This
module walks well-known nested field paths (``data.text``,
``reviewerName``, ``rating``, ...) and produces a uniform comment
dict the deep pipeline can merge with locally scraped data without
caring which Actor produced what.
"""

from __future__ import annotations

from typing import Any

from ...utils.scraper_utils import clean_text, normalize_timestamp, parse_compact_number


def _extract_nested_value(record: dict[str, Any], field_paths: tuple[str, ...]) -> Any:
    for path in field_paths:
        current: Any = record
        matched = True
        for segment in path.split("."):
            if isinstance(current, dict) and segment in current:
                current = current[segment]
            else:
                matched = False
                break
        if matched:
            return current
    return None


def _extract_first_string(record: dict[str, Any], field_paths: tuple[str, ...]) -> str | None:
    for value in (_extract_nested_value(record, (field_path,)) for field_path in field_paths):
        if isinstance(value, str):
            cleaned = clean_text(value)
            if cleaned:
                return cleaned
    return None


def _extract_first_number(record: dict[str, Any], field_paths: tuple[str, ...]) -> int | None:
    for value in (_extract_nested_value(record, (field_path,)) for field_path in field_paths):
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str):
            parsed = parse_compact_number(value)
            if parsed is not None:
                return parsed
    return None


def _merge_title_and_text(title: str | None, text: str | None) -> str | None:
    cleaned_title = clean_text(title) if title else ""
    cleaned_text = clean_text(text) if text else ""

    if cleaned_text:
        return cleaned_text
    if cleaned_title:
        return cleaned_title
    return None


def _flatten_item_records(item: dict[str, Any]) -> list[dict[str, Any]]:
    for comments_key in ("comments", "postComments"):
        comments = item.get(comments_key)
        if not isinstance(comments, list):
            continue

        flattened: list[dict[str, Any]] = []
        for comment in comments:
            if not isinstance(comment, dict):
                continue
            merged = dict(comment)
            merged.setdefault("platform", item.get("platform"))
            merged.setdefault("pageUrl", item.get("pageUrl"))
            merged.setdefault("sourceUrl", item.get("sourceUrl"))
            merged.setdefault("postUrl", item.get("postUrl") or item.get("url"))
            flattened.append(merged)
        if flattened:
            return flattened

    return [item]


def _normalize_single_item(item: dict[str, Any], platform: str, source_url: str) -> dict[str, Any]:
    title = _extract_first_string(
        item,
        (
            "title",
            "headline",
            "reviewTitle",
            "reviewHeadline",
            "commentTitle",
            "snippet.title",
        ),
    )
    text = _extract_first_string(
        item,
        (
            "text",
            "comment",
            "commentText",
            "body",
            "content",
            "message",
            "commentary",
            "commentaryText",
            "commentHtml",
            "commentaryHtml",
            "comment.text",
            "comment.body",
            "commentary.text",
            "reviewText",
            "reviewBody",
            "review.text",
            "review.body",
            "review.comment",
            "review.pros",
            "review.cons",
            "description",
            "caption",
            "textDisplay",
            "snippet.textDisplay",
            "snippet.description",
            "node.text",
        ),
    )
    author = _extract_first_string(
        item,
        (
            "author",
            "authorName",
            "userName",
            "username",
            "reviewerName",
            "displayName",
            "actorName",
            "profileName",
            "name",
            "fullName",
            "user.name",
            "user.username",
            "user.displayName",
            "author.name",
            "author.username",
            "author.title",
            "actor.name",
            "actor.title",
            "profile.name",
            "owner.displayName",
            "snippet.authorDisplayName",
        ),
    )
    timestamp_raw = _extract_first_string(
        item,
        (
            "timestamp",
            "createdAt",
            "date",
            "publishedAt",
            "created_time",
            "reviewDate",
            "reviewedAt",
            "submittedAt",
            "postedAt",
            "commentedAt",
            "time",
            "takenAt",
            "snippet.publishedAt",
        ),
    )
    item_platform = _extract_first_string(item, ("platform",)) or platform
    item_source_url = _extract_first_string(
        item,
        (
            "sourceUrl",
            "pageUrl",
            "postUrl",
            "post.url",
            "url",
            "source",
        ),
    ) or source_url
    likes = _extract_first_number(
        item,
        (
            "likes",
            "likeCount",
            "score",
            "upvotes",
            "helpfulVotes",
            "helpfulCount",
            "thumbsUpCount",
            "reactionCount",
            "reactionsCount",
            "numLikes",
            "likesCount",
            "statistics.likeCount",
        ),
    )
    source_comment_id = _extract_first_string(
        item,
        (
            "id",
            "commentId",
            "comment_id",
            "reviewId",
            "review_id",
            "tweetId",
            "shortCode",
            "node.id",
            "comment.id",
            "review.id",
        ),
    )

    normalized = {
        "text": _merge_title_and_text(title=title, text=text),
        "author": author,
        "timestamp": normalize_timestamp(timestamp_raw) if timestamp_raw else None,
        "likes": likes if likes is not None else None,
        "title": title,
        "source_comment_id": source_comment_id,
        "sourceUrl": item_source_url,
        "platform": item_platform,
        "metadata": {
            "source": "apify_specialized",
            "platform": item_platform,
            "source_url": item_source_url,
            "source_comment_id": source_comment_id,
        },
    }
    return normalized


def normalize_apify_results(items: list[dict], platform: str, source_url: str) -> list[dict]:
    normalized: list[dict[str, Any]] = []

    for item in items:
        if not isinstance(item, dict):
            continue

        for flattened_item in _flatten_item_records(item):
            normalized_item = _normalize_single_item(
                flattened_item,
                platform=platform,
                source_url=source_url,
            )
            if not normalized_item.get("text"):
                continue
            normalized.append(normalized_item)

    return normalized
