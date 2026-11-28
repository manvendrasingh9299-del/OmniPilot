"""Secret redaction for logs, audit trails and approval prompts.

Anything that leaves the process boundary (log files, API events, prompts shown to a
human) must pass through these helpers so that credentials are never written in clear.
"""

from __future__ import annotations

import re
from typing import Any

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
)
_KEY_VALUE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key)(\s*[:=]\s*)(\S+)"
)
MASK = "[REDACTED]"


def redact_text(text: str) -> str:
    """Mask API keys, tokens, private keys and ``password=...`` style pairs in ``text``."""
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(MASK, text)
    return _KEY_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)


def describe_text(text: str, sensitive: bool = False, limit: int = 80) -> str:
    """Return a log-safe description of typed or copied text.

    Sensitive text is never shown, only its length. Other text is secret-scrubbed and
    truncated.
    """
    if sensitive:
        return f"[REDACTED:{len(text)} chars]"
    safe = redact_text(text)
    if len(safe) > limit:
        safe = f"{safe[:limit]}…(+{len(text) - limit} chars)"
    return safe


def redact_obj(obj: Any, max_len: int = 200) -> Any:
    """Recursively redact strings inside dicts/lists and truncate long values."""
    if isinstance(obj, str):
        safe = redact_text(obj)
        return safe if len(safe) <= max_len else f"{safe[:max_len]}…"
    if isinstance(obj, dict):
        return {k: redact_obj(v, max_len) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v, max_len) for v in obj]
    return obj
