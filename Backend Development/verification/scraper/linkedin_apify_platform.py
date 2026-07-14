"""Regression tests for the LinkedIn-specific path through the Apify
specialized route — URL detection, task input shaping, normalizer
mapping, and end-to-end fall-through into the deep scraper.
"""

from __future__ import annotations

import unittest

from Scraper.deep.apify.client import _build_task_input
from Scraper.deep.apify.assist import _build_apify_payload
from Scraper.deep.apify.normalizer import normalize_apify_results
from Scraper.deep.apify.router import route_url_to_strategy
from Scraper.deep import scraper_deep
from Scraper.config.scraper_models import CommentItem
from Scraper.utils.scraper_utils import default_content_category, detect_platform
from unittest.mock import patch


LINKEDIN_POST_URL = (
    "https://www.linkedin.com/posts/microsoft-events_"
    "microsoft-build-has-arrived-in-seattle-and-ugcPost-7329991434395160578-GnK7"
)


class LinkedInApifyPlatformTests(unittest.TestCase):
    def test_detects_linkedin_post_urls(self):
        self.assertEqual(detect_platform(LINKEDIN_POST_URL), "LinkedIn")
        self.assertEqual(default_content_category("LinkedIn"), "professional post comments")

    def test_routes_linkedin_to_specialized_apify_router(self):
        route = route_url_to_strategy(LINKEDIN_POST_URL)

        self.assertEqual(
            route,
            {
                "mode": "apify_specialized_task",
                "platform": "LinkedIn",
                "task_env": "APIFY_TASK_ROUTER",
                "matcher": "host:linkedin.com",
            },
        )

    def test_builds_linkedin_post_comments_scraper_payload(self):
        payload = _build_task_input(LINKEDIN_POST_URL, "LinkedIn", 10)

        self.assertEqual(
            payload,
            {
                "maxItems": 10,
                "posts": [LINKEDIN_POST_URL],
                "scrapeReplies": True,
                "profileScraperMode": "short",
            },
        )

        assist_payload = _build_apify_payload(LINKEDIN_POST_URL, "LinkedIn", 10)
        self.assertEqual(assist_payload, payload)

    def test_specialized_router_payload_overrides_task_defaults(self):
        captured_payloads = []

        async def fake_run_sync_get_dataset_items(*args, **kwargs):
            captured_payloads.append(kwargs["payload"])
            return []

        with patch.object(
            scraper_deep.integration_settings,
            "APIFY_API_TOKEN",
            "token",
        ), patch.object(
            scraper_deep.integration_settings,
            "APIFY_TASK_ROUTER",
            "user~task",
        ), patch(
            "Scraper.deep.apify.client._run_sync_get_dataset_items",
            side_effect=fake_run_sync_get_dataset_items,
        ):
            import asyncio

            asyncio.run(
                scraper_deep.run_specialized_apify_task(
                    url=LINKEDIN_POST_URL,
                    route={
                        "mode": "apify_specialized_task",
                        "platform": "LinkedIn",
                        "task_env": "APIFY_TASK_ROUTER",
                        "matcher": "host:linkedin.com",
                    },
                    max_comments=10,
                )
            )

        payload = captured_payloads[0]
        self.assertEqual(payload["url"], LINKEDIN_POST_URL)
        self.assertEqual(payload["pageUrl"], LINKEDIN_POST_URL)
        self.assertEqual(payload["platform"], "LinkedIn")
        self.assertEqual(payload["maxComments"], 10)
        self.assertEqual(payload["posts"], [LINKEDIN_POST_URL])
        self.assertIs(payload["scrapeReplies"], True)
        self.assertEqual(payload["routePlatform"], "LinkedIn")

    def test_normalizes_common_linkedin_comment_fields(self):
        normalized = normalize_apify_results(
            [
                {
                    "url": LINKEDIN_POST_URL,
                    "postComments": [
                        {
                            "commentary": "Great Build announcements from Seattle.",
                            "actorName": "Ada Lovelace",
                            "postedAt": "2026-04-28T02:00:00.000Z",
                            "reactionsCount": "12",
                        }
                    ],
                }
            ],
            platform="LinkedIn",
            source_url=LINKEDIN_POST_URL,
        )

        self.assertEqual(len(normalized), 1)
        self.assertEqual(normalized[0]["text"], "Great Build announcements from Seattle.")
        self.assertEqual(normalized[0]["author"], "Ada Lovelace")
        self.assertEqual(normalized[0]["likes"], 12)
        self.assertEqual(normalized[0]["platform"], "LinkedIn")
        self.assertEqual(normalized[0]["sourceUrl"], LINKEDIN_POST_URL)

    def test_linkedin_empty_apify_route_uses_raw_html_fallback_without_playwright(self):
        with patch.object(
            scraper_deep,
            "_try_specialized_apify_route",
            return_value=[],
        ), patch.object(
            scraper_deep,
            "fetch_comments_via_apify",
            side_effect=AssertionError("LinkedIn should not run legacy Apify assist after specialized route"),
        ), patch.object(
            scraper_deep,
            "_deep_generic",
            side_effect=AssertionError("LinkedIn raw_html fallback should not start Generic Playwright"),
        ), patch.object(
            scraper_deep,
            "scrape_linkedin_comments",
            return_value=[
                CommentItem(
                    text="This is a useful LinkedIn comment.",
                    timestamp="11mo",
                    metadata={"platform": "LinkedIn", "source": "dom"},
                )
            ],
        ):
            comments = scraper_deep.scrape_deep(
                LINKEDIN_POST_URL,
                max_comments=50,
                raw_html="<html><section class='comment'>This is a useful LinkedIn comment.</section></html>",
            )

        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["metadata"]["platform"], "LinkedIn")
        self.assertEqual(comments[0]["metadata"]["source"], "linkedin_raw_html")
        self.assertEqual(comments[0]["metadata"]["raw_source"], "dom")

    def test_linkedin_deep_uses_seed_only_after_specialized_apify_empty(self):
        with patch.object(
            scraper_deep,
            "_try_specialized_apify_route",
            return_value=[],
        ) as specialized_mock:
            comments = scraper_deep.scrape_deep(
                LINKEDIN_POST_URL,
                max_comments=200,
                raw_html=None,
                seed_comments=[
                    {
                        "text": "Microsoft Build comment from cached basic extraction.",
                        "author": "Ada Lovelace",
                        "likes": 4,
                        "metadata": {"platform": "LinkedIn", "source": "smart_bundle"},
                    }
                ],
            )

        self.assertEqual(specialized_mock.call_count, 1)
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["text"], "Microsoft Build comment from cached basic extraction.")
        self.assertEqual(comments[0]["metadata"]["platform"], "LinkedIn")
        self.assertEqual(comments[0]["metadata"]["source"], "smart_bundle")

    def test_linkedin_deep_merges_seed_with_specialized_apify_when_non_empty(self):
        with patch.object(
            scraper_deep,
            "_try_specialized_apify_route",
            return_value=[
                CommentItem(
                    text="Apify LinkedIn comment joins the seed.",
                    user={"display_name": "Apify User"},
                    metadata={"platform": "LinkedIn", "source": "apify_specialized"},
                )
            ],
        ):
            comments = scraper_deep.scrape_deep(
                LINKEDIN_POST_URL,
                max_comments=200,
                raw_html=None,
                seed_comments=[
                    {
                        "text": "Cached seed should be included with Apify comments.",
                        "author": "Ada Lovelace",
                        "metadata": {"platform": "LinkedIn", "source": "smart_bundle"},
                    }
                ],
            )

        self.assertEqual(
            [comment["text"] for comment in comments],
            [
                "Cached seed should be included with Apify comments.",
                "Apify LinkedIn comment joins the seed.",
            ],
        )
        self.assertEqual(comments[0]["metadata"]["source"], "smart_bundle")
        self.assertEqual(comments[1]["metadata"]["source"], "apify_specialized")


if __name__ == "__main__":
    unittest.main()
