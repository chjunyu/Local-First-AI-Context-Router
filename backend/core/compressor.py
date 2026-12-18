import copy
import re
from dataclasses import dataclass
from typing import Any

from core.pii_vault import PLACEHOLDER_RE


@dataclass
class CompressionResult:
    messages: list[dict[str, Any]]
    applied: bool
    original_chars: int
    compressed_chars: int


class ContextCompressor:
    """
    Fast, zero-GPU context compressor:
    - Deduplicates repeated consecutive log lines
    - Collapses excessive blank lines and trailing whitespace
    - Removes decorative comment dividers (e.g., # ----- or // =====)
    - Preserves all PII placeholders (<TAG_N>) intact
    """

    _DECORATIVE_COMMENT_RE = re.compile(r"^\s*(?:#|//|/\*|\*)\s*[-=*_~]{4,}\s*(?:\*/)?\s*$")
    _MULTI_BLANK_RE = re.compile(r"\n{3,}")

    def __init__(self, min_chars: int = 300) -> None:
        self.min_chars = min_chars

    def compress_text(self, text: str) -> str:
        if not text or len(text) < self.min_chars:
            return text

        # Protect placeholders before any structural trimming
        protected: dict[str, str] = {}
        reverse_protected: dict[str, str] = {}

        def _protect(m: re.Match[str]) -> str:
            val = m.group(0)
            if val in reverse_protected:
                return reverse_protected[val]
            token = f"__PH_SAFE_{len(protected)}__"
            protected[token] = val
            reverse_protected[val] = token
            return token

        safe_text = PLACEHOLDER_RE.sub(_protect, text)

        lines = safe_text.splitlines()
        cleaned: list[str] = []
        prev_line: str | None = None
        repeat_count = 0

        for raw_line in lines:
            line = raw_line.rstrip()
            if self._DECORATIVE_COMMENT_RE.match(line):
                continue

            if line and line == prev_line:
                repeat_count += 1
                continue

            if repeat_count > 0:
                cleaned.append(f"... [repeated {repeat_count} more times]")
                repeat_count = 0

            cleaned.append(line)
            prev_line = line

        if repeat_count > 0:
            cleaned.append(f"... [repeated {repeat_count} more times]")

        result = "\n".join(cleaned)
        result = self._MULTI_BLANK_RE.sub("\n\n", result).strip()

        # Restore protected placeholders
        for token, original in protected.items():
            result = result.replace(token, original)

        return result

    def compress_messages(self, messages: list[dict[str, Any]]) -> CompressionResult:
        orig_chars = 0
        comp_chars = 0
        out = copy.deepcopy(messages)

        for msg in out:
            content = msg.get("content")
            if isinstance(content, str):
                orig_chars += len(content)
                compressed = self.compress_text(content)
                msg["content"] = compressed
                comp_chars += len(compressed)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                        orig_chars += len(part["text"])
                        compressed = self.compress_text(part["text"])
                        part["text"] = compressed
                        comp_chars += len(compressed)

        return CompressionResult(
            messages=out,
            applied=comp_chars < orig_chars,
            original_chars=orig_chars,
            compressed_chars=comp_chars,
        )
