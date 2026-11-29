import tempfile
import unittest
from pathlib import Path

from adapters.accessibility import StaticAccessibilityProvider
from adapters.mock import MockBackend
from core.errors import ActionError
from perception.annotate import annotate
from perception.elements import UIElement
from perception.ocr_engine import TesseractEngine
from perception.screen_analyzer import ScreenAnalyzer
from perception.screenshot import ScreenshotService
from tests.helpers import NEEDS_TESSERACT, FakeOCR, draw_dialog, draw_login_screen


def make_analyzer(backend, ocr_factory=None, accessibility=None):
    tmp = tempfile.mkdtemp()
    return ScreenAnalyzer(ScreenshotService(backend, Path(tmp)), ocr_factory or (lambda: TesseractEngine()),
                          accessibility=accessibility)


@NEEDS_TESSERACT
class RealOcrScreenTests(unittest.TestCase):
    """Real Tesseract + OpenCV on a synthetic login screen (analysed once, shared)."""

    @classmethod
    def setUpClass(cls):
        cls.backend = MockBackend(1440, 900, 2.0)
        draw_login_screen(cls.backend)
        cls.an = make_analyzer(cls.backend)
        cls.analysis = cls.an.analyze()

    def find(self, q, **kw):
        return self.an.find_text(q, analysis=self.analysis, **kw)

    def test_plain_text_is_found_with_logical_coordinates(self):
        (m,) = self.find("Remember me")
        self.assertEqual(m.kind, "text")
        x, y, w, h = m.bbox
        self.assertTrue(85 <= x <= 100 and 285 <= y <= 300 and 100 <= w <= 130, m.bbox)

    def test_white_text_on_coloured_buttons_is_found_for_every_colour(self):
        expected = {"Sign in": (60, 340, 120, 40), "Cancel": (200, 340, 120, 40),
                    "Delete account": (340, 340, 160, 40)}
        for label, rect in expected.items():
            with self.subTest(label=label):
                (m,) = self.find(label)
                self.assertEqual(m.kind, "button")
                self.assertLessEqual(max(abs(a - b) for a, b in zip(m.bbox, rect)), 3)

    def test_click_target_is_button_center_not_the_text(self):
        (m,) = self.find("Cancel")
        self.assertEqual(m.center, (260, 360))

    def test_fuzzy_and_case_insensitive(self):
        self.assertEqual(len(self.find("usernme")), 1)
        self.assertEqual(self.find("usernme", exact=True), [])
        self.assertEqual(len(self.find("SIGN IN")), 1)

    def test_missing_text(self):
        self.assertEqual(self.find("Quit"), [])

    def test_field_labels_come_from_nearby_captions(self):
        fields = sorted(self.analysis.by_kind("text_field"), key=lambda e: e.bbox[1])
        self.assertEqual([f.label for f in fields], ["Username", "Password"])

    def test_every_element_has_unique_id_and_logical_bbox_on_screen(self):
        ids = [e.id for e in self.analysis.elements]
        self.assertEqual(len(ids), len(set(ids)))
        for e in self.analysis.elements:
            self.assertTrue(0 <= e.bbox[0] < 1440 and 0 <= e.bbox[1] < 900, e)

    def test_no_phantom_icons(self):
        self.assertEqual(self.analysis.by_kind("icon"), [])

    def test_resolve_unique_ambiguous_and_missing(self):
        self.assertEqual(self.an.resolve_text("Cancel").center, (260, 360))
        with self.assertRaisesRegex(ActionError, "not found"):
            self.an.resolve_text("Quit")

    def test_region_filter(self):
        self.assertEqual(len(self.find("Cancel", region=(0, 300, 720, 150))), 1)
        self.assertEqual(self.find("Cancel", region=(0, 0, 720, 200)), [])

    def test_cache_hit_on_identical_pixels_miss_on_change(self):
        again = self.an.analyze()
        self.assertIn("cached", again.notes)
        self.assertEqual(again.duration_ms, 0.0)
        other = MockBackend(1440, 900, 2.0); draw_login_screen(other); other.draw_text("Extra", 600, 600, 20)
        self.assertNotIn("cached", make_analyzer(other).analyze().notes)

    def test_annotate_boxes_every_element(self):
        img = annotate(self.analysis, self.find("Cancel"))
        self.assertEqual(img.size, self.analysis.screenshot.image.size)
        # the highlighted match is drawn in magenta around the Cancel button (pixels: 400,680..)
        self.assertEqual(img.getpixel((400, 682)), (230, 0, 200))

    def test_loading_hint_and_dialog_absent_on_plain_form(self):
        self.assertIsNone(self.an.loading_hint(self.analysis))
        self.assertIsNone(self.an.find_dialog(self.analysis))

    def test_ambiguous_matches_refuse_to_guess_and_nth_chooses(self):
        b = MockBackend(1440, 900, 2.0); b.fill_screen((236, 236, 236))
        b.draw_button("Save", 100, 100, 120, 40); b.draw_button("Save", 400, 100, 120, 40)
        b.draw_button("Delete", 100, 300, 120, 40, fill=(200, 40, 40))
        an = make_analyzer(b)
        with self.assertRaisesRegex(ActionError, "2 matches .*nth"):
            an.resolve_text("Save")
        self.assertEqual(an.resolve_text("Save", nth=1).center, (160, 120))   # reading order
        self.assertEqual(an.resolve_text("Save", nth=2).center, (460, 120))
        with self.assertRaisesRegex(ActionError, "out of range"):
            an.resolve_text("Save", nth=3)
        self.assertEqual(an.resolve_text("Delete").center, (160, 320))        # unambiguous needs no nth

    def test_dialog_detection(self):
        b = MockBackend(1440, 900, 2.0); draw_dialog(b)
        an = make_analyzer(b)
        d = an.find_dialog(an.analyze())
        self.assertIsNotNone(d)
        self.assertLessEqual(max(abs(a - c) for a, c in zip(d.bbox, (520, 300, 400, 240))), 4)
        self.assertEqual(set(d.buttons), {"Cancel", "Continue"})
        self.assertIn("Unsaved", d.text)

    def test_dark_mode_plain_text_and_buttons(self):
        for bg, fg in [((30, 30, 34), (235, 235, 235)), ((60, 60, 66), (200, 200, 205))]:
            b = MockBackend(1440, 900, 2.0); draw_login_screen(b, background=bg)
            for i, t in enumerate(["File Edit View Window Help", "Network"]):
                b.draw_text(t, 600, 40 + i * 60, 18, fill=fg)
            an = make_analyzer(b)
            with self.subTest(bg=bg):
                self.assertEqual(len(an.find_text("Network")), 1)
                self.assertEqual(an.resolve_text("Cancel").center, (260, 360))

    def test_loading_hint(self):
        b = MockBackend(1440, 900, 2.0); b.fill_screen((236, 236, 236))
        b.draw_text("Please wait while we connect", 100, 100, 24)
        an = make_analyzer(b)
        self.assertEqual(an.loading_hint(an.analyze()), "please wait")


class LayeringTests(unittest.TestCase):
    """Resolution order and graceful degradation, with a fake OCR (fast, deterministic)."""

    def setUp(self):
        self.b = MockBackend(1440, 900, 2.0)
        self.ax_button = UIElement("ax1", "button", "Save", (100, 100, 80, 30), "accessibility", 0.95, None, "AXButton")

    def test_accessibility_match_wins_and_is_not_second_guessed_by_ocr(self):
        ocr = FakeOCR([("Save", (900, 900, 40, 20))])
        an = make_analyzer(self.b, lambda: ocr, StaticAccessibilityProvider([self.ax_button]))
        (m,) = an.find_text("Save")
        self.assertEqual((m.source, m.center), ("accessibility", (140, 115)))

    def test_ocr_used_when_accessibility_has_no_match(self):
        ocr = FakeOCR([("Cancel", (200, 400, 40, 20))])
        an = make_analyzer(self.b, lambda: ocr, StaticAccessibilityProvider([self.ax_button]))
        (m,) = an.find_text("Cancel")
        self.assertEqual(m.source, "ocr")

    def test_accessibility_failure_falls_back_to_ocr(self):
        class Broken(StaticAccessibilityProvider):
            def elements(self, display):
                raise RuntimeError("AX exploded")
        ocr = FakeOCR([("Cancel", (200, 400, 40, 20))])
        an = make_analyzer(self.b, lambda: ocr, Broken([]))
        analysis = an.analyze()
        self.assertTrue(any("AX exploded" in n for n in analysis.notes))
        self.assertEqual(len(an.find_text("Cancel", analysis=analysis)), 1)

    def test_unavailable_accessibility_is_noted_not_fatal(self):
        class Off(StaticAccessibilityProvider):
            def available(self):
                return False
        an = make_analyzer(self.b, lambda: FakeOCR(), Off([]))
        analysis = an.analyze()
        self.assertNotIn("accessibility", analysis.sources)
        self.assertTrue(any("not available" in n for n in analysis.notes))

    def test_ocr_engine_is_created_lazily(self):
        made = []
        an = make_analyzer(self.b, lambda: made.append(1) or FakeOCR())
        self.assertEqual(made, [])
        an.analyze()
        an.analyze()
        self.assertEqual(made, [1])

    def test_ax_label_never_exposes_text_field_values(self):
        field = UIElement("ax2", "text_field", "", (10, 10, 200, 30), "accessibility", 0.95, None, "AXTextField")
        an = make_analyzer(self.b, lambda: FakeOCR(), StaticAccessibilityProvider([field]))
        self.assertEqual(an.find_text("hunter2"), [])


if __name__ == "__main__":
    unittest.main()
