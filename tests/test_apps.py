import subprocess
import unittest
from unittest import mock

from adapters.macos import MacOSBackend, parse_app_list
from core.actions import Action
from core.errors import ActionValidationError, BackendError
from core.task_manager import Task, TaskStatus
from tests.helpers import SystemTestCase


def run(system, *steps):
    return system.orchestrator.run_task(Task.from_dict({"goal": "apps", "steps": list(steps)}))


class OpenAppTests(SystemTestCase):
    def setUp(self):
        import interaction.desktop_controller as dc
        patcher = mock.patch.object(dc, "APP_SETTLE_SECONDS", 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_open_and_switch_between_applications(self):
        s = self.make_system()
        t = await run(s, {"type": "open_app", "name": "Safari"}, {"type": "open_app", "name": "TextEdit"})
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)
        self.assertEqual(self.backend.events_of("open_app"), [("open_app", "Safari"), ("open_app", "TextEdit")])
        self.assertEqual((t.steps[0].data["frontmost"], t.steps[1].data["frontmost"]), ("Safari", "TextEdit"))

    async def test_the_allowlist_decides_which_apps_may_be_opened(self):
        s = self.make_system(allowed_apps=["TextEdit"])
        t = await run(s, {"type": "open_app", "name": "Terminal"})
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("not on the allowlist", t.error)
        self.assertEqual(self.backend.events_of("open_app"), [])
        self.backend.set_active_window("TextEdit")
        t2 = await run(s, {"type": "open_app", "name": "textedit"})                 # case-insensitive
        self.assertIs(t2.status, TaskStatus.COMPLETED, t2.error)

    async def test_failures_are_reported(self):
        s = self.make_system()
        self.backend.inject_failure("open_app", BackendError("Could not open 'Nope': application not found"))
        t = await run(s, {"type": "open_app", "name": "Nope"})
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("application not found", t.error)

    def test_names_cannot_smuggle_paths_or_shell_syntax(self):
        for bad in ("", "../Applications/Evil", "/Applications/Evil.app", "A; rm -rf ~", "$(whoami)", "A`B`", "A|B", "A\nB", "x" * 100, "-a"):
            with self.subTest(name=bad), self.assertRaises(ActionValidationError):
                Action.from_dict({"type": "open_app", "name": bad})
        for good in ("Safari", "Google Chrome", "System Settings", "Visual Studio Code", "Microsoft Word", "Notes", "1Password 7", "Adobe Photoshop (Beta)", "Fonts & Colors"):          # & is a legal character in app names
            Action.from_dict({"type": "open_app", "name": good})


class MacOSBackendTests(unittest.TestCase):
    def backend(self):
        return MacOSBackend.__new__(MacOSBackend)           # skip __init__: it imports pyautogui

    def test_open_app_uses_an_argument_list_never_a_shell(self):
        with mock.patch("adapters.macos.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run_:
            self.backend().open_app("Google Chrome")
        args, kwargs = run_.call_args
        self.assertEqual(args[0], ["open", "-a", "Google Chrome"])
        self.assertNotIn("shell", kwargs)

    def test_open_app_failure_is_explained(self):
        done = subprocess.CompletedProcess([], 1, "", "Unable to find application named 'Nope'")
        with mock.patch("adapters.macos.subprocess.run", return_value=done):
            with self.assertRaisesRegex(BackendError, "Unable to find application named 'Nope'"):
                self.backend().open_app("Nope")
        for exc in (OSError("no open"), subprocess.TimeoutExpired("open", 20)):
            with mock.patch("adapters.macos.subprocess.run", side_effect=exc):
                with self.assertRaises(BackendError):
                    self.backend().open_app("X")

    def test_list_apps(self):
        done = subprocess.CompletedProcess([], 0, "Finder, Safari, Visual Studio Code\n", "")
        with mock.patch("adapters.macos.subprocess.run", return_value=done):
            self.assertEqual(self.backend().list_apps(), ["Finder", "Safari", "Visual Studio Code"])
        with mock.patch("adapters.macos.subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "denied")):
            with self.assertRaisesRegex(BackendError, "denied"):
                self.backend().list_apps()

    def test_parse_app_list(self):
        self.assertEqual(parse_app_list("A, B, C\n"), ["A", "B", "C"])
        self.assertEqual(parse_app_list(""), [])

    def test_open_path_never_uses_a_shell(self):
        from adapters.pyautogui_backend import PyAutoGUIBackend
        backend = PyAutoGUIBackend.__new__(PyAutoGUIBackend)
        with mock.patch("adapters.pyautogui_backend.sys.platform", "darwin"), \
                mock.patch("adapters.pyautogui_backend.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run_:
            backend.open_path("/tmp/my file; rm -rf ~.txt")
        self.assertEqual(run_.call_args.args[0], ["open", "/tmp/my file; rm -rf ~.txt"])

    def test_unsupported_platform_operations_say_so(self):
        from adapters.mock import MockBackend
        from adapters.base import DesktopBackend
        class Bare(MockBackend):
            open_app = DesktopBackend.open_app
            list_apps = DesktopBackend.list_apps
            open_path = DesktopBackend.open_path
        b = Bare()
        for call in (lambda: b.open_app("x"), b.list_apps, lambda: b.open_path("/x")):
            with self.assertRaisesRegex(BackendError, "not supported on this platform"):
                call()


if __name__ == "__main__":
    unittest.main()
