import json
import time
import uuid
from typing import Any, AsyncIterator

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from config import settings
from core.cache import SemanticCache
from core.compressor import ContextCompressor
from core.pii_vault import PIIVault, StreamingRehydrator
from core.router import RuleBasedRouter
from models import ChatCompletionRequest, ModelCard, ModelListResponse, RouteMetricEvent
from services.metrics import MetricsHub, count_messages_tokens, count_text_tokens
from services.upstream import UpstreamDispatcher

app = FastAPI(
    title="Local-First AI Context Router",
    version="0.1.0",
    description="OpenAI-compatible semantic routing gateway with PII vault, compression, and hybrid local/cloud execution.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

router_engine = RuleBasedRouter(threshold=settings.router_complexity_threshold)
compressor = ContextCompressor(min_chars=settings.compress_min_chars)
semantic_cache = SemanticCache(threshold=settings.semantic_cache_threshold)
upstream = UpstreamDispatcher()
metrics_hub = MetricsHub()


def _sse_chunk(
    request_id: str,
    created: int,
    model: str,
    content: str | None = None,
    finish_reason: str | None = None,
    usage: dict[str, int] | None = None,
) -> str:
    delta: dict[str, Any] = {}
    if content is not None:
        delta["content"] = content
    payload: dict[str, Any] = {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": delta,
                "finish_reason": finish_reason,
            }
        ],
    }
    if usage is not None:
        payload["usage"] = usage
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _last_user_content(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content")
            if isinstance(content, str):
                return content
    return ""


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "upstream_mode": settings.upstream_mode}


@app.get("/v1/models", response_model=ModelListResponse)
async def list_models() -> ModelListResponse:
    models = [
        ModelCard(id="auto"),
        ModelCard(id="local"),
        ModelCard(id="cloud"),
        ModelCard(id=settings.local_model),
        ModelCard(id=settings.cloud_model),
    ]
    # Deduplicate while preserving order
    seen: set[str] = set()
    unique_models: list[ModelCard] = []
    for m in models:
        if m.id not in seen:
            seen.add(m.id)
            unique_models.append(m)
    return ModelListResponse(data=unique_models)


@app.get("/api/metrics/summary")
async def get_metrics_summary() -> dict[str, Any]:
    return metrics_hub.summary()


@app.websocket("/ws/metrics")
async def ws_metrics(websocket: WebSocket) -> None:
    await metrics_hub.connect(websocket)
    try:
        # Send initial snapshot immediately upon connection
        await websocket.send_json({"type": "snapshot", "data": metrics_hub.summary()})
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        metrics_hub.disconnect(websocket)
    except Exception:
        metrics_hub.disconnect(websocket)


@app.post("/v1/chat/completions")
async def chat_completions(body: ChatCompletionRequest) -> Any:
    start_ts = time.perf_counter()
    request_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    created = int(time.time())

    raw_messages = [m.model_dump(exclude_none=True) for m in body.messages]
    raw_tokens = count_messages_tokens(raw_messages)
    raw_last_prompt = _last_user_content(raw_messages)

    # 1. Mask PII across the full conversation history BEFORE cache lookup
    vault = PIIVault()
    masked_messages = vault.mask_messages(raw_messages)
    masked_last_prompt = _last_user_content(masked_messages)

    # 2. Check masked-first semantic cache
    if settings.semantic_cache_enabled:
        hit = semantic_cache.get(masked_last_prompt)
        if hit is not None:
            rehydrated_reply = vault.rehydrate_text(hit.response_text)
            latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)
            completion_tokens = count_text_tokens(rehydrated_reply)
            event = RouteMetricEvent(
                request_id=request_id,
                timestamp=time.time(),
                tier="CACHE",
                target_model="semantic-cache",
                raw_tokens=raw_tokens,
                sent_tokens=0,
                cloud_tokens_saved=raw_tokens,
                savings_pct=100.0 if raw_tokens > 0 else 0.0,
                pii_masked_count=vault.masked_count,
                compression_applied=False,
                latency_ms=latency_ms,
                route_score=0,
                route_reasons=[f"Semantic cache hit (sim={hit.similarity})"],
                raw_preview=raw_last_prompt[:280],
                masked_preview=masked_last_prompt[:280],
                rehydrated_preview=rehydrated_reply[:280],
                pii_tags=vault.masked_tags,
            )
            await metrics_hub.record_and_broadcast(event)

            if body.stream:
                async def _cache_stream() -> AsyncIterator[str]:
                    yield _sse_chunk(request_id, created, "semantic-cache", content=rehydrated_reply)
                    usage = None
                    if body.stream_options and body.stream_options.include_usage:
                        usage = {
                            "prompt_tokens": raw_tokens,
                            "completion_tokens": completion_tokens,
                            "total_tokens": raw_tokens + completion_tokens,
                        }
                    yield _sse_chunk(request_id, created, "semantic-cache", finish_reason="stop", usage=usage)
                    yield "data: [DONE]\n\n"

                return StreamingResponse(_cache_stream(), media_type="text/event-stream")

            return JSONResponse(
                {
                    "id": request_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": "semantic-cache",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": rehydrated_reply},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": raw_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": raw_tokens + completion_tokens,
                    },
                }
            )

    # 3. Route decision
    decision = router_engine.route(masked_messages, requested_model=body.model)
    target_model = upstream.resolve_model(decision.target, body.model)

    # 4. Context compression (applied for CLOUD or long prompts)
    comp_result = compressor.compress_messages(masked_messages)
    final_messages = comp_result.messages
    sent_tokens = count_messages_tokens(final_messages)

    cloud_tokens_saved = raw_tokens if decision.target == "LOCAL" else max(0, raw_tokens - sent_tokens)
    savings_pct = round((cloud_tokens_saved / raw_tokens) * 100, 2) if raw_tokens > 0 else 0.0

    # 5. Streaming execution with sliding-window PII rehydration
    if body.stream:
        async def _stream_and_rehydrate() -> AsyncIterator[str]:
            rehydrator = StreamingRehydrator(vault.mapping)
            masked_reply_parts: list[str] = []
            rehydrated_reply_parts: list[str] = []

            async for chunk_text in upstream.stream(
                decision.target,
                body.model,
                final_messages,
                temperature=body.temperature,
                max_tokens=body.max_tokens,
            ):
                masked_reply_parts.append(chunk_text)
                out_text = rehydrator.feed(chunk_text)
                if out_text:
                    rehydrated_reply_parts.append(out_text)
                    yield _sse_chunk(request_id, created, target_model, content=out_text)

            tail = rehydrator.flush()
            if tail:
                rehydrated_reply_parts.append(tail)
                yield _sse_chunk(request_id, created, target_model, content=tail)

            full_masked_reply = "".join(masked_reply_parts)
            full_rehydrated_reply = "".join(rehydrated_reply_parts)
            if settings.semantic_cache_enabled:
                semantic_cache.set(masked_last_prompt, full_masked_reply)

            completion_tokens = count_text_tokens(full_rehydrated_reply)
            usage = None
            if body.stream_options and body.stream_options.include_usage:
                usage = {
                    "prompt_tokens": sent_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": sent_tokens + completion_tokens,
                }

            yield _sse_chunk(request_id, created, target_model, finish_reason="stop", usage=usage)
            yield "data: [DONE]\n\n"

            latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)
            event = RouteMetricEvent(
                request_id=request_id,
                timestamp=time.time(),
                tier=decision.target,
                target_model=target_model,
                raw_tokens=raw_tokens,
                sent_tokens=sent_tokens,
                cloud_tokens_saved=cloud_tokens_saved,
                savings_pct=savings_pct,
                pii_masked_count=vault.masked_count,
                compression_applied=comp_result.applied,
                latency_ms=latency_ms,
                route_score=decision.score,
                route_reasons=decision.reasons,
                raw_preview=raw_last_prompt[:280],
                masked_preview=masked_last_prompt[:280],
                rehydrated_preview=full_rehydrated_reply[:280],
                pii_tags=vault.masked_tags,
            )
            await metrics_hub.record_and_broadcast(event)

        return StreamingResponse(_stream_and_rehydrate(), media_type="text/event-stream")

    # 6. Non-streaming execution
    masked_reply = await upstream.complete(
        decision.target,
        body.model,
        final_messages,
        temperature=body.temperature,
        max_tokens=body.max_tokens,
    )
    rehydrated_reply = vault.rehydrate_text(masked_reply)
    if settings.semantic_cache_enabled:
        semantic_cache.set(masked_last_prompt, masked_reply)

    latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)
    completion_tokens = count_text_tokens(rehydrated_reply)
    event = RouteMetricEvent(
        request_id=request_id,
        timestamp=time.time(),
        tier=decision.target,
        target_model=target_model,
        raw_tokens=raw_tokens,
        sent_tokens=sent_tokens,
        cloud_tokens_saved=cloud_tokens_saved,
        savings_pct=savings_pct,
        pii_masked_count=vault.masked_count,
        compression_applied=comp_result.applied,
        latency_ms=latency_ms,
        route_score=decision.score,
        route_reasons=decision.reasons,
        raw_preview=raw_last_prompt[:280],
        masked_preview=masked_last_prompt[:280],
        rehydrated_preview=rehydrated_reply[:280],
        pii_tags=vault.masked_tags,
    )
    await metrics_hub.record_and_broadcast(event)

    return JSONResponse(
        {
            "id": request_id,
            "object": "chat.completion",
            "created": created,
            "model": target_model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": rehydrated_reply},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": sent_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": sent_tokens + completion_tokens,
            },
        }
    )
