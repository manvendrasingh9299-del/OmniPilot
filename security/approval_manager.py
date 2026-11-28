"""Human-in-the-loop approvals. Fails closed: no handler, timeout or error means *denied*."""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Union

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ApprovalRequest:
    """What a human is asked to approve. Contents are already redacted."""

    task_id: str
    step_index: int
    action: dict[str, Any]
    reason: str
    category: str = ""


ApprovalHandler = Callable[[ApprovalRequest], Union[bool, Awaitable[bool]]]


class ApprovalManager:
    """Routes approval requests to a sync or async handler (CLI now, WebSocket in Phase 6)."""

    def __init__(self, handler: ApprovalHandler | None = None, timeout: float = 300.0) -> None:
        self._handler = handler
        self._timeout = timeout

    def _call_in_daemon_thread(self, req: ApprovalRequest) -> "asyncio.Future[Any]":
        """Run a blocking handler (e.g. ``input()``) in a daemon thread.

        A daemon thread, unlike the default executor, cannot keep the process alive if
        the task is abandoned (emergency stop) while the human prompt is still open.
        """
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()

        def deliver(setter: Callable[[Any], None], value: Any) -> None:
            if not future.done():
                setter(value)

        def runner() -> None:
            try:
                value = self._handler(req)  # type: ignore[misc]
            except BaseException as exc:  # noqa: BLE001
                outcome: tuple = (future.set_exception, exc)
            else:
                outcome = (future.set_result, value)
            try:
                loop.call_soon_threadsafe(deliver, *outcome)
            except RuntimeError:  # event loop already closed
                pass

        threading.Thread(target=runner, name="approval-handler", daemon=True).start()
        return future

    async def request(self, req: ApprovalRequest) -> bool:
        """Return True only if a human explicitly approved within the timeout."""
        if self._handler is None:
            log.warning("Approval needed but no handler is configured; denying: %s", req.reason)
            return False
        try:
            if inspect.iscoroutinefunction(self._handler):
                result = await asyncio.wait_for(self._handler(req), self._timeout)
            else:
                result = await asyncio.wait_for(self._call_in_daemon_thread(req), self._timeout)
                if inspect.isawaitable(result):
                    result = await asyncio.wait_for(result, self._timeout)
        except asyncio.TimeoutError:
            log.warning("Approval timed out after %.0fs; denying", self._timeout)
            return False
        except Exception:  # noqa: BLE001 - a broken handler must never approve
            log.exception("Approval handler failed; denying")
            return False
        return result is True


def cli_approval_handler(req: ApprovalRequest) -> bool:
    """Ask on the terminal. EOF (no stdin) counts as a denial."""
    print("\n=== APPROVAL REQUIRED ===")
    print(f"Task {req.task_id}, step {req.step_index + 1}: {req.reason}")
    print(f"Action: {req.action}")
    try:
        answer = input("Approve this action? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in {"y", "yes"}
