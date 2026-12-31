"""Exercise host selection with synthetic windows and process identities."""
from contextlib import ExitStack
import unittest
from unittest.mock import patch

import win32con

from app import chatapps, host_selection as hosts


class HostSelectionTests(unittest.TestCase):
    def setUp(self):
        self.apps = {1: chatapps.WECHAT, 2: chatapps.WECHAT, 3: chatapps.KAKAOTALK,
                     4: chatapps.KAKAOTALK, 5: chatapps.QQ, 6: chatapps.FEISHU}
        self.captions = {1: chatapps.WECHAT.main_title, 3: chatapps.KAKAOTALK.skip_titles[0]}
        self.classes = {5: "Chrome_WidgetWin_1", 6: "Chrome_WidgetWin_1"}
        self.rects = {2: (0, 0, 1200, 900), 3: (0, 0, 900, 600)}
        self.ex_styles = {}
        self.hidden = set()
        self.minimized = set()
        self.cloaked = set()
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.windows = stack.enter_context(patch.object(hosts, "win32gui"))
        self.windows.GetForegroundWindow.return_value = 99
        self.windows.GetClassName.side_effect = lambda hwnd: self.classes.get(hwnd, "ChatWindow")
        self.windows.GetWindowRect.side_effect = lambda hwnd: self.rects.get(hwnd, (0, 0, 720, 480))
        self.windows.GetWindowLong.side_effect = lambda hwnd, _style: self.ex_styles.get(hwnd, 0)
        self.windows.IsWindowVisible.side_effect = lambda hwnd: hwnd not in self.hidden
        self.windows.IsIconic.side_effect = lambda hwnd: hwnd in self.minimized
        self.windows.GetWindowTextLength.side_effect = lambda hwnd: len(self.captions.get(hwnd, "room"))
        self.windows.EnumWindows.side_effect = self._enumerate
        self.windows.FindWindowEx.side_effect = self._find_caption
        stack.enter_context(patch.object(hosts, "_window_app", side_effect=self.apps.get))
        stack.enter_context(patch.object(hosts, "_is_window_cloaked", side_effect=self.cloaked.__contains__))
        stack.enter_context(patch.object(hosts, "_last_scan", (frozenset(), float("-inf"))))
        self.clock = stack.enter_context(patch.object(hosts.time, "monotonic", return_value=10.0))

    def tearDown(self):
        self.windows.GetWindowText.assert_not_called()
        self.windows.ShowWindow.assert_not_called()
        self.windows.SetForegroundWindow.assert_not_called()

    def _enumerate(self, callback, context):
        for hwnd in self.apps:
            callback(hwnd, context)

    def _find_caption(self, _parent, previous, _class, caption):
        return next((hwnd for hwnd, text in self.captions.items() if hwnd > previous and text == caption), 0)

    def test_follows_foreground_between_enabled_apps_and_independent_windows(self):
        enabled = {"wechat", "qq", "feishu"}
        current = 1
        for hwnd in (2, 5, 6, 1):
            self.windows.GetForegroundWindow.return_value = hwnd
            self.assertEqual(hosts.select_host(enabled, current), (hwnd, self.apps[hwnd]))
            current = hwnd
        self.windows.EnumWindows.assert_not_called()

    def test_retains_the_last_target_when_inactive_minimized_hidden_or_foreground_disabled(self):
        for foreground in (99, 5, 1):
            with self.subTest(foreground=foreground):
                self.windows.GetForegroundWindow.return_value = foreground
                self.minimized.add(1)
                self.hidden.add(1)
                self.assertEqual(hosts.select_host({"wechat"}, 1), (1, self.apps[1]))
        self.windows.EnumWindows.assert_not_called()

    def test_rejects_small_tool_cloaked_and_unrecognized_chromium_windows(self):
        self.windows.GetForegroundWindow.return_value = 5
        self.rects[5] = (0, 0, 270, 190)
        self.assertEqual(hosts.select_host({"wechat", "qq"}, 1), (1, self.apps[1]))
        self.rects.pop(5)
        self.ex_styles[5] = win32con.WS_EX_TOOLWINDOW
        self.assertEqual(hosts.select_host({"wechat", "qq"}, 1), (1, self.apps[1]))
        self.ex_styles.clear()
        self.cloaked.add(5)
        self.assertEqual(hosts.select_host({"wechat", "qq"}, 1), (1, self.apps[1]))
        self.cloaked.clear()
        self.classes[5] = "UnrelatedDialog"
        self.assertEqual(hosts.select_host({"wechat", "qq"}, 1), (1, self.apps[1]))
        self.windows.EnumWindows.assert_not_called()

    def test_legacy_startup_prefers_wechat_main_and_skips_kakao_roster(self):
        self.assertEqual(hosts.select_host({"kakaotalk", "wechat"}), (1, self.apps[1]))
        self.assertEqual(hosts.select_host({"kakaotalk"}), (4, self.apps[4]))
        self.windows.GetForegroundWindow.return_value = 3
        self.assertEqual(hosts.select_host({"kakaotalk"}, 4), (4, self.apps[4]))

    def test_wechat_image_viewer_does_not_replace_chat(self):
        self.windows.GetForegroundWindow.return_value = 2
        self.captions[2] = "图片和视频"
        self.assertEqual(hosts.select_host({"wechat"}, 1), (1, self.apps[1]))

    def test_foreground_only_apps_are_not_background_fallbacks_after_close(self):
        self.apps.pop(1)
        self.assertIsNone(hosts.select_host({"qq", "feishu"}, 1))
        self.windows.EnumWindows.assert_not_called()
        self.windows.GetForegroundWindow.return_value = 6
        self.assertEqual(hosts.select_host({"qq", "feishu"}), (6, self.apps[6]))

    def test_disabled_current_is_released_and_empty_scans_are_throttled(self):
        self.assertIsNone(hosts.select_host({"qq"}, 1))
        self.apps.pop(1)
        self.apps.pop(2)
        self.assertIsNone(hosts.select_host({"wechat"}, 1))
        self.clock.return_value += 0.18
        self.assertIsNone(hosts.select_host({"wechat"}))
        self.windows.EnumWindows.assert_called_once()
        self.apps[1] = chatapps.WECHAT
        self.clock.return_value += 1.0
        self.assertEqual(hosts.select_host({"wechat"}), (1, self.apps[1]))


class ProcessBindingTests(unittest.TestCase):
    def test_uses_live_window_process_even_when_hidden_and_closes_process_handle(self):
        hwnd = 0x100001234

        def get_path(_handle, _flags, buffer, _size):
            buffer.value = r"C:\Synthetic\Weixin.EXE"
            return True

        with (patch.object(hosts, "win32gui") as windows,
              patch.object(hosts, "win32process") as processes,
              patch.object(hosts, "_kernel") as kernel):
            windows.IsWindow.return_value = True
            processes.GetWindowThreadProcessId.return_value = (50, 70)
            kernel.OpenProcess.return_value = 0x100003333
            kernel.QueryFullProcessImageNameW.side_effect = get_path
            self.assertTrue(hosts.belongs_to_app(hwnd, "wechat"))
            processes.GetWindowThreadProcessId.assert_called_once_with(hwnd)
            kernel.CloseHandle.assert_called_once_with(0x100003333)
            windows.IsWindowVisible.assert_not_called()

            kernel.QueryFullProcessImageNameW.side_effect = None
            kernel.QueryFullProcessImageNameW.return_value = False
            self.assertFalse(hosts.belongs_to_app(hwnd, "wechat"))
            self.assertEqual(kernel.CloseHandle.call_count, 2)
