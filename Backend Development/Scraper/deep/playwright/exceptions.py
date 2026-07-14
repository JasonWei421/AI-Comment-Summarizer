from __future__ import annotations


class BlockedPageError(RuntimeError):
    def __init__(self, url: str, stage: str, reason: str, html: str | None = None):
        self.url = url
        self.stage = stage
        self.reason = reason
        self.html = html
        super().__init__(
            f"Blocked by anti-bot / human verification page at stage={stage}. "
            f"url={url!r}, reason={reason!r}"
        )


class PageLoadError(RuntimeError):
    def __init__(
        self,
        url: str,
        stage: str,
        reason: str,
        html: str | None = None,
        screenshot_bytes: bytes | None = None,
        diagnostics: dict | None = None,
    ):
        self.url = url
        self.stage = stage
        self.reason = reason
        self.html = html
        self.screenshot_bytes = screenshot_bytes
        self.diagnostics = diagnostics or {}
        super().__init__(
            f"Page did not render usable content at stage={stage}. "
            f"url={url!r}, reason={reason!r}"
        )
