"""Tasks, steps and their lifecycle status."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

from core.actions import Action
from core.errors import ActionValidationError


class TaskStatus(str, Enum):
    """Lifecycle states for tasks and steps."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    STOPPED = "stopped"  # emergency stop


@dataclass
class Step:
    """One action within a task, with its execution record."""

    action: Action
    status: TaskStatus = TaskStatus.PENDING
    attempts: int = 0
    error: str | None = None
    result: dict[str, Any] = field(default_factory=dict)     # log-safe summary
    data: dict[str, Any] = field(default_factory=dict)       # full payload, kept in memory only
    started_at: float | None = None
    finished_at: float | None = None


@dataclass
class Task:
    """A goal expressed as an ordered list of steps."""

    goal: str
    steps: list[Step]
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: TaskStatus = TaskStatus.PENDING
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Task":
        """Build a task from ``{"goal": "...", "steps": [{"type": "click", ...}, ...]}``."""
        raw_steps = data.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise ActionValidationError("Task needs a non-empty 'steps' list")
        steps = []
        for i, raw in enumerate(raw_steps, start=1):
            try:
                steps.append(Step(Action.from_dict(raw)))
            except ActionValidationError as exc:
                raise ActionValidationError(f"Step {i}: {exc}") from exc
        return cls(goal=str(data.get("goal", "")), steps=steps)

    @classmethod
    def from_file(cls, path: str | Path) -> "Task":
        """Load a task from a JSON file."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ActionValidationError(f"{path}: invalid JSON: {exc}") from exc
        return cls.from_dict(data)

    @property
    def completed_steps(self) -> int:
        return sum(1 for s in self.steps if s.status is TaskStatus.COMPLETED)

    @property
    def is_finished(self) -> bool:
        return self.status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.STOPPED}


class TaskManager:
    """In-memory task registry (persistence arrives with the memory system in Phase 6)."""

    def __init__(self) -> None:
        self._tasks: dict[str, Task] = {}

    def add(self, task: Task) -> Task:
        self._tasks[task.id] = task
        return task

    def get(self, task_id: str) -> Task | None:
        return self._tasks.get(task_id)

    def list(self) -> list[Task]:
        return list(self._tasks.values())
