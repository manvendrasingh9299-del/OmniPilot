"""Run blocking calls (model requests, screen analysis) without blocking the stop button."""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Callable, TypeVar

from security.emergency_stop import EmergencyStop

T = TypeVar("T")


async def call_blocking(fn: Callable[..., T], *args: Any, stop: EmergencyStop | None = None) -> T:
    """Run ``fn(*args)`` in a daemon thread and await it, polling the emergency stop.

    If the stop fires, :class:`EmergencyStopError` is raised at once and the thread is abandoned
    (a daemon thread cannot keep the process alive, unlike the default executor).
    """
    loop = asyncio.get_running_loop()
    future: asyncio.Future[T] = loop.create_future()
    future.add_done_callback(lambda f: f.cancelled() or f.exception())   # never warn about unretrieved errors

    def runner() -> None:
        try:
            result = fn(*args)
        except BaseException as exc:  # noqa: BLE001
            setter: Callable[[Any], None] = future.set_exception
            value: Any = exc
        else:
            setter, value = future.set_result, result
        try:
            loop.call_soon_threadsafe(lambda: None if future.done() else setter(value))
        except RuntimeError:          # loop already closed
            pass

    threading.Thread(target=runner, name="blocking-call", daemon=True).start()
    while True:
        done, _ = await asyncio.wait({future}, timeout=0.05)
        if done:
            return future.result()
        if stop:
            stop.check()
