"""用合成窗口状态验证采集和填入不会还原聊天窗口。"""
import unittest
from queue import SimpleQueue
from threading import Event
from unittest.mock import Mock, patch

import numpy as np

from app import fill, window_track, worker


class MinimizedWindowTests(unittest.TestCase):
    def test_start_minimized_then_restore_twice_preserves_seen_messages(self):
        enabled, q = Event(), SimpleQueue()
        enabled.set()
        frame = np.full((100, 160, 3), 230, np.uint8)
        old = ("her", None, "第一条", 1)
        new = ("her", None, "今天下午在图书馆见", 2)
        first, second = Mock(), Mock()
        for cap in (first, second):
            cap.alive.return_value = True
            cap.settled.return_value = frame
        with (patch.object(window_track, "u32") as windows,
              patch.object(worker, "Capture", side_effect=[first, second]) as capture,
              patch.object(worker.time, "sleep") as sleep,
              patch.object(worker, "chat_area", return_value=(0, 40, 160, 90, [240]*3, 0)),
              patch.object(worker.moments, "find_moments_nav_bar", return_value=None),
              patch.object(worker.settings, "chat_aliases", return_value={}),
              patch.object(worker, "read_title", return_value="合成窗口"),
              patch("app.ocr._engine"), patch.object(worker.Reader, "read", side_effect=[[old], [old, new]]),
              patch.object(worker.ctypes.windll.user32, "IsWindow", side_effect=[True, True, False])):
            windows.IsWindowVisible.side_effect = [True, True, True, True, False]
            windows.IsIconic.side_effect = [True, False, True, False]
            worker.run(q, 123, enabled, Event())
            windows.ShowWindow.assert_not_called()
            windows.SetWindowPos.assert_not_called()
        self.assertTrue(enabled.is_set())
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(capture.call_count, 2)
        for cap in (first, second):
            cap.stop.assert_called_once()
            cap.settled.assert_called_once()
        events = []
        while not q.empty():
            events.append(q.get())
        self.assertEqual([e[2] for e in events if e[0] == "lines"], [[old[:3]], [new[:3]]])
        self.assertEqual(events[-1][0], "dead")

    def test_hidden_or_minimized_window_ignores_fill(self):
        for visible, minimized in [(True, True), (False, False)]:
            with (self.subTest(visible=visible, minimized=minimized),
                  patch.object(window_track, "u32") as windows,
                  patch.object(fill, "u32") as inputs, patch.object(fill, "set_clipboard") as clipboard):
                windows.IsWindowVisible.return_value = visible
                windows.IsIconic.return_value = minimized
                with self.assertRaises(RuntimeError):
                    fill._focus_and_paste(123, 50, 50, "示例")
                clipboard.assert_not_called()
                self.assertFalse(inputs.mock_calls)

    def test_minimize_during_fill_prevents_click_and_paste(self):
        with (patch.object(fill, "u32") as inputs, patch.object(fill, "set_clipboard"),
              patch.object(fill.time, "sleep"),
              patch.object(fill, "host_is_shown", side_effect=[True, True, False])):
            inputs.GetForegroundWindow.return_value = 123
            with self.assertRaises(RuntimeError):
                fill._focus_and_paste(123, 50, 50, "示例")
            inputs.mouse_event.assert_not_called()
            inputs.keybd_event.assert_not_called()
            self.assertEqual(inputs.SetCursorPos.call_count, 2)
