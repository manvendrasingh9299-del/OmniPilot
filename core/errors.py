"""Exception hierarchy for the Autonomous Computer Operator."""

from __future__ import annotations


class OperatorError(Exception):
    """Base class for all operator errors."""


class ConfigError(OperatorError):
    """Invalid or inconsistent configuration."""


class ActionValidationError(OperatorError):
    """An action is malformed (bad type, missing/unknown parameter, bad value)."""


class ActionError(OperatorError):
    """An action was well-formed but could not be carried out (e.g. off-screen target)."""


class BackendError(OperatorError):
    """The desktop backend failed or is unavailable."""


class PermissionDeniedError(OperatorError):
    """The security policy denied an action."""


class ApprovalDeniedError(OperatorError):
    """A human approval request was denied, timed out, or could not be delivered."""


class EmergencyStopError(OperatorError):
    """The emergency stop was triggered; execution must halt immediately."""


class LLMError(OperatorError):
    """The language model could not be reached or returned an unusable response."""


class DecisionError(OperatorError):
    """The model kept returning decisions or plans that failed validation."""
