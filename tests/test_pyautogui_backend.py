"""Keyboard timing in the real backend, against a simulated macOS (virtual clock).

The simulation encodes the two failure mechanisms suspected after a real-Mac test where
Cmd+V typed a plain "v": (1) a modifier released in the same instant is ignored, and
(2) pasting is asynchronous, so restoring the clipboard too early pastes stale contents.
These tests do not prove macOS behaves this way; they pin the timing the code now guarantees.
"""

import sys
import types
import unittest
from unittest import mock

from core.errors import BackendError, EmergencyStopError

MODIFIER_NEEDS = 0.05      # simulated: a modifier must be down this long before the next key
APP_LATENCY = 0.8          # simulated: a slow (Electron-like) app reads the clipboard this late


class Env:
    """Virtual clock + fake pyautogui/pyperclip that models the suspected macOS behaviour."""

    def __init__(self, clipboard="PREVIOUS", app_latency=APP_LATENCY):
        self.now = 0.0
        self.history = [(0.0, clipboard)]            # (time, clipboard value)
        self.events = []
        self.down = {}
        self._reads = []                             # (time the app reads the clipboard) or None for a plain 'v'
        self.latency = app_latency
        self.fail_on_key = None
        self.ignore_clipboard_writes = False

        pg = types.ModuleType("pyautogui")
        pg.FAILSAFE, pg.PAUSE = True, 0.0
        pg.FailSafeException = type("FailSafeException", (Exception,), {})
        pg.write = lambda text, interval=0: self.events.append(("write", text))
        pg.press = lambda key: self.events.append(("press", key))
        pg.keyDown, pg.keyUp = self._key_down, self._key_up
        self.pg = pg
        pc = types.ModuleType("pyperclip")
        pc.copy = self._copy
        pc.paste = lambda: self.history[-1][1]
        self.pc = pc

    # --- fakes ---
    def _copy(self, text):
        self.events.append(("clipboard_set", text))
        if not self.ignore_clipboard_writes:
            self.history.append((self.now, text))

    @property
    def pasted(self):
        """What the simulated app received, resolved AFTER the whole sequence has played out:
        a real app reads the clipboard some time after the keystroke, so later clipboard
        changes (like our restore) are visible to it."""
        return ["v" if t is None else self._clipboard_at(t) for t in self._reads]

    def _clipboard_at(self, t):
        return [v for ts, v in self.history if ts <= t][-1]

    def _key_down(self, key):
        if key == self.fail_on_key:
            raise RuntimeError("keyDown failed")
        self.events.append(("down", key, self.now))
        if key == "v":
            held = self.down.get("command") if "command" in self.down else self.down.get("ctrl")
            modifier_ok = held is not None and (self.now - held) >= MODIFIER_NEEDS
            self._reads.append(self.now + self.latency if modifier_ok else None)
        self.down[key] = self.now

    def _key_up(self, key):
        self.events.append(("up", key, self.now))
        self.down.pop(key, None)

    def sleep(self, seconds):
        self.events.append(("sleep", round(seconds, 3)))
        self.now += seconds

    def backend(self, platform="darwin", **kwargs):
        from adapters.pyautogui_backend import PyAutoGUIBackend
        with mock.patch.dict(sys.modules, {"pyautogui": self.pg, "pyperclip": self.pc}):
            b = PyAutoGUIBackend(**kwargs)
        self._patches = [
            mock.patch.dict(sys.modules, {"pyautogui": self.pg, "pyperclip": self.pc}),
            mock.patch("adapters.pyautogui_backend.time.sleep", self.sleep),
            mock.patch("adapters.pyautogui_backend.sys.platform", platform),
        ]
        for p in self._patches:
            p.start()
        return b

    def stop(self):
        for p in self._patches:
            p.stop()


class KeyboardTimingTests(unittest.TestCase):
    def env(self, **kw):
        e = Env(**kw)
        self.addCleanup(lambda: e.stop() if hasattr(e, "_patches") else None)
        return e

    def test_hotkey_holds_keys_and_releases_in_reverse(self):
        e = self.env()
        e.backend().hotkey(["command", "shift", "t"])
        order = [ev[:2] for ev in e.events if ev[0] in {"down", "up"}]
        self.assertEqual(order, [("down", "command"), ("down", "shift"), ("down", "t"),
                                 ("up", "t"), ("up", "shift"), ("up", "command")])
        self.assertTrue(all(ev[1] == 0.1 for ev in e.events if ev[0] == "sleep"))

    def test_simulated_macos_ignores_instantly_released_modifiers(self):
        e = self.env()
        e.backend(key_delay=0.0).hotkey(["command", "v"])     # what the old code did (PAUSE = 0)
        self.assertEqual(e.pasted, ["v"])                     # the symptom seen on the Mac
        e2 = self.env()
        e2.backend().hotkey(["command", "v"])                 # default timing
        self.assertEqual(e2.pasted, ["PREVIOUS"])             # a real Cmd+V (pastes the clipboard)

    def test_keys_are_released_even_if_pressing_fails(self):
        e = self.env()
        e.fail_on_key = "v"
        with self.assertRaises(RuntimeError):
            e.backend().hotkey(["command", "v"])
        self.assertIn(("up", "command"), [ev[:2] for ev in e.events])   # never left stuck down

    def test_fail_safe_becomes_emergency_stop(self):
        e = self.env()
        b = e.backend()
        e.pg.keyDown = lambda k: (_ for _ in ()).throw(e.pg.FailSafeException())
        with self.assertRaises(EmergencyStopError):
            b.hotkey(["command", "v"])

    def test_ascii_uses_write_and_never_touches_the_clipboard(self):
        e = self.env()
        e.backend().type_text("Hello world")
        self.assertEqual(e.events, [("write", "Hello world")])

    def test_non_ascii_pastes_then_restores_clipboard_in_order(self):
        e = self.env()
        e.backend().type_text("Café ✓")
        sets = [ev[1] for ev in e.events if ev[0] == "clipboard_set"]
        self.assertEqual(sets, ["Café ✓", "PREVIOUS"])
        self.assertEqual(e.pasted, ["Café ✓"])
        self.assertEqual(e.history[-1][1], "PREVIOUS")        # user's clipboard is back

    def test_modifier_is_ctrl_off_macos(self):
        e = self.env()
        e.backend(platform="linux").type_text("é")
        self.assertIn(("down", "ctrl"), [ev[:2] for ev in e.events])
        self.assertNotIn(("down", "command"), [ev[:2] for ev in e.events])

    def test_slow_app_still_receives_the_new_text(self):
        e = self.env(app_latency=0.8)                         # slow app reads 0.8 s after Cmd+V
        e.backend().type_text("Café ✓")
        self.assertEqual(e.pasted, ["Café ✓"])

    def test_restoring_too_early_pastes_stale_clipboard(self):
        # Documents the old failure mode (0.15 s restore) against a slow app.
        e = self.env(app_latency=0.8)
        e.backend(paste_restore_delay=0.15).type_text("Café ✓")
        self.assertEqual(e.pasted, ["PREVIOUS"])

    def test_clipboard_restored_even_if_paste_fails(self):
        e = self.env()
        e.fail_on_key = "v"
        with self.assertRaises(RuntimeError):
            e.backend().type_text("é")
        self.assertEqual(e.history[-1][1], "PREVIOUS")

    def test_refuses_to_paste_when_clipboard_rejects_the_text(self):
        e = self.env()
        e.ignore_clipboard_writes = True
        with self.assertRaisesRegex(BackendError, "refusing to paste"):
            e.backend().type_text("é")
        self.assertEqual([ev for ev in e.events if ev[0] in {"down", "up"}], [])   # nothing pasted
        self.assertEqual(e.pasted, [])


if __name__ == "__main__":
    unittest.main()
