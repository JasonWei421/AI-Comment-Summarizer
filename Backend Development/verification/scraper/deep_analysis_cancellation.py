"""Regression tests: every entry point of the deep-mode pipeline
(adaptive loop, Apify specialized client, Apify legacy assist) must
honour ``cancel_event`` and raise :class:`AnalysisCancelledError`
before performing any further expensive work.
"""

from __future__ import annotations

import asyncio
import threading
import unittest
from unittest.mock import patch

from Model.models.schemas import AnalysisCancelledError
from Scraper.deep.apify import client as apify_client
from Scraper.deep.apify import assist as apify_assist
from Scraper.deep import adaptive


class DeepAnalysisCancellationTests(unittest.TestCase):
    def test_adaptive_scraper_exits_before_playwright_when_cancelled(self):
        cancel_event = threading.Event()
        cancel_event.set()

        with patch.object(
            adaptive,
            "_scrape_network_json_and_dom",
            side_effect=AssertionError("adaptive network scraper should not start after cancellation"),
        ):
            with self.assertRaises(AnalysisCancelledError):
                adaptive.scrape_adaptive_comments(
                    "https://www.youtube.com/watch?v=cancel-me",
                    50,
                    platform="YouTube",
                    cancel_event=cancel_event,
                )

    def test_legacy_apify_assist_propagates_cancellation_instead_of_empty_result(self):
        cancel_event = threading.Event()
        cancel_event.set()

        with self.assertRaises(AnalysisCancelledError):
            apify_assist.fetch_comments_via_apify(
                page_url="https://example.com/post",
                platform="Generic",
                max_comments=50,
                existing_count=0,
                cancel_event=cancel_event,
            )

    def test_run_sync_aborts_immediately_when_cancel_event_set_before_request(self):
        # When `cancel_event` is already set entering the helper, the
        # pre-request cancellation checkpoint must raise before any HTTP
        # work is dispatched. This guarantees user cancellation pre-empts
        # an in-flight specialized run within the 2s wakeup interval.
        cancel_event = threading.Event()
        cancel_event.set()

        with patch.object(
            apify_client,
            "_request_json_async",
            side_effect=AssertionError("HTTP request should not start after cancellation"),
        ):
            with self.assertRaises(AnalysisCancelledError):
                asyncio.run(
                    apify_client._run_sync_get_dataset_items(
                        "task-id",
                        token="token",
                        payload={},
                        timeout_seconds=30,
                        max_comments=50,
                        cancel_event=cancel_event,
                    )
                )

    def test_run_specialized_apify_task_threads_cancel_event_into_run_sync(self):
        cancel_event = threading.Event()
        route = {
            "mode": "apify_specialized_task",
            "platform": "YouTube",
            "task_env": "APIFY_TASK_ROUTER",
            "matcher": "host:youtube.com",
        }

        async def fake_run_sync_get_dataset_items(*args, **kwargs):
            self.assertIs(kwargs["cancel_event"], cancel_event)
            raise AnalysisCancelledError("cancelled")

        with patch.object(
            apify_client,
            "_get_required_setting",
            side_effect=lambda name: "token" if name == "APIFY_API_TOKEN" else "task-id",
        ), patch.object(
            apify_client,
            "_run_sync_get_dataset_items",
            side_effect=fake_run_sync_get_dataset_items,
        ):
            with self.assertRaises(AnalysisCancelledError):
                asyncio.run(
                    apify_client.run_specialized_apify_task(
                        url="https://www.youtube.com/watch?v=cancel-me",
                        route=route,
                        max_comments=50,
                        cancel_event=cancel_event,
                    )
                )


if __name__ == "__main__":
    unittest.main()
