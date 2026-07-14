"""
Verify the aggregator-page gate in `scrape_normal`.

Backstory: before this gate, hitting the X /home timeline produced "5 fake
comments" because each top-level feed tweet was scraped as if it were a reply
to a single subject post. The gate refuses to scrape pages whose page_type
explicitly means "this URL is a navigation/aggregator surface, not a single
post with replies", so the LLM never sees stitched-together unrelated text.

The tests here pin both halves of the contract:
  1. Aggregator URLs → empty list (the bug case).
  2. Real detail pages with comment DOM → still parsed (the regression guard,
     so the gate can't grow into a blanket refusal).
"""

from __future__ import annotations

import unittest

from Scraper.normal.detection.page_types import detect_normal_page_type
from Scraper.normal.scraper_normal import (
    NON_ANALYZABLE_AGGREGATOR_PAGE_TYPES,
    scrape_normal,
)


X_TIMELINE_URL = "https://x.com/home"
X_STATUS_URL = "https://x.com/elonmusk/status/1234567890123456789"
YOUTUBE_HOME_URL = "https://www.youtube.com/"
REDDIT_SUBREDDIT_URL = "https://www.reddit.com/r/programming/"
LINKEDIN_FEED_URL = "https://www.linkedin.com/feed/"


def _x_timeline_html() -> str:
    # Simulates x.com/home: several independent tweet articles from unrelated
    # authors. Pre-gate, each of these would be returned as a "comment".
    return """
    <html><body>
      <article data-testid="tweet">
        <div data-testid="tweetText">Stella Sora event celebration drops today!</div>
      </article>
      <article data-testid="tweet">
        <div data-testid="tweetText">Wuthering Waves unveils Lucilla — academy president design.</div>
      </article>
      <article data-testid="tweet">
        <div data-testid="tweetText">Try our new AI tool, free 7-day trial.</div>
      </article>
      <article data-testid="tweet">
        <div data-testid="tweetText">Random food pic from my lunch.</div>
      </article>
      <article data-testid="tweet">
        <div data-testid="tweetText">Football match thread tonight, who's watching?</div>
      </article>
    </body></html>
    """


def _x_status_html() -> str:
    # Simulates a single tweet detail page with one reply. Post-gate this
    # should still be scraped (status_thread page type, not aggregator).
    return """
    <html><body>
      <article data-testid="tweet">
        <div data-testid="tweetText">Original tweet here.</div>
      </article>
      <article data-testid="tweet">
        <div data-testid="tweetText">This is a reply to the original tweet, with a useful opinion.</div>
      </article>
    </body></html>
    """


def _empty_aggregator_html() -> str:
    # Bare HTML with no platform-specific markers. Used for the youtube/
    # reddit/linkedin home pages — page_type detection falls through to
    # `*_other` because there are no comment DOM markers and the URL path
    # has no detail-page segment.
    return "<html><body><nav>Sidebar</nav><main>Welcome.</main></body></html>"


class NonAnalyzableAggregatorGateTests(unittest.TestCase):
    def test_x_timeline_url_classified_as_aggregator(self):
        page_type = detect_normal_page_type("X", X_TIMELINE_URL, _x_timeline_html())
        # 5 tweet articles + no /status/ path → timeline_feed
        self.assertEqual(page_type, "timeline_feed")
        self.assertIn(("X", page_type), NON_ANALYZABLE_AGGREGATOR_PAGE_TYPES)

    def test_x_timeline_returns_empty_through_scrape_normal(self):
        # Pre-gate, this would return ~5 stitched-together "comments". The
        # gate refuses upfront so the LLM never sees them.
        comments = scrape_normal(_x_timeline_html(), X_TIMELINE_URL, max_comments=50)
        self.assertEqual(comments, [])

    def test_x_status_thread_still_scraped(self):
        # Regression guard: gate must NOT swallow real detail pages.
        page_type = detect_normal_page_type("X", X_STATUS_URL, _x_status_html())
        self.assertEqual(page_type, "status_thread")
        self.assertNotIn(("X", page_type), NON_ANALYZABLE_AGGREGATOR_PAGE_TYPES)

        comments = scrape_normal(_x_status_html(), X_STATUS_URL, max_comments=50)
        # Don't pin exact count (the X parser has its own filtering); just
        # confirm we got past the gate.
        self.assertGreater(len(comments), 0)

    def test_youtube_home_returns_empty(self):
        page_type = detect_normal_page_type("YouTube", YOUTUBE_HOME_URL, _empty_aggregator_html())
        self.assertEqual(page_type, "youtube_other")

        comments = scrape_normal(_empty_aggregator_html(), YOUTUBE_HOME_URL, max_comments=50)
        self.assertEqual(comments, [])

    def test_reddit_subreddit_landing_returns_empty(self):
        page_type = detect_normal_page_type("Reddit", REDDIT_SUBREDDIT_URL, _empty_aggregator_html())
        self.assertEqual(page_type, "reddit_other")

        comments = scrape_normal(_empty_aggregator_html(), REDDIT_SUBREDDIT_URL, max_comments=50)
        self.assertEqual(comments, [])

    def test_linkedin_feed_returns_empty(self):
        page_type = detect_normal_page_type("LinkedIn", LINKEDIN_FEED_URL, _empty_aggregator_html())
        self.assertEqual(page_type, "linkedin_other")

        comments = scrape_normal(_empty_aggregator_html(), LINKEDIN_FEED_URL, max_comments=50)
        self.assertEqual(comments, [])

    def test_aggregator_set_only_contains_known_platforms(self):
        # Sanity: every entry has a recognised platform name. Catches typos
        # if the set is edited later (e.g. "Twitter" instead of "X").
        known_platforms = {
            "X",
            "YouTube",
            "TikTok",
            "Reddit",
            "Bilibili",
            "LinkedIn",
            "FacebookComments",
            "InstagramComments",
            "GoogleReviews",
        }
        for platform, _ in NON_ANALYZABLE_AGGREGATOR_PAGE_TYPES:
            self.assertIn(platform, known_platforms)


if __name__ == "__main__":
    unittest.main()
