"""macOS adapter: frontmost-app detection and permission checks.

Retina note: PyAutoGUI works in logical points while screenshots are in physical
pixels (typically 2x on Apple Silicon Macs). The scale factor is measured once in
``PyAutoGUIBackend.displays()`` and applied by ``perception.screenshot.Screenshot``.

NOTE: needs verification on a real Mac (``python main.py doctor``).
"""

from __future__ import annotations

import subprocess
import time
from typing import Any, Sequence

from adapters.base import PermissionIssue, WindowInfo
from adapters.pyautogui_backend import PyAutoGUIBackend
from core.errors import BackendError
from core.errors import BackendError

# Quartz CGEventFlags masks and US-ANSI virtual key codes (the same layout assumption PyAutoGUI makes).
MODIFIER_FLAGS = {"command": 0x100000, "shift": 0x20000, "option": 0x80000, "alt": 0x80000, "ctrl": 0x40000}
MODIFIER_KEYCODES = {"command": 55, "shift": 56, "option": 58, "alt": 58, "ctrl": 59}
KEYCODES = {
    **dict(zip("asdfhgzxcv", (0, 1, 2, 3, 4, 5, 6, 7, 8, 9))),
    **dict(zip("bqwertyuiop", (11, 12, 13, 14, 15, 16, 17, 31, 34, 35)[:0] or ())),
}
KEYCODES.update({
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35,
    "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29,
    "=": 24, "-": 27, "]": 30, "[": 33, "'": 39, ";": 41, "\\": 42, ",": 43, "/": 44, ".": 47, "`": 50,
    "enter": 36, "tab": 48, "space": 49, "backspace": 51, "escape": 53, "delete": 117,
    "home": 115, "pageup": 116, "end": 119, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
})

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


def parse_app_list(output: str) -> list[str]:
    """Parse AppleScript's ``Finder, Safari, Notes`` list output."""
    return [name.strip() for name in output.strip().split(", ") if name.strip()]


class MacOSBackend(PyAutoGUIBackend):
    """PyAutoGUI backend plus macOS-specific awareness."""

    name = "macos"
    _quartz: Any = None   # tests inject a fake; None means "import Quartz on first use"

    def _load_quartz(self) -> Any:
        if self._quartz is None:
            try:
                import Quartz  # type: ignore[import-not-found]
            except ImportError as exc:
                raise BackendError("pyobjc-framework-Quartz is required for shortcuts on macOS") from exc
            self._quartz = Quartz
        return self._quartz

    def hotkey(self, keys: Sequence[str]) -> None:
        """Press a shortcut with the modifier flags set on the key events themselves.

        PyAutoGUI presses Command and the letter as separate events; some macOS/Python
        combinations then deliver a bare letter (Cmd+V typed a "v"). Setting the flags on
        every event, the way macOS expects, avoids that. Anything this table cannot express
        (several non-modifier keys, unknown keys) falls back to PyAutoGUI.
        """
        mods = [k for k in keys if k in MODIFIER_FLAGS]
        main = [k for k in keys if k not in MODIFIER_FLAGS]
        if len(main) != 1 or main[0] not in KEYCODES:
            super().hotkey(keys)
            return
        q = self._load_quartz()

        def post(code: int, down: bool, flags: int) -> None:
            event = q.CGEventCreateKeyboardEvent(None, code, down)
            q.CGEventSetFlags(event, flags)
            q.CGEventPost(q.kCGHIDEventTap, event)
            time.sleep(0.02)

        flags = 0
        for m in mods:
            flags |= MODIFIER_FLAGS[m]
            post(MODIFIER_KEYCODES[m], True, flags)
        code = KEYCODES[main[0]]
        post(code, True, flags)
        post(code, False, flags)
        for m in reversed(mods):
            flags &= ~MODIFIER_FLAGS[m]
            post(MODIFIER_KEYCODES[m], False, flags)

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

    def open_app(self, name: str) -> None:
        """``open -a`` launches the app or brings it to the front (arguments as a list, no shell)."""
        try:
            proc = subprocess.run(["open", "-a", name], capture_output=True, text=True, timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackendError(f"Could not open {name!r}: {exc}") from None
        if proc.returncode != 0:
            raise BackendError(f"Could not open {name!r}: {proc.stderr.strip()[:200] or 'application not found'}")

    def list_apps(self) -> list[str]:
        script = 'tell application "System Events" to get name of (processes where background only is false)'
        try:
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackendError(f"Could not list applications: {exc}") from None
        if proc.returncode != 0:
            raise BackendError(f"Could not list applications: {proc.stderr.strip()[:200]}")
        return parse_app_list(proc.stdout)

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
