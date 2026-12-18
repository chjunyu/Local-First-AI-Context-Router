import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Optional


@dataclass
class CacheHit:
    response_text: str
    similarity: float


class SemanticCache:
    """
    Lightweight masked-prompt semantic cache using character n-gram + word cosine similarity.
    Stores ONLY masked prompts & masked responses so PII never leaks across requests.
    """

    def __init__(self, threshold: float = 0.88, max_entries: int = 256) -> None:
        self.threshold = threshold
        self.max_entries = max_entries
        self._entries: list[tuple[Counter[str], float, str]] = []

    @staticmethod
    def _vectorize(text: str) -> tuple[Counter[str], float]:
        normalized = re.sub(r"\s+", " ", text.lower().strip())
        tokens: list[str] = re.findall(r"[\w<>]+", normalized)
        # Add character 3-grams to support Chinese/English fuzzy similarity without external models
        ngrams = [normalized[i : i + 3] for i in range(max(0, len(normalized) - 2))]
        counts = Counter(tokens + ngrams)
        norm = math.sqrt(sum(v * v for v in counts.values()))
        return counts, norm

    @staticmethod
    def _cosine(a: Counter[str], norm_a: float, b: Counter[str], norm_b: float) -> float:
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        if len(a) > len(b):
            a, b = b, a
        dot = sum(val * b.get(key, 0) for key, val in a.items())
        return dot / (norm_a * norm_b)

    def get(self, masked_prompt: str) -> Optional[CacheHit]:
        if not masked_prompt.strip() or not self._entries:
            return None
        vec, norm = self._vectorize(masked_prompt)
        best_sim = 0.0
        best_resp: Optional[str] = None

        for entry_vec, entry_norm, entry_resp in self._entries:
            sim = self._cosine(vec, norm, entry_vec, entry_norm)
            if sim > best_sim:
                best_sim = sim
                best_resp = entry_resp

        if best_resp is not None and best_sim >= self.threshold:
            return CacheHit(response_text=best_resp, similarity=round(best_sim, 4))
        return None

    def set(self, masked_prompt: str, masked_response: str) -> None:
        if not masked_prompt.strip() or not masked_response.strip():
            return
        vec, norm = self._vectorize(masked_prompt)
        if len(self._entries) >= self.max_entries:
            self._entries.pop(0)
        self._entries.append((vec, norm, masked_response))

    def clear(self) -> None:
        self._entries.clear()
