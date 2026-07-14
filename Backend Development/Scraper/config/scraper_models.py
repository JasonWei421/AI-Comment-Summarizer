"""
数据模型和常量定义。
所有 scraper 文件共用的 CommentItem、默认 headers、CSS 选择器、噪声过滤规则。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# ─── 默认请求头 ────────────────────────────────────────────────────────────────
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/123.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

# ─── 高互动阈值 ────────────────────────────────────────────────────────────────
DEFAULT_HIGH_ENGAGEMENT_THRESHOLDS = {
    "likes": 20,
    "replies_count": 5,
    "score": 10,
}

# ─── 通用评论区 CSS 选择器（按优先级排列）───────────────────────────────────────
GENERIC_COMMENT_SELECTORS = [
    "[itemprop='reviewBody']",
    "[itemprop='review']",
    "[data-review-id]",
    "[data-bv-review-id]",
    "[data-testid*='review']",
    "[data-testid*='comment']",
    "[class*='review-card' i]",
    "[class*='review-item' i]",
    "[class*='review-body' i]",
    "[class*='review-content' i]",
    "[class*='review-text' i]",
    "[class*='bv-content-review' i]",
    "[class*='bv-review' i]",
    "[class*='review' i]",
    "[class*='comment']",
    "[id*='review']",
    "[id*='comment']",
    "[class*='reply']",
    "article",
]

# ─── 噪声文本模式（匹配到则跳过）──────────────────────────────────────────────
NOISE_TEXT_PATTERNS = (
    "sort by",
    "show more comments",
    "load more comments",
    "view replies",
    "leave a comment",
    "comments are closed",
    "add a comment",
    "@font-face",
    "font-family:",
    "src:url(",
    "src: url(",
    "privacy policy",
    "terms of service",
    "cookie policy",
    "accept cookies",
    "sign in to comment",
    "log in to comment",
    "up next",
    "related videos",
    "recommended for you",
    "watch later",
)

# ─── 备用 User-Agent 列表（反爬重试时轮换）────────────────────────────────────
FALLBACK_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
]

# ─── Playwright 总超时（秒）────────────────────────────────────────────────────
PLAYWRIGHT_TIMEOUT = 180


# ─── 评论数据模型 ──────────────────────────────────────────────────────────────
@dataclass
class CommentItem:
    """统一的评论数据结构，所有平台抓取后都转成这个格式。"""
    text: str
    comment_id: str | None = None
    source_comment_id: str | None = None
    parent_comment_id: str | None = None
    timestamp: str | None = None
    likes: int = 0
    replies_count: int = 0
    score: int | float = 0
    rank: int | None = None
    is_reply: bool = False
    reply_depth: int = 0
    user: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
