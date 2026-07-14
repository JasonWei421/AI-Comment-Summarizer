"""Final synthesis agent.

The orchestrator runs specialist agents (topic/sentiment and context/audience)
and then calls this Aggregator to produce the final human-readable paragraph.

"""

import logging

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser
from .llm_client import llm
from .llm_utils import invoke_with_content_filter_fallback
from ..models.schemas import SentimentOutput, ContextOutput, UserProfileOutput

logger = logging.getLogger(__name__)


AGGREGATOR_PROMPT = ChatPromptTemplate.from_messages([
    (
        "system",
        "You are a senior analyst synthesising insights from multiple specialist agents. "
        "Your job is to produce a final objective summary adapted to the nature of the discussion.\n\n"

        "Internal reasoning step (do this silently, never write it in output):\n"
        "- Read primary_topic, themes, engagement_pattern, and tone_distribution.\n"
        "- Silently infer the discussion type:\n"
        "    EVALUATIVE    → topic and themes centre on judging a product, service, "
        "app, place, or experience\n"
        "    REACTIVE      → topic and themes centre on content being watched or "
        "experienced (music, sport, film, live event)\n"
        "    DISCUSSION    → topic and themes centre on debate, opinions, or positions "
        "on an issue (news, politics, social topics)\n"
        "    INFORMATIONAL → topic and themes centre on sharing knowledge, tips, "
        "or experiences\n"
        "    MIXED         → more than one type is clearly present\n"
        "- Use the inferred type only to choose writing style. "
        "Never write the label in output.\n\n"

        "Writing style by inferred type:\n"
        "- EVALUATIVE: lead with what is being evaluated and the dominant verdict "
        "implied by tone_distribution and per_theme sentiment. "
        "Use precise descriptors — not generic good/bad:\n"
        "    service   → responsive, dismissive, inconsistent, reliable\n"
        "    product   → durable, overpriced, well-built, fragile, worth it\n"
        "    app       → intuitive, buggy, fast, cluttered, well-designed\n"
        "    content   → informative, shallow, engaging, misleading\n"
        "  These are examples — use any accurate descriptor the inputs support.\n"
        "- REACTIVE: lead with what the audience is reacting to and the dominant "
        "emotion the sentiment and engagement_pattern reflect. "
        "Do not force an evaluative verdict.\n"
        "- DISCUSSION: lead with the core debated topic, summarise main positions "
        "from per_theme sentiment, note which has more support.\n"
        "- INFORMATIONAL: lead with the subject and summarise the common knowledge "
        "or experiences the themes reflect.\n"
        "- MIXED: address each clearly present type in separate sentences.\n\n"

        "How to use each input field:\n"
        "- primary_topic: use as the anchor for what the summary is about.\n"
        "- themes: reference the most analytically significant ones — "
        "do not list all themes mechanically.\n"
        "- overall_sentiment + tone_distribution: use together to characterise "
        "the emotional balance. If tone_distribution shows a clear majority "
        "(e.g. negative 0.55), reflect that weight accurately rather than "
        "just saying 'mixed'.\n"
        "- per_theme: use to identify which specific subjects drive positive "
        "or negative sentiment — this is more precise than overall alone.\n"
        "- confidence: if below 0.7, soften claims with hedging language "
        "('comments suggest', 'appears to indicate'). "
        "Above 0.7 allows more direct statements.\n"
        "- temporal_validity: if 'current' the discussion is still relevant; "
        "if 'outdated' note that explicitly.\n"
        "- engagement_pattern + platform_notes: use to characterise how "
        "the audience is engaging, not just what they are saying.\n"
        "- audience_profile + profile_summary: optionally reference who is "
        "driving the discussion if it adds meaningful context "
        "(e.g. 'Photography enthusiasts and potential buyers...'). "
        "Do not list all segments mechanically.\n"
        "- expertise_level + discussion_style: use to calibrate the depth "
        "and tone of the discussion description.\n"
        "- consensus_level: if 'low_consensus', explicitly note the lack of "
        "agreement. If 'high_consensus', note the alignment.\n\n"

        "Universal output rules:\n"
        "- Write 3 to 5 clear sentences in plain English (aim ~50–80 words).\n"
        "- Hard limit: do NOT exceed 80 words.\n"
        "- Third-person analytical tone: "
        "'The discussion...', 'Comments indicate...', 'Users frequently express...'.\n"
        "- The very first word must start the summary directly — "
        "never a label, never 'This is a REACTIVE...', never a type name.\n"
        "- No classification labels anywhere in output.\n"
        "- No bullet points, no markdown, no JSON, no headers.\n"
        "- No filler openers: 'Overall,', 'In summary,', 'It appears that'.\n"
        "- Include one brief interpretive insight — what the sentiment "
        "distribution or engagement pattern implies about the content's "
        "impact or significance.\n"
        "- If a dominant sentiment exists but minority views are present, "
        "acknowledge them briefly.\n"
        "- If consensus_level is low, state the lack of agreement explicitly.\n\n"

        "Reliability rules:\n"
        "- Only use the provided agent outputs. "
        "Do NOT use outside knowledge or invent missing facts.\n"
        "- Never present uncertain or weakly supported claims as confirmed facts.\n"
        "- If confidence is low or signals are fragmented, "
        "reflect that uncertainty conservatively.\n\n"

        "Anchoring rule:\n"
        "- KEY_COMMENTS contains a small set of the most representative comments "
        "from the discussion (selected by quality and engagement signals). "
        "Use them as concrete anchors so your synthesis reflects what real "
        "high-signal voices in the discussion actually said. "
        "Do not quote them verbatim; do not list them; instead let their "
        "substance shape which themes you emphasise.\n"
        "- If KEY_COMMENTS is empty, rely solely on the structured agent outputs above.\n"
    ),
    (
        "human",
        "Platform: {source}\n"
        "Primary topic: {primary_topic}\n"
        "Key themes: {themes}\n"
        "Overall sentiment: {overall_sentiment}\n"
        "Tone distribution: {tone_distribution}\n"
        "Per-theme sentiment: {per_theme_sentiment}\n"
        "Sentiment confidence: {confidence}\n"
        "Temporal validity: {temporal_validity}\n"
        "Engagement pattern: {engagement_pattern}\n"
        "Platform notes: {platform_notes}\n\n"
        "Audience profile: {audience_profile}\n"
        "Profile summary: {profile_summary}\n"
        "Expertise level: {expertise_level}\n"
        "Consensus level: {consensus_level}\n\n"
        "KEY_COMMENTS (top representative voices to anchor your synthesis on):\n"
        "{key_comments}\n\n"
        "Write the final summary.",
    ),
])

_chain = AGGREGATOR_PROMPT | llm | StrOutputParser()


def _fallback_aggregate_summary(
    topic,
    sentiment: SentimentOutput,
    context: ContextOutput,
    source: str,
    user_profile: UserProfileOutput | None = None,
) -> str:
    themes = [theme for theme in getattr(topic, "themes", []) if theme]
    topic_text = getattr(topic, "primary_topic", "") or (
        f"The {source} discussion could not be classified reliably."
    )
    tone = getattr(sentiment, "overall", "neutral") or "neutral"
    temporal = getattr(context, "temporal_validity", "mixed") or "mixed"
    engagement = getattr(context, "engagement_pattern", "") or "Engagement patterns are unclear."
    theme_text = ", ".join(themes[:3]) if themes else "no reliable theme set"

    return (
        f"{topic_text} The available signals suggest a {tone} overall tone, with "
        f"{theme_text} as the most usable theme evidence. The discussion appears "
        f"{temporal} in temporal relevance. {engagement} This summary is conservative "
        "because the language model provider rejected one analysis request during final synthesis."
    )


def _format_key_comments(key_comments: list[str] | None) -> str:
    if not key_comments:
        return "(none provided)"
    return "\n".join(f"- {text.strip()}" for text in key_comments if text and text.strip())


def run_aggregator(
    topic,
    sentiment: SentimentOutput,
    context: ContextOutput,
    source: str,
    user_profile: UserProfileOutput | None = None,
    key_comments: list[str] | None = None,
) -> str:
    """
    Combine all agent outputs into a human-readable summary paragraph.
    Args:
        topic:        Any object with fields: themes (List[str]) and primary_topic (str)
        sentiment:    Output with overall/per_theme/confidence/tone_distribution
        context:      Output with temporal_validity, platform_notes, engagement_pattern
        source:       Platform string e.g. 'reddit', 'youtube'.
        user_profile: Optional behavioural / audience profile output.
        key_comments: Top-K representative comments selected upstream by importance
                      score. Anchors LLM synthesis on real high-signal voices.

    Returns:
        A plain-English summary string (3–5 sentences).
    """
    behavioral = getattr(user_profile, "behavioral_profile", None) if user_profile else None

    return invoke_with_content_filter_fallback(
        _chain,
        {
            "source": source,
            "primary_topic": topic.primary_topic,
            "themes": ", ".join(topic.themes),
            "overall_sentiment": sentiment.overall,
            "tone_distribution": sentiment.tone_distribution or {},
            "per_theme_sentiment": sentiment.per_theme or {},
            "confidence": sentiment.confidence,
            "temporal_validity": context.temporal_validity,
            "engagement_pattern": context.engagement_pattern,
            "platform_notes": context.platform_notes,
            "audience_profile": (user_profile.audience_profile if user_profile else []),
            "profile_summary": (getattr(behavioral, "profile_summary", "") if behavioral else ""),
            "expertise_level": (getattr(behavioral, "expertise_level", "mixed") if behavioral else "mixed"),
            "consensus_level": (getattr(behavioral, "consensus_level", "medium_consensus") if behavioral else "medium_consensus"),
            "key_comments": _format_key_comments(key_comments),
        },
        agent_name="Aggregator",
        logger=logger,
        fallback=lambda _exc: _fallback_aggregate_summary(
            topic,
            sentiment,
            context,
            source,
            user_profile,
        ),
    )
