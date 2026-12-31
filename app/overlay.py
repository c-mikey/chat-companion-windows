# -*- coding: utf-8 -*-
"""蓝紫微光流线凹角侧耳 + 1.5px 蓝紫渐变细框 + 方案 D 歌词建议条 + 横向分标签设置窗 + 系统托盘后台常驻。

硬约束不变：发送永远由用户手动确认；不 hook/不注入微信；两把 API key 只存环境变量。
"""
from __future__ import annotations

import ctypes
import os
import threading
from datetime import datetime
from math import isfinite
from types import SimpleNamespace

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction, QBrush, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen,
)
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QMenu,
    QPushButton, QSizePolicy, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    BodyLabel, CardWidget, CheckBox, ComboBox, EditableComboBox, HyperlinkButton, LineEdit,
    PasswordLineEdit, PlainTextEdit, PrimaryPushButton, PushButton, SpinBox, SwitchButton, Theme,
    setCustomStyleSheet, setFont, setTheme, setThemeColor,
)

from app import collector, i18n, persona, settings, window_track
from app.rail_shape import RAIL_HEIGHT, RAIL_WIDTH, frame_outline, rail_outline
from app.settings_win import SettingsWindow
from app.i18n import LANGUAGES, T, bind
from app.version import VERSION
from core import cli_agents, jev_client, llm, providers
from core.questions import CHOICE_LABELS

_LOG_LINES = 300
_GREEN = "#07c160"
_BLUE = "#3b82f6"
_INDIGO = "#6366f1"
_PURPLE = "#a855f7"

_RELATIONSHIPS = [
    ("恋人", "romantic partners"), ("朋友", "friends"), ("同事", "colleagues"),
    ("家人", "family"), ("自定义", None),
]

_THEMES = {
    "light": {
        "ear_fill": QColor(255, 255, 255, 246),
        "card": "#ffffff",
        "win_bg": "#f5f7fa",
        "nav_bg": "#eef1f6",
        "border": "rgba(99, 102, 241, 46)",
        "border_subtle": "rgba(15, 23, 42, 24)",
        "divider": QColor(15, 23, 42, 20),
        "text": "#374151",
        "text_strong": "#111827",
        "muted": "#6b7280",
        "icon": "#4b5563",
        "active_pill": QColor(239, 246, 255, 235),
        "active_fg": "#3b82f6",
        "hover_pill": QColor(15, 23, 42, 14),
        "hover_css": "rgba(15, 23, 42, 14)",
        "accent": "#07c160",
        "accent_text": "#059669",
        "accent_bg": "rgba(7, 193, 96, 22)",
        "accent_border": "rgba(7, 193, 96, 86)",
        "mibo": "#3b82f6",
        "mibo_bg": "rgba(59, 130, 246, 24)",
        "warn": "#d97706",
        "warn_bg": "rgba(217, 119, 6, 26)",
        "danger": "#dc2626",
        "danger_bg": "rgba(220, 38, 38, 24)",
        "gray_dot": "#9ca3af",
        "pill_bg": "rgba(255, 255, 255, 248)",
    },
    "dark": {
        "ear_fill": QColor(26, 29, 36, 244),
        "card": "#21252e",
        "win_bg": "#171a21",
        "nav_bg": "#1c2028",
        "border": "rgba(139, 92, 246, 78)",
        "border_subtle": "rgba(255, 255, 255, 28)",
        "divider": QColor(255, 255, 255, 22),
        "text": "#d1d5db",
        "text_strong": "#f3f4f6",
        "muted": "#9ca3af",
        "icon": "#a1a1aa",
        "active_pill": QColor(99, 102, 241, 46),
        "active_fg": "#93c5fd",
        "hover_pill": QColor(255, 255, 255, 18),
        "hover_css": "rgba(255, 255, 255, 18)",
        "accent": "#22c55e",
        "accent_text": "#4ade80",
        "accent_bg": "rgba(34, 197, 94, 38)",
        "accent_border": "rgba(34, 197, 94, 102)",
        "mibo": "#60a5fa",
        "mibo_bg": "rgba(96, 165, 250, 38)",
        "warn": "#fbbf24",
        "warn_bg": "rgba(251, 191, 36, 36)",
        "danger": "#f87171",
        "danger_bg": "rgba(248, 113, 113, 38)",
        "gray_dot": "#64748b",
        "pill_bg": "rgba(26, 29, 36, 246)",
    },
}


def _choice(answers: dict, name: str) -> str:
    return T(CHOICE_LABELS[name].get((answers.get(name) or {}).get("choice"), "暂未判断"))


def _bp_gradient(x0: float, y0: float, x1: float, y1: float) -> QLinearGradient:
    g = QLinearGradient(QPointF(x0, y0), QPointF(x1, y1))
    g.setColorAt(0.0, QColor(_BLUE))
    g.setColorAt(0.55, QColor(_INDIGO))
    g.setColorAt(1.0, QColor(_PURPLE))
    return g


def _label(text="", size=13, color=None, bold=False, parent=None):
    label = BodyLabel(text, parent)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    setFont(label, int(size), QFont.DemiBold if bold else QFont.Normal)
    if color:
        qss = f"BodyLabel {{ color: {color}; background: transparent; }}"
        setCustomStyleSheet(label, qss, qss)
    return label


def _tlabel(source, *args, **kwargs):
    return bind(_label("", *args, **kwargs), source)


class _Fetched(QObject):
    done = Signal(object, list, str)


class _CliWorkerSignal(QObject):
    install_done = Signal(str, bool, str)
    test_done = Signal(str, bool, str)
    progress = Signal(str)


class _GlowFrame(QWidget):
    """贴合微信外缘的 1.5px 蓝紫渐变极细空心边框：
    - 100% 鼠标穿透，不拦截任何点击；
    - 不再强制 TOPMOST（改为严格跟随微信 Z 轴图层，绝不凌驾于贴图/截图或遮挡窗口之上）；
    - 同一透明图层绘制窗框和挂耳，曲线两端的半个笔宽不会被挂耳窗口裁掉。
    """

    def __init__(self):
        super().__init__()
        self._clickthrough_applied = False
        self._frame = QRectF()
        self._outline = QPainterPath()
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)

    def fit_to_host(self, host: window_track.Rect, physical: window_track.Rect, rail: "_DockedRail"):
        left = rail._side == "left"
        # 极矮或部分移出屏幕的宿主可能容不下整条挂耳，避免描边折返穿过窗角。
        joined = (rail.isVisible() and rail._side in ("left", "right")
                  and host.top + 8 <= rail.y() and rail.y() + rail.height() <= host.bottom - 8)
        frame = QRectF(host.left, host.top, host.width, host.height)
        bounds = frame.toRect()
        if joined:
            bounds = bounds.united(rail.geometry())
        # 给完整笔宽和分数缩放的取整误差留出透明边距。只有这层跨过接缝。
        self.setGeometry(bounds.adjusted(-2, -2, 2, 2))
        if not self.isVisible():
            self.show()
        frame.translate(-self.x(), -self.y())
        rail_y = rail.y() - self.y()
        dpr = self.devicePixelRatioF()
        if dpr != 1.0 and QApplication.platformName() == "windows":
            # Win32 的挂耳位置已经对齐到物理像素，避免再按 Qt 整数坐标反推。
            from win32gui import GetWindowRect
            gx, gy, _, _ = GetWindowRect(int(self.winId()))
            frame = QRectF((physical.left - gx) / dpr, (physical.top - gy) / dpr,
                           physical.width / dpr, physical.height / dpr)
            if joined:
                rail_y = (GetWindowRect(int(rail.winId()))[1] - gy) / dpr

        if joined:
            x = frame.left() - rail.width() if left else frame.right()
            ear = rail_outline(rail.width(), rail.height(), left=left, collapsed=rail._collapsed)
            outline = frame_outline(frame, ear.translated(x, rail_y), left=left)
        else:
            outline = QPainterPath()
            outline.addRoundedRect(frame, 8.0, 8.0)
        rail.set_joined_outline(joined)
        if self._frame != frame or self._outline != outline:
            self._frame, self._outline = frame, outline
            self.update()

    def _ensure_win32_clickthrough(self):
        if self._clickthrough_applied:
            return
        try:
            hwnd = int(self.winId())
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_NOACTIVATE = 0x08000000
            u32 = ctypes.windll.user32
            get_wl = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
            set_wl = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
            get_wl.argtypes = (ctypes.c_void_p, ctypes.c_int)
            get_wl.restype = ctypes.c_ssize_t
            set_wl.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
            set_wl.restype = ctypes.c_ssize_t
            style = get_wl(ctypes.c_void_p(hwnd), GWL_EXSTYLE)
            set_wl(ctypes.c_void_p(hwnd), GWL_EXSTYLE,
                   style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
            self._clickthrough_applied = True
        except Exception:
            pass

    def showEvent(self, event):
        super().showEvent(event)
        self._ensure_win32_clickthrough()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self._frame
        gradient = _bp_gradient(r.left(), r.top(), r.right(), r.bottom())
        p.setPen(QPen(QBrush(gradient), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(self._outline)


class _AppleIconBtn(QPushButton):
    """苹果风细线条按钮：1.15px 极细矢量图标 + 柔和圆角选中底块 + 4.5px 状态微点 + 轻量文字。"""

    def __init__(self, kind: str, text: str, parent=None):
        super().__init__(parent)
        self._kind = kind
        self._text = text
        self._dot_color: str | None = None
        self._active = False
        self._muted = False
        self._hovered = False
        self._theme = "light"
        self.setFixedSize(34, 38)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

    def set_state(self, text: str | None = None, dot_color: str | None = None,
                  active: bool = False, muted: bool = False):
        if text is not None:
            self._text = text
        self._dot_color = dot_color
        self._active = active
        self._muted = muted
        self.update()

    def set_theme(self, mode: str):
        self._theme = mode
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        pal = _THEMES[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)

        if self._active:
            p.setPen(Qt.NoPen)
            p.setBrush(pal["active_pill"])
            p.drawRoundedRect(r, 8.0, 8.0)
        elif self._hovered:
            p.setPen(Qt.NoPen)
            p.setBrush(pal["hover_pill"])
            p.drawRoundedRect(r, 8.0, 8.0)

        if self._muted:
            p.setOpacity(0.48)

        stroke_color = QColor(pal["active_fg"] if self._active else pal["icon"])
        pen = QPen(stroke_color, 1.15, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)

        cx, cy = r.center().x(), r.top() + 12.5
        if self._kind == "chat":
            # 精致细线条气泡（暂停画极细斜线）
            p.drawRoundedRect(QRectF(cx - 6.4, cy - 5.1, 12.8, 9.6), 3.2, 3.2)
            p.drawLine(QPointF(cx - 2.4, cy + 4.5), QPointF(cx - 4.4, cy + 6.7))
            p.drawLine(QPointF(cx - 4.4, cy + 6.7), QPointF(cx - 0.5, cy + 4.5))
            if self._muted:
                p.drawLine(QPointF(cx - 6.6, cy - 5.2), QPointF(cx + 6.6, cy + 5.6))
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(stroke_color)
                for dx in (-2.6, 0.0, 2.6):
                    p.drawEllipse(QPointF(cx + dx, cy - 0.3), 0.85, 0.85)
        elif self._kind == "sync":
            # 纤细双弧同步符号（关闭时与伴聊统一加精致禁止斜线）
            arc_r = QRectF(cx - 5.9, cy - 5.9, 11.8, 11.8)
            p.drawArc(arc_r, 32 * 16, 128 * 16)
            p.drawArc(arc_r, 212 * 16, 128 * 16)
            p.drawLine(QPointF(cx + 5.0, cy - 4.7), QPointF(cx + 5.8, cy - 2.0))
            p.drawLine(QPointF(cx + 5.0, cy - 4.7), QPointF(cx + 2.4, cy - 3.9))
            p.drawLine(QPointF(cx - 5.0, cy + 4.7), QPointF(cx - 5.8, cy + 2.0))
            p.drawLine(QPointF(cx - 5.0, cy + 4.7), QPointF(cx - 2.4, cy + 3.9))
            if self._muted:
                p.drawLine(QPointF(cx - 6.4, cy - 5.6), QPointF(cx + 6.4, cy + 5.6))
        elif self._kind == "relation":
            # 极简苹果风双人关系细线条图标（主人物 + 侧后方微轮廓）
            p.drawEllipse(QPointF(cx - 1.6, cy - 2.6), 2.5, 2.5)
            p.drawArc(QRectF(cx - 6.2, cy + 0.8, 9.2, 7.6), 20 * 16, 140 * 16)
            p.drawEllipse(QPointF(cx + 3.6, cy - 1.9), 1.8, 1.8)
            p.drawArc(QRectF(cx + 0.6, cy + 1.4, 6.2, 5.8), 15 * 16, 105 * 16)
        elif self._kind == "settings":
            # 极简三条苹果风滑块线
            for dy, kx in ((-3.9, -1.9), (0.0, 2.4), (3.9, -0.7)):
                p.drawLine(QPointF(cx - 6.0, cy + dy), QPointF(cx + 6.0, cy + dy))
                p.setBrush(pal["ear_fill"])
                p.drawEllipse(QPointF(cx + kx, cy + dy), 1.7, 1.7)
                p.setBrush(Qt.NoBrush)

        # 轻量精致文字
        txt_color = QColor(pal["active_fg"] if self._active else pal["muted"])
        p.setPen(txt_color)
        font = QFont(self.font())
        font.setPointSizeF(7.6)
        font.setWeight(QFont.Normal)
        p.setFont(font)
        p.drawText(QRectF(0, 23.0, self.width(), 13.5), Qt.AlignCenter, self._text)

        # 右上角 4.4px 微点
        p.setOpacity(1.0)
        if self._dot_color:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(self._dot_color))
            p.drawEllipse(QPointF(self.width() - 5.2, 5.2), 2.2, 2.2)


class _MiniVectorBtn(QPushButton):
    """底部极细自绘矢量微按钮（太阳/月亮 & 折叠箭头），告别粗糙 Unicode 符号。"""

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self._kind = kind  # "sun" | "moon" | "fold_right" | "fold_left"
        self._theme = "light"
        self._hovered = False
        self.setFixedSize(26, 16)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

    def set_kind(self, kind: str):
        self._kind = kind
        self.update()

    def set_theme(self, mode: str):
        self._theme = mode
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        pal = _THEMES[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self._hovered:
            p.setPen(Qt.NoPen)
            p.setBrush(pal["hover_pill"])
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 5, 5)
        pen = QPen(QColor(pal["icon"] if self._hovered else pal["muted"]), 1.15,
                   Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if self._kind == "sun":
            p.drawEllipse(QPointF(cx, cy), 2.6, 2.6)
            for dx, dy in ((0, -5.0), (0, 5.0), (-5.0, 0), (5.0, 0),
                           (-3.6, -3.6), (3.6, -3.6), (-3.6, 3.6), (3.6, 3.6)):
                p.drawLine(QPointF(cx + dx * 0.72, cy + dy * 0.72), QPointF(cx + dx, cy + dy))
        elif self._kind == "moon":
            path = QPainterPath()
            path.arcMoveTo(QRectF(cx - 4.4, cy - 4.4, 8.8, 8.8), 60)
            path.arcTo(QRectF(cx - 4.4, cy - 4.4, 8.8, 8.8), 60, 235)
            path.arcTo(QRectF(cx - 1.4, cy - 5.2, 7.6, 7.6), 270, -175)
            p.drawPath(path)
        elif self._kind == "fold_right":
            p.drawLine(QPointF(cx + 1.5, cy - 3.2), QPointF(cx - 1.8, cy))
            p.drawLine(QPointF(cx - 1.8, cy), QPointF(cx + 1.5, cy + 3.2))
        elif self._kind == "fold_left":
            p.drawLine(QPointF(cx - 1.5, cy - 3.2), QPointF(cx + 1.8, cy))
            p.drawLine(QPointF(cx + 1.8, cy), QPointF(cx - 1.5, cy + 3.2))


class _DockedRail(QWidget):
    """样式 2 蓝紫微光流线凹角侧耳 + 样式 3 箭头水滴折叠拉耳。"""

    def __init__(self, owner: "Overlay"):
        super().__init__()
        self.owner = owner
        self._theme = owner._theme
        self._side = "right"
        self._collapsed = False
        self._paused = False
        self._glow_enabled = settings.glow_border()
        self._drag_pos: QPoint | None = None
        self._manual_offset: QPoint | None = None
        self._hovered = False
        self._joined_outline = False

        self.setWindowTitle("Jev 伴聊")
        # 取消强行 TOPMOST，交由 sync_z_order_with_host 严格绑定在微信所在图层
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._open_context_menu)

        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(6, 30, 4, 30)
        self.vbox.setSpacing(3)
        self.vbox.setAlignment(Qt.AlignCenter)

        # 按需浮现的重唤建议微标
        self.recallBtn = QPushButton("", self)
        self.recallBtn.setObjectName("recallPill")
        self.recallBtn.setFixedSize(30, 17)
        self.recallBtn.setCursor(Qt.PointingHandCursor)
        self.recallBtn.setFocusPolicy(Qt.NoFocus)
        self.recallBtn.clicked.connect(owner._recall_lyrics)
        self.recallBtn.hide()
        self.vbox.addWidget(self.recallBtn, 0, Qt.AlignHCenter)

        self.chatBtn = _AppleIconBtn("chat", "伴聊", self)
        self.chatBtn.clicked.connect(owner._toggle_chat_companion_from_rail)
        self.vbox.addWidget(self.chatBtn, 0, Qt.AlignHCenter)

        self.relBtn = _AppleIconBtn("relation", "朋友", self)
        self.relBtn.clicked.connect(owner._open_relation_picker)
        self.vbox.addWidget(self.relBtn, 0, Qt.AlignHCenter)

        self.syncBtn = _AppleIconBtn("sync", "同步", self)
        self.syncBtn.clicked.connect(owner._toggle_sync_from_rail)
        self.vbox.addWidget(self.syncBtn, 0, Qt.AlignHCenter)

        self.sep = QFrame(self)
        self.sep.setFixedSize(18, 1)
        self.vbox.addWidget(self.sep, 0, Qt.AlignHCenter)

        self.settingsBtn = _AppleIconBtn("settings", "设置", self)
        self.settingsBtn.clicked.connect(owner.open_settings)
        self.vbox.addWidget(self.settingsBtn, 0, Qt.AlignHCenter)

        self.foldMini = _MiniVectorBtn("fold_right", self)
        self.foldMini.setToolTip("折叠成纤细水滴拉耳（悬停展开）")
        self.foldMini.clicked.connect(lambda: self.set_collapsed(True))
        self.vbox.addWidget(self.foldMini, 0, Qt.AlignHCenter)

        self._apply_style()
        self._sync_size()

    def _ear_paths(self, w: float, h: float) -> tuple[QPainterPath, QPainterPath]:
        if self._side == "inner_right":
            stroke = QPainterPath()
            stroke.addRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), 12.0, 12.0)
            return stroke, stroke

        left = self._side == "left"
        stroke = rail_outline(w, h, left=left, collapsed=self._collapsed)
        # 两个曲线端点就在宿主外沿，直接闭合底色，保留描边开口。
        fill = QPainterPath(stroke)
        fill.closeSubpath()
        return fill, stroke

    def align_to_host(self):
        if (self._side in ("right", "left") and self.devicePixelRatioF() != 1.0
                and self.isVisible() and self.owner._last_phys_rect is not None
                and QApplication.platformName() == "windows"):
            window_track.align_rail_pixels(int(self.winId()), self.owner._last_phys_rect, self._side)

    def set_joined_outline(self, joined: bool):
        if self._joined_outline != joined:
            self._joined_outline = joined
            self.update()

    def set_glow_enabled(self, on: bool):
        on = bool(on)
        if self._glow_enabled != on:
            self._glow_enabled = on
            self.update()

    def paintEvent(self, event):
        pal = _THEMES[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        fill_path, stroke_path = self._ear_paths(w, h)

        # 1. 先填充内部底色（不带描边）
        p.setPen(Qt.NoPen)
        p.setBrush(pal["ear_fill"])
        p.drawPath(fill_path)

        # 2. 外缘轮廓：开启微光细框时画无缝 1.5px 蓝紫渐变；关闭线框时连挂耳框一并撤掉，仅留 0.8px 极淡发丝隐边（融入原生窗口边缘）
        p.setBrush(Qt.NoBrush)
        if not self._glow_enabled:
            hair = QColor(255, 255, 255, 24) if self._theme == "dark" else QColor(0, 0, 0, 20)
            p.setPen(QPen(hair, 0.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(stroke_path)
        elif self._paused:
            border_pen = QPen(QColor(pal["gray_dot"]), 1.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(border_pen)
            p.drawPath(stroke_path)
        elif not self._joined_outline:
            border_pen = QPen(QBrush(_bp_gradient(0.0, 0.0, w, h)), 1.5,
                              Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(border_pen)
            p.drawPath(stroke_path)

        # 折叠态绘制样式 3 精致纤细小箭头
        if self._collapsed:
            arrow_color = pal["muted"] if (self._paused or not self._glow_enabled) else pal["active_fg"]
            arrow_pen = QPen(QColor(arrow_color), 1.35, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(arrow_pen)
            cx = w * 0.52 if self._side == "right" else w * 0.48
            cy = h / 2.0
            if self._side == "right":
                # 指向右外侧表示「点/悬停拉出」
                p.drawLine(QPointF(cx - 1.8, cy - 4.0), QPointF(cx + 2.2, cy))
                p.drawLine(QPointF(cx + 2.2, cy), QPointF(cx - 1.8, cy + 4.0))
            else:
                p.drawLine(QPointF(cx + 1.8, cy - 4.0), QPointF(cx - 2.2, cy))
                p.drawLine(QPointF(cx - 2.2, cy), QPointF(cx + 1.8, cy + 4.0))

        # Windows 上透明图层提交时会重新取整位置。等重绘（包括折叠缩放）完成后再对齐。
        if self.devicePixelRatioF() != 1.0 and self._side != "inner_right":
            QTimer.singleShot(0, self, self.align_to_host)

    def _sync_size(self):
        if self._collapsed:
            self.setFixedSize(16, 76)
        else:
            if self._side == "left":
                self.vbox.setContentsMargins(4, 30, 6, 30)
            elif self._side == "inner_right":
                self.vbox.setContentsMargins(5, 10, 5, 10)
            else:
                self.vbox.setContentsMargins(6, 30, 4, 30)
            base_h = 204 if self._side == "inner_right" else RAIL_HEIGHT
            h = base_h + (20 if self.recallBtn.isVisible() else 0)
            self.setFixedSize(RAIL_WIDTH, h)
        self.update()

    def set_collapsed(self, collapsed: bool):
        if self._collapsed == collapsed:
            return
        self._collapsed = collapsed
        for w in (self.chatBtn, self.relBtn, self.syncBtn, self.sep, self.settingsBtn, self.foldMini):
            w.setVisible(not collapsed)
        if collapsed:
            self.recallBtn.hide()
        else:
            self.owner._refresh_recall_pill()
        self._sync_size()
        self._update_opacity()
        self.owner._reposition_windows(force=True)

    def set_side(self, side: str):
        if self._side != side:
            self._side = side
            self.foldMini.set_kind("fold_left" if side == "left" else "fold_right")
            self._sync_size()
            self._update_opacity()

    def set_theme(self, mode: str):
        self._theme = mode
        self.foldMini.set_theme(mode)
        for b in (self.chatBtn, self.relBtn, self.syncBtn, self.settingsBtn):
            b.set_theme(mode)
        self._apply_style()
        self.update()

    def set_paused(self, paused: bool):
        self._paused = paused
        self._update_opacity()
        self.update()

    def _update_opacity(self):
        if self._collapsed:
            self.setWindowOpacity(0.92 if not self._paused else 0.72)
        elif self._side == "inner_right" and not self._hovered:
            self.setWindowOpacity(0.65 if not self._paused else 0.48)
        elif self._paused:
            self.setWindowOpacity(0.80)
        else:
            self.setWindowOpacity(0.99)

    def _apply_style(self):
        pal = _THEMES[self._theme]
        sep_rgba = "rgba(255,255,255,22)" if self._theme == "dark" else "rgba(15,23,42,18)"
        self.sep.setStyleSheet(f"QFrame {{ background: {sep_rgba}; border: none; }}")
        self.recallBtn.setStyleSheet(
            f"QPushButton#recallPill {{ background: {pal['mibo_bg']}; color: {pal['active_fg']}; "
            f"border: none; border-radius: 9px; font-size: 9.5px; font-weight: 500; }}"
            f"QPushButton#recallPill:hover {{ background: {_INDIGO}; color: #ffffff; }}"
        )

    def enterEvent(self, event):
        self._hovered = True
        if self._collapsed:
            self.set_collapsed(False)
        self._update_opacity()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._update_opacity()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and (self._side == "inner_right" or not self.owner._host_hwnd):
            self._drag_pos = event.globalPosition().toPoint() - self.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            target = event.globalPosition().toPoint() - self._drag_pos
            self.move(target)
            if self.owner._host_rect_logical is not None and self._side == "inner_right":
                self._manual_offset = target - QPoint(self.owner._host_rect_logical.left,
                                                      self.owner._host_rect_logical.top)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def _open_context_menu(self, pos):
        menu = QMenu(self)
        chat = self.owner.current_chat()
        conversation = settings.conversation_name(chat)
        if conversation:
            header = QAction(f"当前会话：{conversation}", menu)
            header.setEnabled(False)
            menu.addAction(header)
            menu.addSeparator()

        if chat:
            reply_act = QAction("此会话启用伴聊（自动记住）" if conversation else "启用朋友圈评论建议", menu)
            reply_act.setCheckable(True)
            reply_act.setChecked(not settings.is_chat_reply_muted(chat))
            reply_act.triggered.connect(lambda checked: self.owner._set_chat_reply_enabled(chat, checked))
            menu.addAction(reply_act)

        if conversation:
            sync_act = QAction("同步此会话记录（JSONL）", menu)
            sync_act.setCheckable(True)
            sync_act.setChecked(settings.is_chat_synced(chat))
            sync_act.triggered.connect(lambda checked: self.owner._set_chat_synced(chat, checked))
            menu.addAction(sync_act)

            senders, cur_target = self.owner.targets.get(chat, ([], None))
            if senders and settings.reply_target():
                sub = menu.addMenu("群聊回复对象")
                for s in senders:
                    a = QAction(s, sub)
                    a.setCheckable(True)
                    a.setChecked(s == cur_target)
                    a.triggered.connect(lambda _=False, name=s: self.owner._pick_target(chat, name))
                    sub.addAction(a)
        if chat:
            menu.addSeparator()

        cap_act = QAction("暂停全局采集（含伴聊与同步）" if self.owner._capture_on else "恢复全局采集", menu)
        cap_act.triggered.connect(self.owner._toggle_capture_from_rail)
        menu.addAction(cap_act)

        if self.owner.cands and self.owner._should_show_lyrics():
            toggle_lrc = QAction("隐藏建议条" if self.owner.lyrics.isVisible() else "重唤上次建议", menu)
            toggle_lrc.triggered.connect(self.owner._toggle_lyrics_visibility)
            menu.addAction(toggle_lrc)

        open_dir = QAction("打开聊天记录目录", menu)
        open_dir.triggered.connect(self.owner._open_collected_dir)
        menu.addAction(open_dir)

        theme_act = QAction("切换为深色磨砂" if self._theme == "light" else "切换为浅色清爽", menu)
        theme_act.triggered.connect(self.owner.toggle_theme)
        menu.addAction(theme_act)

        cfg_act = QAction("打开设置", menu)
        cfg_act.triggered.connect(self.owner.open_settings)
        menu.addAction(cfg_act)

        menu.addSeparator()
        quit_act = QAction("退出 Jev 伴聊", menu)
        quit_act.triggered.connect(self.owner.quit_app)
        menu.addAction(quit_act)
        menu.exec(self.mapToGlobal(pos))


class _CopyIconBtn(QPushButton):
    """极简苹果风 1.15px 复制图标按钮（不占文字宽度）。"""

    def __init__(self, theme: str, parent=None):
        super().__init__(parent)
        self._theme = theme
        self._hovered = False
        self.setFixedSize(22, 22)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip("复制这条回复")

    def set_theme(self, mode: str):
        self._theme = mode
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        pal = _THEMES[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self._hovered:
            p.setPen(Qt.NoPen)
            p.setBrush(pal["hover_pill"])
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)
        color = QColor(pal["text_strong"] if self._hovered else pal["muted"])
        p.setPen(QPen(color, 1.15, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        # 精致重叠双矩形复制图标（适配 22×22）
        p.drawRoundedRect(QRectF(9.0, 8.2, 7.2, 8.4), 1.6, 1.6)
        path = QPainterPath()
        path.moveTo(9.0, 14.2)
        path.lineTo(7.4, 14.2)
        path.quadTo(6.2, 14.2, 6.2, 13.0)
        path.lineTo(6.2, 7.0)
        path.quadTo(6.2, 5.8, 7.4, 5.8)
        path.lineTo(12.2, 5.8)
        path.quadTo(13.4, 5.8, 13.4, 6.9)
        path.lineTo(13.4, 8.2)
        p.drawPath(path)


class _CandRow(QFrame):
    """苹果 Popover 风格候选条目：紧凑横向排布（微标 | 正文自动换行 | 复制图标），推荐条柔光高亮。"""

    def __init__(self, text: str, tag: str, recommended: bool, on_fill, on_copy, theme: str, parent=None):
        super().__init__(parent)
        self._on_fill = on_fill
        self.setObjectName("candRowPrimary" if recommended else "candRow")
        self.setCursor(Qt.PointingHandCursor)

        row = QHBoxLayout(self)
        row.setContentsMargins(9, 4, 6, 4)
        row.setSpacing(7)

        tag_lbl = QLabel(tag, self)
        tag_lbl.setObjectName("candTagPrimary" if recommended else "candTag")
        tag_lbl.setFixedHeight(18)
        row.addWidget(tag_lbl, 0, Qt.AlignVCenter)

        msg_lbl = QLabel(text, self)
        msg_lbl.setObjectName("candTextPrimary" if recommended else "candText")
        msg_lbl.setWordWrap(True)
        msg_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        row.addWidget(msg_lbl, 1, Qt.AlignVCenter)

        copy_btn = _CopyIconBtn(theme, self)
        copy_btn.clicked.connect(on_copy)
        row.addWidget(copy_btn, 0, Qt.AlignTop)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._on_fill()
            event.accept()
            return
        super().mousePressEvent(event)


class _LyricsBar(QWidget):
    """方案 D（苹果风精修版）：
    - 收起态：精巧自适应胶囊（支持 1~2 行完整显示，绝不 9 个字就截断，绝不留大块空白）；
    - 展开态：统一苹果 Popover 卡片（推荐置顶高亮 + 3 条全部完整换行 + 无嵌套灰框 + 极简顶栏）；
    - 严格绝不遮挡微信输入框，支持待发保护软刷新。
    """

    def __init__(self, owner: "Overlay"):
        super().__init__()
        self.owner = owner
        self._theme = owner._theme
        self._expanded = False
        self._pinned = False
        self._glow_enabled = settings.glow_border()
        self._loading = False
        self._pending_refresh = False
        self._partial = False
        self._scene = ""
        self._toast_retryable = False
        self._reexpand_after_refresh = False
        self._order: list[int] = []
        self._best_index = 0
        self._scores: list[float | None] = []
        self._summary_line = ""
        self._header_hint = "3 条建议 · 点击填入"
        self._badge_text = "★ 推荐"
        self._badge_level = "normal"
        self._toast_text = ""
        self._expand_dir = "down"

        self.setWindowTitle("Jev 建议条")
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)

        self._hover_open_timer = QTimer(self)
        self._hover_open_timer.setSingleShot(True)
        self._hover_open_timer.setInterval(180)
        self._hover_open_timer.timeout.connect(self._try_hover_expand)

        self._hover_close_timer = QTimer(self)
        self._hover_close_timer.setSingleShot(True)
        self._hover_close_timer.setInterval(280)
        self._hover_close_timer.timeout.connect(self._auto_collapse)

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.card = QFrame(self)
        self.card.setObjectName("lyricsCard")
        outer.addWidget(self.card)

        self.root = QVBoxLayout(self.card)
        self.root.setContentsMargins(0, 0, 0, 0)
        self.root.setSpacing(0)

        # ---- 1. 收起态单/双行胶囊 ----
        self.compactBar = QWidget(self.card)
        cl = QHBoxLayout(self.compactBar)
        cl.setContentsMargins(11, 8, 9, 8)
        cl.setSpacing(6)

        self.badge = QLabel("★ 推荐", self.compactBar)
        self.badge.setObjectName("moodBadge")
        self.badge.setFixedHeight(24)
        cl.addWidget(self.badge, 0, Qt.AlignVCenter)

        self.primaryLabel = QLabel("", self.compactBar)
        self.primaryLabel.setObjectName("primaryLineText")
        self.primaryLabel.setWordWrap(True)
        self.primaryLabel.setCursor(Qt.PointingHandCursor)
        self.primaryLabel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.primaryLabel.mousePressEvent = self._on_primary_click  # type: ignore[method-assign]
        cl.addWidget(self.primaryLabel, 1, Qt.AlignVCenter)

        self.refreshBtn = QPushButton("↻ 换一批", self.compactBar)
        self.refreshBtn.setObjectName("refreshPill")
        self.refreshBtn.setProperty("pending", "false")
        self.refreshBtn.setFixedHeight(24)
        self.refreshBtn.setCursor(Qt.PointingHandCursor)
        self.refreshBtn.setFocusPolicy(Qt.NoFocus)
        self.refreshBtn.setToolTip("不满意这批建议？点击换一批不同说法")
        self.refreshBtn.clicked.connect(self._on_compact_refresh_click)
        self.refreshBtn.hide()
        cl.addWidget(self.refreshBtn, 0, Qt.AlignVCenter)

        self.expandBtn = QPushButton("3条 ▾", self.compactBar)
        self.expandBtn.setObjectName("expandPill")
        self.expandBtn.setFixedHeight(24)
        self.expandBtn.setCursor(Qt.PointingHandCursor)
        self.expandBtn.setFocusPolicy(Qt.NoFocus)
        self.expandBtn.clicked.connect(self._toggle_pin_expand)
        cl.addWidget(self.expandBtn, 0, Qt.AlignVCenter)

        self.closeBtn = QPushButton("×", self.compactBar)
        self.closeBtn.setObjectName("closeMini")
        self.closeBtn.setFixedSize(24, 24)
        self.closeBtn.setCursor(Qt.PointingHandCursor)
        self.closeBtn.setFocusPolicy(Qt.NoFocus)
        self.closeBtn.setToolTip("临时隐藏建议条")
        self.closeBtn.clicked.connect(self._dismiss)
        cl.addWidget(self.closeBtn, 0, Qt.AlignVCenter)

        # ---- 2. 展开态苹果 Popover 卡片（紧凑三行横排，仅 ~126px 高，正常窗位稳稳落底边）----
        self.expandedPanel = QWidget(self.card)
        el = QVBoxLayout(self.expandedPanel)
        el.setContentsMargins(10, 6, 10, 6)
        el.setSpacing(3)

        exp_head = QHBoxLayout()
        exp_head.setContentsMargins(2, 0, 0, 0)
        exp_head.setSpacing(5)
        self.headerLabel = QLabel("3 条建议 · 点击填入", self.expandedPanel)
        self.headerLabel.setObjectName("popoverHeader")
        self.headerLabel.setMinimumWidth(0)
        exp_head.addWidget(self.headerLabel, 1)

        self.expRefreshBtn = QPushButton("↻ 换一批", self.expandedPanel)
        self.expRefreshBtn.setObjectName("refreshPill")
        self.expRefreshBtn.setProperty("pending", "false")
        self.expRefreshBtn.setFixedHeight(20)
        self.expRefreshBtn.setCursor(Qt.PointingHandCursor)
        self.expRefreshBtn.setFocusPolicy(Qt.NoFocus)
        self.expRefreshBtn.setToolTip("不满意这批建议？点击换一批不同说法")
        self.expRefreshBtn.clicked.connect(self._on_expanded_refresh_click)
        self.expRefreshBtn.hide()
        exp_head.addWidget(self.expRefreshBtn)

        self.collapseBtn = QPushButton("收起", self.expandedPanel)
        self.collapseBtn.setObjectName("expandPill")
        self.collapseBtn.setFixedHeight(20)
        self.collapseBtn.setCursor(Qt.PointingHandCursor)
        self.collapseBtn.setFocusPolicy(Qt.NoFocus)
        self.collapseBtn.clicked.connect(self._toggle_pin_expand)
        exp_head.addWidget(self.collapseBtn)

        exp_close = QPushButton("×", self.expandedPanel)
        exp_close.setObjectName("closeMini")
        exp_close.setFixedSize(20, 20)
        exp_close.setCursor(Qt.PointingHandCursor)
        exp_close.setFocusPolicy(Qt.NoFocus)
        exp_close.clicked.connect(self._dismiss)
        exp_head.addWidget(exp_close)
        el.addLayout(exp_head)

        self.rowsWrap = QVBoxLayout()
        self.rowsWrap.setContentsMargins(0, 0, 0, 0)
        self.rowsWrap.setSpacing(2)
        el.addLayout(self.rowsWrap)
        self.expandedPanel.hide()

        self.extraBox = self.expandedPanel  # 兼容单测断言
        self.root.addWidget(self.compactBar)
        self.root.addWidget(self.expandedPanel)
        self._apply_style()

    def _on_primary_click(self, event):
        if event.button() == Qt.LeftButton:
            self._fill_primary()

    def _on_compact_refresh_click(self):
        self._reexpand_after_refresh = False
        self.owner._trigger_manual_refresh()

    def _on_expanded_refresh_click(self):
        self._reexpand_after_refresh = True
        self.owner._trigger_manual_refresh()

    def _set_pill_pending(self, btn: QPushButton, pending: bool):
        flag = "true" if pending else "false"
        if btn.property("pending") != flag:
            btn.setProperty("pending", flag)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _sync_refresh_buttons(self):
        if self._loading:
            for btn in (self.refreshBtn, self.expRefreshBtn):
                btn.setEnabled(False)
                btn.hide()
                self._set_pill_pending(btn, False)
            return
        if self._toast_text:
            self.expRefreshBtn.setEnabled(False)
            self.expRefreshBtn.hide()
            self._set_pill_pending(self.expRefreshBtn, False)
            if self._toast_retryable:
                self.refreshBtn.setText("↻ 重试")
                self.refreshBtn.setToolTip("点击重新生成建议")
                self._set_pill_pending(self.refreshBtn, True)
                self.refreshBtn.setEnabled(True)
                self.refreshBtn.show()
            else:
                self.refreshBtn.setEnabled(False)
                self.refreshBtn.hide()
                self._set_pill_pending(self.refreshBtn, False)
            return
        has_cands = bool(self.owner.cands) and bool(self.owner._current) and bool(self._order)
        if not has_cands:
            for btn in (self.refreshBtn, self.expRefreshBtn):
                btn.setEnabled(False)
                btn.hide()
                self._set_pill_pending(btn, False)
            return
        if self._pending_refresh:
            tip = "群里有新消息，点击按最新语境刷新建议"
            self.refreshBtn.setText("↻ 新消息")
            self.expRefreshBtn.setText("↻ 新消息 · 刷新")
            for btn in (self.refreshBtn, self.expRefreshBtn):
                btn.setToolTip(tip)
                self._set_pill_pending(btn, True)
                btn.setEnabled(True)
                btn.show()
            return
        if self._partial:
            for btn in (self.refreshBtn, self.expRefreshBtn):
                btn.setEnabled(False)
                btn.hide()
                self._set_pill_pending(btn, False)
            return
        in_moments = self._scene == "moments" or self.owner.current_chat() == settings.MOMENTS_TITLE
        tip = ("不满意这批评论？点击按当前动态换一批不同说法" if in_moments
               else "不满意这批建议？点击换一批不同说法")
        for btn in (self.refreshBtn, self.expRefreshBtn):
            btn.setText("↻ 换一批")
            btn.setToolTip(tip)
            self._set_pill_pending(btn, False)
            btn.setEnabled(True)
            btn.show()

    def reset_transient(self):
        self._hover_open_timer.stop()
        self._hover_close_timer.stop()
        self._toast_timer.stop()
        self._loading = False
        self._pending_refresh = False
        self._partial = False
        self._toast_text = ""
        self._toast_retryable = False
        self._reexpand_after_refresh = False
        self._expanded = False
        self._pinned = False
        self._sync_refresh_buttons()

    def set_theme(self, mode: str):
        self._theme = mode
        if self.owner.cands and self._order:
            self._rebuild_rows()
        self._apply_style()

    def set_glow_enabled(self, on: bool):
        on = bool(on)
        if self._glow_enabled != on:
            self._glow_enabled = on
            self._apply_style()

    def set_expand_dir(self, direction: str):
        if direction != self._expand_dir:
            self._expand_dir = direction
            self._update_expand_label()

    def collapsed_height(self, for_width: int | None = None) -> int:
        w = max(280, int(for_width or self.width()))
        self.compactBar.setFixedWidth(w)
        if self.compactBar.layout():
            self.compactBar.layout().activate()
        h = self.compactBar.heightForWidth(w)
        if h <= 0:
            h = self.compactBar.sizeHint().height()
        return max(44, min(72, h if h > 10 else 44))

    def expanded_height(self, for_width: int | None = None) -> int:
        if self._loading or not self.owner.cands:
            return self.collapsed_height(for_width)
        w = max(280, int(for_width or self.width()))
        self.expandedPanel.setFixedWidth(w)
        if self.expandedPanel.layout():
            self.expandedPanel.layout().activate()
        h = self.expandedPanel.heightForWidth(w)
        if h <= 0:
            h = self.expandedPanel.sizeHint().height()
        if h > 40:
            return max(112, min(240, h))
        return max(118, 30 + len(self._order) * 30)

    def _apply_style(self):
        pal = _THEMES[self._theme]
        badge_bg, badge_fg = pal["accent_bg"], pal["accent_text"]
        if self._badge_level == "warn":
            badge_bg, badge_fg = pal["warn_bg"], pal["warn"]
        elif self._badge_level == "danger":
            badge_bg, badge_fg = pal["danger_bg"], pal["danger"]
        elif self._badge_level == "busy":
            badge_bg, badge_fg = pal["mibo_bg"], pal["mibo"]

        radius = 16 if self._expanded else 22
        card_border = pal["border"] if self._glow_enabled else pal["border_subtle"]
        primary_row_bg = "rgba(59, 130, 246, 20)" if self._theme == "light" else "rgba(99, 102, 241, 38)"
        primary_row_hover = "rgba(59, 130, 246, 32)" if self._theme == "light" else "rgba(99, 102, 241, 56)"
        pending_border = "rgba(59, 130, 246, 84)" if self._theme == "light" else "rgba(96, 165, 250, 110)"
        self.card.setStyleSheet(
            f"QFrame#lyricsCard {{ background: {pal['pill_bg']}; border: 1px solid {card_border}; border-radius: {radius}px; }}"
            f"QLabel#moodBadge {{ background: {badge_bg}; color: {badge_fg}; border-radius: 11px; "
            f"padding: 0 9px; font-size: 11px; font-weight: 500; }}"
            f"QLabel#primaryLineText {{ color: {pal['text_strong']}; font-size: 13px; font-weight: 400; background: transparent; }}"
            f"QLabel#popoverHeader {{ color: {pal['muted']}; font-size: 11px; font-weight: 500; background: transparent; }}"
            f"QPushButton#refreshPill {{ background: {pal['hover_css']}; color: {pal['text']}; "
            f"border: 1px solid {pal['border_subtle']}; border-radius: 9px; padding: 0 8px; font-size: 11px; font-weight: 500; }}"
            f"QPushButton#refreshPill:hover {{ background: {_INDIGO}; color: #ffffff; border-color: {_INDIGO}; }}"
            f"QPushButton#refreshPill[pending=\"true\"] {{ background: {pal['mibo_bg']}; color: {pal['active_fg']}; "
            f"border: 1px solid {pending_border}; font-weight: 600; }}"
            f"QPushButton#refreshPill[pending=\"true\"]:hover {{ background: {_INDIGO}; color: #ffffff; border-color: {_INDIGO}; }}"
            f"QPushButton#expandPill {{ background: {pal['hover_css']}; color: {pal['muted']}; "
            f"border: none; border-radius: 9px; padding: 0 9px; font-size: 11px; }}"
            f"QPushButton#expandPill:hover {{ color: {pal['text_strong']}; }}"
            f"QPushButton#closeMini {{ background: transparent; color: {pal['muted']}; border: none; "
            f"border-radius: 9px; font-size: 15px; padding-bottom: 1px; }}"
            f"QPushButton#closeMini:hover {{ background: {pal['hover_css']}; color: {pal['text_strong']}; }}"
            f"QFrame#candRowPrimary {{ background: {primary_row_bg}; border: none; border-radius: 10px; }}"
            f"QFrame#candRowPrimary:hover {{ background: {primary_row_hover}; }}"
            f"QFrame#candRow {{ background: transparent; border: none; border-radius: 10px; }}"
            f"QFrame#candRow:hover {{ background: {pal['hover_css']}; }}"
            f"QLabel#candTagPrimary {{ color: {pal['active_fg']}; font-size: 10.5px; font-weight: 600; background: transparent; }}"
            f"QLabel#candTag {{ color: {pal['muted']}; font-size: 10.5px; font-weight: 500; background: transparent; }}"
            f"QLabel#candTextPrimary {{ color: {pal['text_strong']}; font-size: 13.5px; font-weight: 400; background: transparent; }}"
            f"QLabel#candText {{ color: {pal['text']}; font-size: 13px; font-weight: 400; background: transparent; }}"
        )

    def _clear_rows(self):
        while self.rowsWrap.count():
            item = self.rowsWrap.takeAt(0)
            w = item.widget()
            if w is not None:
                # deleteLater 要等事件循环，先让旧建议立即停止显示和接收点击。
                w.hide()
                w.deleteLater()

    def _sync_exact_height(self):
        """强制将外层窗口高度精准贴合当前可见面板，彻底根除大块空白矩形！"""
        self.root.activate()
        target_h = self.expanded_height() if self._expanded else self.collapsed_height()
        self.setFixedHeight(target_h)
        self.owner._reposition_windows(force=True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        w = max(280, self.width())
        self.compactBar.setFixedWidth(w)
        self.expandedPanel.setFixedWidth(w)

    def set_loading(self, text: str = "正在整理回复…"):
        self._hover_open_timer.stop()
        self._hover_close_timer.stop()
        self._toast_timer.stop()
        self._loading = True
        self._pinned = False
        self._expanded = False
        self._pending_refresh = False
        self._partial = False
        self._toast_text = ""
        self._toast_retryable = False
        self._clear_rows()
        self.expandedPanel.hide()
        self.compactBar.show()
        self._sync_refresh_buttons()
        self._badge_level = "busy"
        self.badge.setText("● 整理中")
        self.badge.setToolTip("")
        self.primaryLabel.setToolTip("")
        self.primaryLabel.setText(text)
        self.expandBtn.hide()
        self._apply_style()
        self._sync_exact_height()

    def set_pending_refresh(self, pending: bool):
        self._pending_refresh = bool(pending) and not self._loading and bool(self.owner.cands)
        self._sync_refresh_buttons()
        if self.isVisible():
            self._sync_exact_height()

    def show_toast(self, text: str, level: str = "normal", duration_ms: int = 1500,
                   hide_after: bool = True, show_retry: bool = False):
        self._hover_open_timer.stop()
        self._loading = False
        self._toast_text = text
        self._toast_retryable = bool(show_retry)
        self._reexpand_after_refresh = False
        self._expanded = False
        self._pinned = False
        self.expandedPanel.hide()
        self.compactBar.show()
        self._badge_level = level
        self.badge.setText("✓ 已填入" if level == "normal" else ("!" if level == "danger" else "● 提示"))
        self.badge.setToolTip("")
        self.primaryLabel.setToolTip("")
        self.primaryLabel.setText(text)
        self.expandBtn.hide()
        self._sync_refresh_buttons()
        self._apply_style()
        self._sync_exact_height()
        self._toast_timer.stop()
        if duration_ms > 0:
            self._hide_after_toast = hide_after
            self._toast_timer.start(duration_ms)

    def _clear_toast(self):
        self._toast_text = ""
        self._toast_retryable = False
        if getattr(self, "_hide_after_toast", True):
            self.hide()
            self.owner._refresh_recall_pill()
        elif self.owner.cands and self._order and self.owner._current:
            self.render_current()
        else:
            self.hide()
            self.owner._refresh_recall_pill()

    def stage_results(self, order: list[int], best_index: int, scores: list[float | None],
                      summary_line: str, header_hint: str, badge_text: str, badge_level: str,
                      *, partial: bool = False, scene: str = "", pending_refresh: bool = False):
        """仅回填结果状态供提示结束后恢复展示，不立刻覆盖当前错误提示。"""
        self._order = list(order)
        self._best_index = best_index
        self._scores = list(scores)
        self._summary_line = summary_line
        self._header_hint = header_hint
        self._badge_text = badge_text
        self._badge_level = badge_level
        self._partial = bool(partial)
        self._scene = str(scene or "")
        self._pending_refresh = bool(pending_refresh)

    def set_results(self, order: list[int], best_index: int, scores: list[float | None],
                    summary_line: str, header_hint: str, badge_text: str, badge_level: str,
                    preserve_expand: bool = False, partial: bool = False, scene: str = "",
                    pending_refresh: bool = False):
        self._toast_timer.stop()
        self._loading = False
        self._toast_text = ""
        self._toast_retryable = False
        self.stage_results(
            order, best_index, scores, summary_line, header_hint, badge_text, badge_level,
            partial=partial, scene=scene, pending_refresh=pending_refresh,
        )
        if not preserve_expand:
            if self._reexpand_after_refresh and not self._partial and len(self._order) > 1:
                self._expanded = True
                self._pinned = True
                self._reexpand_after_refresh = False
            else:
                self._pinned = False
                self._expanded = False
                if not self._partial:
                    self._reexpand_after_refresh = False
        self.render_current()

    def render_current(self):
        if self._loading or not self.owner.cands or not self._order:
            self.hide()
            return
        top_idx = self._order[0]
        top_text = self.owner.cands[top_idx]
        self.badge.setText(self._badge_text)
        self.badge.setToolTip(self._summary_line)
        # 完整展示（自动优雅折成最多 2 行，超长 48 字才温和省略，绝不 9 字就截断！）
        shown = top_text if len(top_text) <= 46 else top_text[:45] + "…"
        self.primaryLabel.setText(shown)
        self.primaryLabel.setToolTip(top_text)
        self.headerLabel.setText(self._header_hint)
        self.headerLabel.setToolTip(self._summary_line)
        self.expandBtn.setVisible(len(self._order) > 1)
        self._update_expand_label()
        self._sync_refresh_buttons()
        self._rebuild_rows()
        self.compactBar.setVisible(not self._expanded)
        self.expandedPanel.setVisible(self._expanded)
        self._apply_style()
        self._sync_exact_height()

    def _rebuild_rows(self):
        self._clear_rows()
        # 展开态按自然顺序从上到下完整列出全部 3 条（第 1 条推荐置顶高亮！）
        for pos, idx in enumerate(self._order, start=1):
            sc = self._scores[idx] if idx < len(self._scores) else None
            is_best = idx == self._best_index
            if is_best:
                tag = f"★ 推荐 · {round(sc * 100)}%" if sc is not None else "★ 推荐"
            else:
                tag = f"备选 {pos - 1} · {round(sc * 100)}%" if sc is not None else f"备选 {pos - 1}"
            row = _CandRow(
                self.owner.cands[idx], tag, is_best,
                on_fill=lambda i=idx: self._fill_and_close(i),
                on_copy=lambda i=idx: self.owner._copy(i),
                theme=self._theme,
                parent=self.expandedPanel,
            )
            self.rowsWrap.addWidget(row)

    def _update_expand_label(self):
        arrow = "▾" if self._expand_dir == "down" else "▴"
        n = len(self._order)
        self.expandBtn.setText(f"{n}条 {arrow}" if n > 1 else f"详情 {arrow}")

    def _try_hover_expand(self):
        if not self._loading and not self._toast_text and self.owner.cands and len(self._order) > 1:
            self.set_expanded(True)

    def set_expanded(self, expanded: bool):
        if expanded and (self._loading or not self.owner.cands or not self._order):
            expanded = False
        if self._expanded == expanded:
            return
        self._expanded = expanded
        self.compactBar.setVisible(not expanded)
        self.expandedPanel.setVisible(expanded)
        self._apply_style()
        self._sync_exact_height()

    def _toggle_pin_expand(self):
        self._pinned = not self._expanded
        self.set_expanded(not self._expanded)

    def _auto_collapse(self):
        if not self._pinned and not self.underMouse():
            self.set_expanded(False)

    def _fill_primary(self):
        if self._order and not self._loading:
            self._fill_and_close(self._order[0])

    def _fill_and_close(self, index: int):
        ok = self.owner._fill(index)
        if ok:
            self._pending_refresh = False
            self.refreshBtn.hide()
            self.expRefreshBtn.hide()
            tip = ("已填入评论框 · 请确认后手动发送" if self.owner.current_chat() == "朋友圈"
                   else "已填入聊天输入框 · 请确认后手动发送")
            self.show_toast(tip, level="normal", duration_ms=1400, hide_after=True)

    def _dismiss(self):
        self._pinned = False
        self._reexpand_after_refresh = False
        self._toast_timer.stop()
        self._toast_text = ""
        self._toast_retryable = False
        self.set_expanded(False)
        self.hide()
        self.owner._user_dismissed_lyrics = True
        self.owner._refresh_recall_pill()

    def enterEvent(self, event):
        self._hover_close_timer.stop()
        if not self._loading and self.owner.cands and not self._expanded and not self._toast_text:
            self._hover_open_timer.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover_open_timer.stop()
        if self._expanded and not self._pinned:
            self._hover_close_timer.start()
        super().leaveEvent(event)

    def wheelEvent(self, event):
        if not self._loading and self.owner.cands and len(self._order) > 1:
            if not self._expanded:
                self.set_expanded(True)
            else:
                step = 1 if event.angleDelta().y() < 0 else -1
                self._order = self._order[step:] + self._order[:step]
                self.render_current()
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self._dismiss()
            return
        super().keyPressEvent(event)


class Overlay:
    """蓝紫流线侧耳 + 蓝紫细边框 + 方案 D 歌词条 + 横向设置窗 + 系统托盘常驻协调器。"""

    def __init__(self, on_fill, on_toggle_capture=None, on_target_change=None, result_of=None,
                 on_toggle_debug=None, on_language_changed=None, on_toggle_sync=None,
                 on_toggle_reply_mute=None, on_manual_refresh=None,
                 on_relationship_change=None, on_name_corrected=None):
        # 在创建首个窗口前声明独立身份，避免任务栏把源码启动的 Jev 归入 Python / IDLE。
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(window_track.APP_ID)
        self.app = QApplication.instance() or QApplication([])
        self.app.setApplicationName(window_track.APP_NAME)
        self.app_icon = QIcon(window_track.APP_ICON)
        self.app.setWindowIcon(self.app_icon)
        # 后台静默运行核心：关闭设置页或隐藏挂件绝不退出进程！
        self.app.setQuitOnLastWindowClosed(False)
        self._theme_pref = settings.theme()  # "light" | "dark" | "auto"
        self._host_theme = "light"
        self._theme = self._resolve_theme()
        setTheme(Theme.DARK if self._theme == "dark" else Theme.LIGHT)
        setThemeColor(_INDIGO, save=False)

        self.on_fill = on_fill
        self.on_toggle_capture = on_toggle_capture
        self.on_target_change = on_target_change
        self.on_toggle_debug = on_toggle_debug
        self.on_language_changed = on_language_changed
        self.on_toggle_sync = on_toggle_sync
        self.on_toggle_reply_mute = on_toggle_reply_mute
        self.on_manual_refresh = on_manual_refresh
        self.on_relationship_change = on_relationship_change
        self.on_name_corrected = on_name_corrected
        self.result_of = result_of

        self.cands: list[str] = []
        self._busy = False
        self._current = False
        self._capture_on = True
        self._user_dismissed_lyrics = False
        self._has_update = False
        self._sample_count = 0

        self.feeds: dict[str, list] = {}
        self.counts: dict[str, int] = {}
        self.hers: dict[str, str] = {}
        self.targets: dict[str, tuple[list[str], str | None]] = {}
        self._chat = ""
        self._shown = ""

        self._host_hwnd: int | None = None
        self._host_area: tuple | None = None
        self._host_rect_logical: window_track.Rect | None = None
        self._last_phys_rect: window_track.Rect | None = None
        self._host_visible = True

        self.glow = _GlowFrame()
        self.rail = _DockedRail(self)
        self.win = self.rail
        self.lyrics = _LyricsBar(self)
        self.settings_win = SettingsWindow(self)
        self.settings_win.apply_theme(self._theme, self._theme_pref)
        self.settings_win.load()

        self._init_tray()
        self._refresh_rail_buttons()
        self._position_fallback()
        self.rail.show()

        self._track_timer = QTimer(self.rail)
        self._track_timer.setInterval(70)
        self._track_timer.timeout.connect(self._track_host)
        self._track_timer.start()

    # ---------- 系统托盘（后台静默运行） ----------
    def _init_tray(self):
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.app_icon, self.app)
        self.tray.setToolTip("Jev 伴聊 · 后台运行中")
        menu = QMenu()
        self._tray_status = QAction("伴聊进行中", menu)
        self._tray_status.setEnabled(False)
        menu.addAction(self._tray_status)
        menu.addSeparator()

        self._tray_toggle = QAction("暂停伴聊", menu)
        self._tray_toggle.triggered.connect(self._toggle_capture_from_rail)
        menu.addAction(self._tray_toggle)

        act_cfg = QAction("打开设置", menu)
        act_cfg.triggered.connect(self.open_settings)
        menu.addAction(act_cfg)

        act_dir = QAction("打开聊天记录目录", menu)
        act_dir.triggered.connect(self._open_collected_dir)
        menu.addAction(act_dir)

        act_theme = QAction("切换浅色 / 深色", menu)
        act_theme.triggered.connect(self.toggle_theme)
        menu.addAction(act_theme)

        menu.addSeparator()
        act_quit = QAction("退出 Jev 伴聊", menu)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self.open_settings()

    # ---------- 主题与边框 ----------
    def _resolve_theme(self) -> str:
        if self._theme_pref == "auto":
            return "dark" if self._host_theme == "dark" else "light"
        return "dark" if self._theme_pref == "dark" else "light"

    def _apply_effective_theme(self):
        resolved = self._resolve_theme()
        self._theme = resolved
        setTheme(Theme.DARK if resolved == "dark" else Theme.LIGHT)
        self.rail.set_theme(resolved)
        self.lyrics.set_theme(resolved)
        self.settings_win.apply_theme(resolved, self._theme_pref)
        self._refresh_rail_buttons()

    def toggle_theme(self):
        self.set_theme("dark" if self._theme == "light" else "light")

    def set_theme(self, mode: str):
        m = str(mode or "light").strip().lower()
        self._theme_pref = m if m in ("light", "dark", "auto") else "light"
        try:
            settings.set_theme(self._theme_pref)
        except Exception:
            pass
        self._apply_effective_theme()

    def set_host_theme(self, mode: str):
        """接收子进程按聊天窗底色亮度算出的主题；当用户选择「跟随聊天窗」时自动联动。"""
        detected = "dark" if str(mode).strip().lower() == "dark" else "light"
        if detected == self._host_theme:
            return
        self._host_theme = detected
        if self._theme_pref == "auto":
            self._apply_effective_theme()

    def _refresh_glow_visibility(self):
        glow_on = settings.glow_border()
        self.rail.set_glow_enabled(glow_on)
        self.lyrics.set_glow_enabled(glow_on)
        want = (
            bool(self._host_hwnd)
            and self._host_visible
            and self._capture_on
            and glow_on
            and self._host_rect_logical is not None
            and self._last_phys_rect is not None
        )
        if want:
            self.glow.fit_to_host(self._host_rect_logical, self._last_phys_rect, self.rail)
        else:
            self.rail.set_joined_outline(False)
            self.glow.hide()

    # ---------- 微信窗口定位与全场景边界自适应 ----------
    def set_host_hwnd(self, hwnd: int | None):
        self._host_hwnd = hwnd
        self._last_phys_rect = None
        self._host_visible = False
        self._host_rect_logical = None
        self.glow.hide()
        self.rail.hide()
        self.lyrics.hide()
        if hwnd:
            self._track_host()
        elif self.tray is None:
            self._position_fallback()
            self.rail.show()

    def set_host_area(self, area: tuple | None):
        self._host_area = area
        if self.lyrics.isVisible():
            self._reposition_windows(force=True)

    def _own_hwnds(self) -> set[int]:
        out = set()
        for w in (self.rail, self.lyrics, self.settings_win, self.glow):
            try:
                if w.isVisible():
                    out.add(int(w.winId()))
            except Exception:
                pass
        return out

    def _phys_to_logical(self, phys: window_track.Rect) -> tuple[window_track.Rect, window_track.Rect, float]:
        cx, cy = (phys.left + phys.right) // 2, (phys.top + phys.bottom) // 2
        chosen = self.app.primaryScreen()
        for scr in self.app.screens():
            g = scr.geometry()
            dpr = scr.devicePixelRatio() or 1.0
            # Windows 上 Qt 保留显示器的物理原点，仅缩放屏内距离。
            sx0, sy0 = g.left(), g.top()
            sx1, sy1 = sx0 + round(g.width() * dpr), sy0 + round(g.height() * dpr)
            if sx0 <= cx < sx1 and sy0 <= cy < sy1:
                chosen = scr
                break
        dpr = chosen.devicePixelRatio() or 1.0
        ox, oy = chosen.geometry().left(), chosen.geometry().top()
        ag = chosen.availableGeometry()
        screen_rc = window_track.Rect(ag.left(), ag.top(), ag.left() + ag.width(), ag.top() + ag.height())
        win_rc = window_track.Rect(
            ox + round((phys.left - ox) / dpr), oy + round((phys.top - oy) / dpr),
            ox + round((phys.right - ox) / dpr), oy + round((phys.bottom - oy) / dpr),
        )
        return win_rc, screen_rc, dpr

    def _position_fallback(self):
        ag = self.app.primaryScreen().availableGeometry()
        self.rail.move(ag.right() - self.rail.width() - 16, ag.top() + 80)
        lw = min(500, max(320, ag.width() - 120))
        lh = self.lyrics.expanded_height() if self.lyrics._expanded else self.lyrics.collapsed_height()
        self.lyrics.setFixedWidth(lw)
        self.lyrics.resize(lw, lh)
        self.lyrics.move(ag.left() + (ag.width() - lw) // 2, ag.bottom() - lh - 28)

    def _sync_z_order(self):
        """将挂件与边框严格插在微信正上方一层，避免凌驾于贴图/截图工具或设置窗之上。"""
        if not self._host_hwnd or not self._host_visible:
            return
        hwnds = []
        # 穿透层在挂耳底色上方，保证描边的内半边可见。
        for w in (self.lyrics, self.glow, self.rail):
            try:
                if w.isVisible():
                    hwnds.append(int(w.winId()))
            except Exception:
                pass
        if not hwnds:
            return
        keep_above = set()
        try:
            if self.settings_win.isVisible():
                keep_above.add(int(self.settings_win.winId()))
        except Exception:
            pass
        window_track.sync_z_order_with_host(self._host_hwnd, hwnds, keep_above_hwnds=keep_above)

    def _track_host(self):
        if not self._host_hwnd:
            return
        visible, phys = window_track.get_host_state(self._host_hwnd, self._own_hwnds())
        if not visible:
            if self._host_visible:
                self._host_visible = False
                self.glow.hide()
                self.rail.hide()
                self.lyrics.hide()
            return
        was_hidden = not self._host_visible
        self._host_visible = True
        if not self.rail.isVisible():
            self.rail.show()
        if was_hidden and self.cands and not self._user_dismissed_lyrics and self._should_show_lyrics():
            self.lyrics.show()
        if phys != self._last_phys_rect or was_hidden:
            self._last_phys_rect = phys
            self._reposition_windows(force=True)
        self._sync_z_order()

    def _reposition_windows(self, force: bool = False):
        if not self._host_hwnd or self._last_phys_rect is None:
            if force and not self._host_hwnd:
                self._position_fallback()
            return
        win_rc, screen_rc, dpr = self._phys_to_logical(self._last_phys_rect)
        self._host_rect_logical = win_rc

        old_height = self.rail.height()
        rp = window_track.compute_rail_placement(win_rc, screen_rc, self.rail.width(), old_height)
        self.rail.set_side(rp.side)
        if self.rail.height() != old_height:
            rp = window_track.compute_rail_placement(win_rc, screen_rc, self.rail.width(), self.rail.height())
        if rp.side == "inner_right" and self.rail._manual_offset is not None:
            mx = max(screen_rc.left + 6, min(win_rc.left + self.rail._manual_offset.x(),
                                             screen_rc.right - self.rail.width() - 6))
            my = max(screen_rc.top + 6, min(win_rc.top + self.rail._manual_offset.y(),
                                            screen_rc.bottom - self.rail.height() - 6))
            self.rail.move(mx, my)
        else:
            self.rail.move(rp.x, rp.y)
            self.rail.align_to_host()

        self._refresh_glow_visibility()

        area_logical = None
        if self._host_area and len(self._host_area) >= 4:
            area_logical = tuple(round(int(v) / dpr) for v in self._host_area[:4])

        # 先按底边理想宽度计算展开高度，避免从窄右侧（440px）回到底部（560px）时因旧窄宽折行而误判装不下
        if area_logical is not None:
            est_w = min(560, max(280, int(area_logical[2]) - int(area_logical[0]) - 20))
        else:
            est_w = min(560, max(280, int(win_rc.width * 0.72) - 24))
        ch = self.lyrics.collapsed_height(for_width=est_w)
        eh = self.lyrics.expanded_height(for_width=est_w)
        lp = window_track.compute_lyrics_placement(
            win_rc, screen_rc, area_logical, ch, eh, expanded=self.lyrics._expanded
        )
        # 若最终落在更窄的侧边，再按实际目标宽度重算一次精确高度并贴紧锚点
        if lp.width != est_w:
            ch = self.lyrics.collapsed_height(for_width=lp.width)
            eh = self.lyrics.expanded_height(for_width=lp.width)
            lp = window_track.compute_lyrics_placement(
                win_rc, screen_rc, area_logical, ch, eh, expanded=self.lyrics._expanded
            )
        self.lyrics.set_expand_dir(lp.expand_dir)
        target_h = eh if self.lyrics._expanded else ch
        self.lyrics.setFixedWidth(lp.width)
        self.lyrics.setFixedHeight(target_h)
        self.lyrics.move(lp.x, lp.y)
        self._sync_z_order()

    # ---------- 侧耳状态同步 ----------
    def _refresh_rail_buttons(self):
        pal = _THEMES[self._theme]
        chat = self.current_chat()
        in_moments = chat == settings.MOMENTS_TITLE
        synced = settings.is_chat_synced(chat) if chat else False
        muted_reply = settings.is_chat_reply_muted(chat)
        chat_companion_on = self._capture_on and not muted_reply

        if in_moments:
            self.rail.chatBtn.set_state("评论", dot_color=pal["accent" if chat_companion_on else "gray_dot"],
                                        active=chat_companion_on, muted=not chat_companion_on)
            self.rail.chatBtn.setToolTip("点击关闭朋友圈评论建议" if chat_companion_on else "点击开启朋友圈评论建议")
        elif chat_companion_on:
            self.rail.chatBtn.set_state("伴聊", dot_color=pal["accent"], active=True, muted=False)
            tip_chat = (f"「{chat}」伴聊已开启 · 点击关闭（自动记住本会话设置）"
                        if chat else "伴聊已开启 · 点开聊天会话后可按对话单独开关")
            self.rail.chatBtn.setToolTip(tip_chat)
        elif not self._capture_on:
            self.rail.chatBtn.set_state("伴聊", dot_color=pal["gray_dot"], active=False, muted=True)
            self.rail.chatBtn.setToolTip("全局采集已暂停 · 点击恢复伴聊")
        else:
            self.rail.chatBtn.set_state("伴聊", dot_color=pal["gray_dot"], active=False, muted=True)
            tip_off = (f"「{chat}」伴聊已关闭 · 点击开启（自动记住本会话设置）"
                       if chat else "新对话默认关闭伴聊 · 点开对话后点击开启")
            self.rail.chatBtn.setToolTip(tip_off)
        # 外缘边框仅在全局暂停时切换灰框，保证微光细框与挂耳无缝连贯
        self.rail.set_paused(not self._capture_on)

        # 挂耳「关系」快捷按钮：动态显示当前会话关系（最多 2 字保持纤细对齐）
        eff_rel = settings.relationship_for(chat)
        full_rel_lbl = settings.relationship_label(eff_rel)
        short_rel_lbl = full_rel_lbl[:2] if len(full_rel_lbl) > 2 else full_rel_lbl
        has_custom_rel = settings.has_chat_relationship(chat)
        self.rail.relBtn.set_state(
            short_rel_lbl,
            dot_color=None,
            active=has_custom_rel and self._capture_on,
            muted=not self._capture_on,
        )
        if chat:
            src_note = "已单独记住" if has_custom_rel else "沿用全局默认"
            self.rail.relBtn.setToolTip(f"「{chat}」关系：{full_rel_lbl}（{src_note}）\n点击 1 秒切换关系并自动记住")
        else:
            self.rail.relBtn.setToolTip(f"默认关系：{full_rel_lbl}\n点开对话后可按会话单独切换并记住")

        self.rail.syncBtn.setEnabled(not in_moments)
        if synced and self._capture_on:
            self.rail.syncBtn.set_state("同步", dot_color=pal["mibo"], active=True, muted=False)
            extra = "（本会话已关伴聊，静默仅同步）" if muted_reply else ""
            self.rail.syncBtn.setToolTip(f"「{chat}」同步已开启{extra}\n点击关闭 · 自动记住本会话设置")
        else:
            self.rail.syncBtn.set_state("同步", dot_color=None, active=False, muted=True)
            if in_moments:
                tip = "仅聊天会话支持同步"
            elif not self._capture_on:
                tip = "全局采集已暂停"
            else:
                tip = f"点击开启「{chat}」聊天记录本地同步" if chat else "打开聊天会话后可在此一键开启同步"
            self.rail.syncBtn.setToolTip(tip)

        self.rail.settingsBtn.set_state("设置", dot_color="#f43f5e" if self._has_update else None,
                                        active=False, muted=False)
        if self._has_update and self.settings_win._update_info:
            latest, _ = self.settings_win._update_info
            self.rail.settingsBtn.setToolTip(f"发现新版本 v{latest} · 点击打开设置")
        else:
            self.rail.settingsBtn.setToolTip("打开设置")

        if self.tray is not None:
            if not self._capture_on:
                st = "全局采集已暂停"
            elif not self._host_hwnd:
                st = "等待聊天窗口"
            elif in_moments:
                st = "评论建议已关闭" if muted_reply else "评论建议已开启"
            elif chat and muted_reply:
                st = "当前会话伴聊已关闭"
            else:
                st = "伴聊进行中"
            self._tray_status.setText(f"{st} · {chat}" if chat else st)
            self._tray_toggle.setText("暂停全局采集" if self._capture_on else "恢复全局采集")
        self._refresh_glow_visibility()
        self._refresh_recall_pill()

    def _refresh_recall_pill(self):
        show_recall = (
            bool(self.cands)
            and self._current
            and self._should_show_lyrics()
            and not self.lyrics.isVisible()
            and not self.rail._collapsed
        )
        if show_recall:
            self.rail.recallBtn.setText(f"{len(self.cands)}条")
            self.rail.recallBtn.setToolTip("点击重新展开刚才的回复建议")
        old_height = self.rail.height()
        self.rail.recallBtn.setVisible(show_recall)
        self.rail._sync_size()
        if self.rail.height() != old_height and self._host_visible and self._last_phys_rect:
            self._reposition_windows()

    def _toggle_chat_companion_from_rail(self):
        """挂耳「伴聊」按钮：按当前会话切换伴聊开/关并持久化记住（若全局采集已暂停则先恢复全局采集）。"""
        if not self._capture_on:
            self.set_capture(True)
            if self.on_toggle_capture:
                self.on_toggle_capture(True)
            chat = self.current_chat()
            if chat and settings.is_chat_reply_muted(chat):
                self._set_chat_reply_enabled(chat, True)
            return
        chat = self.current_chat()
        if not chat:
            self.lyrics.show_toast("尚未识别到聊天会话，请先点开任意聊天窗口", level="warn", duration_ms=2000)
            self._show_lyrics_bar(force_toast=True)
            return
        currently_enabled = not settings.is_chat_reply_muted(chat)
        self._set_chat_reply_enabled(chat, not currently_enabled)

    def correct_chat_name(self, old: str, new: str, *, merge: bool = False) -> str:
        """保留正在查看的会话上下文，不把两段历史拼成一个对话。"""
        current = self.current_chat()
        if not merge and new and new != old and settings.conversation_name(new) == new and (
            new == current or new in self.feeds or new in self.targets
            or os.path.isfile(collector.chat_file_path(new))
        ):
            raise settings.ChatNameConflict("已有同名会话")
        target = settings.correct_chat_name(old, new, merge=merge)
        if self.on_name_corrected:
            self.on_name_corrected(old, target)
        for mapping in (self.feeds, self.hers, self.counts, self.targets):
            if old in mapping:
                value = mapping.pop(old)
                if current == old or target not in mapping:
                    mapping[target] = value
        if current == old:
            self.set_chat(target)
        elif current == target:
            self.show_cached(None)
            self._refresh_rail_buttons()
        return target

    def _apply_chat_relationship(self, chat: str, rel_value: str | None):
        """保存当前会话（或全局）关系，刷新挂耳与设置页，并通知主流程立即重算建议。"""
        if chat:
            settings.set_chat_relationship(chat, rel_value)
            eff = settings.relationship_for(chat)
        else:
            if rel_value:
                settings.save(relationship_text=rel_value)
            eff = settings.relationship()
        self._refresh_rail_buttons()
        if self.settings_win.isVisible() and not self.settings_win.has_pending_edits():
            self.settings_win.load()
        if self.on_relationship_change:
            self.on_relationship_change(chat, eff)

    def _prompt_custom_relationship(self, chat: str):
        cur_lbl = settings.relationship_label(settings.relationship_for(chat))
        title = f"为「{chat}」设置自定义关系" if chat else "设置默认自定义关系"
        text, ok = QInputDialog.getText(
            self.rail, title, "输入关系名称（如：甲方 / 导师 / 领导 / 长辈）：", text=cur_lbl
        )
        if ok and text.strip():
            self._apply_chat_relationship(chat, text.strip())

    def _open_relation_picker(self):
        """点击挂耳关系按钮弹出苹果风轻量快捷选单，1 秒按对话切换并记住关系。"""
        chat = self.current_chat()
        eff = settings.relationship_for(chat)
        has_custom = settings.has_chat_relationship(chat)
        pal = _THEMES[self._theme]

        menu = QMenu(self.rail)
        menu.setStyleSheet(
            f"QMenu {{ background: {pal['card']}; color: {pal['text_strong']}; "
            f"border: 1px solid {pal['border_subtle']}; border-radius: 10px; padding: 5px; "
            f"font-size: 12px; }}"
            f"QMenu::item {{ padding: 6px 20px 6px 12px; border-radius: 6px; }}"
            f"QMenu::item:selected {{ background: {_BLUE}; color: #ffffff; }}"
            f"QMenu::item:disabled {{ color: {pal['muted']}; font-size: 11px; padding: 4px 10px; }}"
            f"QMenu::separator {{ height: 1px; background: {pal['border_subtle']}; margin: 4px 8px; }}"
        )

        hdr_txt = f"「{chat}」关系（自动记住）" if chat else "默认对话关系（全局）"
        hdr = QAction(hdr_txt, menu)
        hdr.setEnabled(False)
        menu.addAction(hdr)
        menu.addSeparator()

        preset_vals = {val for _, val in settings.RELATIONSHIP_PRESETS}
        for label, val in settings.RELATIONSHIP_PRESETS:
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(eff == val)
            act.triggered.connect(lambda _=False, v=val, c=chat: self._apply_chat_relationship(c, v))
            menu.addAction(act)

        if eff not in preset_vals:
            cur_custom = QAction(f"自定义：{settings.relationship_label(eff)}", menu)
            cur_custom.setCheckable(True)
            cur_custom.setChecked(True)
            cur_custom.triggered.connect(lambda _=False, c=chat: self._prompt_custom_relationship(c))
            menu.addAction(cur_custom)

        menu.addSeparator()
        custom_act = QAction("自定义关系…", menu)
        custom_act.triggered.connect(lambda _=False, c=chat: self._prompt_custom_relationship(c))
        menu.addAction(custom_act)

        if chat and has_custom:
            def_lbl = settings.relationship_label(settings.relationship())
            reset_act = QAction(f"恢复默认（{def_lbl}）", menu)
            reset_act.triggered.connect(lambda _=False, c=chat: self._apply_chat_relationship(c, None))
            menu.addAction(reset_act)

        # 优雅贴在挂耳按钮旁弹出
        btn = self.rail.relBtn
        if self.rail._side == "left":
            pt = btn.mapToGlobal(QPoint(btn.width() + 6, 0))
        else:
            mh = menu.sizeHint()
            scr = self.app.screenAt(btn.mapToGlobal(QPoint(0, 0))) or self.app.primaryScreen()
            ag = scr.availableGeometry()
            right_pt = btn.mapToGlobal(QPoint(btn.width() + 6, 0))
            if right_pt.x() + mh.width() <= ag.right() - 6:
                pt = right_pt
            else:
                pt = btn.mapToGlobal(QPoint(-mh.width() - 6, 0))
        menu.exec(pt)

    def _toggle_capture_from_rail(self):
        """全局暂停 / 恢复读屏采集（系统托盘 & 挂耳右键入口）。"""
        new_on = not self._capture_on
        self.set_capture(new_on)
        if self.on_toggle_capture:
            self.on_toggle_capture(new_on)

    def _toggle_sync_from_rail(self):
        chat = self.current_chat()
        if not chat:
            self.lyrics.show_toast("尚未识别到聊天会话，请先点开任意聊天窗口", level="warn", duration_ms=2000)
            self._show_lyrics_bar(force_toast=True)
            return
        self._set_chat_synced(chat, not settings.is_chat_synced(chat))

    def _set_chat_synced(self, chat: str, on: bool):
        settings.set_chat_synced(chat, on)
        self._refresh_rail_buttons()
        self.settings_win.refresh_sync_summary()
        if self.on_toggle_sync:
            self.on_toggle_sync(chat, on)

    def _set_chat_reply_enabled(self, chat: str, enabled: bool):
        settings.set_chat_reply_muted(chat, not enabled)
        if not enabled:
            self._busy = False
            self._current = False
            self.cands = []
            self.lyrics.reset_transient()
            self.lyrics.hide()
        else:
            self._user_dismissed_lyrics = False
        self._refresh_rail_buttons()
        self.settings_win.refresh_sync_summary()
        if self.on_toggle_reply_mute:
            self.on_toggle_reply_mute(chat, not enabled)

    def _pick_target(self, chat: str, name: str):
        senders, _ = self.targets.get(chat, ([], None))
        self.targets[chat] = (senders, name)
        if self.on_target_change:
            self.on_target_change(chat, name)

    def _trigger_manual_refresh(self):
        if self._busy or self.lyrics._loading or not self._capture_on:
            return
        chat = self.current_chat()
        if not chat or settings.is_chat_reply_muted(chat):
            return
        self.lyrics.set_pending_refresh(False)
        if self.on_manual_refresh:
            self.on_manual_refresh(chat)

    def _recall_lyrics(self):
        if self.cands:
            self._user_dismissed_lyrics = False
            self.lyrics.render_current()
            self._show_lyrics_bar()
            self._refresh_recall_pill()

    def _toggle_lyrics_visibility(self):
        if self.lyrics.isVisible():
            self.lyrics._dismiss()
        else:
            self._recall_lyrics()

    def _open_collected_dir(self):
        path = collector.collected_dir()
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception:
            pass

    def _should_show_lyrics(self) -> bool:
        if not self._capture_on or not self._host_visible:
            return False
        chat = self.current_chat()
        return bool(chat) and not settings.is_chat_reply_muted(chat)

    def _show_lyrics_bar(self, *, force_toast: bool = False):
        if not self._host_visible:
            return
        if not force_toast and not self._should_show_lyrics():
            self.lyrics.hide()
            self._refresh_recall_pill()
            return
        self._reposition_windows(force=True)
        self.lyrics.show()
        self._refresh_recall_pill()

    # ---------- 对外兼容 API ----------
    def has_active_suggestions(self) -> bool:
        """当前是否正有有效建议展示在界面上（供群聊待发保护判断）。"""
        return bool(self.cands) and self._current and self.lyrics.isVisible() and not self.lyrics._loading

    def set_pending_refresh(self, pending: bool):
        self.lyrics.set_pending_refresh(pending)

    def open_settings(self, tab: int | None = None):
        if not self.settings_win.isVisible() or not self.settings_win.has_pending_edits():
            self.settings_win.load()
        if tab is not None:
            self.settings_win._select_tab(tab)
        self.settings_win.show()
        self.settings_win.raise_()
        self.settings_win.activateWindow()
        self._sync_z_order()
        QTimer.singleShot(0, self._sync_z_order)

    def set_debug_switch(self, on: bool):
        self.settings_win.set_debug_switch(on)

    def set_sample_count(self, count: int):
        self._sample_count = int(count)
        self.settings_win.refresh_sample_nudge(self._sample_count)

    def refresh_persona_ui(self):
        self.settings_win.refresh_persona_summary()
        self.settings_win.refresh_sample_nudge(self._sample_count)

    def _fill(self, index: int) -> bool:
        if self._busy or not self._current or index >= len(self.cands):
            return False
        try:
            self.on_fill(self.cands[index])
            return True
        except Exception as e:
            import traceback
            self.log(f"[填入失败] {type(e).__name__}: {e}")
            self.log(f"[填入失败堆栈] {' '.join(traceback.format_exc().split())[:300]}")
            self.lyrics.show_toast("未能填入，请确认聊天窗口可见后重试，或点右侧复制", level="danger",
                                   duration_ms=2600, hide_after=False)
            self._show_lyrics_bar()
            return False

    def _copy(self, index: int):
        if index >= len(self.cands):
            return
        self.app.clipboard().setText(self.cands[index])
        self.lyrics.show_toast("已复制到剪贴板", level="normal", duration_ms=1300, hide_after=False)

    def set_update(self, latest: str, url: str):
        self._has_update = True
        self.settings_win.set_update_info(latest, url)
        self._refresh_rail_buttons()

    def set_capture(self, on: bool, reason: str = ""):
        self._capture_on = bool(on)
        if not self._capture_on:
            self._busy = False
            self.lyrics.reset_transient()
            self.lyrics.hide()
        self._refresh_rail_buttons()
        if not on and reason:
            self.log(reason)

    def set_busy(self, busy: bool, text: str | None = None):
        self._busy = bool(busy)
        if busy:
            self.invalidate_replies()
            if self._should_show_lyrics():
                self._user_dismissed_lyrics = False
                load_txt = text or ("正在看这条朋友圈并整理评论…" if self.current_chat() == "朋友圈"
                                    else "正在结合语境整理回复…")
                self.lyrics.set_loading(load_txt)
                self._show_lyrics_bar()
        else:
            self.lyrics._loading = False
            self.lyrics._sync_refresh_buttons()
            if (not self.cands or not self._current) and self.lyrics.isVisible() and not self.lyrics._toast_text:
                self.lyrics.hide()
                self._refresh_recall_pill()

    def invalidate_replies(self):
        self._current = False
        self._refresh_recall_pill()

    def set_status(self, text, kind: str = "idle", *, retryable: bool = False,
                   restore_result: dict | None = None, pending_refresh: bool = False):
        msg = text() if callable(text) else T(text)
        if kind == "error":
            self._busy = False
            if self._should_show_lyrics():
                prepared = self._prepare_result(restore_result) if restore_result else None
                if prepared is not None:
                    self.cands = prepared["cands"]
                    self._current = True
                    self.lyrics.stage_results(
                        prepared["order"], prepared["best"], prepared["scores"],
                        prepared["summary_line"], prepared["header_hint"],
                        prepared["badge_text"], prepared["badge_level"],
                        partial=prepared["partial"], scene=prepared["scene"],
                        pending_refresh=pending_refresh,
                    )
                    self.lyrics.show_toast(msg, level="danger", duration_ms=3200,
                                           hide_after=False, show_retry=retryable)
                else:
                    self.lyrics.show_toast(msg, level="danger", duration_ms=3200,
                                           hide_after=True, show_retry=retryable)
                self._show_lyrics_bar(force_toast=True)
        elif kind == "warning" and ("密钥" in msg or "模型" in msg or "CLI" in msg):
            if self._should_show_lyrics():
                keep_existing = bool(self.cands and self._current)
                self.lyrics.show_toast(msg, level="warn", duration_ms=3200, hide_after=not keep_existing)
                self._show_lyrics_bar(force_toast=True)
        elif "你已回复" in msg:
            self.lyrics.reset_transient()
            self.lyrics.hide()
            self._refresh_recall_pill()

    @staticmethod
    def _feed_text(line):
        if isinstance(line, str):
            text = line
        else:
            who, name, body, ts = line
            speaker = (name or T("对方")) if who == "her" else T("我")
            # 用 Qt 行分隔符保留段落，一个气泡只占一条记录，达到上限时整条淘汰。
            body = body.replace("\r\n", "\n").replace("\n", "\u2028")
            text = f"{ts}  {speaker}: {body}"
        return text

    def log(self, line):
        self.settings_win.feed.appendPlainText(self._feed_text(line))

    def show_timeline(self, chat, entries):
        """补录内容按消息顺序插入；正常来信只追加，避免每次刷新整份记录。"""
        today = datetime.now().date()
        lines = [(*e.message, e.display_time(today)) for e in entries[-_LOG_LINES:]]
        previous = self.feeds.get(chat, [])
        self.feeds[chat] = lines
        self.counts[chat] = len(entries)
        self.hers[chat] = next((e.message[2] for e in reversed(entries) if e.message[0] == "her"), "")
        if chat != self._shown or lines == previous:
            return
        if previous and lines[:len(previous)] == previous:
            for entry in lines[len(previous):]:
                self.log(entry)
            return
        feed = self.settings_win.feed
        bar = feed.verticalScrollBar()
        distance = bar.maximum() - bar.value()
        feed.setPlainText("\n".join(self._feed_text(entry) for entry in lines))
        bar.setValue(max(0, bar.maximum() - distance))

    def log_message(self, who, text, name="", timestamp=None, chat=None):
        chat = chat or self._shown
        timestamp = timestamp or datetime.now().strftime("%H:%M")
        self.counts[chat] = self.counts.get(chat, 0) + 1
        lines = self.feeds.setdefault(chat, [])
        lines.append((who, name, text, timestamp))
        del lines[:-_LOG_LINES]
        if who == "her":
            self.hers[chat] = text
        if chat == self._shown:
            self.log(lines[-1])

    def current_chat(self) -> str:
        return self._shown

    def set_chat(self, title: str):
        changed = title != self._shown or title != self._chat
        self._chat = title
        self._shown = title
        if changed:
            self._busy = False
            self._user_dismissed_lyrics = False
            self.lyrics.reset_transient()
            self.settings_win.feed.clear()
            for entry in self.feeds.get(title, []):
                self.log(entry)
            self._refresh_rail_buttons()
            self.settings_win.refresh_sync_summary()
            self.settings_win.refresh_persona_summary()
            cached = self.result_of(title) if title and self.result_of else None
            self.show_cached(cached)

    def set_targets(self, chat: str, senders: list[str], current: str | None):
        self.targets[chat] = (list(senders), current)

    def show_cached(self, result):
        if result and self._should_show_lyrics():
            self.show(result)
        else:
            self.cands = []
            self._current = False
            self.lyrics.reset_transient()
            self.lyrics.hide()
            self._refresh_recall_pill()

    def _prepare_result(self, result: dict) -> dict | None:
        cands = list((result or {}).get("candidates") or [])
        if not cands:
            return None
        best = result.get("best_index", 0)
        if best not in range(len(cands)):
            best = 0
        raw_scores = result.get("scores") or []
        scores = [raw_scores[i] if i < len(raw_scores) else None for i in range(len(cands))]
        if not any(scores):
            scores = [None] * len(cands)
        order = sorted(range(len(cands)), key=lambda i: (i != best, -(scores[i] or 0), i))

        answers = result.get("answers") or {}
        action_txt = _choice(answers, "best_action")
        intent_txt = _choice(answers, "true_intent")
        score = (answers.get("danger_level") or {}).get("score")
        valid_score = isinstance(score, (int, float)) and isfinite(score) and 0 <= score <= 9
        reply_to = result.get("reply_to")

        parts = []
        if answers.get("best_action"):
            parts.append(f"建议：{action_txt}")
        if answers.get("true_intent"):
            parts.append(intent_txt)
        if valid_score:
            parts.append(f"紧张度 {score:.0f}/9")
        if reply_to:
            parts.append(f"回复给 {reply_to}")
        summary = [" · ".join(parts)] if parts else []
        if result.get("latency"):
            recognition, wait, draft = result["latency"]
            summary.append(f"首批建议就绪 {recognition + wait + draft:.2f} 秒")
            summary.append(f"采集与识别 {recognition:.2f} 秒 · 等待 {wait:.2f} 秒 · 起草 {draft:.2f} 秒")
        summary_line = "\n".join(summary)

        top_score = scores[order[0]]
        # 极简顶栏文案：平时克制清爽，仅高紧张度或指定对象时凸显提示
        if valid_score and score >= 6:
            badge_level = "danger"
            badge_text = f"⚠ 紧张{score:.0f}"
            header_hint = f"⚠ 紧张度 {score:.0f}/9 · 建议：{action_txt}"
        elif valid_score and score >= 4:
            badge_level = "warn"
            badge_text = "● 留意"
            header_hint = f"● {intent_txt} · 建议：{action_txt}"
        elif result.get("scene") == "moments":
            badge_level = "normal"
            badge_text = f"✦ 回 {reply_to}" if reply_to else "✦ 评这条"
            mode_tag = "看图" if result.get("used_vision") else "文字"
            header_hint = (f"回复 {reply_to} · 点击填入评论框（{mode_tag}）" if reply_to
                           else f"{len(cands)} 条朋友圈评论 · 点击填入评论框（{mode_tag}）")
        elif result.get("partial"):
            badge_level = "normal"
            badge_text = "✦ 补齐中" if result.get("filling") else "✦ 推荐"
            progress = "补齐中" if result.get("filling") else "排序中"
            header_hint = f"{len(cands)} 条建议 · 点击直接填入（{progress}…）"
        else:
            badge_level = "normal"
            badge_text = f"★ {round(top_score * 100)}%" if top_score is not None else "★ 推荐"
            header_hint = (f"回复给 {reply_to} · 点击填入" if reply_to
                           else f"{len(cands)} 条建议 · 点击直接填入")

        return {
            "cands": cands,
            "order": order,
            "best": best,
            "scores": scores,
            "summary_line": summary_line,
            "header_hint": header_hint,
            "badge_text": badge_text,
            "badge_level": badge_level,
            "partial": bool(result.get("partial")),
            "scene": str(result.get("scene") or ""),
        }

    def show(self, result: dict):
        prepared = self._prepare_result(result)
        self._busy = False
        if prepared is None:
            self.cands = []
            self._current = False
            self.lyrics.reset_transient()
            self.lyrics.hide()
            self._refresh_recall_pill()
            return
        self.cands = prepared["cands"]
        self._current = True

        # 若是从极速首稿升级为最终排序结果，保留用户当前的展开状态不突然合上
        preserve = self.lyrics.isVisible() and not self.lyrics._loading and self.lyrics._expanded
        self.lyrics.set_results(
            prepared["order"], prepared["best"], prepared["scores"],
            prepared["summary_line"], prepared["header_hint"],
            prepared["badge_text"], prepared["badge_level"],
            preserve_expand=preserve, partial=prepared["partial"], scene=prepared["scene"],
        )
        if self._should_show_lyrics() and not self._user_dismissed_lyrics:
            self._show_lyrics_bar()
        else:
            self.lyrics.hide()
            self._refresh_recall_pill()

    def after(self, ms: int, fn):
        QTimer.singleShot(ms, fn)

    def quit_app(self):
        if self.tray is not None:
            self.tray.hide()
        self.glow.hide()
        self.rail.hide()
        self.lyrics.hide()
        self.settings_win.hide()
        self.app.quit()

    def run(self):
        self.app.exec()
