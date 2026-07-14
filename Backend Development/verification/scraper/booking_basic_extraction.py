from __future__ import annotations

import unittest

from Scraper.normal.platforms.booking_reviews_normal import scrape_booking_reviews_comments


BOOKING_HTML = """
<html>
  <body>
    <section>
      <div>Guest review summary Automated summary based on 1,012 reviews from the past 12 months.</div>
    </section>
    <div data-testid="review-card" data-review-id="rev-1">
      <div data-testid="reviewer-name">Kristina</div>
      <div data-testid="reviewer-country">United Kingdom</div>
      <div>Standard Double or Twin Room</div>
      <div>3 nights · March 2026</div>
      <div>Couple</div>
      <div>Reviewed: 31 March 2026</div>
      <div data-testid="review-title">Friendly place in Prague</div>
      <div data-testid="review-positive-text">Good location and welcoming staff.</div>
      <div data-testid="review-negative-text">No complaints.</div>
      <div data-testid="review-score">9.0</div>
      <div>Read more</div>
    </div>
    <div data-testid="review-card" data-review-id="rev-2">
      <div data-testid="reviewer-name">Patricia</div>
      <div data-testid="reviewer-country">Ireland</div>
      <div>Economy Double or Twin Room</div>
      <div>4 nights · March 2026</div>
      <div>Couple</div>
      <div>Reviewed: 31 March 2026</div>
      <div data-testid="review-title">Exceptional</div>
      <div data-testid="review-text">Staff were very pleasant and helpful. Facilities were excellent.</div>
      <div data-testid="review-score">10</div>
    </div>
    <script>
      (function () { document.addEventListener('click', function(e) { console.log('ot-preference'); }); })();
    </script>
  </body>
</html>
"""


class BookingBasicExtractionChecks(unittest.TestCase):
    def test_scrape_booking_reviews_extracts_real_review_cards(self):
        items = scrape_booking_reviews_comments(BOOKING_HTML, max_comments=10)

        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].user["display_name"], "Kristina")
        self.assertEqual(items[0].user["country"], "United Kingdom")
        self.assertEqual(items[0].metadata["platform"], "BookingReviews")
        self.assertEqual(items[0].metadata["rating"], 9.0)
        self.assertIn("Friendly place in Prague", items[0].text)
        self.assertIn("Good location and welcoming staff.", items[0].text)
        self.assertNotIn("Read more", items[0].text)

    def test_scrape_booking_reviews_ignores_summary_and_script_noise(self):
        items = scrape_booking_reviews_comments(BOOKING_HTML, max_comments=10)
        combined = " ".join(item.text for item in items)

        self.assertNotIn("Guest review summary", combined)
        self.assertNotIn("document.addEventListener", combined)


if __name__ == "__main__":
    unittest.main()
