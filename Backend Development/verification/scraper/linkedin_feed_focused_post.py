"""
Verify LinkedIn feed-view scraping.

The /feed/ page renders many post cards in one document, but the user
typically expands comments on only one of them. Pre-fix behaviour either
returned nothing (because the parser only knew embed-view selectors) or
returned a stitched-together result mixing comments across unrelated cards.
Post-fix:

  1. `detect_normal_page_type` returns `linkedin_feed_focused_post` for
     /feed/ pages whose DOM includes any expanded comment markers.
  2. `scrape_linkedin_comments` narrows extraction to the single post with
     the most expanded comments — siblings without expanded threads are
     ignored even if their cards include unrelated text.
  3. Deep mode refuses non-post URLs (/feed/, /in/, ...) at the entry of
     `scrape_deep` so users have to "Copy link to post" before deep runs.
  4. Real /posts/ URLs still parse normally (regression guard).
"""

from __future__ import annotations

import unittest

from Scraper.deep.scraper_deep import _is_linkedin_post_detail_url
from Scraper.normal.detection.page_types import detect_normal_page_type
from Scraper.normal.platforms.linkedin_normal import (
    _find_linkedin_focused_post_in_feed,
    scrape_linkedin_comments,
)
from Scraper.normal.scraper_normal import scrape_normal

from bs4 import BeautifulSoup


LINKEDIN_FEED_URL = "https://www.linkedin.com/feed/"
LINKEDIN_POST_DETAIL_URL = (
    "https://www.linkedin.com/feed/update/urn:li:activity:7000000000000000000/"
)


def _linkedin_feed_with_one_expanded_post_html() -> str:
    """Feed page DOM: 3 post cards, only the middle one has expanded
    comments. The first card carries an unrelated body text long enough
    that a naive parser could mistake it for a comment; the third has no
    expanded thread. Pre-fix the parser would either miss the middle card
    entirely (wrong selectors) or pull the first card's body as if it
    were a reply.
    """
    return """
    <html><body>
      <main>
        <div class="feed-shared-update-v2" data-urn="urn:li:activity:1111">
          <div class="update-components-actor">
            <span class="update-components-actor__name">Australian Institute of Management</span>
          </div>
          <div class="update-components-text">
            <span class="attributed-text-segment-list__content">
              50% off — Experience Australia's first comprehensive business education with the Mini MBA.
            </span>
          </div>
        </div>

        <div class="feed-shared-update-v2" data-urn="urn:li:activity:2222">
          <div class="update-components-actor">
            <span class="update-components-actor__name">Owen Obozokhae</span>
          </div>
          <div class="update-components-text">
            <span class="attributed-text-segment-list__content">
              A candidate missed out on the job after 3 interviews. Final stage...
            </span>
          </div>

          <div class="comments-comments-list">
            <article class="comments-comment-entity">
              <div class="comments-comment-meta">
                <span class="comments-post-meta__name-text">Owen Obozokhae</span>
                <time class="comments-comment-meta__data">2h</time>
              </div>
              <div class="comments-comment-item__main-content">
                <span class="attributed-text-segment-list__content">
                  Happy Weekend Everyone!
                </span>
              </div>
              <div class="comments-comment-social-bar">
                <span class="comments-comment-social-bar__reactions-count-value">3</span>
              </div>
            </article>

            <article class="comments-comment-entity">
              <div class="comments-comment-meta">
                <span class="comments-post-meta__name-text">Japatech Global</span>
                <time class="comments-comment-meta__data">2h</time>
              </div>
              <div class="comments-comment-item__main-content">
                <span class="attributed-text-segment-list__content">
                  Happy Weekend Sir, hope the candidate finds something soon.
                </span>
              </div>
              <div class="comments-comment-social-bar">
                <span class="comments-comment-social-bar__reactions-count-value">1</span>
              </div>
            </article>
          </div>
        </div>

        <div class="feed-shared-update-v2" data-urn="urn:li:activity:3333">
          <div class="update-components-actor">
            <span class="update-components-actor__name">SafeWork NSW</span>
          </div>
          <div class="update-components-text">
            <span class="attributed-text-segment-list__content">
              Workplace safety reminder.
            </span>
          </div>
        </div>
      </main>
    </body></html>
    """


def _linkedin_feed_with_no_expanded_posts_html() -> str:
    return """
    <html><body>
      <main>
        <div class="feed-shared-update-v2" data-urn="urn:li:activity:1111">
          <div class="update-components-text">
            <span class="attributed-text-segment-list__content">No expanded comments here.</span>
          </div>
        </div>
        <div class="feed-shared-update-v2" data-urn="urn:li:activity:2222">
          <div class="update-components-text">
            <span class="attributed-text-segment-list__content">Or here either.</span>
          </div>
        </div>
      </main>
    </body></html>
    """


class LinkedInFeedFocusedPostTests(unittest.TestCase):
    def test_page_type_is_feed_focused_post_when_one_card_has_comments(self):
        self.assertEqual(
            detect_normal_page_type(
                "LinkedIn",
                LINKEDIN_FEED_URL,
                _linkedin_feed_with_one_expanded_post_html(),
            ),
            "linkedin_feed_focused_post",
        )

    def test_page_type_falls_through_to_linkedin_other_without_expanded_comments(self):
        self.assertEqual(
            detect_normal_page_type(
                "LinkedIn",
                LINKEDIN_FEED_URL,
                _linkedin_feed_with_no_expanded_posts_html(),
            ),
            "linkedin_other",
        )

    def test_focused_post_helper_picks_card_with_most_comments(self):
        soup = BeautifulSoup(_linkedin_feed_with_one_expanded_post_html(), "html.parser")
        focused = _find_linkedin_focused_post_in_feed(soup)
        self.assertIsNotNone(focused)
        self.assertEqual(focused.get("data-urn"), "urn:li:activity:2222")

    def test_focused_post_helper_returns_none_when_no_card_has_comments(self):
        soup = BeautifulSoup(_linkedin_feed_with_no_expanded_posts_html(), "html.parser")
        self.assertIsNone(_find_linkedin_focused_post_in_feed(soup))

    def test_scrape_linkedin_comments_extracts_only_focused_post_replies(self):
        comments = scrape_linkedin_comments(
            _linkedin_feed_with_one_expanded_post_html(),
            page_url=LINKEDIN_FEED_URL,
            max_comments=20,
        )
        # Both replies under Owen's post should be extracted.
        self.assertEqual(len(comments), 2)
        texts = [c.text for c in comments]
        self.assertTrue(any("Happy Weekend Everyone" in t for t in texts))
        self.assertTrue(any("Happy Weekend Sir" in t for t in texts))
        # Sibling card text must NOT leak into results.
        for t in texts:
            self.assertNotIn("Mini MBA", t)
            self.assertNotIn("Workplace safety", t)
            self.assertNotIn("3 interviews", t)

    def test_scrape_normal_returns_empty_for_feed_without_expanded_comments(self):
        # page_type=linkedin_other → still in NON_ANALYZABLE_AGGREGATOR_PAGE_TYPES
        # → scrape_normal returns [] without delegating to the LinkedIn parser.
        result = scrape_normal(
            _linkedin_feed_with_no_expanded_posts_html(),
            LINKEDIN_FEED_URL,
            max_comments=20,
        )
        self.assertEqual(result, [])

    def test_scrape_normal_returns_focused_post_replies(self):
        result = scrape_normal(
            _linkedin_feed_with_one_expanded_post_html(),
            LINKEDIN_FEED_URL,
            max_comments=20,
        )
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["metadata"]["platform"], "LinkedIn")
        self.assertEqual(result[0]["metadata"]["page_type"], "linkedin_feed_focused_post")


class LinkedInDeepUrlGuardTests(unittest.TestCase):
    def test_feed_url_is_not_post_detail(self):
        self.assertFalse(_is_linkedin_post_detail_url("https://www.linkedin.com/feed/"))

    def test_profile_url_is_not_post_detail(self):
        self.assertFalse(_is_linkedin_post_detail_url("https://www.linkedin.com/in/someone/"))

    def test_jobs_url_is_not_post_detail(self):
        self.assertFalse(_is_linkedin_post_detail_url("https://www.linkedin.com/jobs/"))

    def test_posts_url_is_post_detail(self):
        self.assertTrue(
            _is_linkedin_post_detail_url(
                "https://www.linkedin.com/posts/microsoft-build-7329991434395160578-4Bp/"
            )
        )

    def test_feed_update_url_is_post_detail(self):
        self.assertTrue(_is_linkedin_post_detail_url(LINKEDIN_POST_DETAIL_URL))

    def test_pulse_article_url_is_post_detail(self):
        self.assertTrue(
            _is_linkedin_post_detail_url("https://www.linkedin.com/pulse/some-article-slug/")
        )

    def test_empty_or_invalid_url_is_not_post_detail(self):
        self.assertFalse(_is_linkedin_post_detail_url(None))
        self.assertFalse(_is_linkedin_post_detail_url(""))


if __name__ == "__main__":
    unittest.main()
