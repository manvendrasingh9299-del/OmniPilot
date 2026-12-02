import asyncio
import time
import unittest

from adapters.mock import MockBackend
from config.settings import Settings
from core.bootstrap import build_system
from core.task_manager import Task, TaskStatus
from security.emergency_stop import CornerWatcher, EmergencyStop
from tests.helpers import SystemTestCase

SIZE = (1470, 956)


class InCornerTests(unittest.TestCase):
    def test_all_four_corners(self):
        for pos in [(0, 0), (1469, 0), (0, 955), (1469, 955)]:
            self.assertTrue(CornerWatcher.in_corner(pos, SIZE), pos)

    def test_beyond_the_edge_and_float_positions_count(self):
        self.assertTrue(CornerWatcher.in_corner((-1, -3), SIZE))
        self.assertTrue(CornerWatcher.in_corner((0.4, 0.2), SIZE))
        self.assertTrue(CornerWatcher.in_corner((1500, 1000), SIZE))

    def test_edges_and_nearby_points_do_not(self):
        for pos in [(0, 400), (735, 0), (1469, 400), (735, 955), (5, 5), (16, 10), (200, 200), (1465, 950)]:
            self.assertFalse(CornerWatcher.in_corner(pos, SIZE), pos)


class WatcherThreadTests(unittest.TestCase):
    def test_triggers_stop_when_pointer_reaches_a_corner(self):
        stop, pos = EmergencyStop(), {"p": (300, 300)}
        w = CornerWatcher(stop, lambda: pos["p"], SIZE, interval=0.01).start()
        self.addCleanup(w.close)
        time.sleep(0.1)
        self.assertFalse(stop.is_set)
        pos["p"] = (0, 955)
        time.sleep(0.3)
        self.assertTrue(stop.is_set)
        self.assertIn("corner", stop.reason)

    def test_survives_position_read_errors(self):
        stop, calls = EmergencyStop(), {"n": 0}
        def flaky():
            calls["n"] += 1
            if calls["n"] < 5:
                raise OSError("transient")
            return (0, 0)
        w = CornerWatcher(stop, flaky, SIZE, interval=0.01).start()
        self.addCleanup(w.close)
        time.sleep(0.4)
        self.assertTrue(stop.is_set)

    def test_close_is_idempotent_and_stops_watching(self):
        stop, pos = EmergencyStop(), {"p": (300, 300)}
        w = CornerWatcher(stop, lambda: pos["p"], SIZE, interval=0.01).start()
        w.close()
        w.close()
        pos["p"] = (0, 0)
        time.sleep(0.15)
        self.assertFalse(stop.is_set)


class OrchestratorIntegrationTests(SystemTestCase):
    async def run_long_wait(self, system, then):
        t = Task.from_dict({"goal": "x", "steps": [
            {"type": "wait", "seconds": 60}, {"type": "click", "x": 50, "y": 50}]})
        runner = asyncio.create_task(system.orchestrator.run_task(t))
        await asyncio.sleep(0.4)
        started = time.monotonic()
        then()
        await asyncio.wait_for(runner, timeout=3)
        return t, time.monotonic() - started

    async def test_corner_stops_a_long_wait_immediately(self):
        s = self.make_system()
        s.orchestrator.watch_corners = True
        t, elapsed = await self.run_long_wait(s, lambda: self.backend.move_to(0, 0))
        self.assertIs(t.status, TaskStatus.STOPPED)
        self.assertIn("corner", t.error)
        self.assertLess(elapsed, 1.5)                          # not after the 60 s wait
        self.assertEqual(self.backend.events_of("click"), [])  # the next step never ran

    async def test_any_corner_works(self):
        for corner in [(1439, 0), (0, 899), (1439, 899)]:
            s = self.make_system()
            s.orchestrator.watch_corners = True
            t, _ = await self.run_long_wait(s, lambda c=corner: self.backend.move_to(*c))
            self.assertIs(t.status, TaskStatus.STOPPED, corner)

    async def test_no_watcher_means_no_corner_stop(self):
        s = self.make_system()
        self.assertFalse(s.orchestrator.watch_corners)         # mock backend: off by default
        t = Task.from_dict({"goal": "x", "steps": [{"type": "move", "x": 0, "y": 0}, {"type": "wait", "seconds": 0.3}]})
        await s.orchestrator.run_task(t)
        self.assertIs(t.status, TaskStatus.COMPLETED)

    async def test_watcher_thread_is_cleaned_up_after_each_task(self):
        import threading
        s = self.make_system()
        s.orchestrator.watch_corners = True
        await s.orchestrator.run_task(Task.from_dict({"goal": "x", "steps": [{"type": "move", "x": 5, "y": 5}]}))
        await asyncio.sleep(0.1)
        # (asyncio's own worker threads legitimately persist; only a leaked watcher is a bug)
        self.assertEqual([th.name for th in threading.enumerate() if th.name == "corner-watcher"], [])

    def test_bootstrap_enables_it_only_for_real_backends_with_failsafe(self):
        class Real(MockBackend):
            name = "pyautogui"
        import tempfile
        from pathlib import Path
        tmp = tempfile.mkdtemp()
        self.assertTrue(build_system(Settings(logs_dir=Path(tmp)), Real()).orchestrator.watch_corners)
        self.assertFalse(build_system(Settings(logs_dir=Path(tmp), failsafe=False), Real()).orchestrator.watch_corners)
        self.assertFalse(build_system(Settings(logs_dir=Path(tmp)), MockBackend()).orchestrator.watch_corners)


if __name__ == "__main__":
    unittest.main()
