from __future__ import annotations

import unittest

from Scraper.utils.comment_cleaner import sanitize_comment_dicts_for_llm


class CommentCleanerUiCtaTests(unittest.TestCase):
    def test_strips_trailing_read_more_from_review_text(self):
        comments = sanitize_comment_dicts_for_llm(
            [
                {
                    "text": "Works well and looks great. Keep in mind you'll need to purchase a 45W charger separately, but it does come with a USBC cable. No issues with a Pixel 10 Read more",
                    "author": "Alex",
                    "likes": 2,
                    "metadata": {},
                }
            ]
        )

        self.assertEqual(len(comments), 1)
        self.assertTrue(comments[0]["text"].endswith("Pixel 10"))
        self.assertNotIn("Read more", comments[0]["text"])

    def test_keeps_read_more_when_it_is_part_of_the_sentence(self):
        comments = sanitize_comment_dicts_for_llm(
            [
                {
                    "text": "I read more reviews before buying and this charger still worked well.",
                    "author": "Sam",
                    "likes": 1,
                    "metadata": {},
                }
            ]
        )

        self.assertEqual(len(comments), 1)
        self.assertIn("read more reviews", comments[0]["text"])


if __name__ == "__main__":
    unittest.main()
