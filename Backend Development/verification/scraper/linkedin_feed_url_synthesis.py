"""
Verify URL synthesis for LinkedIn /feed/ deep mode.

Pre-fix, deep analysis on `linkedin.com/feed/` was refused with
"Use 'Copy link to post' first" because Apify needs a per-post URL.
Post-fix, `synthesize_linkedin_post_url_from_html` extracts the URN
of whichever post the user has engaged with (focused post heuristic)
and constructs the canonical `/feed/update/<urn>/` URL — Apify-ready,
no manual copy step required.

The two extraction paths matter independently:
  - Path A: container has `data-urn` / `data-id` directly (older builds
    and some obfuscated builds still expose it).
  - Path B: container has neither, but child comments carry the parent
    URN inside their `componentkey="replaceableComment_urn:li:comment:
    (<parent>,<reply>)"` value (current heavily-obfuscated build).

Both paths must hit the same synthesised URL so the downstream Apify
dispatch behaves identically.
"""

from __future__ import annotations

import unittest

from Scraper.normal.platforms.linkedin_normal import (
    synthesize_linkedin_post_url_from_html,
)


def _feed_with_data_urn_html() -> str:
    # Two post cards. The second one has expanded comments → focused.
    # Container exposes `data-urn` directly (Path A).
    return """
    <html><body>
      <main>
        <div class="feed-shared-update-v2" data-urn="urn:li:activity:1111">
          <p>First post — no expanded comments.</p>
        </div>
        <div class="feed-shared-update-v2" data-urn="urn:li:ugcPost:7454750959353704450">
          <p>Second post — focused.</p>
          <div class="comments-comments-list">
            <article class="comments-comment-entity">
              <span>Reply 1</span>
            </article>
            <article class="comments-comment-entity">
              <span>Reply 2</span>
            </article>
          </div>
        </div>
      </main>
    </body></html>
    """


def _feed_with_componentkey_only_html() -> str:
    # Obfuscated build: post containers only have hashed classes and the
    # data-urn attribute has been removed. The parent post URN survives
    # in the comment componentkey value (Path B).
    return """
    <html><body>
      <main>
        <div class="_3198bc31 hashed1">
          <p>First post.</p>
        </div>
        <div class="_3198bc31 hashed2">
          <p>Second post — focused.</p>
          <div class="b9f1c9a1">
            <div class="_4dfc23fc"
                 componentkey="replaceableComment_urn:li:comment:(urn:li:ugcPost:8888888888888888888,1234)">
              <span>First reply.</span>
            </div>
            <div class="_4dfc23fc"
                 componentkey="replaceableComment_urn:li:comment:(urn:li:ugcPost:8888888888888888888,5678)">
              <span>Second reply.</span>
            </div>
          </div>
        </div>
      </main>
    </body></html>
    """


def _feed_with_no_focused_post_html() -> str:
    # Two post cards, neither with comments expanded. Synthesis must
    # return None so the deep guard's refusal path fires unchanged.
    return """
    <html><body>
      <main>
        <div class="feed-shared-update-v2" data-urn="urn:li:activity:1111"><p>One.</p></div>
        <div class="feed-shared-update-v2" data-urn="urn:li:activity:2222"><p>Two.</p></div>
      </main>
    </body></html>
    """


class LinkedInFeedUrlSynthesisTests(unittest.TestCase):
    def test_synthesis_uses_container_data_urn_when_available(self):
        url = synthesize_linkedin_post_url_from_html(_feed_with_data_urn_html())
        self.assertEqual(
            url,
            "https://www.linkedin.com/feed/update/urn:li:ugcPost:7454750959353704450/",
        )

    def test_synthesis_falls_back_to_comment_componentkey_urn(self):
        url = synthesize_linkedin_post_url_from_html(_feed_with_componentkey_only_html())
        self.assertEqual(
            url,
            "https://www.linkedin.com/feed/update/urn:li:ugcPost:8888888888888888888/",
        )

    def test_synthesis_returns_none_when_no_post_is_focused(self):
        self.assertIsNone(
            synthesize_linkedin_post_url_from_html(_feed_with_no_focused_post_html())
        )

    def test_synthesis_returns_none_for_empty_or_invalid_html(self):
        self.assertIsNone(synthesize_linkedin_post_url_from_html(""))
        self.assertIsNone(synthesize_linkedin_post_url_from_html(None))
        self.assertIsNone(
            synthesize_linkedin_post_url_from_html("<html><body></body></html>")
        )

    def test_synthesised_url_passes_post_detail_guard(self):
        # The whole point of synthesis: the resulting URL must be one the
        # deep-mode URL guard accepts, otherwise we'd just rewrite into
        # another refusal. Imported lazily to keep the test focused on
        # the synthesis output rather than guard internals.
        from Scraper.deep.scraper_deep import _is_linkedin_post_detail_url

        synthesised = synthesize_linkedin_post_url_from_html(_feed_with_data_urn_html())
        self.assertTrue(_is_linkedin_post_detail_url(synthesised))


if __name__ == "__main__":
    unittest.main()
