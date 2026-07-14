"""
X/Twitter-specific normal/basic scraping helpers.

This parser is intentionally DOM-first because X/Twitter pages rendered in the
browser expose comment/tweet articles in the current HTML snapshot.

Main fixes compared with the previous version:
1. Prefer the timestamp link when deriving a tweet/comment status id.
2. Avoid extracting text from quoted/nested tweets.
3. Avoid treating a whole cell/thread wrapper as one comment.
4. Parse like counts defensively so reply/repost/share numbers are not used.
5. Preserve short but valid replies while filtering common X UI strings.
"""

from __future__ import annotations

import logging
import re
from typing import Iterable

from bs4 import BeautifulSoup, Tag

from ...config.scraper_models import CommentItem
from ...utils.content_noise import (
    NoiseDetector,
    PROMOTED_LABEL_WORDS,
    aria_label_hook,
    boundary_phrase_hook,
    label_word_hook,
    promotional_copy_hook,
    testid_presence_hook,
)
from ...utils.scraper_utils import (
    apply_rank,
    clean_text,
    dedupe_comments,
    looks_like_comment,
    looks_like_noise_text,
    normalize_timestamp,
    parse_compact_number,
)

logger = logging.getLogger(__name__)


def _x_debug(stage: str, **fields):
    logger.info("[SCRAPER DEBUG][x_%s] %s", stage, fields)


X_TWEET_CONTAINER_SELECTORS = (
    "article[data-testid='tweet']",
    "div[data-testid='cellInnerDiv'] article[role='article']",
)

# Primary text selector. This is the safest source for real tweet/reply text.
X_TEXT_SELECTORS = (
    "[data-testid='tweetText']",
)

# Fallback selector. It is intentionally handled separately because [lang][dir]
# can also match names, handles, cards, quoted tweets, and UI fragments.
X_TEXT_FALLBACK_SELECTORS = (
    "[lang][dir='auto']",
)

X_AUTHOR_ROOT_SELECTORS = (
    "[data-testid='User-Name']",
    "div[dir='ltr'][role='link']",
)

X_TIME_SELECTORS = (
    "time",
)

X_LIKE_SELECTORS = (
    "button[data-testid='like']",
    "button[data-testid='unlike']",
    "[data-testid='like']",
    "[data-testid='unlike']",
)

_X_STATUS_ID_RE = re.compile(r"/status/(\d+)")
_X_RELATIVE_TIME_RE = re.compile(r"^\d+\s*[smhdwy]$", re.IGNORECASE)
_X_HANDLE_RE = re.compile(r"^@[\w_]{1,20}$", re.IGNORECASE)
_X_BARE_COMPACT_NUMBER_RE = re.compile(r"^\d[\d,]*(?:\.\d+)?\s*[kmb]?$", re.IGNORECASE)

_X_AUTHOR_REJECT_TEXTS = {
    "",
    "·",
    "follow",
    "following",
    "subscribe",
    "verified",
    "premium",
}

_X_NOISE_EXACT_TEXTS = {
    "reply",
    "repost",
    "quote",
    "like",
    "likes",
    "unlike",
    "share",
    "follow",
    "following",
    "subscribe",
    "show more",
    "show this thread",
    "translate post",
    "view analytics",
    "copy link",
    "embed post",
    "not interested in this post",
}

_X_NOISE_PREFIXES = (
    "show more",
    "translate post",
    "view analytics",
    "replying to @",
    "this post is unavailable",
    "you’re unable to view this post",
    "you're unable to view this post",
    "something went wrong",
)

# Patterns and detectors are now built from the shared content_noise
# primitives. The X-specific knowledge — which selectors / phrases /
# testids identify a Promoted ad or a Discover-more boundary — is
# declared here; the matching logic (tokenization, length caps, hook
# composition) lives once in content_noise.

_X_DISCOVER_BOUNDARY_PATTERNS = (
    re.compile(r"\bdiscover\s+more\b", re.IGNORECASE),
    re.compile(r"\bmore\s+posts\b", re.IGNORECASE),
    re.compile(r"\bmore\s+replies\s+on\s+x\b", re.IGNORECASE),
    re.compile(r"\bmore\s+tweets\b", re.IGNORECASE),
    re.compile(r"\byou\s+might\s+like\b", re.IGNORECASE),
)

_X_PROMOTED_DETECTOR = NoiseDetector([
    # 1. socialContext slot: same testid is reused for "Pinned" /
    #    "<user> reposted" labels, so we discriminate on the slot's
    #    text rather than its presence.
    label_word_hook(
        selector="[data-testid='socialContext']",
        words=PROMOTED_LABEL_WORDS,
        kind="promoted",
    ),
    # 2. Variant builds expose a dedicated promoted-icon testid hook.
    testid_presence_hook(
        selector="[data-testid*='promoted' i], [data-testid*='sponsored' i]",
        kind="promoted",
    ),
    # 3. Accessibility label on the promoted-icon SVG. 32-char cap
    #    rejects long descriptive labels like
    #    "Block account that posted this sponsored content".
    aria_label_hook(
        words=PROMOTED_LABEL_WORDS,
        kind="promoted",
        max_length=32,
    ),
    # 4. Organic shill detection — fires when the *body text* of the
    #    tweet packs ≥3 marketing tropes simultaneously. Catches paid
    #    placements that came through unofficially (an account being
    #    paid to drop product copy in popular reply threads, where X
    #    issues no Promoted label). Real review/recommendation prose
    #    rarely stacks 3+ shill phrases in one breath, so the
    #    threshold is the safety net against false-positiving an
    #    enthusiastic genuine reply.
    promotional_copy_hook(
        text_selector="[data-testid='tweetText']",
        kind="promoted",
        min_matches=3,
    ),
])

_X_DISCOVER_BOUNDARY_DETECTOR = NoiseDetector([
    boundary_phrase_hook(
        article_selector="article[data-testid='tweet']",
        phrase_patterns=_X_DISCOVER_BOUNDARY_PATTERNS,
        kind="boundary",
    ),
])


def scrape_x_comments(
    html: str,
    page_url: str | None = None,
    max_comments: int = 100,
) -> list[CommentItem]:
    if not html or max_comments <= 0:
        return []

    soup = BeautifulSoup(html, "html.parser")
    comments: list[CommentItem] = []
    seen_keys: set[str] = set()

    containers = _collect_x_tweet_containers(soup)
    candidate_count = len(containers)
    main_status_id = _extract_status_id(page_url or "")
    skipped_main_tweet_count = 0
    skipped_invalid_count = 0
    skipped_promoted_count = 0

    for element in containers:
        if len(comments) >= max_comments:
            break

        status_id = _extract_status_id_from_element(element)

        # When parsing a tweet detail page, the first article is usually the
        # target tweet itself, not a comment. Skip every matching target id,
        # because X can render the same main tweet more than once in the DOM.
        if main_status_id and status_id == main_status_id:
            skipped_main_tweet_count += 1
            continue

        # Promoted / Sponsored ads X interleaves inside reply timelines —
        # same DOM as real replies, but with a Promoted/Sponsored label
        # slot. Without this skip, paid placements like "Avenor — the most
        # powerful AI agent..." (195 likes) outrank real 1-3 like replies
        # in the impact ranker.
        if _is_x_promoted_tweet(element):
            skipped_promoted_count += 1
            continue

        text = _extract_x_text(element)
        if not _looks_like_x_comment_text(text):
            skipped_invalid_count += 1
            continue

        author = _extract_x_author(element)
        author_handle = _extract_x_author_handle(element)
        timestamp = _extract_x_timestamp(element)
        likes = _extract_x_likes(element)

        dedupe_key = _build_x_dedupe_key(
            status_id=status_id,
            author=author,
            author_handle=author_handle,
            text=text,
            timestamp=timestamp,
        )
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        comments.append(
            CommentItem(
                source_comment_id=status_id,
                text=text,
                timestamp=normalize_timestamp(timestamp) if timestamp else None,
                likes=likes,
                score=likes,
                is_reply=True,
                reply_depth=1,
                user={
                    "display_name": author,
                    "account_age_days": None,
                    "country": None,
                },
                metadata={
                    "platform": "X",
                    "source": "dom",
                    "author_handle": author_handle,
                    "source_url": page_url,
                },
            )
        )

    _x_debug(
        "extraction",
        candidate_count=candidate_count,
        parsed_count=len(comments),
        skipped_main_tweet_count=skipped_main_tweet_count,
        skipped_invalid_count=skipped_invalid_count,
        skipped_promoted_count=skipped_promoted_count,
        sample=[c.text[:120] for c in comments[:3]],
    )

    return apply_rank(dedupe_comments(comments)[:max_comments])


def _is_x_promoted_tweet(article: Tag) -> bool:
    """Thin adapter over the shared promoted-content detector. Kept for
    test ergonomics and so platform code reads as `_is_x_*` rather
    than poking the detector instance directly. Implementation details
    (which hooks, which words, length caps) live in
    `_X_PROMOTED_DETECTOR` above and `content_noise.py` below it.
    """
    return _X_PROMOTED_DETECTOR.detect(article) is not None


def _is_x_discover_more_boundary(cell: Tag) -> bool:
    """Thin adapter over the shared boundary detector — keeps the
    cellInnerDiv-walk loop in `_collect_x_tweet_containers` readable
    without binding it to a specific NoiseSignal shape.
    """
    return _X_DISCOVER_BOUNDARY_DETECTOR.detect(cell) is not None


def _collect_x_tweet_containers(soup: BeautifulSoup) -> list[Tag]:
    items: list[Tag] = []
    seen: set[str] = set()

    def _accept(node: Tag) -> None:
        if not isinstance(node, Tag):
            return
        if _is_nested_tweet_article(node):
            return

        status_id = _extract_status_id_from_element(node)
        marker = status_id or f"node-{id(node)}"
        if marker in seen:
            return

        # A usable article normally has text, timestamp, status id, or user
        # name. This avoids including empty virtualized wrappers.
        if not (
            status_id
            or _extract_x_timestamp(node)
            or _extract_x_text(node)
            or _extract_x_author(node)
        ):
            return

        seen.add(marker)
        items.append(node)

    # Preferred path: walk X's virtualized timeline cells in document
    # order. Each cellInnerDiv is either a tweet container or a section
    # divider. Stopping at the first "Discover more" / "More posts"
    # divider is what protects the ranker from getting handed unrelated
    # 20k-like tweets pulled out of the recommendation stream X appends
    # to every status page.
    cells = soup.select("[data-testid='cellInnerDiv']")
    if cells:
        for cell in cells:
            if _is_x_discover_more_boundary(cell):
                break
            for node in cell.select("article[data-testid='tweet']"):
                _accept(node)
        return items

    # Fallback: capture has no cellInnerDiv structure (older snapshot,
    # third-party mirror, stripped DOM). Walk the article selectors
    # directly — same behaviour as before this fix, so we don't regress
    # on captures that legitimately don't have the boundary noise.
    for selector in X_TWEET_CONTAINER_SELECTORS:
        for node in soup.select(selector):
            _accept(node)

    return items


def _extract_x_text(element: Tag) -> str:
    primary_candidates = _collect_x_text_candidates(
        element,
        selectors=X_TEXT_SELECTORS,
        allow_fallback_nodes=False,
    )
    if primary_candidates:
        return max(primary_candidates, key=_score_x_text_candidate)

    fallback_candidates = _collect_x_text_candidates(
        element,
        selectors=X_TEXT_FALLBACK_SELECTORS,
        allow_fallback_nodes=True,
    )
    if fallback_candidates:
        return max(fallback_candidates, key=_score_x_text_candidate)

    return ""


def _collect_x_text_candidates(
    element: Tag,
    *,
    selectors: Iterable[str],
    allow_fallback_nodes: bool,
) -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()

    for selector in selectors:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            if _is_inside_nested_tweet_or_card(node, element):
                continue
            if allow_fallback_nodes and _is_likely_non_text_fallback_node(node, element):
                continue

            text = _extract_visible_text(node)
            text = _clean_x_text(text)
            if not text:
                continue

            lowered = text.lower()
            if lowered in seen:
                continue
            seen.add(lowered)

            if _looks_like_x_noise(text):
                continue
            candidates.append(text)

    return candidates


def _extract_visible_text(node: Tag) -> str:
    fragment = BeautifulSoup(str(node), "html.parser")

    # Preserve emoji alt text before removing images.
    for image in fragment.select("img"):
        alt = clean_text(image.get("alt") or "")
        if alt:
            image.replace_with(alt)
        else:
            image.decompose()

    for noisy in fragment.select(
        "script, style, svg, button, input, textarea, select, "
        "[aria-hidden='true'], [role='button']"
    ):
        noisy.decompose()

    return clean_text(fragment.get_text(" ", strip=True))


def _clean_x_text(text: str) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return ""

    # X often appends "Show more" to long collapsed text.
    cleaned = re.sub(r"\s+show more$", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s+translate post$", "", cleaned, flags=re.IGNORECASE).strip()

    return clean_text(cleaned)


def _score_x_text_candidate(text: str) -> tuple[int, int, int, int]:
    cleaned = clean_text(text)
    has_sentence_punctuation = 1 if re.search(r"[.!?\u3002\uff01\uff1f]", cleaned) else 0
    has_url = 1 if re.search(r"https?://|t\.co/", cleaned, flags=re.IGNORECASE) else 0
    has_alpha_or_cjk = 1 if re.search(r"[A-Za-z\u4e00-\u9fff]", cleaned) else 0

    return (
        has_alpha_or_cjk,
        has_sentence_punctuation,
        -has_url,
        len(cleaned),
    )


def _extract_x_author(element: Tag) -> str | None:
    root = _select_first_non_nested(element, X_AUTHOR_ROOT_SELECTORS)
    if isinstance(root, Tag):
        for span in root.select("span"):
            text = clean_text(span.get_text(" ", strip=True))
            if _looks_like_x_author_name(text):
                return text

        text = clean_text(root.get_text(" ", strip=True))
        for part in re.split(r"\s{2,}|(?=@)", text):
            part = clean_text(part)
            if _looks_like_x_author_name(part):
                return part

    return None


def _extract_x_author_handle(element: Tag) -> str | None:
    root = _select_first_non_nested(element, X_AUTHOR_ROOT_SELECTORS)
    if not isinstance(root, Tag):
        return None

    for span in root.select("span"):
        text = clean_text(span.get_text(" ", strip=True))
        if _X_HANDLE_RE.fullmatch(text):
            return text

    text = clean_text(root.get_text(" ", strip=True))
    match = _X_HANDLE_RE.search(text)
    return match.group(0) if match else None


def _looks_like_x_author_name(text: str | None) -> bool:
    cleaned = clean_text(text)
    if not cleaned:
        return False

    lowered = cleaned.lower()
    if lowered in _X_AUTHOR_REJECT_TEXTS:
        return False
    if _X_HANDLE_RE.fullmatch(cleaned):
        return False
    if _X_RELATIVE_TIME_RE.fullmatch(lowered):
        return False
    if lowered.startswith("@"):
        return False
    if lowered.startswith("replying to "):
        return False
    if lowered in _X_NOISE_EXACT_TEXTS:
        return False
    if re.fullmatch(r"\d+[smhdwy]", lowered):
        return False

    return True


def _extract_x_timestamp(element: Tag) -> str | None:
    for selector in X_TIME_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            if _is_inside_nested_tweet_or_card(node, element):
                continue
            value = clean_text(node.get("datetime") or node.get_text(" ", strip=True))
            if value:
                return value
    return None


def _extract_x_likes(element: Tag) -> int:
    best = 0
    seen_values: set[str] = set()

    for selector in X_LIKE_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            if _is_inside_nested_tweet_or_card(node, element):
                continue

            values = [
                clean_text(node.get("aria-label")),
                clean_text(node.get("title")),
                clean_text(node.get("data-testid")),
                clean_text(node.get_text(" ", strip=True)),
            ]

            for value in values:
                normalized = clean_text(value).lower()
                if not normalized or normalized in seen_values:
                    continue
                seen_values.add(normalized)

                parsed = _parse_x_like_value(value)
                if parsed is not None:
                    best = max(best, parsed)

    return best


def _parse_x_like_value(value: str | None) -> int | None:
    lowered = clean_text(value).lower()
    if not lowered:
        return None

    # Do not accept counts from reply/repost/share labels.
    non_like_markers = ("reply", "replies", "repost", "reposts", "quote", "quotes", "share", "shares")
    if any(marker in lowered for marker in non_like_markers) and "like" not in lowered:
        return None

    has_like_marker = "like" in lowered or "liked" in lowered or "likes" in lowered
    is_bare_count = bool(_X_BARE_COMPACT_NUMBER_RE.fullmatch(lowered))

    if not has_like_marker and not is_bare_count:
        return None

    normalized = lowered.replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*([kmb])?", normalized, flags=re.IGNORECASE)
    if not match:
        return 0 if lowered in {"like", "likes", "unlike", "liked"} else None

    compact = f"{match.group(1)}{match.group(2) or ''}"
    return parse_compact_number(compact)


def _extract_status_id(url: str) -> str | None:
    match = _X_STATUS_ID_RE.search(url or "")
    return match.group(1) if match else None


def _extract_status_id_from_element(element: Tag) -> str | None:
    # Most reliable source: the href wrapping the <time> element. Other
    # /status/ links may be quoted tweets, cards, or links inside the text.
    for time_node in element.select("time"):
        if not isinstance(time_node, Tag):
            continue
        if _is_inside_nested_tweet_or_card(time_node, element):
            continue

        for ancestor in [time_node, *time_node.parents]:
            if not isinstance(ancestor, Tag):
                continue
            if ancestor is element:
                break
            if ancestor.name == "a":
                href = ancestor.get("href") or ""
                status_id = _extract_status_id(href)
                if status_id:
                    return status_id

    # Fallback: any non-nested status link.
    for node in element.select("a[href*='/status/']"):
        if not isinstance(node, Tag):
            continue
        if _is_inside_nested_tweet_or_card(node, element):
            continue
        href = node.get("href") or ""
        status_id = _extract_status_id(href)
        if status_id:
            return status_id

    return None


def _build_x_dedupe_key(
    *,
    status_id: str | None,
    author: str | None,
    author_handle: str | None,
    text: str,
    timestamp: str | None,
) -> str:
    if status_id:
        return f"status:{status_id}"

    return "fallback:" + "|".join(
        filter(
            None,
            [
                clean_text(author_handle).lower() if author_handle else "",
                clean_text(author).lower() if author else "",
                clean_text(text).lower(),
                clean_text(timestamp).lower() if timestamp else "",
            ],
        )
    )


def _select_first_non_nested(element: Tag, selectors: Iterable[str]) -> Tag | None:
    for selector in selectors:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            if _is_inside_nested_tweet_or_card(node, element):
                continue
            return node
    return None


def _is_nested_tweet_article(node: Tag) -> bool:
    for parent in node.parents:
        if not isinstance(parent, Tag):
            continue
        if _is_tweet_article(parent):
            return True
    return False


def _is_tweet_article(node: Tag) -> bool:
    return (
        node.name == "article"
        and (
            node.get("data-testid") == "tweet"
            or node.get("role") == "article"
        )
    )


def _is_inside_nested_tweet_or_card(node: Tag, root: Tag) -> bool:
    for parent in node.parents:
        if not isinstance(parent, Tag):
            continue
        if parent is root:
            return False

        data_testid = (parent.get("data-testid") or "").lower()
        if data_testid in {
            "tweet",
            "quotedtweet",
            "card.wrapper",
            "user-name",
            "socialcontext",
            "placementtracking",
        }:
            # Do not reject the root tweet itself. Only nested/quoted/user/card
            # fragments under it should be ignored.
            if parent is not root:
                return True

        if _is_tweet_article(parent):
            return True

    return False


def _is_likely_non_text_fallback_node(node: Tag, root: Tag) -> bool:
    # Fallback [lang][dir=auto] nodes are broad. Exclude known X metadata zones.
    for parent in [node, *node.parents]:
        if not isinstance(parent, Tag):
            continue
        if parent is root:
            break

        data_testid = (parent.get("data-testid") or "").lower()
        role = (parent.get("role") or "").lower()
        aria_label = clean_text(parent.get("aria-label") or "").lower()

        if data_testid in {
            "user-name",
            "socialcontext",
            "tweet-analytics",
            "reply",
            "retweet",
            "like",
            "unlike",
            "caret",
        }:
            return True
        if role == "button":
            return True
        if aria_label in _X_NOISE_EXACT_TEXTS:
            return True

    text = clean_text(node.get_text(" ", strip=True))
    if _X_HANDLE_RE.fullmatch(text):
        return True
    if _X_RELATIVE_TIME_RE.fullmatch(text.lower()):
        return True

    return False


def _looks_like_x_comment_text(text: str) -> bool:
    compact = clean_text(text)
    if not compact:
        return False

    if _looks_like_x_noise(compact):
        return False
    if looks_like_noise_text(compact):
        return False
    if looks_like_comment(compact):
        return True

    # Keep short valid replies such as "lol", "yes", "好", or emoji + text,
    # but avoid pure handles, timestamps, counts, and URLs.
    lowered = compact.lower()
    if len(compact) < 2:
        return False
    if _X_HANDLE_RE.fullmatch(compact):
        return False
    if _X_RELATIVE_TIME_RE.fullmatch(lowered):
        return False
    if _X_BARE_COMPACT_NUMBER_RE.fullmatch(lowered):
        return False
    if re.fullmatch(r"https?://\S+|t\.co/\S+", lowered):
        return False
    if not re.search(r"[A-Za-z0-9\u4e00-\u9fff]", compact) and len(compact) < 4:
        return False

    return True


def _looks_like_x_noise(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True

    if lowered in _X_NOISE_EXACT_TEXTS:
        return True
    if any(lowered.startswith(prefix) for prefix in _X_NOISE_PREFIXES):
        return True
    if _X_RELATIVE_TIME_RE.fullmatch(lowered):
        return True
    if lowered in {"·", "...", "…"}:
        return True
    if "view post analytics" in lowered:
        return True

    return False
