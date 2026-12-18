import asyncio
import json
import re
from typing import Any, AsyncIterator, Literal

import httpx

from config import settings
from core.pii_vault import PLACEHOLDER_RE


def _extract_last_user_text(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return " ".join(
                    str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text"
                )
    return ""


class MockUpstream:
    """
    Built-in offline mock upstream for instant testing without API keys or Ollama.
    Intentionally splits placeholders across chunks in streaming mode to exercise
    StreamingRehydrator's sliding-window buffer.
    """

    @staticmethod
    def _build_reply(target: Literal["LOCAL", "CLOUD"], messages: list[dict[str, Any]]) -> str:
        prompt = _extract_last_user_text(messages)
        placeholders = PLACEHOLDER_RE.findall(prompt)
        tag_str = ", ".join(f"<{p}>" for p in placeholders)

        if target == "LOCAL":
            base = f"[Local Mock ({settings.local_model})] 已在本地零成本处理你的请求。"
        else:
            base = f"[Cloud Mock ({settings.cloud_model})] 已完成深度分析与结构化处理。"

        if tag_str:
            return f"{base} 检测到脱敏实体：{tag_str}，已安全处理完毕。"
        snippet = re.sub(r"\s+", " ", prompt).strip()[:60]
        return f"{base} 摘要：\"{snippet}\""

    async def stream_chat(
        self,
        target: Literal["LOCAL", "CLOUD"],
        model: str,
        messages: list[dict[str, Any]],
        temperature: float | None = 0.7,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        reply = self._build_reply(target, messages)
        # Split into small 3-char chunks to intentionally slice across <TAG_1> boundaries
        step = 3
        for i in range(0, len(reply), step):
            yield reply[i : i + step]
            await asyncio.sleep(0.01)

    async def complete_chat(
        self,
        target: Literal["LOCAL", "CLOUD"],
        model: str,
        messages: list[dict[str, Any]],
        temperature: float | None = 0.7,
        max_tokens: int | None = None,
    ) -> str:
        return self._build_reply(target, messages)


class OpenAICompatibleUpstream:
    """Streams or completes against any OpenAI-compatible /chat/completions endpoint (Ollama or Cloud)."""

    def __init__(self, base_url: str, api_key: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _endpoint(self) -> str:
        if self.base_url.endswith("/v1"):
            return f"{self.base_url}/chat/completions"
        return f"{self.base_url}/v1/chat/completions"

    async def stream_chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float | None = 0.7,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        async with httpx.AsyncClient(timeout=60.0) as client:
            async with client.stream("POST", self._endpoint(), headers=self._headers(), json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[len("data:") :].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk_json = json.loads(data_str)
                        delta = chunk_json["choices"][0].get("delta", {})
                        content = delta.get("content")
                        if content:
                            yield content
                    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                        continue

    async def complete_chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float | None = 0.7,
        max_tokens: int | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(self._endpoint(), headers=self._headers(), json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"].get("content") or ""


class UpstreamDispatcher:
    """Dispatches LOCAL / CLOUD requests to live endpoints or built-in MockUpstream."""

    def __init__(self) -> None:
        self.mock = MockUpstream()
        self.ollama = OpenAICompatibleUpstream(base_url=settings.ollama_base_url)
        self.cloud = OpenAICompatibleUpstream(
            base_url=settings.cloud_base_url,
            api_key=settings.cloud_api_key,
        )

    def _should_use_mock(self, target: Literal["LOCAL", "CLOUD"]) -> bool:
        if settings.upstream_mode == "mock":
            return True
        if target == "CLOUD" and not settings.cloud_api_key:
            return settings.upstream_mode != "live"
        return False

    def resolve_model(self, target: Literal["LOCAL", "CLOUD"], requested_model: str) -> str:
        if requested_model and requested_model not in {"auto", "local", "cloud"}:
            return requested_model
        return settings.local_model if target == "LOCAL" else settings.cloud_model

    async def stream(
        self,
        target: Literal["LOCAL", "CLOUD"],
        requested_model: str,
        messages: list[dict[str, Any]],
        temperature: float | None = 0.7,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        model = self.resolve_model(target, requested_model)
        if self._should_use_mock(target):
            async for chunk in self.mock.stream_chat(target, model, messages, temperature, max_tokens):
                yield chunk
            return

        client = self.ollama if target == "LOCAL" else self.cloud
        try:
            async for chunk in client.stream_chat(model, messages, temperature, max_tokens):
                yield chunk
        except Exception:
            if settings.upstream_mode == "auto":
                async for chunk in self.mock.stream_chat(target, model, messages, temperature, max_tokens):
                    yield chunk
            else:
                raise

    async def complete(
        self,
        target: Literal["LOCAL", "CLOUD"],
        requested_model: str,
        messages: list[dict[str, Any]],
        temperature: float | None = 0.7,
        max_tokens: int | None = None,
    ) -> str:
        model = self.resolve_model(target, requested_model)
        if self._should_use_mock(target):
            return await self.mock.complete_chat(target, model, messages, temperature, max_tokens)

        client = self.ollama if target == "LOCAL" else self.cloud
        try:
            return await client.complete_chat(model, messages, temperature, max_tokens)
        except Exception:
            if settings.upstream_mode == "auto":
                return await self.mock.complete_chat(target, model, messages, temperature, max_tokens)
            raise
