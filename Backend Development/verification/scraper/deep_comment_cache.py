from __future__ import annotations

import unittest
from pathlib import Path

from Scraper.deep import comment_cache


class DeepCommentCacheTests(unittest.TestCase):
    def setUp(self):
        self.cache_path = Path(__file__).resolve().parents[2] / ".scraper_cache_test_deep_comments.json"
        if self.cache_path.exists():
            self.cache_path.unlink()
        self.original_enabled = comment_cache.integration_settings.DEEP_COMMENT_CACHE_ENABLED
        self.original_ttl = comment_cache.integration_settings.DEEP_COMMENT_CACHE_TTL_SECONDS
        self.original_path = comment_cache.integration_settings.DEEP_COMMENT_CACHE_PATH
        comment_cache.integration_settings.DEEP_COMMENT_CACHE_ENABLED = True
        comment_cache.integration_settings.DEEP_COMMENT_CACHE_TTL_SECONDS = 3600
        comment_cache.integration_settings.DEEP_COMMENT_CACHE_PATH = str(self.cache_path)
        # The cache module now keeps state in memory across tests — reset
        # so each test starts from an empty cache regardless of order.
        comment_cache._reset_cache_for_tests()

    def tearDown(self):
        comment_cache.integration_settings.DEEP_COMMENT_CACHE_ENABLED = self.original_enabled
        comment_cache.integration_settings.DEEP_COMMENT_CACHE_TTL_SECONDS = self.original_ttl
        comment_cache.integration_settings.DEEP_COMMENT_CACHE_PATH = self.original_path
        if self.cache_path.exists():
            self.cache_path.unlink()
        comment_cache._reset_cache_for_tests()

    def test_normalize_cache_url_drops_tracking_query_params(self):
        first = comment_cache.normalize_cache_url(
            "https://www.bilibili.com/video/BV1aBoYBREyj/?spm_id_from=333&vd_source=abc"
        )
        second = comment_cache.normalize_cache_url("https://www.bilibili.com/video/BV1aBoYBREyj")

        self.assertEqual(first, second)

    def test_get_cached_deep_comments_returns_same_page_comments(self):
        comment_cache.set_cached_deep_comments(
            "https://example.com/post?utm_source=test",
            200,
            [{"text": "cached one"}, {"text": "cached two"}],
        )

        cached = comment_cache.get_cached_deep_comments("https://example.com/post", 2)

        self.assertEqual([comment["text"] for comment in cached or []], ["cached one", "cached two"])

    def test_get_cached_deep_comments_ignores_insufficient_cache_for_larger_request(self):
        comment_cache.set_cached_deep_comments(
            "https://example.com/post",
            2,
            [{"text": "cached one"}, {"text": "cached two"}],
        )

        cached = comment_cache.get_cached_deep_comments("https://example.com/post", 200)

        self.assertIsNone(cached)

    def test_get_cached_deep_comments_expires_old_entries(self):
        comment_cache.integration_settings.DEEP_COMMENT_CACHE_TTL_SECONDS = 1
        comment_cache.set_cached_deep_comments(
            "https://example.com/post",
            1,
            [{"text": "cached one"}],
        )
        # Backdate the entry's `created_at` past the 1s TTL by reaching
        # into the in-memory payload directly. Avoids `time.sleep(2)`
        # while still exercising the same TTL branch in the get path.
        with comment_cache._LOCK:
            entries = comment_cache._PAYLOAD["entries"]
            entry = next(iter(entries.values()))
            entry["created_at"] -= 2

        cached = comment_cache.get_cached_deep_comments("https://example.com/post", 1)

        self.assertIsNone(cached)


if __name__ == "__main__":
    unittest.main()
