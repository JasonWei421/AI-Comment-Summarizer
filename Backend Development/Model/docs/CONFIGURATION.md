# Model – Configuration

Configuration is defined in `Model/config/settings.py` using **Pydantic Settings**.

The settings loader is configured to read `.env` at the repository root:

- `PROJECT_ROOT = Path(__file__).resolve().parents[2]`
- `env_file = PROJECT_ROOT / ".env"`

## Required variables

Choose exactly one provider:

### Gemini

- `LLM_PROVIDER=gemini`
- `GOOGLE_API_KEY=...`
- `GEMINI_MODEL` (optional; default is defined in code)

### Qwen (DashScope)

- `LLM_PROVIDER=qwen`
- `DASHSCOPE_API_KEY=...`
- `QWEN_MODEL` (optional)
- `QWEN_BASE_URL` (optional)
- `QWEN_ENABLE_THINKING` (optional)

## Concurrency and retries

These variables influence throughput and resilience:

- `LLM_MAX_CONCURRENCY` — global process-wide concurrency gate (sync + async).
- `LLM_RETRY_MAX_ATTEMPTS` — maximum attempts per call.
- `LLM_RETRY_INITIAL_DELAY_S` — base backoff delay.
- `LLM_RETRY_MAX_DELAY_S` — maximum backoff delay cap.
- `LLM_RETRY_JITTER_S` — random jitter added to avoid herd effects.

Guidance:

- Increase `LLM_MAX_CONCURRENCY` carefully: provider rate limits can cause 429s.
- Retries are intended for **transient** provider errors (5xx/timeouts). 429 is treated as non-transient by default.

