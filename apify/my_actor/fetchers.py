"""Platform fetchers for the Comment Router Actor.

Each ``fetch_*`` function:

1) Builds the correct input shape expected by a downstream Apify Actor.
2) Starts the downstream actor and retrieves dataset items.
3) Maps raw items into the router's unified comment schema.
4) Enforces an output cap of ``max_comments``.

Goals:

- Downstream actors have *incompatible* input/output schemas -> 1 consistent output schema for the rest of the pipeline.
- Keep platform-specific hacks isolated here.
"""

from math import ceil
import re
from urllib.parse import urlparse

from apify import Actor

from .config import (
    PLATFORM_CONFIGS,
    YOUTUBE_MIN_COMMENTS,
    IDENTITY_MAP_FUNCTION,
    AMAZON_REVIEWS_PER_PAGE_ESTIMATE,
    AMAZON_MAX_PAGES_PER_PRODUCT,
    TWITTER_REPLIES_PER_PAGE_ESTIMATE,
    TWITTER_MAX_PAGES,
)
from .helpers import (
    DOWNSTREAM_TIMEOUT_RUN_STATUSES,
    call_actor_and_get_items,
    extract_amazon_asin,
    extract_amazon_region,
    extract_tweet_id,
)
from .mappers import (
    map_youtube_item,
    map_reddit_item,
    map_amazon_item,
    map_google_maps_item,
    map_tiktok_item,
    map_google_play_item,
    map_bestbuy_item,
    map_booking_item,
    map_agoda_item,
    map_linkedin_post_comment_item,
    map_facebook_comment_item,
    map_instagram_comment_item,
    map_twitter_comment_item,
)


async def fetch_youtube_comments(page_url: str, max_comments: int) -> list[dict]:
    """Fetch YouTube comments using the configured downstream YouTube actor."""
    actor_input = {
        "maxComments": max_comments,
        "startUrls": [{"url": page_url}],
        "commentsSortBy": "0",
    }

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["YouTube"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["YouTube"].wait_seconds,
        fetch_limit=max_comments,
        log_prefix="yt_router",
    )

    comments = []

    for raw in raw_items:
        mapped = map_youtube_item(raw, page_url)
        if mapped is not None:
            comments.append(mapped)

        if len(comments) >= max_comments:
            break

    Actor.log.info(f"[yt_router] normalized youtube comments: {len(comments)}")

    if 0 < len(comments) < YOUTUBE_MIN_COMMENTS:
        Actor.log.warning(
            f"[yt_router] YouTube downstream returned only {len(comments)} comments "
            f"(< {YOUTUBE_MIN_COMMENTS}); returning partial results anyway."
        )

    return comments


async def fetch_reddit_comments(page_url: str, max_comments: int) -> list[dict]:
    """Fetch Reddit comments using the configured downstream Reddit actor.

    Special behavior:
    - If the downstream run times out and produces no usable data, the router
      returns a single `_router_error` sentinel item so the backend can surface
      a friendly error instead of silently falling back.
    """
    # Input shape for clearpath/reddit-post-comments-bulk-scraper. Picked
    # over crawlerbros (which was slower) and newbs (which had no per-
    # comment score field). clearpath fits inside the 180-360s downstream
    # cap on typical threads AND carries `score`, so frontend ranking by
    # upvotes still works. expandAllComments=false keeps the actor on the
    # default top-level + first-page-replies view; flip to true if a
    # future use case needs nested reply expansion at the cost of runtime.
    actor_input = {
        "expandAllComments": False,
        "maxCommentsPerPost": max_comments,
        "postUrl": page_url,
    }

    raw_items, final_status = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["Reddit"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["Reddit"].wait_seconds,
        fetch_limit=max_comments,
        log_prefix="reddit_router",
    )

    comments = []
    skipped_non_comment = 0
    skipped_non_found = 0

    for raw in raw_items:
        if not isinstance(raw, dict):
            continue

        # clearpath emits a leading `_type: "post"` header item carrying
        # the post's title / commentCount / subreddit but no `body`.
        # Filter it out explicitly — the mapper would drop it on the
        # missing-body check anyway, but skipping early keeps the loop
        # clean and the debug log honest. Older crawlerbros payloads
        # have no `_type` field so the absence-check lets them through.
        raw_type = raw.get("_type")
        if raw_type and raw_type != "comment":
            skipped_non_comment += 1
            continue

        # Deleted / removed / private items come back with `_status` set
        # to something other than "found" and an empty body. Skip them.
        raw_status = raw.get("_status")
        if raw_status and raw_status != "found":
            skipped_non_found += 1
            continue

        mapped = map_reddit_item(raw, page_url)
        if mapped is not None:
            comments.append(mapped)

        if len(comments) >= max_comments:
            break

    Actor.log.info(
        f"[reddit_router] normalized reddit comments: {len(comments)} "
        f"(final_status={final_status}, "
        f"skipped_non_comment={skipped_non_comment}, "
        f"skipped_non_found={skipped_non_found})"
    )

    # If the downstream actor was killed by our 180s hard cap (or by Apify's
    # own run timeout) AND we have nothing usable to show, push a single
    # router-level error sentinel instead of returning an empty list. Empty-
    # list would let the backend silently fall back to local Reddit scraping
    # (raw_html / Reddit JSON API), which on heavy threads is even more
    # likely to fail — the user ends up waiting longer for the same empty
    # result. The sentinel lets the backend short-circuit and surface a
    # friendly "this thread is too large to scrape in time" card instead.
    if not comments and final_status in DOWNSTREAM_TIMEOUT_RUN_STATUSES:
        Actor.log.warning(
            f"[reddit_router] downstream timeout with no comments "
            f"(status={final_status}); emitting router_error sentinel"
        )
        return [
            {
                "_router_error": "downstream_timeout",
                "platform": "Reddit",
                "downstream_status": final_status,
                "message": (
                    "Reddit comment scraping exceeded the time budget. "
                    "The thread may be very large or Reddit is rate-limiting "
                    "our scraper. Please try again or pick a smaller thread."
                ),
            }
        ]

    return comments


def _to_bool(value, default: bool = False) -> bool:
    if value is None:
        return default

    if isinstance(value, bool):
        return value

    if isinstance(value, int):
        return value != 0

    text = str(value).strip().lower()

    if text in {"true", "1", "yes", "y", "on"}:
        return True

    if text in {"false", "0", "no", "n", "off"}:
        return False

    return default


def _parse_positive_int(
    value,
    *,
    default: int,
    minimum: int = 1,
    maximum: int | None = None,
) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default

    number = max(minimum, number)

    if maximum is not None:
        number = min(number, maximum)

    return number


def _iter_input_values(value):
    if value is None:
        return

    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                candidate = (
                    item.get("url")
                    or item.get("pageUrl")
                    or item.get("asin")
                    or item.get("ASIN")
                    or item.get("product")
                )
                if candidate:
                    yield str(candidate)
            elif item:
                yield str(item)
        return

    if isinstance(value, dict):
        candidate = (
            value.get("url")
            or value.get("pageUrl")
            or value.get("asin")
            or value.get("ASIN")
            or value.get("product")
        )
        if candidate:
            yield str(candidate)
        return

    if value:
        yield str(value)


def _amazon_input_keys() -> tuple[str, ...]:
    return (
        "products",
        "asins",
        "asin",
        "ASINs",
        "ASINS",
        "ASIN",
        "ASINsURLs",
        "asinUrls",
        "asinURLs",
        "startAsinsUrls",
        "startUrls",
        "urls",
        "url",
        "pageUrl",
    )


def _build_amazon_products(page_url: str, upstream_input: dict) -> list[str]:
    """
    Build clean ASIN list for the downstream Amazon Actor.

    Important:
    - Always pass ASINs only.
    - Do not pass full Amazon review URLs with pageNumber or nextPageToken.
    - Marketplace is handled separately through `domainCode`.
    """
    raw_values = []

    for key in _amazon_input_keys():
        for value in _iter_input_values(upstream_input.get(key)):
            raw_values.append(value)

    if page_url:
        raw_values.append(page_url)

    products = []
    seen = set()

    for raw in raw_values:
        raw = (raw or "").strip()
        if not raw:
            continue

        asin = extract_amazon_asin(raw)
        if not asin:
            Actor.log.warning(f"[amazon_router] skipped invalid Amazon input: {raw}")
            continue

        if asin in seen:
            continue

        seen.add(asin)
        products.append(asin)

    return products


def _amazon_domain_to_axesso_domain_code(domain: str) -> str:
    """
    Convert Amazon domain to Axesso domainCode.

    Examples:
    - amazon.com -> com
    - amazon.com.au -> com.au
    - amazon.co.uk -> co.uk
    - amazon.de -> de
    """
    domain = (domain or "").lower().strip()
    domain = domain.removeprefix("https://")
    domain = domain.removeprefix("http://")
    domain = domain.removeprefix("www.")
    domain = domain.removeprefix("smile.")
    domain = domain.removeprefix("m.")

    if domain.startswith("amazon."):
        return domain.replace("amazon.", "", 1)

    if domain in {
        "com",
        "ca",
        "de",
        "fr",
        "co.uk",
        "it",
        "es",
        "com.au",
        "co.jp",
        "com.br",
        "com.mx",
        "nl",
        "ie",
        "se",
        "com.tr",
        "ae",
        "sg",
        "sa",
        "pl",
        "com.be",
        "eg",
        "in",
    }:
        return domain

    return "com"


def _normalize_amazon_sort(value) -> str:
    """
    Axesso sortBy commonly accepts values like:
    - recent
    - helpful
    """
    raw = str(value or "").strip().lower()

    if raw in {"recent", "newest", "latest", "date"}:
        return "recent"

    if raw in {"helpful", "top", "relevance", "highest", "ranking"}:
        return "helpful"

    return "recent"


def _detect_amazon_domain(page_url: str, upstream_input: dict) -> str:
    """
    Detect Amazon marketplace domain.

    For the Axesso actor we later convert:
    - amazon.com -> com
    - amazon.com.au -> com.au
    - amazon.co.uk -> co.uk
    """
    explicit_domain = (
        upstream_input.get("domain")
        or upstream_input.get("amazonDomain")
        or upstream_input.get("amazon_domain")
        or upstream_input.get("marketplace")
        or upstream_input.get("region")
        or upstream_input.get("country")
        or upstream_input.get("domainCode")
        or upstream_input.get("domain_code")
    )

    if explicit_domain:
        domain = extract_amazon_region(str(explicit_domain))
        Actor.log.info(
            f"[amazon_router] explicit amazon domain input={explicit_domain!r}, "
            f"normalized_domain={domain}"
        )
        return domain

    candidates = []

    if page_url:
        candidates.append(page_url)

    for key in ("pageUrl", "url", "startUrls", "urls", "products", "asins", "ASINs"):
        for value in _iter_input_values(upstream_input.get(key)):
            candidates.append(value)

    for candidate in candidates:
        domain = extract_amazon_region(candidate)
        if domain != "amazon.com":
            Actor.log.info(
                f"[amazon_router] detected amazon domain from input={candidate!r}, "
                f"domain={domain}"
            )
            return domain

    Actor.log.info("[amazon_router] no non-US amazon domain detected; using amazon.com")
    return "amazon.com"


def _calculate_amazon_pages_per_product(
    max_comments: int,
    upstream_input: dict,
) -> tuple[int, bool]:
    """
    Axesso Amazon Reviews Scraper uses maxPages.

    Priority:
    1. maxPages
    2. pagesPerProduct
    3. amazonPages
    4. limit
    5. maxComments converted to pages, roughly 10 reviews per page
    """
    raw_pages = (
        upstream_input.get("maxPages")
        or upstream_input.get("pagesPerProduct")
        or upstream_input.get("amazonPages")
        or upstream_input.get("limit")
    )

    explicit_pages_mode = raw_pages is not None

    if explicit_pages_mode:
        pages_per_product = _parse_positive_int(
            raw_pages,
            default=3,
            minimum=1,
            maximum=AMAZON_MAX_PAGES_PER_PRODUCT,
        )
    else:
        estimated_pages = ceil(max_comments / AMAZON_REVIEWS_PER_PAGE_ESTIMATE)
        pages_per_product = max(1, min(estimated_pages, AMAZON_MAX_PAGES_PER_PRODUCT))

    return pages_per_product, explicit_pages_mode


async def fetch_amazon_reviews(
    page_url: str,
    max_comments: int,
    upstream_input: dict | None = None,
) -> list[dict]:
    """Fetch Amazon reviews via the Axesso downstream actor.

    Notes:
    - The downstream actor primarily works with ASINs and `maxPages`.
    - We try hard to extract valid ASIN(s) and marketplace domain.
    - `max_comments` is translated into a page budget unless an explicit page
      count was provided by the caller.
    """
    upstream_input = upstream_input or {}

    products = _build_amazon_products(page_url, upstream_input)
    if not products:
        raise ValueError(
            f"Could not extract Amazon ASINs from input. "
            f"page_url={page_url}, "
            f"products={upstream_input.get('products')}, "
            f"asins={upstream_input.get('asins') or upstream_input.get('ASINs')}"
        )

    domain = _detect_amazon_domain(page_url, upstream_input)

    domain_code = (
        upstream_input.get("domainCode")
        or upstream_input.get("domain_code")
        or _amazon_domain_to_axesso_domain_code(domain)
    )

    pages_per_product, explicit_pages_mode = _calculate_amazon_pages_per_product(
        max_comments=max_comments,
        upstream_input=upstream_input,
    )

    sort_by = _normalize_amazon_sort(
        upstream_input.get("sortBy")
        or upstream_input.get("sort")
        or upstream_input.get("reviewsSort")
    )

    filter_by_star = str(
        upstream_input.get("filterByStar")
        or upstream_input.get("filter_by_star")
        or upstream_input.get("rating")
        or ""
    ).strip()

    filter_by_keyword = str(
        upstream_input.get("filterByKeyword")
        or upstream_input.get("filter_by_keyword")
        or upstream_input.get("keyword")
        or ""
    ).strip()

    reviewer_type = str(
        upstream_input.get("reviewerType")
        or upstream_input.get("reviewer_type")
        or "all_reviews"
    ).strip() or "all_reviews"

    format_type = str(
        upstream_input.get("formatType")
        or upstream_input.get("format_type")
        or "current_format"
    ).strip() or "current_format"

    media_type = str(
        upstream_input.get("mediaType")
        or upstream_input.get("media_type")
        or "all_contents"
    ).strip() or "all_contents"

    actor_input = {
        "input": [
            {
                "asin": asin,
                "domainCode": domain_code,
                "sortBy": sort_by,
                "maxPages": pages_per_product,
                "filterByStar": filter_by_star,
                "filterByKeyword": filter_by_keyword,
                "reviewerType": reviewer_type,
                "formatType": format_type,
                "mediaType": media_type,
            }
            for asin in products
        ]
    }

    Actor.log.info(
        "[amazon_router] final Axesso downstream actor input="
        f"{actor_input}; original_page_url={page_url!r}; "
        f"max_comments={max_comments}; domain={domain}; domain_code={domain_code}; "
        f"format_type={format_type}; explicit_pages_mode={explicit_pages_mode}"
    )

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["AmazonReviews"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["AmazonReviews"].wait_seconds,
        fetch_limit=None if explicit_pages_mode else max_comments,
        log_prefix="amazon_router",
    )

    comments = []
    output_limit = None if explicit_pages_mode else max_comments

    source_url = page_url or f"https://www.amazon.{domain_code}/product-reviews/{products[0]}/"

    for raw in raw_items:
        mapped = map_amazon_item(raw, source_url)
        if mapped is not None:
            comments.append(mapped)

        if output_limit is not None and len(comments) >= output_limit:
            break

    Actor.log.info(
        f"[amazon_router] normalized amazon reviews: {len(comments)} "
        f"(products={len(products)}, pages_per_product={pages_per_product}, "
        f"domain={domain}, domain_code={domain_code}, "
        f"format_type={format_type}, explicit_pages_mode={explicit_pages_mode})"
    )

    return comments


async def fetch_google_maps_reviews(page_url: str, max_comments: int) -> list[dict]:
    actor_input = {
        "language": "en",
        "maxReviews": max_comments,
        "personalData": True,
        "reviewsOrigin": "all",
        "reviewsSort": "highestRanking",
        "startUrls": [{"url": page_url}],
    }

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["GoogleReviews"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["GoogleReviews"].wait_seconds,
        fetch_limit=max_comments,
        log_prefix="gmaps_router",
    )

    comments = []

    for raw in raw_items:
        mapped = map_google_maps_item(raw, page_url)
        if mapped is not None:
            comments.append(mapped)

        if len(comments) >= max_comments:
            break

    Actor.log.info(f"[gmaps_router] normalized google map reviews: {len(comments)}")
    return comments


async def fetch_tiktok_comments(page_url: str, max_comments: int) -> list[dict]:
    actor_input = {
        "customMapFunction": IDENTITY_MAP_FUNCTION,
        "includeReplies": True,
        "maxItems": max_comments,
        "startUrls": [page_url],
    }

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["TikTok"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["TikTok"].wait_seconds,
        fetch_limit=max_comments,
        log_prefix="tiktok_router",
    )

    comments = []

    for raw in raw_items:
        mapped = map_tiktok_item(raw, page_url)
        if mapped is not None:
            comments.append(mapped)

        if len(comments) >= max_comments:
            break

    Actor.log.info(f"[tiktok_router] normalized tiktok comments: {len(comments)}")
    return comments


async def fetch_google_play_reviews(page_url: str, max_comments: int) -> list[dict]:
    actor_input = {
        "customMapFunction": IDENTITY_MAP_FUNCTION,
        "maxItems": max_comments,
        "startUrls": [page_url],
        "country": "US",
        "language": "en",
        "sort": "NEWEST",
    }

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["GooglePlayReviews"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["GooglePlayReviews"].wait_seconds,
        fetch_limit=max_comments,
        log_prefix="gplay_router",
    )

    comments = []

    for raw in raw_items:
        mapped = map_google_play_item(raw, page_url)
        if mapped is not None:
            comments.append(mapped)

        if len(comments) >= max_comments:
            break

    Actor.log.info(f"[gplay_router] normalized google play reviews: {len(comments)}")
    return comments


async def fetch_bestbuy_reviews(page_url: str, max_comments: int) -> list[dict]:
    actor_input = {
        "StartPage": 1,
        "Urls": [page_url],
        "itemLimit": max_comments,
        "proxyConfiguration": {
            "useApifyProxy": True,
            "apifyProxyGroups": ["RESIDENTIAL"],
        },
        "PageSize": 20,
    }

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["BestBuyReviews"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["BestBuyReviews"].wait_seconds,
        fetch_limit=max_comments,
        log_prefix="bestbuy_router",
    )

    comments = []

    for raw in raw_items:
        mapped = map_bestbuy_item(raw, page_url)
        if mapped is not None:
            comments.append(mapped)

        if len(comments) >= max_comments:
            break

    Actor.log.info(f"[bestbuy_router] normalized bestbuy reviews: {len(comments)}")
    return comments


async def fetch_booking_reviews(page_url: str, max_comments: int) -> list[dict]:
    actor_input = {
        "maxReviewsPerHotel": max_comments,
        "reviewScores": ["ALL"],
        "sortReviewsBy": "f_relevance",
        "startUrls": [{"url": page_url}],
    }

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["BookingReviews"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["BookingReviews"].wait_seconds,
        fetch_limit=max_comments,
        log_prefix="booking_router",
    )

    comments = []

    for raw in raw_items:
        mapped = map_booking_item(raw, page_url)
        if mapped is not None:
            comments.append(mapped)

        if len(comments) >= max_comments:
            break

    Actor.log.info(f"[booking_router] normalized booking reviews: {len(comments)}")
    return comments


def _linkedin_post_input_keys() -> tuple[str, ...]:
    return (
        "posts",
        "postUrls",
        "post_urls",
        "urls",
        "url",
        "pageUrl",
        "startUrls",
    )


# harvestapi/linkedin-post-comments rejects internal URN feed-update URLs like
#   https://www.linkedin.com/feed/update/urn:li:ugcPost:<id>/
# It only accepts public share URLs of the form
#   https://www.linkedin.com/posts/<slug>-ugcPost-<id>-<hash>/
# or the activity-URN form. Convert ugcPost URNs into the /posts/ form so the
# downstream URL parser is happy. The slug/hash are cosmetic and can be filler.
LINKEDIN_UGCPOST_URN_RE = re.compile(
    r"linkedin\.com/feed/update/urn:li:ugcPost:(\d+)",
    re.IGNORECASE,
)
LINKEDIN_ACTIVITY_URN_RE = re.compile(
    r"linkedin\.com/feed/update/urn:li:activity:(\d+)",
    re.IGNORECASE,
)


def _normalize_linkedin_post_url(raw: str) -> str:
    if not raw:
        return raw

    m = LINKEDIN_UGCPOST_URN_RE.search(raw)
    if m:
        post_id = m.group(1)
        rebuilt = f"https://www.linkedin.com/posts/_-ugcPost-{post_id}-_/"
        Actor.log.info(
            f"[linkedin_router] normalized ugcPost URN URL -> {rebuilt} "
            f"(original={raw})"
        )
        return rebuilt

    # Activity URNs are accepted by harvestapi as-is, no rewrite needed.
    return raw


def _build_linkedin_posts(page_url: str, upstream_input: dict) -> list[str]:
    raw_values = []

    for key in _linkedin_post_input_keys():
        for value in _iter_input_values(upstream_input.get(key)):
            raw_values.append(value)

    if page_url:
        raw_values.append(page_url)

    posts = []
    seen = set()

    for raw in raw_values:
        raw = _normalize_linkedin_post_url((raw or "").strip())
        if not raw:
            continue

        if raw in seen:
            continue

        seen.add(raw)
        posts.append(raw)

    return posts


async def fetch_linkedin_post_comments(
    page_url: str,
    max_comments: int,
    upstream_input: dict | None = None,
) -> list[dict]:
    upstream_input = upstream_input or {}

    posts = _build_linkedin_posts(page_url, upstream_input)

    if not posts:
        raise ValueError(
            "LinkedIn Post Comments Scraper requires at least one post URL. "
            "Please provide posts, postUrls, url, or pageUrl."
        )

    scrape_replies_raw = (
        upstream_input.get("scrapeReplies")
        if "scrapeReplies" in upstream_input
        else upstream_input.get("scrape_replies")
        if "scrape_replies" in upstream_input
        else upstream_input.get("includeReplies")
        if "includeReplies" in upstream_input
        else upstream_input.get("include_replies")
        if "include_replies" in upstream_input
        else True
    )

    scrape_replies = _to_bool(scrape_replies_raw, True)

    profile_scraper_mode = (
        upstream_input.get("profileScraperMode")
        or upstream_input.get("profile_scraper_mode")
        or "short"
    )

    actor_input = {
        "maxItems": max_comments,
        "posts": posts,
        "scrapeReplies": scrape_replies,
        "profileScraperMode": profile_scraper_mode,
    }

    Actor.log.info(f"[linkedin_router] downstream actor input={actor_input}")

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["LinkedInPostComments"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["LinkedInPostComments"].wait_seconds,
        fetch_limit=max_comments,
        log_prefix="linkedin_router",
    )

    comments = []

    for raw in raw_items:
        mapped = map_linkedin_post_comment_item(raw, posts[0])
        if mapped is not None:
            comments.append(mapped)

        if len(comments) >= max_comments:
            break

    Actor.log.info(
        f"[linkedin_router] normalized linkedin post comments: {len(comments)}"
    )

    return comments


def _facebook_input_keys() -> tuple[str, ...]:
    return (
        "posts",
        "postUrls",
        "post_urls",
        "urls",
        "url",
        "pageUrl",
        "startUrls",
    )


def _build_facebook_start_urls(page_url: str, upstream_input: dict) -> list[dict]:
    raw_values = []

    for key in _facebook_input_keys():
        for value in _iter_input_values(upstream_input.get(key)):
            raw_values.append(value)

    if page_url:
        raw_values.append(page_url)

    start_urls = []
    seen = set()

    for raw in raw_values:
        raw = (raw or "").strip()
        if not raw:
            continue

        if raw in seen:
            continue

        seen.add(raw)
        start_urls.append({"url": raw})

    return start_urls


def _flatten_facebook_comment_tree(
    raw: dict,
    page_url: str,
    *,
    parent_comment_id=None,
    reply_depth: int = 0,
) -> list[dict]:
    """
    Facebook actor may return nested replies in raw["comments"].
    Normalize the root comment and then recursively normalize nested comments.
    """
    normalized_items = []

    mapped = map_facebook_comment_item(
        raw,
        page_url,
        parent_comment_id=parent_comment_id,
        reply_depth=reply_depth,
    )

    if mapped is not None:
        normalized_items.append(mapped)

    current_comment_id = None
    if mapped is not None:
        current_comment_id = mapped.get("source_comment_id")

    if not current_comment_id:
        current_comment_id = (
            raw.get("commentId")
            or raw.get("id")
            or raw.get("feedbackId")
            or parent_comment_id
        )

    nested_comments = raw.get("comments") or raw.get("replies") or []

    if isinstance(nested_comments, list):
        for child in nested_comments:
            if not isinstance(child, dict):
                continue

            normalized_items.extend(
                _flatten_facebook_comment_tree(
                    child,
                    page_url,
                    parent_comment_id=current_comment_id,
                    reply_depth=reply_depth + 1,
                )
            )

    return normalized_items


async def fetch_facebook_comments(
    page_url: str,
    max_comments: int,
    upstream_input: dict | None = None,
) -> list[dict]:
    upstream_input = upstream_input or {}

    start_urls = _build_facebook_start_urls(page_url, upstream_input)

    if not start_urls:
        raise ValueError(
            "Facebook Comments Scraper requires at least one Facebook post URL. "
            "Please provide url, pageUrl, startUrls, posts, or postUrls."
        )

    include_nested_comments = _to_bool(
        upstream_input.get("includeNestedComments")
        if "includeNestedComments" in upstream_input
        else upstream_input.get("include_nested_comments")
        if "include_nested_comments" in upstream_input
        else upstream_input.get("includeReplies")
        if "includeReplies" in upstream_input
        else upstream_input.get("include_replies")
        if "include_replies" in upstream_input
        else True,
        True,
    )

    view_option = str(
        upstream_input.get("viewOption")
        or upstream_input.get("view_option")
        or "RANKED_THREADED"
    ).strip() or "RANKED_THREADED"

    actor_input = {
        "includeNestedComments": include_nested_comments,
        "resultsLimit": max_comments,
        "startUrls": start_urls,
        "viewOption": view_option,
    }

    Actor.log.info(f"[facebook_router] downstream actor input={actor_input}")

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["FacebookComments"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["FacebookComments"].wait_seconds,
        fetch_limit=max_comments,
        log_prefix="facebook_router",
    )

    comments = []

    primary_page_url = start_urls[0]["url"]

    for raw in raw_items:
        if not isinstance(raw, dict):
            continue

        flattened = _flatten_facebook_comment_tree(
            raw,
            primary_page_url,
            parent_comment_id=None,
            reply_depth=0,
        )

        for mapped in flattened:
            if mapped is not None:
                comments.append(mapped)

            if len(comments) >= max_comments:
                break

        if len(comments) >= max_comments:
            break

    Actor.log.info(f"[facebook_router] normalized facebook comments: {len(comments)}")

    return comments

INSTAGRAM_POST_URL_RE = re.compile(
    r"^https?://(?:www\.)?instagram\.com/"
    r"(?!reels/audio/)"
    r"(?:(?:[^!@#$%^&*(){},'\"/\s`\\=-]+/)?(?:p|reel)|reels)/[^/]+",
    re.IGNORECASE,
)


def _is_valid_instagram_post_url(value: str) -> bool:
    return bool(INSTAGRAM_POST_URL_RE.match((value or "").strip()))


def _instagram_primary_input_keys() -> tuple[str, ...]:
    return (
        "directUrls",
        "instagramUrls",
        "instagram_urls",
        "postUrls",
        "post_urls",
        "startUrls",
    )


def _build_instagram_direct_urls(page_url: str, upstream_input: dict) -> list[str]:
    """
    Build Instagram-only directUrls.

    Important fix:
    - Do not blindly append generic url/pageUrl.
    - Router requests may contain stale YouTube/TikTok/Amazon URL fields while
      platform is already InstagramComments.
    """
    raw_values = []

    for key in _instagram_primary_input_keys():
        for value in _iter_input_values(upstream_input.get(key)):
            raw_values.append(value)

    # Fallback only when no explicit Instagram URL field was supplied.
    if not raw_values:
        for key in ("url", "pageUrl", "urls"):
            for value in _iter_input_values(upstream_input.get(key)):
                raw_values.append(value)

    if page_url and not raw_values:
        raw_values.append(page_url)

    direct_urls = []
    seen = set()
    rejected = []

    for raw in raw_values:
        raw = (raw or "").strip()
        if not raw:
            continue

        if not _is_valid_instagram_post_url(raw):
            rejected.append(raw)
            continue

        if raw in seen:
            continue

        seen.add(raw)
        direct_urls.append(raw)

    if rejected:
        Actor.log.warning(
            f"[instagram_router] ignored non-instagram URL values: {rejected}"
        )

    return direct_urls


def _flatten_instagram_comment_tree(
    raw: dict,
    page_url: str,
    *,
    parent_comment_id=None,
    reply_depth: int = 0,
) -> list[dict]:
    """
    Instagram actor returns top-level comments with optional nested replies.

    Example raw shape:
    {
        "id": "...",
        "text": "...",
        "ownerUsername": "...",
        "likesCount": 255,
        "replies": [
            {
                "id": "...",
                "text": "...",
                "ownerUsername": "...",
                "likesCount": 184
            }
        ]
    }
    """
    normalized_items = []

    mapped = map_instagram_comment_item(
        raw,
        page_url,
        parent_comment_id=parent_comment_id,
        reply_depth=reply_depth,
    )

    if mapped is not None:
        normalized_items.append(mapped)

    current_comment_id = None
    if mapped is not None:
        current_comment_id = mapped.get("source_comment_id")

    if not current_comment_id:
        current_comment_id = (
            raw.get("id")
            or raw.get("commentId")
            or raw.get("comment_id")
            or raw.get("pk")
            or parent_comment_id
        )

    nested_replies = raw.get("replies") or raw.get("children") or []

    if isinstance(nested_replies, list):
        for child in nested_replies:
            if not isinstance(child, dict):
                continue

            normalized_items.extend(
                _flatten_instagram_comment_tree(
                    child,
                    page_url,
                    parent_comment_id=current_comment_id,
                    reply_depth=reply_depth + 1,
                )
            )

    return normalized_items


async def fetch_instagram_comments(
    page_url: str,
    max_comments: int,
    upstream_input: dict | None = None,
) -> list[dict]:
    upstream_input = upstream_input or {}

    direct_urls = _build_instagram_direct_urls(page_url, upstream_input)

    if not direct_urls:
        raise ValueError(
            "Instagram Comments Scraper requires at least one Instagram post/reel URL. "
            "Please provide directUrls, url, pageUrl, startUrls, or postUrls."
        )

    include_nested_comments = _to_bool(
        upstream_input.get("includeNestedComments")
        if "includeNestedComments" in upstream_input
        else upstream_input.get("include_nested_comments")
        if "include_nested_comments" in upstream_input
        else upstream_input.get("includeReplies")
        if "includeReplies" in upstream_input
        else upstream_input.get("include_replies")
        if "include_replies" in upstream_input
        else True,
        True,
    )

    is_newest_comments = _to_bool(
        upstream_input.get("isNewestComments")
        if "isNewestComments" in upstream_input
        else upstream_input.get("is_newest_comments")
        if "is_newest_comments" in upstream_input
        else upstream_input.get("newest")
        if "newest" in upstream_input
        else False,
        False,
    )

    results_limit = _parse_positive_int(
        upstream_input.get("resultsLimit")
        or upstream_input.get("results_limit")
        or upstream_input.get("maxComments")
        or upstream_input.get("maxItems")
        or max_comments,
        default=max_comments,
        minimum=1,
    )

    actor_input = {
        "directUrls": direct_urls,
        "includeNestedComments": include_nested_comments,
        "isNewestComments": is_newest_comments,
        "resultsLimit": results_limit,
    }

    Actor.log.info(f"[instagram_router] downstream actor input={actor_input}")

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["InstagramComments"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["InstagramComments"].wait_seconds,
        fetch_limit=results_limit,
        log_prefix="instagram_router",
    )

    comments = []
    primary_page_url = direct_urls[0]

    for raw in raw_items:
        if not isinstance(raw, dict):
            continue

        flattened = _flatten_instagram_comment_tree(
            raw,
            primary_page_url,
            parent_comment_id=None,
            reply_depth=0,
        )

        for mapped in flattened:
            if mapped is not None:
                comments.append(mapped)

            if len(comments) >= max_comments:
                break

        if len(comments) >= max_comments:
            break

    Actor.log.info(
        f"[instagram_router] normalized instagram comments: {len(comments)} "
        f"(raw_items={len(raw_items)}, direct_urls={len(direct_urls)}, "
        f"include_nested_comments={include_nested_comments}, "
        f"is_newest_comments={is_newest_comments}, results_limit={results_limit})"
    )

    return comments

def _agoda_primary_input_keys() -> tuple[str, ...]:
    return (
        "hotelUrl",
        "hotelUrls",
        "hotel_url",
        "hotel_urls",
        "startUrls",
        "directUrls",
    )


def _is_valid_agoda_hotel_url(value: str) -> bool:
    raw = (value or "").strip()
    if not raw:
        return False

    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    host = (parsed.netloc or "").lower()
    return host == "agoda.com" or host.endswith(".agoda.com")


def _build_agoda_hotel_url(page_url: str, upstream_input: dict) -> str:
    """
    Build a single valid Agoda hotel URL.

    Important fix:
    - Prefer hotelUrl-like fields.
    - Only use generic url/pageUrl as fallback.
    - Reject stale non-Agoda URLs from a previous route/test request.
    """
    raw_values = []

    for key in _agoda_primary_input_keys():
        for value in _iter_input_values(upstream_input.get(key)):
            raw_values.append(value)

    if not raw_values:
        for key in ("url", "pageUrl", "urls"):
            for value in _iter_input_values(upstream_input.get(key)):
                raw_values.append(value)

    if page_url and not raw_values:
        raw_values.append(page_url)

    rejected = []

    for raw in raw_values:
        raw = (raw or "").strip()
        if not raw:
            continue

        if not _is_valid_agoda_hotel_url(raw):
            rejected.append(raw)
            continue

        return raw

    if rejected:
        Actor.log.warning(f"[agoda_router] ignored non-agoda URL values: {rejected}")

    return ""


def _normalize_agoda_rating(value):
    """
    Fast Agoda Reviews Scraper input example:
    rating: ["all"]

    Keep compatibility with:
    - "all"
    - ["all"]
    - 7
    - ["7", "8", "9"]
    """
    if value is None:
        return ["all"]

    if isinstance(value, list):
        cleaned = []
        for item in value:
            text = str(item).strip()
            if text:
                cleaned.append(text)
        return cleaned or ["all"]

    text = str(value).strip()
    if not text:
        return ["all"]

    return [text]


async def fetch_agoda_reviews(
    page_url: str,
    max_comments: int,
    upstream_input: dict | None = None,
) -> list[dict]:
    upstream_input = upstream_input or {}

    hotel_url = _build_agoda_hotel_url(page_url, upstream_input)

    if not hotel_url:
        raise ValueError(
            "Agoda Reviews Scraper requires one hotel URL. "
            "Please provide hotelUrl, url, pageUrl, startUrls, or directUrls."
        )

    language = str(
        upstream_input.get("language")
        or upstream_input.get("lang")
        or "en"
    ).strip() or "en"

    max_reviews_per_hotel = _parse_positive_int(
        upstream_input.get("maxReviewsPerHotel")
        or upstream_input.get("max_reviews_per_hotel")
        or upstream_input.get("maxReviews")
        or upstream_input.get("maxComments")
        or upstream_input.get("maxItems")
        or max_comments,
        default=max_comments,
        minimum=1,
    )

    rating = _normalize_agoda_rating(
        upstream_input.get("rating")
        or upstream_input.get("ratings")
        or ["all"]
    )

    actor_input = {
        "language": language,
        "maxReviewsPerHotel": max_reviews_per_hotel,
        "rating": rating,
        "hotelUrl": hotel_url,
    }

    Actor.log.info(f"[agoda_router] downstream actor input={actor_input}")

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["AgodaReviews"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["AgodaReviews"].wait_seconds,
        fetch_limit=max_reviews_per_hotel,
        log_prefix="agoda_router",
    )

    comments = []

    for raw in raw_items:
        if not isinstance(raw, dict):
            continue

        mapped = map_agoda_item(raw, hotel_url)
        if mapped is not None:
            comments.append(mapped)

        if len(comments) >= max_comments:
            break

    Actor.log.info(
        f"[agoda_router] normalized agoda reviews: {len(comments)} "
        f"(raw_items={len(raw_items)}, max_reviews_per_hotel={max_reviews_per_hotel}, "
        f"language={language}, rating={rating})"
    )

    return comments


def _twitter_input_keys() -> tuple[str, ...]:
    return (
        "tweetId",
        "tweet_id",
        "tweetIds",
        "tweet_ids",
        "tweetUrl",
        "tweet_url",
        "tweetUrls",
        "tweet_urls",
        "tweets",
        "statusUrl",
        "status_url",
        "urls",
        "url",
        "pageUrl",
        "startUrls",
    )


def _build_twitter_tweet_id(page_url: str, upstream_input: dict) -> str | None:
    """
    Resolve a single tweet id for the data-slayer/twitter-comments actor.

    Priority is platform-specific input keys first (tweetId / tweetUrl), then
    generic url / pageUrl. Stale non-Twitter URLs from a previous route are
    rejected so we do not feed the actor a YouTube / Amazon URL by mistake.
    """
    raw_values = []

    for key in _twitter_input_keys():
        for value in _iter_input_values(upstream_input.get(key)):
            raw_values.append(value)

    if page_url:
        raw_values.append(page_url)

    rejected = []

    for raw in raw_values:
        raw = (raw or "").strip()
        if not raw:
            continue

        tweet_id = extract_tweet_id(raw)
        if tweet_id:
            return tweet_id

        rejected.append(raw)

    if rejected:
        Actor.log.warning(
            f"[twitter_router] could not extract tweet id from inputs: {rejected}"
        )

    return None


def _calculate_twitter_max_pages(
    max_comments: int,
    upstream_input: dict,
) -> tuple[int, bool]:
    """
    data-slayer/twitter-comments uses maxPages, not max items.

    Priority:
    1. Explicit maxPages / max_pages / pages from input.
    2. Fallback: ceil(max_comments / TWITTER_REPLIES_PER_PAGE_ESTIMATE),
       capped at TWITTER_MAX_PAGES.
    """
    raw_pages = (
        upstream_input.get("maxPages")
        or upstream_input.get("max_pages")
        or upstream_input.get("pages")
    )

    explicit_pages_mode = raw_pages is not None

    if explicit_pages_mode:
        max_pages = _parse_positive_int(
            raw_pages,
            default=1,
            minimum=1,
            maximum=TWITTER_MAX_PAGES,
        )
    else:
        estimated = ceil(max_comments / TWITTER_REPLIES_PER_PAGE_ESTIMATE)
        max_pages = max(1, min(estimated, TWITTER_MAX_PAGES))

    return max_pages, explicit_pages_mode


async def fetch_twitter_comments(
    page_url: str,
    max_comments: int,
    upstream_input: dict | None = None,
) -> list[dict]:
    """Fetch Twitter/X replies via `data-slayer~twitter-comments`.

    The downstream actor expects a strict input of `{tweetId, maxPages}`.
    We accept many upstream shapes (full URL, tweetId, statusUrl, etc.) and
    normalize them into that contract.
    """
    upstream_input = upstream_input or {}

    tweet_id = _build_twitter_tweet_id(page_url, upstream_input)

    if not tweet_id:
        raise ValueError(
            "Twitter Comments Scraper requires a tweet id or status URL. "
            "Please provide tweetId, tweetUrl, url, or pageUrl."
        )

    max_pages, explicit_pages_mode = _calculate_twitter_max_pages(
        max_comments=max_comments,
        upstream_input=upstream_input,
    )

    actor_input = {
        "tweetId": tweet_id,
        "maxPages": max_pages,
    }

    Actor.log.info(
        f"[twitter_router] downstream actor input={actor_input} "
        f"(original_page_url={page_url!r}, max_comments={max_comments}, "
        f"explicit_pages_mode={explicit_pages_mode})"
    )

    raw_items, _ = await call_actor_and_get_items(
        actor_id=PLATFORM_CONFIGS["TwitterComments"].actor_id,
        actor_input=actor_input,
        wait_seconds=PLATFORM_CONFIGS["TwitterComments"].wait_seconds,
        fetch_limit=None if explicit_pages_mode else max_comments,
        log_prefix="twitter_router",
    )

    comments = []
    output_limit = None if explicit_pages_mode else max_comments
    source_url = page_url or f"https://x.com/i/status/{tweet_id}"

    for raw in raw_items:
        if not isinstance(raw, dict):
            continue

        mapped = map_twitter_comment_item(raw, source_url)
        if mapped is not None:
            comments.append(mapped)

        if output_limit is not None and len(comments) >= output_limit:
            break

    Actor.log.info(
        f"[twitter_router] normalized twitter comments: {len(comments)} "
        f"(raw_items={len(raw_items)}, tweet_id={tweet_id}, "
        f"max_pages={max_pages}, explicit_pages_mode={explicit_pages_mode})"
    )

    return comments


FETCHERS = {
    "YouTube": fetch_youtube_comments,
    "Reddit": fetch_reddit_comments,
    "AmazonReviews": fetch_amazon_reviews,
    "GoogleReviews": fetch_google_maps_reviews,
    "TikTok": fetch_tiktok_comments,
    "GooglePlayReviews": fetch_google_play_reviews,
    "BestBuyReviews": fetch_bestbuy_reviews,
    "BookingReviews": fetch_booking_reviews,
    "LinkedInPostComments": fetch_linkedin_post_comments,
    "FacebookComments": fetch_facebook_comments,
    "InstagramComments": fetch_instagram_comments,
    "AgodaReviews": fetch_agoda_reviews,
    "TwitterComments": fetch_twitter_comments,
}