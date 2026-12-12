"""The browser through the orchestrator: validation, approvals, audit and stop, with a real Chromium."""

import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from core.task_manager import Task, TaskStatus
from tests.helpers import SystemTestCase
from tests.test_browser_engine import NEEDS_BROWSER
from tests.web_fixture import Site


def task(*steps):
    return Task.from_dict({"goal": "browser test", "steps": list(steps)})


@NEEDS_BROWSER
class BrowserSafetyCase(SystemTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = Site().start()

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()

    def setUp(self):
        self.site.posts.clear()                      # the site is shared: every test starts with a clean record
        self.site.hits.clear()

    def build(self, approval=None, **settings):
        base = dict(browser_headless=True, browser_allow_private_hosts=True, browser_timeout=8.0)
        base.update(settings)
        system = self.make_system(approval_handler=approval, **base)
        self.addCleanup(system.browser.close)
        return system

    def goto(self, path="/"):
        return {"type": "browser_goto", "url": self.site.url + path}

    def audit(self, system):
        return system.settings.audit_log_path.read_text()


class FlowTests(BrowserSafetyCase):
    async def test_ordinary_browsing_needs_no_approval(self):
        asked = []
        s = self.build(approval=lambda r: asked.append(r) or False)
        t = await s.orchestrator.run_task(task(self.goto(), {"type": "browser_click", "text": "Next page"},
                                              {"type": "browser_read"}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)
        self.assertEqual(asked, [])
        self.assertIn("Second", t.steps[2].data["text"])

    async def test_get_forms_are_not_treated_as_risky(self):
        asked = []
        s = self.build(approval=lambda r: asked.append(r) or False)
        t = await s.orchestrator.run_task(task(
            self.goto("/get-form"), {"type": "browser_fill", "label": "Search", "text": "cats"},
            {"type": "browser_press", "key": "Enter"}, {"type": "browser_read"}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)
        self.assertEqual(asked, [])
        self.assertIn("Results: cats", t.steps[3].data["text"])

    async def test_tabs_download_and_close(self):
        s = self.build()
        t = await s.orchestrator.run_task(task(
            self.goto("/download"), {"type": "browser_click", "text": "Download report", "download": True},
            {"type": "browser_tabs", "action": "list"}, {"type": "browser_close"}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)
        saved = Path(t.steps[1].data["downloaded"])
        self.assertEqual((saved.parent, saved.read_text()), (s.settings.browser_download_dir, "the report contents"))
        self.assertFalse(s.browser.is_open)

    async def test_failures_are_reported_clearly(self):
        s = self.build()
        for steps, needle in [([self.goto("/404")], "HTTP 404"),
                              ([self.goto(), {"type": "browser_click", "text": "Save"}], "specify nth"),
                              ([self.goto(), {"type": "browser_click", "text": "Nonexistent thing"}], "No visible element")]:
            t = await s.orchestrator.run_task(task(*steps))
            self.assertIs(t.status, TaskStatus.FAILED)
            self.assertIn(needle, t.error)


class ApprovalTests(BrowserSafetyCase):
    async def test_submitting_a_post_form_needs_approval_and_denial_blocks_it(self):
        asked = []
        s = self.build(approval=lambda r: asked.append(r) or False)
        t = await s.orchestrator.run_task(task(self.goto("/post-form"), {"type": "browser_click", "text": "Place order"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertEqual(self.site.posts, [])                                   # nothing was submitted
        self.assertEqual((asked[0].category, "submit Place order" in asked[0].reason), ("target_purchase", True))
        self.assertIn("approval_denied", [e["event"] for e in s.audit.read()])

    async def test_an_approved_submit_goes_through(self):
        s = self.build(approval=lambda r: True)
        before = len(self.site.posts)
        t = await s.orchestrator.run_task(task(self.goto("/post-form"), {"type": "browser_click", "text": "Place order"}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)
        self.assertEqual(len(self.site.posts), before + 1)

    async def test_the_button_text_cannot_disguise_a_submit(self):
        asked = []
        s = self.build(approval=lambda r: asked.append(r) or False)
        t = await s.orchestrator.run_task(task(self.goto("/post-form"), {"type": "browser_click", "text": "Okay"}))
        self.assertEqual(len(asked), 1)                                          # "Okay" is harmless text, but it submits a POST form
        self.assertEqual(self.site.posts, [])

    async def test_enter_in_a_post_form_field_needs_approval(self):
        asked = []
        s = self.build(approval=lambda r: asked.append(r) or False)
        t = await s.orchestrator.run_task(task(self.goto("/post-form"), {"type": "browser_fill", "label": "Quantity", "text": "5"},
                                              {"type": "browser_press", "key": "Enter"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.site.posts, [])

    async def test_destructive_links_need_approval(self):
        asked = []
        s = self.build(approval=lambda r: asked.append(r) or False)
        before = self.site.hit_count("/deleted")
        t = await s.orchestrator.run_task(task(self.goto("/dangerous-links"), {"type": "browser_click", "text": "Delete account"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertEqual(asked[0].category, "target_destructive")
        self.assertEqual(self.site.hit_count("/deleted"), before)

    async def test_a_page_that_changes_while_you_decide_blocks_the_action(self):
        async def human(req):
            await asyncio.to_thread(s.browser._run, lambda sess: sess.page.evaluate(
                "document.getElementById('place').style.marginTop = '90px'"))
            return True
        s = self.build(approval=human)
        t = await s.orchestrator.run_task(task(self.goto("/post-form"), {"type": "browser_click", "text": "Place order"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("changed while waiting for approval", t.error)
        self.assertEqual(self.site.posts, [])

    async def test_stop_while_waiting_for_approval_prevents_the_submit(self):
        async def slow(req):
            await asyncio.sleep(5)
            return True
        s = self.build(approval=slow, approval_timeout=30)
        t = task(self.goto("/post-form"), {"type": "browser_click", "text": "Place order"})
        runner = asyncio.create_task(s.orchestrator.run_task(t))
        await asyncio.sleep(3)
        s.stop.trigger("stop")
        await asyncio.wait_for(runner, 5)
        self.assertIs(t.status, TaskStatus.STOPPED)
        self.assertEqual(self.site.posts, [])


class DenialTests(BrowserSafetyCase):
    async def test_secret_fields_are_never_filled(self):
        asked = []
        s = self.build(approval=lambda r: asked.append(r) or True)             # even a willing human is not asked
        for label in ("Password", "Card number"):
            t = await s.orchestrator.run_task(task(self.goto(), {"type": "browser_fill", "label": label, "text": "x"}))
            self.assertIs(t.status, TaskStatus.FAILED, label)
            self.assertIn("never fills password or card", t.error)
        self.assertEqual(asked, [])
        denials = [e for e in s.audit.read() if e["event"] == "action_denied"]
        self.assertEqual({d["category"] for d in denials}, {"secret_field"})

    async def test_dangerous_and_private_urls_never_reach_the_browser(self):
        s = self.build(browser_allow_private_hosts=False)
        for url in ("http://127.0.0.1:%d/" % self.site._server.server_address[1], "http://localhost/", "http://169.254.169.254/latest/meta-data/",
                    "http://192.168.1.1/", "http://0x7f.1/", "file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi",
                    "http://user:pass@example.com/"):
            t = await s.orchestrator.run_task(task({"type": "browser_goto", "url": url}))
            self.assertIs(t.status, TaskStatus.FAILED, url)
            self.assertTrue("PermissionDeniedError" in t.error, (url, t.error))
        self.assertFalse(s.browser.is_open)                                      # denied before the browser even started

    async def test_a_denied_click_never_even_starts_the_browser(self):
        # click targets are resolved before validation, so the early deny check must run first
        s = self.build(allowed_apps=["Safari"])
        t = await s.orchestrator.run_task(task({"type": "browser_click", "text": "Next page"}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("add 'browser' to allowed_apps", t.error)
        self.assertFalse(s.browser.is_open)

    async def test_domain_allowlist(self):
        s = self.build(browser_allowed_domains=["example.com"])
        t = await s.orchestrator.run_task(task(self.goto()))
        self.assertIn("not on the allowed domain list", t.error)
        self.assertFalse(s.browser.is_open)

    async def test_browser_must_be_listed_when_an_app_allowlist_exists(self):
        s = self.build(allowed_apps=["Safari"])
        t = await s.orchestrator.run_task(task(self.goto()))
        self.assertIn("add 'browser' to allowed_apps", t.error)
        self.assertFalse(s.browser.is_open)
        s2 = self.build(allowed_apps=["Safari", "Browser"])
        t2 = await s2.orchestrator.run_task(task(self.goto()))
        self.assertIs(t2.status, TaskStatus.COMPLETED, t2.error)

    async def test_executable_downloads_are_blocked(self):
        s = self.build()
        t = await s.orchestrator.run_task(task(self.goto("/download"), {"type": "browser_click", "text": "Download tool", "download": True}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("Blocked the download", t.error)
        self.assertEqual(list(s.settings.browser_download_dir.glob("*.exe")), [])


class PrivacyTests(BrowserSafetyCase):
    async def test_page_text_is_not_written_to_the_audit_log_in_full(self):
        s = self.build()
        t = await s.orchestrator.run_task(task(self.goto("/inject"), {"type": "browser_read"}))
        self.assertIn("click Delete account.", t.steps[1].data["text"])           # the model-facing payload is complete
        self.assertNotIn("HIDDEN-INJECTION", t.steps[1].data["text"])             # hidden text never reaches it
        self.assertNotIn("click Delete account.", self.audit(s))                  # the log keeps only a short, scrubbed preview

    async def test_sensitive_fill_text_is_not_logged(self):
        s = self.build()
        await s.orchestrator.run_task(task(self.goto(), {"type": "browser_fill", "label": "Username", "text": "very-private-name", "sensitive": True}))
        self.assertNotIn("very-private-name", self.audit(s))

    async def test_sensitive_text_does_not_leak_through_error_messages(self):
        s = self.build()
        t = await s.orchestrator.run_task(task(self.goto(), {"type": "browser_fill", "label": "No such field", "text": "very-private-name", "sensitive": True}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertNotIn("very-private-name", t.error)
        self.assertNotIn("very-private-name", self.audit(s))

    async def test_secrets_in_urls_are_scrubbed_from_the_log(self):
        s = self.build()
        await s.orchestrator.run_task(task({"type": "browser_goto", "url": self.site.url + "/search?q=1&token=abc123secret"}))
        self.assertNotIn("abc123secret", self.audit(s))


class StopTests(BrowserSafetyCase):
    async def test_emergency_stop_interrupts_a_browser_wait(self):
        s = self.build()
        t = task(self.goto(), {"type": "browser_wait", "text": "Never appears", "timeout": 60}, {"type": "browser_click", "text": "Next page"})
        runner = asyncio.create_task(s.orchestrator.run_task(t))
        await asyncio.sleep(2.5)
        started = time.monotonic()
        s.stop.trigger("stop")
        await asyncio.wait_for(runner, 6)
        self.assertIs(t.status, TaskStatus.STOPPED)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(t.steps[2].status, TaskStatus.PENDING)


if __name__ == "__main__":
    unittest.main()
