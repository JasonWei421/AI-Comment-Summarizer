"""
Cross-platform content-noise detection primitives.

Comment scrapers across X, LinkedIn, Facebook, etc. all run into the same
class of problem: a DOM element looks structurally like a comment but is
actually something else — a promoted ad interleaved into a reply timeline,
a "Discover more" recommendation cell appended after the conversation, a
sponsored post-card disguised as a feed reply. Each platform has its own
DOM markers, but the *shape* of the detection logic is identical:

  - Probe a few selectors / attributes that carry a label
  - Tokenize that label and check membership against a vocabulary
  - Cap text length so long descriptive aria-labels can't tokenize into
    accidental matches against real-content prose

This module factors that shape out so each platform parser declares one
or more `NoiseDetector`s composed from shared hooks. The hooks return a
structured `NoiseSignal` instead of a bare bool so debug logs can record
which hook fired for which element — useful when X (or LinkedIn, or FB)
quietly renames a testid and detection silently degrades.

Scope (intentionally narrow):
  - Promoted / sponsored content detection
  - Recommendation-section boundary detection
NOT included:
  - Spam scoring (already lives in `quality_score`; merging would create
    two parallel filtering pipelines that drift)
  - Scope narrowing (LinkedIn's focused-post is a *scope* problem, not a
    *filter* problem — different semantics, kept separate on purpose)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Callable, Iterable

from bs4 import Tag

from .scraper_utils import clean_text

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NoiseSignal:
    """One reason an element was flagged as non-genuine content.

    `kind` is the broad category (e.g. "promoted", "boundary"); `source`
    is the specific hook that fired (e.g. "selector:[data-testid=...]"
    or "aria_label"); `matched_text` is the actual text that triggered,
    surfaced to debug logs so a regression is diagnosable from a single
    log line without re-running with raw_html in hand.
    """

    kind: str
    source: str
    matched_text: str


Hook = Callable[[Tag], "NoiseSignal | None"]


class NoiseDetector:
    """A pipeline of hooks where the first match wins.

    Each hook is independent — they do NOT short-circuit on errors but
    do short-circuit on the first positive match. A hook raising an
    exception is logged and treated as 'no signal' so a buggy probe
    can't take down the whole scraper; the next hook still runs.
    """

    def __init__(self, hooks: Iterable[Hook]):
        self._hooks: list[Hook] = list(hooks)

    def detect(self, element: Tag) -> NoiseSignal | None:
        if not isinstance(element, Tag):
            return None
        for hook in self._hooks:
            try:
                signal = hook(element)
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning(
                    "[content_noise] hook raised %s: %s; treating as no-match",
                    type(exc).__name__,
                    exc,
                )
                continue
            if signal is not None:
                return signal
        return None


# ---------------------------------------------------------------------------
# Hook factories — composable building blocks
# ---------------------------------------------------------------------------


def _tokenize(text: str) -> set[str]:
    """Lowercase + word-boundary tokenize. Used everywhere we match a
    vocabulary against label text — substring matching ('ad' inside
    'broadcast') has caused real false-positives in this codebase, so
    we never use `in` against the vocabulary."""
    return set(re.findall(r"\w+", text.lower()))


def label_word_hook(
    *,
    selector: str,
    words: frozenset[str],
    kind: str,
    text_max_length: int = 80,
) -> Hook:
    """Match when `selector` resolves AND its text contains any of `words`
    as a whole token. Length cap rejects long descriptive copy that
    happens to contain a vocabulary word in passing.

    Typical use: X's `[data-testid='socialContext']` slot — same testid
    is reused for "Pinned" / "Promoted" / "<user> reposted", so we
    discriminate on the slot's text content rather than its presence.
    """

    def _hook(element: Tag) -> NoiseSignal | None:
        node = element.select_one(selector)
        if not isinstance(node, Tag):
            return None
        text = clean_text(node.get_text(" ", strip=True))
        if not text or len(text) > text_max_length:
            return None
        matches = _tokenize(text) & words
        if matches:
            return NoiseSignal(
                kind=kind,
                source=f"label:{selector}",
                matched_text=text,
            )
        return None

    return _hook


def testid_presence_hook(*, selector: str, kind: str) -> Hook:
    """Match when `selector` resolves to *any* node. Reserved for
    selectors specific enough that mere presence is the signal — e.g.
    `[data-testid*='promoted' i]`. Don't use this for selectors a real
    comment node could legitimately match.
    """

    def _hook(element: Tag) -> NoiseSignal | None:
        node = element.select_one(selector)
        if isinstance(node, Tag):
            return NoiseSignal(
                kind=kind,
                source=f"presence:{selector}",
                matched_text=clean_text(str(node.get("data-testid") or selector)),
            )
        return None

    return _hook


def aria_label_hook(
    *,
    words: frozenset[str],
    kind: str,
    max_length: int = 32,
) -> Hook:
    """Scan every descendant `[aria-label]`, tokenize the label, match
    against the vocabulary. Length cap is critical: long descriptive
    accessibility copy ("Block account that posted this sponsored
    content") would otherwise tokenize into a false match against
    `sponsored` even when it has nothing to do with the surrounding
    tweet's status.
    """

    def _hook(element: Tag) -> NoiseSignal | None:
        for icon in element.select("[aria-label]"):
            label = clean_text(icon.get("aria-label") or "")
            if not label or len(label) > max_length:
                continue
            if _tokenize(label) & words:
                return NoiseSignal(
                    kind=kind,
                    source="aria_label",
                    matched_text=label,
                )
        return None

    return _hook


def promotional_copy_hook(
    *,
    text_selector: str | None = None,
    patterns: Iterable[re.Pattern[str]] | None = None,
    kind: str = "promoted",
    min_matches: int = 3,
) -> Hook:
    """Flag content whose body text trips multiple marketing-trope
    patterns simultaneously.

    Catches the *organic shill* case that structural hooks miss —
    accounts posting product-pitch tweets in popular reply threads
    without any platform-issued "Promoted" label. The Avenor case is
    canonical: "Avenor — the most powerful AI agent you'll ever use,
    installed in one click. ... it does it all in one place." carries
    5 distinct marketing tropes in one sentence; no single trope is
    diagnostic on its own (a real review can say "best ever" once),
    but the *density* is.

    `min_matches` (default 3) is the safety net: a real reply with
    one passing superlative or one CTA-shaped phrase doesn't fire.
    Tune higher for stricter platforms, lower when you have other
    confirming signals upstream.

    `text_selector` scopes the body extraction (e.g.
    "[data-testid='tweetText']" on X to avoid scanning the action
    button row). When None, falls back to the whole element text.
    """
    pattern_list = list(patterns if patterns is not None else PROMOTIONAL_COPY_TROPES)

    def _hook(element: Tag) -> NoiseSignal | None:
        if text_selector:
            node = element.select_one(text_selector)
            if not isinstance(node, Tag):
                return None
            text = clean_text(node.get_text(" ", strip=True))
        else:
            text = clean_text(element.get_text(" ", strip=True))

        if not text:
            return None

        # Scan all patterns rather than short-circuiting at the
        # threshold — the extra microseconds are worth the better
        # diagnostic output. With early-return, debug logs only show
        # the first 3 hits and you can't tell from the log which other
        # tropes also tripped (which is what you need when tuning
        # patterns or chasing a near-miss false positive).
        hits = [
            match.group(0)
            for pattern in pattern_list
            if (match := pattern.search(text))
        ]
        if len(hits) >= min_matches:
            return NoiseSignal(
                kind=kind,
                source=f"promotional_copy:{len(hits)}of{len(pattern_list)}",
                matched_text="; ".join(hits),
            )
        return None

    return _hook


def boundary_phrase_hook(
    *,
    article_selector: str,
    phrase_patterns: Iterable[re.Pattern[str]],
    kind: str = "boundary",
    text_max_length: int = 80,
) -> Hook:
    """Identify a section divider that introduces an unrelated content
    block — e.g. X's "Discover more" cell, or a future "Suggested for
    you" header on FB. Boundary cells share three features:

      1. They contain NO content article (so `article_selector` doesn't
         match anything inside).
      2. Their text is short — banner labels, not prose.
      3. Their text matches a known boundary phrase.

    Caller is responsible for walking cells in document order and
    breaking the loop when this hook fires; the hook itself only
    classifies one element.
    """

    patterns = list(phrase_patterns)

    def _hook(element: Tag) -> NoiseSignal | None:
        if element.select_one(article_selector):
            return None
        text = clean_text(element.get_text(" ", strip=True))
        if not text or len(text) > text_max_length:
            return None
        for pattern in patterns:
            if pattern.search(text):
                return NoiseSignal(
                    kind=kind,
                    source=f"phrase:{pattern.pattern}",
                    matched_text=text,
                )
        return None

    return _hook


# ---------------------------------------------------------------------------
# Shared vocabularies
# ---------------------------------------------------------------------------


# Words that mark a tweet/post/card as a paid placement. Word-boundary
# matching is the safety net: "ad" appearing inside "broadcast" or "ada"
# must not trip the filter.
PROMOTED_LABEL_WORDS: frozenset[str] = frozenset({"promoted", "sponsored", "ad"})


# Marketing-trope patterns that flag organic shill / product-pitch copy.
# Used by `promotional_copy_hook` with a multi-match threshold; no single
# trope is diagnostic alone, but density-of-tropes is. Each pattern is
# anchored on whole-word boundaries so casual phrases like "the most
# important thing" don't compete with "the most powerful X" — one of
# these is shilling shape, the other isn't.
#
# When tuning: prefer ADDING patterns over loosening existing ones.
# A loose superlative pattern that overmatches will trigger min_matches
# alongside any other genuine pattern hit and false-positive a real
# enthusiastic comment.
PROMOTIONAL_COPY_TROPES: tuple[re.Pattern[str], ...] = (
    # Superlative product framing — "the most/best/leading X"
    re.compile(
        r"\bthe\s+(?:most|best|fastest|easiest|leading|ultimate|finest|world's\s+best)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:world(?:'s)?|industry(?:'s)?)\s+(?:first|best|leading|top|most)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:revolutionary|game[-\s]chang(?:er|ing)|cutting[-\s]edge|"
        r"state[-\s]of[-\s]the[-\s]art|next[-\s]gen)\b",
        re.IGNORECASE,
    ),
    # "Ever" amplifier — "you'll ever use", "best ever seen"
    re.compile(
        r"\bever\s+(?:use|used|find|found|see|seen|need|needed|experience)\b",
        re.IGNORECASE,
    ),
    # CTA / friction-removal claims
    re.compile(
        r"\b(?:installed?|setup|set\s+up|ready|deploy(?:ed)?)\s+in\s+"
        r"(?:one|a\s+single|just\s+one|under\s+\w+)\s+(?:click|step|minute|second)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:sign\s+up|download|try\s+(?:it|us)|get\s+started)\s+"
        r"(?:now|today|free|for\s+free|here)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:free|complimentary)\s+(?:trial|demo|access|version|tier|plan)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:limited\s+time|today\s+only|exclusive)\s+(?:offer|deal|access|discount)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bclick\s+(?:the\s+)?link\s+(?:in\s+bio|below|above|to)\b", re.IGNORECASE),
    re.compile(r"\bsave\s+(?:up\s+to\s+)?\d+\s*%\b", re.IGNORECASE),
    # Closing pitch tropes
    re.compile(
        r"\b(?:does\s+it\s+all|all[-\s]in[-\s]one|one[-\s]stop\s+shop?)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:all\s+)?in\s+one\s+place\b", re.IGNORECASE),

    # ── Softer "narrative" shill style — covers product copy that
    #    avoids loud CTAs and instead uses aspirational capability
    #    framing ("RELAY lets you move between screens... without
    #    cables or interruptions"). These each fire on patterns that
    #    occasionally appear in genuine prose, so they only count as
    #    shill in combination with two or more other tropes.

    # Capability/aspiration framing.
    re.compile(
        r"\b(?:lets|helps|enables|allows|empowers)\s+you\s+(?:to\s+)?\w+",
        re.IGNORECASE,
    ),
    # Pain-elimination — "without X or Y", requires at least one OR
    # branch so plain "without warning" / "without crashing" pass.
    re.compile(
        r"\bwithout\s+\w+\s+or\s+\w+(?:\s+or\s+\w+)*\b",
        re.IGNORECASE,
    ),
    # Aspirational future-state framing — "<thing> should feel/be/work
    # <adjective>". Common in product positioning copy.
    re.compile(
        r"\bshould\s+(?:feel|be|work|just\s+work)\s+\w+\b",
        re.IGNORECASE,
    ),
    # Effortlessness adverbs.
    re.compile(
        r"\b(?:more\s+naturally|seamlessly|effortlessly|intuitively|frictionless)\b",
        re.IGNORECASE,
    ),
    # ALL-CAPS brand name immediately followed by a capability verb —
    # the highest-specificity signature in this list. Real comments
    # rarely use the "BRANDNAME lets/connects/delivers..." grammar in
    # full caps. Case-sensitive on purpose: dropping IGNORECASE is what
    # restricts the match to BRAND-style identifiers (RELAY, NVIDIA,
    # SLACK, NOTION) and excludes ordinary capitalized words ("Apple
    # lets you...", "John helps you...").
    re.compile(
        r"\b[A-Z][A-Z0-9]{3,}\s+(?:lets|helps|enables|allows|empowers|"
        r"delivers|makes|brings|gives|offers|provides|powers|drives|"
        r"saves|automates|streamlines|simplifies|connects|integrates|"
        r"launches|introduces)\b"
    ),
)


__all__ = [
    "NoiseSignal",
    "NoiseDetector",
    "Hook",
    "label_word_hook",
    "testid_presence_hook",
    "aria_label_hook",
    "boundary_phrase_hook",
    "promotional_copy_hook",
    "PROMOTED_LABEL_WORDS",
    "PROMOTIONAL_COPY_TROPES",
]
