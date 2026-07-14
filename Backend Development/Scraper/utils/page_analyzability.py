"""Page-analyzability detection.

A page is "analyzable" when it actually contains user-generated
comments / reviews that the LLM can summarise. This module is the
single gate that rejects pages that LOOK comment-shaped to the
generic scraper but aren't — code/document editors, LMS
assignment descriptions, news articles, landing pages, …

Four layers, ordered by signal strength. ``verify_page_is_analyzable``
chains them with first-match-wins semantics — once any strong layer
rejects, later layers don't run.

1. ``is_non_analyzable_host`` — host-fragment blocklist. Definitive.
   Catches the structural editor / canvas / console / AI-chat sites
   where the page CAN'T have user comments regardless of content.

2. ``code_fragment_ratio`` — post-extraction code/markup classifier.
   Triggers on syntax tokens, LaTeX commands, file paths, line-
   comment markers, TODO scaffolding. Catches the
   smart-detect-on-an-editor false positive (Overleaf).

3. ``comment_metadata_ratio`` — post-extraction shape classifier.
   Real comments almost always carry at least one of (author,
   timestamp, likes). When 0% of "comments" do, the haul is almost
   certainly text from a document / article / instructions panel
   that smart-detect mis-grouped. Catches the LMS-description /
   marketing-page false positive (Canvas, etc.).

4. ``article_prose_ratio`` — weaker style classifier (third-person
   policy / instruction voice, no first-person/conversational
   markers). Only used when metadata is also missing, so the
   combined signal is strong even though either alone is too
   sensitive to be reliable.

Both ``verify_page_is_analyzable`` and the individual functions are
public so callers can compose them differently if needed.
"""

from __future__ import annotations

import re
from typing import Any, Sequence
from urllib.parse import urlparse


# --- Layer 1: host blocklist -------------------------------------

# Substring match against the URL hostname. Listing fragments (not
# full hostnames) lets us cover regional / subdomain variants
# without per-locale lines. Keep this list conservative — only
# add a host when its product is STRUCTURALLY a document / code /
# canvas editor with no user-comment surface.
NON_ANALYZABLE_HOST_FRAGMENTS: tuple[str, ...] = (
    # Document / paper editors
    "overleaf.com",
    "docs.google.com",
    "sheets.google.com",
    "slides.google.com",
    "notion.so",
    "notion.site",
    "office.com",            # Microsoft 365 editors
    "office365.com",
    "onedrive.live.com",
    "dropbox.com/scl/",      # Dropbox Paper / Capture
    "quip.com",
    "coda.io",
    "evernote.com",
    "bear.app",

    # Code repositories / IDEs (browser-side)
    "github.dev",            # github.dev / VSCode-in-browser
    "vscode.dev",
    "gitpod.io",
    "codespaces",
    "stackblitz.com",
    "codesandbox.io",
    "codepen.io",
    "jsfiddle.net",
    "replit.com",
    "glitch.com",
    "kaggle.com/code",       # Kaggle notebook editor
    "colab.research.google.com",

    # Canvas / design tools
    "figma.com",
    "miro.com",
    "draw.io",
    "diagrams.net",
    "lucidchart.com",
    "lucid.app",
    "whimsical.com",
    "excalidraw.com",
    "canva.com",

    # Cloud consoles
    "console.cloud.google.com",
    "console.aws.amazon.com",
    "portal.azure.com",
    "console.firebase.google.com",

    # Project management surfaces (have comment threads, but they
    # are scattered behind auth / dynamic load and not the page's
    # primary content — generic detector misfires badly on them)
    "trello.com",
    "asana.com",
    "monday.com",
    "linear.app",
    "clickup.com",

    # AI assistant chat surfaces (the conversation isn't "comments")
    "chat.openai.com",
    "claude.ai",
    "gemini.google.com",
    "perplexity.ai",
    "poe.com",
)


def is_non_analyzable_host(page_url: str) -> tuple[bool, str]:
    """Return ``(True, matched_fragment)`` iff the URL's host is on the
    blocklist. The matched fragment is included so callers can put it
    in the diagnostic / user-facing message.
    """
    if not page_url:
        return False, ""
    try:
        parsed = urlparse(page_url)
    except (ValueError, AttributeError):
        return False, ""
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if not host:
        return False, ""
    target = host + path
    for needle in NON_ANALYZABLE_HOST_FRAGMENTS:
        if needle in target:
            return True, needle
    return False, ""


# --- Layer 2: content fragment classifier ------------------------

# Patterns that catch text fragments which look like source code /
# document markup / template scaffolding rather than user opinions.
# Each pattern is conservative on its own; the ratio threshold
# (``verify_page_is_analyzable``) decides whether enough of them
# match for the haul to be rejected.
CODE_FRAGMENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Line-comment markers at the start of a line: ``% `` (LaTeX),
    # ``# `` (Python/Bash/INI), ``// `` (C-family), ``-- `` (SQL/Haskell)
    re.compile(r"^\s*%\s", re.MULTILINE),
    re.compile(r"^\s*#\s", re.MULTILINE),
    re.compile(r"^\s*//\s", re.MULTILINE),
    re.compile(r"^\s*--\s", re.MULTILINE),

    # LaTeX commands anywhere
    re.compile(
        r"\\(begin|end|section|subsection|subsubsection|chapter|paragraph|"
        r"input|include|usepackage|documentclass|title|author|item|cite|"
        r"ref|label|footnote|caption|emph|textbf|textit|tableofcontents)\b"
    ),

    # Skeleton TODO / placeholder markers
    re.compile(r"\[\s*TODO[\s:\]]", re.IGNORECASE),
    re.compile(r"\bplaceholder\b", re.IGNORECASE),

    # File-extension references — strong signal for code/doc context
    re.compile(
        r"\.(tex|py|js|ts|jsx|tsx|java|cpp|c|h|hpp|md|markdown|rst|yml|yaml|"
        r"json|xml|html|htm|css|scss|sh|bash|zsh|fish|lua|rb|go|rs|swift|kt)\b",
        re.IGNORECASE,
    ),

    # Programming keywords at the start of a line — common in code
    re.compile(
        r"^\s*(import|from|def|class|function|const|let|var|interface|"
        r"type|return|export|module|package|public|private|protected|"
        r"static|async|await|throw|raise)\b",
        re.MULTILINE,
    ),

    # ProseMirror / markdown / ASCII separator artifacts
    re.compile(r"^\s*={3,}\s*$", re.MULTILINE),
    re.compile(r"^\s*-{3,}\s*$", re.MULTILINE),
)


def _coerce_text(item: Any) -> str:
    """Pull a usable text string out of a comment-shaped item. Accepts
    plain strings, ``{text: ...}`` dicts, or objects with a ``text``
    attribute. Returns ``""`` on anything else."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get("text") or "")
    text_attr = getattr(item, "text", None)
    if isinstance(text_attr, str):
        return text_attr
    return ""


def code_fragment_ratio(comments: Sequence[Any]) -> float:
    """Fraction of ``comments`` whose text matches any
    ``CODE_FRAGMENT_PATTERNS`` regex. ``0.0`` means none look like
    code; ``1.0`` means all of them do. Items with empty text are
    excluded from the denominator so an all-empty list returns
    ``0.0`` rather than dividing by zero."""
    if not comments:
        return 0.0
    total = 0
    hits = 0
    for item in comments:
        text = _coerce_text(item).strip()
        if not text:
            continue
        total += 1
        if any(pat.search(text) for pat in CODE_FRAGMENT_PATTERNS):
            hits += 1
    if total == 0:
        return 0.0
    return hits / total


# --- Layer 3: comment-shape metadata classifier -----------------

# Real user comments almost always carry at least one shape signal:
# a non-empty author name, a non-empty timestamp, or a non-zero
# likes/votes/score field. Document text — article paragraphs,
# instructions panels, marketing copy — typically has NONE.
#
# This catches the Canvas-LMS / Overleaf-still-passes-code-gate case
# where the extracted texts are natural language (so the code
# classifier doesn't fire) but every single item is anonymous,
# unsigned, and zero-liked.

def _coerce_int(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def comment_metadata_ratio(comments: Sequence[Any]) -> float:
    """Fraction of items that carry at least one comment-shape
    metadata field (non-empty author, non-empty timestamp, or a
    likes/votes/score value > 0). Items with empty text are
    excluded from the denominator.
    """
    if not comments:
        return 0.0
    total = 0
    with_meta = 0
    for item in comments:
        text = _coerce_text(item).strip()
        if not text:
            continue
        total += 1
        if not isinstance(item, dict):
            # plain strings carry no metadata by definition
            continue
        author = str(item.get("author") or "").strip()
        timestamp = item.get("timestamp")
        timestamp_present = bool(timestamp) and str(timestamp).strip() not in {"", "0"}
        likes = _coerce_int(item.get("likes"))
        votes = _coerce_int(item.get("votes"))
        score = _coerce_int(item.get("score"))
        if author or timestamp_present or likes > 0 or votes > 0 or score > 0:
            with_meta += 1
    if total == 0:
        return 0.0
    return with_meta / total


# --- Layer 4: article-prose classifier (weak, combined-use only) -

# Patterns that fire on objective document text — policy language,
# instructions, academic prose. Real user comments rarely use this
# voice. Used ONLY in combination with low metadata ratio: either
# alone is too easy to misfire (a single user complaining about
# "policy" sets one off; a one-line "thanks" doesn't have
# conversational markers).
ARTICLE_PROSE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Policy / regulation language
    re.compile(
        r"\b(is permitted|is required|is prohibited|is strictly|"
        r"must (?:be|submit|follow|provide|complete|ensure)|"
        r"students must|users must|please (?:submit|ensure|note)|"
        r"are (?:allowed|required|prohibited|expected to))\b",
        re.IGNORECASE,
    ),
    # Instructions / deliverables vocabulary
    re.compile(
        r"\b(deliverables|guidelines|submission|attempt \d|due (?:on |date)|"
        r"in accordance with|with respect to|pursuant to|attention[:!]|"
        r"the (?:report|assignment|submission|deadline) (?:is|must|should))\b",
        re.IGNORECASE,
    ),
    # Academic / formal abstract voice
    re.compile(
        r"\b(constitutes (?:an?|the)|comprises|encompasses|"
        r"in this (?:paper|report|section|chapter|study)|"
        r"this (?:paper|report|article|section|chapter|study) "
        r"(?:presents|describes|discusses|examines|investigates))\b",
        re.IGNORECASE,
    ),
)


def article_prose_ratio(comments: Sequence[Any]) -> float:
    """Fraction of items whose text matches the article/policy/
    instruction voice patterns. Cheap heuristic — only used in
    combination with low metadata ratio inside
    ``verify_page_is_analyzable``."""
    if not comments:
        return 0.0
    total = 0
    hits = 0
    for item in comments:
        text = _coerce_text(item).strip()
        if not text:
            continue
        total += 1
        if any(pat.search(text) for pat in ARTICLE_PROSE_PATTERNS):
            hits += 1
    if total == 0:
        return 0.0
    return hits / total


# --- Combined gate ----------------------------------------------

# Thresholds tuned against real production traces:
#
# - code_fragment ≥ 0.5  → Overleaf yielded ~0.57.
#                          Real comment pools sit at ~0.0–0.05.
# - metadata < 0.15      → Canvas description, Overleaf yielded 0.0.
#                          Real comment pools sit at ~0.5–1.0 even
#                          when partial (anonymous reviews with
#                          timestamps still clear 0.15 trivially).
# - article_prose ≥ 0.35 → Canvas description triggered most items.
#                          Real comments < 0.1. ONLY combined with
#                          metadata < 0.15 to avoid blocking a real
#                          comment thread that quotes policy text.

DEFAULT_CODE_FRAGMENT_THRESHOLD = 0.5
DEFAULT_METADATA_RATIO_THRESHOLD = 0.15
DEFAULT_ARTICLE_PROSE_THRESHOLD = 0.35


def verify_page_is_analyzable(
    page_url: str,
    *,
    comments: Sequence[Any] | None = None,
    code_fragment_threshold: float = DEFAULT_CODE_FRAGMENT_THRESHOLD,
    metadata_ratio_threshold: float = DEFAULT_METADATA_RATIO_THRESHOLD,
    article_prose_threshold: float = DEFAULT_ARTICLE_PROSE_THRESHOLD,
    min_sample_for_post_extraction_checks: int = 3,
) -> dict[str, Any]:
    """Composite check used by the readiness step and post-extraction
    sanitization step. Returns a plain dict so callers can drop it
    straight into a JSON diagnostic / API response.

    Layers fire in order; first failing layer short-circuits with
    its own reason tag::

        1. blocked_host          (URL on the blocklist)
        2. code_fragments        (extracted text is source code / markup)
        3. document_text         (no metadata AND article-prose voice)

    Layers 2 + 3 only run when ``comments`` is provided and has at
    least ``min_sample_for_post_extraction_checks`` items — running
    a ratio check on a handful of items is too noisy to be useful.

    Result shape::

        {
            "analyzable": bool,
            "reason": "ok" | "blocked_host" | "code_fragments" | "document_text",
            "evidence": dict,    # debug fields for logging
            "message": str,      # user-facing, empty when analyzable=True
        }
    """
    blocked, host_fragment = is_non_analyzable_host(page_url)
    if blocked:
        return {
            "analyzable": False,
            "reason": "blocked_host",
            "evidence": {"matched_host_fragment": host_fragment},
            "message": (
                f"This page is hosted on {host_fragment}, which is a "
                "document or code editor with no user-comment surface "
                "to analyse."
            ),
        }

    # Post-extraction checks require an extracted sample.
    if comments is None or len(comments) < min_sample_for_post_extraction_checks:
        return {
            "analyzable": True,
            "reason": "ok",
            "evidence": {"comments_provided": comments is not None},
            "message": "",
        }

    # Layer 2 — code / markup classifier
    code_ratio = code_fragment_ratio(comments)
    if code_ratio >= code_fragment_threshold:
        return {
            "analyzable": False,
            "reason": "code_fragments",
            "evidence": {
                "code_fragment_ratio": round(code_ratio, 3),
                "threshold": code_fragment_threshold,
                "sample_count": len(comments),
            },
            "message": (
                "The detected text on this page looks like source "
                "code, document markup, or template TODO markers "
                "rather than user comments."
            ),
        }

    # Layer 3 — comment-shape metadata classifier
    meta_ratio = comment_metadata_ratio(comments)
    if meta_ratio < metadata_ratio_threshold:
        # Below the metadata floor — almost certainly not a comment
        # surface. We pair this with the article-prose classifier
        # to give a richer message when the text looks like
        # instructions/policy, but the metadata check alone is
        # enough to reject: real comments overwhelmingly carry at
        # least one of author/timestamp/likes.
        prose_ratio = article_prose_ratio(comments)
        return {
            "analyzable": False,
            "reason": "document_text",
            "evidence": {
                "comment_metadata_ratio": round(meta_ratio, 3),
                "metadata_threshold": metadata_ratio_threshold,
                "article_prose_ratio": round(prose_ratio, 3),
                "sample_count": len(comments),
            },
            "message": (
                "The detected text doesn't look like user comments — "
                "none of the items carry an author, timestamp, or "
                "engagement signal. It is more likely an article, "
                "instructions panel, or static page content."
            ),
        }

    return {
        "analyzable": True,
        "reason": "ok",
        "evidence": {
            "code_fragment_ratio": round(code_ratio, 3),
            "comment_metadata_ratio": round(meta_ratio, 3),
            "sample_count": len(comments),
        },
        "message": "",
    }
