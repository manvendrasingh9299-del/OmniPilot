"""Gatekeeper: every action passes through :meth:`ActionValidator.validate` before it runs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from adapters.base import WindowInfo
from browser.policy import SECRET_KINDS
from core.actions import FILE_ACTIONS, BROWSER_ACTIONS, Action, ActionType, Risk
from core.errors import PermissionDeniedError
from core.keys import normalize_combo
from security.permissions import PermissionPolicy

# Actions that send input to whichever app is frontmost.
INPUT_ACTIONS = frozenset({
    ActionType.MOVE, ActionType.CLICK, ActionType.DOUBLE_CLICK, ActionType.RIGHT_CLICK,
    ActionType.DRAG, ActionType.SCROLL, ActionType.TYPE_TEXT, ActionType.PRESS,
    ActionType.HOTKEY, ActionType.CLICK_TEXT,
})
COORDINATE_CLICKS = frozenset({ActionType.CLICK, ActionType.DOUBLE_CLICK, ActionType.RIGHT_CLICK})

# Words on the thing about to be clicked that make a click consequential. Spec: human
# approval before purchases, payments, sending messages and destructive operations.
SENSITIVE_LABELS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("purchase", re.compile(r"\b(buy|purchase|pay|payment|checkout|check out|place (your )?order|subscribe|donate)\b", re.I)),
    ("send_message", re.compile(r"\b(send|post|publish|tweet|submit|reply all)\b", re.I)),
    ("destructive", re.compile(r"\b(delete|remove|erase|discard|uninstall|wipe|format|empty trash|clear (all|history|data))\b", re.I)),
)


class Decision(str, Enum):
    ALLOW = "allow"
    NEEDS_APPROVAL = "needs_approval"
    DENY = "deny"


@dataclass(frozen=True)
class ValidationResult:
    """Verdict for one action."""

    decision: Decision
    reason: str = ""
    category: str = ""


ALLOW = ValidationResult(Decision.ALLOW)


def _deny(reason: str, category: str) -> ValidationResult:
    return ValidationResult(Decision.DENY, reason, category)


class ActionValidator:
    """Applies the permission policy to actions. Fails closed."""

    def __init__(self, policy: PermissionPolicy) -> None:
        self.policy = policy

    def validate(
        self, action: Action, active_window: WindowInfo | None = None, target_label: str | None = None,
        target_kind: str | None = None,
    ) -> ValidationResult:
        """Decide whether ``action`` may run, needs approval, or is denied outright.

        ``target_label`` / ``target_kind`` describe what a click or key press would actually hit
        (the label found on screen or in the page DOM, never claimed by a model). Consequential
        labels (Buy, Pay, Send, Submit, Delete...) require approval even if the task never said so.
        """
        policy, kind = self.policy, action.type

        # 1. App allowlist for input (hard deny). Unknown frontmost app == deny.
        if policy.allowed_apps and kind in INPUT_ACTIONS:
            if active_window is None:
                return _deny("An app allowlist is configured but the frontmost app cannot be determined", "app_allowlist")
            if not policy.is_app_allowed(active_window.app_name):
                return _deny(f"App {active_window.app_name!r} is not on the allowlist", "app_allowlist")

        # 2. Opening applications.
        if kind is ActionType.OPEN_APP and policy.allowed_apps and not policy.is_app_allowed(action.params["name"]):
            return _deny(f"App {action.params['name']!r} is not on the allowlist", "app_allowlist")

        # 3. Browser: allowlist opt-in, URL policy, secret fields.
        if kind in BROWSER_ACTIONS:
            if not policy.is_browser_allowed():
                return _deny("Browser automation is not on the allowlist (add 'browser' to allowed_apps)", "browser_allowlist")
            url = action.params.get("url") if kind in {ActionType.BROWSER_GOTO, ActionType.BROWSER_TABS} else None
            if url:
                try:
                    policy.url_policy.check(url)
                except PermissionDeniedError as exc:
                    return _deny(str(exc), "url_policy")
            if kind is ActionType.BROWSER_FILL and target_kind in SECRET_KINDS:
                return _deny("The operator never fills password or card fields; ask the user to type it themselves",
                             "secret_field")

        # 4. Files: only inside the allowed directories; never executables.
        if kind in FILE_ACTIONS:
            paths = [action.params[k] for k in ("path", "src", "dst") if k in action.params]
            if not policy.allowed_directories:
                return _deny("No allowed directories are configured, so file actions are disabled "
                             "(set OPERATOR_ALLOWED_DIRECTORIES)", "path_policy")
            for path in paths:
                if not policy.is_path_allowed(path):
                    return _deny(f"{path!r} is outside the allowed directories", "path_policy")
            if kind is ActionType.OPEN_PATH and policy.is_executable_path(action.params["path"]):
                return _deny("Applications, installers and scripts cannot be opened", "executable")

        # 5. Declared risk (set by the planner, the model or the task author).
        if action.risk is not Risk.NONE:
            return ValidationResult(
                Decision.NEEDS_APPROVAL, f"Action is marked as risky: {action.risk.value}", f"risk_{action.risk.value}")

        # 6. Consequential click targets, judged by what is actually there.
        label_text: str | None = None
        shown = ""
        if kind is ActionType.CLICK_TEXT:
            label_text = f"{action.params['text']} {target_label or ''}"
            shown = target_label or action.params["text"]
        elif kind in COORDINATE_CLICKS:
            label_text = shown = action.params.get("label") or None
        elif kind is ActionType.BROWSER_CLICK:
            label_text = f"{action.params.get('text', '')} {target_label or ''}".strip() or None
            shown = target_label or action.params.get("text", "")
        elif kind is ActionType.BROWSER_PRESS and target_label:
            label_text = shown = target_label
        if label_text:
            for category, pattern in SENSITIVE_LABELS:
                if pattern.search(label_text):
                    return ValidationResult(
                        Decision.NEEDS_APPROVAL,
                        f"Click target {shown!r} looks like a {category.replace('_', ' ')} action",
                        f"target_{category}")

        # 7. Destructive shortcuts.
        if kind is ActionType.HOTKEY:
            combo = frozenset(normalize_combo(action.params["keys"]))
            if any(bad <= combo for bad in policy.destructive_hotkeys):
                return ValidationResult(
                    Decision.NEEDS_APPROVAL,
                    "Shortcut can delete data or close applications: " + "+".join(action.params["keys"]),
                    "destructive_hotkey")

        # 8. Risky terminal commands typed as text.
        if kind is ActionType.TYPE_TEXT:
            if any(p.search(action.params["text"]) for p in policy.restricted_text_patterns):
                return ValidationResult(Decision.NEEDS_APPROVAL, "Typed text looks like a risky terminal command",
                                        "restricted_terminal")
        return ALLOW
