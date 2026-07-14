"""
Shared helpers for normal/basic scraping.
"""

from __future__ import annotations

from ...utils.scraper_utils import clean_text

COMMENT_HINTS = (
    "comment", "comments", "reply", "replies", "content", "body",
    "message", "text", "discussion", "review",
)

NEGATIVE_HINTS = (
    "comment count", "comments disabled", "leave a comment",
    "show more comments", "load more comments",
)


def select_first_text(element, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        node = element.select_one(selector)
        if not node:
            continue
        text = clean_text(node.get_text(" ", strip=True))
        if text:
            return text
    return ""
