"""
Standalone agent test runner.

Run this file directly to test each agent against real Gemini API calls,
completely isolated from FastAPI, preprocessing, and ranking layers.

Usage:
    python agent_pipeline_runner.py                      # run consolidated pipeline
    python agent_pipeline_runner.py basic_summary        # Basic Mode summary-only agent
    python agent_pipeline_runner.py topic_sentiment      # Topic+Sentiment consolidated agent
    python agent_pipeline_runner.py context_profile      # Context+UserProfile consolidated agent
    python agent_pipeline_runner.py aggregator           # Aggregator only
    python agent_pipeline_runner.py pipeline             # full chained pipeline (no stubs)

(Older per-agent commands may be removed over time.)

Requirements:
    - GOOGLE_API_KEY set in your .env file (or as an env variable)
    - pip install langchain-google-genai pydantic-settings python-dotenv
"""

import sys
import time
from dotenv import load_dotenv

from Model.agents.basic_summary_agent import run_basic_summary_agent
from Model.agents.aggregator import run_aggregator
from Model.agents.topic_sentiment_agent import run_topic_sentiment_agent
from Model.agents.context_profile_agent import run_context_profile_agent
from Model.models.schemas import ContextOutput, SentimentOutput

load_dotenv()   # must run before any settings import

# ── Sample data ───────────────────────────────────────────────────────────────


SAMPLE_COMMENTS = [
    {
        "text": "The new MacBook Pro battery life is incredible. Getting 14-15 hours easily.",
        "likes": 342,
        "timestamp": "2024-11-01T09:00:00Z", "score": 0.91,
    },
    {
        "text": "Performance is top notch for software development. Compiles are so fast.",
        "likes": 280,
        "timestamp": "2024-11-01T10:30:00Z", "score": 0.87,
    },
    {
        "text": "The price is way too high. You are paying the Apple tax for sure.",
        "likes": 195,
        "timestamp": "2024-11-01T11:00:00Z", "score": 0.72,
    },
    {
        "text": "M3 chip is a beast. Final Cut renders in real time with no fan noise.",
        "likes": 165,
        "timestamp": "2024-11-01T12:00:00Z", "score": 0.69,
    },
    {
        "text": "Repairability is terrible. Glued together, impossible to upgrade RAM.",
        "likes": 140,
        "timestamp": "2024-11-01T13:00:00Z", "score": 0.61,
    },
    {
        "text": "Switched from Windows and the ecosystem integration is seamless.",
        "likes": 120,
        "timestamp": "2024-11-01T14:00:00Z", "score": 0.58,
    },
    {
        "text": "Display is gorgeous. Best screen I have ever used on a laptop.",
        "likes": 98,
        "timestamp": "2024-11-01T15:00:00Z", "score": 0.52,
    },
]

SAMPLE_SOURCE = "reddit"
SAMPLE_PAGE_TITLE = "r/apple — MacBook Pro M3 — Megathread"


# ── Helpers ───────────────────────────────────────────────────────────────────

def header(title: str):
    print(f"\n{'=' * 60}")
    print(f"  {title}")
    print(f"{'=' * 60}")


def ok(label: str, value):
    print(f"  ✓  {label}: {value}")


def section(label: str):
    print(f"\n  --- {label} ---")


# ── Individual agent tests ────────────────────────────────────────────────────

def test_topic_sentiment_agent():
    header("TOPIC + SENTIMENT AGENT")
    print(f"  Input: {len(SAMPLE_COMMENTS)} comments | platform: {SAMPLE_SOURCE}")
    section("Calling Gemini...")

    t0 = time.time()
    result = run_topic_sentiment_agent(SAMPLE_COMMENTS, SAMPLE_SOURCE)
    elapsed = time.time() - t0

    section("Result")
    ok("primary_topic", result.primary_topic)
    ok("themes", result.themes)
    ok("sentiment.overall", result.sentiment.overall)
    ok("sentiment.confidence", result.sentiment.confidence)
    ok("sentiment.tone_distribution", result.sentiment.tone_distribution)
    ok("latency", f"{elapsed:.2f}s")
    print(f"\n  Full output:\n  {result.model_dump_json(indent=2)}")
    return result


def test_context_profile_agent():
    header("CONTEXT + USER PROFILE AGENT")
    print(f"  Input: {len(SAMPLE_COMMENTS)} comments | page: {SAMPLE_PAGE_TITLE}")
    section("Calling Gemini...")

    t0 = time.time()
    result = run_context_profile_agent(SAMPLE_COMMENTS, SAMPLE_SOURCE, SAMPLE_PAGE_TITLE)
    elapsed = time.time() - t0

    section("Result")
    ok("temporal_validity", result.context.temporal_validity)
    ok("platform_notes", result.context.platform_notes)
    ok("engagement_pattern", result.context.engagement_pattern)
    ok("audience_profile", result.user_profile.audience_profile)

    bp = result.user_profile.behavioral_profile
    ok("audience_orientation", bp.audience_orientation)
    ok("discussion_style", bp.discussion_style)
    ok("expertise_level", bp.expertise_level)
    ok("constructiveness_level", bp.constructiveness_level)
    ok("consensus_level", bp.consensus_level)
    ok("temporal_relevance", bp.temporal_relevance)
    ok("cultural_tone", bp.cultural_tone)
    ok("profile_summary", bp.profile_summary)
    ok("confidence", bp.confidence)
    ok("evidence", bp.evidence)
    ok("risk_flags", bp.risk_flags)

    ok("latency", f"{elapsed:.2f}s")
    print(f"\n  Full output:\n  {result.model_dump_json(indent=2)}")
    return result


def test_basic_summary_agent():
    header("BASIC SUMMARY AGENT")
    print(f"  Input: {len(SAMPLE_COMMENTS)} comments | platform: {SAMPLE_SOURCE}")
    section("Calling Gemini...")

    t0 = time.time()
    result = run_basic_summary_agent(SAMPLE_COMMENTS, SAMPLE_SOURCE, SAMPLE_PAGE_TITLE)
    elapsed = time.time() - t0

    section("Result")
    ok("summary", result.summary)
    ok("latency", f"{elapsed:.2f}s")
    print(f"\n  Full output:\n  {result.model_dump_json(indent=2)}")
    return result


def test_aggregator(topic_sentiment=None, context: ContextOutput | None = None):
    topic_sentiment = topic_sentiment or type(
        "TS",
        (),
        {
            "themes": ["battery life", "performance", "price vs value", "repairability"],
            "primary_topic": "User reviews of the MacBook Pro M3 covering performance, price, and build quality",
        },
    )()
    sentiment = SentimentOutput(
        overall="mixed",
        per_theme={
            "battery life": "positive",
            "performance": "positive",
            "price vs value": "negative",
            "repairability": "negative",
        },
        confidence=0.88,
        tone_distribution={"positive": 0.5, "negative": 0.4, "neutral": 0.1},
    )
    context = context or ContextOutput(
        temporal_validity="current",
        platform_notes="Reddit tech community with strong upvote engagement on performance comments",
        engagement_pattern="Mixed debate with strong consensus on performance but divisive opinions on price",
    )

    header("AGGREGATOR")
    section("Calling Gemini...")

    t0 = time.time()
    result = run_aggregator(topic_sentiment, sentiment, context, SAMPLE_SOURCE)
    elapsed = time.time() - t0

    section("Result")
    print(f"\n  Summary:\n  {result}")
    ok("latency", f"{elapsed:.2f}s")
    return result


def test_full_pipeline():
    header("FULL PIPELINE (Topic+Sentiment → Context+Profile → Aggregator)")
    total_start = time.time()

    print("  [1/3] Running Topic+Sentiment agent...")
    topic_sentiment = test_topic_sentiment_agent()

    print("\n  [2/3] Running Context+UserProfile agent...")
    context_profile = test_context_profile_agent()

    print("\n  [3/3] Running Aggregator...")
    summary = run_aggregator(
        topic_sentiment,
        topic_sentiment.sentiment,
        context_profile.context,
        SAMPLE_SOURCE,
    )

    total = time.time() - total_start

    header("PIPELINE COMPLETE")
    print(f"\n  Final summary:\n  {summary}")
    print(f"\n  Audience segments: {context_profile.user_profile.audience_profile}")

    bp = context_profile.user_profile.behavioral_profile
    print(f"  Audience orientation: {bp.audience_orientation}")
    print(f"  Discussion style: {bp.discussion_style}")
    print(f"  Expertise level: {bp.expertise_level}")
    print(f"  Constructiveness: {bp.constructiveness_level}")
    print(f"  Consensus: {bp.consensus_level}")
    print(f"  Temporal relevance: {bp.temporal_relevance}")
    print(f"  Cultural tone: {bp.cultural_tone}")
    print(f"  Profile summary: {bp.profile_summary}")
    print(f"  Confidence: {bp.confidence}")
    print(f"  Evidence: {bp.evidence}")
    print(f"  Risk flags: {bp.risk_flags}")

    print(f"\n  Total pipeline latency: {total:.2f}s")


COMMANDS = {
    "basic_summary": test_basic_summary_agent,
    "topic_sentiment": test_topic_sentiment_agent,
    "context_profile": test_context_profile_agent,
    "aggregator": test_aggregator,
    "pipeline": test_full_pipeline,
    "all": test_full_pipeline,
}

if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "all"
    COMMANDS.get(arg, test_full_pipeline)()
