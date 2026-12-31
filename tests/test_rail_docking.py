"""侧耳的定位、绘制与分数缩放使用同一条宿主外沿。"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QApplication

from app import window_track as track
from app.overlay import Overlay, _GlowFrame, _DockedRail
from app.rail_shape import RAIL_HEIGHT, RAIL_WIDTH, rail_outline


class RailDockingTests(unittest.TestCase):
    def test_stroke_remains_full_width_at_both_joins(self):
        app = QApplication.instance() or QApplication([])
        owner = Mock(_theme="light", _last_phys_rect=None)
        with patch("app.overlay.settings.glow_border", return_value=True):
            rail = _DockedRail(owner)
        glow = _GlowFrame()
        for widget in (rail, glow):
            widget.setAttribute(Qt.WA_DontShowOnScreen)
            self.addCleanup(widget.close)
        rail.show()
        host = track.Rect(100, 60, 650, 480)
        # 使用确定的逻辑坐标渲染，不依赖测试电脑的原生窗口位置。
        with patch.object(QApplication, "platformName", return_value="offscreen"):
            for side in ("right", "left"):
                rail.set_side(side)
                for collapsed in (False, True):
                    rail.set_collapsed(collapsed)
                    edge = host.right if side == "right" else host.left
                    rail.move(edge if side == "right" else edge - rail.width(), host.top + 74)
                    glow.fit_to_host(host, host, rail)
                    app.processEvents()
                    self.assertTrue(rail._joined_outline)
                    self.assertTrue(glow.testAttribute(Qt.WA_TransparentForMouseEvents))
                    image = glow.grab().toImage()
                    dpr = image.devicePixelRatio()
                    x = round((edge - glow.x()) * dpr)
                    y0 = round((rail.y() - glow.y()) * dpr)
                    y1 = y0 + round(rail.height() * dpr)

                    def ink(y):
                        return sum(image.pixelColor(i, y).alpha() for i in range(x - 5, x + 6)) / (255 * dpr)

                    self.assertEqual(ink((y0 + y1) // 2), 0)  # 接缝中间没有竖线
                    for y in (y0 - 1, y0, y0 + 1, y0 + 2, y1 - 3, y1 - 2, y1 - 1, y1):
                        with self.subTest(side=side, collapsed=collapsed, row=y):
                            self.assertAlmostEqual(ink(y), 1.5, delta=0.15)

    def test_short_window_moves_rail_clear_of_corner(self):
        screen = track.Rect(0, 0, 1600, 900)
        host = track.Rect(100, 80, 700, 370)
        pos = track.compute_rail_placement(host, screen, RAIL_WIDTH, RAIL_HEIGHT)
        self.assertGreater(pos.y, host.top + 8)
        self.assertLess(pos.y + RAIL_HEIGHT, host.bottom - 8)

    def test_outside_edges_match_stroke_even_with_exact_fit(self):
        screen = track.Rect(0, 0, 1600, 900)
        for width, height in ((RAIL_WIDTH, RAIL_HEIGHT), (RAIL_WIDTH, RAIL_HEIGHT + 20), (16, 76)):
            for left in (False, True):
                win = (track.Rect(width, 80, screen.right, 780) if left
                       else track.Rect(0, 80, screen.right - width, 780))
                pos = track.compute_rail_placement(win, screen, width, height)
                self.assertEqual(pos.side, "left" if left else "right")
                edge = win.left if left else win.right
                self.assertEqual(pos.x + (width if left else 0), edge)
                path = rail_outline(width, height, left=left, collapsed=width == 16)
                for i in (0, path.elementCount() - 1):
                    self.assertEqual(pos.x + path.elementAt(i).x, edge)
        self.assertEqual(track.compute_rail_placement(screen, screen, 44, 246).side, "inner_right")

    def test_fractional_pixels_only_move_the_rail_and_never_activate_it(self):
        host = track.Rect(100, 0, 941, 720)
        for side, x, target in (("right", 940, 941), ("left", 35, 34), ("left", 34, 34)):
            def read_rect(hwnd, ptr):
                rc = ptr._obj
                rc.left, rc.top, rc.right = x, 78, x + 66
                return True

            with patch.object(track, "u32") as api:
                api.GetWindowRect.side_effect = read_rect
                track.align_rail_pixels(123, host, side)
                if target == x:
                    api.SetWindowPos.assert_not_called()
                else:
                    flags = track._SWP_NOSIZE | track._SWP_NOZORDER | track._SWP_NOACTIVATE | track._SWP_NOOWNERZORDER
                    api.SetWindowPos.assert_called_once_with(123, None, target, 78, 0, 0, flags)

    def test_secondary_display_scales_distances_from_its_own_origin(self):
        app = Mock()
        primary = app.primaryScreen.return_value
        primary.geometry.return_value = QRect(0, 0, 1920, 1080)
        primary.devicePixelRatio.return_value = 1
        for ox, oy in ((1920, -120), (-1920, 90)):
            secondary = Mock()
            secondary.geometry.return_value = secondary.availableGeometry.return_value = QRect(ox, oy, 1280, 720)
            secondary.devicePixelRatio.return_value = 1.5
            app.screens.return_value = [primary, secondary]
            phys = track.Rect(ox + 60, oy + 120, ox + 960, oy + 900)
            win, _, ratio = Overlay._phys_to_logical(SimpleNamespace(app=app), phys)
            self.assertEqual(ratio, 1.5)
            self.assertEqual(win, track.Rect(ox + 40, oy + 80, ox + 640, oy + 600))
