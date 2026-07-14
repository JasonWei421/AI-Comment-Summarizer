"""Apify Cloud Actor entrypoint (Comment Router).

This module runs *on Apify Cloud* (or locally via ``apify run``). It is the
cloud-side companion to the backend's Apify integration code.

High-level flow:

1) Read Actor input (platform hint, URL(s), maxComments, etc.).
2) Sanitize the input to remove **stale task defaults**.
   - Apify Tasks merge saved default input with run overrides.
   - A previous smoke test can leave behind a mismatching `pageUrl`,
     `routeMatcher`, etc. that breaks routing.
3) Detect the canonical page URL for logging and mapper fallback.
4) Dispatch to a platform fetcher (see :mod:`my_actor.fetchers`).
5) Push normalized comment items to the default dataset.

The implementation is intentionally defensive because upstream inputs can be
inconsistent across platforms.
"""

from urllib.parse import urlparse

from apify import Actor

from .config import PLATFORM_EXPECTED_HOSTS, normalize_platform_name
from .fetchers import FETCHERS


# URL-bearing input keys we sanity-check against the chosen platform host.
# Anything stale from a previous task's saved default input usually lives in
# one of these, especially `pageUrl` / `url` / `directUrls` / `startUrls`.
_URL_BEARING_INPUT_KEYS: tuple[str, ...] = (
    "url",
    "pageUrl",
    "urls",
    "startUrls",
    "directUrls",
    "instagramUrls",
    "instagram_urls",
    "postUrls",
    "post_urls",
    "posts",
    "hotelUrl",
    "hotelUrls",
    "tweetUrl",
    "tweetUrls",
    "statusUrl",
)


def _iter_url_like_strings(value):
    """Walk arbitrarily-nested input value, yield URL-like strings."""
    if value is None:
        return

    if isinstance(value, str):
        if "/" in value or "." in value:
            yield value
        return

    if isinstance(value, list):
        for item in value:
            yield from _iter_url_like_strings(item)
        return

    if isinstance(value, dict):
        for inner in value.values():
            yield from _iter_url_like_strings(inner)


def _host_matches_platform(host: str, platform: str) -> bool:
    """Return True if ``host`` is plausible for the declared ``platform``.

    Detect "stale" Apify Task defaults.
    """
    host = (host or "").lower().lstrip(".")
    if not host:
        return True

    if platform == "AmazonReviews":
        # Many TLDs (amazon.com, amazon.com.au, amazon.co.uk, ...).
        clean = host
        for prefix in ("www.", "smile.", "m."):
            if clean.startswith(prefix):
                clean = clean[len(prefix):]
        return clean.startswith("amazon.")

    expected = PLATFORM_EXPECTED_HOSTS.get(platform)
    if not expected:
        # Unknown platform: do not flag — caller has already warned upstream.
        return True

    return any(host == e or host.endswith("." + e) for e in expected)


def _is_url_string_with_bad_host(text: str, platform: str) -> bool:
    """Return True only if text looks URL-like and its host mismatches platform."""
    text = (text or "").strip()
    if not text:
        return False

    # Must look URL-like (have a host) before host validation kicks in.
    has_scheme = "://" in text
    if not has_scheme and "." not in text:
        return False

    try:
        parsed = urlparse(text if has_scheme else f"https://{text}")
    except Exception:
        return False

    host = (parsed.netloc or "").lower()
    if not host:
        return False

    return not _host_matches_platform(host, platform)


def _bad_url_in_dict_item(item: dict, platform: str) -> str | None:
    """If a list-of-dicts entry like {"url": "..."} has a bad host, return that URL."""
    for key in ("url", "pageUrl", "hotelUrl", "postUrl", "tweetUrl"):
        candidate = item.get(key)
        if isinstance(candidate, str) and _is_url_string_with_bad_host(candidate, platform):
            return candidate
    return None


def _filter_stale_list(value: list, platform: str) -> tuple[list, list]:
    """Return (kept, removed) for a list-typed URL-bearing field."""
    kept: list = []
    removed: list = []

    for item in value:
        if isinstance(item, str):
            if _is_url_string_with_bad_host(item, platform):
                removed.append(item)
            else:
                kept.append(item)
        elif isinstance(item, dict):
            bad = _bad_url_in_dict_item(item, platform)
            if bad is not None:
                removed.append(bad)
            else:
                kept.append(item)
        else:
            kept.append(item)

    return kept, removed


def _sanitize_router_input(actor_input: dict, platform: str) -> None:
    """
    Identify + strip stale-default pollution in the upstream task input.

    Apify Tasks merge their saved default input with run-sync overrides, so a
    YouTube smoke test left behind {pageUrl: youtube.com/..., routeMatcher:
    youtube, routeMode: direct} can bleed through into a TwitterComments call.

    This function:
      1. Iterates all URL-bearing input keys (url, pageUrl, startUrls, ...).
      2. Drops scalar strings whose host does not match the chosen platform.
      3. Filters such items out of list-shaped values (handles list[str] and
         list[{"url": ...}] both).
      4. Pops dispatch-hint fields (`routeMatcher` / `routePlatform`) when
         they clearly name a different platform.
      5. Logs a single WARN listing what was stripped so an operator can go
         clear the saved task input in Apify Console.

    Mutates `actor_input` in place. The fetcher then sees a clean dict.
    """
    if platform == "Unknown":
        return
    if platform not in PLATFORM_EXPECTED_HOSTS and platform != "AmazonReviews":
        return

    stale: list[tuple[str, object]] = []

    for key in _URL_BEARING_INPUT_KEYS:
        if key not in actor_input:
            continue

        value = actor_input[key]

        if isinstance(value, str):
            if _is_url_string_with_bad_host(value, platform):
                stale.append((key, value))
                actor_input.pop(key, None)
            continue

        if isinstance(value, list):
            kept, removed = _filter_stale_list(value, platform)
            for bad in removed:
                stale.append((key, bad))

            if removed:
                if kept:
                    actor_input[key] = kept
                else:
                    actor_input.pop(key, None)
            continue

        # Dict-typed URL-bearing field is uncommon. Reject it only if it
        # carries a clearly-bad URL inside.
        if isinstance(value, dict):
            bad = _bad_url_in_dict_item(value, platform)
            if bad is not None:
                stale.append((key, bad))
                actor_input.pop(key, None)

    # Dispatch hints.
    route_matcher = str(actor_input.get("routeMatcher") or "").strip().lower()
    if route_matcher and route_matcher not in {"", "auto"}:
        # Heuristic: a sane routeMatcher should either name the platform or be
        # a host:* matcher. Anything else is likely stale.
        if (
            route_matcher not in platform.lower()
            and platform.lower() not in route_matcher
            and "host:" not in route_matcher
        ):
            stale.append(("routeMatcher", route_matcher))
            actor_input.pop("routeMatcher", None)

    route_platform = str(actor_input.get("routePlatform") or "").strip()
    if route_platform and route_platform != platform:
        stale.append(("routePlatform", route_platform))
        actor_input.pop("routePlatform", None)

    if stale:
        Actor.log.warning(
            f"[router] platform={platform}: stripped stale Apify task default "
            f"fields from input before dispatching to the fetcher: {stale}. "
            f"To stop this warning, clear the saved task input in Apify Console "
            f"(Tasks -> comment-router -> Input -> set body to {{}})."
        )


def _first_url_from_list(value):
    """Extract a "best guess" URL string from list/dict/scalar input shapes."""
    if not value:
        return ""

    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                candidate = (
                    item.get("url")
                    or item.get("pageUrl")
                    or item.get("hotelUrl")
                    or item.get("postUrl")
                )
                if candidate:
                    return str(candidate)
            elif item:
                return str(item)
        return ""

    if isinstance(value, dict):
        return str(
            value.get("url")
            or value.get("pageUrl")
            or value.get("hotelUrl")
            or value.get("postUrl")
            or ""
        )

    return str(value)


def _first_available_url(actor_input: dict, keys: tuple[str, ...]) -> str:
    """Return the first non-empty URL found among the provided keys."""
    for key in keys:
        candidate = _first_url_from_list(actor_input.get(key))
        if candidate:
            return candidate
    return ""


def _detect_page_url(actor_input: dict, platform: str) -> str:
    """
    Pick the canonical page URL for logs and mapper fallback.

    Platform-specific URL fields must win over generic url/pageUrl. This avoids
    a stale generic URL, for example a YouTube test URL, polluting Instagram or
    Agoda downstream actor input.
    """
    platform_keys = {
        "InstagramComments": (
            "directUrls",
            "instagramUrls",
            "instagram_urls",
            "postUrls",
            "startUrls",
        ),
        "AgodaReviews": (
            "hotelUrl",
            "hotelUrls",
            "hotel_url",
            "hotel_urls",
            "startUrls",
            "directUrls",
        ),
        "FacebookComments": (
            "startUrls",
            "posts",
            "postUrls",
            "post_urls",
        ),
        "LinkedInPostComments": (
            "posts",
            "postUrls",
            "post_urls",
            "startUrls",
        ),
        "AmazonReviews": (
            "products",
            "asins",
            "ASINs",
            "startUrls",
        ),
        "TwitterComments": (
            "tweetId",
            "tweet_id",
            "tweetUrl",
            "tweet_url",
            "tweetUrls",
            "tweet_urls",
            "tweets",
            "statusUrl",
            "status_url",
            "startUrls",
        ),
    }

    candidate = _first_available_url(actor_input, platform_keys.get(platform, ()))
    if candidate:
        return candidate

    return _first_available_url(
        actor_input,
        (
            "url",
            "pageUrl",
            "hotelUrl",
            "directUrls",
            "startUrls",
            "urls",
            "postUrls",
            "products",
        ),
    )


def _parse_max_comments(actor_input: dict) -> int:
    """Parse a user-supplied max-comments-like value with safe defaults."""
    try:
        max_comments = int(
            actor_input.get("maxComments")
            or actor_input.get("maxReviews")
            or actor_input.get("maxItems")
            or actor_input.get("resultsLimit")
            or actor_input.get("maxReviewsPerHotel")
            or 50
        )
    except (TypeError, ValueError):
        max_comments = 50

    return max(1, max_comments)


async def main() -> None:
    """Apify Actor entrypoint.

    Note: This function runs inside Apify's async runtime context.
    """
    async with Actor:
        actor_input = await Actor.get_input() or {}

        platform_raw = (
            actor_input.get("platform")
            or actor_input.get("routePlatform")
            or actor_input.get("source")
            or "Unknown"
        )
        platform = normalize_platform_name(platform_raw)

        # Strip stale-default URL fields BEFORE _detect_page_url and the
        # fetcher run. Otherwise _detect_page_url's generic fallback can pick
        # up a polluted pageUrl (e.g. youtube URL on a TwitterComments call).
        _sanitize_router_input(actor_input, platform)

        page_url = _detect_page_url(actor_input, platform)
        url = actor_input.get("url") or page_url
        max_comments = _parse_max_comments(actor_input)

        Actor.log.info(
            "[router] received input: "
            f"platform_raw={platform_raw!r}, "
            f"platform={platform!r}, "
            f"url={url!r}, "
            f"page_url={page_url!r}, "
            f"max_comments={max_comments}, "
            f"keys={sorted(actor_input.keys())}"
        )

        fetcher = FETCHERS.get(platform)
        if fetcher is None:
            Actor.log.warning(f"Unsupported platform={platform}, returning empty result.")
            return

        try:
            if platform in {
                "AmazonReviews",
                "LinkedInPostComments",
                "FacebookComments",
                "InstagramComments",
                "AgodaReviews",
                "TwitterComments",
            }:
                comments = await fetcher(page_url, max_comments, actor_input)
            else:
                comments = await fetcher(page_url, max_comments)
        except Exception as exc:
            Actor.log.exception(f"Platform fetch failed for platform={platform}: {exc}")
            comments = []

        if not comments:
            Actor.log.warning(f"No valid comments generated for platform={platform}")
            return

        await Actor.push_data(comments)
        Actor.log.info(f"Pushed {len(comments)} comment items for platform={platform}")