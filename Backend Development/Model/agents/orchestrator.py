"""
Orchestrator — coordinates the deep multi-agent pipeline.

Execution order:
  1. TopicSentimentAgent  → identifies themes + primary topic + sentiment in one call
  2. ContextProfileAgent  → assesses context + user profile in one call
  3. Aggregator           → merges outputs into a final summary
"""

import logging
import re
import threading
from collections import Counter
from datetime import datetime, timezone

from ..models.schemas import (
    SummarizeRequest,
    SummarizeResponse,
    TopicSentimentOutput,
    ContextProfileOutput,
    SentimentOutput,
    CommentSentimentEntry,
    ContextOutput,
    UserProfileOutput,
    BehavioralProfile,
    AnalysisCancelledError,
)
from .topic_sentiment_agent import run_topic_sentiment_agent
from .context_profile_agent import run_context_profile_agent
from .aggregator import run_aggregator
from .comment_scorer import score_comments, select_top_k_indices
from .chunking import (
    ChunkingConfig,
    chunk_comments,
    reduce_majority_vote,
    reduce_weighted_distribution,
)

logger = logging.getLogger(__name__)

_RECENT_DAYS = 45
_OLD_DAYS = 180
_RELATIVE_TIME_RE = re.compile(
    r"\b(?P<num>\d+)\s*(?P<unit>s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|wk|wks|week|cweeks|mo|mon|month|months|y|yr|yrs|year|years)\b",
    re.IGNORECASE,
)
_CJK_RELATIVE_TIME_RE = re.compile(
    r"(?P<num>\d+)\s*(?P<unit>秒|秒钟|秒鐘|分|分钟|分鐘|小時|小时|时|時|天|日|周|週|週間|週间|星期|个月|個月|月|か月|ヶ月|ケ月|年)\s*(?:前|ago)?",
    re.IGNORECASE,
)


def _orchestrator_debug(stage: str, **fields):
    """Structured debug log helper used throughout the orchestrator."""
    logger.info("[ORCH DEBUG][%s] %s", stage, fields)


def _check_cancelled(cancel_event: threading.Event | None):
    """Raise `AnalysisCancelledError` if a cancellation event is set."""
    if cancel_event and cancel_event.is_set():
        _orchestrator_debug("cancelled", reason="cancel_event_set")
        raise AnalysisCancelledError("Analysis task was cancelled by the user.")


def _days_from_relative_timestamp(value: str) -> int | None:
    cleaned = str(value or "").strip().lower()
    if cleaned in {"now", "today", "just now"}:
        return 0
    if cleaned in {"yesterday", "昨天", "昨日"}:
        return 1

    match = _RELATIVE_TIME_RE.search(cleaned)
    if not match:
        match = _CJK_RELATIVE_TIME_RE.search(cleaned)
    if not match:
        return None

    amount = int(match.group("num"))
    unit = match.group("unit").lower()
    if unit.startswith(("s", "sec", "m", "min", "h", "hr")):
        return 0
    if unit in {"秒", "秒钟", "秒鐘", "分", "分钟", "分鐘", "小時", "小时", "时", "時"}:
        return 0
    if unit.startswith("d"):
        return amount
    if unit in {"天", "日"}:
        return amount
    if unit.startswith(("w", "wk")):
        return amount * 7
    if unit in {"周", "週", "週間", "週间", "星期"}:
        return amount * 7
    if unit.startswith(("mo", "mon")):
        return amount * 30
    if unit in {"个月", "個月", "月", "か月", "ヶ月", "ケ月"}:
        return amount * 30
    if unit.startswith(("y", "yr")):
        return amount * 365
    if unit == "年":
        return amount * 365
    return None


def _days_from_iso_timestamp(value: str, *, now: datetime | None = None) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    delta = current - parsed.astimezone(timezone.utc)
    return max(0, delta.days)


def _temporal_bucket(age_days: int | None) -> str:
    if age_days is None:
        return "ambiguous"
    if age_days <= _RECENT_DAYS:
        return "recent"
    if age_days >= _OLD_DAYS:
        return "historical"
    return "mixed-age"


def _format_timestamp_for_llm(timestamp: str | None, metadata: dict | None) -> str | None:
    metadata = metadata or {}
    raw_timestamp = str(metadata.get("raw_timestamp") or "").strip()
    normalized = str(timestamp or "").strip()

    age_days = None
    if raw_timestamp:
        age_days = _days_from_relative_timestamp(raw_timestamp)
    if age_days is None and normalized:
        age_days = _days_from_relative_timestamp(normalized)
    if age_days is None and normalized:
        age_days = _days_from_iso_timestamp(normalized)

    if age_days is None:
        return normalized or raw_timestamp or None

    bucket = _temporal_bucket(age_days)
    display = raw_timestamp or normalized
    if normalized and raw_timestamp and normalized != raw_timestamp:
        return f"{display} ({bucket}; about {age_days} days old; normalized {normalized})"
    return f"{display} ({bucket}; about {age_days} days old)"


def _prepare_comments_for_llm(comments) -> list[dict]:
    """Normalize RawComment objects into small dicts used by the prompt templates."""
    prepared: list[dict] = []
    for c in comments:
        metadata = dict(getattr(c, "metadata", None) or {})
        prepared.append(
            {
                "text": (c.text or "").strip(),
                "likes": getattr(c, "likes", 0) or 0,
                "timestamp": _format_timestamp_for_llm(getattr(c, "timestamp", None), metadata),
            }
        )
    return prepared


def _reduce_topic_sentiment(outputs: list[TopicSentimentOutput]) -> TopicSentimentOutput:
    all_themes: list[str] = []
    for o in outputs:
        all_themes.extend([t.strip() for t in (o.themes or []) if t and t.strip()])
    theme_counts = Counter(all_themes)
    themes = [t for t, _ in theme_counts.most_common(5)]

    primary_topics = [o.primary_topic for o in outputs if o.primary_topic]
    if primary_topics:
        primary_topic = Counter(primary_topics).most_common(1)[0][0]
    else:
        primary_topic = "Unable to determine the main discussion topic reliably."

    overall = reduce_majority_vote([o.sentiment.overall for o in outputs if o.sentiment])

    per_theme_votes: dict[str, list[str]] = {}
    confidences: list[float] = []
    dists: list[dict[str, float]] = []
    per_comment: list = []

    for o in outputs:
        if not o.sentiment:
            continue
        confidences.append(float(o.sentiment.confidence or 0.0))
        if o.sentiment.tone_distribution:
            dists.append(o.sentiment.tone_distribution)
        for k, v in (o.sentiment.per_theme or {}).items():
            if not k:
                continue
            per_theme_votes.setdefault(k, []).append(v)
        per_comment.extend(o.sentiment.per_comment or [])

    per_theme: dict[str, str] = {
        k: reduce_majority_vote(vs) for k, vs in per_theme_votes.items()
    }

    confidence = sum(confidences) / max(1, len(confidences))
    tone_distribution = reduce_weighted_distribution(dists)

    sentiment = SentimentOutput(
        overall=overall,
        per_theme=per_theme,
        confidence=confidence,
        tone_distribution=tone_distribution,
        per_comment=per_comment,
    )

    return TopicSentimentOutput(
        themes=themes,
        primary_topic=primary_topic,
        sentiment=sentiment,
    )


def _reduce_context_profile(outputs: list[ContextProfileOutput]) -> ContextProfileOutput:
    temporal = reduce_majority_vote([o.context.temporal_validity for o in outputs if o.context])
    platform_notes = [o.context.platform_notes for o in outputs if o.context and o.context.platform_notes]
    engagement_patterns = [o.context.engagement_pattern for o in outputs if o.context and o.context.engagement_pattern]

    platform_note = Counter(platform_notes).most_common(1)[0][0] if platform_notes else ""
    engagement_pattern = Counter(engagement_patterns).most_common(1)[0][0] if engagement_patterns else ""

    context = ContextOutput(
        temporal_validity=temporal,
        platform_notes=platform_note,
        engagement_pattern=engagement_pattern,
    )

    segments: list[str] = []

    audience_orientation_vals: list[str] = []
    discussion_style_vals: list[str] = []
    expertise_level_vals: list[str] = []
    constructiveness_level_vals: list[str] = []
    consensus_level_vals: list[str] = []
    temporal_relevance_vals: list[str] = []
    cultural_tone_vals: list[str] = []

    profile_summaries: list[str] = []
    confidence_vals: list[str] = []
    evidence_items: list[str] = []
    risk_flags_items: list[str] = []

    for o in outputs:
        up = o.user_profile
        if not up:
            continue

        segments.extend([s.strip() for s in (up.audience_profile or []) if s and s.strip()])

        bp = up.behavioral_profile
        if not bp:
            continue

        if getattr(bp, "audience_orientation", None):
            audience_orientation_vals.append(bp.audience_orientation)
        if getattr(bp, "discussion_style", None):
            discussion_style_vals.append(bp.discussion_style)
        if getattr(bp, "expertise_level", None):
            expertise_level_vals.append(bp.expertise_level)
        if getattr(bp, "constructiveness_level", None):
            constructiveness_level_vals.append(bp.constructiveness_level)
        if getattr(bp, "consensus_level", None):
            consensus_level_vals.append(bp.consensus_level)
        if getattr(bp, "temporal_relevance", None):
            temporal_relevance_vals.append(bp.temporal_relevance)
        if getattr(bp, "cultural_tone", None):
            cultural_tone_vals.append(bp.cultural_tone)

        if getattr(bp, "profile_summary", None):
            profile_summaries.append(bp.profile_summary)
        if getattr(bp, "confidence", None):
            confidence_vals.append(bp.confidence)

        evidence_items.extend([e for e in (getattr(bp, "evidence", None) or []) if e])
        risk_flags_items.extend([r for r in (getattr(bp, "risk_flags", None) or []) if r])

    seg_counts = Counter(segments)
    audience_profile = [s for s, _ in seg_counts.most_common(5)]

    def _mode(vals: list[str], default: str) -> str:
        return Counter([v for v in vals if v]).most_common(1)[0][0] if vals else default

    behavioral_profile = BehavioralProfile(
        demographics="General audience",
        expertise="Mixed knowledge levels",
        engagement=_mode(discussion_style_vals, "mixed"),
        audience_orientation=_mode(audience_orientation_vals, "mixed_audience"),
        discussion_style=_mode(discussion_style_vals, "mixed"),
        expertise_level=_mode(expertise_level_vals, "mixed"),
        constructiveness_level=_mode(constructiveness_level_vals, "medium"),
        consensus_level=_mode(consensus_level_vals, "medium_consensus"),
        temporal_relevance=_mode(temporal_relevance_vals, "mixed"),
        cultural_tone=_mode(cultural_tone_vals, "mixed"),
        profile_summary=(Counter(profile_summaries).most_common(1)[0][0] if profile_summaries else ""),
        confidence=_mode(confidence_vals, "") or None,
        evidence=list(dict.fromkeys(evidence_items))[:6],
        risk_flags=list(dict.fromkeys(risk_flags_items))[:6],
    )

    user_profile = UserProfileOutput(
        audience_profile=audience_profile,
        behavioral_profile=behavioral_profile,
    )

    return ContextProfileOutput(context=context, user_profile=user_profile)


def _run_topic_sentiment_map_reduce(
    chunks: list[list[dict]],
    source: str,
    cancel_event: threading.Event | None = None,
) -> TopicSentimentOutput:
    outputs: list[TopicSentimentOutput] = []
    offset = 0
    for chunk in chunks:
        _check_cancelled(cancel_event)
        chunk_output = run_topic_sentiment_agent(chunk, source)
        if chunk_output.sentiment and chunk_output.sentiment.per_comment:
            chunk_output.sentiment.per_comment = [
                CommentSentimentEntry(index=entry.index + offset, tone=entry.tone)
                for entry in chunk_output.sentiment.per_comment
            ]
        outputs.append(chunk_output)
        offset += len(chunk)
        _check_cancelled(cancel_event)
    return _reduce_topic_sentiment(outputs)


def _run_context_profile_map_reduce(
    chunks: list[list[dict]],
    source: str,
    page_title: str,
    cancel_event: threading.Event | None = None,
) -> ContextProfileOutput:
    outputs: list[ContextProfileOutput] = []
    for chunk in chunks:
        _check_cancelled(cancel_event)
        outputs.append(run_context_profile_agent(chunk, source, page_title))
        _check_cancelled(cancel_event)
    return _reduce_context_profile(outputs)



def orchestrate(request: SummarizeRequest, cancel_event: threading.Event | None = None) -> SummarizeResponse:
    """Run the deep multi-agent analysis pipeline.

    Stages (high level):
    1) Normalize inputs into prompt-friendly dicts (timestamps, likes, text)
    2) Chunk comments to fit LLM context limits
    3) Run specialist agents either in a single pass or map-reduce across chunks
       - TopicSentimentAgent
       - ContextProfileAgent
    4) Select top-K representative comments via the deterministic scorer
    5) Run Aggregator to synthesize a final summary anchored on key comments

    Cancellation:
    - `cancel_event` can be set by callers (e.g. UI cancellation) to abort early.
    - The orchestrator checks the event between LLM calls and raises
      `AnalysisCancelledError`.
    """
    logger.info("Received %d raw comments", len(request.comments))
    _orchestrator_debug(
        "request",
        source=request.source.value,
        analysis_mode=getattr(request, "analysis_mode", None),
        page_url=request.page_url,
        page_title=request.page_title,
        raw_comment_count=len(request.comments),
    )

    comments = _prepare_comments_for_llm(request.comments)

    if not comments:
        raise ValueError("No usable comments provided in request.")

    source = request.source.value
    page_title = request.page_title or ""

    cfg = ChunkingConfig(max_input_tokens=4000, min_comments_per_chunk=10, max_comment_chars=350)
    chunks = chunk_comments(comments, config=cfg, prompt_overhead_tokens=600)
    _orchestrator_debug(
        "chunking",
        chunk_count=len(chunks),
        chunk_sizes=[len(chunk) for chunk in chunks],
        sample_comments=[c["text"][:120] for c in comments[:3]],
    )

    _check_cancelled(cancel_event)

    if len(chunks) == 1:
        _orchestrator_debug("execution_mode", mode="single_pass", chunk_count=1)

        _check_cancelled(cancel_event)
        topic_sentiment = run_topic_sentiment_agent(chunks[0], source)
        _orchestrator_debug(
            "topic_sentiment_single_pass",
            themes=topic_sentiment.themes,
            primary_topic=topic_sentiment.primary_topic,
            overall_sentiment=topic_sentiment.sentiment.overall if topic_sentiment.sentiment else None,
        )

        _check_cancelled(cancel_event)
        context_profile = run_context_profile_agent(chunks[0], source, page_title)
        _orchestrator_debug(
            "context_profile_single_pass",
            temporal_validity=context_profile.context.temporal_validity if context_profile.context else None,
            engagement_pattern=context_profile.context.engagement_pattern if context_profile.context else None,
            audience_profile=context_profile.user_profile.audience_profile if context_profile.user_profile else None,
        )

        _check_cancelled(cancel_event)
    else:
        _orchestrator_debug("execution_mode", mode="map_reduce", chunk_count=len(chunks))

        _check_cancelled(cancel_event)
        topic_sentiment = _run_topic_sentiment_map_reduce(
            chunks,
            source,
            cancel_event=cancel_event,
        )
        _orchestrator_debug(
            "topic_sentiment_map_reduce",
            themes=topic_sentiment.themes,
            primary_topic=topic_sentiment.primary_topic,
            overall_sentiment=topic_sentiment.sentiment.overall if topic_sentiment.sentiment else None,
        )

        _check_cancelled(cancel_event)
        context_profile = _run_context_profile_map_reduce(
            chunks,
            source,
            page_title,
            cancel_event=cancel_event,
        )
        _orchestrator_debug(
            "context_profile_map_reduce",
            temporal_validity=context_profile.context.temporal_validity if context_profile.context else None,
            engagement_pattern=context_profile.context.engagement_pattern if context_profile.context else None,
            audience_profile=context_profile.user_profile.audience_profile if context_profile.user_profile else None,
        )

        _check_cancelled(cancel_event)

    context = context_profile.context
    user_profile = context_profile.user_profile

    # Score the full (post-prepare) comment set and pick top-K verbatim
    # texts to anchor the aggregator's synthesis on. The scorer runs on the
    # whole comment list (not chunk-local) so K reflects global importance.
    comment_scores = score_comments(comments)
    top_indices = select_top_k_indices(comment_scores)
    key_comments = [comments[i].get("text", "") for i in top_indices]
    _orchestrator_debug(
        "aggregator_key_comments",
        total_comments=len(comments),
        top_k=len(key_comments),
        previews=[t[:120] for t in key_comments],
    )

    _check_cancelled(cancel_event)
    _orchestrator_debug("aggregator_start", chunk_count=len(chunks))
    summary = run_aggregator(
        topic=topic_sentiment,
        sentiment=topic_sentiment.sentiment,
        context=context,
        source=source,
        user_profile=user_profile,
        key_comments=key_comments,
    )
    _orchestrator_debug(
        "aggregator_done",
        summary_preview=(summary or "")[:200] if isinstance(summary, str) else None,
        summary_length=len(summary) if isinstance(summary, str) else None,
        themes=topic_sentiment.themes,
        primary_topic=topic_sentiment.primary_topic,
        sentiment_overall=topic_sentiment.sentiment.overall if topic_sentiment.sentiment else None,
    )
    _check_cancelled(cancel_event)

    return SummarizeResponse(
        summary=summary,
        themes=topic_sentiment.themes,
        primary_topic=topic_sentiment.primary_topic,
        sentiment=topic_sentiment.sentiment,
        context=context,
        user_profile=user_profile,
    )
