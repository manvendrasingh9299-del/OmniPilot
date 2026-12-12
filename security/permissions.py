"""Permission policy: which apps, directories, shortcuts and text patterns are restricted."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from browser.policy import UrlPolicy
from core.keys import normalize_combo

# Shortcuts that delete data, quit apps or kill sessions. Any shortcut that *contains*
# one of these key sets requires human approval.
DEFAULT_DESTRUCTIVE_HOTKEYS: tuple[tuple[str, ...], ...] = (
    ("command", "delete"), ("command", "backspace"),      # move to Trash
    ("command", "shift", "delete"),                       # empty Trash / clear browser data
    ("command", "q"),                                     # quit application (or log out w/ shift)
    ("command", "option", "escape"),                      # force quit
    ("ctrl", "alt", "delete"),
    ("alt", "f4"),                                        # close window (Windows)
    ("shift", "delete"),                                  # permanent delete (Windows)
    ("ctrl", "shift", "delete"),                          # clear browser data
)

# Opening these could run code, so open_path refuses them (use open_app for applications).
EXECUTABLE_SUFFIXES = frozenset({
    ".app", ".command", ".sh", ".bash", ".zsh", ".pkg", ".dmg", ".exe", ".bat", ".cmd", ".msi", ".scpt",
    ".scptd", ".workflow", ".action", ".jar", ".lnk", ".desktop", ".terminal", ".ps1", ".vbs", ".iso",
})

# Typed text matching these is a risky terminal command and requires approval.
DEFAULT_RESTRICTED_PATTERNS: tuple[str, ...] = (
    r"\brm\s+-[a-z]*[rf]",
    r"\bsudo\b",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r":\(\)\s*\{",
    r"\bchmod\s+-R\b",
    r"\bchown\s+-R\b",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bdiskutil\s+(erase|partition)",
    r"curl[^|\n]*\|\s*(ba|z)?sh",
    r"wget[^|\n]*\|\s*(ba|z)?sh",
    r">\s*/dev/sd",
    r"\bformat\s+[a-z]:",
    r"\bdel\s+/[sfq]",
)


@dataclass(frozen=True)
class PermissionPolicy:
    """Immutable security policy consulted by the action validator."""

    allowed_apps: tuple[str, ...] = ()
    allowed_directories: tuple[Path, ...] = ()
    destructive_hotkeys: frozenset[frozenset[str]] = field(default_factory=frozenset)
    restricted_text_patterns: tuple[re.Pattern[str], ...] = ()
    url_policy: UrlPolicy = field(default_factory=UrlPolicy)

    @classmethod
    def build(
        cls,
        allowed_apps: Iterable[str] = (),
        allowed_directories: Iterable[str | Path] = (),
        extra_destructive_hotkeys: Iterable[Iterable[str]] = (),
        extra_restricted_patterns: Iterable[str] = (),
        browser_allowed_domains: Iterable[str] = (),
        browser_allow_private_hosts: bool = False,
    ) -> "PermissionPolicy":
        """Combine the built-in defaults with user-configured extras."""
        combos = [*DEFAULT_DESTRUCTIVE_HOTKEYS, *(tuple(c) for c in extra_destructive_hotkeys)]
        return cls(
            allowed_apps=tuple(a.strip() for a in allowed_apps if a.strip()),
            allowed_directories=tuple(
                Path(d).expanduser().resolve(strict=False) for d in allowed_directories
            ),
            destructive_hotkeys=frozenset(frozenset(normalize_combo(c)) for c in combos),
            restricted_text_patterns=tuple(
                re.compile(p, re.IGNORECASE)
                for p in (*DEFAULT_RESTRICTED_PATTERNS, *extra_restricted_patterns)
            ),
            url_policy=UrlPolicy(tuple(browser_allowed_domains), browser_allow_private_hosts),
        )

    @classmethod
    def from_settings(cls, settings: "object") -> "PermissionPolicy":
        """Build a policy from :class:`config.settings.Settings`."""
        return cls.build(
            allowed_apps=settings.allowed_apps,  # type: ignore[attr-defined]
            allowed_directories=settings.allowed_directories,  # type: ignore[attr-defined]
            extra_destructive_hotkeys=settings.extra_destructive_hotkeys,  # type: ignore[attr-defined]
            extra_restricted_patterns=settings.extra_restricted_patterns,  # type: ignore[attr-defined]
            browser_allowed_domains=settings.browser_allowed_domains,  # type: ignore[attr-defined]
            browser_allow_private_hosts=settings.browser_allow_private_hosts,  # type: ignore[attr-defined]
        )

    def is_app_allowed(self, app_name: str) -> bool:
        """True if no allowlist is configured, or ``app_name`` is on it (case-insensitive)."""
        if not self.allowed_apps:
            return True
        return app_name.strip().lower() in {a.lower() for a in self.allowed_apps}

    def is_path_allowed(self, path: str | Path) -> bool:
        """True only if ``path`` resolves inside an allowed directory.

        Fail-closed: with no allowed directories configured, nothing is allowed. Paths
        are fully resolved first, so ``..`` segments and symlinks cannot escape.
        """
        resolved = Path(path).expanduser().resolve(strict=False)
        return any(resolved.is_relative_to(root) for root in self.allowed_directories)

    def is_browser_allowed(self) -> bool:
        """With an app allowlist, browser automation must be opted into by listing ``browser``."""
        return not self.allowed_apps or "browser" in {a.lower() for a in self.allowed_apps}

    @staticmethod
    def is_executable_path(path: str | Path) -> bool:
        """True for applications, installers and scripts that ``open_path`` must never open."""
        return Path(path).suffix.lower() in EXECUTABLE_SUFFIXES
