import tempfile
import unittest
from pathlib import Path

from adapters.base import DisplayInfo
from adapters.mock import MockBackend
from core.errors import BackendError
from perception.screenshot import ScreenshotService


class ScreenshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_retina_scaling_round_trip(self):
        backend = MockBackend(width=1440, height=900, scale=2.0)
        shot = ScreenshotService(backend, Path(self.tmp.name)).capture()
        self.assertEqual(shot.image.size, (2880, 1800))
        self.assertEqual(shot.scale_x, 2.0)
        self.assertEqual(shot.pixel_to_logical(1000, 600), (500, 300))
        self.assertEqual(shot.logical_to_pixel(500, 300), (1000, 600))

    def test_non_retina_and_fractional_scale(self):
        for scale in (1.0, 1.5, 2.0):
            with self.subTest(scale=scale):
                shot = ScreenshotService(MockBackend(1000, 800, scale), Path(self.tmp.name)).capture()
                x, y = shot.pixel_to_logical(*shot.logical_to_pixel(321, 123))
                self.assertEqual((x, y), (321, 123))

    def test_offset_secondary_display(self):
        displays = [DisplayInfo(0, 0, 0, 1000, 800, 2.0, True),
                    DisplayInfo(1, 1000, -200, 800, 600, 1.0)]
        svc = ScreenshotService(MockBackend(displays=displays), Path(self.tmp.name))
        shot = svc.capture(display_index=1)
        self.assertEqual(shot.image.size, (800, 600))
        self.assertEqual(shot.pixel_to_logical(0, 0), (1000, -200))

    def test_save_and_label_sanitised(self):
        shot = ScreenshotService(MockBackend(), Path(self.tmp.name)).capture(save=True, label="../evil name")
        self.assertTrue(shot.path.exists())
        self.assertEqual(shot.path.parent, Path(self.tmp.name))
        self.assertTrue(shot.path.name.endswith("evil_name.png"))

    def test_unsaved_capture_writes_nothing(self):
        ScreenshotService(MockBackend(), Path(self.tmp.name)).capture()
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_bad_display_index(self):
        with self.assertRaises(BackendError):
            ScreenshotService(MockBackend(), Path(self.tmp.name)).capture(display_index=5)


if __name__ == "__main__":
    unittest.main()
