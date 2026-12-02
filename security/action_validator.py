"""Gatekeeper: every action passes through :meth:`ActionValidator.validate` before it runs."""

from __future__ import annotations

import re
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
    ActionType.HOTKEY, ActionType.CLICK_TEXT,
})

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


class ActionValidator:
    """Applies the permission policy to actions. Fails closed."""

    def __init__(self, policy: PermissionPolicy) -> None:
        self.policy = policy

    def validate(
        self, action: Action, active_window: WindowInfo | None = None, target_label: str | None = None,
    ) -> ValidationResult:
        """Decide whether ``action`` may run, needs approval, or is denied outright.

        ``target_label`` is the visible text of the element a ``click_text`` resolved to;
        consequential labels (Buy, Pay, Send, Delete...) require approval even if the
        task never said so.
        """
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

        # 2b. Consequential click targets, judged by what is actually on the element. For
        # coordinate clicks the label is attached by the agent from the observed screen (never
        # taken from the model), so an unlabeled-looking click cannot slip past this check.
        label_text: str | None = None
        shown = ""
        if action.type is ActionType.CLICK_TEXT:
            label_text = f"{action.params['text']} {target_label or ''}"
            shown = target_label or action.params["text"]
        elif action.type in {ActionType.CLICK, ActionType.DOUBLE_CLICK, ActionType.RIGHT_CLICK}:
            label_text = shown = action.params.get("label") or None
        if label_text:
            for category, pattern in SENSITIVE_LABELS:
                if pattern.search(label_text):
                    return ValidationResult(
                        Decision.NEEDS_APPROVAL,
                        f"Click target {shown!r} looks like a {category.replace('_', ' ')} action",
                        f"target_{category}",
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
