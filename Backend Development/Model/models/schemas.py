"""Pydantic / Enum data models for the comment summarization API.

- Input models represent the raw data received from the Chrome extension
  (``SummarizeRequest``, ``RawComment``, ``CommentSource``).
- Output models represent the structured data returned by the LLM agents
  to keep response shape consistent across providers.

Also hosts the custom exception types raised across the scraper and
orchestrator layers (``AnalysisCancelledError``, ``ApifyRouterTimeoutError``)
so backend handlers can map them to user-facing status codes.
"""

from pydantic import BaseModel, Field
from typing import List, Optional, Literal
from enum import Enum


class AnalysisCancelledError(Exception):
    """Raised when the user cancels an in-flight analysis.

    This is raised by the scraper and/or `Model.agents.orchestrator` and can be
    translated into an early-exit response at higher layers.
    """

    pass


class ApifyRouterTimeoutError(Exception):
    """Cloud Apify router signalled a downstream timeout via its sentinel
    item. Carries a user-facing message that callers can surface to the
    extension UI (typically as an HTTP 400 detail). Raised when the cloud
    router exhausted its 180s budget before the platform actor (currently
    only Reddit emits this sentinel) returned usable data — local fallback
    on the same large thread is also expected to fail, so we short-circuit
    to a friendly UI prompt rather than burning more time."""

    def __init__(self, message: str, *, platform: str | None = None, downstream_status: str | None = None):
        super().__init__(message)
        self.message = message
        self.platform = platform
        self.downstream_status = downstream_status


class CommentSource(str, Enum):
    """Supported platforms / sources for comments."""
    REDDIT = "reddit"
    YOUTUBE = "youtube"
    X = "x"
    TIKTOK = "tiktok"
    LINKEDIN = "linkedin"

    BILIBILI = "bilibili"

    GOOGLE_REVIEWS = "google_reviews"
    AMAZON_REVIEWS = "amazon_reviews"
    BOOKING_REVIEWS = "booking_reviews"

    STACKOVERFLOW = "stackoverflow"
    GENERIC = "generic"


class RawComment(BaseModel):
    """Raw comment payload sent from the scraper or frontend."""

    text: str
    likes: int = 0
    timestamp: Optional[str] = None

    # Common structural fields
    author: Optional[str] = None
    is_reply: bool = False
    reply_depth: int = 0
    parent_comment_id: Optional[str] = None
    source_comment_id: Optional[str] = None

    # Extensible metadata for platform-specific information
    metadata: dict = Field(default_factory=dict)


class SummarizeRequest(BaseModel):
    """Request payload for comment analysis.

    The backend typically receives this from the extension or a scraper layer.
    `analysis_mode` selects between the cheap basic summary and the deep
    multi-agent pipeline.
    """

    comments: List[RawComment] = Field(..., min_length=1)
    source: CommentSource = CommentSource.GENERIC
    analysis_mode: Literal["basic", "deep_comments"] = "basic"

    page_url: Optional[str] = None
    page_title: Optional[str] = None


class BasicSummaryOutput(BaseModel):
    summary: str


class TopicOutput(BaseModel):
    themes: List[str]
    primary_topic: str


class CommentSentimentEntry(BaseModel):
    index: int
    tone: str


class SentimentOutput(BaseModel):
    overall: str
    per_theme: dict[str, str]
    confidence: float
    tone_distribution: dict[str, float] = Field(default_factory=dict)
    per_comment: List[CommentSentimentEntry] = Field(default_factory=list)


class ContextOutput(BaseModel):
    temporal_validity: str
    platform_notes: str
    engagement_pattern: str


class BehavioralProfile(BaseModel):
    # Existing fields kept for compatibility
    demographics: str = "unknown"
    expertise: str = "mixed"
    engagement: str = "mixed"

    # New behavioral profiling fields
    audience_orientation: str = "mixed_audience"
    discussion_style: str = "mixed"
    expertise_level: str = "mixed"
    constructiveness_level: str = "medium"
    consensus_level: str = "medium_consensus"
    temporal_relevance: str = "mixed"
    cultural_tone: str = "mixed"
    profile_summary: str = ""

    # Optional but recommended
    confidence: Optional[str] = None
    evidence: List[str] = Field(default_factory=list)
    risk_flags: List[str] = Field(default_factory=list)


class UserProfileOutput(BaseModel):
    audience_profile: List[str]
    behavioral_profile: BehavioralProfile


class TopicSentimentOutput(BaseModel):
    themes: List[str]
    primary_topic: str
    sentiment: SentimentOutput


class ContextProfileOutput(BaseModel):
    context: ContextOutput
    user_profile: UserProfileOutput


class SummarizeResponse(BaseModel):
    """Deep analysis response returned by the orchestrator."""
    summary: str
    themes: List[str]
    primary_topic: str
    sentiment: SentimentOutput
    context: ContextOutput
    user_profile: UserProfileOutput
