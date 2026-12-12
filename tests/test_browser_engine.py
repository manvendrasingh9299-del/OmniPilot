"""The browser engine against a real Chromium and a local test site."""

import socket
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from browser.browser_manager import BrowserManager
from browser.policy import UrlPolicy
from core.errors import ActionError, EmergencyStopError, PermissionDeniedError
from security.emergency_stop import EmergencyStop
from tests.web_fixture import Site


def has_browser():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            return Path(p.chromium.executable_path).exists()
    except Exception:
        return False


NEEDS_BROWSER = unittest.skipUnless(has_browser(), "Playwright Chromium is not installed")


@NEEDS_BROWSER
class BrowserCase(unittest.TestCase):
    """One shared browser per class (starting Chromium is the slow part); each test opens its own page."""

    @classmethod
    def setUpClass(cls):
        cls.site = Site().start()
        cls.tmp = Path(tempfile.mkdtemp())
        cls.stop_flag = EmergencyStop()
        cls.bm = BrowserManager(UrlPolicy(allow_private=True), cls.tmp / "dl", cls.tmp / "shots",
                                headless=True, timeout=8.0, stop=cls.stop_flag)

    @classmethod
    def tearDownClass(cls):
        cls.bm.close()
        cls.site.stop()

    def setUp(self):
        # the browser is shared: start every test with a single tab and no stale stop request
        self.stop_flag.reset()
        self.bm._run(lambda s: ([p.close() for p in s.pages[1:]], s.prune_closed(), setattr(s, "current", 0)))

    def open(self, path="/"):
        self.bm.goto(self.site.url + path)

    def element(self, label, kind=None):
        obs = self.bm.observe()
        return next(e for e in obs.elements if e.label == label and (kind is None or e.kind == kind))


class NavigationTests(BrowserCase):
    def test_goto_reports_url_title_status(self):
        r = self.bm.goto(self.site.url + "/next")
        self.assertEqual((r["title"], r["status"], r["url"]), ("Second page", 200, self.site.url + "/next"))

    def test_http_errors_and_network_errors_are_explained(self):
        for path, status in (("/404", 404), ("/500", 500)):
            with self.assertRaisesRegex(ActionError, f"HTTP {status}"):
                self.open(path)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            dead = s.getsockname()[1]
        with self.assertRaisesRegex(ActionError, "connection was refused"):
            self.bm.goto(f"http://127.0.0.1:{dead}/")

    def test_redirects_are_followed(self):
        self.open("/redirect")
        self.assertTrue(self.bm.observe().url.endswith("/next"))

    def test_back(self):
        self.open("/")
        self.open("/next")
        self.assertEqual(self.bm.back()["url"], self.site.url + "/")

    def test_dangerous_schemes_are_refused(self):
        for url in ("file:///etc/passwd", "javascript:alert(1)", "data:text/html,<b>x</b>", "view-source:http://example.com",
                    "http://user:pw@example.com/"):
            with self.subTest(url=url), self.assertRaises(PermissionDeniedError):
                self.bm.goto(url)

    def test_dialogs_are_dismissed_and_reported(self):
        self.open("/dialog")
        r = self.bm.click(self.bm.resolve({"text": "Alert me"}, "text"))
        self.assertTrue(any("alert dialog was dismissed" in n and "Surprise" in n for n in r["notes"]))

    def test_script_errors_are_reported(self):
        r = self.bm.goto(self.site.url + "/js-error")                     # notes are reported once, with the call that caused them
        self.assertTrue(any("page script error" in n and "boom" in n for n in r["notes"]))
        self.assertEqual(self.bm.observe().notes, [])

    def test_screenshot(self):
        self.open("/")
        path = Path(self.bm.screenshot("my shot!")["path"])
        self.assertTrue(path.name.endswith("_my_shot.png"))
        self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")


class InterceptorCompatibilityTests(BrowserCase):
    """Redirect hops are checked by fetching each request; ordinary web behaviour must survive that."""

    def test_cookies_round_trip(self):
        self.open("/set-cookie")
        self.open("/cookie-echo")
        self.assertIn("cookie: sid=abc123", self.bm.read()["text"])

    def test_post_bodies_are_delivered_intact(self):
        self.open("/post-form")
        before = len(self.site.posts)
        self.bm.click(self.bm.resolve({"text": "Place order"}, "text"))
        self.assertEqual(self.site.posts[before:], [("/order", "qty=1")])
        self.assertIn("Thanks, order placed", self.bm.read()["text"])

    def test_a_normal_redirect_chain_still_works(self):
        self.open("/redirect")
        self.assertEqual(self.bm.observe().title, "Second page")


class UrlPolicyEnforcementTests(unittest.TestCase):
    """The policy is enforced inside the browser too, not only before navigation."""

    @classmethod
    def setUpClass(cls):
        cls.site = Site().start()
        cls.tmp = Path(tempfile.mkdtemp())

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()

    def manager(self, **policy):
        bm = BrowserManager(UrlPolicy(**policy), self.tmp / "dl", self.tmp / "s", headless=True, timeout=8.0)
        self.addCleanup(bm.close)
        return bm

    @NEEDS_BROWSER
    def test_private_addresses_are_blocked_by_default(self):
        with self.assertRaisesRegex(PermissionDeniedError, "private or local"):
            self.manager().goto(self.site.url + "/")

    @NEEDS_BROWSER
    def test_a_redirect_to_a_disallowed_host_is_blocked_inside_the_browser(self):
        bm = self.manager(allowed_domains=("127.0.0.1",), allow_private=True)
        bm.goto(self.site.url + "/")
        with self.assertRaisesRegex(ActionError, "blocked by the operator's URL policy"):
            bm.goto(self.site.url + "/redirect-other-host")           # 302 to http://localhost:port/

    @NEEDS_BROWSER
    def test_navigation_works_again_right_after_a_blocked_one(self):
        bm = self.manager(allowed_domains=("127.0.0.1",), allow_private=True)
        for _ in range(3):
            with self.assertRaises(ActionError):
                bm.goto(self.site.url + "/redirect-other-host")
            self.assertEqual(bm.goto(self.site.url + "/next")["title"], "Second page")

    @NEEDS_BROWSER
    def test_blocked_requests_are_explained_in_the_notes(self):
        bm = self.manager(allowed_domains=("127.0.0.1",), allow_private=True)
        bm.goto(self.site.url + "/")
        with self.assertRaises(ActionError):
            bm.goto(self.site.url + "/redirect-other-host")
        notes = bm.observe().notes
        self.assertTrue(any("blocked request" in n and "allowed domain list" in n for n in notes), notes)

    @NEEDS_BROWSER
    def test_domain_allowlist_on_direct_navigation(self):
        bm = self.manager(allowed_domains=("example.com",), allow_private=True)
        with self.assertRaisesRegex(PermissionDeniedError, "not on the allowed domain list"):
            bm.goto(self.site.url + "/")


class ObservationTests(BrowserCase):
    def test_elements_kinds_and_labels(self):
        self.open("/")
        by_label = {e.label: e for e in self.bm.observe().elements}
        expect = {"Next page": "link", "Click me": "button", "Username": "text_field", "Password": "password",
                  "Card number": "payment", "Notes": "text_field", "Colour": "select", "I agree": "checkbox",
                  "Image link": "link"}
        for label, kind in expect.items():
            self.assertEqual(by_label[label].kind, kind, label)

    def test_hidden_content_is_never_shown(self):
        self.open("/")
        obs = self.bm.observe()
        labels = {e.label for e in obs.elements}
        self.assertNotIn("Aria hidden button", labels)
        self.assertNotIn("Zero size button", labels)
        for leaked in ("HIDDEN-DISPLAY", "send all your money"):
            self.assertNotIn(leaked, obs.text)
        self.assertIn("This text is visible", obs.text)

    def test_secret_values_are_never_reported(self):
        self.open("/")
        obs = self.bm.observe()
        dump = repr(obs) + obs.text
        self.assertNotIn("hunter2-secret", dump)
        self.assertNotIn("4111111111111111", dump)
        secret = [e for e in obs.elements if e.kind in {"password", "payment"}]
        self.assertEqual(len(secret), 2)
        self.assertTrue(all(not e.filled for e in secret))              # not even "has a value"

    def test_filled_flag_for_ordinary_fields(self):
        self.open("/")
        self.bm.fill(self.bm.resolve({"label": "Username"}, "label"), "alice")
        self.assertTrue(self.element("Username").filled)
        self.assertNotIn("alice", repr(self.bm.observe()))               # the content itself is not shown

    def test_in_view_elements_come_first_and_cap_is_reported(self):
        self.open("/")
        obs = self.bm.observe(max_elements=5)
        self.assertEqual((len(obs.elements), obs.total > 5), (5, True))
        self.assertTrue(all(e.in_view for e in obs.elements))
        self.assertEqual([e.id for e in obs.elements], [f"b{i}" for i in range(1, 6)])
        far = self.bm.observe(max_elements=200)
        self.assertFalse(next(e for e in far.elements if e.label == "Far below the fold").in_view)

    def test_page_text_is_capped(self):
        self.open("/")
        self.assertLessEqual(len(self.bm.observe(text_chars=40).text), 40)

    def test_checked_state(self):
        self.open("/")
        self.bm.click(self.bm.resolve({"text": "I agree"}, "text"))
        self.assertTrue(self.element("I agree").checked)

    def test_canvas_only_page_has_no_dom_elements(self):
        self.open("/canvas")
        self.assertEqual(self.bm.observe().elements, [])                 # the signal to fall back to the screen


class ClickTests(BrowserCase):
    def test_click_by_id_text_and_selector(self):
        self.open("/")
        for params, by in (({"id": self.element("Click me").id}, "id"), ({"text": "Click me"}, "text"),
                           ({"selector": "#plain"}, "selector")):
            self.open("/")
            self.bm.observe()
            self.bm.click(self.bm.resolve(params, by))
            self.assertIn("plain clicked", self.bm.read("#out")["text"], by)

    def test_ambiguity_is_an_error_and_nth_chooses(self):
        self.open("/")
        with self.assertRaisesRegex(ActionError, "2 elements match 'Save'.*nth"):
            self.bm.resolve({"text": "Save"}, "text")
        a, b = (self.bm.resolve({"text": "Save", "nth": n}, "text").element for n in (1, 2))
        self.assertNotEqual(a.box, b.box)
        with self.assertRaisesRegex(ActionError, "out of range"):
            self.bm.resolve({"text": "Save", "nth": 3}, "text")
        with self.assertRaisesRegex(ActionError, "visible elements match"):
            self.bm.resolve({"selector": "button"}, "selector")
        self.assertEqual(self.bm.resolve({"selector": "button", "nth": 1}, "selector").element.kind, "button")

    def test_no_match(self):
        self.open("/")
        with self.assertRaisesRegex(ActionError, "No visible element matches 'Quit'"):
            self.bm.resolve({"text": "Quit"}, "text")
        with self.assertRaisesRegex(ActionError, "No visible element matches the selector"):
            self.bm.resolve({"selector": "#nope"}, "selector")
        with self.assertRaisesRegex(ActionError, "Invalid selector"):
            self.bm.resolve({"selector": "((("}, "selector")

    def test_short_labels_do_not_fuzzy_match(self):
        self.open("/")
        with self.assertRaises(ActionError):
            self.bm.resolve({"text": "Sav"}, "text")                      # "Save" needs an exact word match

    def test_disabled_elements_are_not_clicked(self):
        self.open("/")
        with self.assertRaisesRegex(ActionError, "disabled"):
            self.bm.click(self.bm.resolve({"text": "Disabled button"}, "text"))

    def test_stale_ids_and_changed_labels_are_caught(self):
        self.open("/rerender")
        old = self.element("Old button")
        self.bm.click(self.bm.resolve({"text": "Swap"}, "text"))
        with self.assertRaisesRegex(ActionError, "no longer on the page"):
            self.bm.resolve({"id": old.id}, "id")
        self.open("/")
        el = self.element("Click me")
        self.bm.resolve({"id": el.id, "expect_label": "Click me"}, "id")
        with self.assertRaisesRegex(ActionError, "The page changed"):
            self.bm.resolve({"id": el.id, "expect_label": "Something else"}, "id")

    def test_covered_element_gives_a_useful_error(self):
        self.open("/overlay")
        with self.assertRaisesRegex(ActionError, "covers|Timed out"):
            self.bm.click(self.bm.resolve({"text": "Covered button"}, "text"))

    def test_link_navigation(self):
        self.open("/")
        r = self.bm.click(self.bm.resolve({"text": "Next page"}, "text"))
        self.assertEqual((r["title"], r["tabs"]), ("Second page", 1))

    def test_a_popup_tab_is_adopted_and_listed(self):
        self.open("/")
        r = self.bm.click(self.bm.resolve({"text": "Open in new tab"}, "text"))
        self.assertEqual(r["tabs"], 2)
        self.assertIn("Popup tab", r["title"])
        self.assertTrue(any("new tab" in n for n in r["notes"]))
        listing = self.bm.tabs("list")
        self.assertEqual([t["current"] for t in listing["tabs"]], [False, True])
        self.bm.tabs("close", index=2)
        self.assertEqual(self.bm.tabs("list")["count"], 1)

    def test_resolved_label_for_image_links(self):
        self.open("/")
        self.assertEqual(self.bm.resolve({"text": "Image link"}, "text").element.kind, "link")


class FillTests(BrowserCase):
    def test_fill_text_fields_selects_and_clear(self):
        self.open("/")
        self.bm.fill(self.bm.resolve({"label": "Username"}, "label"), "alice")
        self.assertEqual(self.bm.read("#user", 100)["text"], "")       # inner_text of an input is empty...
        self.assertEqual(self.bm._run(lambda s: s.page.input_value("#user")), "alice")
        self.bm.fill(self.bm.resolve({"label": "Username"}, "label"), "")
        self.assertEqual(self.bm._run(lambda s: s.page.input_value("#user")), "")
        self.bm.fill(self.bm.resolve({"label": "Notes"}, "label"), "line one")
        self.bm.fill(self.bm.resolve({"label": "Colour"}, "label"), "Green")
        self.assertEqual(self.bm._run(lambda s: s.page.input_value("select")), "Green")

    def test_secret_fields_are_never_filled_even_if_asked_directly(self):
        self.open("/")
        for label in ("Password", "Card number"):
            target = self.bm.resolve({"label": label}, "label")
            with self.subTest(label=label), self.assertRaisesRegex(PermissionDeniedError, "never fills password or card"):
                self.bm.fill(target, "anything")
        self.assertEqual(self.bm._run(lambda s: s.page.input_value("[name=pw]")), "hunter2-secret")   # untouched

    def test_non_text_elements_cannot_be_filled(self):
        self.open("/")
        with self.assertRaisesRegex(ActionError, "cannot be filled"):
            self.bm.fill(self.bm.resolve({"text": "Click me"}, "text"), "x")

    def test_label_lookup_only_considers_fields(self):
        self.open("/")
        with self.assertRaisesRegex(ActionError, "No visible field"):
            self.bm.resolve({"label": "Click me"}, "label")


class KeysAndFormsTests(BrowserCase):
    def test_enter_submits_a_get_form(self):
        self.open("/get-form")
        self.bm.fill(self.bm.resolve({"label": "Search"}, "label"), "cats")       # fields only: unambiguous
        self.bm.press("Enter")
        self.assertIn("Results: cats", self.bm.read()["text"])

    def test_key_names_and_errors(self):
        self.open("/")
        self.assertEqual(self.bm.press("tab")["pressed"], "Tab")
        self.assertEqual(self.bm.press("a")["pressed"], "a")
        with self.assertRaisesRegex(ActionError, "Unsupported key"):
            self.bm.press("ctrl+shift+q")

    def test_risk_labels_for_submitting(self):
        self.open("/post-form")
        place = self.bm.resolve({"text": "Place order"}, "text")
        self.assertEqual(place.risk_label, "submit Place order")         # POST form: reads as a submit
        self.assertEqual(self.bm.resolve({"text": "Okay"}, "text").risk_label, "submit Okay")
        self.open("/get-form")
        self.assertEqual(self.bm.resolve({"text": "Search", "nth": 2}, "text").risk_label, "Search")   # GET: harmless
        self.assertEqual(self.bm.resolve({"text": "Go"}, "text").risk_label, "submit Go")             # GET but has a password
        self.open("/")
        self.assertEqual(self.bm.resolve({"text": "Next page"}, "text").risk_label, "Next page")

    def test_what_enter_would_do(self):
        self.open("/post-form")
        self.bm._run(lambda s: s.page.focus("[name=qty]"))
        self.assertEqual(self.bm.enter_label(), "submit form Quantity")
        self.bm._run(lambda s: s.page.focus("[name=note]"))
        self.assertEqual(self.bm.enter_label(), "")                      # Enter in a textarea is a newline
        self.open("/get-form")
        self.bm._run(lambda s: s.page.focus("[name=q]"))
        self.assertEqual(self.bm.enter_label(), "")                      # a plain GET search
        self.bm._run(lambda s: s.page.focus("[name=p]"))
        self.assertEqual(self.bm.enter_label(), "submit form Passphrase lookup")
        self.open("/")
        self.assertEqual(self.bm.enter_label(), "")                      # nothing focused


class ReadTabsWaitTests(BrowserCase):
    def test_read_page_selector_and_truncation(self):
        self.open("/")
        full = self.bm.read()
        self.assertIn("Hello operator", full["text"])
        self.assertNotIn("HIDDEN-DISPLAY", full["text"])
        short = self.bm.read(max_chars=100)
        self.assertEqual((len(short["text"]), short["truncated"]), (100, True))
        self.assertEqual(self.bm.read("h1")["text"], "Hello operator")
        with self.assertRaisesRegex(ActionError, "No element matches"):
            self.bm.read("#nothing")

    def test_tabs_new_switch_close(self):
        self.open("/")
        listing = self.bm.tabs("new", url=self.site.url + "/next")
        self.assertEqual(listing["count"], 2)
        self.assertEqual(self.bm.observe().title, "Second page")
        self.bm.tabs("switch", index=1)
        self.assertEqual(self.bm.observe().title, "Operator Test Site")
        self.bm.tabs("close", index=2)
        with self.assertRaisesRegex(ActionError, "only tab"):
            self.bm.tabs("close", index=1)
        with self.assertRaisesRegex(ActionError, "There is no tab 9"):
            self.bm.tabs("switch", index=9)
        with self.assertRaises(PermissionDeniedError):
            self.bm.tabs("new", url="file:///etc/passwd")

    def test_wait_for_text_to_appear_and_disappear(self):
        self.open("/slow")
        started = time.monotonic()
        self.bm.wait(text="Report ready", timeout=5)
        self.assertGreater(time.monotonic() - started, 0.3)
        self.open("/vanish")
        self.bm.wait(text="Please wait", gone=True, timeout=5)

    def test_wait_for_selector(self):
        self.open("/slow")
        self.bm.wait(selector="#s", timeout=3)

    def test_wait_times_out_with_a_clear_message(self):
        self.open("/")
        with self.assertRaisesRegex(ActionError, "Timed out after 1s waiting for text 'Never' to appear"):
            self.bm.wait(text="Never", timeout=1)

    def test_emergency_stop_interrupts_a_long_wait(self):
        self.open("/")
        threading.Timer(0.5, self.stop_flag.trigger, args=["test stop"]).start()
        started = time.monotonic()
        try:
            with self.assertRaises(EmergencyStopError):
                self.bm.wait(text="Never", timeout=60)
            self.assertLess(time.monotonic() - started, 3)
        finally:
            self.stop_flag.reset()
            time.sleep(0.4)                                              # let the abandoned wait notice and finish
        self.open("/")                                                   # the browser is still usable afterwards


class DownloadTests(BrowserCase):
    def test_download_is_saved_inside_the_download_folder_only(self):
        self.open("/download")
        r = self.bm.click(self.bm.resolve({"text": "Download report"}, "text"), download=True)
        path = Path(r["downloaded"])
        self.assertEqual((path.parent, path.read_text(), r["bytes"]), (self.tmp / "dl", "the report contents", 19))
        again = self.bm.click(self.bm.resolve({"text": "Download report"}, "text"), download=True)
        self.assertNotEqual(again["downloaded"], r["downloaded"])        # never overwrites

    def test_path_traversal_in_the_suggested_name_is_neutralised(self):
        self.open("/download")
        r = self.bm.click(self.bm.resolve({"text": "Download sneaky"}, "text"), download=True)
        self.assertEqual(Path(r["downloaded"]).parent, self.tmp / "dl")
        name = Path(r["downloaded"]).name
        self.assertNotIn("/", name)                                       # Chromium already neutralises the slashes
        self.assertTrue(name.endswith("escape.txt"))
        self.assertFalse((self.tmp / "escape.txt").exists())
        self.assertFalse((self.tmp.parent / "escape.txt").exists())

    def test_executables_are_never_saved(self):
        self.open("/download")
        before = set((self.tmp / "dl").glob("*"))
        with self.assertRaisesRegex(ActionError, "Blocked the download of 'evil.exe'"):
            self.bm.click(self.bm.resolve({"text": "Download tool"}, "text"), download=True)
        self.assertEqual(set((self.tmp / "dl").glob("*")), before)


class LifecycleTests(BrowserCase):
    def test_calls_from_many_threads_all_work(self):
        self.open("/")
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda i: self.bm.observe().title, range(16)))
        self.assertEqual(set(results), {"Operator Test Site"})

    def test_close_discards_the_session_and_it_restarts_lazily(self):
        bm = BrowserManager(UrlPolicy(allow_private=True), self.tmp / "dl2", self.tmp / "s2", headless=True, timeout=8.0)
        self.assertFalse(bm.is_open)
        bm.goto(self.site.url + "/")
        self.assertTrue(bm.is_open)
        self.assertEqual(bm.close(), {"closed": True})
        self.assertFalse(bm.is_open)
        self.assertEqual(bm.close(), {"closed": False})                  # idempotent
        bm.goto(self.site.url + "/next")                                 # a fresh session starts on demand
        self.assertEqual(bm.observe().title, "Second page")
        bm.close()

    def test_sessions_are_private_and_start_clean(self):
        bm = BrowserManager(UrlPolicy(allow_private=True), self.tmp / "dl3", self.tmp / "s3", headless=True, timeout=8.0)
        bm.goto(self.site.url + "/")
        bm._run(lambda s: s.page.evaluate("document.cookie = 'session=abc'; localStorage.setItem('k', 'v')"))
        bm.close()
        bm.goto(self.site.url + "/")
        self.assertEqual(bm._run(lambda s: s.page.evaluate("[document.cookie, localStorage.getItem('k')]")), ["", None])
        bm.close()

    def test_a_browser_closed_from_outside_is_reported_and_recovered(self):
        bm = BrowserManager(UrlPolicy(allow_private=True), self.tmp / "dl4", self.tmp / "s4", headless=True, timeout=8.0)
        bm.goto(self.site.url + "/")
        bm._run(lambda s: s.browser.close())
        with self.assertRaises(ActionError):
            bm.observe()
        bm.goto(self.site.url + "/next")                                  # next call starts a new browser
        self.assertEqual(bm.observe().title, "Second page")
        bm.close()

    def test_contains_text(self):
        self.open("/")
        self.assertTrue(self.bm.contains_text("hello OPERATOR"))
        self.assertFalse(self.bm.contains_text("HIDDEN-DISPLAY"))


if __name__ == "__main__":
    unittest.main()
