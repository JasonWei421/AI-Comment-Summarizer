"""Dataset builder for the prompt-evaluation harness.

Takes a raw scraped-comments JSON file and produces an
:class:`EvalCase`-shaped YAML record by calling the configured LLM
to draft a candidate reference summary (which a human then reviews
and edits before the case lands in the eval set). Used to bootstrap
new evaluation cases when scraping a previously-unseen page; should
not be confused with :mod:`prompt_eval.run`, which scores the
production pipeline against an already-built dataset.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser
from Model.agents.llm_client import llm

import yaml
from dotenv import load_dotenv


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _source_from_platform(platform: str) -> str:
    platform = (platform or "").strip()
    mapping = {
        "YouTube": "youtube",
        "Reddit": "reddit",
        "X": "x",
        "GoogleReviews": "google_reviews",
        "AmazonReviews": "amazon_reviews",
        "BookingReviews": "booking_reviews",
        "Bilibili": "bilibili",
        "LinkedIn": "linkedin",
        "TikTok": "tiktok",
        "StackOverflow": "stackoverflow",
        "Generic": "generic",
    }
    return mapping.get(platform, "generic")


def _generate_references(comments: list[dict[str, Any]], *, n: int = 2) -> list[str]:
    """Generate reference summaries using a neutral reference prompt.
    """
    comments_text = "\n".join(f"- {c.get('text','').strip()}" for c in comments if (c.get("text") or "").strip())

    prompt = ChatPromptTemplate.from_messages(
        [
            (
                "system",
                "You are writing reference summaries for evaluating an LLM comment summarizer. "
                "Use ONLY information in the comments. "
                "Write clear, faithful, non-hallucinated summaries.\n\n"
                "Rules:\n"
                "- Output EXACTLY {n} alternative reference summaries.\n"
                "- Each reference summary must be 3–5 sentences.\n"
                "- No labels, no headings, no bullet points, no markdown.\n"
                "- Keep tone neutral and descriptive.\n"
                "- If the comments are mixed, reflect that accurately.\n\n"
                "Return them as plain text, separated by a blank line (two newlines).",
            ),
            (
                "human",
                "Comments:\n{comments_text}",
            ),
        ]
    )

    chain = prompt | llm | StrOutputParser()
    raw = chain.invoke({"comments_text": comments_text, "n": n})

    parts = [p.strip() for p in (raw or "").split("\n\n") if p.strip()]
    refs = parts[:n]
    if len(refs) < n:
        refs = [p.strip() for p in (raw or "").splitlines() if p.strip()][:n]

    cleaned = [r.replace("\n", " ").strip() for r in refs if r.strip()]
    return cleaned


def main():
    root = _repo_root()
    load_dotenv(root / ".env")

    parser = argparse.ArgumentParser(description="Build a YAML evaluation dataset from a URL by scraping comments.")
    parser.add_argument("--url", required=True)
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--out", required=True, help="Output YAML file path.")
    parser.add_argument("--case-id", default="")
    parser.add_argument("--dataset-name", default="")
    parser.add_argument("--generate-references", action="store_true", help="Generate silver references with the LLM.")
    parser.add_argument("--reference-count", type=int, default=2)
    args = parser.parse_args()

    from Scraper.generic_scraper import detect_platform
    from Scraper.utils.scraper_utils import fetch_html, extract_page_title
    from Scraper.generic_scraper import scrape_comments_deep
    from Scraper.utils.comment_cleaner import sanitize_comment_dicts_for_llm

    platform = detect_platform(args.url)
    source = _source_from_platform(platform)

    page_title = ""
    try:
        html = fetch_html(args.url, timeout=20)
        page_title = extract_page_title(html) or ""
    except Exception:
        page_title = ""

    comments_raw = scrape_comments_deep(args.url, args.limit, None, None, None)
    comments = sanitize_comment_dicts_for_llm(comments_raw, keep_max=args.limit, min_quality=0.28)

    if not comments:
        raise SystemExit("No comments were scraped. Try a higher limit or verify Playwright is installed/configured.")

    references: list[str] = []
    if args.generate_references:
        references = _generate_references(comments, n=max(1, int(args.reference_count)))

    case_id = args.case_id.strip() or f"{source}_{Path(args.url).name or 'case'}"
    dataset_name = args.dataset_name.strip() or Path(args.out).stem

    out_case = {
        "id": case_id,
        "source": source,
        "page_title": page_title,
        "comments": [c.get("text", "") for c in comments],
        "references": references or [""],
        "meta": {
            "url": args.url,
            "platform": platform,
            "scraped_comment_count": len(comments),
            "note": "references are LLM-generated silver summaries" if args.generate_references else "fill references manually",
        },
    }

    out_obj = {"dataset_name": dataset_name, "cases": [out_case]}

    out_path = Path(args.out).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(yaml.safe_dump(out_obj, sort_keys=False, allow_unicode=True), encoding="utf-8")

    print(f"Saved dataset to: {out_path}")
    print(f"Platform: {platform} -> source={source}")
    print(f"Scraped comments: {len(comments)}")
    print(f"References: {len(references)}")


if __name__ == "__main__":
    main()

