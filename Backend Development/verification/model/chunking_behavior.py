from __future__ import annotations

import unittest

from Model.agents.chunking import ChunkingConfig, chunk_comments


def _make_comments(n: int, *, text_len: int = 100, likes: int = 0):
    txt = "x" * text_len
    return [{"text": f"{i}:{txt}", "likes": likes, "timestamp": None} for i in range(n)]


class ChunkingBehaviorChecks(unittest.TestCase):
    def test_chunking_returns_single_chunk_when_under_budget(self):
        """
        Comment length * num_comments + overhead <= budget -> single chunk with all comments.
        """
        comments = _make_comments(20, text_len=20)
        cfg = ChunkingConfig(max_input_tokens=2000, max_comment_chars=500)

        chunks = chunk_comments(comments, config=cfg, prompt_overhead_tokens=400)

        self.assertEqual(len(chunks), 1)
        self.assertEqual(sum(len(chunk) for chunk in chunks), len(comments))

    def test_chunking_splits_into_multiple_chunks_when_over_budget(self):
        """
        Comment length * num_comments + overhead > budget -> multiple chunks.
        """
        comments = _make_comments(80, text_len=200)
        cfg = ChunkingConfig(max_input_tokens=250, min_comments_per_chunk=10, max_comment_chars=500)

        chunks = chunk_comments(comments, config=cfg, prompt_overhead_tokens=50)

        self.assertGreater(len(chunks), 1)
        self.assertEqual(sum(len(chunk) for chunk in chunks), len(comments))
        self.assertTrue(all(len(chunk) >= 1 for chunk in chunks))

    def test_chunking_respects_min_comments_per_chunk_when_possible(self):
        """
        Chunking should try to meet min_comments_per_chunk when it can,
        but still avoid getting stuck if a single comment exceeds the budget.
        """
        comments = _make_comments(45, text_len=120)
        cfg = ChunkingConfig(max_input_tokens=220, min_comments_per_chunk=10, max_comment_chars=500)

        chunks = chunk_comments(comments, config=cfg, prompt_overhead_tokens=20)

        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(all(len(chunk) >= cfg.min_comments_per_chunk for chunk in chunks[:-1]))

    def test_chunking_truncates_long_comments_to_max_comment_chars(self):
        """
        Comments longer than max_comment_chars should be truncated with an ellipsis.
        """
        long_text = "a" * 2000
        comments = [{"text": long_text, "likes": 0, "timestamp": None}]
        cfg = ChunkingConfig(max_input_tokens=2000, max_comment_chars=50)

        chunks = chunk_comments(comments, config=cfg, prompt_overhead_tokens=0)

        self.assertEqual(len(chunks), 1)
        self.assertEqual(len(chunks[0]), 1)
        self.assertLessEqual(len(chunks[0][0]["text"]), cfg.max_comment_chars)
        self.assertTrue(chunks[0][0]["text"].endswith("…"))

    def test_chunking_handles_single_very_large_comment_as_own_chunk(self):
        """
        A single comment that exceeds the budget should become its own chunk,
        rather than being dropped or causing an infinite loop.
        """
        huge = "b" * 1800
        comments = [
            {"text": huge, "likes": 0, "timestamp": None},
            {"text": "small", "likes": 0, "timestamp": None},
        ]
        cfg = ChunkingConfig(max_input_tokens=200, min_comments_per_chunk=10, max_comment_chars=5000)

        chunks = chunk_comments(comments, config=cfg, prompt_overhead_tokens=0)

        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(chunks[0][0]["text"].startswith("b"))
        self.assertEqual(sum(len(chunk) for chunk in chunks), 2)


if __name__ == "__main__":
    unittest.main()
