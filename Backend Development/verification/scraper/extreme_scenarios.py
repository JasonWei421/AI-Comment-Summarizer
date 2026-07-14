"""
Cross-platform extreme-scenario coverage.

The README's Week 9 task lists "0 comments, restricted videos" as the
canonical edge cases. The aggregator-gate suite covers the 0-comments
case (timeline / feed / profile pages where there's no analyzable
target). This file covers the second half — pages whose URL is a real
detail page but where the captured HTML is degenerate:

  - Age-gated / privacy-restricted YouTube watch pages: comments
    section never renders; HTML has no comment markers, no
    ytInitialData, just an auth wall.
  - Empty / blank captures (race condition where the user fires the
    extension before the page DOM has settled).
  - Corrupted / truncated ytInitialData JSON (mid-stream cancel,
    network glitch).
  - Single-tweet status threads (a tweet with zero replies — the
    main tweet exists but should be skipped, leaving 0 comments).
  - LinkedIn post-detail page where comments haven't loaded yet
    (loading skeleton vs missing-comments).

Each case must produce a clean empty result rather than a crash, an
exception, or hallucinated comments. Behavior is pinned for the
parsers we own — the API-level "extracted_count=0 → HTTP 400" path
is already covered by main.py's existing guard at line 707.
"""

from __future__ import annotations

import unittest

from Scraper.normal.detection.page_types import detect_normal_page_type
from Scraper.normal.scraper_normal import scrape_normal


YOUTUBE_RESTRICTED_URL = "https://www.youtube.com/watch?v=AGE_GATED_ID"
X_STATUS_URL = "https://x.com/someuser/status/2052645715646849265"
LINKEDIN_POST_URL = (
    "https://www.linkedin.com/posts/microsoft-build-update-ugcPost-7329991434395160578-AbCd/"
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _youtube_age_gate_html() -> str:
    """Realistic shape of an age-restricted watch page: auth wall, no
    ytInitialData, no comment markers, just the gate UI."""
    return """
    <html><head><title>Sign in - YouTube</title></head>
    <body>
      <div id="content">
        <h1>Sign in to confirm your age</h1>
        <p>This video may be inappropriate for some users.</p>
        <button>Sign in</button>
      </div>
    </body></html>
    """


def _youtube_unavailable_html() -> str:
    """Realistic shape of a region-blocked / removed-video page."""
    return """
    <html><body>
      <div id="player">
        <div class="ytp-error">
          <span>Video unavailable</span>
          <p>This video is no longer available because the YouTube account associated with this video has been terminated.</p>
        </div>
      </div>
    </body></html>
    """


def _youtube_corrupted_initial_data_html() -> str:
    """ytInitialData present but truncated mid-JSON. Common when a
    capture races with page hydration. The parser must NOT crash; an
    empty list is the expected behavior."""
    return """
    <html><body>
      <script>
        var ytInitialData = {"contents": {"twoColumnWatchNextResults": {"results":
      </script>
    </body></html>
    """


def _empty_html() -> str:
    return ""


def _whitespace_only_html() -> str:
    return "   \n\t  \n"


def _x_status_with_no_replies_html() -> str:
    """A status URL where only the main tweet rendered — no replies
    yet, or replies failed to load. After main_status_id skip, the
    result must be 0."""
    return f"""
    <html><body>
      <main role="main"><section role="region">
        <div data-testid="cellInnerDiv">
          <article data-testid="tweet" role="article">
            <a href="/someuser/status/2052645715646849265"><time datetime="2026-05-08T17:04:00.000Z">2:04 AM</time></a>
            <div data-testid="tweetText">Original tweet, no replies.</div>
            <div data-testid="User-Name"><span>Someone</span><span>@someuser</span></div>
          </article>
        </div>
      </main></section>
    </body></html>
    """


def _linkedin_post_skeleton_html() -> str:
    """LinkedIn post-detail URL where the post card rendered but the
    comments lazy-load section is still empty (loading state)."""
    return """
    <html><body>
      <main>
        <article>
          <h2>Post title</h2>
          <p>Post body without any comments visible yet.</p>
        </article>
      </main>
    </body></html>
    """


# ---------------------------------------------------------------------------
# YouTube restricted / unavailable
# ---------------------------------------------------------------------------


class YouTubeRestrictedVideoTests(unittest.TestCase):
    """Restricted video pages reach `scrape_normal` but produce no
    extractable comments. The dispatcher must return [] cleanly so
    main.py's `extracted_count=0 → HTTP 400` guard fires with a
    "no comments detected" response (never a 500)."""

    def test_age_gate_html_returns_empty(self):
        result = scrape_normal(
            _youtube_age_gate_html(),
            YOUTUBE_RESTRICTED_URL,
            max_comments=50,
        )
        self.assertEqual(result, [])

    def test_video_unavailable_html_returns_empty(self):
        result = scrape_normal(
            _youtube_unavailable_html(),
            YOUTUBE_RESTRICTED_URL,
            max_comments=50,
        )
        self.assertEqual(result, [])

    def test_corrupted_initial_data_does_not_crash(self):
        # Page-type detection sees the literal string "ytinitialdata"
        # and routes to the JSON path; the JSON itself is malformed.
        # The dispatcher must catch the parse failure and fall through
        # to DOM extraction (which also finds nothing here).
        result = scrape_normal(
            _youtube_corrupted_initial_data_html(),
            YOUTUBE_RESTRICTED_URL,
            max_comments=50,
        )
        self.assertEqual(result, [])

    def test_age_gate_classifies_as_video_watch_page(self):
        # Pin the page-type so a future detection-rule reshuffle that
        # accidentally pushes age-gated pages into a different bucket
        # (e.g. youtube_other → aggregator gate would refuse) gets
        # caught here.
        page_type = detect_normal_page_type(
            "YouTube",
            YOUTUBE_RESTRICTED_URL,
            _youtube_age_gate_html(),
        )
        self.assertEqual(page_type, "video_watch_page")


# ---------------------------------------------------------------------------
# Empty / malformed HTML
# ---------------------------------------------------------------------------


class EmptyOrMalformedHtmlTests(unittest.TestCase):
    def test_empty_string_returns_empty(self):
        self.assertEqual(
            scrape_normal(_empty_html(), YOUTUBE_RESTRICTED_URL, max_comments=50),
            [],
        )
        self.assertEqual(
            scrape_normal(_empty_html(), X_STATUS_URL, max_comments=50),
            [],
        )

    def test_whitespace_only_returns_empty(self):
        self.assertEqual(
            scrape_normal(_whitespace_only_html(), X_STATUS_URL, max_comments=50),
            [],
        )

    def test_max_comments_zero_returns_empty(self):
        # Defensive: caller passes max_comments=0. Each parser must
        # short-circuit instead of doing a full pass and slicing to 0.
        result = scrape_normal(
            _x_status_with_no_replies_html(),
            X_STATUS_URL,
            max_comments=0,
        )
        self.assertEqual(result, [])


# ---------------------------------------------------------------------------
# Detail pages with zero loaded content
# ---------------------------------------------------------------------------


class StatusThreadWithoutRepliesTests(unittest.TestCase):
    def test_x_main_tweet_only_falls_through_to_generic_fallback(self):
        # KNOWN-LIMITATION CHARACTERIZATION TEST.
        #
        # _scrape_x_by_page_type at scraper_normal.py:92-99 invokes a
        # `scrape_generic_comments` fallback whenever the X parser
        # returns []. On a status thread with zero replies that means
        # the X parser correctly skips the main tweet (matching
        # main_status_id) but the generic fallback then picks the same
        # main tweet's text up as a "Generic" comment. Result: 1
        # spurious entry instead of the desired 0.
        #
        # Pinning this here so a future fix that gates the generic
        # fallback on `status_thread` (or that limits generic to skip
        # main_status_id text) flips this assertion and forces the
        # author to consciously update the test contract.
        result = scrape_normal(
            _x_status_with_no_replies_html(),
            X_STATUS_URL,
            max_comments=50,
        )

        # Today's behavior: 1 spurious comment from the generic fallback.
        # When the bug is fixed, the assertion below should be replaced
        # with `self.assertEqual(result, [])`.
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["metadata"].get("platform"), "Generic")
        self.assertEqual(result[0]["metadata"].get("source"), "html-parser")


class LinkedInPostSkeletonTests(unittest.TestCase):
    def test_post_detail_without_loaded_comments_returns_empty(self):
        # /posts/ URL but no comment markers means user opened the
        # popup before the comments section finished hydrating. We
        # expect [] (not a crash and not aggregator-gate refusal —
        # this URL is a real post target, just empty).
        result = scrape_normal(
            _linkedin_post_skeleton_html(),
            LINKEDIN_POST_URL,
            max_comments=50,
        )
        self.assertEqual(result, [])


if __name__ == "__main__":
    unittest.main()
