from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ScrapeConfig:
    platform: str = "Generic"
    max_comments: int = 100
    scroll_rounds: int = 8
    scroll_pause_ms: int = 1200
    headless: bool = True
    save_debug_html: bool = False
    debug_html_path: str | None = None
    source_url: str | None = None
    cancel_event: Any | None = None


@dataclass(slots=True)
class ScrapeResult:
    reviews: list[dict[str, Any]] = field(default_factory=list)
    debug_html: str | None = None
    debug_html_by_stage: dict[str, str] = field(default_factory=dict)
    debug_screenshot_by_stage: dict[str, bytes] = field(default_factory=dict)
    diagnostics_by_stage: dict[str, dict[str, Any]] = field(default_factory=dict)
