"""Helper utilities for the Comment Router Actor.

This module contains:

- Apify run orchestration helpers (start downstream actor, poll, fetch dataset).
- Shared parsing utilities (likes parsing, ASIN/tweet id extraction).
- A small "unified comment item" builder used by platform mappers.

Design goals:

- **Fail soft**: if a downstream actor fails, fetchers can return partial/empty
  results instead of crashing the whole router.
- **Cost/time bounded**: downstream runs are capped by
  ``DOWNSTREAM_HARD_TIMEOUT_SECONDS``.
- **Works under LIMITED_PERMISSIONS**: if the router actor itself cannot start
  third-party actors, we can use an explicit API token.
"""

import asyncio
import os
import re
from urllib.parse import urlparse

from apify import Actor
from apify_client import ApifyClientAsync

from .config import (
    DOWNSTREAM_HARD_TIMEOUT_SECONDS,
    DOWNSTREAM_POLL_INTERVAL_SECONDS,
)


TERMINAL_RUN_STATUSES = {
    "SUCCEEDED",
    "FAILED",
    "ABORTED",
    "ABORTING",
    "TIMING-OUT",
    "TIMED-OUT",
    "TIMED_OUT",
}

# Statuses that indicate the downstream actor was killed before it could
# finish — either by us when DOWNSTREAM_HARD_TIMEOUT_SECONDS elapsed
# (ABORTED) or by Apify's own server-side run timeout (TIMED-OUT). Fetchers
# use this to distinguish "ran to completion with no data" from "we cut it
# short", so the router can emit a user-facing timeout error for the latter.
DOWNSTREAM_TIMEOUT_RUN_STATUSES = {
    "ABORTED",
    "ABORTING",
    "TIMING-OUT",
    "TIMED-OUT",
    "TIMED_OUT",
}


AMAZON_SUPPORTED_DOMAINS = {
    "amazon.com",
    "amazon.com.au",
    "amazon.co.uk",
    "amazon.de",
    "amazon.fr",
    "amazon.it",
    "amazon.es",
    "amazon.ca",
    "amazon.co.jp",
    "amazon.co.in",
    "amazon.in",
    "amazon.com.mx",
    "amazon.com.br",
    "amazon.nl",
    "amazon.se",
    "amazon.pl",
    "amazon.sg",
    "amazon.ae",
    "amazon.sa",
    "amazon.eg",
    "amazon.com.tr",
}


AMAZON_REGION_TO_DOMAIN = {
    "US": "amazon.com",
    "USA": "amazon.com",
    "UNITED_STATES": "amazon.com",
    "UNITED STATES": "amazon.com",

    "AU": "amazon.com.au",
    "AUS": "amazon.com.au",
    "AUSTRALIA": "amazon.com.au",

    "UK": "amazon.co.uk",
    "GB": "amazon.co.uk",
    "GBR": "amazon.co.uk",
    "UNITED_KINGDOM": "amazon.co.uk",
    "UNITED KINGDOM": "amazon.co.uk",

    "DE": "amazon.de",
    "GERMANY": "amazon.de",

    "FR": "amazon.fr",
    "FRANCE": "amazon.fr",

    "IT": "amazon.it",
    "ITALY": "amazon.it",

    "ES": "amazon.es",
    "SPAIN": "amazon.es",

    "CA": "amazon.ca",
    "CANADA": "amazon.ca",

    "JP": "amazon.co.jp",
    "JAPAN": "amazon.co.jp",

    "IN": "amazon.in",
    "INDIA": "amazon.in",

    "MX": "amazon.com.mx",
    "MEXICO": "amazon.com.mx",

    "BR": "amazon.com.br",
    "BRAZIL": "amazon.com.br",

    "NL": "amazon.nl",
    "NETHERLANDS": "amazon.nl",

    "SE": "amazon.se",
    "SWEDEN": "amazon.se",

    "PL": "amazon.pl",
    "POLAND": "amazon.pl",

    "SG": "amazon.sg",
    "SINGAPORE": "amazon.sg",

    "AE": "amazon.ae",
    "UAE": "amazon.ae",
    "UNITED_ARAB_EMIRATES": "amazon.ae",
    "UNITED ARAB EMIRATES": "amazon.ae",

    "SA": "amazon.sa",
    "SAUDI_ARABIA": "amazon.sa",
    "SAUDI ARABIA": "amazon.sa",

    "EG": "amazon.eg",
    "EGYPT": "amazon.eg",

    "TR": "amazon.com.tr",
    "TURKEY": "amazon.com.tr",
}


def parse_likes(value) -> int:
    """Parse platform-specific like/upvote counts into a non-negative int.

    Handles common compact formats like "1.2K", "3M", and strings with commas.
    """
    if value is None:
        return 0

    if isinstance(value, bool):
        return 0

    if isinstance(value, int):
        return max(0, value)

    if isinstance(value, float):
        return max(0, int(value))

    text = str(value).strip()
    if not text:
        return 0

    text = text.replace(",", "").replace(" ", "")
    match = re.fullmatch(r"(?i)(\d+(?:\.\d+)?)([KMB])?", text)
    if not match:
        digits = re.sub(r"[^\d]", "", text)
        return int(digits) if digits else 0

    number = float(match.group(1))
    suffix = (match.group(2) or "").upper()

    multiplier = 1
    if suffix == "K":
        multiplier = 1_000
    elif suffix == "M":
        multiplier = 1_000_000
    elif suffix == "B":
        multiplier = 1_000_000_000

    return int(number * multiplier)


def make_comment_item(
    *,
    text,
    author=None,
    timestamp=None,
    likes=0,
    title=None,
    source_url=None,
    platform=None,
    item_type=None,
    parent_comment_id=None,
    reply_depth=0,
    source_comment_id=None,
):
    """Build the router's normalized comment dict.

    All platform mappers should return items in this shape so downstream code
    can treat all sources uniformly.
    """
    clean_text = (text or "").strip()
    if not clean_text:
        return None

    clean_likes = parse_likes(likes)

    try:
        clean_reply_depth = int(reply_depth or 0)
    except (TypeError, ValueError):
        clean_reply_depth = 0

    return {
        "text": clean_text,
        "author": author if author else None,
        "timestamp": timestamp if timestamp else None,
        "likes": clean_likes,
        "title": title if title else None,
        "sourceUrl": source_url if source_url else None,
        "platform": platform or "Unknown",
        "type": item_type if item_type else "comment",
        "parent_comment_id": parent_comment_id if parent_comment_id else None,
        "reply_depth": max(0, clean_reply_depth),
        "source_comment_id": source_comment_id if source_comment_id else None,
    }


def extract_first_nonempty(item: dict, keys: list[str]):
    for key in keys:
        value = item.get(key)
        if value is None:
            continue

        if isinstance(value, str):
            value = value.strip()
            if value:
                return value
        elif value != "":
            return value

    return None


def extract_nested(item: dict, paths: list[str]):
    for path in paths:
        current = item
        ok = True

        for part in path.split("."):
            if not isinstance(current, dict) or part not in current:
                ok = False
                break

            current = current.get(part)

        if not ok or current is None:
            continue

        if isinstance(current, str):
            current = current.strip()
            if current:
                return current
        elif current != "":
            return current

    return None


def _looks_like_amazon_asin(value: str) -> bool:
    """
    Validate Amazon ASIN candidates.

    Most modern product ASINs are 10 chars and often start with B0/B00.
    Books can look more numeric, so this function still accepts 10-char
    alphanumeric strings, but callers should only use broad fallback for
    pure ASIN-like input, not arbitrary full URLs.
    """
    candidate = (value or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{10}", candidate):
        return False

    # Reject common false positives that appear in URL slugs.
    false_positive_words = {
        "COMPATIBLE",
        "ADJUSTABLE",
        "WIRELESSCH",
        "TRAVELFRIE",
        "MAGNETICCH",
    }

    if candidate in false_positive_words:
        return False

    return True


def _normalize_asin_candidate(value: str) -> str | None:
    candidate = (value or "").strip().upper()
    if _looks_like_amazon_asin(candidate):
        return candidate
    return None


def extract_amazon_asin(value: str) -> str | None:
    """
    Extract ASIN safely from Amazon inputs.

    Fixed bug:
    - Do NOT upper-case URL and then search lowercase /dp/.
    - Do NOT use broad \\b[A-Z0-9]{10}\\b on a full URL, because URL slugs can
      contain 10-letter words like COMPATIBLE.

    Correct examples:
    - https://www.amazon.com.au/.../dp/B0DZX7X8YB/... -> B0DZX7X8YB
    - https://www.amazon.com/dp/B0DZX3SRP5 -> B0DZX3SRP5
    - B0DZX7X8YB -> B0DZX7X8YB
    """
    raw = (value or "").strip()
    if not raw:
        return None

    # Case 1: direct ASIN only.
    direct = _normalize_asin_candidate(raw)
    if direct:
        return direct

    # Case 2: URL path extraction. Prefer structured Amazon URL patterns.
    # Use IGNORECASE so /dp/ and /DP/ both work.
    structured_patterns = [
        r"(?:^|/)dp/([A-Z0-9]{10})(?:[/?#]|$)",
        r"(?:^|/)gp/product/([A-Z0-9]{10})(?:[/?#]|$)",
        r"(?:^|/)product-reviews/([A-Z0-9]{10})(?:[/?#]|$)",
        r"(?:^|/)gp/aw/d/([A-Z0-9]{10})(?:[/?#]|$)",
        r"(?:^|/)exec/obidos/ASIN/([A-Z0-9]{10})(?:[/?#]|$)",
        r"[?&]asin=([A-Z0-9]{10})(?:[&#]|$)",
    ]

    for pattern in structured_patterns:
        match = re.search(pattern, raw, flags=re.IGNORECASE)
        if match:
            asin = _normalize_asin_candidate(match.group(1))
            if asin:
                return asin

    # Case 3: URL path segment fallback.
    # Only inspect path segments, not the whole URL text.
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    path_segments = [
        segment.strip()
        for segment in (parsed.path or "").split("/")
        if segment.strip()
    ]

    for segment in path_segments:
        asin = _normalize_asin_candidate(segment)
        if asin:
            return asin

    # Case 4: non-URL loose fallback.
    # Only do this when input is not URL-like. This avoids grabbing words from
    # product title slugs, e.g. UGREEN-Magnetic-Compatible-... -> COMPATIBLE.
    is_url_like = "://" in raw or "amazon." in raw.lower() or "/" in raw
    if not is_url_like:
        match = re.search(r"\b([A-Z0-9]{10})\b", raw, flags=re.IGNORECASE)
        if match:
            return _normalize_asin_candidate(match.group(1))

    return None


TWITTER_STATUS_RE = re.compile(
    r"(?:twitter\.com|x\.com|mobile\.twitter\.com|nitter\.[^/]+)/[^/]+/status(?:es)?/(\d+)",
    re.IGNORECASE,
)

# Tweet snowflake IDs are typically 18–19 digits. Allow 10–25 to be safe.
TWITTER_BARE_ID_RE = re.compile(r"^\d{10,25}$")


def extract_tweet_id(value: str) -> str | None:
    """
    Extract a numeric tweet id from many input shapes.

    Accepts:
    - Raw numeric ID:        "2052814417914699999"
    - Status URL:            "https://x.com/elonmusk/status/2052814417914699999"
                             "https://twitter.com/elonmusk/status/2052814417914699999/photo/1"
                             "https://mobile.twitter.com/.../status/.../"
    - Path segment fallback for non-standard hosts.
    """
    raw = (value or "").strip()
    if not raw:
        return None

    # Strip query string / fragment for direct-ID detection.
    no_qs = raw.split("?", 1)[0].split("#", 1)[0]

    if TWITTER_BARE_ID_RE.match(no_qs):
        return no_qs

    match = TWITTER_STATUS_RE.search(raw)
    if match:
        return match.group(1)

    # Path segment fallback (covers redirector / shortener URLs that still keep
    # /status/<id>/ in the path but on an unrecognized host).
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    segments = [seg.strip() for seg in (parsed.path or "").split("/") if seg.strip()]
    for segment in segments:
        if TWITTER_BARE_ID_RE.match(segment):
            return segment

    return None


def _clean_amazon_host(host: str) -> str:
    host = (host or "").lower().strip()

    if "@" in host:
        host = host.split("@", 1)[1]

    if ":" in host:
        host = host.split(":", 1)[0]

    host = host.removeprefix("www.")
    host = host.removeprefix("smile.")
    host = host.removeprefix("m.")

    return host


def extract_amazon_region(value: str) -> str:
    """
    Normalize Amazon marketplace input to the domain format expected by
    Amazon review Actors.

    Examples:
    - https://www.amazon.com.au/dp/B0DZX3SRP5 -> amazon.com.au
    - amazon.com.au -> amazon.com.au
    - AU -> amazon.com.au
    - US -> amazon.com
    - B0DZX3SRP5 -> amazon.com
    """
    raw = (value or "").strip()
    if not raw:
        return "amazon.com"

    upper_raw = raw.upper().replace("-", "_")

    if upper_raw in AMAZON_REGION_TO_DOMAIN:
        return AMAZON_REGION_TO_DOMAIN[upper_raw]

    lower_raw = raw.lower().strip()

    if lower_raw.startswith("www."):
        lower_raw = lower_raw.removeprefix("www.")

    if lower_raw.startswith("smile."):
        lower_raw = lower_raw.removeprefix("smile.")

    if lower_raw.startswith("m."):
        lower_raw = lower_raw.removeprefix("m.")

    if lower_raw in AMAZON_SUPPORTED_DOMAINS:
        return lower_raw

    direct_asin = _normalize_asin_candidate(raw)
    if direct_asin:
        return "amazon.com"

    parse_target = raw

    if "://" not in parse_target and parse_target.lower().startswith(
        ("amazon.", "www.amazon.", "smile.amazon.", "m.amazon.")
    ):
        parse_target = "https://" + parse_target

    parsed = urlparse(parse_target)
    host = _clean_amazon_host(parsed.netloc)

    if host in AMAZON_SUPPORTED_DOMAINS:
        return host

    return "amazon.com"


def _get_downstream_apify_client() -> ApifyClientAsync | None:
    """
    Use a full user API token for downstream Actor calls.

    Required when Router Actor runs under LIMITED_PERMISSIONS and needs to call
    third-party Actors such as TikTok / Amazon / YouTube scrapers.
    """
    token = (
        os.getenv("DOWNSTREAM_APIFY_TOKEN")
        or os.getenv("ROUTER_APIFY_TOKEN")
    )

    if not token:
        return None

    return ApifyClientAsync(token)


async def _poll_run_until_terminal_or_timeout(
    *,
    run_id: str,
    get_run_detail,
    abort_run,
    timeout_seconds: int,
    log_prefix: str,
) -> dict | None:
    """
    Poll the downstream run status. Return the final run detail.

    On timeout, abort the downstream run so it stops billing, then re-read the
    run detail one more time so the caller can still find defaultDatasetId for
    a partial dataset read.
    """
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout_seconds

    last_detail: dict | None = None

    while True:
        try:
            last_detail = await get_run_detail(run_id)
        except Exception as exc:
            Actor.log.warning(
                f"[{log_prefix}] failed to read run status for run_id={run_id}: {exc}"
            )

        status = (last_detail or {}).get("status")

        if status in TERMINAL_RUN_STATUSES:
            Actor.log.info(
                f"[{log_prefix}] downstream run reached terminal status={status}, "
                f"run_id={run_id}"
            )
            return last_detail

        remaining = deadline - loop.time()
        if remaining <= 0:
            Actor.log.warning(
                f"[{log_prefix}] downstream run exceeded {timeout_seconds}s wall clock; "
                f"aborting run_id={run_id}, last_status={status}"
            )

            try:
                await abort_run(run_id)
            except Exception as exc:
                Actor.log.warning(
                    f"[{log_prefix}] abort run_id={run_id} failed: {exc}"
                )

            try:
                refreshed = await get_run_detail(run_id)
                if refreshed:
                    last_detail = refreshed
            except Exception:
                pass

            return last_detail

        await asyncio.sleep(min(DOWNSTREAM_POLL_INTERVAL_SECONDS, max(1.0, remaining)))


async def _read_partial_dataset(
    *,
    client: ApifyClientAsync,
    dataset_id: str,
    fetch_limit: int | None,
    log_prefix: str,
) -> list[dict]:
    try:
        item_list = await client.dataset(dataset_id).list_items(limit=fetch_limit)
        return item_list.items or []
    except Exception as exc:
        Actor.log.warning(
            f"[{log_prefix}] failed to read partial dataset={dataset_id}: {exc}"
        )
        return []


async def call_actor_and_get_items(
    *,
    actor_id: str,
    actor_input: dict,
    wait_seconds: int,
    fetch_limit: int | None,
    log_prefix: str,
) -> tuple[list[dict], str | None]:
    """
    Start a downstream Actor and return (items, final_status).

    Hard cap on total wait time is `DOWNSTREAM_HARD_TIMEOUT_SECONDS` (3 min).
    If the downstream run does not finish within that window we abort it and
    return whatever has already been written to the dataset, so the router
    surfaces partial results instead of pushing 0 items.

    `final_status` is the downstream run's terminal status string (e.g.
    "SUCCEEDED", "TIMED-OUT", "ABORTED", "FAILED") so fetchers that want to
    distinguish "timed out with no data" from "completed with no data" can
    emit a router-level error sentinel for the backend to surface to users.
    """
    timeout_seconds = min(wait_seconds, DOWNSTREAM_HARD_TIMEOUT_SECONDS)

    Actor.log.info(
        f"[{log_prefix}] calling actor={actor_id} with input={actor_input}, "
        f"hard_timeout={timeout_seconds}s"
    )

    explicit_client = _get_downstream_apify_client()

    if explicit_client is not None:
        Actor.log.info(
            f"[{log_prefix}] using explicit DOWNSTREAM_APIFY_TOKEN client "
            f"to start actor={actor_id}"
        )
        run = await explicit_client.actor(actor_id).start(run_input=actor_input)
        client_for_dataset = explicit_client
    else:
        Actor.log.warning(
            f"[{log_prefix}] DOWNSTREAM_APIFY_TOKEN is not set. "
            f"Falling back to Actor.start(). This may fail under LIMITED_PERMISSIONS."
        )
        run = await Actor.start(actor_id=actor_id, run_input=actor_input)
        client_for_dataset = Actor.apify_client

    if not run:
        raise RuntimeError(f"Failed to start actor: {actor_id}")

    run_id = run.get("id") if isinstance(run, dict) else getattr(run, "id", None)
    if not run_id:
        raise RuntimeError(
            f"Downstream actor returned no run id: actor={actor_id}, run={run!r}"
        )

    initial_dataset_id = (
        run.get("defaultDatasetId") if isinstance(run, dict)
        else getattr(run, "default_dataset_id", None)
    )

    async def _get_run_detail(rid: str):
        return await client_for_dataset.run(rid).get()

    async def _abort_run(rid: str):
        return await client_for_dataset.run(rid).abort()

    final_detail = await _poll_run_until_terminal_or_timeout(
        run_id=run_id,
        get_run_detail=_get_run_detail,
        abort_run=_abort_run,
        timeout_seconds=timeout_seconds,
        log_prefix=log_prefix,
    )

    final_status = (final_detail or {}).get("status")
    dataset_id = (final_detail or {}).get("defaultDatasetId") or initial_dataset_id

    Actor.log.info(
        f"[{log_prefix}] downstream actor run done: id={run_id}, "
        f"final_status={final_status}, defaultDatasetId={dataset_id}"
    )

    if not dataset_id:
        Actor.log.warning(
            f"[{log_prefix}] no defaultDatasetId available for run_id={run_id}; "
            f"returning empty items"
        )
        return [], final_status

    raw_items = await _read_partial_dataset(
        client=client_for_dataset,
        dataset_id=dataset_id,
        fetch_limit=fetch_limit,
        log_prefix=log_prefix,
    )

    Actor.log.info(
        f"[{log_prefix}] downstream dataset items fetched: {len(raw_items)} "
        f"(run_status={final_status})"
    )

    for idx, raw in enumerate(raw_items[:3]):
        Actor.log.info(f"[{log_prefix}] sample raw item {idx + 1}: {raw}")

    return raw_items, final_status