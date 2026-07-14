"""
Verify the shared content-noise primitives.

These primitives back every platform's promoted/boundary detection. A
regression here would silently degrade detection across X, and any
future LinkedIn/FB/IG migration. Tests pin both the happy paths and the
guards that prevent false positives:

  - Word-boundary tokenization (substring 'ad' in 'broadcast' must not
    match)
  - Length caps (long descriptive aria-labels and prose-y boundary text
    must not match)
  - Hook composition (first match wins, exceptions are isolated)
"""

from __future__ import annotations

import re
import unittest

from bs4 import BeautifulSoup, Tag

from Scraper.utils.content_noise import (
    NoiseDetector,
    NoiseSignal,
    PROMOTED_LABEL_WORDS,
    PROMOTIONAL_COPY_TROPES,
    aria_label_hook,
    boundary_phrase_hook,
    label_word_hook,
    promotional_copy_hook,
    testid_presence_hook,
)


def _parse(html: str) -> Tag:
    return BeautifulSoup(html, "html.parser")


class LabelWordHookTests(unittest.TestCase):
    def test_matches_when_slot_text_contains_vocabulary_word(self):
        hook = label_word_hook(
            selector="[data-testid='socialContext']",
            words=PROMOTED_LABEL_WORDS,
            kind="promoted",
        )
        soup = _parse("""
            <div>
              <div data-testid="socialContext"><span>Promoted</span></div>
            </div>
        """)
        signal = hook(soup.select_one("div"))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.kind, "promoted")
        self.assertIn("Promoted", signal.matched_text)

    def test_does_not_match_when_slot_text_is_pinned(self):
        # Same socialContext slot is reused for "Pinned" — the
        # vocabulary intersection must come up empty.
        hook = label_word_hook(
            selector="[data-testid='socialContext']",
            words=PROMOTED_LABEL_WORDS,
            kind="promoted",
        )
        soup = _parse("""
            <div>
              <div data-testid="socialContext"><span>Pinned</span></div>
            </div>
        """)
        self.assertIsNone(hook(soup.select_one("div")))

    def test_does_not_match_substring_inside_unrelated_word(self):
        # "ad" appears inside "broadcast" — substring matching would
        # falsely flag this; tokenization protects against it.
        hook = label_word_hook(
            selector="span",
            words=PROMOTED_LABEL_WORDS,
            kind="promoted",
        )
        soup = _parse("""
            <div><span>Best podcast about broadcasting</span></div>
        """)
        self.assertIsNone(hook(soup.select_one("div")))

    def test_length_cap_rejects_long_text(self):
        hook = label_word_hook(
            selector="span",
            words=PROMOTED_LABEL_WORDS,
            kind="promoted",
            text_max_length=20,
        )
        soup = _parse("""
            <div><span>This is a very long sentence that mentions promoted in passing.</span></div>
        """)
        self.assertIsNone(hook(soup.select_one("div")))

    def test_returns_none_when_selector_does_not_match(self):
        hook = label_word_hook(
            selector="[data-testid='nonexistent']",
            words=PROMOTED_LABEL_WORDS,
            kind="promoted",
        )
        soup = _parse("<div><span>Promoted</span></div>")
        self.assertIsNone(hook(soup.select_one("div")))


class TestidPresenceHookTests(unittest.TestCase):
    def test_matches_on_presence(self):
        hook = testid_presence_hook(
            selector="[data-testid*='promoted' i]",
            kind="promoted",
        )
        soup = _parse("""<div><span data-testid="promotedIndicator">$</span></div>""")
        signal = hook(soup.select_one("div"))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.kind, "promoted")

    def test_returns_none_when_absent(self):
        hook = testid_presence_hook(
            selector="[data-testid*='promoted' i]",
            kind="promoted",
        )
        soup = _parse("<div><span data-testid='something_else'></span></div>")
        self.assertIsNone(hook(soup.select_one("div")))


class AriaLabelHookTests(unittest.TestCase):
    def test_matches_on_short_aria_label(self):
        hook = aria_label_hook(words=PROMOTED_LABEL_WORDS, kind="promoted", max_length=32)
        soup = _parse("""<div><svg aria-label="Promoted"></svg></div>""")
        signal = hook(soup.select_one("div"))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.matched_text, "Promoted")

    def test_length_cap_protects_against_long_descriptive_label(self):
        # Long aria-label that *contains* "sponsored" but in an unrelated
        # menu-action sense. The cap is the safety net — tokenization
        # alone wouldn't save us here.
        hook = aria_label_hook(words=PROMOTED_LABEL_WORDS, kind="promoted", max_length=32)
        soup = _parse(
            "<div><button aria-label='Block account that posted this sponsored content menu item'>"
            "More</button></div>"
        )
        self.assertIsNone(hook(soup.select_one("div")))

    def test_skips_empty_aria_labels(self):
        hook = aria_label_hook(words=PROMOTED_LABEL_WORDS, kind="promoted")
        soup = _parse("<div><svg aria-label=''></svg></div>")
        self.assertIsNone(hook(soup.select_one("div")))


class BoundaryPhraseHookTests(unittest.TestCase):
    PATTERNS = [
        re.compile(r"\bdiscover\s+more\b", re.IGNORECASE),
        re.compile(r"\byou\s+might\s+like\b", re.IGNORECASE),
    ]

    def _hook(self):
        return boundary_phrase_hook(
            article_selector="article[data-testid='tweet']",
            phrase_patterns=self.PATTERNS,
        )

    def test_matches_short_divider_with_phrase(self):
        soup = _parse("""<div><h2>Discover more</h2></div>""")
        signal = self._hook()(soup.select_one("div"))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.kind, "boundary")

    def test_does_not_match_when_article_is_inside(self):
        # Even if text matches, presence of an article means this is a
        # tweet cell, not a section divider.
        soup = _parse("""
            <div>
              <article data-testid="tweet"><span>Discover more about Yumemi-chan today.</span></article>
            </div>
        """)
        self.assertIsNone(self._hook()(soup.select_one("div")))

    def test_does_not_match_long_prose_text(self):
        # 80-char default cap — anything longer is real content, not a
        # banner divider.
        soup = _parse("""
            <div>
              <p>This is a long paragraph about discover more features that does not represent a divider boundary at all.</p>
            </div>
        """)
        self.assertIsNone(self._hook()(soup.select_one("div")))


class NoiseDetectorTests(unittest.TestCase):
    def test_first_matching_hook_wins(self):
        order: list[str] = []

        def first(_) -> NoiseSignal | None:
            order.append("first")
            return None

        def second(_) -> NoiseSignal | None:
            order.append("second")
            return NoiseSignal(kind="x", source="second", matched_text="hit")

        def third(_) -> NoiseSignal | None:
            order.append("third")
            return NoiseSignal(kind="x", source="third", matched_text="should-not-be-hit")

        detector = NoiseDetector([first, second, third])
        signal = detector.detect(_parse("<div></div>").select_one("div"))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.source, "second")
        # third must never run — first-match-wins short-circuit.
        self.assertEqual(order, ["first", "second"])

    def test_buggy_hook_is_isolated_and_pipeline_continues(self):
        def explosive(_) -> NoiseSignal | None:
            raise RuntimeError("simulated hook bug")

        def good(_) -> NoiseSignal | None:
            return NoiseSignal(kind="x", source="good", matched_text="hit")

        detector = NoiseDetector([explosive, good])
        signal = detector.detect(_parse("<div></div>").select_one("div"))
        # Buggy hook didn't take down the pipeline — `good` still ran.
        self.assertIsNotNone(signal)
        self.assertEqual(signal.source, "good")

    def test_returns_none_when_no_hook_matches(self):
        detector = NoiseDetector([lambda _: None, lambda _: None])
        self.assertIsNone(detector.detect(_parse("<div></div>").select_one("div")))

    def test_returns_none_for_non_tag_input(self):
        detector = NoiseDetector([lambda _: NoiseSignal(kind="x", source="y", matched_text="z")])
        # Defensive guard — pipeline should not invoke hooks on a None
        # or NavigableString accidentally passed in.
        self.assertIsNone(detector.detect(None))


class PromotionalCopyHookTests(unittest.TestCase):
    """Catches organic shill text — accounts pitching products in reply
    timelines without any platform-issued ad label. The Avenor case is
    the canonical real-world fixture; everything else verifies the
    safety nets that keep the threshold from false-positiving genuine
    enthusiastic prose.
    """

    AVENOR_TEXT = (
        "Avenor — the most powerful AI agent you'll ever use, installed in "
        "one click. From planning your day and handling everyday tasks to "
        "generating photos and videos, it does it all in one place."
    )

    def _hook(self, *, min_matches: int = 3, text_selector: str | None = None):
        return promotional_copy_hook(
            kind="promoted",
            min_matches=min_matches,
            text_selector=text_selector,
        )

    def test_flags_avenor_real_world_shill_copy(self):
        soup = _parse(f"""
            <div>
              <div data-testid="tweetText">{self.AVENOR_TEXT}</div>
            </div>
        """)
        signal = self._hook(text_selector="[data-testid='tweetText']")(
            soup.select_one("div")
        )
        self.assertIsNotNone(signal)
        self.assertEqual(signal.kind, "promoted")
        # The matched_text concatenation should include several distinct
        # tropes — pin presence of the most diagnostic one to make
        # regressions easy to spot.
        self.assertIn("ever", signal.matched_text.lower())

    def test_does_not_flag_single_trope_in_natural_prose(self):
        # One superlative — common in genuine enthusiastic comments.
        # The threshold of 3 is what saves us here.
        soup = _parse("""
            <div>
              <div data-testid="tweetText">Best mobile app I've ever used for journaling, honestly.</div>
            </div>
        """)
        self.assertIsNone(
            self._hook(text_selector="[data-testid='tweetText']")(soup.select_one("div"))
        )

    def test_does_not_flag_two_tropes_below_threshold(self):
        # Two tropes — still below default min_matches=3. A real review
        # might stack two superlatives; we err on the side of keeping
        # those rather than dropping them. Tropes hit:
        #   1. "the best"   → superlative pattern
        #   2. "ever used"  → ever-amplifier pattern
        soup = _parse("""
            <div>
              <div data-testid="tweetText">The best app I've ever used for taking notes during meetings.</div>
            </div>
        """)
        self.assertIsNone(
            self._hook(text_selector="[data-testid='tweetText']")(soup.select_one("div"))
        )

    def test_flags_when_three_tropes_stack(self):
        # Once 3 tropes hit, even a relatively short copy fires.
        soup = _parse("""
            <div>
              <div data-testid="tweetText">
                The fastest, most revolutionary app you'll ever use. Sign up for free trial today!
              </div>
            </div>
        """)
        signal = self._hook(text_selector="[data-testid='tweetText']")(soup.select_one("div"))
        self.assertIsNotNone(signal)

    def test_returns_none_when_text_selector_does_not_match(self):
        soup = _parse(f"""
            <div>
              <p>{self.AVENOR_TEXT}</p>
            </div>
        """)
        # text_selector points at a node that doesn't exist in this DOM.
        self.assertIsNone(
            self._hook(text_selector="[data-testid='tweetText']")(soup.select_one("div"))
        )

    def test_falls_back_to_full_element_text_when_no_selector(self):
        soup = _parse(f"""<div><p>{self.AVENOR_TEXT}</p></div>""")
        self.assertIsNotNone(self._hook(text_selector=None)(soup.select_one("div")))

    def test_min_matches_threshold_is_tunable(self):
        # Pin both directions of the threshold contract on one prose
        # sample: with 2 tropes ("the best" + "ever used"), the strict
        # default rejects but a relaxed threshold accepts. Earlier
        # tests already pin the default — this one pins the knob.
        soup = _parse("""
            <div>
              <div data-testid="tweetText">The best app I've ever used for taking notes during meetings.</div>
            </div>
        """)
        element = soup.select_one("div")

        strict = self._hook(min_matches=3, text_selector="[data-testid='tweetText']")(element)
        self.assertIsNone(strict)

        relaxed = self._hook(min_matches=2, text_selector="[data-testid='tweetText']")(element)
        self.assertIsNotNone(relaxed)

    def test_custom_pattern_list_replaces_default(self):
        marker_only = [re.compile(r"\bmarker\b", re.IGNORECASE)]
        hook = promotional_copy_hook(
            patterns=marker_only,
            kind="promoted",
            min_matches=1,
            text_selector="[data-testid='tweetText']",
        )
        soup = _parse("""<div><div data-testid="tweetText">Has the marker word.</div></div>""")
        signal = hook(soup.select_one("div"))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.matched_text, "marker")

    def test_promotional_copy_tropes_default_is_non_empty(self):
        # A future cleanup that accidentally empties the default list
        # would silently disable every caller — pin a reasonable lower
        # bound so it doesn't slip through.
        self.assertGreaterEqual(len(PROMOTIONAL_COPY_TROPES), 12)


class PromotionalCopySoftNarrativeShillTests(unittest.TestCase):
    """The Avenor case (loud CTAs / superlatives) is the *easy* shill
    style. The RELAY case is the harder one: aspirational narrative
    voice without explicit superlatives, CTAs, or "free trial". These
    tests pin coverage of that style and the safety nets that prevent
    real product discussions from tripping the threshold.
    """

    RELAY_TEXT = (
        "Your devices should feel connected. RELAY lets you move "
        "between screens, files, and workflows more naturally — "
        "without cables or interruptions."
    )

    def _hook(self):
        return promotional_copy_hook(
            text_selector="[data-testid='tweetText']",
            kind="promoted",
            min_matches=3,
        )

    def test_flags_relay_narrative_shill(self):
        soup = _parse(f"""
            <div>
              <div data-testid="tweetText">{self.RELAY_TEXT}</div>
            </div>
        """)
        signal = self._hook()(soup.select_one("div"))
        self.assertIsNotNone(signal)
        # The brand-CAPS-verb combo is the most diagnostic of the
        # narrative-style tropes — pin its presence so a future
        # refactor that drops it gets caught here.
        self.assertIn("RELAY", signal.matched_text)

    def test_does_not_flag_single_capability_phrase(self):
        # Real review prose can legitimately use "lets you" once; a
        # single capability framing must not flag.
        soup = _parse("""
            <div>
              <div data-testid="tweetText">This update lets you do things faster, which is nice.</div>
            </div>
        """)
        self.assertIsNone(self._hook()(soup.select_one("div")))

    def test_does_not_flag_real_complaint_using_without_or(self):
        # "without warning or notice" is a real complaint phrase; the
        # pattern alone shouldn't drag a real comment into shill territory.
        soup = _parse("""
            <div>
              <div data-testid="tweetText">The app crashes without warning or any notice from the dev.</div>
            </div>
        """)
        self.assertIsNone(self._hook()(soup.select_one("div")))

    def test_caps_brand_pattern_requires_all_caps(self):
        # Mixed-case product names ("Apple lets you...", "iPhone delivers
        # ...") must not match the brand-verb pattern. ALL-CAPS-only
        # restriction is what keeps the pattern from false-positiving
        # ordinary capitalized words.
        soup = _parse("""
            <div>
              <div data-testid="tweetText">
                Apple lets you sync between devices, but iCloud delivers patchy uptime sometimes.
              </div>
            </div>
        """)
        # 1 match: generic "lets you" pattern. The all-caps brand-verb
        # pattern doesn't fire (Apple/iCloud are mixed case). Below
        # threshold of 3 → no signal.
        self.assertIsNone(self._hook()(soup.select_one("div")))

    def test_short_caps_acronym_does_not_match_brand_verb(self):
        # 3-letter acronyms (API, CSS, SDK) appear in real software
        # discussion and shouldn't trip the brand-verb pattern. Hook
        # requires ≥4 caps before the verb.
        soup = _parse("""
            <div>
              <div data-testid="tweetText">
                The API helps you query the database, and CSS makes layouts simple.
              </div>
            </div>
        """)
        # Both "API helps" and "CSS makes" are 3-char prefixes — neither
        # matches the brand-CAPS-verb pattern. Two generic capability
        # tropes only.
        self.assertIsNone(self._hook()(soup.select_one("div")))


class PromotedVocabularyTests(unittest.TestCase):
    def test_promoted_vocabulary_is_lowercase_only(self):
        # Vocabulary must be lowercase because tokenizer always lowers
        # before intersecting.
        for word in PROMOTED_LABEL_WORDS:
            self.assertEqual(word, word.lower())

    def test_expected_vocabulary_words_present(self):
        # Pin the surface so a future cleanup that drops one of these
        # silently doesn't go unnoticed in production until an ad slips
        # through.
        for word in ("promoted", "sponsored", "ad"):
            self.assertIn(word, PROMOTED_LABEL_WORDS)


if __name__ == "__main__":
    unittest.main()
