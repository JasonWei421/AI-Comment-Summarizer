"""
Verify the Bilibili text-cleaning logic doesn't truncate real prose
that happens to mention UI button labels.

Real-world bug: a popup "Top Valuable Comment" displayed
  "置顶 喜欢的话请点"
when the source comment was
  "置顶 喜欢的话请点点赞叭，有圆圆的东西就更好了😱"

The cleaner found "点赞" anywhere in the text via `re.search` and chopped
the trailing portion. The fix anchors the UI-token strip to leading /
trailing runs only — middle-of-prose token mentions are preserved.

Tests cover both directions of the contract:
  - Real prose with embedded UI words → kept verbatim.
  - Genuine UI button noise at start / end → stripped.
"""

from __future__ import annotations

import unittest

from Scraper.normal.platforms.bilibili_normal import _clean_bilibili_comment_text


class BilibiliTextPreservedWhenUiWordIsInProseTests(unittest.TestCase):
    """Word-boundary protection: the four two-character "UI tokens" that
    are also everyday Chinese words must NOT truncate real prose that
    contains them mid-text."""

    def test_dianzan_in_natural_prose_is_preserved(self):
        # Original real-world fixture: Bilibili UP-host pinned comment
        # asking viewers to like and reblog. "点赞" appears inside the
        # phrase 请点点赞叭 — pre-fix this got chopped to "请点".
        # The "置顶" badge is stripped (it's a leading-only platform
        # label, not part of the comment); the actual prose, including
        # the embedded "点赞", is preserved verbatim.
        original = "置顶 喜欢的话请点点赞叭，有圆圆的东西就更好了"
        result = _clean_bilibili_comment_text(original)
        self.assertEqual(result, "喜欢的话请点点赞叭，有圆圆的东西就更好了")

    def test_fenxiang_in_natural_prose_is_preserved(self):
        original = "可以分享给你朋友看看"
        self.assertEqual(_clean_bilibili_comment_text(original), original)

    def test_zhankai_in_natural_prose_is_preserved(self):
        # 展开 = "to elaborate" / "expand on" in casual writing.
        original = "希望UP能再展开讲讲背景设定"
        self.assertEqual(_clean_bilibili_comment_text(original), original)

    def test_dianzan_followed_by_emoji_is_preserved(self):
        # The trailing emoji must stay; the cleaner mustn't trip on
        # 点赞 + a non-token tail.
        original = "请大家点赞收藏关注三连🎉"
        # Note: 收藏 / 关注 are NOT in the token list; only 点赞 is. So
        # mid-text 点赞 should pass through untouched.
        self.assertEqual(_clean_bilibili_comment_text(original), original)


class BilibiliUiTrailingRunIsStrippedTests(unittest.TestCase):
    """Genuine UI button noise at the END of the text — buttons rendered
    after the comment body and accidentally captured by the scraper —
    should still be cleaned out."""

    def test_strips_single_trailing_button(self):
        # Space-separated trailing "点赞" is a button glued to prose.
        original = "今天的视频质量真棒 点赞"
        self.assertEqual(_clean_bilibili_comment_text(original), "今天的视频质量真棒")

    def test_strips_multiple_trailing_buttons(self):
        original = "今天的视频质量真棒 点赞 分享 举报"
        self.assertEqual(_clean_bilibili_comment_text(original), "今天的视频质量真棒")

    def test_strips_trailing_with_punctuation_separators(self):
        original = "今天的视频质量真棒|点赞|分享"
        self.assertEqual(_clean_bilibili_comment_text(original), "今天的视频质量真棒")


class BilibiliUiLeadingRunIsStrippedTests(unittest.TestCase):
    """Same protection at the START of the text — buttons rendered
    before the comment body."""

    def test_strips_single_leading_button(self):
        original = "举报 这个评论是在带节奏"
        self.assertEqual(_clean_bilibili_comment_text(original), "这个评论是在带节奏")

    def test_strips_multiple_leading_buttons(self):
        original = "举报 复制链接 加入黑名单 这个评论是在带节奏"
        self.assertEqual(_clean_bilibili_comment_text(original), "这个评论是在带节奏")


class BilibiliBothEndsStrippedTests(unittest.TestCase):
    def test_strips_both_leading_and_trailing_runs(self):
        original = "举报 复制链接 真正的评论内容 点赞 分享"
        self.assertEqual(_clean_bilibili_comment_text(original), "真正的评论内容")


class BilibiliPinnedBadgeStrippedTests(unittest.TestCase):
    """`置顶` (Pinned) is a leading-only badge Bilibili prepends to the
    OP's pinned comment. It must be stripped from the start, but the
    same word in a trailing position ("希望管理员置顶") is natural prose
    and must NOT be touched."""

    def test_pinned_badge_stripped_from_start(self):
        original = "置顶 喜欢的话请点点赞叭，有圆圆的东西就更好了"
        self.assertEqual(
            _clean_bilibili_comment_text(original),
            "喜欢的话请点点赞叭，有圆圆的东西就更好了",
        )

    def test_pinned_word_in_natural_sentence_at_end_is_preserved(self):
        # "请管理员置顶" is a real sentence asking for a pin. Treating
        # leading-only tokens as bidirectional would chop this to
        # "请管理员", losing the request entirely.
        original = "希望管理员置顶"
        self.assertEqual(_clean_bilibili_comment_text(original), original)

    def test_pinned_followed_by_other_leading_run_strips_both(self):
        original = "置顶 举报 真正的评论内容"
        self.assertEqual(_clean_bilibili_comment_text(original), "真正的评论内容")


if __name__ == "__main__":
    unittest.main()
