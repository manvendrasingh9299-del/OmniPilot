"""Secret redaction for logs, audit trails and approval prompts.

Anything that leaves the process boundary (log files, API events, prompts shown to a
human) must pass through these helpers so that credentials are never written in clear.
"""

from __future__ import annotations

import re
import unicodedata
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


def sanitize_untrusted(text: str, limit: int = 80, keep_newlines: bool = False) -> str:
    """Make text read from the screen, a web page or a file listing safe to show a model.

    Removes control characters, collapses whitespace, scrubs secret patterns, neutralises ``<``/``>``
    so the text cannot close the data block it is embedded in, and truncates. With ``keep_newlines``
    line breaks survive (at most one blank line in a row), which keeps listings readable.
    """
    # Whitespace controls become spaces (or, when kept, line breaks) BEFORE other controls are dropped,
    # otherwise "a\nb" would turn into "ab".
    if keep_newlines:
        text = re.sub(r"[\t\v\f\u2028\u2029]", " ", text.replace("\r\n", "\n").replace("\r", "\n"))
    else:
        text = re.sub(r"[\t\r\n\v\f\u2028\u2029]", " ", text)
    allowed = {" ", "\n"} if keep_newlines else {" "}
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C" or ch in allowed)
    if keep_newlines:
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r" ?\n ?", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
    else:
        text = re.sub(r"\s+", " ", text).strip()
    text = redact_text(text).replace("<", "(").replace(">", ")")
    return text if len(text) <= limit else text[: limit - 1] + "…"
