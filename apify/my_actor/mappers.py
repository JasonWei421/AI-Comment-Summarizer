"""Platform-specific mapping to the router's unified comment schema.

Downstream Apify actors return different field names and nested structures.
These mappers convert each raw item into the dict returned by
``helpers.make_comment_item``.

Important:
- Mappers must be conservative: if a raw item does not contain usable text,
  return ``None``.
- When possible, include stable IDs (`source_comment_id`) so the backend can
  dedupe/merge data sources.
"""

from .helpers import extract_first_nonempty, extract_nested, make_comment_item


def map_youtube_item(raw: dict, page_url: str):
    """Map a YouTube comment/reply record to the unified schema."""
    item_type = str(raw.get("type") or "").strip().lower()
    if item_type and item_type not in {"comment", "reply"}:
        return None

    text = extract_first_nonempty(raw, ["comment", "text", "content", "body"])
    if not text:
        return None

    source_comment_id = extract_first_nonempty(raw, ["cid", "id", "commentId"])
    parent_comment_id = extract_first_nonempty(raw, ["replyToCid", "parentId", "parentCommentId"])
    reply_depth = 1 if (item_type == "reply" or parent_comment_id) else 0

    return make_comment_item(
        text=text,
        author=extract_first_nonempty(raw, ["author", "authorName", "authorUsername"]),
        timestamp=extract_first_nonempty(
            raw,
            ["publishedAt", "timestamp", "date", "createdAt", "publishedTimeText"],
        ),
        likes=extract_first_nonempty(raw, ["voteCount", "likes", "likeCount"]),
        title=extract_first_nonempty(raw, ["title", "videoTitle"]),
        source_url=extract_first_nonempty(raw, ["pageUrl", "url"]) or page_url,
        platform="YouTube",
        item_type=item_type or ("reply" if parent_comment_id else "comment"),
        parent_comment_id=parent_comment_id,
        reply_depth=reply_depth,
        source_comment_id=source_comment_id,
    )


def _strip_reddit_id_prefix(value):
    """Strip Reddit's "t1_" / "t3_" thing-type prefix from a comment or
    post id. Reddit's API attaches `t1_` to comment fullnames and `t3_`
    to post fullnames, but the frontend / DOM scraper extracts plain ids
    without prefix. Keeping the prefix in the cloud-side mapper would
    make the same comment scraped from both sources look like two
    distinct rows to downstream dedupe."""
    if not value:
        return value
    s = str(value)
    if s.startswith("t1_") or s.startswith("t3_"):
        return s[3:]
    return s


def _absolutize_reddit_url(value, fallback):
    """Turn a relative Reddit URL like "/r/sub/comments/.../id/" into an
    absolute one. clearpath/reddit-post-comments-bulk-scraper returns
    permalinks as relative paths; older actors returned them absolute.
    Falls back to `fallback` (typically the parent post URL we were
    called with) when value is empty or unrecognised."""
    if not value:
        return fallback
    s = str(value)
    if s.startswith("http://") or s.startswith("https://"):
        return s
    if s.startswith("/"):
        return f"https://www.reddit.com{s}"
    return fallback or s


def map_reddit_item(raw: dict, page_url: str):
    """Map a Reddit comment record to the unified schema.

    Reddit IDs sometimes include a `t1_` / `t3_` prefix; we strip these so IDs
    align with IDs extracted by other scrapers.
    """
    text = extract_first_nonempty(raw, ["body", "comment", "text", "content"])
    if not text:
        return None

    # Capture raw IDs first because the t1_/t3_ prefix is load-bearing
    # for type detection (t3_ parent = comment is top-level; t1_ parent
    # = comment is a reply). Strip the prefix afterwards so the canonical
    # IDs we hand downstream align with what the DOM-side scraper
    # produces — without that alignment the merge step double-counts the
    # same comment from cloud + local sources.
    source_comment_id_raw = extract_first_nonempty(raw, ["id", "commentId"])
    parent_comment_id_raw = extract_first_nonempty(raw, ["parentId", "parent_id"])
    depth = extract_first_nonempty(raw, ["depth", "replyDepth"])

    try:
        reply_depth = int(depth) if depth is not None else 0
    except (TypeError, ValueError):
        reply_depth = 1 if parent_comment_id_raw else 0

    item_type = (
        "reply"
        if parent_comment_id_raw
        and not str(parent_comment_id_raw).startswith("t3_")
        else "comment"
    )

    source_comment_id = _strip_reddit_id_prefix(source_comment_id_raw)
    parent_comment_id = _strip_reddit_id_prefix(parent_comment_id_raw)

    raw_source_url = extract_first_nonempty(raw, ["permalink", "url", "postUrl"])
    source_url = _absolutize_reddit_url(raw_source_url, page_url)

    return make_comment_item(
        text=text,
        author=extract_first_nonempty(raw, ["author", "authorName", "username"]),
        timestamp=extract_first_nonempty(
            raw,
            ["createdAt", "createdUtc", "created_utc", "timestamp", "date"],
        ),
        likes=extract_first_nonempty(raw, ["score", "ups", "likes", "likeCount"]),
        title=extract_first_nonempty(raw, ["postTitle", "title"]),
        source_url=source_url,
        platform="Reddit",
        item_type=item_type,
        parent_comment_id=parent_comment_id,
        reply_depth=reply_depth,
        source_comment_id=source_comment_id,
    )


def map_amazon_item(raw: dict, page_url: str):
    """Map an Amazon review record to the unified schema."""
    text = (
        extract_first_nonempty(
            raw,
            [
                "reviewDescription",
                "description",
                "reviewBody",
                "review_text",
                "reviewText",
                "text",
                "content",
                "body",
                "review",
            ],
        )
        or extract_nested(
            raw,
            [
                "review.reviewDescription",
                "review.description",
                "review.text",
                "data.reviewDescription",
                "data.description",
            ],
        )
    )

    if not text:
        return None

    author = (
        extract_first_nonempty(
            raw,
            [
                "reviewerName",
                "profileName",
                "author",
                "reviewer",
                "userName",
                "name",
            ],
        )
        or extract_nested(
            raw,
            [
                "reviewer.name",
                "user.name",
                "profile.name",
                "review.reviewerName",
                "data.reviewerName",
            ],
        )
    )

    timestamp = extract_first_nonempty(
        raw,
        [
            "reviewDate",
            "date",
            "timestamp",
            "createdAt",
            "reviewedAt",
            "reviewedIn",
        ],
    )

    likes = extract_first_nonempty(
        raw,
        [
            "helpfulVoteCount",
            "helpfulVotes",
            "reviewReaction",
            "likes",
            "likeCount",
            "votes",
            "helpful",
        ],
    )

    title = extract_first_nonempty(
        raw,
        [
            "reviewTitle",
            "title",
            "summary",
            "heading",
        ],
    )

    source_url = (
        extract_first_nonempty(
            raw,
            [
                "reviewUrl",
                "productUrl",
                "url",
                "sourceUrl",
            ],
        )
        or page_url
    )

    source_comment_id = extract_first_nonempty(
        raw,
        [
            "id",
            "reviewId",
            "reviewID",
            "review_id",
            "asinReviewId",
        ],
    )

    return make_comment_item(
        text=text,
        author=author,
        timestamp=timestamp,
        likes=likes,
        title=title,
        source_url=source_url,
        platform="AmazonReviews",
        item_type="comment",
        source_comment_id=source_comment_id,
    )


def map_google_maps_item(raw: dict, page_url: str):
    text = extract_first_nonempty(raw, ["text", "reviewText", "comment", "content"])
    if not text:
        return None

    return make_comment_item(
        text=text,
        author=extract_first_nonempty(raw, ["name", "reviewerName", "author", "userName"]),
        timestamp=extract_first_nonempty(
            raw,
            ["publishedAtDate", "publishedAt", "date", "datePublished", "time"],
        ),
        likes=extract_first_nonempty(raw, ["likesCount", "likes", "thumbsUpCount"]),
        title=extract_first_nonempty(raw, ["title", "placeName", "locationName"]),
        source_url=extract_first_nonempty(raw, ["reviewUrl", "url", "placeUrl"]) or page_url,
        platform="GoogleReviews",
        item_type="comment",
        source_comment_id=extract_first_nonempty(raw, ["reviewId", "id"]),
    )


def map_tiktok_item(raw: dict, page_url: str):
    text = extract_first_nonempty(raw, ["text", "comment", "content"])
    if not text:
        return None

    parent_comment_id = extract_first_nonempty(raw, ["parentId"])
    source_comment_id = extract_first_nonempty(raw, ["id"])
    item_type = "reply" if parent_comment_id else "comment"
    reply_depth = 1 if parent_comment_id else 0

    return make_comment_item(
        text=text,
        author=extract_nested(raw, ["user.username", "user.displayName"])
        or extract_first_nonempty(raw, ["author", "username"]),
        timestamp=extract_first_nonempty(raw, ["createdAt", "timestamp", "date"]),
        likes=extract_first_nonempty(raw, ["likeCount", "likes"]),
        title=None,
        source_url=extract_first_nonempty(raw, ["post.url", "url"]) or page_url,
        platform="TikTok",
        item_type=item_type,
        parent_comment_id=parent_comment_id,
        reply_depth=reply_depth,
        source_comment_id=source_comment_id,
    )


def map_google_play_item(raw: dict, page_url: str):
    text = extract_first_nonempty(raw, ["text", "content", "reviewText", "comment"])
    if not text:
        return None

    return make_comment_item(
        text=text,
        author=extract_first_nonempty(raw, ["userName", "author", "username", "reviewerName"]),
        timestamp=extract_first_nonempty(raw, ["at", "date", "createdAt", "timestamp"]),
        likes=extract_first_nonempty(raw, ["thumbsUpCount", "likes", "likeCount"]),
        title=extract_first_nonempty(raw, ["title", "reviewTitle"]),
        source_url=extract_first_nonempty(raw, ["url", "appUrl"]) or page_url,
        platform="GooglePlayReviews",
        item_type="comment",
        source_comment_id=extract_first_nonempty(raw, ["reviewId", "id"]),
    )


def map_bestbuy_item(raw: dict, page_url: str):
    text = extract_first_nonempty(raw, ["reviewText", "text", "content", "body", "review"])
    if not text:
        return None

    return make_comment_item(
        text=text,
        author=extract_first_nonempty(raw, ["author", "reviewerName", "userName", "username"]),
        timestamp=extract_first_nonempty(raw, ["date", "createdAt", "timestamp", "reviewDate"]),
        likes=extract_first_nonempty(
            raw,
            ["helpfulVoteCount", "helpfulVotes", "likes", "likeCount", "upVotes"],
        ),
        title=extract_first_nonempty(raw, ["title", "reviewTitle"]),
        source_url=extract_first_nonempty(raw, ["reviewUrl", "productUrl", "url"]) or page_url,
        platform="BestBuyReviews",
        item_type="comment",
        source_comment_id=extract_first_nonempty(raw, ["reviewId", "id"]),
    )


def build_booking_review_text(raw: dict) -> str | None:
    title = extract_first_nonempty(raw, ["reviewTitle", "title"])
    liked = extract_first_nonempty(raw, ["likedText", "liked", "positiveText"])
    disliked = extract_first_nonempty(raw, ["dislikedText", "disliked", "negativeText"])

    parts = []

    if title:
        parts.append(str(title).strip())

    if liked and str(liked).strip() not in {"-", "N/A", "n/a", "None", "null"}:
        parts.append(f"Liked: {str(liked).strip()}")

    if disliked and str(disliked).strip() not in {"-", "N/A", "n/a", "None", "null"}:
        parts.append(f"Disliked: {str(disliked).strip()}")

    text = "\n".join(parts).strip()
    return text or None


def map_booking_item(raw: dict, page_url: str):
    text = build_booking_review_text(raw)
    if not text:
        return None

    return make_comment_item(
        text=text,
        author=extract_first_nonempty(raw, ["userName", "author", "reviewerName", "name"]),
        timestamp=extract_first_nonempty(raw, ["reviewDate", "date", "createdAt", "timestamp"]),
        likes=0,
        title=extract_first_nonempty(raw, ["reviewTitle", "title"]),
        source_url=extract_first_nonempty(raw, ["url", "hotelUrl", "sourceUrl"]) or page_url,
        platform="BookingReviews",
        item_type="comment",
        source_comment_id=extract_first_nonempty(raw, ["id", "reviewId"]),
    )


def _sum_linkedin_reactions(raw: dict) -> int:
    engagement = raw.get("engagement")
    if not isinstance(engagement, dict):
        return 0

    total = 0

    reactions = engagement.get("reactions")
    if isinstance(reactions, list):
        for reaction in reactions:
            if not isinstance(reaction, dict):
                continue

            try:
                total += int(reaction.get("count") or 0)
            except (TypeError, ValueError):
                continue

    return total


def map_linkedin_post_comment_item(raw: dict, page_url: str):
    text = extract_first_nonempty(
        raw,
        [
            "commentary",
            "text",
            "comment",
            "commentText",
            "message",
            "content",
            "body",
            "description",
        ],
    )

    if not text:
        return None

    author = (
        extract_nested(
            raw,
            [
                "author.name",
                "author.fullName",
                "author.title",
                "profile.name",
                "profile.fullName",
                "user.name",
                "user.fullName",
            ],
        )
        or extract_first_nonempty(
            raw,
            [
                "authorName",
                "author",
                "userName",
                "username",
                "name",
                "profileName",
            ],
        )
    )

    timestamp = extract_first_nonempty(
        raw,
        [
            "createdAt",
            "postedAt",
            "publishedAt",
            "timestamp",
            "date",
            "time",
        ],
    )

    reaction_total = _sum_linkedin_reactions(raw)

    likes = (
        reaction_total
        or extract_nested(raw, ["engagement.likes", "engagement.likeCount"])
        or extract_first_nonempty(
            raw,
            [
                "likes",
                "likesCount",
                "likeCount",
                "reactionCount",
                "reactionsCount",
                "numLikes",
            ],
        )
    )

    source_comment_id = extract_first_nonempty(
        raw,
        [
            "id",
            "commentId",
            "commentUrn",
            "urn",
        ],
    )

    parent_comment_id = extract_first_nonempty(
        raw,
        [
            "parentCommentId",
            "parentId",
            "replyToCommentId",
            "replyTo",
        ],
    )

    item_type_raw = str(
        extract_first_nonempty(raw, ["type", "commentType"]) or ""
    ).strip().lower()

    item_type = "reply" if parent_comment_id or item_type_raw == "reply" else "comment"
    reply_depth = 1 if item_type == "reply" else 0

    return make_comment_item(
        text=text,
        author=author,
        timestamp=timestamp,
        likes=likes,
        title=extract_first_nonempty(
            raw,
            [
                "postTitle",
                "title",
                "postText",
            ],
        ),
        source_url=extract_first_nonempty(
            raw,
            [
                "postUrl",
                "url",
                "linkedinUrl",
                "sourceUrl",
            ],
        )
        or page_url,
        platform="LinkedInPostComments",
        item_type=item_type,
        parent_comment_id=parent_comment_id,
        reply_depth=reply_depth,
        source_comment_id=source_comment_id,
    )

def map_facebook_comment_item(
    raw: dict,
    page_url: str,
    *,
    parent_comment_id=None,
    reply_depth: int = 0,
):
    text = extract_first_nonempty(
        raw,
        [
            "text",
            "comment",
            "message",
            "content",
            "body",
            "description",
        ],
    )

    if not text:
        return None

    author = extract_first_nonempty(
        raw,
        [
            "profileName",
            "author",
            "authorName",
            "userName",
            "username",
            "name",
        ],
    ) or extract_nested(
        raw,
        [
            "profile.name",
            "author.name",
            "user.name",
        ],
    )

    timestamp = extract_first_nonempty(
        raw,
        [
            "date",
            "timestamp",
            "createdAt",
            "created_time",
            "publishedAt",
        ],
    )

    likes = extract_first_nonempty(
        raw,
        [
            "likesCount",
            "likes",
            "likeCount",
            "reactionCount",
            "reactionsCount",
        ],
    )

    source_comment_id = extract_first_nonempty(
        raw,
        [
            "commentId",
            "id",
            "feedbackId",
        ],
    )

    source_url = extract_first_nonempty(
        raw,
        [
            "commentUrl",
            "facebookUrl",
            "url",
            "sourceUrl",
            "inputUrl",
        ],
    ) or page_url

    title = extract_first_nonempty(
        raw,
        [
            "postTitle",
            "title",
            "facebookId",
        ],
    )

    item_type = "reply" if parent_comment_id or reply_depth > 0 else "comment"

    return make_comment_item(
        text=text,
        author=author,
        timestamp=timestamp,
        likes=likes,
        title=title,
        source_url=source_url,
        platform="FacebookComments",
        item_type=item_type,
        parent_comment_id=parent_comment_id,
        reply_depth=reply_depth,
        source_comment_id=source_comment_id,
    )

def map_instagram_comment_item(
    raw: dict,
    page_url: str,
    *,
    parent_comment_id=None,
    reply_depth: int = 0,
):
    text = extract_first_nonempty(
        raw,
        [
            "text",
            "comment",
            "message",
            "content",
            "body",
            "description",
        ],
    )

    if not text:
        return None

    author = (
        extract_first_nonempty(
            raw,
            [
                "ownerUsername",
                "username",
                "author",
                "authorName",
                "userName",
                "name",
            ],
        )
        or extract_nested(
            raw,
            [
                "owner.username",
                "owner.full_name",
                "user.username",
                "user.full_name",
                "author.username",
                "author.name",
            ],
        )
    )

    timestamp = extract_first_nonempty(
        raw,
        [
            "timestamp",
            "createdAt",
            "created_at",
            "date",
            "takenAt",
            "publishedAt",
        ],
    )

    likes = extract_first_nonempty(
        raw,
        [
            "likesCount",
            "likeCount",
            "likes",
            "likes_count",
            "commentLikeCount",
        ],
    )

    source_comment_id = extract_first_nonempty(
        raw,
        [
            "id",
            "commentId",
            "comment_id",
            "pk",
            "code",
        ],
    )

    source_url = extract_first_nonempty(
        raw,
        [
            "commentUrl",
            "postUrl",
            "url",
            "sourceUrl",
            "inputUrl",
        ],
    ) or page_url

    title = extract_first_nonempty(
        raw,
        [
            "postTitle",
            "title",
            "caption",
            "shortCode",
        ],
    )

    item_type = "reply" if parent_comment_id or reply_depth > 0 else "comment"

    return make_comment_item(
        text=text,
        author=author,
        timestamp=timestamp,
        likes=likes,
        title=title,
        source_url=source_url,
        platform="InstagramComments",
        item_type=item_type,
        parent_comment_id=parent_comment_id,
        reply_depth=reply_depth,
        source_comment_id=source_comment_id,
    )

def map_twitter_comment_item(raw: dict, page_url: str):
    """Map a Twitter/X reply record to the unified schema."""
    text = extract_first_nonempty(
        raw,
        [
            "text",
            "fullText",
            "full_text",
            "content",
            "comment",
            "body",
            "tweetText",
            "message",
        ],
    )

    if not text:
        return None

    author = (
        extract_first_nonempty(
            raw,
            [
                "authorName",
                "author",
                "userName",
                "username",
                "screenName",
                "screen_name",
                "name",
                "handle",
            ],
        )
        or extract_nested(
            raw,
            [
                "author.name",
                "author.username",
                "author.screenName",
                "author.screen_name",
                "user.name",
                "user.username",
                "user.screen_name",
                "profile.name",
                "profile.username",
            ],
        )
    )

    timestamp = extract_first_nonempty(
        raw,
        [
            "createdAt",
            "created_at",
            "timestamp",
            "date",
            "publishedAt",
            "tweetCreatedAt",
            "createdAtIso",
        ],
    )

    likes = extract_first_nonempty(
        raw,
        [
            "likeCount",
            "likes",
            "favoriteCount",
            "favorite_count",
            "favouriteCount",
            "favourite_count",
            "reactionCount",
        ],
    )

    source_comment_id = extract_first_nonempty(
        raw,
        [
            "id",
            "id_str",
            "tweetId",
            "tweet_id",
            "replyId",
            "commentId",
            "statusId",
        ],
    )

    parent_comment_id = extract_first_nonempty(
        raw,
        [
            "inReplyToId",
            "in_reply_to_id",
            "in_reply_to_status_id",
            "in_reply_to_status_id_str",
            "parentId",
            "parentTweetId",
            "replyToId",
            "conversationId",
            "conversation_id",
        ],
    )

    source_url = (
        extract_first_nonempty(
            raw,
            [
                "url",
                "tweetUrl",
                "permalink",
                "sourceUrl",
                "statusUrl",
            ],
        )
        or page_url
    )

    item_type_raw = str(
        extract_first_nonempty(raw, ["type", "kind"]) or ""
    ).strip().lower()

    item_type = (
        "reply"
        if parent_comment_id or item_type_raw in {"reply", "comment_reply"}
        else "comment"
    )
    reply_depth = 1 if item_type == "reply" else 0

    return make_comment_item(
        text=text,
        author=author,
        timestamp=timestamp,
        likes=likes,
        title=extract_first_nonempty(raw, ["title", "tweetTitle"]),
        source_url=source_url,
        platform="TwitterComments",
        item_type=item_type,
        parent_comment_id=parent_comment_id,
        reply_depth=reply_depth,
        source_comment_id=source_comment_id,
    )


def build_agoda_review_text(raw: dict) -> str | None:
    title = extract_first_nonempty(
        raw,
        [
            "reviewTitle",
            "title",
            "ratingText",
        ],
    )

    comments = extract_first_nonempty(
        raw,
        [
            "reviewComments",
            "comments",
            "comment",
            "text",
            "reviewText",
            "content",
            "body",
        ],
    )

    positives = extract_first_nonempty(
        raw,
        [
            "reviewPositives",
            "positive",
            "positives",
            "likedText",
            "liked",
        ],
    )

    negatives = extract_first_nonempty(
        raw,
        [
            "reviewNegatives",
            "negative",
            "negatives",
            "dislikedText",
            "disliked",
        ],
    )

    parts = []

    if title:
        parts.append(str(title).strip())

    if comments and str(comments).strip() not in {"-", "N/A", "n/a", "None", "null"}:
        parts.append(str(comments).strip())

    if positives and str(positives).strip() not in {"-", "N/A", "n/a", "None", "null"}:
        parts.append(f"Liked: {str(positives).strip()}")

    if negatives and str(negatives).strip() not in {"-", "N/A", "n/a", "None", "null"}:
        parts.append(f"Disliked: {str(negatives).strip()}")

    text = "\n".join(parts).strip()
    return text or None


def map_agoda_item(raw: dict, page_url: str):
    text = build_agoda_review_text(raw)
    if not text:
        return None

    title = extract_first_nonempty(
        raw,
        [
            "reviewTitle",
            "ratingText",
            "title",
        ],
    )

    author = extract_first_nonempty(
        raw,
        [
            "reviewerName",
            "author",
            "userName",
            "username",
            "name",
        ],
    )

    timestamp = extract_first_nonempty(
        raw,
        [
            "reviewDate",
            "date",
            "createdAt",
            "timestamp",
            "checkInDate",
            "checkOutDate",
        ],
    )

    source_comment_id = extract_first_nonempty(
        raw,
        [
            "hotelReviewId",
            "reviewId",
            "id",
        ],
    )

    source_url = extract_first_nonempty(
        raw,
        [
            "hotelUrl",
            "url",
            "sourceUrl",
            "pageUrl",
        ],
    ) or page_url

    rating = extract_first_nonempty(
        raw,
        [
            "rating",
            "score",
            "reviewScore",
        ],
    )

    reviewer_group = extract_first_nonempty(
        raw,
        [
            "reviewerGroupName",
            "travelerType",
            "groupName",
        ],
    )

    room_type = extract_first_nonempty(
        raw,
        [
            "reviewerRoomTypeName",
            "roomType",
        ],
    )

    review_provider = extract_first_nonempty(
        raw,
        [
            "reviewProviderText",
            "provider",
        ],
    )

    item = make_comment_item(
        text=text,
        author=author,
        timestamp=timestamp,
        likes=0,
        title=title,
        source_url=source_url,
        platform="AgodaReviews",
        item_type="comment",
        source_comment_id=source_comment_id,
    )

    if item is None:
        return None

    item["rating"] = rating
    item["reviewer_country"] = extract_first_nonempty(
        raw,
        [
            "reviewerCountryName",
            "country",
            "reviewerCountry",
        ],
    )
    item["reviewer_group"] = reviewer_group
    item["room_type"] = room_type
    item["length_of_stay"] = extract_first_nonempty(
        raw,
        [
            "reviewerLengthOfStay",
            "lengthOfStay",
        ],
    )
    item["review_provider"] = review_provider
    item["check_in_date"] = extract_first_nonempty(raw, ["checkInDate"])
    item["check_out_date"] = extract_first_nonempty(raw, ["checkOutDate"])
    item["response_text"] = extract_first_nonempty(raw, ["responseText"])
    item["response_date"] = extract_first_nonempty(raw, ["responseDate"])
    item["responder_name"] = extract_first_nonempty(raw, ["responderName"])

    return item