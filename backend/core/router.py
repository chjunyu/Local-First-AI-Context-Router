import re
from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class RouteDecision:
    target: Literal["LOCAL", "CLOUD"]
    score: int
    reasons: list[str] = field(default_factory=list)


class RuleBasedRouter:
    """Explainable difficulty router that scores requests for local vs cloud execution."""

    _COMPLEX_KEYWORDS_RE = re.compile(
        r"(?:\b(?:debug|refactor|architecture|optimize|traceback|exception|benchmark|security|concurrency)\b"
        r"|报错|重构|架构|证明|对比|深入分析|性能优化|源码)",
        re.IGNORECASE,
    )
    _CODE_OR_TRACE_RE = re.compile(r"(?:```|File \".+?\", line \d+|Traceback \(most recent call last\)|Error:|Exception:)")

    def __init__(self, threshold: int = 50) -> None:
        self.threshold = threshold

    @staticmethod
    def _extract_text(messages: list[dict[str, Any]]) -> str:
        parts: list[str] = []
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, str):
                parts.append(content)
            elif isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        parts.append(str(item.get("text", "")))
        return "\n".join(parts)

    def route(self, messages: list[dict[str, Any]], requested_model: str = "auto") -> RouteDecision:
        model_lower = (requested_model or "auto").lower().strip()
        if model_lower in {"local", "ollama"} or model_lower.startswith("ollama/"):
            return RouteDecision(target="LOCAL", score=0, reasons=[f"Explicit local model requested ({requested_model})"])
        if model_lower in {"cloud"} or model_lower.startswith(("gpt-", "gemini-", "claude-", "deepseek-")):
            return RouteDecision(target="CLOUD", score=100, reasons=[f"Explicit cloud model requested ({requested_model})"])

        full_text = self._extract_text(messages)
        latest_text = ""
        if messages:
            last_content = messages[-1].get("content")
            latest_text = last_content if isinstance(last_content, str) else self._extract_text([messages[-1]])

        score = 0
        reasons: list[str] = []

        char_len = len(latest_text)
        if char_len > 400:
            score += 30
            reasons.append(f"Long prompt ({char_len} chars > 400): +30")
        if char_len > 1200:
            score += 20
            reasons.append(f"Very long prompt ({char_len} chars > 1200): +20")

        kw_matches = self._COMPLEX_KEYWORDS_RE.findall(full_text)
        if kw_matches:
            score += 40
            unique_kws = ", ".join(sorted(set(kw_matches))[:3])
            reasons.append(f"Complex reasoning keywords ({unique_kws}): +40")

        if self._CODE_OR_TRACE_RE.search(full_text):
            score += 35
            reasons.append("Code block or stack trace detected: +35")

        if len(messages) > 4:
            score += 15
            reasons.append(f"Multi-turn context ({len(messages)} messages): +15")

        if not reasons:
            reasons.append("Simple short query: +0")

        target: Literal["LOCAL", "CLOUD"] = "CLOUD" if score >= self.threshold else "LOCAL"
        return RouteDecision(target=target, score=score, reasons=reasons)
