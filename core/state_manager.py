"""Shared, thread-safe snapshot of what the operator currently knows about its environment."""

from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from adapters.base import WindowInfo


@dataclass(frozen=True)
class AgentState:
    """Immutable snapshot of the operator's situational awareness."""

    current_task_id: str | None = None
    active_window: WindowInfo | None = None
    last_action: str | None = None
    last_screenshot_path: str | None = None
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class StateManager:
    """Holds the latest :class:`AgentState`; every update produces a new snapshot."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = AgentState()

    def update(self, **changes: Any) -> AgentState:
        with self._lock:
            self._state = replace(self._state, updated_at=time.time(), **changes)
            return self._state

    @property
    def snapshot(self) -> AgentState:
        with self._lock:
            return self._state
