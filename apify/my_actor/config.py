"""Configuration for the Comment Router Apify Actor.

This module centralizes:

- Downstream Actor IDs per platform (usually third-party scrapers).
- Routing/normalization constants (e.g., expected hosts per platform).
- Small helper(s) like :func:`normalize_platform_name` to keep platform naming
  consistent across upstream callers.

The goal is to keep all platform-specific knobs in one place so that
`my_actor/main.py` and the fetchers remain mostly data-driven.
"""

from dataclasses import dataclass


# Updated actor IDs
YOUTUBE_ACTOR_ID = "streamers~youtube-comments-scraper"
REDDIT_ACTOR_ID = "clearpath~reddit-post-comments-bulk-scraper"
AMAZON_ACTOR_ID = "axesso_data~amazon-reviews-scraper"
GOOGLE_MAPS_ACTOR_ID = "compass~Google-Maps-Reviews-Scraper"
TIKTOK_ACTOR_ID = "apidojo~tiktok-comments-scraper"
GOOGLE_PLAY_ACTOR_ID = "thewolves~google-play-reviews-scraper"
BESTBUY_ACTOR_ID = "getdataforme~bestbuy-reviews-spider"
BOOKING_ACTOR_ID = "voyager~booking-reviews-scraper"
LINKEDIN_POST_COMMENTS_ACTOR_ID = "harvestapi~linkedin-post-comments"
INSTAGRAM_COMMENTS_ACTOR_ID = "apify~instagram-comment-scraper"
AGODA_REVIEWS_ACTOR_ID = "knagymate~fast-agoda-reviews-scraper"
FACEBOOK_COMMENTS_ACTOR_ID = "apify~facebook-comments-scraper"
TWITTER_COMMENTS_ACTOR_ID = "data-slayer~twitter-comments"


YOUTUBE_MIN_COMMENTS = 5
IDENTITY_MAP_FUNCTION = "(object) => { return {...object} }"

# Amazon review pages usually contain around 10 reviews.
AMAZON_REVIEWS_PER_PAGE_ESTIMATE = 10

# Axesso Amazon Reviews Scraper uses maxPages.
AMAZON_MAX_PAGES_PER_PRODUCT = 50

# Twitter/X reply pages typically contain ~20 replies. Used to convert a
# user-supplied max_comments into the data-slayer/twitter-comments maxPages.
TWITTER_REPLIES_PER_PAGE_ESTIMATE = 20

# Hard cap for data-slayer/twitter-comments maxPages.
TWITTER_MAX_PAGES = 50


# Expected hosts for each platform. Used by main._warn_stale_router_fields to
# detect when a request carries a URL whose host does not match the chosen
# platform — a strong signal that the upstream Apify task input still has
# stale saved-default values from a previous platform's smoke test.
#
# AmazonReviews has many TLDs, so it is matched separately by host.startswith
# checks rather than fixed strings.
PLATFORM_EXPECTED_HOSTS: dict[str, frozenset[str]] = {
    "YouTube": frozenset({"youtube.com", "youtu.be", "m.youtube.com", "music.youtube.com"}),
    "Reddit": frozenset({"reddit.com", "old.reddit.com", "redd.it", "np.reddit.com"}),
    "GoogleReviews": frozenset({"google.com", "maps.google.com", "google.co"}),
    "TikTok": frozenset({"tiktok.com", "vm.tiktok.com", "vt.tiktok.com", "m.tiktok.com"}),
    "GooglePlayReviews": frozenset({"play.google.com"}),
    "BestBuyReviews": frozenset({"bestbuy.com"}),
    "BookingReviews": frozenset({"booking.com", "secure.booking.com"}),
    "LinkedInPostComments": frozenset({"linkedin.com"}),
    "FacebookComments": frozenset({"facebook.com", "fb.com", "m.facebook.com", "web.facebook.com"}),
    "InstagramComments": frozenset({"instagram.com"}),
    "AgodaReviews": frozenset({"agoda.com"}),
    "TwitterComments": frozenset({"twitter.com", "x.com", "mobile.twitter.com"}),
}

# Hard wall-clock cap for any single downstream Actor run.
# When exceeded, router aborts the downstream and emits a `_router_error`
# sentinel (Reddit fetcher path) so the backend can surface a friendly
# timeout card. Raised from 180s to 360s to fit the crawlerbros Reddit
# scraper's typical 3-4 min runtime on medium-large threads — the
# sentinel still fires on truly oversized threads (~6+ min) where local
# fallback would also fail.
DOWNSTREAM_HARD_TIMEOUT_SECONDS = 360

# How often to poll downstream run status while waiting for it to finish.
DOWNSTREAM_POLL_INTERVAL_SECONDS = 5


@dataclass(frozen=True)
class PlatformConfig:
    actor_id: str
    wait_seconds: int = 300


PLATFORM_CONFIGS = {
    "YouTube": PlatformConfig(actor_id=YOUTUBE_ACTOR_ID, wait_seconds=300),
    "Reddit": PlatformConfig(actor_id=REDDIT_ACTOR_ID, wait_seconds=300),
    "AmazonReviews": PlatformConfig(actor_id=AMAZON_ACTOR_ID, wait_seconds=300),
    "GoogleReviews": PlatformConfig(actor_id=GOOGLE_MAPS_ACTOR_ID, wait_seconds=300),
    "TikTok": PlatformConfig(actor_id=TIKTOK_ACTOR_ID, wait_seconds=300),
    "GooglePlayReviews": PlatformConfig(actor_id=GOOGLE_PLAY_ACTOR_ID, wait_seconds=300),
    "BestBuyReviews": PlatformConfig(actor_id=BESTBUY_ACTOR_ID, wait_seconds=300),
    "BookingReviews": PlatformConfig(actor_id=BOOKING_ACTOR_ID, wait_seconds=300),
    "LinkedInPostComments": PlatformConfig(
        actor_id=LINKEDIN_POST_COMMENTS_ACTOR_ID,
        wait_seconds=300),
    "FacebookComments": PlatformConfig(
        actor_id=FACEBOOK_COMMENTS_ACTOR_ID,
        wait_seconds=300),
    "InstagramComments": PlatformConfig(
    actor_id=INSTAGRAM_COMMENTS_ACTOR_ID,
    wait_seconds=300),
    "AgodaReviews": PlatformConfig(
    actor_id=AGODA_REVIEWS_ACTOR_ID,
    wait_seconds=300),
    "TwitterComments": PlatformConfig(
        actor_id=TWITTER_COMMENTS_ACTOR_ID,
        wait_seconds=300),
}


def normalize_platform_name(platform: str) -> str:
    """Normalize upstream platform strings to the router's canonical names.

    The router expects keys that match the keys of :data:`PLATFORM_CONFIGS` and
    :data:`PLATFORM_EXPECTED_HOSTS`.
    """
    p = (platform or "").strip().lower()

    if p == "youtube":
        return "YouTube"

    if p == "reddit":
        return "Reddit"

    if p in {"amazon", "amazonreviews", "amazon_reviews"}:
        return "AmazonReviews"

    if p in {"google", "googlereviews", "google_reviews", "googlemaps", "google_maps"}:
        return "GoogleReviews"

    if p in {"tiktok", "tik_tok"}:
        return "TikTok"

    if p in {"googleplay", "google_play", "googleplayreviews", "google_play_reviews"}:
        return "GooglePlayReviews"

    if p in {"bestbuy", "best_buy", "bestbuyreviews", "best_buy_reviews"}:
        return "BestBuyReviews"

    if p in {"booking", "bookingreviews", "booking_reviews", "bookingcom", "booking_com"}:
        return "BookingReviews"

    if p in {
        "linkedin",
        "linkedincomments",
        "linkedin_comments",
        "linkedinpostcomments",
        "linkedin_post_comments",
        "linkedin-post-comments",
        "linkedin_post_comments_scraper",
        "linkedincommentscraper",
    }:
        return "LinkedInPostComments"

    if p in {
        "facebook",
        "facebookcomments",
        "facebook_comments",
        "facebookpostcomments",
        "facebook_post_comments",
        "facebook-comments",
        "facebook_comments_scraper",
        "facebookcommentsscraper",
    }:
        return "FacebookComments"
    if p in {
        "instagram",
        "instagramcomments",
        "instagram_comments",
        "instagramcomment",
        "instagram_comment",
        "instagram-comment-scraper",
        "instagram_comments_scraper",
        "ins",
        "ig",
    }:
        return "InstagramComments"
    if p in {
        "agoda",
        "agodareviews",
        "agoda_reviews",
        "agoda-review",
        "agoda-reviews",
        "agoda_reviews_scraper",
        "fast_agoda_reviews_scraper",
        "fast-agoda-reviews-scraper",
    }:
        return "AgodaReviews"
    if p in {
        "twitter",
        "x",
        "twittercomments",
        "twitter_comments",
        "twitter-comments",
        "xcomments",
        "x_comments",
        "x-comments",
        "tweet",
        "tweets",
        "twitter_comments_scraper",
        "twittercommentsscraper",
        "data_slayer_twitter_comments",
        "data-slayer-twitter-comments",
    }:
        return "TwitterComments"
    return platform or "Unknown"