"""
Verify the TwitterComments Apify route + actor input contract.

The cloud router (in `my_actor`) added a dedicated TwitterComments
fetcher that targets `data-slayer~twitter-comments`. The actor accepts
a strict {tweetId: str, maxPages: int} input — anything else is ignored.
The client side has to:

  1. Route x.com / twitter.com / mobile.twitter.com to platform
     `"TwitterComments"` (was `"X"` against the legacy generic actor).
  2. Extract the numeric tweet ID from whatever URL shape the upstream
     pipeline hands over (canonical, mobile, with media subpath, with
     query string, pre-extracted ID, etc.).
  3. Build an actor input matching the strict contract — and crucially
     skip `_finalize_task_payload`'s url/pageUrl/route* boilerplate so
     the strict shape isn't accidentally bloated.

These tests pin all three so a future router refactor (or a Twitter
URL drift) doesn't quietly fall back to a partial input that produces
empty results without surfacing a clear failure.
"""

from __future__ import annotations

import math
import unittest

from Scraper.deep.apify.client import (
    _TWITTER_MAX_PAGES,
    _TWITTER_REPLIES_PER_PAGE_ESTIMATE,
    _build_task_input,
    _calculate_twitter_max_pages,
    _extract_tweet_id,
    _finalize_task_payload,
)
from Scraper.deep.apify.router import route_url_to_strategy


CANONICAL_X_URL = "https://x.com/elonmusk/status/2052814417914699999"
TWITTER_COM_URL = "https://twitter.com/foo/status/2052814417914699999"
MOBILE_URL = "https://mobile.twitter.com/foo/status/2052814417914699999"
URL_WITH_MEDIA = "https://x.com/foo/status/2052814417914699999/photo/1"
URL_WITH_QUERY = (
    "https://twitter.com/foo/status/2052814417914699999/?utm_source=share&t=abc"
)
I_WEB_STATUS_URL = "https://x.com/i/web/status/2052814417914699999"


class TwitterCommentsRouterTests(unittest.TestCase):
    def test_x_com_routes_to_twitter_comments(self):
        route = route_url_to_strategy(CANONICAL_X_URL)
        self.assertEqual(
            route,
            {
                "mode": "apify_specialized_task",
                "platform": "TwitterComments",
                "task_env": "APIFY_TASK_ROUTER",
                "matcher": "host:x.com",
            },
        )

    def test_twitter_com_routes_to_twitter_comments(self):
        route = route_url_to_strategy(TWITTER_COM_URL)
        self.assertIsNotNone(route)
        self.assertEqual(route["platform"], "TwitterComments")
        self.assertEqual(route["matcher"], "host:twitter.com")

    def test_mobile_twitter_routes_to_twitter_comments(self):
        route = route_url_to_strategy(MOBILE_URL)
        self.assertIsNotNone(route)
        self.assertEqual(route["platform"], "TwitterComments")


class TweetIdExtractionTests(unittest.TestCase):
    def test_extracts_from_canonical_x_url(self):
        self.assertEqual(_extract_tweet_id(CANONICAL_X_URL), "2052814417914699999")

    def test_extracts_from_twitter_com_url(self):
        self.assertEqual(_extract_tweet_id(TWITTER_COM_URL), "2052814417914699999")

    def test_extracts_from_url_with_media_subpath(self):
        self.assertEqual(_extract_tweet_id(URL_WITH_MEDIA), "2052814417914699999")

    def test_extracts_from_url_with_query_string(self):
        self.assertEqual(_extract_tweet_id(URL_WITH_QUERY), "2052814417914699999")

    def test_extracts_from_i_web_status_url(self):
        self.assertEqual(_extract_tweet_id(I_WEB_STATUS_URL), "2052814417914699999")

    def test_passes_through_pure_numeric_id(self):
        self.assertEqual(_extract_tweet_id("2052814417914699999"), "2052814417914699999")

    def test_returns_none_for_non_tweet_urls(self):
        self.assertIsNone(_extract_tweet_id("https://x.com/elonmusk"))
        self.assertIsNone(_extract_tweet_id("https://x.com/home"))

    def test_returns_none_for_empty_or_invalid(self):
        self.assertIsNone(_extract_tweet_id(None))
        self.assertIsNone(_extract_tweet_id(""))
        self.assertIsNone(_extract_tweet_id("not a url and not a number"))

    def test_does_not_match_short_numeric_segments(self):
        # 4-digit year, 6-digit zip code etc. should not be mistaken for
        # a tweet ID. Lower bound is 15 digits in the path-segment
        # fallback so casual numeric paths pass through untouched.
        self.assertIsNone(_extract_tweet_id("https://example.com/2024/posts/12345"))


class TwitterCommentsPayloadTests(unittest.TestCase):
    def test_max_pages_is_ceil_div_20_capped_at_50(self):
        self.assertEqual(_calculate_twitter_max_pages(20), 1)
        self.assertEqual(_calculate_twitter_max_pages(21), 2)
        self.assertEqual(_calculate_twitter_max_pages(50), math.ceil(50 / 20))  # = 3
        self.assertEqual(_calculate_twitter_max_pages(200), 10)
        # Cap protects against a runaway max_comments value burning actor
        # minutes on empty pages.
        self.assertEqual(_calculate_twitter_max_pages(10_000), _TWITTER_MAX_PAGES)
        # Floor of 1 — even max_comments=0 should request at least one
        # page so the actor returns a structured empty result rather
        # than failing input validation.
        self.assertEqual(_calculate_twitter_max_pages(0), 1)

    def test_reply_per_page_estimate_matches_cloud_actor(self):
        # If this drifts from the cloud's TWITTER_REPLIES_PER_PAGE_ESTIMATE
        # the client and server disagree on how many pages to request
        # for a target comment count. Pin it here as a contract test.
        self.assertEqual(_TWITTER_REPLIES_PER_PAGE_ESTIMATE, 20)
        self.assertEqual(_TWITTER_MAX_PAGES, 50)

    def test_build_task_input_strict_shape(self):
        payload = _build_task_input(CANONICAL_X_URL, "TwitterComments", 50)

        self.assertEqual(payload["platform"], "TwitterComments")
        self.assertEqual(payload["tweetId"], "2052814417914699999")
        # ceil(50 / 20) = 3
        self.assertEqual(payload["maxPages"], 3)
        # tweetUrl / url are belt-and-suspenders fallbacks the cloud
        # router scans when tweetId is missing — keeping them lets the
        # actor recover from client-side ID extraction misses.
        self.assertEqual(payload["url"], CANONICAL_X_URL)
        self.assertEqual(payload["tweetUrl"], CANONICAL_X_URL)

    def test_build_task_input_omits_tweet_id_when_extraction_fails(self):
        payload = _build_task_input("https://x.com/notatweet", "TwitterComments", 20)
        self.assertNotIn("tweetId", payload)
        # Cloud's fallback chain reads url / tweetUrl from here.
        self.assertEqual(payload["url"], "https://x.com/notatweet")

    def test_finalize_payload_overrides_stale_apify_task_defaults(self):
        # We observed the cloud router task carrying SAVED DEFAULT INPUT
        # from prior smoke tests (pageUrl="youtube.com/watch?v=test123",
        # routeMatcher="youtube", routeMode="direct"). Apify merges those
        # defaults with our payload, so any field we omit inherits the
        # stale value. When that happened the router dispatched on
        # routeMatcher="youtube" and ran a YouTube fetcher against the
        # test URL, returning 0 items in ~3s. The fix is to let
        # TwitterComments flow through `_finalize_task_payload` so url /
        # pageUrl / routeMode / routeMatcher / routePlatform are all
        # written with correct Twitter values that override the defaults.
        # This test pins those overrides so a future refactor doesn't
        # silently restore the early-return that caused the original
        # regression.
        payload = _build_task_input(CANONICAL_X_URL, "TwitterComments", 40)
        finalized = _finalize_task_payload(
            payload=payload,
            url=CANONICAL_X_URL,
            route={
                "mode": "apify_specialized_task",
                "platform": "TwitterComments",
                "task_env": "APIFY_TASK_ROUTER",
                "matcher": "host:x.com",
            },
            max_comments=40,
        )

        # Strict-contract fields preserved end-to-end.
        self.assertEqual(finalized["tweetId"], "2052814417914699999")
        self.assertEqual(finalized["maxPages"], 2)  # ceil(40/20)
        self.assertEqual(finalized["platform"], "TwitterComments")
        self.assertEqual(finalized["maxComments"], 40)

        # Stale-default overrides — these must be present and correctly
        # set to current-request values, otherwise Apify task defaults
        # leak through and route the request to the wrong fetcher.
        self.assertEqual(finalized["url"], CANONICAL_X_URL)
        self.assertEqual(finalized["pageUrl"], CANONICAL_X_URL)
        self.assertEqual(finalized["routeMode"], "apify_specialized_task")
        self.assertEqual(finalized["routeMatcher"], "host:x.com")
        self.assertEqual(finalized["routePlatform"], "TwitterComments")


if __name__ == "__main__":
    unittest.main()
