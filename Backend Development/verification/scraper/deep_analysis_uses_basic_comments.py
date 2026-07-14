"""Regression tests: deep mode must seed itself from cached basic comments
rather than re-scraping the same DOM, and must respect ``cancel_event``
before launching any heavy strategy.
"""

from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

from Model.models.schemas import AnalysisCancelledError
from Scraper.config.platform_config import get_platform_config
from Scraper.config.scraper_models import CommentItem
from Scraper.deep import scraper_deep
from Scraper.deep.playwright.youtube import _youtube_round_wait_ms


def _seed_comment(text: str, author: str, timestamp: str) -> dict:
    return {
        "text": text,
        "author": author,
        "timestamp": timestamp,
        "metadata": {},
    }


def _item(text: str, author: str, timestamp: str) -> CommentItem:
    return CommentItem(
        text=text,
        timestamp=timestamp,
        user={"display_name": author},
        metadata={},
    )


class DeepAnalysisUsesBasicCommentsTests(unittest.TestCase):
    def tearDown(self):
        scraper_deep.integration_settings.APIFY_PRIORITIZE = False

    def test_resolve_fetch_budget_shrinks_when_seed_comments_exist(self):
        self.assertEqual(scraper_deep._resolve_fetch_budget(max_comments=200, existing_count=0), 200)
        self.assertEqual(scraper_deep._resolve_fetch_budget(max_comments=200, existing_count=50), 162)
        self.assertEqual(scraper_deep._resolve_fetch_budget(max_comments=200, existing_count=200), 0)

    def test_youtube_deep_scroll_config_contains_required_runtime_keys(self):
        scroll = get_platform_config("YouTube")["scroll"]

        for key in (
            "phase2_wait_ms",
            "section_load_wait_ms",
            "expand_interval",
            "max_expand_clicks",
            "min_stable_count",
            "low_progress_timeout",
            "low_progress_stable_threshold",
        ):
            self.assertIn(key, scroll)

        self.assertLessEqual(scroll["phase2_wait_ms"], 1600)
        self.assertGreaterEqual(scroll["low_progress_timeout"], scroll["no_progress_timeout"])

    def test_youtube_round_wait_is_capped_for_fast_deep_scroll(self):
        self.assertLessEqual(
            _youtube_round_wait_ms(
                base_wait_ms=1400,
                round_idx=20,
                stable_rounds=0,
                previous_count=120,
                target_stop_count=200,
            ),
            1000,
        )

    def test_scrape_deep_returns_seed_only_when_seed_already_satisfies_limit(self):
        with patch.object(scraper_deep, "route_url_to_strategy", return_value=None), patch.object(
            scraper_deep,
            "_run_local_deep_strategy",
            side_effect=AssertionError("local strategy should not run"),
        ), patch.object(
            scraper_deep,
            "fetch_comments_via_apify",
            side_effect=AssertionError("apify assist should not run"),
        ):
            result = scraper_deep.scrape_deep(
                "https://example.com/post",
                max_comments=2,
                seed_comments=[
                    _seed_comment("seed a", "alice", "2026-01-01T00:00:00Z"),
                    _seed_comment("seed b", "bob", "2026-01-01T00:01:00Z"),
                    _seed_comment("seed c", "cara", "2026-01-01T00:02:00Z"),
                ],
            )

        self.assertEqual([item["text"] for item in result], ["seed a", "seed b"])

    def test_scrape_deep_merges_seed_local_and_apify_results_without_duplicates(self):
        with patch.object(scraper_deep, "route_url_to_strategy", return_value=None), patch.object(
            scraper_deep,
            "_run_local_deep_strategy",
            return_value=[
                _item("seed overlap", "alice", "2026-01-01T00:00:00Z"),
                _item("local unique", "bob", "2026-01-01T00:01:00Z"),
            ],
        ), patch.object(
            scraper_deep,
            "fetch_comments_via_apify",
            return_value=[
                _item("local unique", "bob", "2026-01-01T00:01:00Z"),
                _item("apify unique", "cara", "2026-01-01T00:02:00Z"),
            ],
        ):
            result = scraper_deep.scrape_deep(
                "https://example.com/post",
                max_comments=10,
                seed_comments=[
                    _seed_comment("seed overlap", "alice", "2026-01-01T00:00:00Z"),
                    _seed_comment("seed only", "zoe", "2026-01-01T00:03:00Z"),
                ],
            )

        self.assertEqual(
            [item["text"] for item in result],
            ["seed overlap", "seed only", "local unique", "apify unique"],
        )

    def test_scrape_deep_prioritizes_apify_when_enabled(self):
        scraper_deep.integration_settings.APIFY_PRIORITIZE = True

        with patch.object(scraper_deep, "route_url_to_strategy", return_value=None), patch.object(
            scraper_deep,
            "_run_local_deep_strategy",
            side_effect=AssertionError("local strategy should not run when Apify priority is sufficient"),
        ), patch.object(
            scraper_deep,
            "fetch_comments_via_apify",
            return_value=[
                _item("apify first", "alice", "2026-01-01T00:00:00Z"),
                _item("apify second", "bob", "2026-01-01T00:01:00Z"),
            ],
        ) as apify_mock:
            result = scraper_deep.scrape_deep(
                "https://example.com/post",
                max_comments=2,
            )

        self.assertEqual(apify_mock.call_count, 1)
        self.assertEqual([item["text"] for item in result], ["apify first", "apify second"])

    def test_scrape_deep_keeps_non_empty_apify_priority_result_without_local_fallback(self):
        scraper_deep.integration_settings.APIFY_PRIORITIZE = True

        with patch.object(scraper_deep, "route_url_to_strategy", return_value=None), patch.object(
            scraper_deep,
            "_run_local_deep_strategy",
            side_effect=AssertionError("local fallback should not run when Apify returned comments"),
        ) as local_mock, patch.object(
            scraper_deep,
            "fetch_comments_via_apify",
            return_value=[
                _item("apify first", "alice", "2026-01-01T00:00:00Z"),
            ],
        ):
            result = scraper_deep.scrape_deep(
                "https://example.com/post",
                max_comments=3,
                seed_comments=[
                    _seed_comment("seed joins apify", "zoe", "2026-01-01T00:02:00Z"),
                ],
            )

        self.assertEqual(local_mock.call_count, 0)
        self.assertEqual([item["text"] for item in result], ["seed joins apify", "apify first"])

    def test_scrape_deep_falls_back_to_seed_and_local_when_apify_priority_empty(self):
        scraper_deep.integration_settings.APIFY_PRIORITIZE = True

        with patch.object(scraper_deep, "route_url_to_strategy", return_value=None), patch.object(
            scraper_deep,
            "_run_local_deep_strategy",
            return_value=[
                _item("local fallback", "bob", "2026-01-01T00:01:00Z"),
            ],
        ) as local_mock, patch.object(
            scraper_deep,
            "fetch_comments_via_apify",
            return_value=[],
        ):
            result = scraper_deep.scrape_deep(
                "https://example.com/post",
                max_comments=3,
                seed_comments=[
                    _seed_comment("seed fallback", "alice", "2026-01-01T00:00:00Z"),
                ],
            )

        self.assertEqual(local_mock.call_count, 1)
        self.assertEqual([item["text"] for item in result], ["seed fallback", "local fallback"])

    def test_specialized_apify_empty_falls_back_to_local_without_legacy_apify_repeat(self):
        scraper_deep.integration_settings.APIFY_PRIORITIZE = True

        with patch.object(
            scraper_deep,
            "route_url_to_strategy",
            return_value={
                "mode": "apify_specialized_task",
                "platform": "YouTube",
                "task_env": "APIFY_TASK_ROUTER",
                "matcher": "host:youtube.com",
            },
        ), patch.object(
            scraper_deep,
            "_try_specialized_apify_route",
            return_value=[],
        ) as specialized_mock, patch.object(
            scraper_deep,
            "fetch_comments_via_apify",
            side_effect=AssertionError("legacy Apify assist should not run after specialized Apify returned empty"),
        ), patch.object(
            scraper_deep,
            "_run_local_deep_strategy",
            return_value=[
                _item("local fallback after specialized empty", "bob", "2026-01-01T00:01:00Z"),
            ],
        ) as local_mock:
            result = scraper_deep.scrape_deep(
                "https://www.youtube.com/watch?v=empty-apify",
                max_comments=3,
            )

        self.assertEqual(specialized_mock.call_count, 1)
        self.assertEqual(local_mock.call_count, 1)
        self.assertEqual([item["text"] for item in result], ["local fallback after specialized empty"])

    def test_scrape_deep_cancellation_stops_before_specialized_route_waits(self):
        cancel_event = threading.Event()
        cancel_event.set()

        with patch.object(
            scraper_deep,
            "route_url_to_strategy",
            return_value={
                "mode": "apify_specialized_task",
                "platform": "YouTube",
                "task_env": "APIFY_TASK_ROUTER",
                "matcher": "host:youtube.com",
            },
        ), patch.object(
            scraper_deep,
            "run_specialized_apify_task",
            side_effect=AssertionError("specialized Apify task should not run after cancellation"),
        ):
            with self.assertRaises(AnalysisCancelledError):
                scraper_deep.scrape_deep(
                    "https://www.youtube.com/watch?v=cancel-me",
                    max_comments=200,
                    cancel_event=cancel_event,
                )

    def test_specialized_route_cancellation_is_not_swallowed_as_fallback(self):
        with patch.object(
            scraper_deep,
            "run_specialized_apify_task",
            side_effect=AnalysisCancelledError("cancelled"),
        ):
            with self.assertRaises(AnalysisCancelledError):
                scraper_deep._try_specialized_apify_route(
                    page_url="https://www.youtube.com/watch?v=cancel-me",
                    route={
                        "mode": "apify_specialized_task",
                        "platform": "YouTube",
                        "task_env": "APIFY_TASK_ROUTER",
                        "matcher": "host:youtube.com",
                    },
                    max_comments=50,
                )


if __name__ == "__main__":
    unittest.main()
