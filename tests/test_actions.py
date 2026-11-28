import unittest

from core.actions import Action, ActionResult, ActionType, Risk
from core.errors import ActionValidationError
from core.keys import normalize_combo, normalize_key
from core.task_manager import Task


class ActionTests(unittest.TestCase):
    def test_valid_actions(self):
        a = Action.from_dict({"type": "click", "x": 10, "y": 20, "button": "right"})
        self.assertIs(a.type, ActionType.CLICK)
        self.assertEqual(a.params, {"x": 10, "y": 20, "button": "right"})
        self.assertEqual(Action.from_dict(a.to_dict()), a)

    def test_rejects_unknown_type_param_and_missing(self):
        for bad in [
            {"type": "explode"},
            {"type": "click", "x": 1},                       # missing y
            {"type": "click", "x": 1, "y": 2, "z": 3},       # unknown param
            {"type": "click", "x": "1", "y": 2},             # wrong type
            {"type": "click", "x": True, "y": 2},            # bool is not an int
            {"type": "click", "x": 1, "y": 2, "button": "x"},
            {"type": "wait", "seconds": -1},
            {"type": "wait", "seconds": 10_000},
            {"type": "wait", "seconds": float("nan")},
            {"type": "hotkey", "keys": []},
            {"type": "hotkey", "keys": "cmd+c"},
            {"type": "scroll", "amount": 1, "x": 5},          # x without y
            {"type": "type_text", "text": "a" * 10_001},
            {"type": "click", "x": 1, "y": 2, "risk": "bogus"},
            {"x": 1},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ActionValidationError):
                Action.from_dict(bad)

    def test_text_is_never_logged_in_clear_when_sensitive(self):
        a = Action.from_dict({"type": "type_text", "text": "hunter2", "sensitive": True})
        self.assertNotIn("hunter2", str(a.loggable()))
        self.assertNotIn("hunter2", a.summary())
        self.assertIn("7 chars", a.summary())

    def test_secrets_in_plain_text_are_scrubbed(self):
        a = Action.from_dict({"type": "type_text", "text": "token=abc123 and sk-abcdefghijklmnopqrstu"})
        logged = str(a.loggable())
        self.assertNotIn("abc123", logged)
        self.assertNotIn("sk-abcdefghijklmnopqrstu", logged)

    def test_risk_roundtrip(self):
        a = Action.from_dict({"type": "move", "x": 1, "y": 1, "risk": "payment"})
        self.assertIs(a.risk, Risk.PAYMENT)
        self.assertEqual(a.to_dict()["risk"], "payment")

    def test_result_redacts_clipboard_text(self):
        r = ActionResult(data={"text": "secret value"})
        self.assertNotIn("secret value", str(r.loggable(sensitive=True)))


class KeyTests(unittest.TestCase):
    def test_aliases(self):
        self.assertEqual(normalize_combo(["CMD", "Esc", "Return", "⌥"]),
                         ("command", "escape", "enter", "option"))
        self.assertEqual(normalize_key(" "), "space")
        self.assertEqual(normalize_key("A"), "a")
        self.assertEqual(normalize_key("F12"), "f12")

    def test_unknown_key(self):
        for bad in ["", "banana", "ctrl+c"]:
            with self.subTest(bad=bad), self.assertRaises(ActionValidationError):
                normalize_key(bad)


class TaskParsingTests(unittest.TestCase):
    def test_from_dict_reports_step_number(self):
        with self.assertRaisesRegex(ActionValidationError, "Step 2"):
            Task.from_dict({"goal": "x", "steps": [{"type": "wait", "seconds": 1}, {"type": "nope"}]})

    def test_requires_steps(self):
        with self.assertRaises(ActionValidationError):
            Task.from_dict({"goal": "x", "steps": []})


if __name__ == "__main__":
    unittest.main()
