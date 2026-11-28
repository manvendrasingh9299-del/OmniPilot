"""Pure-logic tests for the macOS adapter (the OS calls themselves need a real Mac)."""

import subprocess
import unittest
from unittest import mock

from adapters.macos import MacOSBackend, parse_front_window


class ParseTests(unittest.TestCase):
    def test_parse(self):
        w = parse_front_window("Google Chrome|||GitHub - EasyLearn\n")
        self.assertEqual((w.app_name, w.title), ("Google Chrome", "GitHub - EasyLearn"))

    def test_title_may_contain_commas_and_pipes(self):
        w = parse_front_window("Notes|||a, b | c\n")
        self.assertEqual(w.title, "a, b | c")

    def test_no_window_title(self):
        w = parse_front_window("Finder|||\n")
        self.assertEqual((w.app_name, w.title), ("Finder", ""))

    def test_empty(self):
        self.assertIsNone(parse_front_window(""))
        self.assertIsNone(parse_front_window("|||title"))


class ActiveWindowTests(unittest.TestCase):
    def backend(self):
        b = MacOSBackend.__new__(MacOSBackend)   # skip __init__: it imports pyautogui
        return b

    def run_with(self, **kw):
        with mock.patch("adapters.macos.subprocess.run", **kw) as run:
            return self.backend().active_window(), run

    def test_success(self):
        w, run = self.run_with(return_value=subprocess.CompletedProcess([], 0, "Safari|||Home\n", ""))
        self.assertEqual(w.app_name, "Safari")
        self.assertEqual(run.call_args.args[0][:2], ["osascript", "-e"])

    def test_failures_return_none(self):
        for kw in (dict(return_value=subprocess.CompletedProcess([], 1, "", "err")),
                   dict(side_effect=subprocess.TimeoutExpired("osascript", 5)),
                   dict(side_effect=FileNotFoundError())):
            with self.subTest(kw=kw):
                self.assertIsNone(self.run_with(**kw)[0])


if __name__ == "__main__":
    unittest.main()
