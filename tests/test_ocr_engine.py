import unittest
from unittest import mock

from adapters.mock import MockBackend
from core.errors import BackendError
from perception.ocr_engine import (
    AppleVisionEngine, TesseractEngine, TextLine, TextWord, create_ocr_engine,
)
from tests.helpers import NEEDS_TESSERACT


def tl(*texts):
    return TextLine(tuple(TextWord(t, (i * 20, 0, 18, 10), 90.0) for i, t in enumerate(texts)))


class FactoryTests(unittest.TestCase):
    def test_unknown_engine(self):
        with self.assertRaises(BackendError):
            create_ocr_engine("magic")

    def test_missing_tesseract_gives_install_hint(self):
        with mock.patch("perception.ocr_engine.shutil.which", return_value=None), \
                mock.patch("perception.ocr_engine.sys.platform", "linux"):
            with self.assertRaisesRegex(BackendError, "brew install tesseract"):
                create_ocr_engine("auto")
            with self.assertRaises(BackendError):
                create_ocr_engine("tesseract")

    def test_vision_refuses_non_macos(self):
        with mock.patch("perception.ocr_engine.sys.platform", "linux"):
            with self.assertRaisesRegex(BackendError, "only works on macOS"):
                AppleVisionEngine()

    def test_auto_prefers_tesseract_when_installed(self):
        with mock.patch("perception.ocr_engine.shutil.which", return_value="/usr/bin/tesseract"):
            self.assertEqual(create_ocr_engine("auto").name, "tesseract")


class NoiseFilterTests(unittest.TestCase):
    def engine(self, lines):
        eng = TesseractEngine.__new__(TesseractEngine)       # skip __init__ (needs the binary)
        eng._run = lambda image, psm: lines
        return eng

    def test_punctuation_noise_dropped_when_real_words_exist(self):
        out = self.engine([tl("|", "Save", ".")])._recognize_crop(None)
        self.assertEqual([w.text for ln in out for w in ln.words], ["Save"])

    def test_symbol_only_labels_survive(self):
        out = self.engine([tl("+")])._recognize_crop(None)
        self.assertEqual([w.text for ln in out for w in ln.words], ["+"])

    def test_noise_only_lines_removed_entirely(self):
        out = self.engine([tl("|"), tl("Open")])._recognize_crop(None)
        self.assertEqual([ln.text for ln in out], ["Open"])


@NEEDS_TESSERACT
class RealRegionTests(unittest.TestCase):
    def test_region_results_are_in_full_image_coordinates(self):
        b = MockBackend(1440, 900, 2.0); b.fill_screen((236, 236, 236))
        b.draw_button("Continue", 600, 500, 150, 40)
        img = b.capture()
        lines = TesseractEngine().recognize_region(img, (1200, 1000, 300, 80), padding=-6)
        self.assertEqual([ln.text for ln in lines], ["Continue"])
        x, y, w, h = lines[0].bbox
        self.assertTrue(1200 <= x and x + w <= 1500 and 1000 <= y and y + h <= 1080, lines[0].bbox)

    def test_region_outside_image_is_empty_not_an_error(self):
        img = MockBackend(400, 300, 1.0).capture()
        self.assertEqual(TesseractEngine().recognize_region(img, (5000, 5000, 100, 100)), [])

    def test_low_confidence_words_are_dropped(self):
        b = MockBackend(800, 600, 1.0); b.fill_screen((236, 236, 236)); b.draw_text("Hello world", 50, 50, 28)
        img = b.capture()
        self.assertEqual(len(TesseractEngine(min_confidence=0).recognize(img)), 1)
        self.assertEqual(TesseractEngine(min_confidence=101).recognize(img), [])


if __name__ == "__main__":
    unittest.main()
