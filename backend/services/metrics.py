import asyncio
from collections import deque
from typing import Any

from fastapi import WebSocket
from models import RouteMetricEvent

try:
    import tiktoken

    _ENCODING = tiktoken.get_encoding("cl100k_base")
except Exception:
    _ENCODING = None


def count_text_tokens(text: str) -> int:
    if not text:
        return 0
    if _ENCODING is not None:
        try:
            return len(_ENCODING.encode(text))
        except Exception:
            pass
    # Offline-safe fallback approximation
    return max(1, (len(text) + 2) // 3)


def count_messages_tokens(messages: list[dict[str, Any]]) -> int:
    total = 0
    for msg in messages:
        total += 4  # per-message framing overhead
        content = msg.get("content")
        if isinstance(content, str):
            total += count_text_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    total += count_text_tokens(str(part.get("text", "")))
    return total + 2


class MetricsHub:
    """Tracks aggregate savings/latency metrics and broadcasts events to WebSocket clients."""

    def __init__(self, history_size: int = 50) -> None:
        self.history: deque[dict[str, Any]] = deque(maxlen=history_size)
        self.clients: set[WebSocket] = set()
        self.total_requests = 0
        self.cache_hits = 0
        self.local_routes = 0
        self.cloud_routes = 0
        self.total_raw_tokens = 0
        self.total_sent_tokens = 0
        self.total_cloud_tokens_saved = 0
        self.total_pii_masked = 0

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.clients.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self.clients.discard(websocket)

    async def record_and_broadcast(self, event: RouteMetricEvent) -> None:
        self.total_requests += 1
        if event.tier == "CACHE":
            self.cache_hits += 1
        elif event.tier == "LOCAL":
            self.local_routes += 1
        else:
            self.cloud_routes += 1

        self.total_raw_tokens += event.raw_tokens
        self.total_sent_tokens += event.sent_tokens
        self.total_cloud_tokens_saved += event.cloud_tokens_saved
        self.total_pii_masked += event.pii_masked_count

        payload = event.model_dump()
        self.history.append(payload)

        if not self.clients:
            return

        stale: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await asyncio.wait_for(ws.send_json(payload), timeout=1.0)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.clients.discard(ws)

    def summary(self) -> dict[str, Any]:
        overall_savings_pct = (
            round((self.total_cloud_tokens_saved / self.total_raw_tokens) * 100, 2)
            if self.total_raw_tokens > 0
            else 0.0
        )
        return {
            "total_requests": self.total_requests,
            "cache_hits": self.cache_hits,
            "local_routes": self.local_routes,
            "cloud_routes": self.cloud_routes,
            "total_raw_tokens": self.total_raw_tokens,
            "total_sent_tokens": self.total_sent_tokens,
            "total_cloud_tokens_saved": self.total_cloud_tokens_saved,
            "overall_savings_pct": overall_savings_pct,
            "total_pii_masked": self.total_pii_masked,
            "recent_events": list(self.history),
        }
