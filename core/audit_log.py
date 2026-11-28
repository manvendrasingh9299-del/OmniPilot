"""Append-only JSON-lines audit trail. Everything is secret-redacted before it is written."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from security.redaction import redact_obj


class AuditLog:
    """One JSON object per line: who/what/when/outcome for every action and decision."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(self, event: str, **fields: Any) -> None:
        """Append an event. Never raises: a logging failure must not break a task."""
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}Z",
            "event": event,
            **redact_obj(fields),
        }
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def read(self) -> list[dict[str, Any]]:
        """Return all entries (used by tests and the future dashboard)."""
        if not self.path.is_file():
            return []
        with self.path.open(encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
