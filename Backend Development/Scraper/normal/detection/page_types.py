"""
Page-type detection helpers for normal/basic scraping.

Known platforms increasingly expose multiple DOM templates under the same host.
This module adds a small amount of structure so platform adapters can branch on
page shape instead of relying only on broad selectors.
"""

from __future__ import annotations

from urllib.parse import urlparse

from bs4 import BeautifulSoup


def detect_normal_page_type(platform: str, page_url: str, html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    parsed = urlparse(page_url)
    path = (parsed.path or "").lower()
    query = (parsed.query or "").lower()

    if platform == "YouTube":
        if "ytinitialdata" in html.lower():
            return "video_initial_data"
        if soup.select_one("ytd-comment-thread-renderer, ytd-comment-view-model, ytd-comment-renderer"):
            return "video_comment_threads"
        if "watch" in path:
            return "video_watch_page"
        return "youtube_other"

    if platform == "X":
        if "/status/" in path:
            if soup.select_one("article[data-testid='tweet'], [data-testid='tweetText']"):
                return "status_thread"
            return "status_page"
        if soup.select_one("article[data-testid='tweet'], [data-testid='tweetText']"):
            return "timeline_feed"
        return "x_other"

    if platform == "TikTok":
        # Prefer specific TikTok comment markers over a generic [class*='comment']
        # match. The latter triggers on action buttons and recommended cards that
        # merely contain the word "comment" in a class name, which would mislabel
        # profile or feed pages as comment panels.
        tiktok_panel_selector = (
            "[data-e2e='comment-list'], "
            "[data-e2e='comment-item'], "
            "[data-e2e='search-comment-item'], "
            "[class*='CommentObjectWrapper'], "
            "[class*='CommentItemContainer'], "
            "[class*='CommentListContainer']"
        )
        if "/video/" in path:
            if soup.select_one(tiktok_panel_selector):
                return "video_comment_panel"
            return "video_page"
        if any(marker in path for marker in ("/@", "/tag/", "/music/")):
            return "profile_or_feed_page"
        if soup.select_one(tiktok_panel_selector):
            return "video_comment_panel"
        return "tiktok_other"

    if platform == "LinkedIn":
        has_embed_comments = bool(
            soup.select_one("section.comment, [class*='comment-with-action' i], .comment__body")
        )
        # Logged-in feed view selectors. Either path independently signals
        # that comments are visible somewhere in the captured DOM.
        # `componentkey^="replaceableComment_"` catches the current
        # obfuscated build where every visible class name is hashed and
        # the React renderer's componentkey attribute is the only durable
        # comment marker.
        has_feed_comments = bool(
            soup.select_one(
                ".comments-comment-entity, .comments-comment-item, "
                "[class*='comments-comment-entity' i], "
                "[componentkey^='replaceableComment_']"
            )
        )

        if has_embed_comments or has_feed_comments:
            # Single-post URLs anchor to one subject; full-document scope
            # is fine — keep the existing label so downstream dispatch and
            # logging unchanged.
            if "/posts/" in path or "/feed/update/" in path or "/pulse/" in path:
                return "linkedin_post_comments"
            # /feed/, /in/{slug}, etc. — multiple post cards rendered. The
            # parser narrows to whichever card has its comments expanded.
            return "linkedin_feed_focused_post"

        if "/posts/" in path or "/feed/update/" in path:
            return "linkedin_post_page"
        return "linkedin_other"

    if platform == "Bilibili":
        if soup.select_one("bili-comment-renderer, bili-comment-thread-renderer"):
            return "comment_web_component"
        if soup.select_one(".reply-list .reply-item, #commentapp .reply-item, .list-item.reply-wrap"):
            return "legacy_reply_list"
        if any(marker in path for marker in ("/opus/", "/read/", "/t.bilibili.com", "/space.bilibili.com")):
            return "dynamic_or_article"
        if "/video/" in path or path.startswith("/bangumi") or path.startswith("/play"):
            return "video_page"
        return "bilibili_other"

    if platform == "GoogleReviews":
        if "google." in parsed.netloc.lower() and path.startswith("/maps"):
            if soup.select_one("div[role='feed'], div.jftiEf, div[data-review-id]"):
                return "maps_review_panel"
            return "maps_place_page"
        if any(marker in query for marker in ("cid=", "ludocid=", "lrd=")):
            return "review_lookup_page"
        return "google_other"

    if platform == "AmazonReviews":
        if "/product-reviews/" in path:
            return "review_list_page"
        if soup.select_one("[data-hook='see-all-reviews-link-foot'], a[href*='/product-reviews/']"):
            return "product_page_with_review_summary"
        return "product_page"

    if platform == "BestBuy":
        if soup.select_one("li.review-item, div.review-item, [data-review-id], [data-testid*='review' i]"):
            return "bestbuy_review_page"
        if "reviews" in path or "reviews" in query:
            return "bestbuy_review_tab"
        return "bestbuy_product_page"

    if platform == "BookingReviews":
        if soup.select_one("[data-testid='review-card'], [data-testid='review-item'], [data-review-id]"):
            return "booking_review_page"
        if "tab-reviews" in page_url.lower() or "review" in query:
            return "booking_review_tab"
        return "booking_other"

    if platform == "FacebookComments":
        if soup.select_one("div[aria-label*='Comment by' i], div[role='article'][aria-label*='comment' i], div[data-testid*='comment' i]"):
            return "facebook_comment_thread"
        if "/posts/" in path or "/videos/" in path or "story_fbid" in query:
            return "facebook_post_page"
        return "facebook_other"

    if platform == "InstagramComments":
        if soup.select_one("article ul li, div[role='dialog'] ul li, [data-testid*='comment' i], [class*='comment' i]"):
            return "instagram_comment_thread"
        if "/p/" in path or "/reel/" in path or "/tv/" in path:
            return "instagram_post_page"
        return "instagram_other"

    if platform == "AgodaReviews":
        if soup.select_one("[data-review-id], [data-testid*='review' i], [class*='Review-comment' i], [class*='review-card' i]"):
            return "agoda_review_page"
        if "review" in path or "review" in query:
            return "agoda_review_tab"
        return "agoda_property_page"

    if platform == "Reddit":
        if soup.select_one("shreddit-comment"):
            return "shreddit_thread"
        if soup.select_one("div[data-testid='comment']"):
            return "legacy_dom_thread"
        if "/comments/" in path:
            return "post_page"
        if soup.select_one("shreddit-comment, div[data-testid='comment']"):
            return "comment_thread"
        return "reddit_other"

    html_lower = html.lower()
    if (
        "bazaarvoice" in html_lower
        or soup.select_one("[class*='bv-' i], [id*='bv-' i], [data-bv-show]")
        or "authentic reviews" in soup.get_text(" ", strip=True).lower()
    ):
        return "review_widget_page"

    if soup.select_one("[itemtype*='Review' i], [itemtype*='Comment' i]"):
        return "structured_review_page"
    if soup.select_one("[data-testid*='review' i], [data-testid*='comment' i]"):
        return "testid_review_page"
    if soup.select_one("[class*='review' i], [class*='comment' i], [id*='review' i], [id*='comment' i]"):
        return "selector_review_page"
    return "generic_page"
