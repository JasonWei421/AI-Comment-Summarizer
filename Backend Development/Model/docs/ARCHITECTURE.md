# Model – Architecture

## Data flow (deep mode)

1. **Input schema**
   - `SummarizeRequest` contains `RawComment[]` and platform metadata (`source`, optional `page_url`, `page_title`).

2. **Normalization for LLM prompts**
   - The orchestrator converts `RawComment` objects into small dicts (`text`, `likes`, `timestamp`) and normalizes timestamps into an LLM-friendly string.

3. **Chunking (token budget)**
   - `agents/chunking.py` splits comments into chunks using a rough token estimate to stay under LLM limits.

4. **Map-reduce agent execution**
   - If there is only 1 chunk, the orchestrator runs each agent once.
   - Otherwise it runs agent calls per chunk and **reduces** the chunk outputs into a single result.

5. **Topic + sentiment** (`TopicSentimentAgent`)
   - Produces: themes, primary topic, overall sentiment, per-theme sentiment, tone distribution, and per-comment tones.

6. **Context + audience** (`ContextProfileAgent`)
   - Produces: temporal validity, engagement pattern/platform notes, plus a *cautious* audience profile.
   - The prompt explicitly avoids inferring sensitive attributes.

7. **Representative comment selection**
   - `comment_scorer.py` computes an intrinsic importance score per comment.
   - The orchestrator selects top-K comments (`KEY_COMMENTS`) as *anchors* to improve final synthesis faithfulness.

8. **Final synthesis** (`Aggregator`)
   - Consumes structured outputs + `KEY_COMMENTS`.
   - Produces: a 3–5 sentence final summary string.

## Reliability / safety behaviors

- **Content filter fallback**: agent invocations use `invoke_with_content_filter_fallback()` to detect provider content-inspection failures and return conservative outputs.
- **Concurrency gates**: `llm_client.py` enforces process-wide concurrency limits (sync and async).
- **Retry policy**: transient provider errors are retried with exponential backoff + jitter.

## Extension points

To add a new agent:

1. Define or extend a schema in `models/schemas.py` (prefer additive changes).
2. Implement the agent in `agents/<new_agent>.py`.
3. Wire it into `agents/orchestrator.py`.
4. Update prompts and reduction logic as needed.

Keep long prompt rationales, experiments, and evaluation reports in `Model/docs/` or `Backend Development/prompt_eval/`.

