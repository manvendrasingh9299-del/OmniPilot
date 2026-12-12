"""Composition root: builds a fully wired operator from settings."""

from __future__ import annotations

from dataclasses import dataclass

from adapters import create_backend
from browser.browser_manager import BrowserManager
import logging

from adapters.accessibility import AccessibilityProvider, MacAccessibilityProvider
from adapters.base import DesktopBackend
from config.settings import Settings
from core.audit_log import AuditLog
from core.orchestrator import Orchestrator
from core.state_manager import StateManager
from core.task_manager import TaskManager
from interaction.desktop_controller import DesktopController
from interaction.file_ops import FileOps
from perception.ocr_engine import create_ocr_engine
from perception.screen_analyzer import ScreenAnalyzer
from perception.screenshot import ScreenshotService
from security.action_validator import ActionValidator
from security.approval_manager import ApprovalHandler, ApprovalManager
from security.emergency_stop import EmergencyStop
from security.permissions import PermissionPolicy


log = logging.getLogger(__name__)


def _accessibility_for(settings: Settings, backend: DesktopBackend) -> AccessibilityProvider | None:
    """Create the accessibility provider if enabled and possible; never fatal."""
    if not settings.use_accessibility or backend.name == "mock":
        return None
    try:
        return MacAccessibilityProvider()
    except Exception as exc:  # noqa: BLE001
        log.warning("Accessibility disabled: %s", exc)
        return None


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
    analyzer: ScreenAnalyzer
    browser: BrowserManager
    controller: DesktopController
    validator: ActionValidator
    approvals: ApprovalManager
    orchestrator: Orchestrator


def build_system(
    settings: Settings,
    backend: DesktopBackend | None = None,
    approval_handler: ApprovalHandler | None = None,
    accessibility: AccessibilityProvider | None = None,
) -> System:
    """Wire everything together. Pass ``backend`` to inject a mock in tests."""
    backend = backend or create_backend(
        settings.backend, settings.failsafe, settings.key_delay, settings.clipboard_restore_delay)
    stop = EmergencyStop(settings.stop_file)
    audit = AuditLog(settings.audit_log_path)
    state = StateManager()
    tasks = TaskManager()
    screenshots = ScreenshotService(backend, settings.screenshot_dir)
    analyzer = ScreenAnalyzer(
        screenshots,
        ocr_factory=lambda: create_ocr_engine(
            settings.ocr_engine, settings.ocr_language, settings.ocr_min_confidence),
        accessibility=accessibility or _accessibility_for(settings, backend),
        display_index=settings.display_index,
        match_threshold=settings.text_match_threshold,
        stop=stop,
    )
    policy = PermissionPolicy.from_settings(settings)
    browser = BrowserManager(
        policy.url_policy, settings.browser_download_dir, settings.screenshot_dir,
        headless=settings.browser_headless, channel=settings.browser_channel,
        timeout=settings.browser_timeout, stop=stop)
    controller = DesktopController(backend, settings, stop, screenshots, analyzer, browser, FileOps(policy, backend))
    validator = ActionValidator(policy)
    approvals = ApprovalManager(approval_handler, settings.approval_timeout)
    orchestrator = Orchestrator(
        controller, validator, approvals, stop, audit, state, settings, tasks
    )
    orchestrator.watch_corners = settings.failsafe and backend.name != "mock"
    return System(
        settings, backend, stop, audit, state, tasks, screenshots, analyzer, browser, controller, validator,
        approvals, orchestrator,
    )
