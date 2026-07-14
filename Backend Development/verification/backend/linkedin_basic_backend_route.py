from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

import main


LINKEDIN_POST_URL = (
    "https://www.linkedin.com/posts/microsoft-build-has-arrived-in-seattle-"
    "and-ugcPost-7329991434395160578-4Bp-/"
)


class _FakeBasicSummary:
    def dict(self):
        return {"summary": "LinkedIn comments summarized."}


class LinkedInBasicPlatformRouteTests(unittest.TestCase):
    def setUp(self):
        main._analysis_cache.clear()
        main._basic_comment_cache.clear()

    def tearDown(self):
        main._analysis_cache.clear()
        main._basic_comment_cache.clear()

    def test_basic_linkedin_uses_independent_normal_parser_before_backend_route(self):
        request = main.AnalyzeRequest(
            page_url=LINKEDIN_POST_URL,
            raw_html="""
            <html><body>
              <section class="comment comment-with-action">
                <div class="comment__header">
                  <a>Ada Lovelace</a>
                  <span class="comment__duration-since">11mo</span>
                </div>
                <div class="comment__body">
                  <p class="attributed-text-segment-list__content">
                    Great Microsoft Build update.
                  </p>
                </div>
                <div class="comment__actions">
                  <a class="comment__reactions-count">12 Reactions</a>
                </div>
              </section>
            </body></html>
            """,
            mode="basic",
            task_id="linkedin-basic-test",
        )

        with patch.object(
            main,
            "scrape_comments_deep",
            side_effect=AssertionError("LinkedIn basic should not start backend/deep scraping"),
        ), patch.object(
            main,
            "run_basic_summary_agent",
            return_value=_FakeBasicSummary(),
        ):
            response = asyncio.run(main.analyze_comments(request))

        self.assertEqual(response["status"], "ok")
        self.assertEqual(response["analysisMode"], "basic")
        self.assertEqual(response["platform"], "linkedin")
        self.assertEqual(response["comments_count"], 1)
        self.assertEqual(response["fetch_diagnostic"]["page_type"], "linkedin_post_comments")
        self.assertEqual(response["fetch_diagnostic"]["loaded_comment_count"], 1)
        self.assertEqual(response["comments"][0]["metadata"]["platform"], "LinkedIn")
        self.assertEqual(response["comments"][0]["metadata"]["source"], "dom")


if __name__ == "__main__":
    unittest.main()
