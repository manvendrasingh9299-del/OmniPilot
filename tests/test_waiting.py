import threading
import time
import unittest

from PIL import Image

from adapters.mock import MockBackend
from core.errors import EmergencyStopError
from perception.waiting import screens_differ, wait_until_stable
from security.emergency_stop import EmergencyStop


class ChangeTests(unittest.TestCase):
    def test_identical_images(self):
        a = Image.new("RGB", (1000, 600), (200, 200, 200))
        self.assertFalse(screens_differ(a, a.copy()))

    def test_small_dialog_is_a_change(self):
        a = Image.new("RGB", (2880, 1800), (200, 200, 200))
        b = a.copy(); b.paste((30, 30, 30), (1000, 700, 1400, 1000))     # ~2% of the screen
        self.assertTrue(screens_differ(a, b))

    def test_tiny_noise_is_not_a_change(self):
        a = Image.new("RGB", (1000, 600), (200, 200, 200))
        b = a.copy(); b.putpixel((10, 10), (0, 0, 0))
        self.assertFalse(screens_differ(a, b))

    def test_size_change_counts(self):
        self.assertTrue(screens_differ(Image.new("RGB", (10, 10)), Image.new("RGB", (20, 20))))


class StableTests(unittest.TestCase):
    def test_static_screen_is_stable_quickly(self):
        b = MockBackend(800, 600, 1.0)
        r = wait_until_stable(lambda: b.capture(), stable_for=0.3, timeout=5, poll=0.05)
        self.assertTrue(r.stable)
        self.assertLess(r.elapsed, 2)

    def test_waits_for_animation_to_finish(self):
        b = MockBackend(800, 600, 1.0)
        stop_at = time.monotonic() + 0.8
        def animate():
            i = 0
            while time.monotonic() < stop_at:
                b.draw_panel(100 + (i % 5) * 60, 100, 200, 200, fill=(i * 40 % 255, 50, 50)); i += 1
                time.sleep(0.05)
        t = threading.Thread(target=animate); t.start()
        r = wait_until_stable(lambda: b.capture(), stable_for=0.4, timeout=10, poll=0.05)
        t.join()
        self.assertTrue(r.stable)
        self.assertGreaterEqual(r.elapsed, 0.7)        # it really waited for the animation

    def test_times_out_if_never_stable(self):
        b = MockBackend(800, 600, 1.0)
        n = {"i": 0}
        def capture():
            n["i"] += 1
            b.fill_screen((n["i"] * 37 % 255, 80, 80))
            return b.capture()
        r = wait_until_stable(capture, stable_for=1.0, timeout=0.5, poll=0.05)
        self.assertFalse(r.stable)

    def test_emergency_stop_interrupts(self):
        b = MockBackend(800, 600, 1.0)
        stop = EmergencyStop()
        threading.Timer(0.2, stop.trigger, args=["x"]).start()
        started = time.monotonic()
        with self.assertRaises(EmergencyStopError):
            wait_until_stable(lambda: b.capture(), stable_for=30, timeout=60, poll=0.05, stop=stop)
        self.assertLess(time.monotonic() - started, 2)


if __name__ == "__main__":
    unittest.main()
