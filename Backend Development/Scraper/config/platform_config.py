"""
平台配置 —— 各平台的 CSS 选择器和 Playwright 滚动参数。

所有平台特有的"去哪找评论"规则集中在这里。
新增平台时只需要在 PLATFORM_SELECTORS 中加一个 key，不需要改抓取逻辑。
"""

PLATFORM_SELECTORS = {
    "YouTube": {
        # ── 评论区定位 ──
        "comments_section": "ytd-comments, #comments",
        "comment_container": "ytd-comment-thread-renderer",

        # ── 评论内容（按优先级尝试）──
        "text": [
            "#content-text",
            "#expander #content-text",
            "yt-attributed-string#content-text",
            "yt-formatted-string#content-text",
        ],
        "author": [
            "#author-text span",
            "#author-text",
            "a#author-text span",
            "a#author-text",
        ],
        "timestamp": [
            "#published-time-text a",
            "#published-time-text",
            "a[href*='lc=']",
        ],
        "likes": [
            "#vote-count-middle",
            "#toolbar #vote-count-middle",
        ],

        # ── 回复相关 ──
        "reply_button": [
            "ytd-comment-replies-renderer #more-replies button",
            "ytd-comment-replies-renderer tp-yt-paper-button",
            "#more-replies button",
            "#more-replies tp-yt-paper-button",
            "button[aria-label*='repl']",
            "button[aria-label*='reply']",
        ],
        "reply_container": [
            "#replies ytd-comment-view-model",
            "#replies ytd-comment-renderer",
            "ytd-comment-replies-renderer ytd-comment-view-model",
            "ytd-comment-replies-renderer ytd-comment-renderer",
        ],
        "replies_count_text": [
            "#more-replies",
            "ytd-button-renderer#more-replies",
            "#replies #more-replies",
            "#replies yt-formatted-string",
            "button[aria-label*='repl']",
            "button[aria-label*='reply']",
        ],

        # ── Cookie 同意弹窗按钮 ──
        "consent_buttons": [
            "button[aria-label*='Accept']",
            "button[aria-label*='accept']",
            "button:has-text('Accept all')",
            "button:has-text('Accept All')",
            "button:has-text('I agree')",
            "button:has-text('Agree')",
            "tp-yt-paper-button:has-text('Accept')",
            "[aria-label='Agree to the use of cookies and other data for the purposes described']",
            "form[action*='consent'] button",
        ],

        # ── Playwright 滚动参数 ──
        "scroll": {
            "phase1_distance": 5000,
            "phase1_wait_ms": 1600,
            "phase1_max_rounds": 18,
            "phase2_distance": 4200,
            "phase2_wait_ms": 1400,
            "section_load_wait_ms": 1600,
            "expand_interval": 4,
            "max_expand_clicks": 10,
            "final_expand_clicks": 18,
            "no_progress_timeout": 30,
            "low_progress_timeout": 60,
            "zero_comment_patience": 18,
            "stable_threshold": 8,
            "low_progress_stable_threshold": 12,
            "min_stable_count": 200,
        },
    },

    "Reddit": {
        # ── 评论容器（Reddit 新版用 shreddit-comment Web Component）──
        "comment_container": "shreddit-comment",

        # ── 评论内容 ──
        "text": [
            "[slot='comment'] p",
            "[slot='comment']",
            "div[data-testid='comment'] p",
            "div[data-testid='comment']",
            ".md p",
            ".md",
            "[id*='t1_'] .md",
        ],
        "author": [
            "a[href*='/user/']",
            "[data-testid='comment_author_link']",
        ],
        "timestamp": [
            "time",
            "a[data-click-id='timestamp']",
            "faceplate-timeago",
        ],
        "likes": [
            "faceplate-number[pretty]",
            "[score]",
            "shreddit-comment",   # score attribute on the element itself
        ],

        # ── 加载更多 ──
        "next_page": [
            "button:has-text('View more comments')",
            "button:has-text('More replies')",
            "button:has-text('more replies')",
            "[data-testid='load-more-comments']",
        ],

        # ── Playwright 滚动参数 ──
        "scroll": {
            "distance": 4000,
            "wait_ms": 1400,
            "max_rounds": 40,
        },
    },

    "X": {
        "comment_container": "article[data-testid='tweet'], div[data-testid='cellInnerDiv'] article[role='article']",
        "text": [
            "[data-testid='tweetText']",
            "[lang][dir='auto']",
        ],
        "author": [
            "[data-testid='User-Name']",
            "div[dir='ltr'][role='link']",
        ],
        "timestamp": [
            "time",
        ],
        "likes": [
            "button[data-testid='like']",
            "button[data-testid='unlike']",
            "[data-testid='like']",
            "[data-testid='unlike']",
        ],
        "next_page": [],
        "scroll": {
            "distance": 3200,
            "wait_ms": 1500,
            "max_rounds": 40,
        },
    },

    "Bilibili": {
        "comment_container": ".reply-item, .sub-reply-item, .list-item.reply-wrap",
        "text": [
            ".reply-content",
            ".reply-content-container .reply-content",
            ".reply-content-warp .reply-content",
            ".content",
        ],
        "author": [
            ".user-name",
            ".sub-user-name",
            ".name",
        ],
        "timestamp": [
            ".reply-time",
            ".sub-reply-time",
            "time",
        ],
        "likes": [
            ".reply-like",
            ".like .text",
            ".like-count",
            ".count",
        ],
        "next_page": [
            "button:has-text('展开更多')",
            "button:has-text('查看更多')",
            "button:has-text('加载更多')",
            ".end-footer .load-more",
        ],
        "scroll": {
            "distance": 3200,
            "wait_ms": 1300,
            "max_rounds": 35,
        },
    },

    "GoogleReviews": {
        "comment_container": "div[data-review-id], div.jftiEf, div.gws-localreviews__google-review",
        "text": [
            ".wiI7pd",
            ".MyEned",
            "[data-expandable-section] span",
            ".review-full-text",
            ".review-snippet",
        ],
        "author": [
            ".d4r55",
            ".TSUbDb a",
            "a[href*='/contrib/']",
        ],
        "timestamp": [
            ".rsqaWe",
            ".dehysf",
            "span[class*='rsqaWe']",
        ],
        "likes": [
            "button[aria-label*='helpful']",
            "span[aria-label*='helpful']",
        ],
        "next_page": [
            "button:has-text('More reviews')",
            "button:has-text('More')",
            "[role='button'][aria-label*='More reviews']",
        ],
        "scroll": {
            "distance": 2200,
            "wait_ms": 1300,
            "max_rounds": 35,
        },
    },

    "AmazonReviews": {
        "comment_container": "div[data-hook='review'], div.review",
        "text": [
            "span[data-hook='review-body']",
            "[data-hook='review-collapsed']",
            ".review-text-content span",
        ],
        "author": [
            "span.a-profile-name",
            ".a-profile-content",
        ],
        "timestamp": [
            "span[data-hook='review-date']",
        ],
        "likes": [
            "span[data-hook='helpful-vote-statement']",
        ],
        "next_page": [
            "li.a-last a",
            "a[aria-label*='Next page']",
        ],
        "scroll": {
            "distance": 2800,
            "wait_ms": 1200,
            "max_rounds": 30,
        },
    },

    "BestBuy": {
        "comment_container": "li.review-item, div.review-item, [data-review-id], [data-testid*='review' i]",
        "text": [
            ".review-content",
            ".review-text",
            ".ugc-review-body",
            "[data-testid*='review-text' i]",
            "[data-testid*='review-content' i]",
        ],
        "author": [
            ".ugc-author",
            ".reviewer-name",
            "[data-testid*='reviewer' i]",
            "[class*='author' i]",
        ],
        "timestamp": [
            ".review-date",
            "[data-testid*='review-date' i]",
            "time",
        ],
        "likes": [
            "[aria-label*='helpful' i]",
            "[class*='helpful' i]",
        ],
        "next_page": [
            "button:has-text('Show more reviews')",
            "button:has-text('Load more')",
            "a[aria-label*='Next']",
        ],
        "scroll": {
            "distance": 2800,
            "wait_ms": 1300,
            "max_rounds": 32,
        },
    },

    "FacebookComments": {
        "comment_container": "div[aria-label*='Comment by' i], div[role='article'][aria-label*='comment' i], div[data-testid*='comment' i]",
        "text": [
            "[dir='auto']",
            "span[lang]",
            "div[lang]",
        ],
        "author": [
            "a[role='link'] strong",
            "strong",
            "h3 a",
        ],
        "timestamp": [
            "time",
            "abbr",
            "a[href*='comment_id']",
        ],
        "likes": [
            "[aria-label*='like' i]",
            "[aria-label*='reaction' i]",
        ],
        "next_page": [
            "div[role='button']:has-text('View more comments')",
            "div[role='button']:has-text('View previous comments')",
            "span:has-text('View more comments')",
        ],
        "scroll": {
            "distance": 2600,
            "wait_ms": 1500,
            "max_rounds": 36,
        },
    },

    "InstagramComments": {
        "comment_container": "article ul li, div[role='dialog'] ul li, [data-testid*='comment' i], [class*='comment' i]",
        "text": [
            "span[dir='auto']",
            "[dir='auto']",
            "span",
        ],
        "author": [
            "h3 a",
            "a[role='link']",
            "strong",
        ],
        "timestamp": [
            "time",
        ],
        "likes": [
            "[aria-label*='like' i]",
            "[class*='like' i]",
        ],
        "next_page": [
            "button:has-text('View all comments')",
            "button:has-text('Load more comments')",
            "button:has-text('View replies')",
        ],
        "scroll": {
            "distance": 2200,
            "wait_ms": 1400,
            "max_rounds": 34,
        },
    },

    "AgodaReviews": {
        "comment_container": "[data-review-id], [data-testid*='review' i], [class*='Review-comment' i], [class*='review-card' i]",
        "text": [
            "[data-testid*='review-comment' i]",
            "[data-testid*='review-text' i]",
            "[class*='Review-comment-body' i]",
            "[class*='review-text' i]",
            "[class*='review-content' i]",
        ],
        "author": [
            "[data-testid*='reviewer' i]",
            "[class*='Review-comment-reviewer' i]",
            "[class*='reviewer' i]",
            "[class*='guest-name' i]",
        ],
        "timestamp": [
            "[data-testid*='review-date' i]",
            "[class*='review-date' i]",
            "time",
        ],
        "likes": [],
        "next_page": [
            "button:has-text('Show more')",
            "button:has-text('More reviews')",
            "button:has-text('Next')",
        ],
        "scroll": {
            "distance": 2600,
            "wait_ms": 1400,
            "max_rounds": 34,
        },
    },

    "Generic": {
        # ── 评论内容（通用选择器在 scraper_models.GENERIC_COMMENT_SELECTORS 中）──
        "text": [],
        "author": [],
        "timestamp": [],
        "likes": [],

        # ── 翻页 / 加载更多 ──
        "next_page": [
            "a[rel='next']",
            "button:has-text('Next')",
            "button:has-text('Load more')",
            "button:has-text('Show more')",
            "[class*='load-more']",
            "[class*='next-page']",
        ],

        # ── Cookie 同意弹窗（通用）──
        "consent_buttons": [
            "button[aria-label*='Accept']",
            "button:has-text('Accept all')",
            "button:has-text('Accept All')",
            "button:has-text('I agree')",
            "button:has-text('Agree')",
            "form[action*='consent'] button",
        ],

        # ── Playwright 滚动参数 ──
        "scroll": {
            "distance": 4000,
            "wait_ms": 1400,
            "max_rounds": 45,
        },
    },
}


def get_platform_config(platform: str) -> dict:
    """获取指定平台的配置，找不到则返回 Generic 配置。"""
    return PLATFORM_SELECTORS.get(platform, PLATFORM_SELECTORS["Generic"])
