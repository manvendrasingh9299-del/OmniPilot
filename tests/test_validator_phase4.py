import tempfile
import unittest
from pathlib import Path

from core.actions import Action
from security.action_validator import ActionValidator, Decision
from security.permissions import PermissionPolicy


def act(**spec):
    return Action.from_dict(spec)


class BrowserRuleTests(unittest.TestCase):
    def v(self, **policy):
        return ActionValidator(PermissionPolicy.build(**policy))

    def test_url_rules_apply_to_goto_and_new_tabs(self):
        v = self.v(browser_allowed_domains=["example.com"])
        for spec in ({"type": "browser_goto", "url": "https://other.org/"}, {"type": "browser_tabs", "action": "new", "url": "https://other.org/"},
                     {"type": "browser_goto", "url": "file:///etc/passwd"}):
            r = v.validate(act(**spec))
            self.assertEqual((r.decision, r.category), (Decision.DENY, "url_policy"), spec)
        self.assertIs(v.validate(act(type="browser_goto", url="https://www.example.com/a")).decision, Decision.ALLOW)
        self.assertIs(v.validate(act(type="browser_tabs", action="new")).decision, Decision.ALLOW)

    def test_secret_fields_are_denied_but_ordinary_fields_are_not(self):
        v = self.v()
        fill = act(type="browser_fill", label="x", text="y")
        for kind in ("password", "payment"):
            r = v.validate(fill, None, "Password", kind)
            self.assertEqual((r.decision, r.category), (Decision.DENY, "secret_field"))
        self.assertIs(v.validate(fill, None, "Username", "text_field").decision, Decision.ALLOW)

    def test_clicks_and_enter_are_judged_by_the_resolved_label(self):
        v = self.v()
        click = act(type="browser_click", text="Go")
        self.assertIs(v.validate(click, None, "Go").decision, Decision.ALLOW)
        for label in ("submit Go", "Buy now", "Delete account", "submit form Search"):
            self.assertIs(v.validate(click, None, label).decision, Decision.NEEDS_APPROVAL, label)
        enter = act(type="browser_press", key="Enter")
        self.assertIs(v.validate(enter, None, "").decision, Decision.ALLOW)
        self.assertIs(v.validate(enter, None, "submit form Quantity").decision, Decision.NEEDS_APPROVAL)
        self.assertIs(v.validate(act(type="browser_press", key="Tab")).decision, Decision.ALLOW)

    def test_the_browser_allowlist_is_opt_in(self):
        for spec in ({"type": "browser_goto", "url": "https://example.com"}, {"type": "browser_read"}, {"type": "browser_close"}):
            r = self.v(allowed_apps=["Safari"]).validate(act(**spec))
            self.assertEqual((r.decision, r.category), (Decision.DENY, "browser_allowlist"), spec)
            self.assertIs(self.v(allowed_apps=["Safari", "browser"]).validate(act(**spec)).decision, Decision.ALLOW)
        self.assertIs(self.v().validate(act(type="browser_read")).decision, Decision.ALLOW)

    def test_declared_risk_still_forces_approval(self):
        r = self.v().validate(act(type="browser_goto", url="https://example.com", risk="purchase"))
        self.assertIs(r.decision, Decision.NEEDS_APPROVAL)

    def test_denies_beat_approvals(self):
        r = self.v(browser_allowed_domains=["example.com"]).validate(act(type="browser_goto", url="https://other.org", risk="purchase"))
        self.assertIs(r.decision, Decision.DENY)


class ActionShapeTests(unittest.TestCase):
    def test_browser_action_parameters(self):
        from core.errors import ActionValidationError
        good = [{"type": "browser_goto", "url": "https://example.com/a?b=1"}, {"type": "browser_click", "id": "b12"},
                {"type": "browser_click", "text": "Save", "nth": 2, "exact": True, "download": True},
                {"type": "browser_click", "selector": "#go"}, {"type": "browser_fill", "label": "Name", "text": ""},
                {"type": "browser_fill", "id": "b3", "text": "x", "sensitive": True}, {"type": "browser_press", "key": "Enter"},
                {"type": "browser_read", "selector": "h1", "max_chars": 500}, {"type": "browser_tabs", "action": "list"},
                {"type": "browser_tabs", "action": "switch", "index": 2}, {"type": "browser_tabs", "action": "new", "url": "https://a.b"},
                {"type": "browser_wait", "text": "Done", "gone": True, "timeout": 5}, {"type": "browser_wait", "selector": "#x"},
                {"type": "browser_back"}, {"type": "browser_screenshot", "label": "x"}, {"type": "browser_close"}]
        for spec in good:
            self.assertEqual(Action.from_dict(Action.from_dict(spec).to_dict()), Action.from_dict(spec))
        bad = [{"type": "browser_goto"}, {"type": "browser_goto", "url": "has space"}, {"type": "browser_goto", "url": "x" * 2001},
               {"type": "browser_click"}, {"type": "browser_click", "id": "b1", "text": "x"}, {"type": "browser_click", "id": "'; drop"},
               {"type": "browser_fill", "text": "x"}, {"type": "browser_fill", "label": "a", "id": "b1", "text": "x"},
               {"type": "browser_tabs", "action": "switch"}, {"type": "browser_tabs", "action": "explode"},
               {"type": "browser_tabs", "action": "list", "url": "https://a.b"}, {"type": "browser_read", "max_chars": 5},
               {"type": "browser_read", "max_chars": 99999}, {"type": "browser_wait"}, {"type": "browser_wait", "text": "a", "selector": "b"},
               {"type": "browser_wait", "text": "a", "timeout": 9999}, {"type": "browser_close", "x": 1}]
        for spec in bad:
            with self.subTest(spec=spec), self.assertRaises(ActionValidationError):
                Action.from_dict(spec)


class FileAndAppRuleTests(unittest.TestCase):
    def test_file_rules(self):
        root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        v = ActionValidator(PermissionPolicy.build(allowed_directories=[root]))
        self.assertIs(v.validate(act(type="list_dir", path=str(root))).decision, Decision.ALLOW)
        self.assertIs(v.validate(act(type="move_path", src=str(root / "a"), dst=str(root / "b"))).decision, Decision.ALLOW)
        for spec in ({"type": "list_dir", "path": "/etc"}, {"type": "move_path", "src": str(root / "a"), "dst": "/tmp/b"},
                     {"type": "make_folder", "path": str(root / ".." / "x")}):
            self.assertEqual(v.validate(act(**spec)).category, "path_policy", spec)
        self.assertEqual(v.validate(act(type="open_path", path=str(root / "x.sh"))).category, "executable")
        r = ActionValidator(PermissionPolicy.build()).validate(act(type="list_dir", path=str(root)))
        self.assertEqual((r.decision, r.category), (Decision.DENY, "path_policy"))

    def test_open_app_rule(self):
        v = ActionValidator(PermissionPolicy.build(allowed_apps=["Safari"]))
        self.assertIs(v.validate(act(type="open_app", name="safari")).decision, Decision.ALLOW)
        self.assertEqual(v.validate(act(type="open_app", name="Terminal")).category, "app_allowlist")
        self.assertIs(ActionValidator(PermissionPolicy.build()).validate(act(type="open_app", name="Terminal")).decision, Decision.ALLOW)


if __name__ == "__main__":
    unittest.main()
