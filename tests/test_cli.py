import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import main as cli


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.cfg = self.tmp / "cfg.yaml"
        self.cfg.write_text(f"logs_dir: {self.tmp}\naction_delay: 0\nmove_duration: 0\ntype_interval: 0\n")

    def invoke(self, *argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin", io.StringIO(stdin)), \
                mock.patch.dict(os.environ, {}, clear=False):
            code = cli.main(["--config", str(self.cfg), "--backend", "mock", *argv])
        return code, out.getvalue(), err.getvalue()

    def task_file(self, steps, name="t.json"):
        path = self.tmp / name
        path.write_text(json.dumps({"goal": "cli test", "steps": steps}))
        return str(path)

    def test_run_success_and_exit_code(self):
        code, out, _ = self.invoke("run", self.task_file([{"type": "move", "x": 5, "y": 5}]))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("Task completed", out)
        self.assertTrue((self.tmp / "audit.jsonl").exists())

    def test_run_failure_exit_code(self):
        code, out, _ = self.invoke("run", self.task_file([{"type": "click", "x": 99999, "y": 1}]))
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("Task failed", out)

    def test_invalid_task_file(self):
        for steps in ([{"type": "explode"}], []):
            with self.subTest(steps=steps):
                code, _, err = self.invoke("run", self.task_file(steps))
                self.assertEqual(code, cli.EXIT_BAD_INPUT)
                self.assertIn("Error", err)
        code, _, err = self.invoke("run", str(self.tmp / "missing.json"))
        self.assertEqual(code, cli.EXIT_BAD_INPUT)

    def test_approval_prompt_deny_and_allow(self):
        path = self.task_file([{"type": "move", "x": 1, "y": 1, "risk": "purchase"}])
        self.assertEqual(self.invoke("run", path, stdin="n\n")[0], cli.EXIT_FAILED)
        self.assertEqual(self.invoke("run", path, stdin="")[0], cli.EXIT_FAILED)        # EOF = deny
        self.assertEqual(self.invoke("run", path, stdin="y\n")[0], cli.EXIT_OK)

    def test_stop_and_reset_stop_commands(self):
        path = self.task_file([{"type": "move", "x": 1, "y": 1}])
        self.assertEqual(self.invoke("stop")[0], cli.EXIT_OK)
        self.assertTrue((self.tmp / "STOP").exists())
        code, _, err = self.invoke("run", path)                     # refuses to start while stopped
        self.assertEqual(code, cli.EXIT_STOPPED)
        self.assertIn("reset-stop", err)
        self.assertEqual(self.invoke("reset-stop")[0], cli.EXIT_OK)
        self.assertEqual(self.invoke("run", path)[0], cli.EXIT_OK)

    def test_screenshot_command(self):
        out_png = self.tmp / "shot.png"
        code, out, _ = self.invoke("screenshot", "--out", str(out_png))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(out_png.exists())
        self.assertIn("2880x1800", out)

    def test_doctor_on_mock(self):
        code, out, _ = self.invoke("doctor")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("display 0: 1440x900 points, scale 2.0", out)

    def test_shipped_examples_are_valid(self):
        from core.task_manager import Task
        for f in sorted((Path(cli.__file__).parent / "examples").glob("*.json")):
            with self.subTest(example=f.name):
                self.assertGreater(len(Task.from_file(f).steps), 0)


if __name__ == "__main__":
    unittest.main()
