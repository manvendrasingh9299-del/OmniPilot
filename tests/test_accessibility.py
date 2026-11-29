import time
import unittest

from adapters.accessibility import (
    MacAccessibilityProvider, StaticAccessibilityProvider, convert_node, walk,
)
from adapters.base import DisplayInfo

DISPLAY = DisplayInfo(0, 0, 0, 1440, 900, 2.0, True)


def node(role, title="", x=10, y=10, w=100, h=30, **extra):
    return {"role": role, "title": title, "position": (x, y), "size": (w, h), **extra}


class ConvertTests(unittest.TestCase):
    def test_button(self):
        e = convert_node(node("AXButton", "Save", enabled=True), "ax1", DISPLAY)
        self.assertEqual((e.kind, e.label, e.bbox, e.source, e.enabled), ("button", "Save", (10, 10, 100, 30), "accessibility", True))
        self.assertEqual(e.center, (60, 25))

    def test_label_fallbacks(self):
        self.assertEqual(convert_node(node("AXButton", "", description="Close"), "a", DISPLAY).label, "Close")
        self.assertEqual(convert_node(node("AXTextField", "", placeholder="Search"), "a", DISPLAY).label, "Search")
        self.assertEqual(convert_node(node("AXStaticText", "", value="Hello"), "a", DISPLAY).label, "Hello")

    def test_text_field_values_are_never_read(self):
        for role in ("AXTextField", "AXTextArea", "AXSecureTextField", "AXComboBox", "AXSearchField"):
            e = convert_node(node(role, "", value="hunter2-secret"), "a", DISPLAY)
            self.assertEqual(e.label, "", role)

    def test_skips_unusable_nodes(self):
        self.assertIsNone(convert_node(node("AXGroup", "x"), "a", DISPLAY))            # unmapped role
        self.assertIsNone(convert_node(node("AXButton", "x", w=0), "a", DISPLAY))      # no size
        self.assertIsNone(convert_node(node("AXButton", "x", x=5000), "a", DISPLAY))   # off-screen
        self.assertIsNone(convert_node({"role": "AXButton", "title": "x"}, "a", DISPLAY))  # no geometry
        self.assertIsNone(convert_node(node("AXStaticText", ""), "a", DISPLAY))        # unlabeled non-interactive
        self.assertIsNotNone(convert_node(node("AXButton", ""), "a", DISPLAY))         # unlabeled but interactive


class FakeClient:
    def __init__(self, tree):
        self.tree = tree          # {id: (attrs, [child ids])}
        self.calls = 0

    def frontmost_root(self):
        return 0 if self.tree else None

    def children(self, n):
        return self.tree[n][1]

    def attributes(self, n):
        self.calls += 1
        return self.tree[n][0]


class WalkTests(unittest.TestCase):
    def tree(self):
        return {0: (node("AXWindow", "Main", w=800, h=600), [1, 2]),
                1: (node("AXButton", "OK"), [3]),
                2: (node("AXTextField", "", placeholder="Name", y=60), []),
                3: (node("AXStaticText", "", value="deep"), [])}

    def test_walk_collects_visible_elements_in_bfs_order(self):
        els = walk(FakeClient(self.tree()), DISPLAY)
        self.assertEqual([e.label for e in els], ["Main", "OK", "Name", "deep"])
        self.assertEqual([e.id for e in els], ["ax1", "ax2", "ax3", "ax4"])

    def test_depth_and_element_limits(self):
        self.assertEqual(len(walk(FakeClient(self.tree()), DISPLAY, max_depth=1)), 3)
        self.assertEqual(len(walk(FakeClient(self.tree()), DISPLAY, max_elements=2)), 2)

    def test_time_budget_bounds_slow_trees(self):
        class Slow(FakeClient):
            def attributes(self, n):
                time.sleep(0.05)
                return super().attributes(n)
        client = Slow({i: (node("AXButton", f"b{i}"), [i + 1]) for i in range(200)})
        started = time.monotonic()
        walk(client, DISPLAY, max_depth=500, time_budget=0.3)
        self.assertLess(time.monotonic() - started, 1.5)

    def test_no_frontmost_app(self):
        self.assertEqual(walk(FakeClient({}), DISPLAY), [])

    def test_provider_wrappers(self):
        self.assertEqual(len(MacAccessibilityProvider(FakeClient(self.tree())).elements(DISPLAY)), 4)
        self.assertTrue(MacAccessibilityProvider(FakeClient(self.tree())).available())
        self.assertEqual(StaticAccessibilityProvider([]).elements(DISPLAY), [])


if __name__ == "__main__":
    unittest.main()
