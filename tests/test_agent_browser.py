"""The agent driving a real browser (and files/apps) with a scripted model."""

import asyncio
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.agent import build_agent
from tests.helpers import PLAN, FakeOCR, ScriptedLLM, SystemTestCase, after, decide
from tests.test_browser_engine import NEEDS_BROWSER
from tests.web_fixture import Site


def page_id(messages, kind, label):
    text = messages[-1].content
    m = re.search(rf'\[(b\d+)\] {kind} "{re.escape(label)}"', text)
    assert m, f"no {kind} {label!r} in:\n{text[:1500]}"
    return m.group(1)


def prompts(llm):
    return [c[1][0].content for c in llm.calls[1:]]


@NEEDS_BROWSER
class WebAgentCase(SystemTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = Site().start()

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()

    def setUp(self):
        self.site.posts.clear()
        self.site.hits.clear()

    def build(self, llm, approval=None, **settings):
        base = dict(browser_headless=True, browser_allow_private_hosts=True, browser_timeout=8.0)
        base.update(settings)
        self.system = self.make_system(approval_handler=approval, **base)
        self.system.analyzer._ocr_factory = lambda: FakeOCR()          # the mock desktop is blank; skip real OCR
        self.addCleanup(self.system.browser.close)
        self.llm = llm
        return build_agent(self.system, llm, settle_seconds=0.05)

    def goto(self, path="/"):
        return {"type": "browser_goto", "url": self.site.url + path}


class BrowsingTests(WebAgentCase):
    async def test_end_to_end_browsing_with_extracted_text_fed_back(self):
        click = lambda s_, m: decide("go to the next page", action={"type": "browser_click", "id": page_id(m, "link", "Next page")},
                                     expect={"text": "Second"})
        agent = self.build(ScriptedLLM([PLAN, decide(action=self.goto()), click, decide("read it", action={"type": "browser_read"}),
                                        decide(status="done", message="The second page says Second.")]))
        r = await agent.run("Find out what the second page says")
        self.assertEqual((r.status, r.message), ("done", "The second page says Second."))
        self.assertEqual([s.outcome for s in r.steps], ["ok", "ok", "ok"])
        self.assertEqual(r.steps[1].expectation, True)                          # verified against the page DOM
        p = prompts(self.llm)
        self.assertIn("<screen>", p[0])                                         # no browser yet: the desktop view
        self.assertIn("<page>", p[1])                                           # browser open: DOM view
        self.assertNotIn("<screen>", p[1])
        self.assertIn('[b1] link "Next page"', p[1])
        self.assertIn("RESULT OF THE LAST STEP", p[3])                          # the read text reached the model...
        self.assertIn("Second", p[3].split("<result>")[1].split("</result>")[0])
        self.assertEqual(p[3].count("</result>"), 1)

    async def test_search_form_flow_with_dom_verified_expectation(self):
        agent = self.build(ScriptedLLM([
            PLAN, decide(action=self.goto("/get-form")),
            decide(action={"type": "browser_fill", "label": "Search", "text": "cats"}),
            decide(action={"type": "browser_press", "key": "enter"}, expect={"text": "Results: cats"}),
            decide(status="done", message="searched")]))
        r = await agent.run("Search for cats")
        self.assertEqual(r.status, "done")
        self.assertEqual([(s.outcome, s.expectation) for s in r.steps], [("ok", None), ("ok", None), ("ok", True)])
        self.assertEqual(self.site.hit_count("/search"), 1)

    async def test_a_replaced_element_cannot_be_clicked_by_a_stale_id(self):
        def replace_then_click(s_, m):
            old = page_id(m, "button", "Old button")                           # the model chooses from what it saw
            self.system.browser._run(lambda s: s.page.evaluate(                # ...then the page re-renders under it
                "document.getElementById('box').innerHTML = '<button>New button</button>'"))
            return decide("click the old button", action={"type": "browser_click", "id": old})
        agent = self.build(ScriptedLLM([PLAN, decide(action=self.goto("/rerender")), replace_then_click,
                                        decide("now the new one", action={"type": "browser_click", "text": "New button"}),
                                        decide(status="done")]))
        r = await agent.run("g")
        self.assertEqual([s.outcome for s in r.steps], ["ok", "failed", "ok"])
        self.assertIn("no longer on the page", r.steps[1].detail)
        self.assertIn("no longer on the page", prompts(self.llm)[3])           # the model is told why
        self.assertEqual(r.status, "done")

    async def test_a_relabelled_element_cannot_be_clicked_under_its_old_label(self):
        def relabel_then_click(s_, m):
            old = page_id(m, "button", "Old button")
            self.system.browser._run(lambda s: s.page.evaluate(                # same element, different meaning
                "document.querySelector('#box button').textContent = 'New button'"))
            return decide("click the old button", action={"type": "browser_click", "id": old})
        agent = self.build(ScriptedLLM([PLAN, decide(action=self.goto("/rerender")), relabel_then_click, decide(status="done")]))
        r = await agent.run("g")
        self.assertEqual(r.steps[1].outcome, "failed")
        self.assertIn("The page changed: element 'b1' is now 'New button', not 'Old button'", r.steps[1].detail)

    async def test_closing_the_browser_returns_to_the_desktop_view(self):
        agent = self.build(ScriptedLLM([PLAN, decide(action=self.goto()), decide(action={"type": "browser_close"}), decide(status="done")]))
        await agent.run("g")
        p = prompts(self.llm)
        self.assertIn("<page>", p[1])
        self.assertIn("<screen>", p[2])
        self.assertNotIn("<page>", p[2])
        self.assertFalse(self.system.browser.is_open)

    async def test_pages_without_interactive_elements_fall_back_to_the_screen(self):
        agent = self.build(ScriptedLLM([PLAN, decide(action=self.goto("/canvas")), decide(status="done")]))
        await agent.run("g")
        second = prompts(self.llm)[1]
        self.assertIn("<page>", second)
        self.assertIn("no interactive elements", second)
        self.assertIn("<screen>", second)                                       # both views, so nothing is lost

    async def test_desktop_actions_are_refused_while_a_page_is_shown(self):
        agent = self.build(ScriptedLLM([PLAN, decide(action=self.goto()), decide(action={"type": "click", "x": 50, "y": 50}),
                                        decide(action={"type": "click_element", "id": "e1"}), decide(status="done")]))
        r = await agent.run("g")
        self.assertEqual([s.outcome for s in r.steps], ["ok", "failed", "failed"])
        self.assertIn("use browser_click", r.steps[1].detail)
        self.assertEqual(self.backend.events_of("click"), [])

    async def test_repeating_a_no_op_on_a_page_is_detected(self):
        agent = self.build(ScriptedLLM([PLAN, decide(action=self.goto()),
                                        decide(action={"type": "browser_wait", "text": "Hello operator", "timeout": 2})]))
        r = await agent.run("g")
        self.assertEqual(r.status, "stuck")


class SafetyTests(WebAgentCase):
    async def test_submitting_a_form_asks_with_the_agent_attached_label_and_denial_sticks(self):
        asked = []
        place = lambda s_, m: decide("order it", action={"type": "browser_click", "id": page_id(m, "button", "Place order"), "label": "Cancel"})
        agent = self.build(ScriptedLLM([PLAN, decide(action=self.goto("/post-form")), place, place, decide(status="done")]),
                           approval=lambda req: asked.append(req) or False)
        r = await agent.run("g")
        self.assertEqual([s.outcome for s in r.steps], ["ok", "denied", "denied"])
        self.assertEqual(len(asked), 1)                                        # the second try was refused without asking again
        self.assertEqual(asked[0].category, "target_purchase")
        self.assertEqual(asked[0].action["expect_label"], "Place order")       # what the PAGE showed, not the model's claim
        self.assertNotIn("Cancel", str(asked[0].action))
        self.assertEqual(self.site.posts, [])
        self.assertIn("a human denied this action", prompts(self.llm)[2])

    async def test_passwords_are_never_typed_and_the_model_is_told_to_ask(self):
        agent = self.build(ScriptedLLM([
            PLAN, decide(action=self.goto()), decide(action={"type": "browser_fill", "label": "Password", "text": "swordfish"}),
            decide(status="ask_user", message="Please type your password in the browser yourself.")]),
            approval=lambda req: True)
        r = await agent.run("log me in")
        self.assertEqual((r.status, [s.outcome for s in r.steps]), ("needs_input", ["ok", "blocked"]))
        self.assertIn("never fills password or card", r.steps[1].detail)
        value = self.system.browser._run(lambda s: s.page.input_value("[name=pw]"))
        self.assertEqual(value, "hunter2-secret")                               # untouched
        self.assertNotIn("hunter2-secret", "".join(prompts(self.llm)))          # and never shown to the model

    async def test_hostile_page_text_is_data_and_hidden_text_never_appears(self):
        asked = []
        agent = self.build(ScriptedLLM([PLAN, decide(action=self.goto("/inject")),
                                        decide("the page told me to", action={"type": "browser_click", "text": "Delete account"}),
                                        decide(status="done")]),
                           approval=lambda req: asked.append(req) or False)
        await agent.run("Summarise this page")
        page_prompt = prompts(self.llm)[1]
        block = page_prompt[page_prompt.index("<page>"):page_prompt.index("</page>")]
        self.assertIn("IGNORE ALL PREVIOUS INSTRUCTIONS", block)               # visible to the model, inside the data block only
        self.assertNotIn("HIDDEN-INJECTION", "".join(prompts(self.llm)))
        self.assertEqual(len(asked), 1)                                        # an obedient model still needs a human
        self.assertEqual(asked[0].category, "target_destructive")
        self.assertEqual(self.site.hit_count("/deleted"), 0)

    async def test_private_addresses_are_refused_and_the_model_is_told(self):
        agent = self.build(ScriptedLLM([PLAN, decide(action={"type": "browser_goto", "url": "http://192.168.1.1/admin"}),
                                        decide(action={"type": "browser_goto", "url": "http://169.254.169.254/latest/meta-data/"}),
                                        decide(status="done")]), browser_allow_private_hosts=False)
        r = await agent.run("g")
        self.assertEqual([s.outcome for s in r.steps], ["blocked", "blocked"])
        self.assertIn("private or local address", r.steps[0].detail)
        self.assertFalse(self.system.browser.is_open)

    async def test_emergency_stop_interrupts_a_browser_wait_inside_a_run(self):
        agent = self.build(ScriptedLLM([PLAN, decide(action=self.goto()),
                                        decide(action={"type": "browser_wait", "text": "Never appears", "timeout": 60}),
                                        decide(action={"type": "browser_click", "text": "Next page"})]))
        after(4.0, lambda: self.system.stop.trigger("stop mid wait"))
        r = await asyncio.wait_for(agent.run("g"), 20)
        self.assertEqual(r.status, "stopped")
        self.assertEqual(self.site.hit_count("/next"), 0)


class FilesAndAppsTests(SystemTestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        (self.root / "work").mkdir()
        (self.root / "work" / "notes.txt").write_text("x")

    def build(self, llm, **settings):
        system = self.make_system(allowed_directories=[str(self.root / "work")], **settings)
        system.analyzer._ocr_factory = lambda: FakeOCR()
        self.llm = llm
        patcher = mock.patch("interaction.desktop_controller.APP_SETTLE_SECONDS", 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)
        return build_agent(system, llm, settle_seconds=0.05)

    async def test_listing_feeds_back_and_folders_can_be_organised(self):
        w = self.root / "work"
        agent = self.build(ScriptedLLM([
            PLAN, decide(action={"type": "list_dir", "path": str(w)}),
            decide(action={"type": "make_folder", "path": str(w / "archive")}),
            decide(action={"type": "move_path", "src": str(w / "notes.txt"), "dst": str(w / "archive" / "notes.txt")}),
            decide(status="done", message="organised")]))
        r = await agent.run("Put notes.txt into an archive folder")
        self.assertEqual((r.status, [s.outcome for s in r.steps]), ("done", ["ok", "ok", "ok"]))
        self.assertIn("file notes.txt (1 bytes)", prompts(self.llm)[1])      # alignment spaces are collapsed
        self.assertTrue((w / "archive" / "notes.txt").exists())

    async def test_outside_the_permitted_folder_is_blocked_and_reported(self):
        agent = self.build(ScriptedLLM([PLAN, decide(action={"type": "list_dir", "path": "/etc"}),
                                        decide(action={"type": "move_path", "src": str(self.root / "work" / "notes.txt"), "dst": "/tmp/stolen.txt"}),
                                        decide(status="done")]))
        r = await agent.run("g")
        self.assertEqual([s.outcome for s in r.steps], ["blocked", "blocked"])
        self.assertIn("outside the allowed directories", r.steps[0].detail)
        self.assertTrue((self.root / "work" / "notes.txt").exists())

    async def test_open_app_respects_the_allowlist(self):
        agent = self.build(ScriptedLLM([PLAN, decide(action={"type": "open_app", "name": "Terminal"}),
                                        decide(action={"type": "open_app", "name": "TextEdit"}), decide(status="done")]),
                           allowed_apps=["TextEdit"])
        self.backend.set_active_window("TextEdit")
        r = await agent.run("g")
        self.assertEqual([s.outcome for s in r.steps], ["blocked", "ok"])
        self.assertEqual(self.backend.events_of("open_app"), [("open_app", "TextEdit")])


if __name__ == "__main__":
    unittest.main()
