"""
智能评论检测 —— 当固定 CSS 选择器匹配不到足够评论时，自动扫描 DOM 树识别评论区。

三层策略（按优先级依次尝试）：
  1. 语义选择器：搜索 class/id 中含 "comment"、"post"、"reply" 等关键词的元素
  2. 重复结构检测：找同一父元素下大量相同 tag+class 的子元素（评论列表的典型特征）
  3. 深层文本提取：在重复容器内部搜索最像评论正文的子元素，而非读取整个容器文本

设计原则：
  - 每个策略产出一组候选评论，最终按评分选最优
  - 评分 = 评论数量 × 平均文本质量（长度合理性 + 语义匹配度）
  - 支持 table 布局（如 Hacker News）、div 布局、自定义 Web 组件
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from ..config.scraper_models import CommentItem
from .scraper_utils import (
    clean_text,
    looks_like_comment,
    looks_like_noise_text,
    dedupe_comments,
)


_COMMENT_KEYWORDS = re.compile(
    r"comment|commt|commtext|reply|post[-_]?body|post[-_]?content|"
    r"review[-_]?body|review[-_]?text|message[-_]?body|discuss",
    re.IGNORECASE,
)

_META_KEYWORDS = re.compile(
    r"author|user[-_]?name|avatar|timestamp|date|time|ago|"
    r"vote|score|upvote|downvote|action|button|toggle|"
    r"reply[-_]?link|reply[-_]?button|flag|share|collapse",
    re.IGNORECASE,
)

_SKIP_TAGS = frozenset({
    "script", "style", "noscript", "svg", "img", "input",
    "button", "select", "textarea", "nav", "header", "footer",
    "form", "iframe", "video", "audio", "canvas", "head", "meta", "link",
})

_TEXT_TAGS = frozenset({
    "p", "span", "div", "td", "li", "article", "section", "blockquote",
})

_NON_COMMENT_CONTAINER_KEYWORDS = re.compile(
    r"video|playlist|recommend|related|sidebar|carousel|grid|feed|"
    r"thumb|thumbnail|promo|sponsor|banner|pod|card|nav|menu",
    re.IGNORECASE,
)

_MARKETING_MARKERS = (
    "try it now",
    "free during beta",
    "beta!",
    "beta access",
    "official online editor",
    "official editor",
    "full support for",
    "track your model",
    "track your",
    "easily create",
    "various templates",
    "download now",
    "install now",
    "get started",
    "join now",
    "sign up",
    "launch your own",
    "create, publish and analyze",
    "publish and analyze posts",
    "social media agent",
    "approve the ai posts",
    "made with",
    "turn ideas into",
    "official website",
    "official app",
    "now available",
    "available now",
)

_ANNOUNCEMENT_MARKERS = (
    "our next step",
    "towards unified general intelligence",
    "towards general intelligence",
    "first unified",
    "official model",
    "official release",
    "coming soon",
    "we're excited",
    "we are excited",
    "our latest model",
    "our new model",
    "our new editor",
    "our platform",
    "our app",
    "our product",
)

_PROMO_DOMAIN_RE = re.compile(r"\b(?:from|via)\s+[a-z0-9-]+\.[a-z]{2,}\b", re.IGNORECASE)
_HANDLE_RE = re.compile(r"@\w{2,}")
_RELATIVE_TIME_RE = re.compile(r"(?:·\s*)?\b\d+\s*(?:s|m|h|d|w)\b", re.IGNORECASE)
_STATS_TAIL_RE = re.compile(r"(?:\s\d+(?:\.\d+)?[kmb]?){3,}\s*$", re.IGNORECASE)
_CTA_RE = re.compile(
    r"\b(try it now|download|install|join|sign up|get started|learn more|check it out|available now)\b",
    re.IGNORECASE,
)
_FEATURE_COPY_RE = re.compile(
    r"\b(full support for|official .* editor|track your|easily create|with various templates|made with)\b",
    re.IGNORECASE,
)


def _looks_like_marketing_copy(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return False

    if any(marker in lowered for marker in _MARKETING_MARKERS):
        return True

    if _PROMO_DOMAIN_RE.search(lowered):
        return True

    feature_hits = sum(
        1 for marker in (
            "official",
            "full support for",
            "track your",
            "easily create",
            "templates",
            "beta",
            "free",
            "download",
            "install",
            "join",
            "sign up",
        )
        if marker in lowered
    )
    if feature_hits >= 3:
        return True

    if _CTA_RE.search(lowered) and _FEATURE_COPY_RE.search(lowered):
        return True

    if re.search(r"^hey[,! ]+[a-z0-9&/ \-]{3,40}[!:]", lowered):
        return True

    return False


def _looks_like_announcement_copy(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return False

    if re.match(r"^(introducing|announcing|presenting|meet|launching)\b", lowered):
        return True

    marker_hits = sum(1 for marker in _ANNOUNCEMENT_MARKERS if marker in lowered)
    if marker_hits >= 2:
        return True

    if re.search(r"\b(model|editor|platform|app|product|release|beta)\b", lowered):
        if re.search(r"\b(official|latest|new|first|unified|launch|introducing|announcing)\b", lowered):
            return True

    return False


def _looks_like_social_card_text(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True

    bad_markers = (
        "translated from",
        "show original",
        "show translation",
        "translate post",
        "promoted",
        "sponsored",
        "privacy policy",
        "terms of service",
        "cookie policy",
    )
    if any(marker in lowered for marker in bad_markers):
        return True

    has_handle = bool(_HANDLE_RE.search(text))
    has_time = bool(_RELATIVE_TIME_RE.search(lowered))
    if has_handle and has_time:
        return True

    if _STATS_TAIL_RE.search(lowered):
        return True

    if _PROMO_DOMAIN_RE.search(lowered):
        return True

    if _looks_like_marketing_copy(text):
        return True

    if _looks_like_announcement_copy(text):
        return True

    return False


def _looks_like_comment_body_candidate(text: str) -> bool:
    cleaned = clean_text(text)
    if not cleaned:
        return False
    if looks_like_noise_text(cleaned):
        return False
    if not looks_like_comment(cleaned):
        return False
    if _looks_like_social_card_text(cleaned):
        return False
    if _looks_like_marketing_copy(cleaned):
        return False
    if _looks_like_announcement_copy(cleaned):
        return False
    if len(cleaned) > 1800:
        return False
    return True


def smart_detect_comments(soup: BeautifulSoup, max_comments: int = 100) -> list[CommentItem]:
    all_candidates: list[tuple[float, str, list[CommentItem]]] = []

    semantic_results = _strategy_semantic_search(soup, max_comments)
    all_candidates.extend(semantic_results)

    repeat_results = _strategy_repeat_structure(soup, max_comments)
    all_candidates.extend(repeat_results)

    if not all_candidates:
        return []

    all_candidates.sort(key=lambda x: x[0], reverse=True)
    best_score, best_sig, best_comments = all_candidates[0]
    print(f"[smart_detect] 最佳候选: {best_sig}, 评分={best_score:.1f}, {len(best_comments)} 条评论")

    filtered = [c for c in best_comments if _looks_like_comment_body_candidate(c.text)]
    return dedupe_comments(filtered)[:max_comments]


def _strategy_semantic_search(soup: BeautifulSoup, max_comments: int) -> list[tuple[float, str, list[CommentItem]]]:
    candidates: list[tuple[float, str, list[CommentItem]]] = []

    comment_elements = _find_semantic_elements(soup)

    if len(comment_elements) < 2:
        return candidates

    groups: dict[str, list[Tag]] = {}
    for el in comment_elements:
        sig = _element_signature(el)
        groups.setdefault(sig, []).append(el)

    for sig, elements in groups.items():
        if len(elements) < 2:
            continue

        comments: list[CommentItem] = []
        for el in elements:
            text = _extract_best_text(el)
            if not _looks_like_comment_body_candidate(text):
                continue

            comments.append(CommentItem(
                text=text,
                metadata={"selector": f"semantic:{sig}", "platform": "Generic"},
            ))

        if len(comments) >= 2:
            score = _score_group(comments, semantic_bonus=True, signature=sig)
            candidates.append((score, f"semantic:{sig}", comments))

    return candidates


def _find_semantic_elements(soup: BeautifulSoup) -> list[Tag]:
    results: list[Tag] = []
    seen_ids: set[int] = set()

    for el in soup.find_all(True):
        if el.name in _SKIP_TAGS:
            continue

        el_id = id(el)
        if el_id in seen_ids:
            continue

        classes = el.get("class", [])
        class_str = " ".join(classes) if classes else ""
        id_str = el.get("id", "") or ""
        data_str = " ".join(
            str(v) for k, v in el.attrs.items()
            if k.startswith("data-") and isinstance(v, str)
        )

        combined = f"{class_str} {id_str} {data_str}"
        if _COMMENT_KEYWORDS.search(combined):
            if _META_KEYWORDS.search(combined) and not _COMMENT_KEYWORDS.search(class_str):
                continue
            results.append(el)
            seen_ids.add(el_id)

    return results


def _strategy_repeat_structure(soup: BeautifulSoup, max_comments: int) -> list[tuple[float, str, list[CommentItem]]]:
    candidates: list[tuple[float, str, list[CommentItem]]] = []

    for parent in soup.find_all(True):
        if parent.name in _SKIP_TAGS:
            continue

        children = [c for c in parent.children if isinstance(c, Tag) and c.name not in _SKIP_TAGS]
        if len(children) < 3:
            continue

        sig_map: dict[str, list[Tag]] = {}
        for child in children:
            sig = _element_signature(child)
            sig_map.setdefault(sig, []).append(child)

        for sig, elements in sig_map.items():
            if len(elements) < 3:
                continue

            comments: list[CommentItem] = []
            for el in elements:
                text = _extract_best_text(el)
                if not _looks_like_comment_body_candidate(text):
                    continue

                comments.append(CommentItem(
                    text=text,
                    metadata={"selector": f"repeat:{sig}", "platform": "Generic"},
                ))

            if len(comments) >= 3:
                score = _score_group(comments, semantic_bonus=False, signature=sig)
                candidates.append((score, f"repeat:{sig}", comments))

    return candidates


def _extract_best_text(container: Tag) -> str:
    direct_text = clean_text(container.get_text(" ", strip=True))
    child_tags = [c for c in container.children if isinstance(c, Tag) and c.name not in _SKIP_TAGS]

    if (
        len(child_tags) <= 2
        and 8 <= len(direct_text) <= 420
        and not looks_like_noise_text(direct_text)
        and not _looks_like_social_card_text(direct_text)
        and not _looks_like_marketing_copy(direct_text)
        and not _looks_like_announcement_copy(direct_text)
    ):
        return direct_text

    best_text = ""
    best_score = float("-inf")

    for descendant in container.descendants:
        if not isinstance(descendant, Tag):
            continue
        if descendant.name in _SKIP_TAGS:
            continue
        if descendant.name not in _TEXT_TAGS:
            continue

        text = clean_text(descendant.get_text(" ", strip=True))
        if not text or len(text) < 8 or looks_like_noise_text(text):
            continue
        if _looks_like_marketing_copy(text):
            continue
        if _looks_like_announcement_copy(text):
            continue

        score = _text_candidate_score(descendant, text)
        if score > best_score:
            best_score = score
            best_text = text

    if (
        not best_text
        and direct_text
        and len(direct_text) >= 8
        and not looks_like_noise_text(direct_text)
    ):
        stripped = _strip_metadata_text(container, direct_text)
        if _looks_like_comment_body_candidate(stripped):
            best_text = stripped

    return best_text


def _text_candidate_score(el: Tag, text: str) -> float:
    score = 0.0
    classes = " ".join(el.get("class", []))
    el_id = el.get("id", "") or ""
    combined = f"{classes} {el_id}"

    if _COMMENT_KEYWORDS.search(combined):
        score += 50

    if _META_KEYWORDS.search(combined):
        score -= 30
    if _NON_COMMENT_CONTAINER_KEYWORDS.search(combined):
        score -= 35

    if el.name in ("p", "span", "blockquote"):
        score += 10
    elif el.name in ("div", "td", "li"):
        score += 5

    text_len = len(text)
    if 20 <= text_len <= 700:
        score += 20
    elif 10 <= text_len <= 1200:
        score += 10
    elif text_len > 1200:
        score -= 15

    word_count = len(text.split())
    if word_count >= 5:
        score += 10
    elif word_count >= 3:
        score += 5

    child_tag_count = len([c for c in el.children if isinstance(c, Tag)])
    if child_tag_count == 0:
        score += 15
    elif child_tag_count <= 3:
        score += 5
    else:
        score -= 5

    lowered = clean_text(text).lower()

    if _looks_like_social_card_text(text):
        score -= 60

    if _looks_like_marketing_copy(text):
        score -= 75

    if _looks_like_announcement_copy(text):
        score -= 70

    if _HANDLE_RE.search(text) and _RELATIVE_TIME_RE.search(lowered):
        score -= 40

    if _STATS_TAIL_RE.search(lowered):
        score -= 35

    if _PROMO_DOMAIN_RE.search(lowered):
        score -= 30

    return score


def _strip_metadata_text(container: Tag, full_text: str) -> str:
    meta_texts: list[str] = []
    for desc in container.descendants:
        if not isinstance(desc, Tag):
            continue
        classes = " ".join(desc.get("class", []))
        el_id = desc.get("id", "") or ""
        if _META_KEYWORDS.search(f"{classes} {el_id}"):
            meta_text = clean_text(desc.get_text(" ", strip=True))
            if meta_text:
                meta_texts.append(meta_text)

    result = full_text
    for mt in meta_texts:
        result = result.replace(mt, " ")

    return clean_text(result)


def _element_signature(el: Tag) -> str:
    classes = el.get("class", [])
    if classes:
        return f"{el.name}.{'.'.join(sorted(classes))}"
    return el.name


def _score_group(
    comments: list[CommentItem],
    semantic_bonus: bool = False,
    signature: str = "",
) -> float:
    count = len(comments)
    if count == 0:
        return 0.0

    texts = [c.text for c in comments]
    avg_len = sum(len(t) for t in texts) / count

    quantity_score = count * 2

    if 20 <= avg_len <= 500:
        length_score = 20
    elif 10 <= avg_len <= 900:
        length_score = 10
    else:
        length_score = 2

    unique_ratio = len(set(texts)) / count
    diversity_score = unique_ratio * 15

    bonus = 25 if semantic_bonus else 0

    signature_bonus = 0
    if _COMMENT_KEYWORDS.search(signature):
        signature_bonus += 18
    if _NON_COMMENT_CONTAINER_KEYWORDS.search(signature):
        signature_bonus -= 45

    title_like_ratio = _estimate_title_like_ratio(texts)
    title_penalty = 0
    if title_like_ratio >= 0.6:
        title_penalty = 25
    elif title_like_ratio >= 0.35:
        title_penalty = 10

    social_card_ratio = _estimate_social_card_ratio(texts)
    social_penalty = 0
    if social_card_ratio >= 0.5:
        social_penalty = 35
    elif social_card_ratio >= 0.25:
        social_penalty = 15

    marketing_ratio = _estimate_marketing_ratio(texts)
    marketing_penalty = 0
    if marketing_ratio >= 0.4:
        marketing_penalty = 45
    elif marketing_ratio >= 0.2:
        marketing_penalty = 20

    announcement_ratio = _estimate_announcement_ratio(texts)
    announcement_penalty = 0
    if announcement_ratio >= 0.4:
        announcement_penalty = 40
    elif announcement_ratio >= 0.2:
        announcement_penalty = 18

    return (
        quantity_score
        + length_score
        + diversity_score
        + bonus
        + signature_bonus
        - title_penalty
        - social_penalty
        - marketing_penalty
        - announcement_penalty
    )


def _estimate_title_like_ratio(texts: list[str]) -> float:
    if not texts:
        return 0.0

    title_like = 0
    for text in texts:
        compact = clean_text(text)
        lowered = compact.lower()

        shortish = len(compact) <= 120
        lacks_dialogue_punctuation = not re.search(r"[.!?。！？,，:：;；]", compact)
        has_catalog_markers = bool(
            re.search(
                r"\b(ep|episode|part|vol)\b|\d{1,2}:\d{2}|^\[.+\]|^【.+】|playlist|season|watch",
                lowered,
            )
        )

        if shortish and (lacks_dialogue_punctuation or has_catalog_markers):
            title_like += 1

    return title_like / len(texts)


def _estimate_social_card_ratio(texts: list[str]) -> float:
    if not texts:
        return 0.0
    bad = sum(1 for text in texts if _looks_like_social_card_text(text))
    return bad / len(texts)


def _estimate_marketing_ratio(texts: list[str]) -> float:
    if not texts:
        return 0.0
    bad = sum(1 for text in texts if _looks_like_marketing_copy(text))
    return bad / len(texts)


def _estimate_announcement_ratio(texts: list[str]) -> float:
    if not texts:
        return 0.0
    bad = sum(1 for text in texts if _looks_like_announcement_copy(text))
    return bad / len(texts)