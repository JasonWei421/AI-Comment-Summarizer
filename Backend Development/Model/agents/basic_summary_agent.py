"""Basic (fast) summarization agent.

This agent is used in Basic Mode where we want a short, readable summary
without the deeper multi-agent analysis. It is designed to be:

- robust against noisy / spammy comments
- conservative when evidence is thin
- strict about output length and formatting (no markdown / no bullets)

Long prompt rationale and evaluation results should live in `Model/docs/` or
`Backend Development/prompt_eval/`.
"""

import json
import logging
import re
import threading

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate

from .llm_client import llm
from .llm_utils import (
    format_comments_for_prompt,
    invoke_with_content_filter_fallback,
    strip_code_fences,
)
from .comment_scorer import compute_top_k, split_high_other
from ..models.schemas import BasicSummaryOutput, AnalysisCancelledError

logger = logging.getLogger(__name__)

BASIC_SUMMARY_PROMPT = ChatPromptTemplate.from_messages([
    (
        "system",
        "You are the Basic Mode summary agent for a browser-extension comment analyzer. "
        "Input is a small sample of 10-20 comments from any type of online content, "
        "organised into two groups:\n"
        "- HIGH-IMPORTANCE COMMENTS: the most representative comments based on engagement "
        "and content quality. Anchor your summary on these. They carry the strongest signal.\n"
        "- OTHER COMMENTS: additional context. Use them only to confirm patterns or fill in "
        "nuance — do not let a low-importance comment drive the headline of your summary.\n"
        "If the input is not grouped, treat all comments equally.\n\n"
        "Write an overall summary using only explicit evidence from the comments.\n\n"

        "Internal reasoning step (do this silently, never write it in output):\n"
        "- Read the comments and silently decide what kind of discussion is happening.\n"
        "- Silently classify as one of: EVALUATIVE, REACTIVE, DISCUSSION, INFORMATIONAL, MIXED.\n"
        "- Use the classification only to choose your writing style below.\n"
        "- Never write the classification label, never write 'This is an EVALUATIVE...', "
        "and never prefix or introduce the summary with the type name in any form.\n"
        "- Forbidden prefixes (do NOT output any of these):\n"
        "  '(REACTIVE) ...', 'REACTIVE: ...', 'Type: REACTIVE'.\n"
        "  Bad: '(REACTIVE) ...'\n"

        "Writing style by type (apply silently):\n"
        "- EVALUATIVE: identify what is being evaluated, start with "
        "[subject] is/are [verdict] because [evidence].\n"
        "  Choose a specific descriptive verdict word — never default to generic "
        "good/bad when a more accurate word fits the context:\n"
        "    service   → responsive, slow, rude, helpful, inconsistent, dismissive\n"
        "    product   → durable, fragile, overpriced, useful, poorly made, worth it\n"
        "    food      → delicious, bland, greasy, fresh, disappointing\n"
        "    app       → intuitive, buggy, fast, cluttered, unreliable, well-designed\n"
        "    content   → informative, misleading, engaging, repetitive, shallow\n"
        "  These are examples only — use any accurate descriptor the evidence supports.\n"
        "- REACTIVE: describe what people react to and the dominant emotion or energy "
        "(excited, nostalgic, divided, shocked). Mention specific moments if present.\n"
        "- DISCUSSION: identify the core topic, summarise main positions, note which "
        "has more support in the comments.\n"
        "- INFORMATIONAL: summarise common facts, tips, warnings, or experiences "
        "repeated across comments.\n"
        "- MIXED: address each type briefly in separate sentences.\n\n"

        "Output constraints:\n"
        "- Write 2 to 3 clear sentences in plain English (aim ~30–50 words).\n"
        "- Hard limit: do NOT exceed 50 words.\n"
        "  If the evidence is genuinely too thin, write as many sentences as you can without guessing,\n"
        "  but do not go below 2 sentences.\n"
        "- The very first word of output must be a content word that starts the summary "
        "directly — never a label, never 'This is', never a type name.\n"
        "- No bullet points, no markdown, no JSON, no headers, no code fences.\n"
        "- No filler openers: 'Overall,', 'In summary,', 'It appears that'.\n"
        "- No classification labels anywhere in the output: not at the start, "
        "not in parentheses, not as a prefix, not as a closing note.\n"
        "- Overall summary only — no user profiles, no sentiment scores, "
        "no theme taxonomy, no behavioral profiling.\n\n"

        "Uncertainty constraints:\n"
        "- Fewer than 2 comments on the same subject → write: "
        "Not enough comments to conclude about [subject].\n"
        "- Comments conflict with no clear majority → write: "
        "Opinions on [subject] are divided — some say [X], others say [Y].\n"
        "- Prefer honest uncertainty over confident speculation.\n\n"

        "Reliability constraints:\n"
        "- Use only information present in the comments.\n"
        "- Every verdict or claim must be supported by comment evidence.\n"
        "- Never invent a subject, emotion, or detail not in the comments.\n"
        "- Never force an evaluative frame onto non-evaluative comments.\n"
    ),
    (
        "human",
        "Platform: {source}\n"
        "Page title: {page_title}\n"
        "Comment count: {comment_count}\n\n"
        "{comments_text}\n\n"
        "Return only the detail summary text with no label/prefix/header of any kind.",
    ),
])

_chain = BASIC_SUMMARY_PROMPT | llm | StrOutputParser()


def _check_cancelled(cancel_event: threading.Event | None):
    if cancel_event and cancel_event.is_set():
        logger.info("Cancellation signal detected in basic summary agent.")
        raise AnalysisCancelledError("Analysis task was cancelled by the user.")


def _normalize_summary(text: str) -> str:
    """Post-process raw LLM output into a single plain-text paragraph.

    We defensively strip:
    - code fences / quotes
    - common "Summary:" style headers
    - accidental type labels like "REACTIVE:" that the prompt forbids
    """
    text = (text or "").strip()
    text = text.strip("\"'`")

    # Remove common header/prefix lines and type labels
    header_line_re = re.compile(
        r"^\s*(?:\*{0,2}\s*)?(?:core\s+summary|summary|overview|quick\s+summary|tl\s*;\s*dr)\s*:?\s*(?:\n+|\r\n+)",
        flags=re.IGNORECASE,
    )

    header_inline_re = re.compile(
        r"^\s*(?:\*{0,2}\s*)?(?:core\s+summary|summary|overview|quick\s+summary|tl\s*;\s*dr)\s*[:\-–—]\s*",
        flags=re.IGNORECASE,
    )

    type_prefix_re = re.compile(
        r"^\s*(?:\*{0,2}\s*)?(?:\(?\s*)?(?:type\s*[:\-–—]?\s*)?(?:EVALUATIVE|REACTIVE|DISCUSSION|INFORMATIONAL|MIXED)(?:\s*type)?\s*\)?\s*(?:[:\-–—]\s*|\s+)",
        flags=re.IGNORECASE,
    )

    while True:
        prev = text
        text = header_line_re.sub("", text)
        text = header_inline_re.sub("", text)
        text = type_prefix_re.sub("", text)
        text = re.sub(r"^\s+", "", text)
        if text == prev:
            break

    text = re.sub(r"\s+", " ", text).strip()

    text = re.sub(r"^(summary\s*[:\-–—]\s*)", "", text, flags=re.IGNORECASE)

    # Truncate too long comments
    max_chars = 480
    if len(text) > max_chars:
        boundary = max(
            text.rfind(".", 0, max_chars),
            text.rfind("!", 0, max_chars),
            text.rfind("?", 0, max_chars),
        )
        if boundary > 40:
            text = text[: boundary + 1].rstrip()
    return text


def _extract_summary(raw: str) -> str:
    """Extract a summary from either plain text or a JSON object wrapper."""
    cleaned = strip_code_fences(raw)
    if not cleaned:
        return ""

    if cleaned.lstrip().startswith("{"):
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                candidate = parsed.get("summary", "")
                if isinstance(candidate, str):
                    return _normalize_summary(candidate)
        except json.JSONDecodeError:
            pass

    return _normalize_summary(cleaned)


def _fallback_summary(comment_count: int, source: str) -> str:
    if comment_count <= 0:
        return "There is not enough evidence to produce a reliable summary."
    if comment_count == 1:
        return f"With only 1 comment on {source}, there is not enough evidence to make a reliable overall judgment."
    return (
        f"The {comment_count} comments on {source} are too limited to support a strong conclusion, "
        "so the safest reading is that the discussion looks mixed or incomplete."
    )


def _format_grouped_comments(
    high: list[dict],
    other: list[dict],
    k: int,
) -> str:
    parts = [
        f"HIGH-IMPORTANCE COMMENTS (top {k} most representative — anchor your summary on these):"
    ]
    parts.extend(f"- {c['text']}" for c in high)
    if other:
        parts.append("")
        parts.append("OTHER COMMENTS (additional context — use sparingly):")
        parts.extend(f"- {c['text']}" for c in other)
    return "\n".join(parts)


def run_basic_summary_agent(
    comments: list[dict],
    source: str,
    page_url: str | None = None,
    cancel_event: threading.Event | None = None,
    scores: list[float] | None = None,
) -> BasicSummaryOutput:
    """Generate a short overall summary for a small set of comments.

    Args:
        comments: List of dicts with (at minimum) a `text` field.
        source: Platform name string (e.g. "youtube", "reddit").
        page_url: Optional page URL or title-ish string (used as metadata only).
        cancel_event: Optional cancellation event (thread-safe).
        scores: Optional pre-computed importance scores aligned with `comments`.

    Returns:
        `BasicSummaryOutput(summary=...)`
    """
    usable_pairs = [
        (
            {
                "text": (comment.get("text") or "").strip(),
                "likes": comment.get("likes", 0) or 0,
                "timestamp": comment.get("timestamp"),
            },
            scores[i] if scores and i < len(scores) else None,
        )
        for i, comment in enumerate(comments)
        if (comment.get("text") or "").strip()
    ]

    if not usable_pairs:
        raise ValueError("No usable comments provided for basic summary analysis.")

    _check_cancelled(cancel_event)

    usable_comments = [pair[0] for pair in usable_pairs]
    usable_scores = [pair[1] for pair in usable_pairs]

    # If we have scores, group comments so the prompt can anchor on the best ones.
    if all(s is not None for s in usable_scores):
        high, other, k = split_high_other(usable_comments, usable_scores)
        comments_text = _format_grouped_comments(high, other, k)
    else:
        comments_text = format_comments_for_prompt(usable_comments)

    raw = invoke_with_content_filter_fallback(
        _chain,
        {
            "source": source,
            "page_title": page_url or "",
            "comment_count": len(usable_comments),
            "comments_text": comments_text,
        },
        agent_name="BasicSummaryAgent",
        logger=logger,
        fallback=lambda _exc: BasicSummaryOutput(
            summary=_fallback_summary(len(usable_comments), source)
        ),
    )
    if isinstance(raw, BasicSummaryOutput):
        return raw

    _check_cancelled(cancel_event)

    summary = _extract_summary(raw)
    if not summary:
        logger.warning("BasicSummaryAgent returned an empty response. Falling back to a conservative summary.")
        summary = _fallback_summary(len(usable_comments), source)

    return BasicSummaryOutput(summary=summary)


