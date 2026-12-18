import copy
import re
from typing import Any, Iterable

TAG_TYPES = ("SECRET", "EMAIL", "IDCARD", "PHONE", "IPV4", "PERSON")
PLACEHOLDER_RE = re.compile(r"<((?:SECRET|EMAIL|IDCARD|PHONE|IPV4|PERSON)_\d+)>")
VALID_TAG_PREFIX_RE = re.compile(r"^<(?:[A-Z0-9]+(?:_\d*)?)?$")


class PIIVault:
    """Per-request PII detection, deterministic masking, and rehydration."""

    _RULES: list[tuple[str, re.Pattern[str]]] = [
        (
            "SECRET",
            re.compile(
                r"(?:"
                r"sk-[A-Za-z0-9_-]{16,}"
                r"|ghp_[A-Za-z0-9]{20,}"
                r"|AIza[0-9A-Za-z_-]{20,}"
                r"|AKIA[0-9A-Z]{16}"
                r"|(?<=Bearer\s)[A-Za-z0-9._-]{16,}"
                r")"
            ),
        ),
        (
            "EMAIL",
            re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        ),
        (
            "IDCARD",
            re.compile(
                r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
            ),
        ),
        (
            "PHONE",
            re.compile(
                r"(?<!\d)(?:\+\d{1,3}[-\s]?\d{6,12}|1[3-9]\d{9})(?!\d)"
            ),
        ),
        (
            "IPV4",
            re.compile(
                r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
            ),
        ),
    ]

    _NAMED_PERSON_RE = re.compile(
        r"(?:姓名|联系人|员工|用户|Name|Contact)\s*[:：]\s*([\u4e00-\u9fa5]{2,4}|[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)"
    )

    def __init__(self, custom_names: Iterable[str] | None = None) -> None:
        self.mapping: dict[str, str] = {}
        self._reverse: dict[str, str] = {}
        self._counters: dict[str, int] = {tag: 0 for tag in TAG_TYPES}
        self._custom_names = sorted(
            {n.strip() for n in (custom_names or []) if n and n.strip()},
            key=len,
            reverse=True,
        )

    def _get_or_create_placeholder(self, tag: str, value: str) -> str:
        if value in self._reverse:
            return self._reverse[value]
        self._counters[tag] = self._counters.get(tag, 0) + 1
        placeholder = f"<{tag}_{self._counters[tag]}>"
        self.mapping[placeholder] = value
        self._reverse[value] = placeholder
        return placeholder

    def mask_text(self, text: str) -> str:
        if not text:
            return text

        masked = text

        # 1. Custom explicit names first
        for name in self._custom_names:
            if name in masked:
                ph = self._get_or_create_placeholder("PERSON", name)
                masked = masked.replace(name, ph)

        # 2. Contextual person names (e.g., "姓名: 张三")
        def _replace_named_person(match: re.Match[str]) -> str:
            full = match.group(0)
            person = match.group(1)
            ph = self._get_or_create_placeholder("PERSON", person)
            return full.replace(person, ph, 1)

        masked = self._NAMED_PERSON_RE.sub(_replace_named_person, masked)

        # 3. Structured PII regex rules
        for tag, pattern in self._RULES:
            masked = pattern.sub(
                lambda m, t=tag: self._get_or_create_placeholder(t, m.group(0)),
                masked,
            )

        return masked

    def mask_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Deep-copy and mask all message contents across the full conversation."""
        masked_messages = copy.deepcopy(messages)
        for msg in masked_messages:
            content = msg.get("content")
            if isinstance(content, str):
                msg["content"] = self.mask_text(content)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                        part["text"] = self.mask_text(part["text"])
        return masked_messages

    def rehydrate_text(self, text: str) -> str:
        if not text or not self.mapping:
            return text
        return PLACEHOLDER_RE.sub(
            lambda m: self.mapping.get(m.group(0), m.group(0)),
            text,
        )

    @property
    def masked_count(self) -> int:
        return len(self.mapping)


class StreamingRehydrator:
    """
    Sliding-window buffer that rehydrates placeholders like <PERSON_1>
    even when split across arbitrary SSE token chunks (e.g., '<PE', 'RSON', '_1>'),
    without stalling normal '<' operators in code (e.g., 'a < b').
    """

    def __init__(self, mapping: dict[str, str], max_tag_len: int = 24) -> None:
        self.mapping = mapping
        self.max_tag_len = max_tag_len
        self.buffer = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        if not self.mapping and not self.buffer:
            return chunk

        self.buffer += chunk
        output: list[str] = []

        while self.buffer:
            lt_idx = self.buffer.find("<")
            if lt_idx == -1:
                output.append(self.buffer)
                self.buffer = ""
                break

            if lt_idx > 0:
                output.append(self.buffer[:lt_idx])
                self.buffer = self.buffer[lt_idx:]

            # Now self.buffer starts with '<'
            match = PLACEHOLDER_RE.match(self.buffer)
            if match:
                placeholder = match.group(0)
                output.append(self.mapping.get(placeholder, placeholder))
                self.buffer = self.buffer[match.end():]
                continue

            gt_idx = self.buffer.find(">", 1)
            if gt_idx != -1:
                # Complete <...> sequence, but not a valid PII placeholder
                output.append(self.buffer[: gt_idx + 1])
                self.buffer = self.buffer[gt_idx + 1 :]
                continue

            # No '>' yet: hold only if it still looks like a valid placeholder prefix
            if len(self.buffer) <= self.max_tag_len and VALID_TAG_PREFIX_RE.match(self.buffer):
                break

            # Cannot be a placeholder (e.g., '< b' in code or exceeded max_tag_len)
            # Flush the '<' so we can continue scanning any later '<'
            output.append(self.buffer[0])
            self.buffer = self.buffer[1:]

        return "".join(output)

    def flush(self) -> str:
        if not self.buffer:
            return ""
        remaining = PLACEHOLDER_RE.sub(
            lambda m: self.mapping.get(m.group(0), m.group(0)),
            self.buffer,
        )
        self.buffer = ""
        return remaining
