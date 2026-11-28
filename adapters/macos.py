"""macOS adapter: frontmost-app detection and permission checks.

Retina note: PyAutoGUI works in logical points while screenshots are in physical
pixels (typically 2x on Apple Silicon Macs). The scale factor is measured once in
``PyAutoGUIBackend.displays()`` and applied by ``perception.screenshot.Screenshot``.

NOTE: needs verification on a real Mac (``python main.py doctor``).
"""

from __future__ import annotations

import subprocess

from adapters.base import PermissionIssue, WindowInfo
from adapters.pyautogui_backend import PyAutoGUIBackend

_FRONT_WINDOW_SCRIPT = """
tell application "System Events"
    set p to first application process whose frontmost is true
    set n to name of p
    set t to ""
    try
        set t to name of front window of p
    end try
    return n & "|||" & t
end tell
"""


def parse_front_window(output: str) -> WindowInfo | None:
    """Parse ``"<app>|||<title>"`` output from the AppleScript above."""
    text = output.strip()
    if not text:
        return None
    app, _, title = text.partition("|||")
    app = app.strip()
    return WindowInfo(app_name=app, title=title.strip()) if app else None


class MacOSBackend(PyAutoGUIBackend):
    """PyAutoGUI backend plus macOS-specific awareness."""

    name = "macos"

    def active_window(self) -> WindowInfo | None:
        try:
            proc = subprocess.run(
                ["osascript", "-e", _FRONT_WINDOW_SCRIPT],
                capture_output=True, text=True, timeout=5, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        return parse_front_window(proc.stdout)

    def check_permissions(self) -> list[PermissionIssue]:
        issues: list[PermissionIssue] = []
        settings_hint = "System Settings > Privacy & Security > {}"
        try:
            from Quartz import CGPreflightScreenCaptureAccess  # type: ignore[import-not-found]
        except ImportError:
            issues.append(PermissionIssue(
                "pyobjc", "Cannot verify Screen Recording permission (pyobjc missing).",
                "pip install pyobjc-framework-Quartz pyobjc-framework-ApplicationServices",
            ))
        else:
            if not CGPreflightScreenCaptureAccess():
                issues.append(PermissionIssue(
                    "screen_recording",
                    "Screen Recording permission is not granted; screenshots will be blank.",
                    settings_hint.format("Screen & System Audio Recording")
                    + " -> enable your terminal/IDE, then restart it.",
                ))
        try:
            from ApplicationServices import AXIsProcessTrusted  # type: ignore[import-not-found]
        except ImportError:
            pass  # already reported via the pyobjc issue above
        else:
            if not AXIsProcessTrusted():
                issues.append(PermissionIssue(
                    "accessibility",
                    "Accessibility permission is not granted; clicks and typing will be ignored.",
                    settings_hint.format("Accessibility") + " -> enable your terminal/IDE.",
                ))
        return issues
