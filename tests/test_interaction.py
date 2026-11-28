import unittest

from core.actions import Action
from core.errors import ActionError, ActionValidationError, EmergencyStopError
from interaction.desktop_controller import DesktopController
from security.emergency_stop import EmergencyStop
from tests.helpers import SystemTestCase
import time


class ControllerTests(SystemTestCase):
    def setUp(self):
        self.sys = self.make_system()
        self.c: DesktopController = self.sys.controller

    def run_action(self, **spec):
        return self.c.execute(Action.from_dict(spec))

    def test_mouse_operations(self):
        self.run_action(type="click", x=100, y=200)
        self.run_action(type="double_click", x=100, y=200)
        self.run_action(type="right_click", x=5, y=6)
        self.run_action(type="drag", x=10, y=10, to_x=300, to_y=300)
        self.run_action(type="scroll", amount=-5, x=50, y=60)
        self.assertEqual(self.backend.events_of("click"),
                         [("click", 100, 200, "left", 1), ("click", 100, 200, "left", 2),
                          ("click", 5, 6, "right", 1)])
        self.assertEqual(self.backend.events_of("drag"), [("drag", 10, 10, 300, 300, "left")])
        self.assertEqual(self.backend.events_of("scroll"), [("scroll", -5, 50, 60)])
        self.assertEqual(self.backend.mouse_position(), (300, 300))

    def test_off_screen_targets_are_rejected_before_any_input(self):
        for spec in [dict(type="click", x=-1, y=0), dict(type="click", x=1440, y=10),
                     dict(type="move", x=10, y=900), dict(type="drag", x=1, y=1, to_x=9999, to_y=1)]:
            with self.subTest(spec=spec), self.assertRaises(ActionError):
                self.run_action(**spec)
        self.assertEqual(self.backend.events, [])

    def test_keyboard(self):
        self.run_action(type="type_text", text="héllo")
        self.run_action(type="press", key="Return")
        self.run_action(type="hotkey", keys=["CMD", "shift", "t"])
        self.assertEqual(self.backend.typed, ["héllo"])
        self.assertEqual(self.backend.events_of("press"), [("press", "enter")])
        self.assertEqual(self.backend.events_of("hotkey"), [("hotkey", ("command", "shift", "t"))])

    def test_unknown_key_rejected_at_execution(self):
        with self.assertRaises(ActionValidationError):
            self.run_action(type="press", key="banana")

    def test_clipboard_roundtrip(self):
        self.run_action(type="set_clipboard", text="copied")
        self.assertEqual(self.run_action(type="get_clipboard").data, {"text": "copied"})

    def test_screenshot_action_saves_png(self):
        data = self.run_action(type="screenshot", label="t").data
        self.assertEqual((data["width"], data["height"], data["scale"]), (2880, 1800, 2.0))
        self.assertTrue(data["path"].endswith("_t.png"))

    def test_wait_is_interruptible_by_emergency_stop(self):
        stop = EmergencyStop()
        c = DesktopController(self.backend, self.sys.settings, stop)
        import threading
        threading.Timer(0.15, stop.trigger, args=["test"]).start()
        started = time.monotonic()
        with self.assertRaises(EmergencyStopError):
            c.execute(Action.from_dict({"type": "wait", "seconds": 30}))
        self.assertLess(time.monotonic() - started, 2)

    def test_backend_failure_propagates(self):
        self.backend.inject_failure("click")
        with self.assertRaises(Exception):
            self.run_action(type="click", x=1, y=1)


if __name__ == "__main__":
    unittest.main()
