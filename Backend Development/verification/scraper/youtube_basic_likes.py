from __future__ import annotations

import unittest

from Scraper.normal.platforms.youtube_normal import parse_youtube_dom


YOUTUBE_DOM_HTML = """
<html>
  <body>
    <ytd-comment-thread-renderer>
      <ytd-comment-view-model>
        <div id="body">
          <a id="author-text"><span>Jay Fan</span></a>
          <span id="published-time-text"><a>2 days ago</a></span>
          <yt-attributed-string id="content-text">This is the main comment body.</yt-attributed-string>
          <div id="toolbar">
            <span id="vote-count-middle">12</span>
          </div>
        </div>
      </ytd-comment-view-model>
      <div id="replies">
        <ytd-comment-renderer>
          <div id="body">
            <yt-attributed-string id="content-text">Thanks!</yt-attributed-string>
            <div id="toolbar">
              <span id="vote-count-middle">345</span>
            </div>
          </div>
        </ytd-comment-renderer>
      </div>
    </ytd-comment-thread-renderer>
  </body>
</html>
"""


YOUTUBE_BUTTON_LIKE_HTML = """
<html>
  <body>
    <ytd-comment-thread-renderer>
      <div id="body">
        <a id="author-text"><span>Music Lover</span></a>
        <span id="published-time-text"><a>3 hours ago</a></span>
        <yt-attributed-string id="content-text">Still listening in 2026.</yt-attributed-string>
        <button aria-label="1.1K likes"></button>
      </div>
    </ytd-comment-thread-renderer>
  </body>
</html>
"""


class YouTubeBasicLikesChecks(unittest.TestCase):
    def test_dom_fallback_uses_main_comment_like_count_instead_of_reply_like_count(self):
        comments = parse_youtube_dom(YOUTUBE_DOM_HTML, max_comments=10)

        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["author"], "Jay Fan")
        self.assertEqual(comments[0]["likes"], 12)

    def test_dom_fallback_supports_button_aria_like_labels(self):
        comments = parse_youtube_dom(YOUTUBE_BUTTON_LIKE_HTML, max_comments=10)

        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["likes"], 1100)


if __name__ == "__main__":
    unittest.main()
