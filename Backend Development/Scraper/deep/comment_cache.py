"""On-disk deep-mode comment cache.

Keyed by a normalized form of the page URL (tracking query
parameters such as ``utm_*`` / ``fbclid`` / ``spm`` are stripped via
:data:`TRACKING_QUERY_KEYS`) so semantically identical landings
share a single cache entry. Stores serialised comment dicts under
the project's scraper-cache directory with the schema version in
:data:`CACHE_SCHEMA_VERSION` so format changes invalidate old
entries automatically. TTL is read from
``DEEP_COMMENT_CACHE_TTL_SECONDS`` (default 24h); concurrent reads
and writes are guarded by a process-wide threading lock.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from ..config.integration_settings import PROJECT_ROOT, integration_settings

logger = logging.getLogger(__name__)

CACHE_SCHEMA_VERSION = 1
TRACKING_QUERY_PREFIXES = ("utm_",)
TRACKING_QUERY_KEYS = {
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "ref",
    "spm",
    "spm_id_from",
    "vd_source",
}


# ─── in-process cache state ────────────────────────────────────────────────
#
# The previous implementation read and rewrote the entire JSON cache file
# on every get/set, which made each call pay full file I/O cost (10–100 ms
# on multi-MB caches) and had no concurrency guard against torn writes
# beyond tmp+rename atomicity.
#
# We now keep the cache in memory after the first read. All get/set
# operations hit `_PAYLOAD` directly under `_LOCK`; the disk file is only
# consulted (a) lazily on first access, (b) when the file's mtime changed
# beneath us — typically because a sibling uvicorn worker wrote new
# entries — and (c) on each set, which atomically rewrites the full
# payload via tmp+rename.
#
# `_LOCK` is re-entrant so the stale-entry deletion path inside
# `get_cached_deep_comments` can call `_flush_to_disk_locked` without
# self-deadlock.
_LOCK = threading.RLock()
_LOADED = False
_PAYLOAD: dict[str, Any] = {
    "schema_version": CACHE_SCHEMA_VERSION,
    "entries": {},
}
# Last observed mtime of the on-disk cache file. Drives the stat()-based
# refresh in `_ensure_loaded_or_refresh`. Stays at 0.0 when the file
# doesn't exist (handled symmetrically in the refresh logic).
_FILE_MTIME: float = 0.0


def get_cached_deep_comments(page_url: str, max_comments: int) -> list[dict[str, Any]] | None:
    if not _cache_enabled():
        return None

    _ensure_loaded_or_refresh()

    cache_key = _cache_key(page_url)
    with _LOCK:
        entry = _PAYLOAD.get("entries", {}).get(cache_key)
        if not isinstance(entry, dict):
            return None

        now = time.time()
        ttl = _cache_ttl_seconds()
        created_at = float(entry.get("created_at") or 0)
        if ttl > 0 and now - created_at > ttl:
            entries = _PAYLOAD.get("entries")
            if isinstance(entries, dict):
                entries.pop(cache_key, None)
            _flush_to_disk_locked()
            return None

        if int(entry.get("schema_version") or 0) != CACHE_SCHEMA_VERSION:
            return None

        comments = entry.get("comments")
        if not isinstance(comments, list) or not comments:
            return None

        cached_limit = int(entry.get("max_comments") or len(comments))
        if len(comments) < max_comments and cached_limit < max_comments:
            return None

        logger.info(
            "[DEEP CACHE][hit] %s",
            {
                "url": page_url,
                "normalized_url": entry.get("normalized_url"),
                "cached_count": len(comments),
                "requested": max_comments,
            },
        )
        return [dict(comment) for comment in comments[:max_comments] if isinstance(comment, dict)]


def set_cached_deep_comments(page_url: str, max_comments: int, comments: list[dict[str, Any]]) -> None:
    if not _cache_enabled() or not comments:
        return

    _ensure_loaded_or_refresh()

    normalized_url = normalize_cache_url(page_url)
    cache_key = _cache_key(page_url)
    new_entry = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "created_at": time.time(),
        "url": page_url,
        "normalized_url": normalized_url,
        "max_comments": max_comments,
        "count": len(comments),
        "comments": [dict(comment) for comment in comments[:max_comments]],
    }

    with _LOCK:
        _PAYLOAD.setdefault("schema_version", CACHE_SCHEMA_VERSION)
        entries = _PAYLOAD.setdefault("entries", {})
        entries[cache_key] = new_entry
        _flush_to_disk_locked()

    logger.info(
        "[DEEP CACHE][set] %s",
        {
            "url": page_url,
            "normalized_url": normalized_url,
            "count": len(comments),
            "max_comments": max_comments,
        },
    )


def normalize_cache_url(page_url: str) -> str:
    parsed = urlparse(page_url)
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"

    filtered_query: list[tuple[str, str]] = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=False):
        lowered = key.lower()
        if lowered in TRACKING_QUERY_KEYS:
            continue
        if any(lowered.startswith(prefix) for prefix in TRACKING_QUERY_PREFIXES):
            continue
        filtered_query.append((key, value))

    query = urlencode(sorted(filtered_query))
    return urlunparse((scheme, netloc, path, "", query, ""))


def _cache_key(page_url: str) -> str:
    normalized = normalize_cache_url(page_url)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _cache_enabled() -> bool:
    return bool(integration_settings.DEEP_COMMENT_CACHE_ENABLED)


def _cache_ttl_seconds() -> int:
    return max(0, int(integration_settings.DEEP_COMMENT_CACHE_TTL_SECONDS))


def _cache_path() -> Path:
    configured = integration_settings.DEEP_COMMENT_CACHE_PATH
    if configured:
        return Path(configured)
    return PROJECT_ROOT / ".scraper_cache" / "deep_comments.json"


def _ensure_loaded_or_refresh() -> None:
    """
    Lazy initial load + stat()-based refresh for sibling-process writes.

    First call populates `_PAYLOAD['entries']` from disk. Subsequent
    calls compare the file's current mtime to what we loaded last time;
    if a sibling uvicorn worker has written new entries the file mtime
    is newer, so we reload. A single `stat()` per cache call is cheap
    (microseconds) and gives multi-worker deployments eventual
    consistency without needing a true cross-process file lock.
    """
    global _LOADED, _FILE_MTIME

    path = _cache_path()
    try:
        current_mtime = path.stat().st_mtime
    except FileNotFoundError:
        current_mtime = 0.0
    except OSError:
        # Transient stat failure — keep the last-known mtime so we don't
        # spuriously reload on every call.
        current_mtime = _FILE_MTIME

    with _LOCK:
        if _LOADED and current_mtime == _FILE_MTIME:
            return

        if path.exists():
            payload: Any
            try:
                with path.open("r", encoding="utf-8") as handle:
                    payload = json.load(handle)
            except (OSError, json.JSONDecodeError):
                logger.warning("[DEEP CACHE][read_error] path=%s", path)
                payload = None

            if isinstance(payload, dict) and isinstance(payload.get("entries"), dict):
                _PAYLOAD["schema_version"] = payload.get("schema_version", CACHE_SCHEMA_VERSION)
                _PAYLOAD["entries"] = payload["entries"]
            else:
                _PAYLOAD["entries"] = {}
        else:
            _PAYLOAD["entries"] = {}

        _FILE_MTIME = current_mtime
        _LOADED = True


def _flush_to_disk_locked() -> None:
    """
    Write the in-memory payload to disk atomically.

    Caller MUST hold `_LOCK` (the RLock at module scope). Uses tmp+rename
    so a crash mid-write leaves the prior cache intact instead of
    corrupting the JSON. After rename we refresh `_FILE_MTIME` so the
    next `_ensure_loaded_or_refresh` doesn't treat our own write as a
    sibling-worker change and trigger a needless reload.
    """
    global _FILE_MTIME

    path = _cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        json.dump(_PAYLOAD, handle, ensure_ascii=False)
    tmp_path.replace(path)

    try:
        _FILE_MTIME = path.stat().st_mtime
    except OSError:
        pass


def _reset_cache_for_tests() -> None:
    """
    Drop the in-memory cache and force the next call to reload from disk.

    Tests that swap `DEEP_COMMENT_CACHE_PATH` to a tmp file would
    otherwise see the module-level state from earlier tests; this hook
    lets them start clean. Not part of the public scraper API.
    """
    global _LOADED, _FILE_MTIME
    with _LOCK:
        _PAYLOAD["schema_version"] = CACHE_SCHEMA_VERSION
        _PAYLOAD["entries"] = {}
        _FILE_MTIME = 0.0
        _LOADED = False
