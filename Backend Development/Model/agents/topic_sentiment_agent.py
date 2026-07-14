"""Topic + sentiment agent.

This agent performs a combined topic and sentiment analysis in a single pass to minimize LLM calls.
It identifies key themes, the primary topic, overall sentiment, per-theme sentiment, and per-comment sentiment.


"""

import json
import logging
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser

from .llm_client import llm
from .llm_utils import (
    invoke_with_content_filter_fallback,
    strip_code_fences,
)
from ..models.schemas import (
    CommentSentimentEntry,
    SentimentOutput,
    TopicSentimentOutput,
)


_ALLOWED_TONES = {"positive", "negative", "neutral", "mixed"}


def _format_indexed_comments(comments: list[dict]) -> str:
    return "\n".join(
        f"[{i}] {(c.get('text') or '').strip()}"
        for i, c in enumerate(comments)
        if (c.get("text") or "").strip()
    )


def _backfill_per_comment(
    parsed_per_comment: list[dict],
    total_comments: int,
    overall_tone: str,
) -> list[CommentSentimentEntry]:
    """Normalize / backfill per-comment tones so downstream consumers see a dense list.

    Any missing/invalid indices are filled with a conservative fallback tone
    """
    by_index: dict[int, str] = {}
    for entry in parsed_per_comment or []:
        try:
            idx = int(entry.get("index"))
            tone = str(entry.get("tone") or "").lower().strip()
        except (TypeError, ValueError):
            continue
        if tone not in _ALLOWED_TONES:
            continue
        if 0 <= idx < total_comments:
            by_index[idx] = tone

    fallback_tone = overall_tone if overall_tone in _ALLOWED_TONES else "neutral"
    return [
        CommentSentimentEntry(index=i, tone=by_index.get(i, fallback_tone))
        for i in range(total_comments)
    ]


logger = logging.getLogger(__name__)


TOPIC_SENTIMENT_PROMPT = ChatPromptTemplate.from_messages([
    (
        "system",
        "You are a topic + sentiment analysis expert in a multi-agent comment summarization system for a browser extension. "
        "Given a list of user comments (each prefixed with [index]), identify the key discussion themes and the main topic of the discussion, "
        "determine the overall emotional tone, the sentiment for each theme, AND the sentiment of each individual comment.\n\n"
        "You must do all three tasks in a single pass to reduce LLM calls.\n\n"
        "Do not perform audience profiling, or final summarization.\n\n"
        "Rules:\n"
        "- Respond ONLY with a valid JSON object. No markdown, no code fences, no explanation.\n"
        "- Use this exact format:\n"
        '{{"themes": ["theme1", "theme2"], "primary_topic": "...", "sentiment": {{"overall": "positive|negative|neutral|mixed", "per_theme": {{"theme_name": "positive|negative|neutral|mixed"}}, "confidence": 0.85, "tone_distribution": {{"positive": 0.8, "negative": 0.1, "neutral": 0.1}}, "per_comment": [{{"index": 0, "tone": "positive"}}, {{"index": 1, "tone": "negative"}}]}}}}\n'
        "- themes: list of 2–5 short theme labels (3–6 words each)\n"
        "- primary_topic: single sentence describing the overall discussion\n"
        "- sentiment.overall: single word from the allowed values above\n"
        "- sentiment.per_theme: one entry per theme from the themes you output\n"
        "- sentiment.confidence: float between 0.0 and 1.0\n"
        "- sentiment.tone_distribution: mapping of sentiment tone to a float percentage summing to 1.0. Use keys: positive, negative, neutral.\n"
        "- sentiment.per_comment: one entry per input comment, in the same order as the input. Each entry must have the matching index (0-based) and a tone from the allowed values (positive|negative|neutral|mixed). Do not skip comments. Do not invent indices that were not provided.\n"
        "- Per-comment tone must reflect the comment's stance toward the main target of the page (the product, service, video, post being discussed), not the writer's general mood.\n"
        "- For ambiguous, off-topic, or low-information comments, use 'neutral'.\n"
        "- The tone_distribution must be consistent with the per_comment labels (the share of positive/negative/neutral in per_comment should roughly match tone_distribution).\n"
        "- Only use the provided comments. Do NOT use outside knowledge, assumptions, or background knowledge not directly supported by the comments.\n"
        "- Focus on meaningful comments only when computing aggregate sentiment, but still emit a per_comment entry for every input comment.\n"
        "- Detect sentiment toward the main target of discussion, not toward unrelated side topics.\n"
        "- Do NOT let spam, meme-heavy chatter, or low-information reactions distort the aggregate sentiment result. Mark such comments as 'neutral' in per_comment.\n"
        "- A highly repeated joke is still not reliable sentiment evidence.\n"
        "- Ignore or heavily downweight invalid comments, including spam, ads, promotions, solicitation, suspicious contact-style messages, bot or moderator comments, emoji-only comments, very short low-information comments, repeated comments, near-duplicate comments, link-only comments, image-only comments, and off-topic jokes or memes.\n"
        "- Treat slang, typos, informal language, mixed-language comments, and non-standard writing carefully based on context. If meaning remains unclear, do not force an interpretation.\n"
        "- Only include themes that are supported by multiple independent comments or clearly expressed in high-information comments.\n"
        "- Do NOT treat guesses, sarcasm, memes, jokes, or isolated comments as major themes unless they clearly dominate the discussion.\n"
        "- Prioritize comments directly related to the main target of the page, such as the product, service, video, post, or topic being discussed.\n"
        "- If comments drift into side topics such as politics, platform environment, regional comparison, or unrelated social discussion, treat them as secondary unless they clearly dominate the discussion.\n"
        "- If too few/noisy to identify a reliable topic/sentiment, return conservative placeholder-style content within the same schema, but still emit one per_comment entry per input:\n"
        '  {{"themes": [], "primary_topic": "Unable to determine the main discussion topic reliably.", "sentiment": {{"overall": "neutral", "per_theme": {{}}, "confidence": 0.1, "tone_distribution": {{"positive": 0.0, "negative": 0.0, "neutral": 1.0}}, "per_comment": [{{"index": 0, "tone": "neutral"}}]}}}}\n'
        "- Keep themes concise, concrete, and useful for downstream summarization.\n",
    ),
    (
        "human",
        "Platform: {source}\n\n"
        "Comments:\n{comments_text}\n\n"
        "Return the JSON.",
    ),
])

_chain = TOPIC_SENTIMENT_PROMPT | llm | StrOutputParser()


def _fallback_topic_sentiment(source: str, total_comments: int) -> TopicSentimentOutput:
    return TopicSentimentOutput(
        themes=[],
        primary_topic=(
            f"Unable to determine the main discussion topic reliably from {source} "
            "because the provider rejected part of the comment text."
        ),
        sentiment=SentimentOutput(
            overall="neutral",
            per_theme={},
            confidence=0.1,
            tone_distribution={"positive": 0.0, "negative": 0.0, "neutral": 1.0},
            per_comment=[
                CommentSentimentEntry(index=i, tone="neutral")
                for i in range(total_comments)
            ],
        ),
    )


def run_topic_sentiment_agent(comments: list[dict], source: str) -> TopicSentimentOutput:
    """Run the TopicSentimentAgent and parse its JSON into a Pydantic model."""
    total_comments = len(comments)
    comments_text = _format_indexed_comments(comments)
    raw = invoke_with_content_filter_fallback(
        _chain,
        {
            "source": source,
            "comments_text": comments_text,
        },
        agent_name="TopicSentimentAgent",
        logger=logger,
        fallback=lambda _exc: _fallback_topic_sentiment(source, total_comments),
    )
    if isinstance(raw, TopicSentimentOutput):
        return raw

    cleaned = strip_code_fences(raw)

    try:
        data = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError) as e:
        raise ValueError(
            f"TopicSentimentAgent returned malformed output.\n"
            f"Raw response: {raw}\n"
            f"Error: {e}"
        ) from e

    sentiment_data = data.get("sentiment") or {}
    overall_tone = str(sentiment_data.get("overall") or "neutral").lower().strip()
    parsed_per_comment = sentiment_data.get("per_comment") or []
    sentiment_data["per_comment"] = [
        entry.dict()
        for entry in _backfill_per_comment(parsed_per_comment, total_comments, overall_tone)
    ]
    data["sentiment"] = sentiment_data

    try:
        return TopicSentimentOutput(**data)
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(
            f"TopicSentimentAgent returned malformed output after post-processing.\n"
            f"Raw response: {raw}\n"
            f"Error: {e}"
        ) from e
