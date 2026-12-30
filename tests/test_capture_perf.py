import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import capture


class CapturePerformanceTests(unittest.TestCase):
    def setUp(self):
        self.now = 1.0
        clock = patch.object(capture.time, "perf_counter", lambda: self.now)
        self.addCleanup(clock.stop)
        clock.start()
        wgc = SimpleNamespace(WindowsCapture=Mock())
        with patch.dict(sys.modules, {"windows_capture": wgc}):
            self.capture = capture.Capture(1)

    def frame(self, pane=(237, 237, 237)):
        frame = np.empty((360, 640, 3), dtype=np.uint8)
        frame[:] = pane
        frame[:12, :, :] = 85
        frame[:, :100, :] = 85
        frame[96, 100:, :] = 120
        frame[276, 100:, :] = 120
        return frame

    def arrive(self, frame, now):
        self.now = now
        bgra = np.empty((*frame.shape[:2], 4), dtype=np.uint8)
        bgra[:, :, :3] = frame[:, :, ::-1]
        self.capture.on_frame_arrived(SimpleNamespace(frame_buffer=bgra), None)

    def wait_for_settle(self):
        def wait(_condition, seconds):
            self.now += seconds

        with patch.object(capture.threading.Condition, "wait", autospec=True, side_effect=wait):
            self.capture.wait_for_settle()

    def test_layout_retains_dark_and_light_separators_and_color_thresholds(self):
        for pane, edge_offset in (((237, 236, 235), -2), ((27, 29, 28), 2)):
            with self.subTest(pane=pane):
                frame = self.frame(pane)
                frame[12:, 100, :] = np.asarray(pane) + edge_offset
                frame[12:, 99, :] = np.asarray(pane) + (edge_offset, edge_offset, 3 * edge_offset // 2)
                frame[[96, 276], 100, :] = 120
                frame[170, 100:370, :] = 8
                frame[170, 370:, :] = 247
                x0, y0, x1, y1, bg, y_pane = capture.chat_area(frame)
                self.assertEqual((x0, y0, x1, y1, y_pane), (100, 96, 640, 276, 12))
                np.testing.assert_array_equal(bg, pane)

    def test_wait_wakes_at_settle_deadline_without_an_extra_poll(self):
        settled = self.frame()
        self.arrive(settled, 1.0)
        self.now = 1.23
        self.assertIsNone(self.capture.settled())
        self.wait_for_settle()

        self.assertAlmostEqual(self.now, 1.25)
        np.testing.assert_array_equal(self.capture.settled(), settled)
        self.assertIsNone(self.capture.settled())

    def test_continuous_changes_keep_latest_frame_at_max_wait(self):
        settled = self.frame()
        for i in range(1, 10):
            current = settled.copy()
            current[150:155, 150:200] = i
            self.arrive(current, 1.0 + (i - 1) * 0.12)
            self.assertIsNone(self.capture.settled())
        self.now = 1.98
        self.wait_for_settle()
        self.assertAlmostEqual(self.now, 2.0)
        np.testing.assert_array_equal(self.capture.settled(), current)
        self.assertIsNone(self.capture.settled())


if __name__ == "__main__":
    unittest.main()
