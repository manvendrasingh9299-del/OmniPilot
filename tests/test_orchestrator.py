import asyncio
import json
import unittest

from core.errors import ActionError
from core.task_manager import Task, TaskStatus
from tests.helpers import SystemTestCase


def task(*steps, goal="test") -> Task:
    return Task.from_dict({"goal": goal, "steps": list(steps)})


class OrchestratorTests(SystemTestCase):
    async def test_successful_task(self):
        s = self.make_system()
        t = await s.orchestrator.run_task(task(
            {"type": "click", "x": 10, "y": 10}, {"type": "type_text", "text": "hi"},
            {"type": "hotkey", "keys": ["cmd", "s"]}))
        self.assertIs(t.status, TaskStatus.COMPLETED)
        self.assertEqual(t.completed_steps, 3)
        self.assertEqual([e["event"] for e in s.audit.read()],
                         ["task_started", "action_completed", "action_completed",
                          "action_completed", "task_finished"])
        self.assertIsNone(s.state.snapshot.current_task_id)
        self.assertIn("hotkey", s.state.snapshot.last_action)   # state tracks the latest action

    async def test_no_screenshots_on_success_by_default(self):
        s = self.make_system()
        await s.orchestrator.run_task(task({"type": "click", "x": 1, "y": 1}))
        self.assertEqual(self.backend.events_of("capture"), [])

    async def test_screenshot_always_mode(self):
        s = self.make_system(screenshot_after="always")
        await s.orchestrator.run_task(task({"type": "click", "x": 1, "y": 1}, {"type": "move", "x": 2, "y": 2}))
        self.assertEqual(len(self.backend.events_of("capture")), 2)

    async def test_failure_marks_step_and_task_and_captures_evidence(self):
        s = self.make_system()
        t = await s.orchestrator.run_task(task(
            {"type": "click", "x": 1, "y": 1}, {"type": "click", "x": 99999, "y": 1},
            {"type": "type_text", "text": "never typed"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertEqual([st.status for st in t.steps],
                         [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.PENDING])
        self.assertIn("outside every connected display", t.steps[1].error)
        self.assertEqual(self.backend.typed, [])
        failed = [e for e in s.audit.read() if e["event"] == "action_failed"][0]
        self.assertEqual(failed["step"], 1)
        self.assertTrue(failed["screenshot"].endswith("_error.png"))

    async def test_backend_failure_fails_task(self):
        s = self.make_system()
        self.backend.inject_failure("click", ActionError("click blocked"))
        t = await s.orchestrator.run_task(task({"type": "click", "x": 1, "y": 1}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("click blocked", t.error)

    async def test_screenshot_failure_does_not_mask_the_real_error(self):
        s = self.make_system()
        self.backend.inject_failure("capture")
        t = await s.orchestrator.run_task(task({"type": "click", "x": 99999, "y": 1}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("outside", t.error)

    async def test_approval_granted_flow(self):
        seen = []
        s = self.make_system(approval_handler=lambda req: seen.append(req) or True)
        statuses = []
        original = s.approvals.request

        async def spy(req):
            statuses.append(s.orchestrator.tasks.get(req.task_id).status)
            return await original(req)
        s.approvals.request = spy
        t = await s.orchestrator.run_task(task({"type": "hotkey", "keys": ["cmd", "q"]}))
        self.assertIs(t.status, TaskStatus.COMPLETED)
        self.assertEqual(statuses, [TaskStatus.WAITING_FOR_APPROVAL])
        self.assertEqual(seen[0].category, "destructive_hotkey")
        self.assertEqual(self.backend.events_of("hotkey"), [("hotkey", ("command", "q"))])
        self.assertIn("approval_granted", [e["event"] for e in s.audit.read()])

    async def test_approval_denied_blocks_the_action(self):
        s = self.make_system(approval_handler=lambda req: False)
        t = await s.orchestrator.run_task(task({"type": "type_text", "text": "sudo reboot"}, {"type": "move", "x": 1, "y": 1}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertEqual(self.backend.typed, [])
        self.assertEqual(self.backend.events_of("move_to"), [])
        self.assertIn("approval_denied", [e["event"] for e in s.audit.read()])

    async def test_no_approval_handler_means_denied(self):
        s = self.make_system()
        t = await s.orchestrator.run_task(task({"type": "move", "x": 1, "y": 1, "risk": "payment"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        # no input of any kind may have happened (an evidence screenshot is allowed)
        self.assertEqual([e for e in self.backend.events if e[0] != "capture"], [])

    async def test_app_allowlist_enforced(self):
        s = self.make_system(allowed_apps=["Safari"])
        self.backend.set_active_window("Terminal")
        t = await s.orchestrator.run_task(task({"type": "type_text", "text": "ls"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("not on the allowlist", t.error)
        self.assertEqual(self.backend.typed, [])
        self.backend.set_active_window("Safari")
        t2 = await s.orchestrator.run_task(task({"type": "type_text", "text": "ls"}))
        self.assertIs(t2.status, TaskStatus.COMPLETED)

    async def test_audit_log_never_contains_typed_secrets(self):
        s = self.make_system()
        await s.orchestrator.run_task(task(
            {"type": "type_text", "text": "hunter2-pass", "sensitive": True},
            {"type": "type_text", "text": "my password=swordfish ok"},
            {"type": "set_clipboard", "text": "sk-abcdefghijklmnopqrstuvwxyz"},
            {"type": "get_clipboard", "sensitive": True}))
        raw = s.settings.audit_log_path.read_text()
        for secret in ("hunter2-pass", "swordfish", "sk-abcdefghijklmnopqrstuvwxyz"):
            self.assertNotIn(secret, raw)
        self.assertTrue(all(json.loads(line) for line in raw.splitlines()))

    # -- emergency stop ------------------------------------------------
    async def test_stop_before_start_runs_nothing(self):
        s = self.make_system()
        s.stop.trigger("pre-stop")
        t = await s.orchestrator.run_task(task({"type": "click", "x": 1, "y": 1}))
        self.assertIs(t.status, TaskStatus.STOPPED)
        self.assertEqual(self.backend.events, [])

    async def test_stop_mid_task_halts_immediately(self):
        s = self.make_system(action_delay=0.2)
        t = task(*({"type": "click", "x": i + 1, "y": 1} for i in range(50)))
        runner = asyncio.create_task(s.orchestrator.run_task(t))
        await asyncio.sleep(0.5)
        s.stop.trigger("test stop")
        await asyncio.wait_for(runner, timeout=2)
        self.assertIs(t.status, TaskStatus.STOPPED)
        self.assertLess(t.completed_steps, 50)
        done = len(self.backend.events_of("click"))
        await asyncio.sleep(0.4)
        self.assertEqual(len(self.backend.events_of("click")), done)   # nothing after the stop

    async def test_stop_during_long_wait_step(self):
        s = self.make_system()
        t = task({"type": "wait", "seconds": 30}, {"type": "click", "x": 1, "y": 1})
        runner = asyncio.create_task(s.orchestrator.run_task(t))
        await asyncio.sleep(0.3)
        s.stop.trigger("wait stop")
        await asyncio.wait_for(runner, timeout=2)
        self.assertIs(t.status, TaskStatus.STOPPED)
        self.assertIs(t.steps[0].status, TaskStatus.STOPPED)
        self.assertEqual(self.backend.events_of("click"), [])

    async def test_stop_file_halts_task(self):
        s = self.make_system(action_delay=0.2)
        t = task(*({"type": "move", "x": i + 1, "y": 1} for i in range(40)))
        runner = asyncio.create_task(s.orchestrator.run_task(t))
        await asyncio.sleep(0.4)
        s.settings.stop_file.write_text("stop")
        await asyncio.wait_for(runner, timeout=2)
        self.assertIs(t.status, TaskStatus.STOPPED)

    async def test_stop_interrupts_a_pending_async_approval(self):
        async def slow_human(req):
            await asyncio.sleep(10)
            return True
        s = self.make_system(approval_handler=slow_human, approval_timeout=30)
        t = task({"type": "hotkey", "keys": ["cmd", "q"]}, {"type": "click", "x": 1, "y": 1})
        runner = asyncio.create_task(s.orchestrator.run_task(t))
        await asyncio.sleep(0.3)
        self.assertIs(t.status, TaskStatus.WAITING_FOR_APPROVAL)
        s.stop.trigger("stop during approval")
        await asyncio.wait_for(runner, timeout=2)
        self.assertIs(t.status, TaskStatus.STOPPED)
        self.assertEqual(self.backend.events_of("hotkey"), [])
        self.assertEqual(self.backend.events_of("click"), [])

    async def test_stop_interrupts_a_blocking_sync_approval_prompt(self):
        import threading
        release = threading.Event()
        self.addCleanup(release.set)
        s = self.make_system(approval_handler=lambda req: release.wait(10) or True, approval_timeout=30)
        t = task({"type": "hotkey", "keys": ["cmd", "q"]})
        runner = asyncio.create_task(s.orchestrator.run_task(t))
        await asyncio.sleep(0.3)
        s.stop.trigger("stop during blocking prompt")
        await asyncio.wait_for(runner, timeout=2)          # must not wait for the human
        self.assertIs(t.status, TaskStatus.STOPPED)
        release.set()                                      # a late "yes" must change nothing
        await asyncio.sleep(0.2)
        self.assertEqual(self.backend.events_of("hotkey"), [])

    async def test_approval_arriving_after_stop_is_ignored(self):
        async def human(req):
            await asyncio.sleep(0.3)
            return True
        s = self.make_system(approval_handler=human)
        t = task({"type": "hotkey", "keys": ["cmd", "q"]})
        runner = asyncio.create_task(s.orchestrator.run_task(t))
        await asyncio.sleep(0.1)
        s.stop.trigger("stop first")
        await asyncio.wait_for(runner, timeout=2)
        self.assertIs(t.status, TaskStatus.STOPPED)
        self.assertEqual(self.backend.events_of("hotkey"), [])


if __name__ == "__main__":
    unittest.main()
