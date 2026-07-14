"""Regression tests for the LinkedIn normal-mode parser: detects post
URLs as the right ``page_type``, extracts comment author/body/timestamp
from representative obfuscated-class LinkedIn DOM fixtures.
"""

from __future__ import annotations

import unittest

from Scraper.normal.detection.page_types import detect_normal_page_type
from Scraper.normal.platforms.linkedin_normal import scrape_linkedin_comments
from Scraper.normal.scraper_normal import scrape_normal


LINKEDIN_URL = "https://www.linkedin.com/posts/example_ugcPost-123-abc/"


def _linkedin_comment_html() -> str:
    return """
    <html>
      <body>
        <nav>
          <li class="ac11d71a fd5063f9 f7e3f169">My Network</li>
          <li class="ac11d71a fd5063f9 f7e3f169">2 Messaging</li>
        </nav>
        <article class="relative px-2 pb-0">
          <section class="comment comment-with-action flex grow-1 items-stretch">
            <div class="w-full min-w-0">
              <div class="comment__header flex flex-col">
                <a class="text-sm link-styled no-underline">Ada Lovelace</a>
                <p class="!text-xs text-color-text-low-emphasis leading-[1.33333]">Analytical engineer</p>
                <span class="text-xs text-color-text-low-emphasis comment__duration-since">11mo</span>
              </div>
              <div class="comment__body ml-0.5 mb-1">
                <div class="attributed-text-segment-list__container relative mt-1">
                  <p class="attributed-text-segment-list__content text-color-text !text-sm">
                    Excited to see what Microsoft Build brings this year, especially with AI and cloud updates.
                  </p>
                </div>
              </div>
              <div class="comment__actions flex flex-row">
                <a class="comment__action inline-block font-sans">Like</a>
                <a class="comment__action inline-block font-sans">Reply</a>
                <a class="comment__reactions-count font-sans text-xs">7 Reactions</a>
              </div>
            </div>
          </section>
        </article>
      </body>
    </html>
    """


def _linkedin_obfuscated_bundle_html() -> str:
    return """
    <html>
      <body>
        <main>
          <div class="feed-shell">
            <div class="a1 b2 c3">
              Esther Kristensen Verified Profile 3rd+ Esther Kristensen • 3rd+ Affaldskonsulent 11mo Follow
              Microsoft faces a choice: lead as a responsible tech company, or be remembered for the wrong reasons.
              Like Reply 3 Reactions
            </div>
            <div class="a1 b2 c3">
              Dr. Ahmad Alserafi 3rd+ Dr. Ahmad Alserafi • 3rd+ Owner at Al-Serafy Pharmacies 1yr Follow
              Stop supporting Gaza genocide.
              Like Reply
            </div>
            <div class="a1 b2 c3">
              Mohammad Shabaz Moosa Verified Profile 3rd+ Mohammad Shabaz Moosa • 3rd+ Engineering 1yr Follow
              Excited to see what Microsoft Build brings for AI and cloud builders.
              Like Reply 12 Reactions
            </div>
          </div>
        </main>
      </body>
    </html>
    """


class LinkedInNormalParserTests(unittest.TestCase):
    def test_detects_linkedin_post_comment_page_type(self):
        self.assertEqual(
            detect_normal_page_type("LinkedIn", LINKEDIN_URL, _linkedin_comment_html()),
            "linkedin_post_comments",
        )

    def test_extracts_linkedin_comment_without_profile_action_bundle(self):
        comments = scrape_linkedin_comments(_linkedin_comment_html(), page_url=LINKEDIN_URL, max_comments=10)

        self.assertEqual(len(comments), 1)
        self.assertEqual(
            comments[0].text,
            "Excited to see what Microsoft Build brings this year, especially with AI and cloud updates.",
        )
        self.assertEqual(comments[0].user["display_name"], "Ada Lovelace")
        self.assertEqual(comments[0].likes, 7)
        self.assertEqual(comments[0].metadata["platform"], "LinkedIn")
        self.assertEqual(comments[0].metadata["source"], "dom")

    def test_normal_dispatch_uses_linkedin_platform_parser(self):
        comments = scrape_normal(_linkedin_comment_html(), LINKEDIN_URL, max_comments=10)

        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["metadata"]["platform"], "LinkedIn")
        self.assertEqual(comments[0]["metadata"]["page_type"], "linkedin_post_comments")
        self.assertIn("Microsoft Build", comments[0]["text"])

    def test_extracts_obfuscated_profile_action_bundles(self):
        comments = scrape_linkedin_comments(_linkedin_obfuscated_bundle_html(), page_url=LINKEDIN_URL, max_comments=10)

        self.assertEqual(len(comments), 3)
        self.assertEqual(
            comments[0].text,
            "Microsoft faces a choice: lead as a responsible tech company, or be remembered for the wrong reasons.",
        )
        self.assertEqual(comments[0].user["display_name"], "Esther Kristensen")
        self.assertEqual(comments[0].likes, 3)
        self.assertEqual(comments[0].metadata["source"], "smart_bundle")
        self.assertIn("Microsoft Build", comments[2].text)


if __name__ == "__main__":
    unittest.main()
