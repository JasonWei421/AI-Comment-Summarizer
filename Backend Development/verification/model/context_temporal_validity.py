from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from Model.agents.orchestrator import (
    _days_from_iso_timestamp,
    _format_timestamp_for_llm,
    _prepare_comments_for_llm,
)
from Model.agents.context_profile_agent import _fallback_context_profile
from Model.models.schemas import RawComment


class ContextTemporalValidityTests(unittest.TestCase):
    def test_raw_one_year_timestamp_is_cleaned_before_llm(self):
        prepared = _prepare_comments_for_llm(
            [
                RawComment(
                    text="Old LinkedIn comment",
                    timestamp="2025-04-28T07:17:10Z",
                    metadata={"raw_timestamp": "1yr"},
                )
            ]
        )

        self.assertIn("1yr", prepared[0]["timestamp"])
        self.assertIn("historical", prepared[0]["timestamp"])
        self.assertIn("365 days old", prepared[0]["timestamp"])

    def test_iso_timestamp_one_year_old_is_cleaned_before_llm(self):
        with patch("Model.agents.orchestrator.datetime") as datetime_mock:
            datetime_mock.now.return_value = datetime(2026, 4, 28, tzinfo=timezone.utc)
            datetime_mock.fromisoformat.side_effect = datetime.fromisoformat

            self.assertGreaterEqual(
                _days_from_iso_timestamp("2025-04-28T07:17:10Z"),
                364,
            )
            cleaned = _format_timestamp_for_llm("2025-04-28T07:17:10Z", {})

        self.assertIn("historical", cleaned)

    def test_recent_relative_timestamp_is_cleaned_before_llm(self):
        cleaned = _format_timestamp_for_llm("2d", {})

        self.assertIn("recent", cleaned)
        self.assertIn("2 days old", cleaned)

    def test_cjk_month_timestamp_is_cleaned_before_llm(self):
        cleaned = _format_timestamp_for_llm("8个月前", {})

        self.assertIn("historical", cleaned)
        self.assertIn("240 days old", cleaned)

    def test_japanese_month_timestamp_is_cleaned_before_llm(self):
        cleaned = _format_timestamp_for_llm("8ヶ月前", {})

        self.assertIn("historical", cleaned)
        self.assertIn("240 days old", cleaned)

    def test_context_profile_fallback_only_trusts_cleaned_temporal_markers(self):
        raw_profile = _fallback_context_profile(
            [{"text": "old", "timestamp": "1yr"}],
            "linkedin",
        )
        cleaned_profile = _fallback_context_profile(
            [{"text": "old", "timestamp": "1yr (historical; about 365 days old)"}],
            "linkedin",
        )

        self.assertEqual(raw_profile.context.temporal_validity, "mixed")
        self.assertEqual(cleaned_profile.context.temporal_validity, "outdated")


if __name__ == "__main__":
    unittest.main()
