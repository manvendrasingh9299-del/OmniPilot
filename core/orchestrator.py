"""Runs tasks step by step: validate -> (approve) -> execute -> record.

Phase 1 executes a fixed list of actions. Planning, the perception -> reasoning ->
action -> verification loop and retries are layered on top in Phases 3 and 5; the
safety gates here stay the same.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Awaitable

from adapters.base import WindowInfo
from core.actions import ActionResult
from config.settings import Settings
from core.audit_log import AuditLog
from core.errors import (
    ActionError, ApprovalDeniedError, BackendError, EmergencyStopError, PermissionDeniedError,
)
from core.state_manager import StateManager
from core.task_manager import Step, Task, TaskManager, TaskStatus
from core.actions import Action
from security.action_validator import ActionValidator, Decision, ValidationResult
from security.approval_manager import ApprovalManager, ApprovalRequest
from security.emergency_stop import CornerWatcher, EmergencyStop

if TYPE_CHECKING:
    from interaction.desktop_controller import DesktopController

log = logging.getLogger(__name__)


class Orchestrator:
    """Executes tasks safely. Blocking desktop calls run in worker threads."""

    def __init__(
        self,
        controller: "DesktopController",
        validator: ActionValidator,
        approvals: ApprovalManager,
        stop: EmergencyStop,
        audit: AuditLog,
        state: StateManager,
        settings: Settings,
        tasks: TaskManager | None = None,
    ) -> None:
        self.controller = controller
        self.validator = validator
        self.approvals = approvals
        self.stop = stop
        self.audit = audit
        self.state = state
        self.settings = settings
        self.tasks = tasks or TaskManager()
        #: Watch for the mouse in a screen corner while a task runs (set by bootstrap).
        self.watch_corners = False

    async def run_task(self, task: Task) -> Task:
        """Execute every step of ``task``; the returned task carries the final status."""
        self.tasks.add(task)
        task.status = TaskStatus.RUNNING
        task.started_at = time.time()
        self.state.update(current_task_id=task.id)
        self.audit.record("task_started", task_id=task.id, goal=task.goal, steps=len(task.steps))
        started = time.perf_counter()
        current: Step | None = None
        watcher = self._start_corner_watcher()
        try:
            self.stop.check()
            for index, step in enumerate(task.steps):
                current = step
                self.stop.check()
                await self._run_step(task, index, step)
                if index < len(task.steps) - 1:
                    await self._sleep(self.settings.action_delay)
            task.status = TaskStatus.COMPLETED
        except EmergencyStopError as exc:
            task.status, task.error = TaskStatus.STOPPED, str(exc)
            if current and current.status in {TaskStatus.RUNNING, TaskStatus.WAITING_FOR_APPROVAL}:
                current.status, current.error = TaskStatus.STOPPED, str(exc)
            log.warning("Task %s stopped: %s", task.id, exc)
        except (PermissionDeniedError, ApprovalDeniedError, ActionError, BackendError) as exc:
            await self._fail(task, current, exc)
        except Exception as exc:  # noqa: BLE001 - unexpected bugs must still end the task cleanly
            log.exception("Unexpected error in task %s", task.id)
            await self._fail(task, current, exc)
        finally:
            if watcher:
                watcher.close()
            task.finished_at = time.time()
            self.state.update(current_task_id=None)
            self.audit.record(
                "task_finished", task_id=task.id, status=task.status.value, error=task.error,
                completed_steps=task.completed_steps, total_steps=len(task.steps),
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )
        return task

    def _denied(self, task: Task, index: int, action: Action, verdict: ValidationResult) -> None:
        self.audit.record(
            "action_denied", task_id=task.id, step=index, action=action.loggable(),
            reason=verdict.reason, category=verdict.category,
        )
        raise PermissionDeniedError(verdict.reason)

    def _start_corner_watcher(self) -> CornerWatcher | None:
        if not self.watch_corners:
            return None
        try:
            display = self.controller.backend.displays()[0]
            return CornerWatcher(
                self.stop, self.controller.backend.mouse_position, (display.width, display.height)
            ).start()
        except Exception as exc:  # noqa: BLE001 - never fail a task because the watcher could not start
            log.warning("Corner fail-safe watcher not started: %s", exc)
            return None

    async def _run_step(self, task: Task, index: int, step: Step) -> None:
        action = step.action
        step.status, step.started_at = TaskStatus.RUNNING, time.time()
        step.attempts += 1

        window = await self._active_window() if self.validator.policy.allowed_apps else None
        # Deny early, before touching the screen or the browser at all.
        first = self.validator.validate(action, window)
        if first.decision is Decision.DENY:
            return self._denied(task, index, action, first)
        # Targets of clicks/fills are resolved FIRST so the safety check judges the real target.
        resolution = await asyncio.to_thread(self.controller.resolve, action)
        verdict = self.validator.validate(
            action, window, resolution.label if resolution else None, resolution.kind if resolution else None)
        if verdict.decision is Decision.DENY:
            return self._denied(task, index, action, verdict)

        if verdict.decision is Decision.NEEDS_APPROVAL:
            task.status = step.status = TaskStatus.WAITING_FOR_APPROVAL
            self.audit.record(
                "approval_requested", task_id=task.id, step=index, action=action.loggable(),
                reason=verdict.reason, category=verdict.category,
            )
            approved = await self._await_unless_stopped(self.approvals.request(ApprovalRequest(
                task.id, index, action.loggable(), verdict.reason, verdict.category,
            )))
            self.stop.check()
            task.status = step.status = TaskStatus.RUNNING
            self.audit.record(
                "approval_granted" if approved else "approval_denied",
                task_id=task.id, step=index,
            )
            if not approved:
                raise ApprovalDeniedError(f"Approval denied: {verdict.reason}")
            if resolution is not None:
                # The screen or page may have changed while a human was deciding: look the target up
                # again and require the SAME one, so approval always applies to what gets acted on.
                again = await asyncio.to_thread(self.controller.resolve, action)
                if again is None or not self.controller.same_target(resolution, again):
                    raise ActionError(
                        f"The screen or page changed while waiting for approval: {resolution.label!r} "
                        "is no longer the same target")
                resolution = again

        self.state.update(last_action=action.summary())
        started = time.perf_counter()
        if resolution is not None:
            result = await asyncio.to_thread(self.controller.execute_resolved, action, resolution)
        else:
            result = await asyncio.to_thread(self.controller.execute, action)
        sensitive = bool(action.params.get("sensitive"))
        step.status, step.finished_at = TaskStatus.COMPLETED, time.time()
        step.result = result.loggable(sensitive)
        step.data = result.data
        shot_path = None
        if self.settings.screenshot_after == "always":
            shot_path = await self._capture(f"{task.id}_step{index + 1}")
        self.audit.record(
            "action_completed", task_id=task.id, step=index, action=action.loggable(),
            result=step.result, screenshot=shot_path,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )

    async def _fail(self, task: Task, step: Step | None, exc: Exception) -> None:
        task.status, task.error = TaskStatus.FAILED, f"{type(exc).__name__}: {exc}"
        shot_path = None
        if step is not None:
            step.status, step.error, step.finished_at = TaskStatus.FAILED, str(exc), time.time()
        if self.settings.screenshot_after != "never":
            shot_path = await self._capture(f"{task.id}_error")
        self.audit.record(
            "action_failed", task_id=task.id,
            step=(task.steps.index(step) if step in task.steps else None),
            action=step.action.loggable() if step else None,
            error=task.error, screenshot=shot_path,
        )
        log.error("Task %s failed: %s", task.id, task.error)

    async def _capture(self, label: str) -> str | None:
        """Best-effort screenshot used as evidence; never raises."""
        try:
            shot = await asyncio.to_thread(
                self.controller.screenshots.capture, self.settings.display_index, True, label
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not capture evidence screenshot: %s", exc)
            return None
        path = str(shot.path) if shot.path else None
        self.state.update(last_screenshot_path=path)
        return path

    async def _active_window(self) -> WindowInfo | None:
        window = await asyncio.to_thread(self.controller.windows.active_window)
        self.state.update(active_window=window)
        return window

    async def _await_unless_stopped(self, awaitable: "Awaitable[bool]") -> bool:
        """Await ``awaitable`` but abandon it the moment the emergency stop fires."""
        job = asyncio.ensure_future(awaitable)
        try:
            while True:
                done, _ = await asyncio.wait({job}, timeout=0.05)
                if done:
                    return job.result()
                self.stop.check()  # raises EmergencyStopError -> job cancelled below
        finally:
            if not job.done():
                job.cancel()

    async def _sleep(self, seconds: float) -> None:
        """Sleep in small slices so an emergency stop interrupts the pause promptly."""
        deadline = time.monotonic() + seconds
        while (remaining := deadline - time.monotonic()) > 0:
            self.stop.check()
            await asyncio.sleep(min(0.05, remaining))
