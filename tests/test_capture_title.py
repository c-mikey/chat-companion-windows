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


class CaptureTitleTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        clock = patch.object(capture.time, "perf_counter", side_effect=lambda: self.now)
        self.addCleanup(clock.stop)
        clock.start()
        wgc = SimpleNamespace(WindowsCapture=Mock())
        with patch.dict(sys.modules, {"windows_capture": wgc}):
            self.capture = capture.Capture(1)

        # The pane begins at (100, 12). Separators follow the notice and messages.
        self.frame = np.full((360, 640, 4), 190, dtype=np.uint8)
        self.frame[:12, :, :3] = 175
        self.frame[:, :100, :3] = 175
        self.frame[96, 100:, :3] = 150
        self.frame[276, 100:, :3] = 150
        self.frame[32:40, 125:142, :3] = 25

    def arrive(self, frame, now):
        self.now = now
        self.capture.on_frame_arrived(SimpleNamespace(frame_buffer=frame), None)

    def settled(self, now):
        self.now = now
        return self.capture.settled()

    def test_title_only_change_enqueues_identical_message_pane(self):
        self.arrive(self.frame, 0.0)
        np.testing.assert_array_equal(self.settled(0.30), self.frame[:, :, :3])

        next_chat = self.frame.copy()
        next_chat[32:44, 136:154, :3] = 45
        self.arrive(next_chat, 0.32)
        np.testing.assert_array_equal(self.settled(0.60), next_chat[:, :, :3])

    def test_title_correction_supersedes_pending_frame_after_messages_stop(self):
        self.arrive(self.frame, 0.0)
        np.testing.assert_array_equal(self.settled(0.30), self.frame[:, :, :3])

        blank_title = self.frame.copy()
        blank_title[32:40, 125:142, :3] = 190
        blank_title[140:170, 160:220, :3] = 240
        self.arrive(blank_title, 0.32)

        corrected_title = blank_title.copy()
        corrected_title[32:42, 125:154, :3] = 45
        self.arrive(corrected_title, 0.51)
        self.assertIsNone(self.settled(0.60))
        np.testing.assert_array_equal(self.settled(0.80), corrected_title[:, :, :3])

    def test_notice_toolbar_and_caret_do_not_enqueue_or_delay(self):
        self.arrive(self.frame, 0.0)
        animated = self.frame.copy()
        animated[79:87, 130:220, :3] = 50
        animated[32:44, 583:620, :3] = 120
        animated[308:324, 120, :3] = 25
        self.arrive(animated, 0.20)
        np.testing.assert_array_equal(self.settled(0.30), animated[:, :, :3])

        self.arrive(self.frame, 0.31)
        self.assertIsNone(self.settled(0.60))


if __name__ == "__main__":
    unittest.main()
