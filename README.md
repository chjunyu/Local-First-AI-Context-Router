# Local-First AI Context Router

OpenAI-compatible semantic routing gateway that keeps sensitive PII local, compresses redundant context, and routes simple tasks to local models while reserving cloud LLMs for complex reasoning.

## Backend Core (`backend/`)

- **OpenAI-Compatible Gateway (`main.py`)**: `POST /v1/chat/completions` (streaming SSE + non-streaming + `stream_options.include_usage`), `GET /v1/models`, `GET /health`, `GET /api/metrics/summary`, and `WS /ws/metrics`.
- **PII Vault & Streaming Rehydrator (`core/pii_vault.py`)**: Masks emails, phones, Chinese ID cards, IPv4s, API keys/tokens, and named entities across the entire `messages` history, then restores placeholders seamlessly across split SSE chunks via a sliding-window buffer.
- **Masked-First Semantic Cache (`core/cache.py`)**: Caches masked prompts/responses so PII never leaks across requests and cache hits rehydrate with the current request's vault.
- **Explainable Rule Router (`core/router.py`)**: Scores prompt length, complexity keywords, code/stack-trace patterns, and multi-turn depth to route between `LOCAL` and `CLOUD`.
- **Context Compressor (`core/compressor.py`)**: Deduplicates repeated log lines, strips decorative dividers, and collapses blank lines while protecting `<TAG_N>` placeholders.
- **Mock + Live Upstreams (`services/upstream.py`)**: Built-in `MockUpstream` for zero-dependency offline testing, plus `OpenAICompatibleUpstream` for Ollama and cloud providers.

## Quickstart

```bash
cd backend
pip install -r requirements.txt
cp .env.example .env
uvicorn main:app --reload --port 8000
```

Run tests:

```bash
cd backend
pytest -v
```
