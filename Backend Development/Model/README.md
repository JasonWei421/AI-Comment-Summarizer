# Model (LLM Comment Analysis)

This package contains the **LLM-driven analysis pipeline** used by the backend to turn a list of scraped comments into:

- a short **basic** summary (fast / low-cost), or
- a **deep** multi-agent analysis (topic + sentiment + context + audience) followed by a final synthesis.

## High-level architecture

- `models/schemas.py` — Pydantic input/output schemas shared across agents.
- `agents/`
  - `basic_summary_agent.py` — single-call, short summary (2–3 sentences).
  - `orchestrator.py` — deep pipeline coordinator (chunking → map-reduce → aggregator).
  - `topic_sentiment_agent.py` — themes + topic + sentiment (+ per-comment tones).
  - `context_profile_agent.py` — temporal validity + engagement pattern + cautious audience profile.
  - `aggregator.py` — final synthesis step using structured outputs + representative comments.
  - `llm_client.py` — provider selection (Gemini/Qwen) + concurrency gates + retry wrapper.

See `docs/ARCHITECTURE.md` for a fuller diagram and data flow.

## Setup

### 1) Install dependencies

From the repo root:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r "Backend Development/requirements.txt"
```

### 2) Configure environment

This project reads configuration from a `.env` file at the repository root.

Minimal `.env` examples:

**Gemini (default)**

```bash
LLM_PROVIDER=gemini
GOOGLE_API_KEY=...   # required
GEMINI_MODEL=gemini-2.5-flash-lite
```

**Qwen (DashScope, OpenAI-compatible)**

```bash
LLM_PROVIDER=qwen
DASHSCOPE_API_KEY=...   # required
QWEN_MODEL=qwen3.5-flash
QWEN_BASE_URL=https://dashscope-intl.aliyuncs.com/compatible-mode/v1
QWEN_ENABLE_THINKING=false
```

Other knobs (retry/concurrency) are documented in `docs/CONFIGURATION.md`.

## Usage

### Basic mode (single summary)

```python
from Model.agents.basic_summary_agent import run_basic_summary_agent

result = run_basic_summary_agent(
    comments=[{"text": "Great video", "likes": 12, "timestamp": "1 day ago"}],
    source="youtube",
    page_url="https://example.com",
)
print(result.summary)
```

### Deep mode (full pipeline)

```python
from Model.agents.orchestrator import orchestrate
from Model.models.schemas import SummarizeRequest, RawComment, CommentSource

req = SummarizeRequest(
    source=CommentSource.YOUTUBE,
    analysis_mode="deep_comments",
    page_url="https://example.com",
    page_title="Example",
    comments=[RawComment(text="Great video", likes=12, timestamp="1 day ago")],
)
resp = orchestrate(req)
print(resp.summary)
```
