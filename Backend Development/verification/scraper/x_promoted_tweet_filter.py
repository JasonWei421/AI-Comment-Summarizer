"""
Verify the X Promoted/Sponsored ad filter.

Real-world bug: even after the Discover-more boundary fix, a popup top
comment was an X Promoted tweet ("Avenor — the most powerful AI agent
you'll ever use, installed in one click...", 195 likes). The Discover-
more fix only handles the recommendation block APPENDED below the
conversation; X separately INTERLEAVES paid Promoted placements among
real replies, sharing the same article markup.

The fix detects Promoted / Sponsored ads via four structural signals
(socialContext slot text, dedicated testid hooks, ARIA labels on
icons, and short label spans). These tests pin both halves of the
contract:
  - Tweets carrying any of the structural ad markers must be dropped.
  - Tweets that merely mention "ad" / "promoted" inside body prose
    must NOT be dropped (word-boundary tokenization is the safety net).
"""

from __future__ import annotations

import unittest

from Scraper.normal.platforms.x_normal import (
    _is_x_promoted_tweet,
    scrape_x_comments,
)

from bs4 import BeautifulSoup


X_STATUS_URL = "https://x.com/Kumonoue_Yumemi/status/2052645715646849265"


def _real_reply_html() -> str:
    return """
    <article data-testid="tweet" role="article">
      <a href="/poyogou/status/2052700000000000003"><time datetime="2026-05-08T19:00:00.000Z">1h</time></a>
      <div data-testid="tweetText">A perfectly normal reply.</div>
      <div data-testid="User-Name"><span>Poyo</span><span>@poyogou</span></div>
      <button data-testid="like" aria-label="3 Likes">3</button>
    </article>
    """


def _promoted_via_social_context_html() -> str:
    # X's standard "above the tweet" label slot rendering "Promoted".
    return """
    <article data-testid="tweet" role="article">
      <div data-testid="socialContext"><span>Promoted</span></div>
      <a href="/Avenorus/status/2052800000000000099"><time datetime="2026-05-07T11:00:00.000Z">1d</time></a>
      <div data-testid="tweetText">Avenor — the most powerful AI agent you'll ever use, installed in one click.</div>
      <div data-testid="User-Name"><span>AvenorUs</span><span>@Avenorus</span></div>
      <button data-testid="like" aria-label="195 Likes">195</button>
    </article>
    """


def _promoted_via_testid_hook_html() -> str:
    # Variant build with a dedicated promoted-icon testid hook.
    return """
    <article data-testid="tweet" role="article">
      <span data-testid="promotedIndicator">$</span>
      <div data-testid="tweetText">Some advertiser tweet body.</div>
      <button data-testid="like" aria-label="42 Likes">42</button>
    </article>
    """


def _promoted_via_aria_label_html() -> str:
    # Accessibility hook on the promoted-icon SVG.
    return """
    <article data-testid="tweet" role="article">
      <svg aria-label="Promoted"></svg>
      <div data-testid="tweetText">An ad with only an ARIA label marker.</div>
      <button data-testid="like" aria-label="80 Likes">80</button>
    </article>
    """


def _social_context_pinned_not_promoted_html() -> str:
    # The same socialContext slot is reused for "Pinned" tweets and
    # "<user> reposted" labels. These must NOT trigger the filter.
    return """
    <article data-testid="tweet" role="article">
      <div data-testid="socialContext"><span>Pinned</span></div>
      <div data-testid="tweetText">A user's pinned post on their own profile.</div>
      <button data-testid="like" aria-label="10 Likes">10</button>
    </article>
    """


def _real_reply_with_ad_in_body_html() -> str:
    # A genuine reply whose body happens to contain the substring "ad".
    # Substring-matching would falsely flag this; word-boundary
    # tokenization is what saves us.
    return """
    <article data-testid="tweet" role="article">
      <div data-testid="tweetText">Ada gave me great advice about broadcasting on Twitter, finally promoted my new project.</div>
      <div data-testid="User-Name"><span>Real User</span><span>@real_user</span></div>
      <button data-testid="like" aria-label="2 Likes">2</button>
    </article>
    """


def _real_reply_with_long_aria_label_html() -> str:
    # A long descriptive aria-label that *contains* the word "sponsored"
    # but in a context unrelated to the tweet itself (e.g. block-account
    # menu copy). 32-char cap keeps this from being false-positive.
    return """
    <article data-testid="tweet" role="article">
      <button aria-label="Block account that posted this sponsored content menu item">More</button>
      <div data-testid="tweetText">Real reply, the aria-label is on a context menu.</div>
      <button data-testid="like" aria-label="5 Likes">5</button>
    </article>
    """


def _wrap_in_cell_inner_div(article_html: str) -> str:
    return f"""
    <html><body>
      <main role="main"><section role="region">
        <div data-testid="cellInnerDiv">{article_html}</div>
      </section></main>
    </body></html>
    """


class XPromotedTweetDetectionTests(unittest.TestCase):
    def _article(self, html: str):
        return BeautifulSoup(html, "html.parser").select_one("article[data-testid='tweet']")

    def test_real_reply_is_not_promoted(self):
        self.assertFalse(_is_x_promoted_tweet(self._article(_real_reply_html())))

    def test_socialcontext_promoted_label_is_detected(self):
        self.assertTrue(_is_x_promoted_tweet(self._article(_promoted_via_social_context_html())))

    def test_testid_hook_is_detected(self):
        self.assertTrue(_is_x_promoted_tweet(self._article(_promoted_via_testid_hook_html())))

    def test_aria_label_promoted_is_detected(self):
        self.assertTrue(_is_x_promoted_tweet(self._article(_promoted_via_aria_label_html())))

    def test_pinned_tweet_is_not_flagged_as_promoted(self):
        # Same socialContext slot is reused for "Pinned" / repost labels.
        # The fix tokenizes the slot text and matches only against
        # promoted/sponsored/ad words, leaving Pinned through.
        self.assertFalse(
            _is_x_promoted_tweet(self._article(_social_context_pinned_not_promoted_html()))
        )

    def test_body_text_mentioning_ad_is_not_flagged(self):
        # Word-boundary tokenization protects real replies whose body
        # contains substrings like "advice" / "broadcast" / "ada" /
        # "promoted" used in normal prose. Substring matching would have
        # falsely caught this comment.
        self.assertFalse(
            _is_x_promoted_tweet(self._article(_real_reply_with_ad_in_body_html()))
        )

    def test_long_aria_label_does_not_trigger_filter(self):
        # 32-char cap on aria-label scanning prevents long descriptive
        # menu labels from being tokenized into a false positive.
        self.assertFalse(
            _is_x_promoted_tweet(self._article(_real_reply_with_long_aria_label_html()))
        )


class XPromotedFilterEndToEndTests(unittest.TestCase):
    def test_scrape_drops_promoted_tweet_among_real_replies(self):
        # Three real replies + one Promoted ad in the middle. Pre-fix:
        # 4 returned, ad ranked #1 thanks to higher likes. Post-fix:
        # 3 returned, ad gone.
        html = f"""
        <html><body>
          <main role="main"><section role="region">
            <div data-testid="cellInnerDiv">
              <article data-testid="tweet" role="article">
                <a href="/Kumonoue_Yumemi/status/2052645715646849265"><time datetime="2026-05-08T17:04:00.000Z">2:04 AM</time></a>
                <div data-testid="tweetText">Original tweet.</div>
                <div data-testid="User-Name"><span>Kumonoue</span><span>@Kumonoue_Yumemi</span></div>
              </article>
            </div>
            <div data-testid="cellInnerDiv">
              <article data-testid="tweet" role="article">
                <a href="/poyogou/status/2052700000000000001"><time datetime="2026-05-08T18:00:00.000Z">3h</time></a>
                <div data-testid="tweetText">First real reply.</div>
                <div data-testid="User-Name"><span>Poyo</span><span>@poyogou</span></div>
                <button data-testid="like" aria-label="2 Likes">2</button>
              </article>
            </div>
            <div data-testid="cellInnerDiv">
              <article data-testid="tweet" role="article">
                <div data-testid="socialContext"><span>Promoted</span></div>
                <a href="/Avenorus/status/2052800000000000099"><time datetime="2026-05-07T11:00:00.000Z">1d</time></a>
                <div data-testid="tweetText">Avenor — the most powerful AI agent you'll ever use.</div>
                <div data-testid="User-Name"><span>AvenorUs</span><span>@Avenorus</span></div>
                <button data-testid="like" aria-label="195 Likes">195</button>
              </article>
            </div>
            <div data-testid="cellInnerDiv">
              <article data-testid="tweet" role="article">
                <a href="/zegram_gart/status/2052700000000000002"><time datetime="2026-05-08T18:30:00.000Z">2h</time></a>
                <div data-testid="tweetText">Second real reply.</div>
                <div data-testid="User-Name"><span>Zegram</span><span>@zegram_gart</span></div>
                <button data-testid="like" aria-label="3 Likes">3</button>
              </article>
            </div>
            <div data-testid="cellInnerDiv">
              <article data-testid="tweet" role="article">
                <a href="/oashis/status/2052700000000000003"><time datetime="2026-05-08T19:00:00.000Z">1h</time></a>
                <div data-testid="tweetText">Third real reply.</div>
                <div data-testid="User-Name"><span>Oashi</span><span>@oashis</span></div>
                <button data-testid="like" aria-label="1 Like">1</button>
              </article>
            </div>
          </section></main>
        </body></html>
        """

        comments = scrape_x_comments(html, page_url=X_STATUS_URL, max_comments=50)
        self.assertEqual(len(comments), 3)

        for c in comments:
            self.assertNotIn("Avenor", c.text)
            self.assertNotIn("AI agent", c.text)
            # All real replies in this fixture have ≤ 3 likes, so the
            # 195-like ad would have been the top result without the
            # filter. Asserting the cap pins the regression test.
            self.assertLessEqual(c.likes, 3)


if __name__ == "__main__":
    unittest.main()
