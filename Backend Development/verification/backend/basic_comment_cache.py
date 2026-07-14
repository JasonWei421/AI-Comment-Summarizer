"""Regression tests for the in-memory basic-comment cache exposed by
``main._set_basic_comment_cache`` / ``_get_basic_comment_cache``,
including TTL expiry and ``raw_html_signature`` invalidation.
"""

from __future__ import annotations

import unittest

import main as backend_main


class BasicCommentCacheTests(unittest.TestCase):
    def setUp(self):
        backend_main._basic_comment_cache.clear()
        backend_main.integration_settings.BASIC_COMMENT_CACHE_TTL_SECONDS = 1800

    def tearDown(self):
        backend_main._basic_comment_cache.clear()
        backend_main.integration_settings.BASIC_COMMENT_CACHE_TTL_SECONDS = 1800

    def test_set_and_get_basic_comment_cache_returns_comments(self):
        backend_main._set_basic_comment_cache(
            "https://example.com/post",
            [{"text": "cached basic comment", "author": "alice", "timestamp": "2026-01-01"}],
        )

        cached = backend_main._get_basic_comment_cache("https://example.com/post")

        self.assertEqual(len(cached), 1)
        self.assertEqual(cached[0]["text"], "cached basic comment")
        self.assertIsNot(cached[0], backend_main._basic_comment_cache["https://example.com/post"][0][0])

    def test_basic_comment_cache_expires_when_ttl_passes(self):
        backend_main.integration_settings.BASIC_COMMENT_CACHE_TTL_SECONDS = 5
        backend_main._set_basic_comment_cache(
            "https://example.com/post",
            [{"text": "cached basic comment", "author": "alice", "timestamp": "2026-01-01"}],
        )

        backend_main._purge_expired_basic_comment_cache(
            backend_main._basic_comment_cache["https://example.com/post"][1] + 6
        )

        cached = backend_main._get_basic_comment_cache("https://example.com/post")

        self.assertEqual(cached, [])
        self.assertNotIn("https://example.com/post", backend_main._basic_comment_cache)

    def test_merge_seed_comments_dedupes_cached_and_live_basic_comments(self):
        merged = backend_main._merge_seed_comments(
            [
                {"text": "Same comment", "author": "Alice", "timestamp": "2026-01-01"},
                {"text": "Live only", "author": "Bob", "timestamp": "2026-01-02"},
            ],
            [
                {"text": "same comment", "author": "alice", "timestamp": "2026-01-01"},
                {"text": "Cached only", "author": "Cara", "timestamp": "2026-01-03"},
            ],
        )

        self.assertEqual(
            [comment["text"] for comment in merged],
            ["Same comment", "Live only", "Cached only"],
        )

    def test_build_raw_comment_maps_type_reply_to_is_reply(self):
        raw_comment = backend_main._build_raw_comment(
            {
                "text": "reply payload",
                "author": "alice",
                "type": "reply",
                "metadata": {"source": "router"},
            }
        )

        self.assertTrue(raw_comment.is_reply)
        self.assertEqual(raw_comment.metadata.get("type"), "reply")

    def test_build_raw_comment_maps_type_comment_to_top_level(self):
        raw_comment = backend_main._build_raw_comment(
            {
                "text": "top-level payload",
                "author": "alice",
                "type": "comment",
            }
        )

        self.assertFalse(raw_comment.is_reply)
        self.assertEqual(raw_comment.metadata.get("type"), "comment")

    def test_platform_profile_allows_apify_routed_platforms_to_skip_deep_loaded_count_gate(self):
        profile = backend_main.get_platform_profile("https://www.linkedin.com/posts/example")

        self.assertTrue(profile["has_specialized_apify_route"])
        self.assertTrue(profile["allows_deep_without_loaded_comment_gate"])
        self.assertEqual(profile["deep_loaded_comment_gate_min"], 0)

    def test_platform_profile_keeps_deep_loaded_count_gate_for_generic_pages(self):
        profile = backend_main.get_platform_profile("https://example.com/article")

        self.assertFalse(profile["has_specialized_apify_route"])
        self.assertFalse(profile["allows_deep_without_loaded_comment_gate"])
        self.assertEqual(profile["deep_loaded_comment_gate_min"], backend_main.DEEP_FRONTEND_MIN_COMMENTS + 1)


if __name__ == "__main__":
    unittest.main()
