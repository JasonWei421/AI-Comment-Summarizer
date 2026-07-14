"""
Verify LinkedIn parsing on the current obfuscated feed DOM (~late 2025+).

Why this fixture matters: previously `linkedin_normal.py` only knew the
embed-view (`section.comment` / `.comment__body`) and the older feed
selectors (`.comments-comment-entity` / `.comments-comment-item`). The
current logged-in /feed/ render uses entirely hashed class names
(`_4dfc23fc`, `a1ed55af`, ...) and exposes stable identity only through
the React renderer's `componentkey` attribute and a few `data-testid`
markers. Real-world logs showed `root_count=0` on a 4.5 MB captured
DOM, so basic mode bailed out as if no comments were present.

The HTML below is a trimmed but otherwise verbatim snippet of one comment
node from a live captured DOM. Tests pin both happy-path extraction
(root, body, author, time, likes) and the feed-aware page-type detection.
"""

from __future__ import annotations

import unittest

from bs4 import BeautifulSoup

from Scraper.normal.detection.page_types import detect_normal_page_type
from Scraper.normal.platforms.linkedin_normal import (
    _build_linkedin_comment,
    _collect_linkedin_comment_roots,
    _score_linkedin_comment_root,
    scrape_linkedin_comments,
)


LINKEDIN_FEED_URL = "https://www.linkedin.com/feed/"


def _obfuscated_comment_html() -> str:
    # Trimmed copy of one real comment node. Keeps the stable identifiers
    # (componentkey, data-testid, /in/ href) and drops aria-only chrome
    # that doesn't affect extraction.
    return """
    <html><body>
      <div class="a1ed55af" data-display-contents="true">
        <div class="_4dfc23fc"
             componentkey="replaceableComment_urn:li:comment:(urn:li:ugcPost:7454750959353704450,7454754708470038528)">

          <a href="https://www.linkedin.com/in/michaelplis/"
             componentkey="603fb1f1-8893-42d4-b1d1-90f5c5f4cf03">
            <figure>
              <svg aria-label="View Michael Plis' profile"></svg>
              <img alt="View Michael Plis' profile" src="profile.jpg">
            </figure>
          </a>

          <div class="b9f1c9a1">
            <a href="https://www.linkedin.com/in/michaelplis/"
               componentkey="95e0a6d4-3f51-413d-b20d-b136658b347e">
              <p class="_384a5d29">
                <span class="e94a47cd">Michael Plis Executive Top Voice Profile 3rd+</span>
                <span aria-hidden="true">Michael Plis  • 3rd+</span>
              </p>
              <p class="_384a5d29">
                Follow me for AI, IT, Cybersec | Linkedin Top Voice | Founder at Cyberkite
              </p>
            </a>

            <div class="abd8c9b3">
              <p class="_384a5d29">1w</p>
            </div>
          </div>

          <p class="_384a5d29 a84ddc44"
             componentkey="comment-commentary_0bc90922-0065-4eb0-9448-fdad34299423">
            <span class="bb668d17" tabindex="-1" data-testid="expandable-text-box">
              We can see the IT sector as the first one to be affected by mass layoffs and however IT companies such as Meta, Atlassian and others are framing it, the fact is the more AI is getting capable the more jobs will be let go.
              <button type="button" aria-hidden="true" data-testid="expandable-text-button">
                <span><span><span class="_00e11fba">…</span><span> more</span></span></span>
              </button>
            </span>
          </p>

          <div class="_4b5a8a95">
            <div role="button" componentkey="916e650b-5686-477b-9f42-dbf4616694ad">
              <svg aria-label="Reaction button state: no reaction"></svg>
              <div class="_8bff2c26">
                <p class="_384a5d29">
                  <span class="e94a47cd">2 reactions</span>
                  <span aria-hidden="true">2</span>
                </p>
              </div>
            </div>

            <div class="_40e84bea">
              <button type="button" aria-label="Reply">
                <svg aria-label=""></svg>
              </button>
              <div class="_8bff2c26">
                <p class="_384a5d29">
                  <span class="e94a47cd">4</span>
                  <span aria-hidden="true">4</span>
                </p>
              </div>
            </div>
          </div>
        </div>
      </div>
    </body></html>
    """


class LinkedInObfuscatedFeedTests(unittest.TestCase):
    def test_componentkey_root_clears_acceptance_score_on_its_own(self):
        soup = BeautifulSoup(_obfuscated_comment_html(), "html.parser")
        root = soup.select_one("[componentkey^='replaceableComment_']")
        self.assertIsNotNone(root)
        # >= 2.0 is the threshold inside _promote_to_linkedin_comment_root;
        # the componentkey-only signal must be enough to pass without help
        # from class-name heuristics (which are all hashed here).
        self.assertGreaterEqual(_score_linkedin_comment_root(root), 2.0)

    def test_collect_roots_finds_obfuscated_comment(self):
        soup = BeautifulSoup(_obfuscated_comment_html(), "html.parser")
        roots = _collect_linkedin_comment_roots(soup)
        self.assertEqual(len(roots), 1)
        self.assertTrue(
            roots[0][0]
            .get("componentkey", "")
            .startswith("replaceableComment_")
        )

    def test_build_linkedin_comment_extracts_full_payload(self):
        soup = BeautifulSoup(_obfuscated_comment_html(), "html.parser")
        roots = _collect_linkedin_comment_roots(soup)
        self.assertEqual(len(roots), 1)
        root, selector = roots[0]
        comment, reason = _build_linkedin_comment(
            root, selector=selector, page_url=LINKEDIN_FEED_URL
        )
        self.assertEqual(reason, "accepted")
        self.assertIsNotNone(comment)

        # Body — should be the actual reply text, not the "Follow me for AI"
        # bio text from the author block, and the "...more" toggle button
        # must be stripped out.
        self.assertIn("mass layoffs", comment.text)
        self.assertNotIn("more", comment.text.split()[-3:])  # tail check
        self.assertNotIn("Follow me for", comment.text)

        # Author — sr-only descriptor is full of badge noise; we should
        # land on the visible "Michael Plis" via aria-hidden preference
        # plus _clean_linkedin_author tail-stripping.
        self.assertEqual(comment.user["display_name"], "Michael Plis")

        # Timestamp — bare "1w" inside a hashed-class <p>. The descendant
        # scan fallback picks it up. comment.timestamp gets normalized to
        # ISO so the raw form lives on metadata.raw_timestamp; this test
        # pins both the raw extraction and that normalization ran.
        self.assertEqual(comment.metadata["raw_timestamp"], "1w")
        self.assertIsNotNone(comment.timestamp)

        # Likes — sr-only "2 reactions" picked up by the descendant text
        # fallback. The "4" reply count must NOT be mistaken for likes.
        self.assertEqual(comment.likes, 2)

    def test_scrape_linkedin_comments_end_to_end_on_obfuscated_dom(self):
        comments = scrape_linkedin_comments(
            _obfuscated_comment_html(),
            page_url=LINKEDIN_FEED_URL,
            max_comments=10,
        )
        self.assertEqual(len(comments), 1)
        self.assertIn("mass layoffs", comments[0].text)
        self.assertEqual(comments[0].user["display_name"], "Michael Plis")
        self.assertEqual(comments[0].likes, 2)

    def test_page_type_detects_obfuscated_feed_comments(self):
        # Pre-fix, page_types only looked for `.comments-comment-entity`
        # and friends, so this real-world DOM was classed as
        # `linkedin_other` and got swallowed by the aggregator gate.
        page_type = detect_normal_page_type(
            "LinkedIn", LINKEDIN_FEED_URL, _obfuscated_comment_html()
        )
        self.assertEqual(page_type, "linkedin_feed_focused_post")


if __name__ == "__main__":
    unittest.main()
