# Verification Guide

The repository uses focused Python `unittest` modules rather than one large test
suite. The modules cover backend behavior, scraper edge cases, and model
pipeline utilities.

Run commands from `Backend Development` after installing backend dependencies.

## Setup

```bash
cd "Backend Development"
python -m pip install -r requirements.txt
python -m playwright install chromium
```

LLM-backed checks require a configured provider in `Backend Development/.env`.
Most deterministic scraper and backend unit checks do not need a real LLM key.

## Full Discovery

```bash
python -m unittest discover -s verification -p "*.py"
```

`verification/model/agent_pipeline_runner.py` is a manual runner, not a
`unittest` module.

## Focused Checks

Backend API behavior:

```bash
python -m unittest \
  verification.backend.basic_comment_cache \
  verification.backend.linkedin_basic_backend_route
```

Scraper behavior:

```bash
python -m unittest \
  verification.scraper.deep_analysis_uses_basic_comments \
  verification.scraper.deep_analysis_cancellation \
  verification.scraper.deep_comment_cache \
  verification.scraper.bestbuy_fast_fallback \
  verification.scraper.booking_basic_extraction
```

Model utilities:

```bash
python -m unittest \
  verification.model.chunking_behavior \
  verification.model.context_temporal_validity \
  verification.model.llm_content_filter_fallback
```

## Module Layout

```text
Backend Development/verification/
+-- backend/
|   +-- basic_comment_cache.py
|   +-- linkedin_basic_backend_route.py
+-- scraper/
|   +-- bestbuy_fast_fallback.py
|   +-- bilibili_text_truncation.py
|   +-- booking_basic_extraction.py
|   +-- comment_cleaner_ui_cta.py
|   +-- content_noise_primitives.py
|   +-- deep_analysis_cancellation.py
|   +-- deep_analysis_uses_basic_comments.py
|   +-- deep_comment_cache.py
|   +-- extreme_scenarios.py
|   +-- linkedin_apify_platform.py
|   +-- linkedin_feed_focused_post.py
|   +-- linkedin_feed_url_synthesis.py
|   +-- linkedin_normal_parser.py
|   +-- linkedin_obfuscated_feed.py
|   +-- non_analyzable_aggregator_gate.py
|   +-- tiktok_text_truncation.py
|   +-- twitter_comments_apify_platform.py
|   +-- x_discover_more_boundary.py
|   +-- x_promoted_tweet_filter.py
|   +-- youtube_basic_likes.py
+-- model/
    +-- agent_pipeline_runner.py
    +-- chunking_behavior.py
    +-- context_temporal_validity.py
    +-- llm_content_filter_fallback.py
```

## Prompt Evaluation

The prompt evaluation harness lives in `Backend Development/prompt_eval/`.

Install optional evaluation dependencies:

```bash
python -m pip install -r requirements-eval.txt
```

Run a Basic Analysis evaluation:

```bash
python -m prompt_eval.run \
  --dataset prompt_eval/datasets/yt_KDorKy-13ak.yaml \
  --mode basic \
  --prompt-tag "basic_v1"
```

Run a Deep Analysis evaluation:

```bash
python -m prompt_eval.run \
  --dataset prompt_eval/datasets/yt_KDorKy-13ak.yaml \
  --mode deep_comments \
  --prompt-tag "deep_v1"
```

ROUGE and BERTScore are useful for comparing prompt variants against reference
summaries. They do not prove factual faithfulness or safety by themselves.
