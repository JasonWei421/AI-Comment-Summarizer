"""
Playwright 专用工具函数。
反爬检测、Cookie 弹窗处理、从页面 DOM 元素中读取评论内容。

只有 Deep 模式会用到这个文件，Normal 模式不需要 Playwright。
"""

from __future__ import annotations

from ..config.scraper_models import CommentItem
from ..config.platform_config import get_platform_config
from .scraper_utils import (
    clean_text,
    looks_like_comment,
    normalize_timestamp,
    parse_compact_number,
    extract_youtube_replies_count_from_text,
)


# ═══════════════════════════════════════════════════════════════════════════════
# Cookie 同意弹窗处理
# ═══════════════════════════════════════════════════════════════════════════════

def dismiss_consent_dialog(page, platform: str = "YouTube") -> None:
    """
    处理 Cookie 同意弹窗（YouTube / Google 等）。
    从 platform_config 读取按钮选择器。
    """
    config = get_platform_config(platform)
    selectors = config.get("consent_buttons", [])
    for sel in selectors:
        try:
            btn = page.locator(sel).first
            if btn.count() > 0 and btn.is_visible():
                btn.click()
                page.wait_for_timeout(2000)
                print("[pw_utils] 已关闭 cookie 同意弹窗")
                return
        except Exception:
            continue


# ═══════════════════════════════════════════════════════════════════════════════
# 反爬检测
# ═══════════════════════════════════════════════════════════════════════════════

def check_anti_bot(page) -> bool:
    """
    检查页面是否被反爬拦截。
    只检查 title 和页面长度，不扫描 HTML 内容（YouTube JS 本身含 'captcha' 会误判）。
    """
    try:
        title = (page.title() or "").lower()
        if any(s in title for s in ["access denied", "403", "blocked", "verify"]):
            print(f"[pw_utils] 页面 title 异常: {page.title()}")
            return True
        content_len = len(page.content())
        if content_len < 200:
            print(f"[pw_utils] 页面内容过短: {content_len} 字符")
            return True
    except Exception as e:
        print(f"[pw_utils] check_anti_bot 异常: {e}")
    return False


# ═══════════════════════════════════════════════════════════════════════════════
# DOM 元素读取
# ═══════════════════════════════════════════════════════════════════════════════

def read_first_locator_text(container, selectors: list[str]) -> str:
    """按优先级尝试多个 CSS 选择器，返回第一个有文本的结果。"""
    for selector in selectors:
        try:
            loc = container.locator(selector).first
            if loc.count() == 0:
                continue
            text = loc.inner_text()
            if text:
                return text
        except Exception:
            continue
    return ""


def extract_comment_from_container(
    container,
    *,
    platform: str = "YouTube",
    is_reply: bool,
    reply_depth: int,
    parent_comment_id: str | None = None,
    fallback_id: str | None = None,
) -> CommentItem | None:
    """从 Playwright 定位到的评论容器中提取一条评论。选择器从 platform_config 读取。"""
    config = get_platform_config(platform)

    text = read_first_locator_text(container, config.get("text", []))
    text = clean_text(text)
    if not looks_like_comment(text):
        return None

    author = read_first_locator_text(container, config.get("author", []))
    published_time = read_first_locator_text(container, config.get("timestamp", []))
    likes_text = read_first_locator_text(container, config.get("likes", []))
    likes_count = parse_compact_number(likes_text) or 0

    dom_id = None
    try:
        dom_id = container.get_attribute("id")
    except Exception:
        pass

    return CommentItem(
        source_comment_id=dom_id or fallback_id,
        parent_comment_id=parent_comment_id,
        text=text,
        timestamp=normalize_timestamp(published_time),
        likes=likes_count,
        replies_count=0,
        score=likes_count,
        is_reply=is_reply,
        reply_depth=reply_depth,
        user={"display_name": author or None, "account_age_days": None, "country": None},
        metadata={"platform": platform, "source": "playwright"},
    )


# ═══════════════════════════════════════════════════════════════════════════════
# YouTube 回复展开 & 收集
# ═══════════════════════════════════════════════════════════════════════════════

def expand_reply_buttons(page, platform: str = "YouTube", cancel_event=None, max_clicks: int = 12) -> None:
    """点击 'View replies' / 'More replies' 按钮展开回复。选择器从 platform_config 读取。"""
    config = get_platform_config(platform)
    selectors = config.get("reply_button", [])
    clicks = 0
    for selector in selectors:
        if clicks >= max_clicks:
            break
        try:
            loc = page.locator(selector)
            for idx in range(min(loc.count(), max_clicks - clicks)):
                if cancel_event and cancel_event.is_set():
                    return
                try:
                    btn = loc.nth(idx)
                    if not btn.is_visible():
                        continue
                    btn.scroll_into_view_if_needed()
                    page.wait_for_timeout(300)
                    btn.click(timeout=2000)
                    page.wait_for_timeout(1200)
                    clicks += 1
                except Exception:
                    continue
        except Exception:
            continue


def collect_replies_from_thread(
    thread,
    parent_comment_id: str | None,
    platform: str = "YouTube",
    max_replies: int = 20,
) -> list[CommentItem]:
    """从一个评论线程中收集回复。选择器从 platform_config 读取。"""
    config = get_platform_config(platform)
    replies: list[CommentItem] = []
    seen: set[str] = set()

    selectors = config.get("reply_container", [])
    for selector in selectors:
        try:
            loc = thread.locator(selector)
            for idx in range(min(loc.count(), max_replies)):
                parsed = extract_comment_from_container(
                    loc.nth(idx),
                    platform=platform,
                    is_reply=True,
                    reply_depth=1,
                    parent_comment_id=parent_comment_id,
                    fallback_id=f"{parent_comment_id or 'thread'}-reply-{idx}",
                )
                if not parsed:
                    continue
                key = parsed.text.strip().lower()
                if key in seen:
                    continue
                seen.add(key)
                replies.append(parsed)
        except Exception:
            continue
    return replies
