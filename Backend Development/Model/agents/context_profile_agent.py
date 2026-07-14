"""Context + audience profiling agent.

This agent produces metadata about the context and user profile behaviour that helps the final summary:
- Context profiling: temporal validity, platform-specific notes, engagement patterns.
- Audience profiling: broad segment labels, cautious behavioral profile with evidence and confidence.

Safety: prompts explicitly forbid inferring sensitive personal attributes.
"""

import json
import logging

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate

from .llm_client import llm
from .llm_utils import (
    extract_json_object,
    format_comments_for_prompt,
    invoke_with_content_filter_fallback,
)
from ..models.schemas import (
    BehavioralProfile,
    ContextOutput,
    ContextProfileOutput,
    UserProfileOutput,
)


logger = logging.getLogger(__name__)


CONTEXT_PROFILE_PROMPT = ChatPromptTemplate.from_messages([
    (
        "system",
        "You are a contextual + audience analysis expert in a multi-agent comment summarization system for a browser extension.\n\n"
        "Given user comments WITH timestamps and platform, do TWO things:\n"
        "(1) Assess the discussion context (temporal validity, platform notes, engagement pattern).\n"
        "(2) Infer a cautious audience profile (audience segments + behavioral profile).\n\n"
        "IMPORTANT: You MUST use the provided comment timestamps to infer context.temporal_validity.\n"
        "- Timestamps may be relative strings like '1 week ago', '2 days ago', '3 months ago'. Treat them as recency signals.\n"
        "- Use this guidance:\n"
        "  * current: most comments are recent (hours/days/weeks)\n"
        "  * outdated: most comments are old (many months/years)\n"
        "  * mixed: timestamps span both recent and old, or timestamps are missing/ambiguous\n\n"
        "Do NOT summarize sentiment or identify the main topic.\n\n"
        "Output rules:\n"
        "- Respond ONLY with a valid JSON object (no markdown, no code fences, no extra text).\n"
        "- Use double quotes for every key and every string value.\n"
        "- Do not put field names inside another field's string value.\n"
        "- Include every key shown in the template below.\n"
        "- Allowed enum values must be copied exactly from the pipe-separated options.\n\n"
        "Required JSON template:\n"
        "{{\n"
        "  \"context\": {{\n"
        "    \"temporal_validity\": \"current|outdated|mixed\",\n"
        "    \"platform_notes\": \"concise platform-specific interaction note\",\n"
        "    \"engagement_pattern\": \"concise description of interaction pattern\"\n"
        "  }},\n"
        "  \"user_profile\": {{\n"
        "    \"audience_profile\": [\"segment label 1\", \"segment label 2\"],\n"
        "    \"behavioral_profile\": {{\n"
        "      \"demographics\": \"one or two cautious broad sentences\",\n"
        "      \"expertise\": \"one sentence about knowledge level\",\n"
        "      \"engagement\": \"one sentence about how commenters interact\",\n"
        "      \"audience_orientation\": \"general_audience|enthusiasts|experienced_users|mixed_audience|newcomers\",\n"
        "      \"discussion_style\": \"reactive|analytical|advisory|debative|mixed\",\n"
        "      \"expertise_level\": \"low|medium|high|mixed\",\n"
        "      \"constructiveness_level\": \"low|medium|high\",\n"
        "      \"consensus_level\": \"low_consensus|medium_consensus|high_consensus\",\n"
        "      \"temporal_relevance\": \"highly_current|mixed|historical\",\n"
        "      \"cultural_tone\": \"formal|casual|meme_heavy|professional|emotionally_expressive|mixed\",\n"
        "      \"profile_summary\": \"one or two sentence summary\",\n"
        "      \"confidence\": \"low|medium|high\",\n"
        "      \"evidence\": [\"short evidence item 1\", \"short evidence item 2\"],\n"
        "      \"risk_flags\": []\n"
        "    }}\n"
        "  }}\n"
        "}}\n\n"
        "Field guidance:\n"
        "- audience_profile: return 2 to 5 short audience segment labels based strictly on comment evidence.\n"
        "- demographics: use broad, non-sensitive descriptions only.\n"
        "- evidence: return 2 to 5 short strings.\n\n"
        "Risk flags guidance (IMPORTANT):\n"
        "- risk_flags must be CONSISTENT and evidence-based.\n"
        "- Evaluate whether any of these risk signals are present. If YES, you MUST output at least 1 risk flag (do not return []).\n"
        "- Only return [] when the thread appears clean AND the evidence does not support any risk signal.\n"
        "- If you set a risk flag, ensure at least one evidence item supports it.\n"
        "- Use ONLY these risk flag strings (keep exact spelling):\n"
        "  * 'spam_or_promotional_activity' (ads, giveaways, affiliate/ref links, suspicious solicitations)\n"
        "  * 'bot_like_or_repeated_comments' (near-duplicates, repeated phrases, copy-paste patterns)\n"
        "  * 'high_toxicity_or_personal_attacks' (insults, harassment, aggressive targeting)\n"
        "  * 'off_topic_derailment' (thread is dominated by unrelated topics/memes)\n"
        "  * 'misinformation_or_unverifiable_claims' (confident claims without support, obviously false info, conspiracy-style assertions)\n"
        "  * 'brigading_or_coordinated_behavior' (many similar posts urging action, vote/raid language, coordinated slogans)\n"
        "  * 'low_information_noise_dominates' (mostly emoji-only, one-liners, reaction noise, minimal substance)\n"
        "- Do NOT include sensitive demographic inferences as risk flags.\n\n"
        "Constraints:\n"
        "- Do NOT infer sensitive personal attributes (religion, health, sexuality, race, political identity).\n"
        "- Only use evidence from the provided comments, timestamps, and platform.\n"
        "- Treat slang, typos, mixed-language comments, and informal writing carefully based on context.\n"
        "- If the audience cannot be reliably inferred, return conservative broad labels and cautious behavioral descriptions rather than inventing specific groups.\n"
        "- Keep both platform_notes and engagement_pattern concise and directly useful for downstream summarization.\n"
        "- Do NOT confidently infer age, gender, nationality, profession, or education unless strongly and repeatedly supported by the comments.\n"
        "- Ignore/downweight spam, bots, promotions, duplicates, meme-only, emoji-only, low-info comments.\n"
        "- If temporal relevance is unclear, use 'mixed'.\n"
    ),
    (
        "human",
        "Platform: {source}\n\n"
        "Comments (with timestamps):\n{comments_text}\n\n"
        "Return the JSON object only.",
    ),
])

_chain = CONTEXT_PROFILE_PROMPT | llm | StrOutputParser()


def _fallback_context_profile(comments: list[dict], source: str) -> ContextProfileOutput:
    """Conservative fallback used when the provider rejects/blocks content or output is malformed."""
    timestamps = [
        str(comment.get("timestamp") or "").strip().lower()
        for comment in comments
        if str(comment.get("timestamp") or "").strip()
    ]
    recent_markers = ("recent;", "current;", "(recent", "(current")
    old_markers = ("historical;", "outdated;", "(historical", "(outdated")
    has_recent = any(marker in ts for ts in timestamps for marker in recent_markers)
    has_old = any(marker in ts for ts in timestamps for marker in old_markers)

    if has_old:
        temporal_validity = "outdated"
        temporal_relevance = "historical"
    elif has_recent:
        temporal_validity = "current"
        temporal_relevance = "highly_current"
    else:
        temporal_validity = "mixed"
        temporal_relevance = "mixed"

    context = ContextOutput(
        temporal_validity=temporal_validity,
        platform_notes=(
            f"{source} comments were available, but the detailed audience profile "
            "could not be parsed reliably."
        ),
        engagement_pattern=(
            "Comment interaction appears mixed; use the topic and sentiment analysis "
            "for stronger signals."
        ),
    )
    behavioral_profile = BehavioralProfile(
        demographics=(
            "Broad commenter profile could not be inferred reliably from the structured "
            "profile output."
        ),
        expertise="Mixed or unclear knowledge level.",
        engagement="Mixed interaction style.",
        audience_orientation="mixed_audience",
        discussion_style="mixed",
        expertise_level="mixed",
        constructiveness_level="medium",
        consensus_level="medium_consensus",
        temporal_relevance=temporal_relevance,
        cultural_tone="mixed",
        profile_summary=(
            "Audience profile is conservative because the structured profile response "
            "could not be parsed."
        ),
        confidence="low",
        evidence=[],
        risk_flags=[],
    )
    return ContextProfileOutput(
        context=context,
        user_profile=UserProfileOutput(
            audience_profile=["General commenters"],
            behavioral_profile=behavioral_profile,
        ),
    )


def run_context_profile_agent(
    comments: list[dict],
    source: str,
    page_title: str,
) -> ContextProfileOutput:
    """Run the ContextProfileAgent and parse its JSON output into a Pydantic model."""
    comments_text = format_comments_for_prompt(comments, include_timestamps=True)
    raw = invoke_with_content_filter_fallback(
        _chain,
        {
            "source": source,
            "page_title": page_title or "",
            "comments_text": comments_text,
        },
        agent_name="ContextProfileAgent",
        logger=logger,
        fallback=lambda _exc: _fallback_context_profile(comments, source),
    )
    if isinstance(raw, ContextProfileOutput):
        return raw

    cleaned = extract_json_object(raw)

    try:
        data = json.loads(cleaned)
        return ContextProfileOutput(**data)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as e:
        logger.warning(
            "ContextProfileAgent returned malformed output. Falling back to conservative profile. Error: %s Raw response: %s",
            e,
            raw[:2000],
        )
        return _fallback_context_profile(comments, source)
