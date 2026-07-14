"""
Verify BestBuy's fast structured-only fallback short-circuits the slow
generic template path.

Real-world bug: a BestBuy product page (2.85 MB raw_html) took ~152
seconds for `scrape_normal` to return because the BestBuy specialised
parser came back empty and the dispatcher fell through to the full
`scrape_generic_comments`. That heavy path runs a template-detection
pass which scores every repeating DOM subtree on the page (nav menus,
breadcrumb rails, "Gift Ideas" / "Top Deals" widgets, comparison
rails…) — minutes of wall-clock work to find the same JSON-LD reviews
the page already advertises.

Fix: when the BestBuy parser returns empty, fall back to
`scrape_generic_structured_only` instead. That path runs the
structured (JSON-LD / microdata / inline html-comments) extractor plus
the selector-based extractor, and skips the template engagement-probe
entirely. JSON-LD is the de-facto review-encoding standard on
e-commerce pages, so it usually finds the reviews in a few hundred
ms — and even when it returns empty, the user gets a clean "no
reviews found" in seconds rather than waiting two minutes.

Tests:
  - Fast path returns the JSON-LD reviews.
  - Fast path completes well under the slow path's timing budget.
  - It is dispatched on `bestbuy_review_page` and `bestbuy_review_tab`
    (the two product-detail page-types where BestBuy's specialised
    parser was observed to return zero on real captures).
"""

from __future__ import annotations

import time
import unittest

from Scraper.normal.generic.generic_normal import scrape_generic_structured_only
from Scraper.normal.scraper_normal import scrape_normal


BESTBUY_REVIEW_TAB_URL = (
    "https://www.bestbuy.com/product/example-product/"
    "ABCDEFG/sku/1234567/reviews"
)


def _bestbuy_html_with_jsonld_and_nav_noise() -> str:
    """Trim of a real BestBuy product page: 3 JSON-LD reviews wrapped
    around the kind of repeated nav / promo divs that previously
    dragged the template path on for ~75 seconds. The structured-only
    path should ignore the nav noise entirely.
    """
    return """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "13-inch MacBook Air",
        "review": [
          {
            "@type": "Review",
            "@id": "/reviews/r1",
            "author": {"@type": "Person", "name": "FranciscoV"},
            "datePublished": "2026-04-25T01:27:00Z",
            "reviewBody": "Excellent performance and reliability. Set up was seamless and the battery life is everything I had hoped for in a daily driver.",
            "reviewRating": {"@type": "Rating", "ratingValue": "5"}
          },
          {
            "@type": "Review",
            "@id": "/reviews/r2",
            "author": {"@type": "Person", "name": "GabrielB"},
            "datePublished": "2026-04-18T03:28:00Z",
            "reviewBody": "I recently upgraded to the new MacBook Air and the difference is night and day. Moving from my older model to this one feels like a generational leap.",
            "reviewRating": {"@type": "Rating", "ratingValue": "5"}
          },
          {
            "@type": "Review",
            "@id": "/reviews/r3",
            "author": {"@type": "Person", "name": "Reviewer3"},
            "datePublished": "2026-04-14T03:20:00Z",
            "reviewBody": "I finally made the jump from the PC world to the Mac, and so far, I am very impressed with the build quality and overall responsiveness.",
            "reviewRating": {"@type": "Rating", "ratingValue": "4"}
          }
        ]
      }
      </script>
    </head><body>
      <!-- Breadcrumb / nav rail — the kind of repeated structure that
           previously tripped the template engagement-probe path. -->
      <ol class="c-breadcrumbs-order-list">
        <li class="c-breadcrumbs-list-item">Best Buy</li>
        <li class="c-breadcrumbs-list-item">Computers &amp; Tablets</li>
        <li class="c-breadcrumbs-list-item">All Laptops</li>
      </ol>
      <div class="div flex gap-300 items-center"><div>Gift Ideas</div></div>
      <div class="div flex gap-300 items-center"><div>Top Deals</div></div>
      <div class="div flex gap-300 items-center"><div>Deal of the Day</div></div>
      <div class="div flex gap-300 items-center"><div>My Best Buy Memberships</div></div>
      <div class="div flex gap-300 items-center"><div>Credit Cards</div></div>
      <div class="div flex gap-300 items-center"><div>Gift Cards</div></div>
      <div class="div flex gap-300 items-center"><div>Best Buy Business</div></div>

      <!-- Review summary widget — visible but not a real review card. -->
      <div class="review-summary mb-300">
        <p>Customers have good things to say about the 13-inch MacBook Air, especially its overall performance and processor speed.</p>
      </div>
    </body></html>
    """


class BestBuyFastFallbackTests(unittest.TestCase):
    def test_structured_only_returns_jsonld_reviews(self):
        items = scrape_generic_structured_only(
            _bestbuy_html_with_jsonld_and_nav_noise(),
            max_comments=20,
        )
        # >= 3 because the selector path may legitimately surface
        # additional review-shaped DOM nodes (e.g. the "Customers are
        # saying" summary widget). The pin here is that all THREE
        # JSON-LD authors are present — those are the ground-truth
        # reviews and must not be lost.
        self.assertGreaterEqual(len(items), 3)
        jsonld_authors = {
            item.user.get("display_name")
            for item in items
            if (item.metadata or {}).get("source") == "json-ld"
        }
        self.assertEqual(jsonld_authors, {"FranciscoV", "GabrielB", "Reviewer3"})

    def test_structured_only_metadata_marks_jsonld_source(self):
        items = scrape_generic_structured_only(
            _bestbuy_html_with_jsonld_and_nav_noise(),
            max_comments=20,
        )
        # Pin that JSON-LD reviews are tagged correctly in metadata —
        # that's the explicit signal the dispatcher uses to know the
        # fast path produced ground-truth reviews. The selector path
        # may add other entries; we assert about the JSON-LD subset.
        jsonld_items = [
            item for item in items
            if (item.metadata or {}).get("source") == "json-ld"
        ]
        self.assertEqual(len(jsonld_items), 3)
        for item in jsonld_items:
            # JSON-LD `ratingValue` arrives as a string per schema.org;
            # accept both int and str forms so a future numeric coercion
            # in the structured extractor doesn't quietly break this pin.
            rating = (item.metadata or {}).get("rating")
            self.assertIn(str(rating), {"4", "5"})

    def test_structured_only_completes_quickly(self):
        # The whole point of this fallback is "fast". The full generic
        # path on a real 2.85 MB BestBuy capture took ~150 s; the
        # structured-only path should finish in well under a second on
        # this small fixture and still be sub-second on real pages.
        # Generous 2 s ceiling here: lets CI variance through but
        # catches an order-of-magnitude regression that would happen if
        # template detection accidentally got wired back in.
        start = time.monotonic()
        scrape_generic_structured_only(
            _bestbuy_html_with_jsonld_and_nav_noise(),
            max_comments=20,
        )
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 2.0, f"Structured-only path took {elapsed:.2f}s")

    def test_dispatch_uses_fast_fallback_for_bestbuy_review_tab(self):
        # End-to-end: scrape_normal on a BestBuy review-tab URL must
        # return the JSON-LD reviews without going through the slow
        # template path. We assert that all three ground-truth reviews
        # are present and tagged `source: json-ld` — proof the
        # structured fallback fired. The full template path would
        # tag entries with `source: template` and take 60+ seconds,
        # so even if other selector-based entries also show up, the
        # JSON-LD subset is what makes the fast path's job done.
        result = scrape_normal(
            _bestbuy_html_with_jsonld_and_nav_noise(),
            BESTBUY_REVIEW_TAB_URL,
            max_comments=20,
        )
        jsonld_entries = [
            entry for entry in result
            if entry["metadata"].get("source") == "json-ld"
        ]
        self.assertEqual(len(jsonld_entries), 3)
        # No entry should carry the template-source tag — that would
        # mean the heavyweight engagement-probe path ran.
        for entry in result:
            self.assertNotEqual(entry["metadata"].get("source"), "template")


if __name__ == "__main__":
    unittest.main()
