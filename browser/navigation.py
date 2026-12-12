"""Navigation, tabs and waiting (run on the browser worker thread)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from core.errors import ActionError
from browser.browser_actions import JS_HAS_TEXT

if TYPE_CHECKING:
    from browser.browser_manager import Session

NET_ERRORS = {
    "ERR_NAME_NOT_RESOLVED": "the host name could not be found",
    "ERR_CONNECTION_REFUSED": "the connection was refused",
    "ERR_CONNECTION_TIMED_OUT": "the connection timed out",
    "ERR_TIMED_OUT": "the connection timed out",
    "ERR_BLOCKED_BY_CLIENT": "it was blocked by the operator's URL policy",
    "ERR_INTERNET_DISCONNECTED": "there is no internet connection",
    "ERR_CERT_AUTHORITY_INVALID": "its security certificate is not trusted",
    "ERR_CERT_COMMON_NAME_INVALID": "its security certificate does not match the site",
    "ERR_SSL_PROTOCOL_ERROR": "a secure connection could not be made",
}


def _navigation_error(exc: Exception, url: str) -> ActionError:
    text = str(exc)
    for code, meaning in NET_ERRORS.items():
        if code in text:
            return ActionError(f"Could not load {url[:80]}: {meaning}")
    if "Timeout" in type(exc).__name__ or "Timeout" in text.splitlines()[0]:
        return ActionError(f"Could not load {url[:80]}: it took too long")
    return ActionError(f"Could not load {url[:80]}: {text.splitlines()[0][:150]}")


def goto(session: "Session", url: str) -> dict[str, Any]:
    session.policy.check(url)                       # also enforced on every request by the interceptor
    page = session.page
    response = None
    for attempt in (1, 2):
        try:
            response = page.goto(url, wait_until="domcontentloaded")
            break
        except Exception as exc:  # noqa: BLE001
            # Right after a blocked or failed load, Chromium may still be switching to its error page,
            # which interrupts the next navigation; wait a moment and try once more.
            if attempt == 1 and "interrupted by another navigation" in str(exc):
                page.wait_for_timeout(400)
                continue
            if "ERR_BLOCKED_BY_CLIENT" in str(exc):
                page.wait_for_timeout(300)                  # let the error page settle for the next call
            raise _navigation_error(exc, url) from None
    status = response.status if response else None
    try:
        page.wait_for_load_state("load", timeout=3000)
    except Exception:  # noqa: BLE001 - slow sub-resources must not fail the navigation
        pass
    session.adopt_new_tabs()
    if status is not None and status >= 400:
        raise ActionError(f"The page returned HTTP {status} ({session.page.url[:80]})")
    return {"url": page.url, "title": page.title(), "status": status, "notes": session.drain_events()}


def back(session: "Session") -> dict[str, Any]:
    page = session.page
    try:
        response = page.go_back(wait_until="domcontentloaded")
    except Exception as exc:  # noqa: BLE001
        raise ActionError(f"Could not go back: {str(exc).splitlines()[0][:150]}") from None
    if response is None and page.url in {"about:blank", ""}:
        raise ActionError("There is no earlier page to go back to")
    return {"url": page.url, "title": page.title(), "notes": session.drain_events()}


def tabs(session: "Session", action: str, index: int | None = None, url: str | None = None) -> dict[str, Any]:
    if action == "list":
        return _tab_listing(session)
    if action == "new":
        if url:
            session.policy.check(url)
        page = session.context.new_page()
        session.adopt_new_tabs()
        if url:
            session.current = session.pages.index(page)
            goto(session, url)
        return _tab_listing(session)
    assert index is not None
    if not 1 <= index <= len(session.pages):
        raise ActionError(f"There is no tab {index}; {len(session.pages)} tab(s) are open")
    if action == "switch":
        session.current = index - 1
        session.page.bring_to_front()
        return _tab_listing(session)
    if len(session.pages) == 1:
        raise ActionError("That is the only tab; use browser_close to end the browser session")
    session.pages[index - 1].close()
    session.prune_closed()
    return _tab_listing(session)


def _tab_listing(session: "Session") -> dict[str, Any]:
    items = session.tab_summaries()
    text = "\n".join(f"{'*' if t['current'] else ' '} {t['index']}. {t['title'] or '(untitled)'} - {t['url']}" for t in items)
    return {"tabs": items, "count": len(items), "text": text, "notes": session.drain_events()}


def wait(session: "Session", text: str | None, selector: str | None, gone: bool, timeout: float) -> dict[str, Any]:
    """Wait for text or an element to appear (or disappear), in short slices so a stop is honoured."""
    deadline = time.monotonic() + timeout
    what = f"text {text!r}" if text else f"element {selector!r}"
    while True:
        if session.cancel.is_set():
            raise ActionError("The wait was cancelled")
        if session.stop:
            session.stop.check()
        page = session.page
        try:
            present = bool(page.evaluate(JS_HAS_TEXT, text)) if text else page.locator(selector).first.is_visible()
        except Exception as exc:  # noqa: BLE001
            raise ActionError(f"Could not check for {what}: {str(exc).splitlines()[0][:120]}") from None
        if present != gone:
            return {"waited": what, "gone": gone, "url": page.url, "notes": session.drain_events()}
        if time.monotonic() >= deadline:
            raise ActionError(f"Timed out after {timeout:g}s waiting for {what} to {'disappear' if gone else 'appear'}")
        page.wait_for_timeout(150)
