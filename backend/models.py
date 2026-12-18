from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"] | str
    content: Optional[str | list[dict[str, Any]]] = ""
    name: Optional[str] = None
    tool_calls: Optional[list[dict[str, Any]]] = None
    tool_call_id: Optional[str] = None


class StreamOptions(BaseModel):
    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    model: str = "auto"
    messages: list[ChatMessage]
    temperature: Optional[float] = 0.7
    max_tokens: Optional[int] = None
    stream: bool = False
    stream_options: Optional[StreamOptions] = None
    # Allow extra OpenAI parameters without failing validation
    model_config = {"extra": "allow"}


class ModelCard(BaseModel):
    id: str
    object: str = "model"
    created: int = 1734500000
    owned_by: str = "local-context-router"


class ModelListResponse(BaseModel):
    object: str = "list"
    data: list[ModelCard]


class RouteMetricEvent(BaseModel):
    request_id: str
    timestamp: float
    tier: Literal["CACHE", "LOCAL", "CLOUD"]
    target_model: str
    raw_tokens: int
    sent_tokens: int
    cloud_tokens_saved: int
    savings_pct: float
    pii_masked_count: int
    compression_applied: bool
    latency_ms: float
    route_score: int
    route_reasons: list[str] = Field(default_factory=list)
    raw_preview: str = ""
    masked_preview: str = ""
    rehydrated_preview: str = ""
    pii_tags: list[str] = Field(default_factory=list)
