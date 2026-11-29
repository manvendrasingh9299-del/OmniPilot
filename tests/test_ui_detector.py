import unittest

from adapters.mock import MockBackend
from perception.elements import rect_iou
from perception.ui_detector import UIDetector
from tests.helpers import draw_login_screen


class DetectorTests(unittest.TestCase):
    EXPECT = {  # logical rect -> expected kind
        (60, 145, 320, 36): "text_field", (60, 225, 320, 36): "text_field",
        (60, 290, 18, 18): "checkbox", (60, 340, 120, 40): "button",
        (200, 340, 120, 40): "button", (340, 340, 160, 40): "button",
    }

    def detect(self, scale, dark=False):
        b = MockBackend(1440, 900, scale)
        draw_login_screen(b, background=(30, 30, 34) if dark else (236, 236, 236))
        return UIDetector().detect(b.capture(), scale)

    def check(self, scale, dark=False):
        shapes = self.detect(scale, dark)
        for rect, kind in self.EXPECT.items():
            px = tuple(round(v * scale) for v in rect)
            best = max(shapes, key=lambda s: rect_iou(s.bbox_px, px))
            with self.subTest(scale=scale, dark=dark, rect=rect):
                self.assertGreaterEqual(rect_iou(best.bbox_px, px), 0.7)
                self.assertEqual(best.kind, kind)

    def test_light_theme_scale_1_and_2(self):
        self.check(1.0)
        self.check(2.0)

    def test_dark_background(self):
        self.check(2.0, dark=True)

    def test_no_phantom_shapes_from_text(self):
        # Only the six real controls: letters inside buttons must not become "icons"
        shapes = self.detect(2.0)
        big = [s for s in shapes if s.kind != "icon"]
        self.assertEqual(len(big), 6)

    def test_blank_screen_has_no_shapes(self):
        b = MockBackend(800, 600, 1.0)
        self.assertEqual(UIDetector().detect(b.capture(), 1.0), [])

    def test_sorted_reading_order(self):
        shapes = self.detect(2.0)
        keys = [(s.bbox_px[1], s.bbox_px[0]) for s in shapes]
        self.assertEqual(keys, sorted(keys))

    def test_max_shapes_cap(self):
        b = MockBackend(1000, 800, 1.0); b.fill_screen((236, 236, 236))
        for i in range(8):
            for j in range(10):
                b.draw_button("x", 10 + i * 100, 10 + j * 60, 80, 40)
        self.assertLessEqual(len(UIDetector(max_shapes=20).detect(b.capture(), 1.0)), 20)


if __name__ == "__main__":
    unittest.main()
