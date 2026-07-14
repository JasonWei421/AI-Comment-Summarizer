"""Structured-data (JSON-LD) generic comment extractor.

Third of the three generic fallback strategies. Scans every
``<script type="application/ld+json">`` block on the page for
schema.org ``Review`` / ``Comment`` objects and lifts their
``reviewBody`` / ``author`` / ``datePublished`` fields directly,
bypassing DOM heuristics entirely. Highest precision when the site
exposes structured review data — many e-commerce platforms do —
and acts as a robust complement to :mod:`generic_selector` and
:mod:`generic_template`.
"""

from __future__ import annotations

import json
import re
from html import unescape
from html.parser import HTMLParser
from typing import Any, Callable

from ...config.scraper_models import CommentItem
from ...utils.scraper_utils import clean_text, dedupe_comments, looks_like_comment, normalize_timestamp
from ..shared.common import COMMENT_HINTS, NEGATIVE_HINTS
from .generic_common import sanitize_generic_body_text


_JSON_LD_SCRIPT_RE = re.compile(
    r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    flags=re.IGNORECASE | re.DOTALL,
)


def extract_generic_structured_comments(
    html: str,
    max_comments: int,
    looks_like_promotional_or_ui_text: Callable[[str], bool],
    looks_like_aggregated_thread_text: Callable[[str], bool],
) -> list[CommentItem]:
    structured: list[CommentItem] = []
    structured.extend(_extract_json_ld_comments(html, looks_like_promotional_or_ui_text))
    structured.extend(_extract_microdata_reviews(html, looks_like_promotional_or_ui_text))

    if len(structured) < max_comments:
        structured.extend(
            _extract_html_comments(
                html,
                looks_like_promotional_or_ui_text,
                looks_like_aggregated_thread_text,
            )
        )

    structured = [
        comment for comment in dedupe_comments(structured)
        if clean_text(comment.text)
        and not looks_like_promotional_or_ui_text(comment.text)
        and not looks_like_aggregated_thread_text(comment.text)
    ]
    return structured[:max_comments]


def _extract_json_ld_comments(
    html: str,
    looks_like_promotional_or_ui_text: Callable[[str], bool],
) -> list[CommentItem]:
    comments: list[CommentItem] = []
    for match in _JSON_LD_SCRIPT_RE.findall(html):
        payloads = _safe_json_loads_maybe_many(unescape(match.strip()))
        for payload in payloads:
            comments.extend(_collect_comment_items_from_json(payload, looks_like_promotional_or_ui_text))

    return comments


def _safe_json_loads_maybe_many(raw: str) -> list[Any]:
    try:
        return [json.loads(raw)]
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    payloads: list[Any] = []
    index = 0
    while index < len(raw):
        try:
            obj, end = decoder.raw_decode(raw, index)
            payloads.append(obj)
            index = end
            while index < len(raw) and raw[index] in " \t\r\n":
                index += 1
        except json.JSONDecodeError:
            index += 1
    return payloads


def _collect_comment_items_from_json(
    node: Any,
    looks_like_promotional_or_ui_text: Callable[[str], bool],
) -> list[CommentItem]:
    results: list[CommentItem] = []

    if isinstance(node, dict):
        node_type = str(node.get("@type", "")).lower()
        if node_type in ("comment", "review", "userreview"):
            text_field = node.get("reviewBody") or node.get("text") or ""
            text = clean_text(str(text_field))
            if looks_like_comment(text) and not looks_like_promotional_or_ui_text(text):
                author = None
                author_node = node.get("author")
                if isinstance(author_node, dict):
                    author = author_node.get("name")
                elif isinstance(author_node, str):
                    author = author_node

                results.append(
                    CommentItem(
                        source_comment_id=str(node.get('@id') or node.get('url') or '') or None,
                        text=text,
                        timestamp=normalize_timestamp(node.get("dateCreated") or node.get("datePublished")),
                        user={"display_name": author, "account_age_days": None, "country": None},
                        metadata={
                            "platform": "Generic",
                            "source": "json-ld",
                            "url": node.get("url"),
                            "rating": _extract_rating(node),
                        },
                    )
                )

        for value in node.values():
            results.extend(_collect_comment_items_from_json(value, looks_like_promotional_or_ui_text))

    elif isinstance(node, list):
        for item in node:
            results.extend(_collect_comment_items_from_json(item, looks_like_promotional_or_ui_text))

    return results


def _extract_rating(node: dict[str, Any]):
    rating = node.get("reviewRating") or node.get("rating")
    if isinstance(rating, dict):
        return rating.get("ratingValue")
    return rating


def _extract_microdata_reviews(
    html: str,
    looks_like_promotional_or_ui_text: Callable[[str], bool],
) -> list[CommentItem]:
    parser = _MicrodataReviewParser(looks_like_promotional_or_ui_text)
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        pass
    return parser.records


class _MicrodataReviewParser(HTMLParser):
    def __init__(self, looks_like_promotional_or_ui_text: Callable[[str], bool]):
        super().__init__()
        self.looks_like_promotional_or_ui_text = looks_like_promotional_or_ui_text
        self.scopes: list[dict[str, Any]] = []
        self.records: list[CommentItem] = []
        self._prop_depth: list[tuple[str, int, list[str]]] = []

    def handle_starttag(self, tag, attrs):
        attr_map = {key: (value or "") for key, value in attrs}
        if "itemscope" in attr_map or "itemtype" in attr_map:
            item_type = attr_map.get("itemtype", "").lower()
            if "review" in item_type or "comment" in item_type:
                self.scopes.append({"itemtype": item_type, "fields": {}, "depth": 0})
            else:
                self.scopes.append({"itemtype": "__other__", "fields": {}, "depth": 0})

        if self.scopes:
            self.scopes[-1]["depth"] += 1

        item_prop = attr_map.get("itemprop")
        if item_prop and self.scopes and self.scopes[-1]["itemtype"] != "__other__":
            if attr_map.get("content"):
                self.scopes[-1]["fields"].setdefault(item_prop, attr_map["content"])
            elif item_prop in ("url", "href") and attr_map.get("href"):
                self.scopes[-1]["fields"].setdefault(item_prop, attr_map["href"])
            else:
                self._prop_depth.append((item_prop, self.scopes[-1]["depth"], []))

    def handle_endtag(self, tag):
        while self._prop_depth and self.scopes and self._prop_depth[-1][1] >= self.scopes[-1]["depth"]:
            item_prop, _, buffer = self._prop_depth.pop()
            text = clean_text(" ".join(buffer))
            if text and item_prop not in self.scopes[-1]["fields"]:
                self.scopes[-1]["fields"][item_prop] = text

        if self.scopes:
            self.scopes[-1]["depth"] -= 1
            if self.scopes[-1]["depth"] == 0:
                scope = self.scopes.pop()
                if scope["itemtype"] == "__other__":
                    return

                fields = scope["fields"]
                body = fields.get("reviewBody") or fields.get("description") or fields.get("text")
                if body and looks_like_comment(body) and not self.looks_like_promotional_or_ui_text(body):
                    self.records.append(
                        CommentItem(
                            source_comment_id=fields.get('url') or fields.get('href'),
                            text=clean_text(body),
                            timestamp=normalize_timestamp(fields.get("datePublished") or fields.get("dateCreated")),
                            user={
                                "display_name": fields.get("author"),
                                "account_age_days": None,
                                "country": None,
                            },
                            metadata={
                                "platform": "Generic",
                                "source": "microdata",
                                "rating": fields.get("ratingValue"),
                            },
                        )
                    )

    def handle_data(self, data):
        for entry in self._prop_depth:
            entry[2].append(data)


class _CommentHTMLParser(HTMLParser):
    def __init__(
        self,
        looks_like_promotional_or_ui_text: Callable[[str], bool],
        looks_like_aggregated_thread_text: Callable[[str], bool],
    ):
        super().__init__()
        self.looks_like_promotional_or_ui_text = looks_like_promotional_or_ui_text
        self.looks_like_aggregated_thread_text = looks_like_aggregated_thread_text
        self.comments: list[str] = []
        self._depth = 0
        self._buffer: list[str] = []

    def handle_starttag(self, tag, attrs):
        attr_map = {key: (value or "") for key, value in attrs}
        blob = " ".join([tag] + list(attr_map.keys()) + list(attr_map.values())).lower()
        if any(bad in blob for bad in NEGATIVE_HINTS):
            return
        if any(hint in blob for hint in COMMENT_HINTS):
            if self._depth == 0:
                self._buffer = []
            self._depth += 1
        elif self._depth > 0:
            self._depth += 1

    def handle_endtag(self, tag):
        if self._depth == 0:
            return
        self._depth -= 1
        if self._depth == 0:
            raw_text = clean_text(" ".join(self._buffer))
            # The template/selector paths run sanitize_generic_body_text via
            # extract_best_comment_body. The html.parser path was missing this
            # step, so trailing UI footers ("· likes", "5 likes Reply 12 view
            # replies", "Copy link Report Share Follow") leaked through this
            # extractor while being stripped by the others. Apply the same
            # sanitization here for consistency.
            text = sanitize_generic_body_text(raw_text)
            action_hits = len(re.findall(r"\b(?:reply|like|share|follow|show more|copy link|report)\b", text.lower()))
            if (
                text
                and looks_like_comment(text)
                and action_hits < 4
                and not self.looks_like_aggregated_thread_text(text)
                and not self.looks_like_promotional_or_ui_text(text)
            ):
                self.comments.append(text)
            self._buffer = []

    def handle_data(self, data):
        if self._depth > 0:
            self._buffer.append(data)


def _extract_html_comments(
    html: str,
    looks_like_promotional_or_ui_text: Callable[[str], bool],
    looks_like_aggregated_thread_text: Callable[[str], bool],
) -> list[CommentItem]:
    parser = _CommentHTMLParser(
        looks_like_promotional_or_ui_text=looks_like_promotional_or_ui_text,
        looks_like_aggregated_thread_text=looks_like_aggregated_thread_text,
    )
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        pass

    return [
        CommentItem(
            text=text,
            metadata={"platform": "Generic", "source": "html-parser"},
        )
        for text in parser.comments
    ]
