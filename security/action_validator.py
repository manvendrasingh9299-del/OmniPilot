"""Gatekeeper: every action passes through :meth:`ActionValidator.validate` before it runs."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from adapters.base import WindowInfo
from core.actions import Action, ActionType, Risk
from core.keys import normalize_combo
from security.permissions import PermissionPolicy

# Actions that send input to whichever app is frontmost.
INPUT_ACTIONS = frozenset({
    ActionType.MOVE, ActionType.CLICK, ActionType.DOUBLE_CLICK, ActionType.RIGHT_CLICK,
    ActionType.DRAG, ActionType.SCROLL, ActionType.TYPE_TEXT, ActionType.PRESS,
    ActionType.HOTKEY,
})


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


class ActionValidator:
    """Applies the permission policy to actions. Fails closed."""

    def __init__(self, policy: PermissionPolicy) -> None:
        self.policy = policy

    def validate(self, action: Action, active_window: WindowInfo | None = None) -> ValidationResult:
        """Decide whether ``action`` may run, needs approval, or is denied outright."""
        # 1. App allowlist (hard deny). Unknown frontmost app == deny.
        if self.policy.allowed_apps and action.type in INPUT_ACTIONS:
            if active_window is None:
                return ValidationResult(
                    Decision.DENY,
                    "An app allowlist is configured but the frontmost app cannot be determined",
                    "app_allowlist",
                )
            if not self.policy.is_app_allowed(active_window.app_name):
                return ValidationResult(
                    Decision.DENY,
                    f"App {active_window.app_name!r} is not on the allowlist",
                    "app_allowlist",
                )

        # 2. Declared risk (set by the planner or task author).
        if action.risk is not Risk.NONE:
            return ValidationResult(
                Decision.NEEDS_APPROVAL,
                f"Action is marked as risky: {action.risk.value}",
                f"risk_{action.risk.value}",
            )

        # 3. Destructive shortcuts.
        if action.type is ActionType.HOTKEY:
            combo = frozenset(normalize_combo(action.params["keys"]))
            if any(bad <= combo for bad in self.policy.destructive_hotkeys):
                return ValidationResult(
                    Decision.NEEDS_APPROVAL,
                    "Shortcut can delete data or close applications: "
                    + "+".join(action.params["keys"]),
                    "destructive_hotkey",
                )

        # 4. Risky terminal commands typed as text.
        if action.type is ActionType.TYPE_TEXT:
            text = action.params["text"]
            if any(p.search(text) for p in self.policy.restricted_text_patterns):
                return ValidationResult(
                    Decision.NEEDS_APPROVAL,
                    "Typed text looks like a risky terminal command",
                    "restricted_terminal",
                )
        return ALLOW
