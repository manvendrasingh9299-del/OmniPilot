"""DOM-level browser operations (run on the browser worker thread).

DOM first: elements are found, described and acted on through the page's own structure, which is far
more reliable than guessing from pixels. Only *visible* elements are reported (hidden text is a classic
prompt-injection hiding place), the values of password and payment fields are never read, and the
operator never fills them.

Everything here assumes it runs on the single thread that owns the Playwright objects.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from browser.policy import SECRET_KINDS
from core.errors import ActionError, PermissionDeniedError
from perception.ocr_engine import TextLine, TextWord
from perception.text_matcher import find_phrase
from security.permissions import EXECUTABLE_SUFFIXES

if TYPE_CHECKING:
    from browser.browser_manager import Session

MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
TIE_MARGIN = 0.05

PLAYWRIGHT_KEYS = {
    "enter": "Enter", "tab": "Tab", "escape": "Escape", "backspace": "Backspace", "delete": "Delete",
    "space": "Space", "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
    "home": "Home", "end": "End", "pageup": "PageUp", "pagedown": "PageDown",
}

# ---------------------------------------------------------------------------- JavaScript
JS_LIB = r"""
const labelOf = (el) => {
  const clip = (t) => (t || '').replace(/\s+/g, ' ').trim().slice(0, 200);
  const aria = el.getAttribute('aria-label'); if (aria && aria.trim()) return clip(aria);
  const lb = el.getAttribute('aria-labelledby');
  if (lb) { const t = lb.split(/\s+/).map(i => { const n = document.getElementById(i); return n ? n.innerText : ''; }).join(' '); if (t.trim()) return clip(t); }
  if (el.labels && el.labels.length) { const t = Array.from(el.labels).map(l => l.innerText).join(' '); if (t.trim()) return clip(t); }
  const tag = el.tagName.toLowerCase();
  if (tag === 'input') {
    const t = (el.getAttribute('type') || 'text').toLowerCase();
    if (['button', 'submit', 'reset'].includes(t)) return clip(el.value || t);
    if (t === 'image') return clip(el.alt || el.title || 'image button');
    return clip(el.placeholder || el.title || el.name || '');
  }
  if (tag === 'select' || tag === 'textarea') return clip(el.placeholder || el.title || el.name || '');
  const txt = clip(el.innerText || el.textContent);
  if (txt) return txt;
  const img = el.querySelector && el.querySelector('img[alt]');
  return clip(el.title || el.getAttribute('alt') || (img && img.alt) || el.getAttribute('placeholder') || '');
};
const visible = (el) => {
  const r = el.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return false;
  const s = getComputedStyle(el);
  if (s.visibility === 'hidden' || s.display === 'none' || parseFloat(s.opacity) === 0) return false;
  if (el.closest('[aria-hidden="true"], [inert], [hidden]')) return false;
  return !clippedAway(el);
};
const clippedAway = (el) => {
  const r = el.getBoundingClientRect();
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    const st = getComputedStyle(p);
    const clips = ['hidden', 'clip'].includes(st.overflowX) || ['hidden', 'clip'].includes(st.overflowY);
    const scrolls = ['auto', 'scroll'].includes(st.overflowX) || ['auto', 'scroll'].includes(st.overflowY);
    if (!clips && !scrolls) continue;
    const pr = p.getBoundingClientRect();
    if (pr.width < 2 || pr.height < 2) return true;
    if (clips && (r.right <= pr.left || r.left >= pr.right || r.bottom <= pr.top || r.top >= pr.bottom)) return true;
  }
  return false;
};
const PAYMENT = /card.?num|cc.?num|cvv|cvc|iban|security.?code/;
const isPayment = (i) => { const ac = (i.getAttribute('autocomplete') || '').toLowerCase(); const nm = ((i.name || '') + ' ' + (i.id || '')).toLowerCase(); return ac.startsWith('cc-') || PAYMENT.test(nm); };
const kindOf = (el) => {
  const tag = el.tagName.toLowerCase();
  const role = (el.getAttribute('role') || '').toLowerCase();
  if (tag === 'input') {
    const t = (el.getAttribute('type') || 'text').toLowerCase();
    if (t === 'password') return 'password';
    if (isPayment(el)) return 'payment';
    if (t === 'checkbox') return 'checkbox';
    if (t === 'radio') return 'radio';
    if (['button', 'submit', 'reset', 'image'].includes(t)) return 'button';
    if (t === 'file') return 'file';
    if (t === 'range') return 'slider';
    return 'text_field';
  }
  if (tag === 'textarea') return 'text_field';
  if (tag === 'select') return 'select';
  if (tag === 'button' || ['button', 'menuitem', 'tab', 'switch'].includes(role)) return 'button';
  if (tag === 'a' || role === 'link') return 'link';
  if (role === 'checkbox') return 'checkbox';
  if (role === 'radio') return 'radio';
  if (role === 'combobox' || role === 'textbox' || el.isContentEditable) return 'text_field';
  return 'other';
};
const formInfo = (el) => {
  const form = el.form || el.closest('form');
  if (!form) return null;
  const method = (form.getAttribute('method') || 'get').toLowerCase();
  const sensitive = !!form.querySelector('input[type=password]') || Array.from(form.querySelectorAll('input')).some(isPayment);
  return {method, sensitive};
};
const submitsForm = (el) => {
  const tag = el.tagName.toLowerCase();
  const t = (el.getAttribute('type') || '').toLowerCase();
  if (!(el.form || el.closest('form'))) return false;
  if (tag === 'button') return t !== 'button' && t !== 'reset';
  if (tag === 'input') return t === 'submit' || t === 'image';
  return false;
};
const describe = (el, id) => {
  const r = el.getBoundingClientRect();
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute('type') || '').toLowerCase();
  const kind = kindOf(el);
  const secret = kind === 'password' || kind === 'payment';
  return {
    id, tag, type, kind, label: labelOf(el),
    disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
    checked: el.checked === true || el.getAttribute('aria-checked') === 'true',
    filled: !secret && typeof el.value === 'string' && el.value.length > 0 && !['button', 'submit', 'reset', 'checkbox', 'radio', 'image'].includes(type),
    href: tag === 'a' ? (el.href || '') : '',
    inView: r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth,
    box: [Math.round(r.left + scrollX), Math.round(r.top + scrollY), Math.round(r.width), Math.round(r.height)],
    form: formInfo(el), submits: submitsForm(el),
  };
};
const SELECTOR = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],[role=menuitem],[role=switch],[role=combobox],[role=textbox],[onclick],[contenteditable=""],[contenteditable="true"]';
"""

JS_COLLECT = "(args) => {" + JS_LIB + r"""
  document.querySelectorAll('[data-op-id]').forEach(e => e.removeAttribute('data-op-id'));
  const found = [];
  for (const el of document.querySelectorAll(SELECTOR)) {
    if (found.length >= 800) break;
    if (visible(el)) found.push(el);
  }
  const info = found.map(el => ({el, d: describe(el, '')}));
  info.sort((a, b) => Number(b.d.inView) - Number(a.d.inView));        // stable: in-view first, DOM order kept
  const keep = info.slice(0, args.max);
  keep.forEach((x, i) => { x.d.id = 'b' + (i + 1); x.el.setAttribute('data-op-id', x.d.id); });
  const text = (document.body ? document.body.innerText : '') || '';
  return {url: location.href, title: document.title, elements: keep.map(x => x.d), total: found.length,
          text: text.slice(0, args.textChars), textLength: text.length};
}"""

JS_DESCRIBE = "(el, id) => {" + JS_LIB + " return describe(el, id); }"
JS_DESCRIBE_ALL = "(els, args) => {" + JS_LIB + r"""
  return els.map((el, i) => visible(el) ? describe(el, '') : null);
}"""
JS_FOCUSED = "() => {" + JS_LIB + r"""
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement) return null;
  return describe(el, '');
}"""
JS_HAS_TEXT = "(t) => ((document.body && document.body.innerText) || '').toLowerCase().includes(t.toLowerCase())"


# ---------------------------------------------------------------------------- data types
@dataclass(frozen=True)
class PageElement:
    """One visible, interactive element of the page."""

    id: str
    tag: str
    kind: str
    label: str
    disabled: bool = False
    checked: bool = False
    filled: bool = False
    href: str = ""
    in_view: bool = True
    box: tuple[int, int, int, int] = (0, 0, 0, 0)
    form_method: str | None = None
    form_sensitive: bool = False
    submits: bool = False

    @classmethod
    def from_js(cls, d: dict[str, Any]) -> "PageElement":
        form = d.get("form") or {}
        return cls(
            id=str(d.get("id", "")), tag=str(d.get("tag", "")), kind=str(d.get("kind", "other")),
            label=str(d.get("label", "")), disabled=bool(d.get("disabled")), checked=bool(d.get("checked")),
            filled=bool(d.get("filled")), href=str(d.get("href", "")), in_view=bool(d.get("inView", True)),
            box=tuple(int(v) for v in d.get("box", (0, 0, 0, 0))),  # type: ignore[arg-type]
            form_method=form.get("method") if form else None, form_sensitive=bool(form.get("sensitive")),
            submits=bool(d.get("submits")),
        )

    @property
    def risky_form(self) -> bool:
        """True if activating this would submit a form that changes state (POST) or holds secrets."""
        return bool(self.form_method) and (self.form_method != "get" or self.form_sensitive)


@dataclass
class PageObservation:
    """What the model is shown about the current page."""

    url: str
    title: str
    elements: list[PageElement]
    total: int
    text: str
    tabs: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def signature(self) -> str:
        """Changes whenever the visible page meaningfully changes (used for stuck detection)."""
        return "|".join([self.url, self.title, self.text[:500]] + [f"{e.id}{e.label}{e.checked}{e.filled}" for e in self.elements])


@dataclass(frozen=True)
class ResolvedElement:
    """A click/fill target that has been uniquely identified on the current page."""

    element: PageElement

    @property
    def fingerprint(self) -> tuple[Any, ...]:
        e = self.element
        return (e.kind, e.label, e.box[0] // 12, e.box[1] // 12)

    @property
    def kind(self) -> str:
        return self.element.kind

    @property
    def risk_label(self) -> str:
        """The label the safety rules judge. Submitting a POST/secret form always reads as 'submit'."""
        e = self.element
        if e.kind in SECRET_KINDS:
            return f"secret field {e.label}".strip()
        if e.submits and e.risky_form:
            return f"submit {e.label}".strip()
        return e.label


# ---------------------------------------------------------------------------- observe / resolve
def _locator(session: "Session", op_id: str):
    return session.page.locator(f'[data-op-id="{op_id}"]')


def observe(session: "Session", max_elements: int = 80, text_chars: int = 3000) -> PageObservation:
    page = session.page
    data = page.evaluate(JS_COLLECT, {"max": max_elements, "textChars": text_chars})
    return PageObservation(
        url=data["url"], title=data["title"], elements=[PageElement.from_js(d) for d in data["elements"]],
        total=data["total"], text=data["text"], tabs=session.tab_summaries(), notes=session.drain_events(),
    )


def _collect_all(session: "Session") -> list[PageElement]:
    data = session.page.evaluate(JS_COLLECT, {"max": 800, "textChars": 0})
    return [PageElement.from_js(d) for d in data["elements"]]


def resolve(session: "Session", params: dict[str, Any], by: str) -> ResolvedElement:
    """Find exactly one element. ``by`` is the parameter naming it: ``id``, ``text``, ``label`` or ``selector``.

    Ambiguity is an error, never a guess (use ``nth``). With ``expect_label`` the element must still
    carry the label the model saw, so a re-rendered page cannot redirect a click to something else.
    """
    nth = params.get("nth")
    if by == "id":
        loc = _locator(session, params["id"])
        if loc.count() != 1:
            raise ActionError(f"Element {params['id']!r} is no longer on the page; look at the page again")
        element = PageElement.from_js(loc.evaluate(JS_DESCRIBE, params["id"]))
        expected = params.get("expect_label")
        if expected is not None and element.label != expected:
            raise ActionError(f"The page changed: element {params['id']!r} is now {element.label[:60]!r}, "
                              f"not {expected[:60]!r}; look at the page again")
        return ResolvedElement(element)

    if by in {"text", "label"}:
        query = params[by]
        elements = _collect_all(session)
        if by == "label":
            elements = [e for e in elements if e.kind in {"text_field", "select", "checkbox", "radio", "password", "payment"}]
        pool = [e for e in elements if e.label.split()]
        lines = [TextLine(tuple(TextWord(w, (0, 0, 1, 1), 100.0) for w in e.label.split())) for e in pool]
        matches = find_phrase(lines, query, exact=bool(params.get("exact")))
        if not matches:
            raise ActionError(f"No visible {'field' if by == 'label' else 'element'} matches {query!r} on the page")
        best = matches[0].score
        tied = [pool[m.line_index] for m in matches if m.score >= best - TIE_MARGIN]
        chosen = _choose(tied, nth, query)
        return ResolvedElement(chosen)

    selector = params["selector"]
    loc = session.page.locator(selector)
    try:
        described = loc.evaluate_all(JS_DESCRIBE_ALL, {})
    except Exception as exc:  # noqa: BLE001 - invalid selector syntax etc.
        raise ActionError(f"Invalid selector {selector!r}: {str(exc).splitlines()[0][:120]}") from None
    visible_idx = [i for i, d in enumerate(described) if d is not None]
    if not visible_idx:
        raise ActionError(f"No visible element matches the selector {selector!r}")
    if nth is None and len(visible_idx) > 1:
        raise ActionError(f"{len(visible_idx)} visible elements match {selector!r}; specify nth to choose one")
    if nth is not None and not 1 <= nth <= len(visible_idx):
        raise ActionError(f"nth={nth} is out of range: {len(visible_idx)} visible match(es)")
    index = visible_idx[(nth or 1) - 1]
    op_id = f"s{index + 1}"
    loc.nth(index).evaluate("(el, id) => el.setAttribute('data-op-id', id)", op_id)
    element = PageElement.from_js({**described[index], "id": op_id})
    return ResolvedElement(element)


def _choose(tied: list[PageElement], nth: int | None, query: str) -> PageElement:
    tied = sorted(tied, key=lambda e: (e.box[1] // 10, e.box[0]))
    if nth is not None:
        if not 1 <= nth <= len(tied):
            raise ActionError(f"nth={nth} is out of range: {len(tied)} match(es) for {query!r}")
        return tied[nth - 1]
    if len(tied) > 1:
        where = ", ".join(f"#{i} {e.kind} {e.label[:30]!r}" for i, e in enumerate(tied[:5], start=1))
        raise ActionError(f"{len(tied)} elements match {query!r} ({where}); specify nth to choose one")
    return tied[0]


def resolve_focused(session: "Session") -> PageElement | None:
    data = session.page.evaluate(JS_FOCUSED)
    return PageElement.from_js(data) if data else None


def enter_risk_label(element: PageElement | None) -> str:
    """What pressing Enter would do: submitting a risky form reads as 'submit', otherwise nothing."""
    if element is None or element.tag == "textarea" or element.kind in {"button", "link", "select"}:
        return ""
    if element.kind in SECRET_KINDS or (element.form_method and element.risky_form):
        return f"submit form {element.label}".strip()
    return ""


# ---------------------------------------------------------------------------- act
def _after_click(session: "Session") -> None:
    session.page.wait_for_timeout(250)                 # let popups, navigations and dialogs register
    opened = session.adopt_new_tabs()
    page = session.page
    if opened:                                         # a new tab starts at about:blank before it navigates
        for _ in range(30):
            if page.url not in {"", "about:blank"}:
                break
            page.wait_for_timeout(100)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=3000)
    except Exception:  # noqa: BLE001 - nothing was loading
        pass


def _click_error(exc: Exception, element: PageElement) -> ActionError:
    text = str(exc)
    if "intercepts pointer events" in text:
        return ActionError(f"Another element covers {element.label[:40]!r}; close the popup or scroll and look again")
    if "Timeout" in type(exc).__name__ or "Timeout" in text.splitlines()[0]:
        return ActionError(f"Timed out waiting to click {element.label[:40]!r} (hidden, disabled or moving?)")
    return ActionError(f"Could not click {element.label[:40]!r}: {text.splitlines()[0][:150]}")


def click(session: "Session", resolved: ResolvedElement, download: bool = False) -> dict[str, Any]:
    element = resolved.element
    if element.disabled:
        raise ActionError(f"{element.label[:40]!r} is disabled")
    loc = _locator(session, element.id)
    try:
        loc.scroll_into_view_if_needed()
        if download:
            with session.page.expect_download() as info:
                loc.click()
            result = _save_download(session, info.value)
        else:
            loc.click()
            result = {}
    except ActionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _click_error(exc, element) from None
    _after_click(session)
    return {"clicked": element.label, "url": session.page.url, "title": session.page.title(),
            "tabs": len(session.pages), **result, "notes": session.drain_events()}


def fill(session: "Session", resolved: ResolvedElement, text: str) -> dict[str, Any]:
    element = resolved.element
    if element.kind in SECRET_KINDS:
        raise PermissionDeniedError(
            "The operator never fills password or card fields; ask the user to type it themselves")
    loc = _locator(session, element.id)
    try:
        if element.kind == "select":
            loc.select_option(label=text)
        elif element.kind in {"text_field"}:
            loc.fill(text)
        else:
            raise ActionError(f"{element.kind} elements cannot be filled with text (use browser_click)")
    except ActionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ActionError(f"Could not fill {element.label[:40]!r}: {str(exc).splitlines()[0][:150]}") from None
    return {"filled": element.label, "length": len(text), "notes": session.drain_events()}


def press(session: "Session", key: str) -> dict[str, Any]:
    mapped = PLAYWRIGHT_KEYS.get(key.strip().lower()) or (key.strip() if len(key.strip()) == 1 else None)
    if mapped is None:
        raise ActionError(f"Unsupported key {key!r}; use one of {sorted(PLAYWRIGHT_KEYS)} or a single character")
    session.page.keyboard.press(mapped)
    _after_click(session)
    return {"pressed": mapped, "url": session.page.url, "notes": session.drain_events()}


def read(session: "Session", selector: str | None, max_chars: int = 4000) -> dict[str, Any]:
    page = session.page
    try:
        if selector:
            loc = page.locator(selector)
            if loc.count() == 0:
                raise ActionError(f"No element matches {selector!r}")
            text = loc.first.inner_text()
        else:
            text = page.inner_text("body")
    except ActionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ActionError(f"Could not read the page: {str(exc).splitlines()[0][:150]}") from None
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return {"text": text[:max_chars], "length": len(text), "truncated": len(text) > max_chars,
            "url": page.url, "title": page.title()}


def screenshot(session: "Session", label: str = "browser") -> dict[str, Any]:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", label).strip("_") or "browser"
    session.screenshot_dir.mkdir(parents=True, exist_ok=True)
    path = session.screenshot_dir / f"{int(time.time() * 1000)}_{safe}.png"
    session.page.screenshot(path=str(path))
    return {"path": str(path), "url": session.page.url}


def contains_text(session: "Session", text: str) -> bool:
    return bool(session.page.evaluate(JS_HAS_TEXT, text))


# ---------------------------------------------------------------------------- downloads
def _safe_filename(suggested: str) -> str:
    name = Path(suggested.replace("\\", "/")).name
    name = re.sub(r"[^\w.\- ()]+", "_", name).strip(" .") or "download"
    return name[:120]


def _unique_path(directory: Path, name: str) -> Path:
    path = directory / name
    stem, suffix, n = path.stem, path.suffix, 1
    while path.exists():
        path = directory / f"{stem} ({n}){suffix}"
        n += 1
    return path


def _save_download(session: "Session", download: Any) -> dict[str, Any]:
    name = _safe_filename(download.suggested_filename or "download")
    if Path(name).suffix.lower() in EXECUTABLE_SUFFIXES:
        download.cancel()
        raise ActionError(f"Blocked the download of {name!r}: applications, installers and scripts are never saved")
    session.download_dir.mkdir(parents=True, exist_ok=True)
    dest = _unique_path(session.download_dir, name)
    download.save_as(str(dest))
    size = dest.stat().st_size
    if size > MAX_DOWNLOAD_BYTES:
        dest.unlink()
        raise ActionError(f"Blocked the download of {name!r}: larger than {MAX_DOWNLOAD_BYTES // 1024 // 1024} MB")
    return {"downloaded": str(dest), "bytes": size}
