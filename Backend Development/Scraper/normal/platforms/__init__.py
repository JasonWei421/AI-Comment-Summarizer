"""Platform-specific normal-mode scrapers."""

from .agoda_reviews_normal import scrape_agoda_reviews_comments
from .amazon_reviews_normal import scrape_amazon_reviews
from .bestbuy_reviews_normal import scrape_bestbuy_reviews_comments
from .bilibili_normal import scrape_bilibili_comments
from .booking_reviews_normal import scrape_booking_reviews_comments
from .google_reviews_normal import scrape_google_reviews_comments
from .linkedin_normal import scrape_linkedin_comments
from .reddit_normal import merge_reddit_basic_sources, scrape_reddit_comments, scrape_reddit_dom_comments
from .social_comments_normal import scrape_facebook_comments, scrape_instagram_comments
from .x_normal import scrape_x_comments
from .youtube_normal import collect_youtube_comments, extract_youtube_initial_data, parse_youtube_dom
from .tiktok_normal import scrape_tiktok_comments

__all__ = [
    "scrape_agoda_reviews_comments",
    "scrape_amazon_reviews",
    "scrape_bestbuy_reviews_comments",
    "scrape_bilibili_comments",
    "scrape_booking_reviews_comments",
    "scrape_google_reviews_comments",
    "scrape_linkedin_comments",
    "merge_reddit_basic_sources",
    "scrape_reddit_comments",
    "scrape_reddit_dom_comments",
    "scrape_facebook_comments",
    "scrape_instagram_comments",
    "scrape_x_comments",
    "collect_youtube_comments",
    "extract_youtube_initial_data",
    "parse_youtube_dom",
    "scrape_tiktok_comments",
]
