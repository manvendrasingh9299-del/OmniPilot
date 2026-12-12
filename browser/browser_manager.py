"""Owns the browser: one dedicated thread, one fresh private session, one policy gate.

* Playwright's synchronous API is bound to the thread that created it, but the task runner calls
  actions from changing worker threads, so *every* browser operation is sent to a single browser
  thread. That thread also honours the emergency stop while it waits.
* Each session is a brand-new private context: no cookies, logins or history carry over and nothing
  is written to disk, so there are no stored credentials to protect.
* Every request, including redirects and sub-resources, passes through the URL policy interceptor.
"""

from __future__ import annotations

import atexit
import logging
import queue
import threading
import time
from collections import deque
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, TypeVar
from urllib.parse import urljoin

from browser import browser_actions as acts
from browser import navigation as nav
from browser.policy import UrlPolicy
from core.errors import ActionError, BackendError, EmergencyStopError, OperatorError, PermissionDeniedError
from security.emergency_stop import EmergencyStop
from security.redaction import sanitize_untrusted

log = logging.getLogger(__name__)
T = TypeVar("T")
INSTALL_HINT = "Install the browser with: python -m playwright install chromium"


@dataclass
class Session:
    """The live Playwright objects. Only ever touched on the browser thread."""

    playwright: Any
    browser: Any
    context: Any
    policy: UrlPolicy
    download_dir: Path
    screenshot_dir: Path
    stop: EmergencyStop | None
    pages: list[Any] = field(default_factory=list)
    current: int = 0
    events: deque[str] = field(default_factory=lambda: deque(maxlen=50))
    _fresh: list[Any] = field(default_factory=list)
    cancel: threading.Event = field(default_factory=threading.Event)   # set when the caller abandons the operation

    @property
    def page(self) -> Any:
        self.prune_closed()
        if not self.pages:
            raise ActionError("The browser has no open tab; use browser_goto to open a page")
        self.current = min(self.current, len(self.pages) - 1)
        return self.pages[self.current]

    def note(self, text: str) -> None:
        self.events.append(sanitize_untrusted(text, 200))

    def drain_events(self) -> list[str]:
        out = list(self.events)
        self.events.clear()
        return out

    def prune_closed(self) -> None:
        self.pages = [p for p in self.pages if not p.is_closed()]
        self.current = min(self.current, max(0, len(self.pages) - 1))

    def adopt_new_tabs(self) -> bool:
        """Switch to a tab the page just opened (target=_blank, window.open); True if there was one."""
        fresh = [p for p in self._fresh if not p.is_closed() and p in self.pages]
        self._fresh.clear()
        if fresh:
            self.current = self.pages.index(fresh[-1])
            self.note("a new tab was opened and is now the current tab")
        return bool(fresh)

    def tab_summaries(self) -> list[dict[str, Any]]:
        self.prune_closed()
        out = []
        for i, page in enumerate(self.pages):
            try:
                title = sanitize_untrusted(page.title(), 80)
            except Exception:  # noqa: BLE001 - page may be mid-navigation
                title = ""
            out.append({"index": i + 1, "url": page.url, "title": title, "current": i == self.current})
        return out


class _Worker:
    """A single thread that runs queued callables, so Playwright is only used from one thread."""

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[Callable[[], Any], Future[Any]] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="browser-worker", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            fn, future = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn())
            except BaseException as exc:  # noqa: BLE001
                future.set_exception(exc)

    def submit(self, fn: Callable[[], T]) -> "Future[T]":
        future: Future[T] = Future()
        self._queue.put((fn, future))
        return future

    def shutdown(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=15)


class BrowserManager:
    """Thread-safe facade over a private Playwright browser session."""

    def __init__(
        self, policy: UrlPolicy, download_dir: Path, screenshot_dir: Path, headless: bool = False,
        channel: str = "", timeout: float = 15.0, stop: EmergencyStop | None = None,
    ) -> None:
        self.policy = policy
        self.download_dir = Path(download_dir)
        self.screenshot_dir = Path(screenshot_dir)
        self.headless = headless
        self.channel = channel
        self.timeout = timeout
        self.stop = stop
        self._worker: _Worker | None = None
        self._session: Session | None = None            # touched only on the browser thread
        self._replaced = False                          # a dead session was replaced; tell the caller once
        self._lock = threading.Lock()
        self.is_open = False
        atexit.register(self._close_quietly)

    # ------------------------------------------------------------------ plumbing
    def _run(self, fn: Callable[[Session], T], timeout: float | None = None, fresh_ok: bool = False) -> T:
        with self._lock:
            if self._worker is None:
                self._worker = _Worker()
            worker = self._worker
        cancel = threading.Event()
        future = worker.submit(lambda: self._execute(fn, cancel, fresh_ok))
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout) + 20
        while True:
            try:
                return future.result(timeout=0.05)
            except FutureTimeout:
                try:
                    if self.stop:
                        self.stop.check()                   # abandon the wait at once on emergency stop
                except EmergencyStopError:
                    cancel.set()                            # ...and tell the worker to stop what it is doing
                    raise
                if time.monotonic() > deadline:
                    cancel.set()
                    raise ActionError("The browser did not respond in time") from None
            except OperatorError:
                raise
            except Exception as exc:  # noqa: BLE001 - Playwright errors, closed browser, ...
                text = str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__
                if "closed" in text.lower() or "disconnected" in text.lower():
                    self.is_open = False
                    raise ActionError("The browser window was closed; open a page again with browser_goto") from None
                raise ActionError(f"Browser error: {text}") from None

    def _execute(self, fn: Callable[[Session], T], cancel: threading.Event, fresh_ok: bool) -> T:
        session = self._ensure_session()
        session.cancel = cancel
        if self._replaced and not fresh_ok:
            self._replaced = False
            raise ActionError("The browser window was closed, so its pages are gone. A fresh browser is ready; "
                              "open a page again with browser_goto")
        self._replaced = False
        return fn(session)

    @staticmethod
    def _dispose(session: Session) -> None:
        for closer in (session.context.close, session.browser.close, session.playwright.stop):
            try:
                closer()
            except Exception:  # noqa: BLE001 - already gone
                pass

    def _ensure_session(self) -> Session:
        if self._session is not None:
            try:
                if self._session.browser.is_connected():
                    return self._session
            except Exception:  # noqa: BLE001
                pass
            self._dispose(self._session)                    # a second Playwright cannot start until the first is stopped
            self._session = None
            self._replaced = True
        self._session = self._create_session()
        self.is_open = True
        return self._session

    def _create_session(self) -> Session:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise BackendError("Playwright is not installed. Run: pip install playwright. " + INSTALL_HINT) from None
        playwright = sync_playwright().start()
        try:
            browser = playwright.chromium.launch(headless=self.headless, channel=self.channel or None)
        except Exception as exc:  # noqa: BLE001
            playwright.stop()
            text = str(exc)
            if "Executable doesn't exist" in text or "playwright install" in text:
                raise BackendError("The Playwright browser is not installed. " + INSTALL_HINT) from None
            hint = "" if self.headless else " (on a machine without a display, set browser_headless: true)"
            raise BackendError(f"Could not start the browser: {text.splitlines()[0][:200]}{hint}") from None
        context = browser.new_context(accept_downloads=True, service_workers="block",
                                      viewport={"width": 1280, "height": 800}, locale="en-US")
        ms = int(self.timeout * 1000)
        context.set_default_timeout(ms)
        context.set_default_navigation_timeout(ms)
        session = Session(playwright, browser, context, self.policy, self.download_dir, self.screenshot_dir, self.stop)
        self._install_hooks(session)
        context.new_page()
        session._fresh.clear()
        session.current = 0
        return session

    def _install_hooks(self, session: Session) -> None:
        policy = session.policy

        def route(route_: Any, request: Any) -> None:
            """Check every request AND every redirect hop (Playwright only routes the first request of a
            redirect chain, so redirects are fetched with follow disabled, checked, and handed on)."""
            url = request.url
            scheme = url.split(":", 1)[0].lower()
            try:
                try:
                    top_level = request.is_navigation_request() and request.frame.parent_frame is None
                except Exception:  # noqa: BLE001 - a popup's first request has no frame yet: it is a new top-level page
                    top_level = request.is_navigation_request()
                check = policy.check if top_level else policy.check_private_only
                if scheme in {"http", "https"}:
                    check(url)
                    response = route_.fetch(max_redirects=0)
                    location = response.headers.get("location")
                    if 300 <= response.status < 400 and location:
                        check(urljoin(url, location))              # the next hop must pass too
                    route_.fulfill(response=response)
                    return
                if scheme in {"data", "blob", "about"}:
                    if top_level and scheme != "about":
                        raise PermissionDeniedError("top-level navigation to a data: or blob: URL is blocked")
                    route_.continue_()
                    return
                raise PermissionDeniedError(f"the {scheme}: scheme is blocked")
            except PermissionDeniedError as exc:
                session.note(f"blocked request to {url[:80]}: {exc}")
                route_.abort("blockedbyclient")
            except Exception as exc:  # noqa: BLE001 - network failures map to the matching browser error
                text = str(exc)
                code = ("connectionrefused" if "ECONNREFUSED" in text else
                        "namenotresolved" if "ENOTFOUND" in text or "getaddrinfo" in text else
                        "timedout" if "imeout" in text or "ETIMEDOUT" in text else "failed")
                session.note(f"request to {url[:60]} failed: {text.splitlines()[0][:100] if text else code}")
                try:
                    route_.abort(code)
                except Exception:  # noqa: BLE001 - request already handled
                    pass

        def on_page(page: Any) -> None:
            session.pages.append(page)
            session._fresh.append(page)
            page.on("dialog", lambda d: (session.note(f"a {d.type} dialog was dismissed: {d.message[:100]}"), d.dismiss()))
            page.on("pageerror", lambda e: session.note(f"page script error: {str(e)[:100]}"))

        session.context.route("**/*", route)
        session.context.on("page", on_page)

    # ------------------------------------------------------------------ operations
    def goto(self, url: str) -> dict[str, Any]:
        self.policy.check(url)                          # a denied URL must never even start a browser
        return self._run(lambda s: nav.goto(s, url), fresh_ok=True)

    def back(self) -> dict[str, Any]:
        return self._run(nav.back)

    def tabs(self, action: str, index: int | None = None, url: str | None = None) -> dict[str, Any]:
        if url:
            self.policy.check(url)
        return self._run(lambda s: nav.tabs(s, action, index, url), fresh_ok=(action == "new"))

    def wait(self, text: str | None = None, selector: str | None = None, gone: bool = False,
             timeout: float = 10.0) -> dict[str, Any]:
        return self._run(lambda s: nav.wait(s, text, selector, gone, timeout), timeout=timeout)

    def observe(self, max_elements: int = 80, text_chars: int = 3000) -> acts.PageObservation:
        return self._run(lambda s: acts.observe(s, max_elements, text_chars))

    def resolve(self, params: dict[str, Any], by: str) -> acts.ResolvedElement:
        return self._run(lambda s: acts.resolve(s, params, by))

    def enter_label(self) -> str:
        return self._run(lambda s: acts.enter_risk_label(acts.resolve_focused(s)))

    def click(self, resolved: acts.ResolvedElement, download: bool = False) -> dict[str, Any]:
        return self._run(lambda s: acts.click(s, resolved, download))

    def fill(self, resolved: acts.ResolvedElement, text: str) -> dict[str, Any]:
        return self._run(lambda s: acts.fill(s, resolved, text))

    def press(self, key: str) -> dict[str, Any]:
        return self._run(lambda s: acts.press(s, key))

    def read(self, selector: str | None = None, max_chars: int = 4000) -> dict[str, Any]:
        return self._run(lambda s: acts.read(s, selector, max_chars))

    def screenshot(self, label: str = "browser") -> dict[str, Any]:
        return self._run(lambda s: acts.screenshot(s, label))

    def contains_text(self, text: str) -> bool:
        return self._run(lambda s: acts.contains_text(s, text))

    # ------------------------------------------------------------------ shutdown
    def close(self) -> dict[str, Any]:
        """End the session and discard everything it held (cookies, logins, history)."""
        with self._lock:
            worker, self._worker = self._worker, None
        if worker is None:
            self.is_open = False
            return {"closed": False}

        def shut() -> None:
            session, self._session = self._session, None
            if session is not None:
                self._dispose(session)

        try:
            worker.submit(shut).result(timeout=20)
        except Exception as exc:  # noqa: BLE001
            log.warning("browser shutdown problem: %s", exc)
        worker.shutdown()
        self.is_open = False
        return {"closed": True}

    def _close_quietly(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass
