"""
Verify TikTok comment text-cleaning doesn't truncate prose that ends
with phrases overlapping the inline-expander button label.

Same class of bug as bilibili's "点赞" issue: real comments contain
words like "read more" / "see more" / "show more" naturally. The pre-
fix regex treated any trailing occurrence as a UI button, chopping
sentences like "I want to read more" into "I want to". The fix
requires a truncation marker (`…` or `..`+) immediately before the
expander phrase — TikTok's actual UI button is always rendered after a
"..." indicator, so the marker is what differentiates button leakage
from natural prose.
"""

from __future__ import annotations

import unittest

from Scraper.normal.platforms.tiktok_normal import (
    _strip_trailing_tiktok_expander_text,
)


class TikTokRealButtonLeakStrippedTests(unittest.TestCase):
    """When the expander button text leaks into the captured comment
    body, it always follows a truncation marker. These cases must
    still be cleaned up so the marker doesn't reach the LLM."""

    def test_strips_three_dots_plus_see_more(self):
        text, stripped = _strip_trailing_tiktok_expander_text(
            "lorem ipsum...See more"
        )
        self.assertEqual(text, "lorem ipsum")
        self.assertTrue(stripped)

    def test_strips_unicode_ellipsis_plus_read_more(self):
        text, stripped = _strip_trailing_tiktok_expander_text(
            "lorem ipsum… Read more"
        )
        self.assertEqual(text, "lorem ipsum")
        self.assertTrue(stripped)

    def test_strips_chinese_zhankai_after_ellipsis(self):
        text, stripped = _strip_trailing_tiktok_expander_text(
            "评论正文很长很长很长……展开"
        )
        self.assertEqual(text, "评论正文很长很长很长")
        self.assertTrue(stripped)

    def test_strips_two_dots_plus_show_more(self):
        text, stripped = _strip_trailing_tiktok_expander_text(
            "watch this..show more"
        )
        self.assertEqual(text, "watch this")
        self.assertTrue(stripped)


class TikTokNaturalProseIsPreservedTests(unittest.TestCase):
    """Real-world false-positive cases: comments where the expander
    keyword appears at end of sentence as natural prose, NOT preceded
    by a truncation marker. These must be left alone."""

    def test_real_prose_ending_in_read_more_is_preserved(self):
        original = "I want to read more"
        text, stripped = _strip_trailing_tiktok_expander_text(original)
        self.assertEqual(text, original)
        self.assertFalse(stripped)

    def test_real_prose_ending_in_see_more_with_punct_is_preserved(self):
        # Pre-fix regex matched "see more!" at end (whitespace-prefix
        # + keyword + trailing punct). Anchor requirement now blocks
        # this — there's no `…` or `..` before "see more".
        original = "I'd love to see more!"
        text, stripped = _strip_trailing_tiktok_expander_text(original)
        self.assertEqual(text, original)
        self.assertFalse(stripped)

    def test_real_prose_ending_in_show_more_period_is_preserved(self):
        original = "Click to show more."
        text, stripped = _strip_trailing_tiktok_expander_text(original)
        self.assertEqual(text, original)
        self.assertFalse(stripped)

    def test_chinese_prose_ending_in_zhankai_is_preserved(self):
        original = "希望UP能再展开"
        text, stripped = _strip_trailing_tiktok_expander_text(original)
        self.assertEqual(text, original)
        self.assertFalse(stripped)

    def test_single_period_before_see_more_is_natural_sentence(self):
        # One period is a sentence boundary, not a TikTok truncation
        # marker. "Lorem. See more" is two sentences in real prose;
        # treating it as button leakage would chop legit content.
        original = "Lorem. See more"
        text, stripped = _strip_trailing_tiktok_expander_text(original)
        self.assertEqual(text, original)
        self.assertFalse(stripped)


class TikTokExpanderEdgeCasesTests(unittest.TestCase):
    def test_empty_text_returns_unchanged(self):
        text, stripped = _strip_trailing_tiktok_expander_text("")
        self.assertEqual(text, "")
        self.assertFalse(stripped)

    def test_keyword_alone_with_marker_returns_empty(self):
        # Pure expander label with marker — degenerate case where
        # extraction picked up only the button. Result is empty plus
        # a True flag so callers can drop it as expander_only.
        text, stripped = _strip_trailing_tiktok_expander_text("...See more")
        self.assertEqual(text, "")
        self.assertTrue(stripped)


if __name__ == "__main__":
    unittest.main()
