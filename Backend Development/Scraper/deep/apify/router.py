"""URL → Apify route resolver for the deep pipeline.

Inspects an incoming page URL's host + path and returns the
:class:`ApifyRoute` that the deep scraper should call. The route is
a thin TypedDict carrying the platform name, the env-var that holds
the task slug (always ``APIFY_TASK_ROUTER`` for the specialized
flow), and the matcher string (logged for debugging only). When no
specialized route matches, callers fall back to local Playwright.
"""

from __future__ import annotations

from typing import TypedDict
from urllib.parse import urlparse


class ApifyRoute(TypedDict):
    mode: str
    platform: str
    task_env: str
    matcher: str


def _normalize_host(host: str | None) -> str:
    return (host or "").strip().lower()


def _normalize_path(path: str | None) -> str:
    return (path or "").strip().lower()


def _build_route(
    platform: str,
    task_env: str,
    matcher: str,
    mode: str = "apify_specialized_task",
) -> ApifyRoute:
    return {
        "mode": mode,
        "platform": platform,
        "task_env": task_env,
        "matcher": matcher,
    }


def route_url_to_strategy(url: str) -> dict | None:
    parsed = urlparse(url)
    host = _normalize_host(parsed.netloc)
    path = _normalize_path(parsed.path)

    if not host:
        return None

    if host == "youtu.be" or host.endswith(".youtu.be"):
        return _build_route("YouTube", "APIFY_TASK_ROUTER", "host:youtu.be")

    if host == "youtube.com" or host.endswith(".youtube.com"):
        return _build_route("YouTube", "APIFY_TASK_ROUTER", "host:youtube.com")

    if host == "reddit.com" or host.endswith(".reddit.com"):
        return _build_route("Reddit", "APIFY_TASK_ROUTER", "host:reddit.com")

    # Cloud router migrated x.com / twitter.com from the legacy generic-X
    # actor (tweetsDesired / replies / conversation / startUrls input shape)
    # to the dedicated `data-slayer~twitter-comments` actor, which expects
    # only {tweetId, maxPages}. Routing as platform=TwitterComments lines
    # the client up with the cloud router's new dispatch key. Mobile
    # twitter.com and nitter mirrors all resolve through extract_tweet_id
    # downstream — they don't need their own route entries.
    if host == "x.com" or host.endswith(".x.com"):
        return _build_route("TwitterComments", "APIFY_TASK_ROUTER", "host:x.com")

    if host == "twitter.com" or host.endswith(".twitter.com"):
        return _build_route("TwitterComments", "APIFY_TASK_ROUTER", "host:twitter.com")

    if host == "mobile.twitter.com" or host.endswith(".mobile.twitter.com"):
        return _build_route("TwitterComments", "APIFY_TASK_ROUTER", "host:mobile.twitter.com")

    if "amazon." in host:
        return _build_route("AmazonReviews", "APIFY_TASK_ROUTER", "host:amazon.*")

    if host == "bestbuy.com" or host.endswith(".bestbuy.com"):
        return _build_route("BestBuy", "APIFY_TASK_ROUTER", "host:bestbuy.com")

    if (host == "google.com" or host.endswith(".google.com")) and path.startswith("/maps"):
        return _build_route("GoogleReviews", "APIFY_TASK_ROUTER", "host:google.com + path:/maps")

    if host.startswith("maps.google.") or ".maps.google." in host:
        return _build_route("GoogleReviews", "APIFY_TASK_ROUTER", "host:maps.google.*")

    if host == "play.google.com":
        return _build_route("GooglePlayReviews", "APIFY_TASK_ROUTER", "host:play.google.com")

    if host == "tiktok.com" or host.endswith(".tiktok.com"):
        return _build_route("TikTok", "APIFY_TASK_ROUTER", "host:tiktok.com")
    
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        return _build_route("LinkedIn", "APIFY_TASK_ROUTER", "host:linkedin.com")

    if host == "booking.com" or host.endswith(".booking.com"):
        return _build_route("BookingReviews", "APIFY_TASK_ROUTER", "booking", mode="direct")

    if host == "facebook.com" or host.endswith(".facebook.com"):
        return _build_route("FacebookComments", "APIFY_TASK_ROUTER", "host:facebook.*")

    if host == "instagram.com" or host.endswith(".instagram.com"):
        return _build_route("InstagramComments", "APIFY_TASK_ROUTER", "host:instagram.com")

    if host == "agoda.com" or host.endswith(".agoda.com"):
        return _build_route("AgodaReviews", "APIFY_TASK_ROUTER", "host:agoda.com")

    if host == "trustpilot.com" or host.endswith(".trustpilot.com"):
        return _build_route("TrustpilotReviews", "APIFY_TASK_ROUTER", "host:trustpilot.com")

    if host == "yelp.com" or host.endswith(".yelp.com"):
        return _build_route("YelpReviews", "APIFY_TASK_ROUTER", "host:yelp.com")

    if host == "walmart.com" or host.endswith(".walmart.com"):
        return _build_route("WalmartReviews", "APIFY_TASK_ROUTER", "host:walmart.com")

    if "ebay." in host:
        return _build_route("EbayReviews", "APIFY_TASK_ROUTER", "host:ebay.*")

    if "tripadvisor." in host:
        return _build_route("TripadvisorReviews", "APIFY_TASK_ROUTER", "host:tripadvisor.*")

    if host == "apps.apple.com" or host == "itunes.apple.com":
        return _build_route("AppStoreReviews", "APIFY_TASK_ROUTER", "host:apps.apple.com")

    if host == "store.steampowered.com" or host.endswith(".steampowered.com"):
        return _build_route("SteamReviews", "APIFY_TASK_ROUTER", "host:steampowered.com")

    if host == "steamcommunity.com" or host.endswith(".steamcommunity.com"):
        return _build_route("SteamReviews", "APIFY_TASK_ROUTER", "host:steamcommunity.com")

    return None
