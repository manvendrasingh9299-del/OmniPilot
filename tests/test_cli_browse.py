import contextlib
import io
import tempfile
import unittest
from pathlib import Path

import main as cli
from tests.test_browser_engine import NEEDS_BROWSER
from tests.web_fixture import Site


class BrowseCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = Site().start()

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.cfg = self.tmp / "cfg.yaml"
        self.cfg.write_text(f"logs_dir: {self.tmp}\nbrowser_allow_private_hosts: true\nbrowser_headless: true\nbrowser_timeout: 8\n")

    def invoke(self, *argv, config=True):
        out, err = io.StringIO(), io.StringIO()
        args = (["--config", str(self.cfg)] if config else []) + ["--backend", "mock", *argv]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(args)
        return code, out.getvalue(), err.getvalue()

    @NEEDS_BROWSER
    def test_browse_shows_what_the_operator_sees_and_saves_a_screenshot(self):
        png = self.tmp / "page.png"
        code, out, _ = self.invoke("browse", self.site.url + "/post-form", "--screenshot", str(png))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("('POST form', HTTP 200)", out)
        self.assertIn("<page>", out)
        self.assertIn('[b2] button "Place order" (submits a form that changes data)', out)
        self.assertTrue(png.exists())

    @NEEDS_BROWSER
    def test_browse_reports_http_errors(self):
        code, _, err = self.invoke("browse", self.site.url + "/404")
        self.assertEqual(code, cli.EXIT_BAD_INPUT)
        self.assertIn("HTTP 404", err)

    def test_private_addresses_are_refused_without_starting_a_browser(self):
        for url in ("http://192.168.1.1/", "file:///etc/passwd", "http://169.254.169.254/"):
            code, _, err = self.invoke("browse", url, config=False)
            self.assertEqual(code, cli.EXIT_BAD_INPUT, url)
            self.assertIn("Error:", err)

    def test_doctor_reports_browser_and_file_permissions(self):
        _, out, _ = self.invoke("doctor")
        self.assertIn("web browser automation:", out)
        self.assertIn("file actions are off", out)
        self.cfg.write_text(self.cfg.read_text() + f"allowed_directories: ['{self.tmp}']\n")
        _, out, _ = self.invoke("doctor")
        self.assertIn("file actions enabled for 1 folder(s)", out)

    def test_shipped_phase4_examples_are_valid(self):
        from core.task_manager import Task
        for name in ("10_browser_read_example_com", "11_browser_click_link_and_back", "12_files_workspace", "13_switch_applications"):
            Task.from_file(Path(cli.__file__).parent / "examples" / f"{name}.json")


if __name__ == "__main__":
    unittest.main()
