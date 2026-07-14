from __future__ import annotations

import unittest
from unittest.mock import patch

from Model.agents.aggregator import run_aggregator
from Model.agents.basic_summary_agent import run_basic_summary_agent
from Model.agents.context_profile_agent import run_context_profile_agent
from Model.agents.llm_utils import is_content_inspection_error
from Model.agents.topic_sentiment_agent import run_topic_sentiment_agent
from Model.models.schemas import ContextOutput, SentimentOutput, TopicSentimentOutput


class FakeContentInspectionError(Exception):
    status_code = 400

    def __str__(self):
        return "<400> InternalError.Algo.DataInspectionFailed: Input text data may contain inappropriate content."


class RejectingChain:
    def invoke(self, _payload):
        raise FakeContentInspectionError()


class LlmContentFilterFallbackTests(unittest.TestCase):
    def test_detects_dashscope_content_inspection_error(self):
        self.assertTrue(is_content_inspection_error(FakeContentInspectionError()))

    def test_context_profile_falls_back_on_content_inspection(self):
        with patch("Model.agents.context_profile_agent._chain", RejectingChain()):
            result = run_context_profile_agent(
                [{"text": "blocked comment", "timestamp": "1d (recent; about 1 days old)"}],
                "youtube",
                "",
            )

        self.assertEqual(result.context.temporal_validity, "current")
        self.assertEqual(result.user_profile.behavioral_profile.confidence, "low")

    def test_topic_sentiment_falls_back_on_content_inspection(self):
        with patch("Model.agents.topic_sentiment_agent._chain", RejectingChain()):
            result = run_topic_sentiment_agent([{"text": "blocked comment"}], "youtube")

        self.assertEqual(result.themes, [])
        self.assertEqual(result.sentiment.overall, "neutral")
        self.assertLess(result.sentiment.confidence, 0.2)

    def test_basic_summary_falls_back_on_content_inspection(self):
        with patch("Model.agents.basic_summary_agent._chain", RejectingChain()):
            result = run_basic_summary_agent([{"text": "blocked comment"}], "youtube")

        self.assertIn("not enough evidence", result.summary.lower())

    def test_aggregator_falls_back_on_content_inspection(self):
        topic = TopicSentimentOutput(
            themes=["Study motivation"],
            primary_topic="Users discuss study motivation.",
            sentiment=SentimentOutput(
                overall="positive",
                per_theme={"Study motivation": "positive"},
                confidence=0.8,
                tone_distribution={"positive": 0.8, "negative": 0.0, "neutral": 0.2},
            ),
        )
        context = ContextOutput(
            temporal_validity="mixed",
            platform_notes="YouTube comments.",
            engagement_pattern="Commenters mostly react with jokes.",
        )

        with patch("Model.agents.aggregator._chain", RejectingChain()):
            result = run_aggregator(topic, topic.sentiment, context, "youtube")

        self.assertIn("Users discuss study motivation.", result)
        self.assertIn("provider rejected", result)


if __name__ == "__main__":
    unittest.main()
