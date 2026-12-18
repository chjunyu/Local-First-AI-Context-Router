import copy
import re
from typing import Any, Iterable

TAG_TYPES = ("SECRET", "EMAIL", "IDCARD", "BANKCARD", "PHONE", "IPV4", "PERSON")
PLACEHOLDER_RE = re.compile(r"<((?:SECRET|EMAIL|IDCARD|BANKCARD|PHONE|IPV4|PERSON)_\d+)>")
VALID_TAG_PREFIX_RE = re.compile(r"^<(?:[A-Z0-9]+(?:_\d*)?)?$")


def _is_valid_luhn(digits: str) -> bool:
    """Validate 13-19 digit card numbers using the Luhn checksum."""
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    # Reject trivial all-same-digit sequences
    if len(set(digits)) == 1:
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _is_valid_cn_idcard(code: str) -> bool:
    """Validate 18-digit Chinese Resident ID (GB 11643-1999) checksum."""
    if len(code) != 18 or not code[:17].isdigit():
        return False
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    check_map = "10X98765432"
    total = sum(int(code[i]) * weights[i] for i in range(17))
    expected = check_map[total % 11]
    return code[17].upper() == expected


class PIIVault:
    """Per-request PII detection, deterministic masking, and rehydration."""

    _SECRET_PATTERNS: list[re.Pattern[str]] = [
        # Provider API keys, JWTs, and Bearer tokens
        re.compile(
            r"(?:"
            r"sk-(?:proj-)?[A-Za-z0-9_-]{16,}"
            r"|ghp_[A-Za-z0-9]{20,}"
            r"|github_pat_[A-Za-z0-9_]{20,}"
            r"|AIza[0-9A-Za-z_-]{20,}"
            r"|AKIA[0-9A-Z]{16}"
            r"|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
            r"|(?<=Bearer\s)[A-Za-z0-9._-]{16,}"
            r")"
        ),
    ]

    _KV_SECRET_RE = re.compile(
        r"(?i)(\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|pwd|private[_-]?key)\b\s*[:=]\s*['\"]?)([^\s'\",;}{]{6,})(['\"]?)"
    )

    _EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
    _IDCARD_RE = re.compile(
        r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
    )
    _BANKCARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
    _PHONE_RE = re.compile(r"(?<!\d)(?:\+\d{1,3}[-\s]?\d{6,12}|1[3-9]\d{9})(?!\d)")
    _IPV4_RE = re.compile(
        r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
    )

    _NAMED_PERSON_RE = re.compile(
        r"(?:姓名|联系人|负责人|作者|收件人|患者|客户|员工|用户|Name|Contact|Author|Assignee)\s*[:：]\s*"
        r"([\u4e00-\u9fa5]{2,4}|[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)"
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

        # 2. Contextual person names (e.g., "姓名: 张三", "Contact: Alice Smith")
        def _replace_named_person(match: re.Match[str]) -> str:
            full = match.group(0)
            person = match.group(1)
            ph = self._get_or_create_placeholder("PERSON", person)
            return full.replace(person, ph, 1)

        masked = self._NAMED_PERSON_RE.sub(_replace_named_person, masked)

        # 3. Secrets & key=value credentials
        for pattern in self._SECRET_PATTERNS:
            masked = pattern.sub(
                lambda m: self._get_or_create_placeholder("SECRET", m.group(0)),
                masked,
            )

        def _replace_kv_secret(match: re.Match[str]) -> str:
            prefix, secret_val, suffix = match.group(1), match.group(2), match.group(3)
            if PLACEHOLDER_RE.fullmatch(secret_val):
                return match.group(0)
            ph = self._get_or_create_placeholder("SECRET", secret_val)
            return f"{prefix}{ph}{suffix}"

        masked = self._KV_SECRET_RE.sub(_replace_kv_secret, masked)

        # 4. Email
        masked = self._EMAIL_RE.sub(
            lambda m: self._get_or_create_placeholder("EMAIL", m.group(0)),
            masked,
        )

        # 5. Chinese ID Card (checksum-verified)
        def _replace_idcard(match: re.Match[str]) -> str:
            val = match.group(0)
            if _is_valid_cn_idcard(val):
                return self._get_or_create_placeholder("IDCARD", val)
            return val

        masked = self._IDCARD_RE.sub(_replace_idcard, masked)

        # 6. Bank / Credit Card (Luhn-verified)
        def _replace_bankcard(match: re.Match[str]) -> str:
            raw_val = match.group(0).strip()
            digits = re.sub(r"[ -]", "", raw_val)
            if _is_valid_luhn(digits):
                ph = self._get_or_create_placeholder("BANKCARD", raw_val)
                return match.group(0).replace(raw_val, ph, 1)
            return match.group(0)

        masked = self._BANKCARD_RE.sub(_replace_bankcard, masked)

        # 7. Phone numbers (after IDCARD/BANKCARD so substrings aren't double-matched)
        masked = self._PHONE_RE.sub(
            lambda m: self._get_or_create_placeholder("PHONE", m.group(0)),
            masked,
        )

        # 8. IPv4 addresses
        masked = self._IPV4_RE.sub(
            lambda m: self._get_or_create_placeholder("IPV4", m.group(0)),
            masked,
        )

        return masked

    def mask_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Deep-copy and mask all message contents, names, and tool_calls across full history."""
        masked_messages = copy.deepcopy(messages)
        for msg in masked_messages:
            if isinstance(msg.get("name"), str) and msg["name"].strip():
                msg["name"] = self._get_or_create_placeholder("PERSON", msg["name"].strip())

            content = msg.get("content")
            if isinstance(content, str):
                msg["content"] = self.mask_text(content)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                        part["text"] = self.mask_text(part["text"])

            tool_calls = msg.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if isinstance(tc, dict):
                        fn = tc.get("function")
                        if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                            fn["arguments"] = self.mask_text(fn["arguments"])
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

    @property
    def masked_tags(self) -> list[str]:
        return [ph.strip("<>") for ph in self.mapping.keys()]


class StreamingRehydrator:
    """
    Sliding-window buffer that rehydrates placeholders like <PERSON_1> or <BANKCARD_1>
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
