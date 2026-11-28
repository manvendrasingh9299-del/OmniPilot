"""Composition root: builds a fully wired operator from settings."""

from __future__ import annotations

from dataclasses import dataclass

from adapters import create_backend
from adapters.base import DesktopBackend
from config.settings import Settings
from core.audit_log import AuditLog
from core.orchestrator import Orchestrator
from core.state_manager import StateManager
from core.task_manager import TaskManager
from interaction.desktop_controller import DesktopController
from perception.screenshot import ScreenshotService
from security.action_validator import ActionValidator
from security.approval_manager import ApprovalHandler, ApprovalManager
from security.emergency_stop import EmergencyStop
from security.permissions import PermissionPolicy


@dataclass
class System:
    """Handles to every wired component (handy for tests and the CLI)."""

    settings: Settings
    backend: DesktopBackend
    stop: EmergencyStop
    audit: AuditLog
    state: StateManager
    tasks: TaskManager
    screenshots: ScreenshotService
    controller: DesktopController
    validator: ActionValidator
    approvals: ApprovalManager
    orchestrator: Orchestrator


def build_system(
    settings: Settings,
    backend: DesktopBackend | None = None,
    approval_handler: ApprovalHandler | None = None,
) -> System:
    """Wire everything together. Pass ``backend`` to inject a mock in tests."""
    backend = backend or create_backend(settings.backend, failsafe=settings.failsafe)
    stop = EmergencyStop(settings.stop_file)
    audit = AuditLog(settings.audit_log_path)
    state = StateManager()
    tasks = TaskManager()
    screenshots = ScreenshotService(backend, settings.screenshot_dir)
    controller = DesktopController(backend, settings, stop, screenshots)
    validator = ActionValidator(PermissionPolicy.from_settings(settings))
    approvals = ApprovalManager(approval_handler, settings.approval_timeout)
    orchestrator = Orchestrator(
        controller, validator, approvals, stop, audit, state, settings, tasks
    )
    return System(
        settings, backend, stop, audit, state, tasks, screenshots, controller, validator,
        approvals, orchestrator,
    )
