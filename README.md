# Local-First AI Context Router

OpenAI-compatible semantic routing gateway that keeps sensitive PII local, compresses redundant context, and routes simple tasks to local models (`llama3.2:1b`) while reserving cloud LLMs for complex reasoning.

## Architecture

- **Backend Gateway (`backend/`)**:
  - **OpenAI-Compatible API (`main.py`)**: `POST /v1/chat/completions` (streaming SSE + non-streaming + `stream_options.include_usage`), `GET /v1/models`, `GET /health`, `GET /api/metrics/summary`, and `WS /ws/metrics`.
  - **Hardened PII Vault & Streaming Rehydrator (`core/pii_vault.py`)**: Masks emails, phones, Luhn-verified bank cards, GB 11643-1999 checksum-verified Chinese ID cards, IPv4s, API keys/JWTs/kv secrets, and named entities across the entire `messages` history (including `name` and `tool_calls`), then restores placeholders seamlessly across split SSE chunks via a sliding-window buffer.
  - **Masked-First Semantic Cache (`core/cache.py`)**: Caches masked prompts/responses so PII never leaks across requests and cache hits rehydrate with the current request's vault.
  - **Explainable Rule Router (`core/router.py`)**: Scores prompt length, complexity keywords, code/stack-trace patterns, and multi-turn depth to route between `LOCAL` (`llama3.2:1b`) and `CLOUD`.
  - **Context Compressor (`core/compressor.py`)**: Deduplicates repeated log lines, collapses deep stack traces (>12 frames), strips decorative dividers, and verifies `<TAG_N>` placeholder integrity.
  - **Mock + Live Upstreams (`services/upstream.py`)**: Built-in `MockUpstream` for zero-dependency offline testing, plus `OpenAICompatibleUpstream` for Ollama and cloud providers.
- **Real-Time Telemetry Dashboard (`dashboard/`)**:
  - Vite + React live console subscribing to `WS /ws/metrics`, showing real-time Raw vs Sent token curves, tier distribution, one-click demo traffic burst, and a side-by-side PII & Context Inspector.
- **50-Prompt Benchmark (`backend/scripts/benchmark_50.py`)**:
  - Evaluates 50 mixed prompts (15 simple local, 15 cache-hit with varying PII, 20 complex debug/log prompts) and verifies zero cloud PII leaks.

## Quickstart

### 1. Backend

```bash
cd backend
pip install -r requirements.txt
cp .env.example .env
# Optional for real local inference: ollama run llama3.2:1b (and set UPSTREAM_MODE=live or hybrid in .env)
uvicorn main:app --reload --port 8000
```

Run tests & 50-prompt benchmark:

```bash
cd backend
pytest -v
python scripts/benchmark_50.py --in-process
```

### 2. Real-Time Dashboard

```bash
cd dashboard
npm install
npm run dev
```

Open `http://localhost:5173` and click **发送演示流量 (4条)** or run `python scripts/benchmark_50.py --base-url http://localhost:8000` to watch live WebSocket metrics stream in.
