import asyncio
import unittest

from core.actions import Action
from core.errors import ActionValidationError
from core.task_manager import Task, TaskStatus
from security.action_validator import ActionValidator, Decision
from security.permissions import PermissionPolicy
from tests.helpers import NEEDS_TESSERACT, SystemTestCase, after, draw_login_screen


def task(*steps):
    return Task.from_dict({"goal": "phase2", "steps": list(steps)})


class ActionValidationTests(unittest.TestCase):
    def test_new_actions_validate(self):
        for spec in [{"type": "read_screen"}, {"type": "find_text", "text": "OK"},
                     {"type": "click_text", "text": "Sign in", "nth": 2, "button": "right", "region": [0, 0, 100, 100]},
                     {"type": "wait_for_text", "text": "Done", "timeout": 5, "gone": True},
                     {"type": "wait_until_stable", "timeout": 3, "stable_for": 0.5}]:
            self.assertEqual(Action.from_dict(Action.from_dict(spec).to_dict()), Action.from_dict(spec))

    def test_new_actions_reject_bad_params(self):
        for bad in [{"type": "click_text"}, {"type": "click_text", "text": "   "},
                    {"type": "click_text", "text": "x", "nth": 0}, {"type": "click_text", "text": "x", "nth": "1"},
                    {"type": "click_text", "text": "x", "region": [0, 0, 0, 10]},
                    {"type": "click_text", "text": "x", "region": [0, 0, 10]},
                    {"type": "click_text", "text": "x" * 501},
                    {"type": "wait_for_text", "text": "x", "timeout": 9999},
                    {"type": "wait_until_stable", "stable_for": 9999},
                    {"type": "read_screen", "x": 1}]:
            with self.subTest(bad=bad), self.assertRaises(ActionValidationError):
                Action.from_dict(bad)


class LabelSafetyTests(unittest.TestCase):
    def setUp(self):
        self.v = ActionValidator(PermissionPolicy.build())

    def decide(self, query, label=None):
        return self.v.validate(Action.from_dict({"type": "click_text", "text": query}), None, label)

    def test_consequential_labels_need_approval(self):
        for label, category in [("Buy now", "target_purchase"), ("Place order", "target_purchase"),
                                ("Pay $20", "target_purchase"), ("Send", "target_send_message"),
                                ("Submit", "target_send_message"), ("Delete account", "target_destructive"),
                                ("Empty Trash", "target_destructive")]:
            r = self.decide("whatever", label)
            self.assertIs(r.decision, Decision.NEEDS_APPROVAL, label)
            self.assertEqual(r.category, category)

    def test_the_query_text_alone_also_triggers(self):
        self.assertIs(self.decide("Delete", None).decision, Decision.NEEDS_APPROVAL)

    def test_ordinary_labels_pass(self):
        for label in ("Cancel", "Sign in", "Settings", "Open", "Save"):
            self.assertIs(self.decide(label, label).decision, Decision.ALLOW, label)

    def test_word_boundaries(self):
        self.assertIs(self.decide("Sending options", "Sending options").decision, Decision.ALLOW)  # not "send"
        self.assertIs(self.decide("Payment methods", "x").decision, Decision.NEEDS_APPROVAL)       # conservative

    def test_coordinate_clicks_are_judged_by_their_attached_label(self):
        for kind in ("click", "double_click", "right_click"):
            risky = Action.from_dict({"type": kind, "x": 5, "y": 5, "label": "Delete account"})
            self.assertIs(self.v.validate(risky).decision, Decision.NEEDS_APPROVAL, kind)
            self.assertEqual(self.v.validate(risky).category, "target_destructive")
            safe = Action.from_dict({"type": kind, "x": 5, "y": 5, "label": "Cancel"})
            self.assertIs(self.v.validate(safe).decision, Decision.ALLOW, kind)
        self.assertIs(self.v.validate(Action.from_dict({"type": "click", "x": 5, "y": 5})).decision, Decision.ALLOW)

    def test_label_is_scrubbed_in_logs(self):
        a = Action.from_dict({"type": "click", "x": 1, "y": 1, "label": "token=abc123 Save"})
        self.assertNotIn("abc123", str(a.loggable()))

    def test_allowlist_applies_to_click_text(self):
        from adapters.base import WindowInfo
        v = ActionValidator(PermissionPolicy.build(allowed_apps=["Safari"]))
        a = Action.from_dict({"type": "click_text", "text": "Cancel"})
        self.assertIs(v.validate(a, WindowInfo("Terminal"), "Cancel").decision, Decision.DENY)
        self.assertIs(v.validate(a, WindowInfo("Safari"), "Cancel").decision, Decision.ALLOW)


@NEEDS_TESSERACT
class ClickTextEndToEndTests(SystemTestCase):
    def setUp(self):
        self.sys = self.make_system(approval_handler=None)
        draw_login_screen(self.backend)

    async def test_click_text_clicks_the_button_center(self):
        t = await self.sys.orchestrator.run_task(task({"type": "click_text", "text": "Cancel"}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)
        self.assertEqual(self.backend.events_of("click"), [("click", 260, 360, "left", 1)])
        self.assertEqual(t.steps[0].result["data"]["target"]["label"], "Cancel")

    async def test_not_found_fails_task_without_clicking(self):
        t = await self.sys.orchestrator.run_task(task({"type": "click_text", "text": "Quit"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("not found", t.error)
        self.assertEqual(self.backend.events_of("click"), [])

    async def test_right_click_via_click_text(self):
        await self.sys.orchestrator.run_task(task({"type": "click_text", "text": "Sign in", "button": "right"}))
        self.assertEqual(self.backend.events_of("click"), [("click", 120, 360, "right", 1)])

    async def test_sensitive_target_without_handler_is_denied_and_not_clicked(self):
        t = await self.sys.orchestrator.run_task(task({"type": "click_text", "text": "Delete account"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertEqual(self.backend.events_of("click"), [])
        events = [e["event"] for e in self.sys.audit.read()]
        self.assertIn("approval_requested", events)
        self.assertIn("approval_denied", events)

    async def test_sensitive_target_approved_is_clicked(self):
        seen = []
        s = self.make_system(approval_handler=lambda req: seen.append(req) or True)
        draw_login_screen(self.backend)
        t = await s.orchestrator.run_task(task({"type": "click_text", "text": "Delete account"}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)
        self.assertEqual(seen[0].category, "target_destructive")
        self.assertEqual(self.backend.events_of("click"), [("click", 420, 360, "left", 1)])

    async def test_screen_changing_during_approval_blocks_the_click(self):
        async def human(req):
            draw_login_screen(self.backend, delete_x=700)      # the button moves while they decide
            return True
        s = self.make_system(approval_handler=human)
        draw_login_screen(self.backend)
        t = await s.orchestrator.run_task(task({"type": "click_text", "text": "Delete account"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("changed while waiting for approval", t.error)
        self.assertIn("Delete account", t.error)
        self.assertEqual(self.backend.events_of("click"), [])

    async def test_screen_unchanged_during_approval_still_clicks(self):
        s = self.make_system(approval_handler=lambda req: True)
        draw_login_screen(self.backend)
        t = await s.orchestrator.run_task(task({"type": "click_text", "text": "Delete account"}))
        self.assertIs(t.status, TaskStatus.COMPLETED)

    async def test_find_text_and_read_screen_have_no_side_effects(self):
        t = await self.sys.orchestrator.run_task(task(
            {"type": "find_text", "text": "Sign in"}, {"type": "find_text", "text": "Nope"}, {"type": "read_screen"}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)
        self.assertEqual(t.steps[0].result["data"]["count"], 1)
        self.assertEqual(t.steps[1].result["data"]["count"], 0)
        self.assertIn("Remember me", self.sys.controller.execute(Action.from_dict({"type": "read_screen"})).data["text"])
        self.assertEqual([e for e in self.backend.events if e[0] not in {"capture"}], [])

    async def test_audit_log_redacts_screen_text(self):
        self.backend.draw_text("password: hunter2secret", 600, 600, 20)
        await self.sys.orchestrator.run_task(task({"type": "read_screen"}))
        self.assertNotIn("hunter2secret", self.sys.settings.audit_log_path.read_text())

    async def test_wait_for_text_appears(self):
        after(0.6, lambda: self.backend.draw_text("Download complete", 600, 600, 24))
        t = await self.sys.orchestrator.run_task(task(
            {"type": "wait_for_text", "text": "Download complete", "timeout": 15}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)
        self.assertEqual(t.steps[0].result["data"]["count"], 1)

    async def test_wait_for_text_gone(self):
        self.backend.draw_text("Loading data", 600, 600, 24)
        after(0.6, lambda: self.backend.draw_panel(580, 590, 400, 60, fill=(236, 236, 236), outline=(236, 236, 236)))
        t = await self.sys.orchestrator.run_task(task(
            {"type": "wait_for_text", "text": "Loading data", "gone": True, "timeout": 15}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)

    async def test_wait_for_text_times_out(self):
        t = await self.sys.orchestrator.run_task(task({"type": "wait_for_text", "text": "Never", "timeout": 1}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("Timed out", t.error)

    async def test_wait_for_text_only_runs_ocr_when_screen_meaningfully_changes(self):
        # A blinking cursor / clock flips a pixel on every capture, which defeats the exact
        # pixel cache. Change detection must still avoid re-running OCR on every poll.
        # Deterministic by construction: the awaited text appears on the 6th capture, so the
        # wait always ends after exactly 6 polls however slow the machine is.
        calls, frame = [], {"n": 0}
        eng = self.sys.analyzer.ocr
        original = eng.recognize
        eng.recognize = lambda img: calls.append(1) or original(img)
        real_capture = self.backend.capture

        def noisy(index=None):
            frame["n"] += 1
            if frame["n"] == 6:
                self.backend.draw_text("Download complete", 600, 600, 24)   # a real change
            img = real_capture(index)
            img.putpixel((5, 5), (frame["n"] % 250, 0, 0))                   # per-poll noise
            return img
        self.backend.capture = noisy
        matches = await asyncio.wait_for(asyncio.to_thread(
            lambda: self.sys.analyzer.wait_for_text("Download complete", timeout=120, poll=0.05)), 150)
        self.assertEqual(len(matches), 1)
        self.assertEqual(frame["n"], 6)           # six polls...
        self.assertEqual(len(calls), 2)           # ...but OCR ran twice: first poll + the real change

    async def test_wait_until_stable(self):
        t = await self.sys.orchestrator.run_task(task({"type": "wait_until_stable", "stable_for": 0.3, "timeout": 5}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)

    async def test_emergency_stop_interrupts_wait_for_text(self):
        t = task({"type": "wait_for_text", "text": "Never", "timeout": 120}, {"type": "click", "x": 5, "y": 5})
        runner = asyncio.create_task(self.sys.orchestrator.run_task(t))
        await asyncio.sleep(1.5)
        self.sys.stop.trigger("stop")
        await asyncio.wait_for(runner, timeout=10)
        self.assertIs(t.status, TaskStatus.STOPPED)
        self.assertEqual(self.backend.events_of("click"), [])

    async def test_ocr_unavailable_gives_a_clear_failure(self):
        from core.errors import BackendError
        def boom():
            raise BackendError("Tesseract is not installed")
        s = self.make_system()
        s.analyzer._ocr_factory = boom
        t = await s.orchestrator.run_task(task({"type": "click", "x": 5, "y": 5}, {"type": "click_text", "text": "x"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("Tesseract is not installed", t.error)
        self.assertEqual(len(self.backend.events_of("click")), 1)       # Phase-1 actions unaffected


if __name__ == "__main__":
    unittest.main()
