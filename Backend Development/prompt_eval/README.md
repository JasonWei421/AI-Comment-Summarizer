# Prompt evaluation (ROUGE + BERTScore)

Repeatable evaluation harness to support prompt engineering.

It compares your model outputs against one or more **reference summaries** per test case using:
- **ROUGE-1 / ROUGE-2 / ROUGE-L (F1)**
- **BERTScore (P/R/F1)**

Note: ROUGE/BERTScore measure similarity to references; they dont reliably measure faithfulness.

## Install eval dependencies

From `Backend Development/`:

```bash
python -m pip install -r requirements.txt
python -m pip install -r requirements-eval.txt
```

## Dataset format
Datasets live in `prompt_eval/datasets/*.yaml`.

Top-level can be either:
- a mapping with `dataset_name` and `cases`, or
- directly a list of cases.

Each case:
- `id` (string, unique)
- `source` (e.g. `youtube`, `google_reviews`, `reddit`, `generic`)
- `page_title` (optional)
- `comments`: list of strings or `{text: ...}` objects
- `references`: list of reference summaries (strings)

## Run evaluation

From `Backend Development/`:

### Basic agent

```bash
python -m prompt_eval.run \
  --dataset prompt_eval/datasets/yt_KDorKy-13ak.yaml \
  --mode basic \
  --prompt-tag "basic_v1"
```

### Deep pipeline

```bash
python -m prompt_eval.run \
  --dataset prompt_eval/datasets/yt_KDorKy-13ak.yaml \
  --mode deep_comments \
  --prompt-tag "deep_v1"
```

Outputs are written to `prompt_eval/runs/<timestamp>__<mode>__<tag>.json`.

## Compare two runs

```bash
python -m prompt_eval.compare \
  --baseline prompt_eval/runs/<run1>.json \
  --candidate prompt_eval/runs/<run2>.json
```
