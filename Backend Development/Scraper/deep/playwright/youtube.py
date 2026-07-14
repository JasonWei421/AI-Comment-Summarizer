"""
YouTube Playwright 深度抓取实现。
启动无头浏览器，滚动加载评论区，展开回复，采集所有可见评论。
"""

from __future__ import annotations

import time

from Model.models.schemas import AnalysisCancelledError

from ...config.scraper_models import (
    CommentItem,
    DEFAULT_HEADERS,
    FALLBACK_USER_AGENTS,
    PLAYWRIGHT_TIMEOUT,
)
from ...config.platform_config import get_platform_config
from ...utils.scraper_utils import (
    clean_text,
    dedupe_comments,
    extract_youtube_replies_count_from_text,
    normalize_timestamp,
    parse_compact_number,
)
from ...utils.pw_utils import (
    dismiss_consent_dialog,
    check_anti_bot,
    read_first_locator_text,
    extract_comment_from_container,
    expand_reply_buttons,
    collect_replies_from_thread,
)


def _check_cancelled(cancel_event, stage: str) -> None:
    if cancel_event and cancel_event.is_set():
        print(f"[youtube_pw] cancelled at {stage}")
        raise AnalysisCancelledError("Analysis task was cancelled by the user.")


def collect_comments_from_page(page, max_comments: int) -> list[CommentItem]:
    """从当前 Playwright 页面中采集所有可见的 YouTube 评论。"""
    config = get_platform_config("YouTube")
    comments: list[CommentItem] = []
    threads = page.locator(config["comment_container"])
    count = min(threads.count(), max_comments * 2)

    for i in range(count):
        if len(comments) >= max_comments:
            break
        try:
            thread = threads.nth(i)
            top = extract_comment_from_container(
                thread, platform="YouTube",
                is_reply=False, reply_depth=0, fallback_id=f"thread-{i}",
            )
            if not top:
                continue
            if top.source_comment_id is None:
                top.source_comment_id = f"thread-{i}"

            # 读取回复数
            replies_text = read_first_locator_text(
                thread, config.get("replies_count_text", [])
            )
            top.replies_count = extract_youtube_replies_count_from_text(replies_text)
            comments.append(top)

            # 收集回复
            for reply in collect_replies_from_thread(thread, top.source_comment_id, platform="YouTube", max_replies=12):
                if len(comments) >= max_comments:
                    break
                comments.append(reply)
        except Exception:
            continue

    return dedupe_comments(comments)[:max_comments]


def collect_top_comments_fast(page, max_comments: int) -> list[CommentItem]:
    """Collect visible top-level YouTube comments with one browser-side DOM pass."""
    try:
        raw_items = page.evaluate(
            """
            (maxComments) => {
                const clean = (value) => (value || '').replace(/\\s+/g, ' ').trim();
                const firstText = (root, selectors) => {
                    for (const selector of selectors) {
                        const node = root.querySelector(selector);
                        const text = clean(node && (node.innerText || node.textContent));
                        if (text) return text;
                    }
                    return '';
                };
                const threads = Array.from(document.querySelectorAll('ytd-comment-thread-renderer'));
                return threads.slice(0, maxComments).map((thread, index) => {
                    const text = firstText(thread, [
                        '#content-text',
                        '#expander #content-text',
                        'yt-attributed-string#content-text',
                        'yt-formatted-string#content-text'
                    ]);
                    const author = firstText(thread, [
                        '#author-text span',
                        '#author-text',
                        'a#author-text span',
                        'a#author-text'
                    ]);
                    const timestamp = firstText(thread, [
                        '#published-time-text a',
                        '#published-time-text',
                        'a[href*="lc="]'
                    ]);
                    const likes = firstText(thread, [
                        '#vote-count-middle',
                        '#toolbar #vote-count-middle'
                    ]);
                    const repliesText = firstText(thread, [
                        '#more-replies',
                        'ytd-button-renderer#more-replies',
                        '#replies #more-replies',
                        '#replies yt-formatted-string',
                        'button[aria-label*="repl"]',
                        'button[aria-label*="reply"]'
                    ]);
                    const anchor = thread.querySelector('a[href*="lc="]');
                    const href = anchor ? anchor.getAttribute('href') || '' : '';
                    const sourceId = href.includes('lc=') ? href.split('lc=')[1].split('&')[0] : `thread-${index}`;
                    return { text, author, timestamp, likes, repliesText, sourceId, index };
                }).filter((item) => item.text);
            }
            """,
            max_comments,
        )
    except Exception:
        return collect_comments_from_page(page, max_comments=max_comments)

    comments: list[CommentItem] = []
    for item in raw_items or []:
        text = clean_text(item.get("text"))
        if not text:
            continue
        likes = parse_compact_number(item.get("likes")) or 0
        replies_count = extract_youtube_replies_count_from_text(item.get("repliesText"))
        source_comment_id = item.get("sourceId") or f"thread-{item.get('index')}"
        author = clean_text(item.get("author")) or None
        comments.append(
            CommentItem(
                text=text,
                source_comment_id=source_comment_id,
                timestamp=normalize_timestamp(clean_text(item.get("timestamp"))) or None,
                likes=likes,
                replies_count=replies_count,
                score=likes,
                is_reply=False,
                reply_depth=0,
                user={"display_name": author, "account_age_days": None, "country": None},
                metadata={
                    "platform": "YouTube",
                    "source": "playwright_fast_dom",
                    "comment_id": source_comment_id,
                    "author": author,
                },
            )
        )

    return dedupe_comments(comments)[:max_comments]


def _count_youtube_threads(page) -> int:
    """
    Cheap thread count: one `querySelectorAll(...).length` over CDP.

    Used to gate the heavy `collect_top_comments_fast` call inside the
    scroll loop. The full collect serializes 5 firstText queries × N
    threads (typically 50–500 ms once N grows past ~50); this counter
    is sub-ms per round, and the only round-by-round value the
    stop-conditions actually need is the count, not the list shape.
    """
    try:
        result = page.evaluate(
            "() => document.querySelectorAll('ytd-comment-thread-renderer').length"
        )
        return int(result or 0)
    except Exception:
        return 0


def scrape_youtube_with_playwright(
    page_url: str,
    max_comments: int = 100,
    cancel_event=None,
) -> list[CommentItem]:
    """YouTube Deep 模式核心：启动 Playwright 浏览器，滚动加载评论。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return []

    config = get_platform_config("YouTube")
    scroll = config["scroll"]
    collected: list[CommentItem] = []
    max_retries = 2
    target_stop_count = max_comments
    section_load_wait_ms = int(scroll.get("section_load_wait_ms", 1600))
    phase2_distance = int(scroll.get("phase2_distance", 4200))
    phase2_wait_ms = int(scroll.get("phase2_wait_ms", 1400))
    final_expand_clicks = int(scroll.get("final_expand_clicks", 18))
    no_progress_timeout = int(scroll.get("no_progress_timeout", 28))
    zero_comment_patience = int(scroll.get("zero_comment_patience", 18))
    stable_threshold = int(scroll.get("stable_threshold", 8))
    low_progress_stable_threshold = int(scroll.get("low_progress_stable_threshold", 12))
    low_progress_timeout = int(scroll.get("low_progress_timeout", max(no_progress_timeout * 2, 45)))
    min_stable_count = max(max_comments, int(scroll.get("min_stable_count", max_comments)))

    for attempt in range(max_retries):
        try:
            _check_cancelled(cancel_event, f"attempt_{attempt + 1}_start")
            ua = DEFAULT_HEADERS["User-Agent"] if attempt == 0 else FALLBACK_USER_AGENTS[attempt % len(FALLBACK_USER_AGENTS)]

            with sync_playwright() as pw:
                _check_cancelled(cancel_event, f"attempt_{attempt + 1}_before_launch")
                browser = pw.chromium.launch(
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                )
                _check_cancelled(cancel_event, f"attempt_{attempt + 1}_after_launch")
                page = browser.new_page(user_agent=ua, viewport={"width": 1440, "height": 1200})
                page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")

                start_time = time.time()
                _check_cancelled(cancel_event, f"attempt_{attempt + 1}_before_goto")
                page.goto(page_url, wait_until="domcontentloaded", timeout=60000)
                _check_cancelled(cancel_event, f"attempt_{attempt + 1}_after_goto")
                page.wait_for_timeout(2500)
                _check_cancelled(cancel_event, f"attempt_{attempt + 1}_after_initial_wait")

                dismiss_consent_dialog(page, platform="YouTube")
                _check_cancelled(cancel_event, f"attempt_{attempt + 1}_after_consent")

                if check_anti_bot(page):
                    print(f"[youtube_pw] 反爬拦截 (attempt {attempt + 1})，准备重试")
                    browser.close()
                    continue

                # ── Phase 1：滚动到评论区 ──
                comments_loaded = False
                for _ in range(scroll["phase1_max_rounds"]):
                    _check_cancelled(cancel_event, "phase1_round_start")
                    if time.time() - start_time > PLAYWRIGHT_TIMEOUT:
                        break
                    page.mouse.wheel(0, scroll["phase1_distance"])
                    _check_cancelled(cancel_event, "phase1_after_scroll")
                    page.wait_for_timeout(scroll["phase1_wait_ms"])
                    _check_cancelled(cancel_event, "phase1_after_wait")
                    if page.locator(config["comments_section"]).count() > 0:
                        comments_loaded = True
                        break

                if not comments_loaded:
                    browser.close()
                    if attempt < max_retries - 1:
                        continue
                    return []

                section = page.locator(config["comments_section"]).first
                if section.count() > 0:
                    section.scroll_into_view_if_needed()
                    _check_cancelled(cancel_event, "section_after_scroll_into_view")
                    page.wait_for_timeout(section_load_wait_ms)
                    _check_cancelled(cancel_event, "section_after_wait")

                # ── Phase 2：持续滚动加载评论 ──
                previous_count = 0
                stable_rounds = 0
                last_progress_time = time.time()
                max_scroll_rounds = max(scroll["phase1_max_rounds"], min(90, max(40, (max_comments // 25) * 9)))

                for round_idx in range(max_scroll_rounds):
                    _check_cancelled(cancel_event, f"phase2_round_{round_idx}_start")
                    if cancel_event and cancel_event.is_set():
                        print("[youtube_pw] 检测到取消信号，停止滚动")
                        break
                    if time.time() - start_time > PLAYWRIGHT_TIMEOUT:
                        print("[youtube_pw] 超过总超时限制，返回已有评论")
                        break
                    seconds_since_progress = time.time() - last_progress_time
                    if seconds_since_progress > no_progress_timeout and previous_count >= target_stop_count:
                        print(f"[youtube_pw] {no_progress_timeout}s 无新评论，停止滚动（当前 {previous_count} 条）")
                        break

                    if (
                        previous_count > 0
                        and seconds_since_progress > low_progress_timeout
                        and stable_rounds >= low_progress_stable_threshold
                    ):
                        print(
                            f"[youtube_pw] {low_progress_timeout}s no new comments, "
                            f"stop at {previous_count}"
                        )
                        break

                    round_wait_ms = _youtube_round_wait_ms(
                        base_wait_ms=phase2_wait_ms,
                        round_idx=round_idx,
                        stable_rounds=stable_rounds,
                        previous_count=previous_count,
                        target_stop_count=target_stop_count,
                    )
                    _scroll_youtube_comments(page, distance=phase2_distance, round_idx=round_idx)
                    _check_cancelled(cancel_event, f"phase2_round_{round_idx}_after_scroll")
                    page.wait_for_timeout(round_wait_ms)
                    _check_cancelled(cancel_event, f"phase2_round_{round_idx}_after_wait")

                    # Per-round: only the count is needed for stop-conditions.
                    # Defer the heavy per-field DOM walk to (a) the round we
                    # actually break on, or (b) the round the count grows.
                    current_count = _count_youtube_threads(page)
                    _check_cancelled(cancel_event, f"phase2_round_{round_idx}_after_count")

                    if current_count >= max_comments:
                        collected = collect_top_comments_fast(page, max_comments=max_comments)
                        previous_count = max(previous_count, len(collected))
                        print(f"[youtube_pw] 达到目标 {max_comments} 条，停止")
                        break

                    if current_count > previous_count:
                        # Count grew → there is genuinely new content to
                        # extract, so refresh the `collected` snapshot.
                        collected = collect_top_comments_fast(page, max_comments=max_comments)
                        previous_count = max(current_count, len(collected))
                        stable_rounds = 0
                        last_progress_time = time.time()
                    else:
                        stable_rounds += 1
                        if current_count == 0 and stable_rounds >= zero_comment_patience:
                            print("[youtube_pw] 15 轮后仍无评论，放弃")
                            break
                        if (
                            current_count > 0
                            and stable_rounds >= low_progress_stable_threshold
                            and time.time() - last_progress_time > low_progress_timeout
                        ):
                            # About to break on a plateau: ensure `collected`
                            # reflects the latest DOM, not whatever snapshot
                            # the last growth round produced.
                            if len(collected) < current_count:
                                collected = collect_top_comments_fast(page, max_comments=max_comments)
                            print(
                                f"[youtube_pw] comment count stuck at {current_count} "
                                f"for {stable_rounds} rounds, stop"
                            )
                            break
                        stable_stop_floor = max(target_stop_count, min(max_comments, min_stable_count))
                        if current_count >= stable_stop_floor and stable_rounds >= stable_threshold:
                            if len(collected) < current_count:
                                collected = collect_top_comments_fast(page, max_comments=max_comments)
                            print(f"[youtube_pw] 评论稳定在 {current_count} 条，停止")
                            break

                    if round_idx % 10 == 0:
                        print(f"[youtube_pw] 第 {round_idx} 轮，当前 {current_count} 条评论")

                # ── Phase 3：最终收尾 ──
                _check_cancelled(cancel_event, "phase3_start")
                if not cancel_event or not cancel_event.is_set():
                    if len(collected) < max_comments:
                        expand_reply_buttons(page, platform="YouTube", cancel_event=cancel_event, max_clicks=final_expand_clicks)
                        _check_cancelled(cancel_event, "phase3_after_expand")
                        page.wait_for_timeout(1200)
                        _check_cancelled(cancel_event, "phase3_after_wait")
                    final = collect_comments_from_page(page, max_comments=max_comments)
                    _check_cancelled(cancel_event, "phase3_after_collect")
                    if len(final) > len(collected):
                        collected = final

                browser.close()

            if collected:
                break

        except AnalysisCancelledError:
            raise
        except Exception as exc:
            print(f"[youtube_pw] Playwright 异常: {type(exc).__name__} (attempt {attempt + 1}/{max_retries})")
            if attempt < max_retries - 1:
                continue
            break

    return collected


def _youtube_round_wait_ms(
    base_wait_ms: int,
    round_idx: int,
    stable_rounds: int,
    previous_count: int,
    target_stop_count: int,
) -> int:
    if stable_rounds >= 3:
        return base_wait_ms
    if previous_count >= target_stop_count:
        return max(1100, int(base_wait_ms * 0.9))
    if previous_count >= max(20, target_stop_count // 2):
        return max(900, int(base_wait_ms * 0.7))
    if round_idx < 5:
        return max(650, int(base_wait_ms * 0.5))
    return max(800, int(base_wait_ms * 0.6))


def _scroll_youtube_comments(page, distance: int, round_idx: int) -> None:
    try:
        page.evaluate(
            """
            () => {
                const visibleEnough = (el) => {
                    if (!el) return false;
                    const rect = el.getBoundingClientRect();
                    return rect.bottom > 0 && rect.top < window.innerHeight;
                };
                const continuations = Array.from(
                    document.querySelectorAll('ytd-continuation-item-renderer')
                );
                const continuation = continuations.find(visibleEnough) || continuations.at(-1);
                if (continuation) {
                    continuation.scrollIntoView({ block: 'center', behavior: 'instant' });
                    return;
                }

                const threads = Array.from(
                    document.querySelectorAll('ytd-comment-thread-renderer')
                );
                const lastThread = threads.at(-1);
                if (lastThread) {
                    lastThread.scrollIntoView({ block: 'end', behavior: 'instant' });
                    return;
                }

                const section = document.querySelector('ytd-comments, #comments');
                if (section) {
                    section.scrollIntoView({ block: 'end', behavior: 'instant' });
                    return;
                }

                window.scrollBy(0, Math.max(window.innerHeight, 1200));
            }
            """
        )
        if round_idx % 4 == 3:
            page.wait_for_timeout(300)
        page.mouse.wheel(0, distance)
    except Exception:
        page.mouse.wheel(0, distance)
