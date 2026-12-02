"""Shared test fixtures."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from adapters.mock import MockBackend
from config.settings import Settings
from core.bootstrap import System, build_system


class SystemTestCase(unittest.IsolatedAsyncioTestCase):
    """Builds a fully wired system on a MockBackend with a temp logs directory."""

    settings_overrides: dict = {}

    def make_system(self, approval_handler=None, backend=None, **overrides) -> System:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        kwargs = dict(logs_dir=Path(self._tmp.name), action_delay=0.0, move_duration=0.0,
                      type_interval=0.0, approval_timeout=2.0)
        kwargs.update(self.settings_overrides)
        kwargs.update(overrides)
        self.system = build_system(
            Settings(**kwargs), backend or MockBackend(), approval_handler=approval_handler
        )
        self.backend: MockBackend = self.system.backend  # type: ignore[assignment]
        return self.system


# ---------------------------------------------------------------- Phase 2 helpers
import shutil
import threading

from perception.ocr_engine import OCREngine, TextLine, TextWord

NEEDS_TESSERACT = unittest.skipUnless(shutil.which("tesseract"), "tesseract binary not installed")


def draw_login_screen(b: MockBackend, delete_x: int = 340, background=(236, 236, 236)) -> None:
    """A synthetic login form with fields, a checkbox and three coloured buttons."""
    b.fill_screen(background)
    b.draw_text("Welcome to the Operator", 60, 40, 28)
    b.draw_text("Username", 60, 120, 16)
    b.draw_text_field(60, 145, 320, 36, "alice")
    b.draw_text("Password", 60, 200, 16)
    b.draw_text_field(60, 225, 320, 36)
    b.draw_checkbox(60, 290, 18)
    b.draw_text("Remember me", 90, 290, 16)
    b.draw_button("Sign in", 60, 340, 120, 40)
    b.draw_button("Cancel", 200, 340, 120, 40, fill=(120, 120, 120))
    b.draw_button("Delete account", delete_x, 340, 160, 40, fill=(200, 40, 40))


def draw_dialog(b: MockBackend) -> None:
    """A dimmed screen with a centred modal dialog."""
    b.fill_screen((70, 70, 74))
    b.draw_panel(520, 300, 400, 240)
    b.draw_text("Unsaved changes", 548, 322, 20)
    b.draw_text("Do you want to keep your work?", 548, 370, 15)
    b.draw_button("Cancel", 548, 470, 150, 40, fill=(120, 120, 120))
    b.draw_button("Continue", 730, 470, 150, 40)


class FakeOCR(OCREngine):
    """Deterministic OCR returning canned lines; counts calls."""

    name = "fake"

    def __init__(self, lines: list[tuple[str, tuple[int, int, int, int]]] | None = None) -> None:
        self.canned = [TextLine(tuple(
            TextWord(w, (r[0] + i * 40, r[1], 36, r[3]), 95.0) for i, w in enumerate(text.split())))
            for text, r in (lines or [])]
        self.calls = 0

    def recognize(self, image):
        self.calls += 1
        return list(self.canned)

    def recognize_region(self, image, rect, padding=-4):
        return []


def after(seconds: float, fn) -> threading.Timer:
    """Run ``fn`` on a background timer (to change the mock screen mid-test)."""
    t = threading.Timer(seconds, fn)
    t.daemon = True
    t.start()
    return t


# ---------------------------------------------------------------- Phase 3 helpers
import json as _json

from intelligence.llm_client import ChatMessage, LLMClient, LLMResponse


class ScriptedLLM(LLMClient):
    """A deterministic stand-in model. Each reply is a string, a dict (JSON-encoded) or a
    callable ``(system, messages) -> str | dict``. The last reply repeats if the script runs out."""

    provider = "scripted"

    def __init__(self, replies, model="scripted-1"):
        super().__init__(model, "http://localhost:0")
        self.replies = list(replies)
        self.calls: list[tuple[str, list[ChatMessage]]] = []

    def complete(self, system, messages, json_mode=True):
        self.calls.append((system, list(messages)))
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if callable(reply):
            reply = reply(system, messages)
        text = reply if isinstance(reply, str) else _json.dumps(reply)
        return LLMResponse(text, self.model, 10, 5, 1.0)


PLAN = {"subtasks": [{"description": "Do the thing"}]}


def decide(thought="thinking", status="continue", action=None, **extra):
    d = {"thought": thought, "status": status, "action": action}
    d.update(extra)
    return d
