"""
Verify the X status-page conversation/recommendations boundary.

Real-world bug: a deep run on `x.com/<user>/status/<id>` returned 22
"comments" of which 9 came from Apify and 13 from raw_html. The two
top-ranked replies in the popup were:

  - "Drop rate multipliers are nice..."   @2UDKf9Qd2h8JVD0  21065 likes
  - "Karo BASIC | Flat Design Laboratory…" @OtoroesakiWorks  1590 likes

The actual on-page replies all had 1–3 likes. The 21k / 1.5k entries came
from the "Discover more" recommendation stream X appends below the
conversation — completely unrelated viral tweets sharing only the
`article[data-testid='tweet']` selector with real replies. With raw
`likes` driving the impact score, those decoy tweets crowded out every
real reply.

Fix: walk `[data-testid='cellInnerDiv']` cells in document order and stop
at the first cell whose short banner text matches a Discover-more
pattern. Articles after that point are recommendations, not replies.
"""

from __future__ import annotations

import unittest

from Scraper.normal.platforms.x_normal import scrape_x_comments


X_STATUS_URL = "https://x.com/Kumonoue_Yumemi/status/2052645715646849265"


def _x_status_with_discover_more_html() -> str:
    """Three real replies, then a 'Discover more' divider, then two viral
    unrelated tweets. Pre-fix the parser returned all five; post-fix it
    must return only the three replies."""
    return f"""
    <html><body>
      <main role="main">
        <section role="region">

          <!-- Main tweet (skipped via main_status_id check) -->
          <div data-testid="cellInnerDiv">
            <article data-testid="tweet" role="article">
              <a href="/Kumonoue_Yumemi/status/2052645715646849265"><time datetime="2026-05-08T17:04:00.000Z">2:04 AM</time></a>
              <div data-testid="tweetText">Original tweet body.</div>
              <div data-testid="User-Name"><span>Kumonoue Yumemi</span><span>@Kumonoue_Yumemi</span></div>
            </article>
          </div>

          <!-- Real replies -->
          <div data-testid="cellInnerDiv">
            <article data-testid="tweet" role="article">
              <a href="/kosihikari_dog/status/2052700000000000001"><time datetime="2026-05-08T18:00:00.000Z">3h</time></a>
              <div data-testid="tweetText">Bad Yumemi-chan, who gets Senpai drunk...?</div>
              <div data-testid="User-Name"><span>Koshihikari</span><span>@kosihikari_dog</span></div>
              <button data-testid="like" aria-label="1 Like">1</button>
            </article>
          </div>
          <div data-testid="cellInnerDiv">
            <article data-testid="tweet" role="article">
              <a href="/zegram_gart/status/2052700000000000002"><time datetime="2026-05-08T18:30:00.000Z">2h</time></a>
              <div data-testid="tweetText">Real reply two with a useful opinion.</div>
              <div data-testid="User-Name"><span>Zegram</span><span>@zegram_gart</span></div>
              <button data-testid="like" aria-label="2 Likes">2</button>
            </article>
          </div>
          <div data-testid="cellInnerDiv">
            <article data-testid="tweet" role="article">
              <a href="/poyogou/status/2052700000000000003"><time datetime="2026-05-08T19:00:00.000Z">1h</time></a>
              <div data-testid="tweetText">Real reply three.</div>
              <div data-testid="User-Name"><span>Poyo</span><span>@poyogou</span></div>
              <button data-testid="like" aria-label="3 Likes">3</button>
            </article>
          </div>

          <!-- Boundary divider -->
          <div data-testid="cellInnerDiv">
            <h2><span>Discover more</span></h2>
          </div>

          <!-- These must NOT be returned: unrelated viral tweets X recommends -->
          <div data-testid="cellInnerDiv">
            <article data-testid="tweet" role="article">
              <a href="/2UDKf9Qd2h8JVD0/status/2052800000000000001"><time datetime="2026-05-07T10:00:00.000Z">1d</time></a>
              <div data-testid="tweetText">Drop rate multipliers are nice, but this lineup is bad news, devs.</div>
              <div data-testid="User-Name"><span>4410</span><span>@2UDKf9Qd2h8JVD0</span></div>
              <button data-testid="like" aria-label="21065 Likes">21065</button>
            </article>
          </div>
          <div data-testid="cellInnerDiv">
            <article data-testid="tweet" role="article">
              <a href="/OtoroesakiWorks/status/2052800000000000002"><time datetime="2026-05-07T11:00:00.000Z">1d</time></a>
              <div data-testid="tweetText">Karo BASIC font release thread, completely unrelated promotion.</div>
              <div data-testid="User-Name"><span>OtoroesakiWorks</span><span>@OtoroesakiWorks</span></div>
              <button data-testid="like" aria-label="1590 Likes">1590</button>
            </article>
          </div>
        </section>
      </main>
    </body></html>
    """


def _x_status_no_discover_more_html() -> str:
    """A status thread without any Discover-more section. The boundary
    detector must not fire and all replies must come through."""
    return """
    <html><body>
      <main>
        <div data-testid="cellInnerDiv">
          <article data-testid="tweet" role="article">
            <a href="/kosihikari_dog/status/2052700000000000001"><time datetime="2026-05-08T18:00:00.000Z">3h</time></a>
            <div data-testid="tweetText">Reply one.</div>
            <div data-testid="User-Name"><span>Koshihikari</span><span>@kosihikari_dog</span></div>
            <button data-testid="like" aria-label="5 Likes">5</button>
          </article>
        </div>
        <div data-testid="cellInnerDiv">
          <article data-testid="tweet" role="article">
            <a href="/poyogou/status/2052700000000000002"><time datetime="2026-05-08T19:00:00.000Z">1h</time></a>
            <div data-testid="tweetText">Reply two.</div>
            <div data-testid="User-Name"><span>Poyo</span><span>@poyogou</span></div>
            <button data-testid="like" aria-label="6 Likes">6</button>
          </article>
        </div>
      </main>
    </body></html>
    """


def _x_status_legacy_no_cellinnerdiv_html() -> str:
    """Older capture or third-party mirror without cellInnerDiv wrappers.
    The fallback path must collect articles directly so we don't regress
    on these snapshots."""
    return """
    <html><body>
      <main>
        <article data-testid="tweet" role="article">
          <a href="/kosihikari_dog/status/2052700000000000001"><time datetime="2026-05-08T18:00:00.000Z">3h</time></a>
          <div data-testid="tweetText">Legacy reply.</div>
          <div data-testid="User-Name"><span>Koshihikari</span><span>@kosihikari_dog</span></div>
          <button data-testid="like" aria-label="4 Likes">4</button>
        </article>
      </main>
    </body></html>
    """


class XDiscoverMoreBoundaryTests(unittest.TestCase):
    def test_drops_recommendations_after_discover_more(self):
        comments = scrape_x_comments(
            _x_status_with_discover_more_html(),
            page_url=X_STATUS_URL,
            max_comments=50,
        )
        # 3 real replies, NOT 5 (the two viral unrelated tweets must be
        # dropped because they came after the "Discover more" divider).
        self.assertEqual(len(comments), 3)

        # The 21k-like and 1.5k-like decoys must NOT appear in results.
        for c in comments:
            self.assertNotIn("Drop rate multipliers", c.text)
            self.assertNotIn("Karo BASIC", c.text)
            # And the like counts of the kept comments are all small —
            # no real reply on this fixture has more than 3 likes.
            self.assertLessEqual(c.likes, 3)

    def test_no_boundary_keeps_all_replies(self):
        comments = scrape_x_comments(
            _x_status_no_discover_more_html(),
            page_url=X_STATUS_URL,
            max_comments=50,
        )
        self.assertEqual(len(comments), 2)

    def test_legacy_capture_without_cellinnerdiv_still_extracts(self):
        # Fallback path: when cellInnerDiv isn't present, the article
        # selector walk fires and we keep the previous behaviour.
        comments = scrape_x_comments(
            _x_status_legacy_no_cellinnerdiv_html(),
            page_url=X_STATUS_URL,
            max_comments=50,
        )
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0].text, "Legacy reply.")


if __name__ == "__main__":
    unittest.main()
