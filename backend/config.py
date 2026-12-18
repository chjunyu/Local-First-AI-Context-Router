import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    upstream_mode: str = os.getenv("UPSTREAM_MODE", "mock").lower()
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    local_model: str = os.getenv("LOCAL_MODEL", "qwen2.5:1.5b")

    cloud_base_url: str = os.getenv("CLOUD_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    cloud_api_key: str = os.getenv("CLOUD_API_KEY", "")
    cloud_model: str = os.getenv("CLOUD_MODEL", "gpt-4o-mini")

    router_complexity_threshold: int = int(os.getenv("ROUTER_COMPLEXITY_THRESHOLD", "50"))
    compress_min_chars: int = int(os.getenv("COMPRESS_MIN_CHARS", "300"))

    semantic_cache_enabled: bool = os.getenv("SEMANTIC_CACHE_ENABLED", "true").lower() == "true"
    semantic_cache_threshold: float = float(os.getenv("SEMANTIC_CACHE_THRESHOLD", "0.88"))


settings = Settings()
