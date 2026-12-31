# -*- coding: utf-8 -*-
"""带 Windows 原生标题栏、分组导航和独立模型选择的设置窗口。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
from html import escape
from types import SimpleNamespace

from PySide6.QtCore import QEasingCurve, QVariantAnimation, QObject, QPointF, QRectF, QSignalBlocker, QSize, QSortFilterProxyModel, QStringListModel, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QIcon, QKeySequence, QShortcut, QLinearGradient, QPainter, QPainterPath, QPen, QTextLayout, QTransform,
)
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QListView, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
    QStackedWidget, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)
from qfluentwidgets import FluentIcon

from app import chatapps, collector, persona, settings, update, window_track
from app.i18n import T
from app.rail_shape import frame_outline, rail_outline
from app.version import VERSION
from core import cli_agents, draft, jev_client, llm, providers

_LOG_LINES = 300
_RELATIONSHIPS = list(settings.RELATIONSHIP_PRESETS) + [("自定义", None)]
_CHAT_APP_NAMES = (("wechat", "微信"), ("qq", "QQ"), ("feishu", "飞书"), ("kakaotalk", "KakaoTalk"))

_APPLE = {
    "light": {
        "canvas": "#f5f5f7",
        "sidebar": "#e9edf4",
        "card": "#ffffff",
        "card_dim": "#f2f3f6",
        "outer_well": "#ebedf1",
        "card_border": "rgba(0, 0, 0, 18)",
        "win_border": "rgba(0, 0, 0, 28)",
        "hairline": "rgba(0, 0, 0, 15)",
        "text": "#1d1d1f",
        "text_sec": "#666972",
        "accent": "#0072ed",
        "accent_hover": "#0066d6",
        "accent_soft": "#d0e3fc",
        "green": "#34c759",
        "green_soft": "rgba(52, 199, 89, 36)",
        "green_text": "#17793c",
        "idle_pill_bg": "rgba(120, 120, 128, 28)",
        "orange": "#945100",
        "red": "#ff3b30",
        "input_bg": "#f7f7f9",
        "input_border": "rgba(0, 0, 0, 26)",
        "btn_bg": "#f0f0f3",
        "btn_hover": "#f0f0f2",
        "seg_track": "#e8e9ee",
        "seg_border": "#b8bbc4",
        "seg_active": "#ffffff",
        "seg_focus": "#0066cc",
        "toggle_off": "#d1d1d6",
        "nav_hover": "#dfe4ec",
    },
    "dark": {
        "canvas": "#1c1c1f",
        "sidebar": "#25262b",
        "card": "#2c2c30",
        "card_dim": "#242427",
        "outer_well": "#222327",
        "card_border": "rgba(255, 255, 255, 20)",
        "win_border": "rgba(255, 255, 255, 28)",
        "hairline": "rgba(255, 255, 255, 18)",
        "text": "#f5f5f7",
        "text_sec": "#b1b1b9",
        "accent": "#0a84ff",
        "accent_hover": "#3399ff",
        "accent_soft": "#284869",
        "green": "#30d158",
        "green_soft": "rgba(48, 209, 88, 48)",
        "green_text": "#4cd964",
        "idle_pill_bg": "rgba(255, 255, 255, 22)",
        "orange": "#ffbb5c",
        "red": "#ff453a",
        "input_bg": "#3a3a3c",
        "input_border": "rgba(255, 255, 255, 28)",
        "btn_bg": "#3a3a3c",
        "btn_hover": "#48484a",
        "seg_track": "#191a1e",
        "seg_border": "#72747e",
        "seg_active": "#555760",
        "seg_focus": "#91caff",
        "toggle_off": "#48484a",
        "nav_hover": "#38393d",
    },
}


class _Fetched(QObject):
    done = Signal(object, int, list, str)


class _CliWorkerSignal(QObject):
    detect_done = Signal(list, bool)
    install_done = Signal(str, bool, str)
    test_done = Signal(str, bool, str)
    progress = Signal(str)


class _AppleToggle(QCheckBox):
    """保留原生复选框的键盘操作与辅助功能，滑块和热区分别绘制。"""

    checkedChanged = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme = "light"
        self.setFixedSize(44, 44)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(145)
        self._slide.setEasingCurve(QEasingCurve.OutCubic)
        self._slide.valueChanged.connect(lambda _: self.update())
        self.toggled.connect(self._move_thumb)
        self.toggled.connect(self.checkedChanged.emit)

    def _move_thumb(self, checked):
        if self.isVisible():
            start = self._slide.currentValue() if self._slide.state() == QVariantAnimation.Running else float(not checked)
            self._slide.stop()
            self._slide.setStartValue(start)
            self._slide.setEndValue(float(checked))
            self._slide.start()

    def set_theme(self, mode):
        self._theme = mode
        self.update()

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        pal = _APPLE[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.45)
        track = QRectF(4, 11, 36, 22)
        if self.hasFocus():
            p.setPen(QPen(QColor(pal["seg_focus"]), 1.5))
            p.drawRoundedRect(track.adjusted(-2, -2, 2, 2), 13, 13)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(pal["green"] if self.isChecked() else pal["toggle_off"]))
        p.drawRoundedRect(track, 11, 11)
        value = self._slide.currentValue() if self._slide.state() == QVariantAnimation.Running else float(self.isChecked())
        thumb = QRectF(6 + 14 * value, 13, 18, 18)
        p.setBrush(QColor(0, 0, 0, 36))
        p.drawEllipse(thumb.translated(0, 1))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(thumb)


class _NavItem(QPushButton):
    """侧栏导航。图标在选择前后保持原色。"""

    def __init__(self, kind: str, title: str, badge_bg: str, parent=None):
        super().__init__(parent)
        self._kind = kind
        self._title = title
        self._badge_bg = badge_bg
        self._theme = "light"
        self._hovered = False
        self._has_dot = False
        self.setCheckable(True)
        self.setAttribute(Qt.WA_Hover, True)
        self.setFixedHeight(44)
        self.setAccessibleName(title)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)

    def set_theme(self, mode: str):
        self._theme = mode
        self.update()

    def set_dot(self, on: bool):
        self._has_dot = on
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
        pal = _APPLE[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 2, -1, -2)
        if self.isChecked() or self._hovered or self.hasFocus():
            p.setPen(QPen(QColor(pal["seg_focus"]), 1.5) if self.hasFocus() else Qt.NoPen)
            p.setBrush(QColor(pal["accent_soft"] if self.isChecked() else pal["nav_hover"]))
            p.drawRoundedRect(r, 11, 11)

        icon_r = QRectF(10, (self.height() - 24) / 2, 24, 24)
        p.setPen(Qt.NoPen)
        color = QColor(self._badge_bg)
        gradient = QLinearGradient(icon_r.topLeft(), icon_r.bottomLeft())
        gradient.setColorAt(0, color.lighter(122))
        gradient.setColorAt(1, color.darker(108))
        p.setBrush(gradient)
        p.drawRoundedRect(icon_r, 6.5, 6.5)

        # 内部 1.25px 纯白纤细矢量图标
        cx, cy = icon_r.center().x(), icon_r.center().y()
        p.setPen(QPen(QColor("#ffffff"), 1.25, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        if self._kind == "sync":
            p.drawArc(QRectF(cx - 5.2, cy - 5.2, 10.4, 10.4), 32 * 16, 128 * 16)
            p.drawArc(QRectF(cx - 5.2, cy - 5.2, 10.4, 10.4), 212 * 16, 128 * 16)
            p.drawLine(QPointF(cx + 4.4, cy - 4.0), QPointF(cx + 5.1, cy - 1.6))
            p.drawLine(QPointF(cx - 4.4, cy + 4.0), QPointF(cx - 5.1, cy + 1.6))
        elif self._kind == "pref":
            p.drawRoundedRect(QRectF(cx - 5.8, cy - 4.4, 11.6, 8.4), 2.8, 2.8)
            p.drawLine(QPointF(cx - 2.0, cy + 4.0), QPointF(cx - 3.8, cy + 5.8))
            p.drawLine(QPointF(cx - 3.8, cy + 5.8), QPointF(cx - 0.2, cy + 4.0))
        elif self._kind == "model":
            # 星芒 / Agent 芯片
            p.drawLine(QPointF(cx, cy - 5.6), QPointF(cx, cy + 5.6))
            p.drawLine(QPointF(cx - 5.6, cy), QPointF(cx + 5.6, cy))
            p.drawLine(QPointF(cx - 3.6, cy - 3.6), QPointF(cx + 3.6, cy + 3.6))
            p.drawLine(QPointF(cx + 3.6, cy - 3.6), QPointF(cx - 3.6, cy + 3.6))
        elif self._kind == "system":
            for dy, kx in ((-3.5, -1.8), (0.0, 2.2), (3.5, -0.6)):
                p.drawLine(QPointF(cx - 5.2, cy + dy), QPointF(cx + 5.2, cy + dy))
                p.setBrush(QColor("#ffffff"))
                p.drawEllipse(QPointF(cx + kx, cy + dy), 1.3, 1.3)
                p.setBrush(Qt.NoBrush)

        # 文本
        p.setPen(QColor(pal["text"]))
        f = QFont(self.font())
        f.setPixelSize(14)
        f.setWeight(QFont.Medium if self.isChecked() else QFont.Normal)
        p.setFont(f)
        p.drawText(QRectF(44, 0, self.width() - 54, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self._title)

        # 更新红点
        if self._has_dot:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(pal["red"]))
            p.drawEllipse(QPointF(self.width() - 12, self.height() / 2.0), 3.2, 3.2)


class _AppearanceCard(QPushButton):
    """三选一对称外观可视化卡片（浅色 / 深色 / 跟随聊天窗，内含聊天窗气泡与迷你挂耳示意）。"""

    def __init__(self, preview_mode: str, title: str, subtitle: str, parent=None):
        super().__init__(parent)
        self._preview_mode = preview_mode  # "light" | "dark" | "auto"
        self._glow = True
        self._title = title
        self._theme = "light"
        self._hovered = False
        self.setCheckable(True)
        self.setMinimumSize(110, 114)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(114)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(title)
        self.setToolTip(subtitle)
        self.setFocusPolicy(Qt.StrongFocus)

    def set_theme(self, mode: str):
        self._theme = "dark" if mode == "dark" else "light"
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def set_glow(self, enabled: bool):
        if self._glow != enabled:
            self._glow = enabled
            self.update()

    @staticmethod
    def _window_outline(mini: QRectF) -> QPainterPath:
        # 缩放真实挂耳并沿窗口四角继续描边，接缝处没有竖线。
        ear = rail_outline()
        bounds = ear.boundingRect()
        scale = (mini.height() - 22) / bounds.height()
        transform = QTransform()
        transform.translate(mini.right(), mini.top() + 12)
        transform.scale(scale, scale)
        transform.translate(-bounds.left(), -bounds.top())
        return frame_outline(mini, transform.map(ear), radius=5)

    def _draw_mini_scene(self, p: QPainter, thumb: QRectF, dark: bool):
        # 主题预览在任意显示比例下保持矢量边缘。
        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(thumb, 8, 8)
        p.setClipPath(clip, Qt.IntersectClip)
        sky = QLinearGradient(thumb.topLeft(), thumb.bottomRight())
        sky.setColorAt(0, QColor("#23235f" if dark else "#8bcaff"))
        sky.setColorAt(0.62, QColor("#6456c5" if dark else "#a3adff"))
        sky.setColorAt(1, QColor("#251756" if dark else "#ffcecf"))
        p.fillRect(thumb, sky)
        p.translate(thumb.topLeft())
        p.scale(thumb.width() / 180, thumb.height() / 76)
        for offset, color in ((0, "#8f8bea" if dark else "#ffd5df"), (11, "#4033a6" if dark else "#779bff"),
                              (25, "#1e1965" if dark else "#5076d8")):
            wave = QPainterPath()
            wave.moveTo(0, 19 + offset)
            wave.cubicTo(65, 66 + offset, 99, -3 + offset, 180, 15 + offset)
            wave.lineTo(180, 76)
            wave.lineTo(0, 76)
            wave.closeSubpath()
            p.fillPath(wave, QColor(color))
        p.restore()

        # 微型聊天窗口
        mini = QRectF(thumb.left() + thumb.width() * 0.14, thumb.top() + 12.0,
                      thumb.width() * 0.68, thumb.height() - 22.0)
        p.setBrush(QColor("#2c2c30" if dark else "#ffffff"))
        if self._glow:
            border = QLinearGradient(mini.topLeft(), mini.bottomRight())
            border.setColorAt(0, QColor("#3b82f6"))
            border.setColorAt(0.55, QColor("#6366f1"))
            border.setColorAt(1, QColor("#a855f7"))
            p.setPen(QPen(border, 1.0))
        else:
            p.setPen(QPen(QColor(255, 255, 255, 24) if dark else QColor(0, 0, 0, 20), 0.8))
        p.drawPath(self._window_outline(mini))

        # 顶栏 + 右上角纤细 Windows 控制键
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#3a3a3c" if dark else "#eef0f4"))
        p.drawRoundedRect(QRectF(mini.left() + 0.5, mini.top() + 0.5, mini.width() - 1.0, 11.0), 4.2, 4.2)
        p.setPen(QPen(QColor("#8e8e93" if dark else "#9ca3af"), 0.9, Qt.SolidLine, Qt.RoundCap))
        rx, ry = mini.right() - 6.0, mini.top() + 6.0
        p.drawLine(QPointF(rx - 1.8, ry - 1.8), QPointF(rx + 1.8, ry + 1.8))
        p.drawLine(QPointF(rx + 1.8, ry - 1.8), QPointF(rx - 1.8, ry + 1.8))
        p.drawLine(QPointF(rx - 9.0, ry), QPointF(rx - 5.8, ry))

        # 聊天气泡（左灰 + 右绿）
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#48484a" if dark else "#e5e7eb"))
        p.drawRoundedRect(QRectF(mini.left() + 8, mini.top() + 18, mini.width() * 0.50, 5.5), 2.5, 2.5)
        p.setBrush(QColor("#2aae67" if dark else "#95ec69"))
        bw = mini.width() * 0.38
        p.drawRoundedRect(QRectF(mini.right() - bw - 8, mini.top() + 29, bw, 5.5), 2.5, 2.5)

    def paintEvent(self, event):
        pal = _APPLE[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        thumb = QRectF(5, 5, self.width() - 10, 76)
        if self.isChecked() or self.hasFocus() or self._hovered:
            border = pal["accent"] if self.isChecked() else (pal["seg_focus"] if self.hasFocus() else pal["seg_border"])
            p.setPen(QPen(QColor(border), 2.5 if self.isChecked() else 1.25))
            p.drawRoundedRect(thumb.adjusted(-3, -3, 3, 3), 11, 11)
        if self._preview_mode == "auto":
            # 斜切半亮半暗，直观表达「自动跟随聊天窗主题」
            p.save()
            clip_all = QPainterPath()
            clip_all.addRoundedRect(thumb, 8.0, 8.0)
            p.setClipPath(clip_all)
            self._draw_mini_scene(p, thumb, dark=False)
            tri = QPainterPath()
            tri.moveTo(thumb.right(), thumb.top())
            tri.lineTo(thumb.right(), thumb.bottom())
            tri.lineTo(thumb.left() + thumb.width() * 0.25, thumb.bottom())
            tri.lineTo(thumb.left() + thumb.width() * 0.72, thumb.top())
            tri.closeSubpath()
            p.setClipPath(tri, Qt.IntersectClip)
            self._draw_mini_scene(p, thumb, dark=True)
            p.restore()
        else:
            self._draw_mini_scene(p, thumb, dark=(self._preview_mode == "dark"))

        # 缩略图极细外边
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 26) if self._theme == "dark" else QColor(0, 0, 0, 22), 1.0))
        p.drawRoundedRect(thumb, 8.0, 8.0)

        # 标题
        p.setPen(QColor(pal["accent"] if self.isChecked() else pal["text"]))
        f = QFont(self.font())
        f.setPixelSize(14)
        f.setWeight(QFont.DemiBold if self.isChecked() else QFont.Medium)
        p.setFont(f)
        p.drawText(QRectF(4, 89, self.width() - 8, 20), Qt.AlignCenter, self._title)


class _ChoiceBox(QComboBox):
    """带双向箭头的菜单，保留系统下拉、键盘搜索和辅助功能。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("appleCombo")
        self.setView(QListView())
        self.setMinimumHeight(30)
        self.setCursor(Qt.PointingHandCursor)

    def wheelEvent(self, event):
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.isEditable() and not self.count():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        x, y = self.width() - (22 if self.isEditable() else 14), self.height() / 2
        if self.isEditable():
            divider = self.palette().text().color()
            divider.setAlpha(46)
            p.setPen(QPen(divider, 1))
            p.drawLine(QPointF(x - 22, 7), QPointF(x - 22, self.height() - 7))
        p.setPen(QPen(self.palette().text().color(), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for d in (-1, 1):
            p.drawLine(QPointF(x - 3, y + d * 2), QPointF(x, y + d * 5))
            p.drawLine(QPointF(x, y + d * 5), QPointF(x + 3, y + d * 2))


class _AgentMenuItem(QStyledItemDelegate):
    """展开时同时展示各 CLI 的厂商和本机状态。"""

    def __init__(self, window):
        super().__init__(window)
        self.window = window

    def sizeHint(self, option, index):
        return QSize(284, 46)

    def paint(self, p, option, index):
        aid = index.data(Qt.UserRole)
        spec = cli_agents.CLI_AGENTS[aid]
        st = self.window._cli_statuses.get(aid)
        pal = _APPLE[self.window._theme]
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect).adjusted(4, 1, -4, -1)
        if option.state & QStyle.State_Selected:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(pal["accent_soft"]))
            p.drawRoundedRect(r, 8, 8)
        x = r.left() + 12
        c = pal["green"] if st and st["logged_in"] else (pal["orange"] if st and st["installed"] else pal["text_sec"])
        p.setBrush(QColor(c))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(x, r.center().y()), 3.5, 3.5)
        p.setPen(QColor(pal["text"]))
        p.drawText(r.adjusted(24, 3, -8, -21), Qt.AlignVCenter, spec.name)
        p.setPen(QColor(pal["text_sec"]))
        f = p.font()
        f.setPixelSize(12)
        p.setFont(f)
        p.drawText(r.adjusted(24, 21, -8, -3), Qt.AlignVCenter, spec.vendor)
        p.drawText(r.adjusted(0, 0, -10, 0), Qt.AlignRight | Qt.AlignVCenter, self.window._agent_caption(st).removeprefix("● "))
        p.restore()


class _GroupCard(QFrame):
    """分组内各行通过缩进分隔线区分。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("appleGroup")
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(0)
        self._row_count = 0

    def add_row(self, widget: QWidget, padding: tuple[int, int, int, int] = (14, 9, 14, 9)):
        if self._row_count > 0:
            sep_wrap = QWidget(self)
            sl = QHBoxLayout(sep_wrap)
            sl.setContentsMargins(14, 0, 0, 0)
            sl.setSpacing(0)
            line = QFrame(sep_wrap)
            line.setObjectName("appleHairline")
            line.setFixedHeight(1)
            sl.addWidget(line)
            self._lay.addWidget(sep_wrap)
        holder = QWidget(self)
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(*padding)
        hl.setSpacing(0)
        hl.addWidget(widget)
        self._lay.addWidget(holder)
        self._row_count += 1

    def add_kv_row(
        self, title: str, control: QWidget, subtitle: str = "",
        padding: tuple[int, int, int, int] = (16, 6, 16, 6),
    ) -> QLabel:
        row = QWidget(self)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(12)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(1)
        t_lbl = QLabel(title, row)
        t_lbl.setObjectName("rowTitle")
        left.addWidget(t_lbl)
        if subtitle:
            s_lbl = QLabel(subtitle, row)
            s_lbl.setObjectName("rowSub")
            s_lbl.setWordWrap(True)
            left.addWidget(s_lbl)
        rl.addLayout(left, 1)
        if not control.accessibleName():
            control.setAccessibleName(title)
        row.setMinimumHeight(40)
        rl.addWidget(control, 0, Qt.AlignVCenter)
        self.add_row(row, padding=padding)
        return t_lbl


class _ChatHeading(QLabel):
    """长会话名只占一行，不挤压右栏。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("sectionLabel")
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._title = ""

    def set_chat(self, name: str):
        self._title = f"当前会话：{name}" if name else "当前未打开对话"
        self.setToolTip(f"<qt>{escape(self._title)}</qt>")
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self._title, Qt.ElideRight, self.contentsRect().width()))


class _ChatAppSettings(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window_owner = window
        self.setObjectName("chatAppSettings")
        self.setWindowTitle("聊天软件")
        self.setFixedWidth(398)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        hint = window._make_lbl("挂耳跟随前台聊天窗口。请仅在允许截屏的会话中使用。", "rowSub")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        group = _GroupCard(self)
        self.switches = {}
        self.accounts = {}
        for key, label in _CHAT_APP_NAMES:
            toggle = window._new_toggle(group)
            toggle.checkedChanged.connect(lambda on, app_key=key: self._set_enabled(app_key, on))
            self.switches[key] = toggle
            control = toggle
            if key in chatapps.DESKTOP_CHATS:
                control = QWidget()
                row = QHBoxLayout(control)
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(12)
                edit = QLineEdit()
                edit.setObjectName("appleInput")
                edit.setAccessibleName(f"{label} 账号标记")
                edit.setPlaceholderText("账号标记（可选）")
                edit.setFixedSize(152, 30)
                edit.returnPressed.connect(lambda app_key=key: self._account_edited(app_key))
                self.accounts[key] = edit
                row.addWidget(edit)
                row.addWidget(toggle)
            group.add_kv_row(label, control, padding=(16, 2, 16, 2))
        layout.addWidget(group)
        note = window._make_lbl("单账号可留空。切换账号时，请手动更换标记，以便分开保存设置和记录。", "rowSub")
        note.setWordWrap(True)
        layout.addWidget(note)

        actions = QHBoxLayout()
        self.feedback = window._make_lbl("开关立即生效，点完成保存标记。", "rowSub")
        self.feedback.setWordWrap(True)
        actions.addWidget(self.feedback, 1)
        done = window._button("完成", self.accept)
        done.setMinimumSize(74, 44)
        actions.addWidget(done)
        layout.addLayout(actions)

    def open(self):
        for key, edit in self.accounts.items():
            edit.setText(settings.app_scope(key).partition(":")[2])
        self._show_enabled(settings.enabled_apps())
        self._show_feedback("开关立即生效，点完成保存标记。")
        window_track.set_native_dark_titlebar(int(self.winId()), self.window_owner._theme == "dark")
        super().open()

    def accept(self):
        if all(self._account_edited(key) for key in self.accounts):
            super().accept()

    def _account_edited(self, key):
        edit = self.accounts[key]
        previous = settings.app_scope(key).partition(":")[2]
        if edit.text() == previous:
            return True
        try:
            settings.set_account_label(key, edit.text())
        except (ValueError, OSError):
            edit.setFocus()
            self._show_feedback("未保存。标记限 20 个字，请使用文字、数字、下划线或短横线。", True)
            return False
        edit.setText(settings.app_scope(key).partition(":")[2])
        self._show_feedback("账号标记已保存。")
        return True

    def _show_enabled(self, enabled: set[str]):
        for key, toggle in self.switches.items():
            self.window_owner._set_toggle_quiet(toggle, key in enabled)
        self.window_owner._show_chat_app_summary(enabled)

    def _show_feedback(self, message: str, error: bool = False):
        color = _APPLE[self.window_owner._theme]["red" if error else "text_sec"]
        self.feedback.setStyleSheet(f"color: {color};")
        self.feedback.setText(message)

    def _set_enabled(self, key: str, on: bool):
        if on and key in self.accounts and not self._account_edited(key):
            self._show_enabled(settings.enabled_apps())
            return
        try:
            enabled = settings.set_app_enabled(key, on)
        except (OSError, ValueError):
            self._show_enabled(settings.enabled_apps())
            self._show_feedback("无法保存，请检查设置文件是否可写。", error=True)
            return
        self._show_enabled(enabled)
        self._show_feedback("开关立即生效，点完成保存标记。")


class _NameCorrection(QDialog):
    """编辑打开时的会话，即使用户随后切换了聊天窗口。"""

    def __init__(self, window, name: str):
        super().__init__(window)
        self.window_owner = window
        self.original = name
        self.app_key, self.original_name = chatapps.split_title(name)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("更正会话名称")
        self.setObjectName("nameCorrection")
        self.setFixedWidth(398)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        label = QLabel(self)
        label.setObjectName("rowTitle")
        label.setTextFormat(Qt.PlainText)
        label.setText(label.fontMetrics().elidedText("原名称  " + name, Qt.ElideMiddle, 352))
        label.setToolTip(f"<qt>{escape(name)}</qt>")
        layout.addWidget(label)
        self.nameEdit = QLineEdit(self.original_name, self)
        self.nameEdit.setObjectName("appleInput")
        self.nameEdit.setAccessibleName("正确的会话名称")
        self.nameEdit.setPlaceholderText("输入正确的会话名称")
        self.nameEdit.setFixedHeight(34)
        self.nameEdit.setClearButtonEnabled(True)
        self.nameEdit.selectAll()
        layout.addWidget(self.nameEdit)
        self.note = QLabel(self)
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        self.note.setMinimumHeight(34)
        self.note.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        layout.addWidget(self.note)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("取消", self)
        cancel.setObjectName("appleSecondaryBtn")
        cancel.clicked.connect(self.reject)
        self.confirm = QPushButton(self)
        self.confirm.setObjectName("applePrimaryBtn")
        self.confirm.clicked.connect(self.accept)
        for button in (cancel, self.confirm):
            button.setAutoDefault(False)
            button.setCursor(Qt.PointingHandCursor)
            button.setMinimumSize(74, 32)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.nameEdit.textChanged.connect(self._edited)
        self._edited()
        window_track.set_native_dark_titlebar(int(self.winId()), window._theme == "dark")

    def _note(self, text, color):
        self.note.setStyleSheet(f"color: {_APPLE[self.window_owner._theme][color]}; font-size: 12px;")
        self.note.setText(text)
        self.adjustSize()

    def _edited(self):
        self.merging = False
        name = self.nameEdit.text().strip()
        self.confirm.setEnabled(bool(name) and name != self.original_name)
        self.confirm.setText("保存更正")
        self.confirm.setDefault(True)
        self._note("当前同步目录中的聊天记录会一起改名。以后识别到原名称，也会续写到新文件。", "text_sec")

    def accept(self):
        if not self.confirm.isEnabled():
            return
        try:
            corrected = chatapps.scoped_title(self.app_key, self.nameEdit.text().strip())
            target = self.window_owner.owner.correct_chat_name(self.original, corrected, merge=self.merging)
        except settings.ChatNameConflict:
            self.merging = True
            self.confirm.setDefault(False)
            self.confirm.setText("确认合并")
            self._note("已有同名会话。确认后将按时间合并本地记录，优先保留目标会话的同步、伴聊和关系设置。", "text")
            return
        except ValueError as exc:
            self._note(str(exc), "red")
            return
        except OSError:
            self._note("无法保存更正，请检查聊天记录是否被占用、同步目录和设置文件是否可写。", "red")
            return
        self.window_owner._name_corrected(target, self.merging)
        super().accept()


class _ChatNames(QStringListModel):
    Current = Qt.UserRole + 1

    def __init__(self, parent):
        super().__init__(parent)
        self.current = ""
        self.relationships: dict[str, str] = {}

    def data(self, index, role=Qt.DisplayRole):
        if role not in (self.Current, Qt.ToolTipRole, Qt.AccessibleTextRole):
            return super().data(index, role)
        name = super().data(index, Qt.DisplayRole)
        if not name:
            return None
        if role == self.Current:
            return name == self.current
        relationship = self.relationships.get(name)
        label = settings.relationship_label(relationship) if relationship else ""
        detail = " · ".join(filter(None, (name, "当前会话" if name == self.current else "", label)))
        return f"<qt>{escape(detail)}</qt>" if role == Qt.ToolTipRole else detail


class _ChatList(QListView):
    def mouseMoveEvent(self, event):
        on_tag = self.indexAt(event.position().toPoint()).isValid()
        self.viewport().setCursor(Qt.PointingHandCursor if on_tag else Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_F2, Qt.Key_Return, Qt.Key_Enter) and self.currentIndex().isValid():
            self.clicked.emit(self.currentIndex())
            return
        super().keyPressEvent(event)


class _ChatTag(QStyledItemDelegate):
    """标签按名称宽度排布，保留 44px 点击区和相邻标签间距。"""

    GAP = 8
    HEIGHT = 44
    TEXT_LEFT = 39
    TEXT_RIGHT = 11
    CURRENT_SPACE = 42
    _colors = {
        "light": ("#aa611b", "#b94f72", "#087c72", "#456c99", "#8152ba", "#346bc1"),
        "dark": ("#f4b777", "#f79eb6", "#6ed1c7", "#91c9ea", "#c69af6", "#91baff"),
    }

    def __init__(self, parent):
        super().__init__(parent)
        self.theme = "light"

    def sizeHint(self, option, index):
        width = option.fontMetrics.horizontalAdvance(index.data()) + 2  # 留出字形边缘和缩放取整余量
        width += self.TEXT_LEFT + self.TEXT_RIGHT + self.GAP
        if index.data(_ChatNames.Current):
            width += self.CURRENT_SPACE
        return QSize(min(width, self.parent().viewport().width()), self.HEIGHT + self.GAP)

    def paint(self, painter, option, index):
        name = index.data()
        if not name:
            return
        pal = _APPLE[self.theme]
        tag = QRectF(option.rect).adjusted(0, self.GAP / 2, -self.GAP, -self.GAP / 2)
        outline = tag.adjusted(0.5, 0.5, -0.5, -0.5)
        current = index.data(_ChatNames.Current)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        edge = QColor(pal["accent"]) if selected or hovered else QColor(128, 128, 128, 38)
        if hovered and not selected:
            edge.setAlpha(120)
        painter.setPen(QPen(edge, 1))
        painter.setBrush(QColor(pal["card"]))
        painter.drawRoundedRect(outline, 22, 22)
        painter.setPen(Qt.NoPen)
        if selected or hovered:
            painter.setBrush(QColor(0, 122, 255, 26 if selected else 12))
            painter.drawRoundedRect(outline, 22, 22)

        font = QFont(option.font)
        font.setPixelSize(13)
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        avatar = QRectF(tag.left() + 6, tag.center().y() - 13, 26, 26)
        colors = self._colors[self.theme]
        ink = QColor(colors[sum(map(ord, name)) % len(colors)])
        tint = QColor(ink)
        tint.setAlpha(36)
        painter.setBrush(tint)
        painter.drawEllipse(avatar)
        painter.setPen(ink)
        display = chatapps.split_title(name)[1] or name
        initial = next((c for c in display if c.isalnum()), display[0])
        painter.drawText(avatar, Qt.AlignCenter, initial.upper()[:1])

        text = tag.adjusted(self.TEXT_LEFT, 0, -self.TEXT_RIGHT, 0)
        if current:
            text.adjust(0, 0, -self.CURRENT_SPACE, 0)
        painter.setFont(option.font)
        metrics = option.fontMetrics
        visible = metrics.elidedText(name, Qt.ElideMiddle, int(text.width()))
        painter.setPen(QColor(pal["text"]))
        query = index.model().filterRegularExpression()
        if query.pattern():
            layout = QTextLayout(visible, option.font)
            highlights = []
            hits = query.globalMatch(visible)
            while hits.hasNext():
                hit = hits.next()
                span = QTextLayout.FormatRange()
                span.start, span.length = hit.capturedStart(), hit.capturedLength()
                span.format.setForeground(QColor("#006bd9" if self.theme == "light" else "#78baff"))
                highlights.append(span)
            layout.setFormats(highlights)
            layout.beginLayout()
            line = layout.createLine()
            layout.endLayout()
            layout.draw(painter, QPointF(text.left(), text.center().y() - line.height() / 2))
        else:
            painter.drawText(text, Qt.AlignLeft | Qt.AlignVCenter, visible)
        if current:
            badge = QRectF(text.right() + 6, tag.center().y() - 10, 36, 20)
            font.setPixelSize(11)
            font.setWeight(QFont.Medium)
            painter.setFont(font)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 122, 255, 32))
            painter.drawRoundedRect(badge, 8, 8)
            painter.setPen(QColor("#006bd9" if self.theme == "light" else "#78baff"))
            painter.drawText(badge, Qt.AlignCenter, "当前")
        painter.restore()


class _ChatListButton(QPushButton):
    def __init__(self):
        super().__init__()
        self.setObjectName("chatListButton")
        self.setFixedHeight(44)
        self.names = _ChatNames(self)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 12, 0)
        self.count = QLabel(self)
        self.count.setObjectName("chatListCount")
        self.count.setAttribute(Qt.WA_TransparentForMouseEvents)
        row.addWidget(self.count, 0, Qt.AlignRight | Qt.AlignVCenter)

    def set_chats(self, title: str, chats: list[str]):
        if self.names.stringList() != chats:
            self.names.setStringList(chats)
        self.setText(title)
        self.setEnabled(bool(chats))
        self.setCursor(Qt.PointingHandCursor if chats else Qt.ArrowCursor)
        self.count.setText(f"{len(chats)} 个会话  <span style='font-size:16px'>›</span>" if chats else "暂无")
        self.setAccessibleName(f"{title}，{len(chats)} 个会话")


class SettingsWindow(QWidget):
    """Windows 原生窗口。标题和操作栏固定，各页内容独立滚动。"""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self._theme_pref = settings.theme()
        self._theme = "dark" if self._theme_pref == "dark" else "light"
        self._update_info: tuple[str, str] | None = None
        self._nav_items: list[_NavItem] = []
        self._toggles: list[_AppleToggle] = []
        self._cli_detecting = False

        self.setObjectName("appleSettingsHost")
        font = QFont(self.font())
        font.setStyleStrategy(QFont.PreferAntialias)
        font.setHintingPreference(QFont.PreferNoHinting)
        self.setFont(font)
        self.setWindowTitle("Jev 伴聊 · 设置")
        self.setWindowFlags(
            Qt.Window
            | Qt.WindowTitleHint
            | Qt.WindowSystemMenuHint
            | Qt.WindowMaximizeButtonHint
            | Qt.WindowMinimizeButtonHint
            | Qt.WindowCloseButtonHint
        )
        self.setMinimumSize(660, 480)
        self.resize(886, min(720, max(480, self.screen().availableGeometry().height() - 64)))
        self._loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.shell = QFrame(self)
        self.shell.setObjectName("appleShell")
        outer.addWidget(self.shell)

        main_row = QHBoxLayout(self.shell)
        main_row.setContentsMargins(0, 0, 0, 0)
        main_row.setSpacing(0)

        # 左侧导航
        self.sidebar = QFrame(self.shell)
        self.sidebar.setObjectName("appleSidebar")
        self.sidebar.setFixedWidth(204)
        sb = QVBoxLayout(self.sidebar)
        sb.setContentsMargins(12, 22, 12, 20)
        sb.setSpacing(1)
        brand = QHBoxLayout()
        brand.setContentsMargins(9, 0, 0, 0)
        brand.setSpacing(11)
        icon = QLabel()
        icon.setPixmap(QIcon(str(Path(__file__).with_name("jev.ico"))).pixmap(QSize(38, 38), self.devicePixelRatioF()))
        brand.addWidget(icon)
        name = QVBoxLayout()
        name.setSpacing(1)
        name.addWidget(self._make_lbl("Jev 伴聊", "sidebarBrand"))
        version = f"{VERSION[:-4]} · 开发版" if VERSION.endswith("-dev") else f"版本 {VERSION}"
        self.verLabel = self._make_lbl(version, "rowSub")
        self.verLabel.setToolTip(VERSION)
        name.addWidget(self.verLabel)
        brand.addLayout(name, 1)
        sb.addLayout(brand)
        sb.addSpacing(24)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        nav_defs = (
            ("sync", "同步与记录", "#0072ed"),
            ("pref", "回复偏好", "#34c759"),
            ("model", "模型与 Agent", "#5856d6"),
            ("system", "外观与更新", "#636366"),
        )
        for idx, (kind, title, color) in enumerate(nav_defs):
            item = _NavItem(kind, title, color, self.sidebar)
            self._nav_group.addButton(item, idx)
            sb.addWidget(item)
            self._nav_items.append(item)
        self._nav_group.idClicked.connect(self._select_tab)

        sb.addStretch(1)
        bg_hint = QLabel("关闭后仍在后台运行", self.sidebar)
        bg_hint.setContentsMargins(9, 0, 5, 0)
        bg_hint.setObjectName("rowSub")
        bg_hint.setWordWrap(True)
        sb.addWidget(bg_hint)
        main_row.addWidget(self.sidebar)

        # ---- 右侧内容主画布 ----
        pane = QHBoxLayout()
        pane.setContentsMargins(0, 0, 0, 0)
        pane.addStretch()
        self.contentFrame = QFrame(self.shell)
        self.contentFrame.setObjectName("appleCanvas")
        self.contentFrame.setMaximumWidth(756)
        self.contentFrame.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.contentFrame.setFocusPolicy(Qt.ClickFocus)
        rl = QVBoxLayout(self.contentFrame)
        rl.setContentsMargins(24, 22, 24, 14)
        rl.setSpacing(14)

        # 顶部页面标题栏
        self.pageTitle = QLabel("同步与记录", self.contentFrame)
        self.pageTitle.setObjectName("pageTitle")
        self.pageTitle.setContentsMargins(0, 0, 0, 2)
        rl.addWidget(self.pageTitle)

        self.stack = QStackedWidget(self.contentFrame)
        rl.addWidget(self.stack, 1)

        self._build_tab_sync()
        self._build_tab_pref()
        self._build_tab_models()
        self._build_tab_system()

        # 底部行动栏
        self.footer = QWidget(self.contentFrame)
        foot = QHBoxLayout(self.footer)
        foot.setContentsMargins(0, 4, 0, 0)
        foot.setSpacing(8)
        self.feedback = self._make_lbl("", "feedbackLbl")
        self.feedback.setTextFormat(Qt.PlainText)
        self.feedback.setWordWrap(True)
        foot.addWidget(self.feedback, 1)
        self.feedbackTimer = QTimer(self)
        self.feedbackTimer.setSingleShot(True)
        self.feedbackTimer.timeout.connect(self.feedback.clear)
        self.revertButton = self._button("还原", self.load)
        foot.addWidget(self.revertButton)
        self.saveButton = self._button("保存设置", self._save, primary=True)
        foot.addWidget(self.saveButton)
        rl.addWidget(self.footer)
        self._saveKey = QShortcut(QKeySequence.Save, self)
        self._saveKey.activated.connect(lambda: self.saveButton.isVisible() and self.saveButton.click())
        self._saved_fields = {}
        for edit in (self.dirEdit, self.repoEdit, self.relEdit, self.styleEdit, self.cliModelEdit,
                     self.jev.keyEdit, self.draft.keyEdit, self.baseEdit):
            edit.textChanged.connect(self._update_save_state)
        for field in (self.relationshipBox, self.jev.providerBox, self.jev.modelBox,
                      self.draft.providerBox, self.draft.modelBox):
            field.currentTextChanged.connect(self._update_save_state)
        self.contextBox.valueChanged.connect(self._update_save_state)
        self.jevEnableSwitch.toggled.connect(self._update_save_state)
        pane.addWidget(self.contentFrame, 100)
        pane.addStretch()
        main_row.addLayout(pane, 1)
        self._select_tab(0)

    def has_pending_edits(self):
        return not self.saveButton.isHidden()

    def _fields(self):
        return {
            "general": (self.dirEdit.text(), self.repoEdit.text(), self.relationshipBox.currentIndex(),
                        self.relEdit.text(), self.styleEdit.text(), self.contextBox.value()),
            "api": (self.draft.providerBox.currentIndex(), self.draft.modelBox.currentText(), self.baseEdit.text()),
            "jev": (self.jev.providerBox.currentIndex(), self.jev.modelBox.currentText()),
        }

    def _pending_connection(self):
        if self._conn_mode == "api":
            return (settings.connection_mode() != "api" or bool(self.draft.keyEdit.text())
                    or self._fields()["api"] != self._saved_fields["api"])
        st = self._cli_statuses.get(self._cli_selected)
        if self._cli_selected != settings.cli_agent() and (self._cli_detecting or (st and not st["logged_in"])):
            return False
        return (settings.connection_mode() != "cli" or self._cli_selected != settings.cli_agent()
                or self.cliModelEdit.text() != settings.cli_model(self._cli_selected))

    def _update_save_state(self):
        if self._loading or not self._saved_fields:
            return
        now = self._fields()
        saved = self._saved_fields
        dirty = now["general"] != saved["general"] or self._pending_connection()
        if self.jevEnableSwitch.isChecked():
            dirty |= not settings.use_jev() or bool(self.jev.keyEdit.text()) or now["jev"] != saved["jev"]
        self.saveButton.setVisible(bool(dirty))
        self.revertButton.setVisible(bool(dirty))

    @staticmethod
    def _button(text, slot, *, primary=False):
        b = QPushButton(text)
        b.setObjectName("applePrimaryBtn" if primary else "appleSecondaryBtn")
        b.setMinimumHeight(30)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(slot)
        return b

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 800
        self.sidebar.setFixedWidth(172 if compact else 204)
        self.contentFrame.layout().setContentsMargins(16 if compact else 26, 20, 16 if compact else 26, 12)
        self.listSearch.setFixedWidth(136 if compact else 206)
        self.listHint.setVisible(not compact)

    @staticmethod
    def _scroll(page):
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        scroll.viewport().setAutoFillBackground(False)
        page.setAutoFillBackground(False)
        return scroll

    def _new_toggle(self, parent=None) -> _AppleToggle:
        t = _AppleToggle(parent)
        t.set_theme(self._theme)
        self._toggles.append(t)
        return t

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous():
            self._close_chat_list()
            window_track.set_taskbar_identity(int(self.winId()))
        try:
            window_track.set_native_dark_titlebar(int(self.winId()), self._theme == "dark")
        except Exception:
            pass

    def changeEvent(self, event):
        super().changeEvent(event)
        if (event.type() == event.Type.ActivationChange and self.isActiveWindow()
                and getattr(self, "_status_refresh", False)):
            self._status_refresh = False
            self._cli_note("")
            self._refresh_cli_cards_async()

    def hideEvent(self, event):
        if not event.spontaneous() and self.internalWinId():
            window_track.set_taskbar_identity(int(self.internalWinId()), clear=True)
        super().hideEvent(event)

    def closeEvent(self, event):
        event.ignore()
        if self.isVisible() and self.has_pending_edits():
            prompt = QMessageBox(self)
            prompt.setWindowTitle("保存设置")
            prompt.setText("关闭前保存尚未应用的更改？")
            save = prompt.addButton("保存", QMessageBox.AcceptRole)
            discard = prompt.addButton("不保存", QMessageBox.DestructiveRole)
            cancel = prompt.addButton("取消", QMessageBox.RejectRole)
            prompt.setDefaultButton(save)
            prompt.setEscapeButton(cancel)
            window_track.set_native_dark_titlebar(int(prompt.winId()), self._theme == "dark")
            prompt.exec()
            if prompt.clickedButton() == save:
                self._save()
                if self.has_pending_edits():
                    return
            elif prompt.clickedButton() != discard:
                return
        self.hide()

    def _select_tab(self, idx: int):
        titles = ("同步与记录", "回复偏好", "模型与 Agent", "外观与更新")
        if not 0 <= idx < len(titles):
            return
        self.stack.setCurrentIndex(idx)
        self._close_chat_list()
        self.pageTitle.setText(titles[idx])
        for i, item in enumerate(self._nav_items):
            item.setChecked(i == idx)
        if idx == 2 and not self._cli_statuses:
            self._refresh_cli_cards_async(auto_link=False)

    # ---------- Tab 0: 同步与记录 ----------
    def _build_tab_sync(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        app_group = _GroupCard(page)
        self.chatAppsDialog = _ChatAppSettings(self)
        self.chatAppsButton = QPushButton("聊天软件")
        self.chatAppsButton.setObjectName("chatListButton")
        self.chatAppsButton.setCursor(Qt.PointingHandCursor)
        self.chatAppsButton.setFixedHeight(44)
        self.chatAppsButton.clicked.connect(self.chatAppsDialog.open)
        more = QHBoxLayout(self.chatAppsButton)
        more.setContentsMargins(0, 0, 12, 0)
        more.addStretch()
        self.chatAppsSummary = self._make_lbl("", "chatListCount")
        self.chatAppsSummary.setAttribute(Qt.WA_TransparentForMouseEvents)
        more.addWidget(self.chatAppsSummary)
        app_group.add_row(self.chatAppsButton, padding=(0, 0, 0, 0))
        lay.addWidget(app_group)

        heading = QHBoxLayout()
        self.curChatLabel = _ChatHeading()
        heading.addWidget(self.curChatLabel, 1)
        self.correctNameButton = self._button("更正名称", lambda: self._correct_name(self._current_conversation()))
        self.correctNameButton.setObjectName("correctName")
        self.correctNameButton.setIconSize(QSize(13, 13))
        self.correctNameButton.setAccessibleName("更正当前会话名称")
        heading.addWidget(self.correctNameButton)
        heading.setContentsMargins(0, 0, 4, 0)
        lay.addLayout(heading)
        sess_group = _GroupCard(page)
        self.curSyncSwitch = self._new_toggle(sess_group)
        self.curSyncSwitch.checkedChanged.connect(self._on_cur_sync_toggled)
        sess_group.add_kv_row("同步聊天记录", self.curSyncSwitch, "将这个会话的新消息保存在本机。")
        self.curReplySwitch = self._new_toggle(sess_group)
        self.curReplySwitch.checkedChanged.connect(self._on_cur_reply_toggled)
        sess_group.add_kv_row("伴聊建议", self.curReplySwitch, "关闭后隐藏建议，停止为这个会话调用模型。")
        lay.addWidget(sess_group)
        lay.addWidget(self._make_lbl("新会话默认设置", "sectionLabel"))
        defaults = _GroupCard(page)
        self.defaultSyncSwitch = self._new_toggle(defaults)
        self.defaultSyncSwitch.checkedChanged.connect(self._default_sync_toggled)
        self.defaultCompanionSwitch = self._new_toggle(defaults)
        self.defaultCompanionSwitch.checkedChanged.connect(self._default_companion_toggled)
        self.syncListButton = _ChatListButton()
        self.replyListButton = _ChatListButton()
        for title, toggle, button in (("同步聊天记录", self.defaultSyncSwitch, self.syncListButton),
                                      ("伴聊建议", self.defaultCompanionSwitch, self.replyListButton)):
            defaults.add_kv_row(title, toggle, padding=(16, 1, 16, 1))
            toggle.setAccessibleName(f"新会话默认开启{title}")
            button.clicked.connect(lambda checked=False, b=button: self._open_chat_list(b))
        lay.addWidget(defaults)
        lay.addWidget(self._make_lbl("会话名单", "sectionLabel"))
        lists = _GroupCard(page)
        for button in (self.syncListButton, self.replyListButton):
            lists.add_row(button, padding=(0, 0, 0, 0))
        lay.addWidget(lists)
        lay.addWidget(self._make_lbl("本地记录", "sectionLabel"))
        dir_group = _GroupCard(page)
        dir_row = QWidget(dir_group)
        dl = QVBoxLayout(dir_row)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(6)
        dl.addWidget(self._make_lbl("存储位置", "rowTitle"))
        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self.dirEdit = QLineEdit(dir_row)
        self.dirEdit.setObjectName("appleInput")
        self.dirEdit.setFixedHeight(28)
        self.dirEdit.setPlaceholderText(settings.default_collected_dir())
        self.dirEdit.setAccessibleName("聊天记录存储位置")
        ctrl.addWidget(self.dirEdit, 1)
        for text, cb in (
            ("选择…", self._pick_collected_dir),
            ("恢复默认", lambda: self.dirEdit.setText(settings.default_collected_dir())),
            ("打开", self._open_selected_dir),
        ):
            b = QPushButton(text, dir_row)
            b.setObjectName("appleSecondaryBtn")
            b.setFixedHeight(28)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(cb)
            ctrl.addWidget(b)
        dl.addLayout(ctrl)
        dir_group.add_row(dir_row, padding=(16, 12, 16, 12))
        self.ocrButton = QPushButton("实时识别记录")
        self.ocrButton.setObjectName("chatListButton")
        self.ocrButton.setCursor(Qt.PointingHandCursor)
        self.ocrButton.setCheckable(True)
        self.ocrButton.setFixedHeight(44)
        more = QHBoxLayout(self.ocrButton)
        more.setContentsMargins(0, 0, 16, 0)
        more.addStretch()
        self.ocrArrow = self._make_lbl("展开  ⌄", "rowSub")
        self.ocrArrow.setAttribute(Qt.WA_TransparentForMouseEvents)
        more.addWidget(self.ocrArrow)
        dir_group.add_row(self.ocrButton, padding=(0, 0, 0, 0))
        self.ocrPanel = QWidget()
        ocr = QVBoxLayout(self.ocrPanel)
        ocr.setContentsMargins(16, 0, 16, 6)
        ocr.setSpacing(4)
        self.feed = QPlainTextEdit()
        self.feed.setObjectName("appleTextArea")
        self.feed.setReadOnly(True)
        self.feed.setFixedHeight(180)
        self.feed.setMaximumBlockCount(_LOG_LINES)
        self.feed.setPlaceholderText("识别到的会话原文会显示在这里。")
        ocr.addWidget(self.feed)
        debug = QHBoxLayout()
        debug.addWidget(self._make_lbl("显示 OCR 调试窗口", "rowTitle"), 1)
        self.debugSwitch = self._new_toggle()
        self.debugSwitch.setAccessibleName("显示 OCR 调试窗口")
        self.debugSwitch.checkedChanged.connect(self._debug_toggled)
        debug.addWidget(self.debugSwitch)
        ocr.addLayout(debug)
        self.ocrPanel.hide()
        dir_group._lay.addWidget(self.ocrPanel)
        self.ocrButton.toggled.connect(self._expand_ocr)
        lay.addWidget(dir_group)
        lay.addStretch()
        self.syncPages = QStackedWidget()
        self.syncScroll = self._scroll(page)
        self.syncPages.addWidget(self.syncScroll)
        self.syncPages.addWidget(self._build_chat_list())
        self.stack.addWidget(self.syncPages)

    def _expand_ocr(self, on):
        self.ocrPanel.setVisible(on)
        self.ocrArrow.setText("收起  ⌃" if on else "展开  ⌄")
        if on:
            QTimer.singleShot(0, lambda: self.syncScroll.ensureWidgetVisible(self.ocrPanel, 0, 4))

    def _build_chat_list(self):
        self._active_list: _ChatListButton | None = None
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        layout.setAlignment(Qt.AlignTop)
        header = QHBoxLayout()
        header.setSpacing(10)
        self.listBack = QPushButton(page)
        self.listBack.setObjectName("listBack")
        self.listBack.setFixedSize(34, 34)
        self.listBack.setAccessibleName("返回同步与记录")
        self.listBack.setToolTip("返回同步与记录 (Esc)")
        self.listBack.setCursor(Qt.PointingHandCursor)
        self.listBack.clicked.connect(self._close_chat_list)
        header.addWidget(self.listBack)
        self.listTitle = self._make_lbl("", "pageTitle")
        header.addWidget(self.listTitle)
        self.listCount = self._make_lbl("", "listCount")
        self.listCount.setAlignment(Qt.AlignCenter)
        self.listCount.setFixedHeight(22)
        header.addWidget(self.listCount)
        self.listHint = self._make_lbl("点击标签更正名称", "rowSub")
        header.addWidget(self.listHint)
        self.hintTimer = QTimer(self.listHint)
        self.hintTimer.setSingleShot(True)
        self.hintTimer.timeout.connect(lambda: self.listHint.setText("点击标签更正名称"))
        header.addStretch()
        self.listSearch = QLineEdit(page)
        self.listSearch.setObjectName("chatSearch")
        self.listSearch.setPlaceholderText("搜索会话")
        self.searchAction = self.listSearch.addAction(FluentIcon.SEARCH.icon(), QLineEdit.LeadingPosition)
        self.searchAction.triggered.connect(self.listSearch.setFocus)
        self.listSearch.setClearButtonEnabled(True)
        self.listSearch.setFixedSize(208, 32)
        self.listSearch.textChanged.connect(self._filter_chat_list)
        header.addWidget(self.listSearch)
        layout.addLayout(header)
        self.listFilter = QSortFilterProxyModel(page)
        self.listFilter.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.chatList = _ChatList(page)
        self.chatList.setModel(self.listFilter)
        self.chatTags = _ChatTag(self.chatList)
        self.chatList.setItemDelegate(self.chatTags)
        self.chatList.setEditTriggers(QListView.NoEditTriggers)
        self.chatList.clicked.connect(lambda index: self._correct_name(index.data()))
        self.chatList.setMouseTracking(True)
        self.chatList.setObjectName("chatList")
        self.chatList.setFlow(QListView.LeftToRight)
        self.chatList.setWrapping(True)
        self.chatList.setResizeMode(QListView.Adjust)
        self.chatList.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.chatList.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.listEmpty = self._make_lbl("", "rowSub")
        self.listEmpty.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.listEmpty.setContentsMargins(0, 42, 0, 0)
        self.listBody = QStackedWidget(page)
        self.listBody.addWidget(self.chatList)
        self.listBody.addWidget(self.listEmpty)
        layout.addWidget(self.listBody, 1)
        return page

    def _open_chat_list(self, button: _ChatListButton):
        self.listHint.setText("点击标签更正名称")
        self.listSearch.clear()
        self._active_list = button
        self.listFilter.setSourceModel(button.names)
        self.pageTitle.hide()
        self.footer.hide()
        self.syncPages.setCurrentIndex(1)
        self._refresh_chat_details()
        self.chatList.scrollToTop()
        self.listBack.setFocus()

    def _close_chat_list(self):
        self._active_list = None
        self.syncPages.setCurrentIndex(0)
        self.pageTitle.show()
        self.footer.show()
        # 打开设置和切页时停在内容区，单击或 Tab 仍能进入编辑。
        self.contentFrame.setFocus()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            if self._active_list:
                self._close_chat_list()
            else:
                self.close()
            return
        super().keyPressEvent(event)

    def _correct_name(self, name: str):
        if name and name != settings.MOMENTS_TITLE:
            _NameCorrection(self, name).open()

    def _name_corrected(self, name: str, merged: bool):
        self.refresh_sync_summary()
        message = "已合并同名会话" if merged else "已更正会话名称"
        if not self._active_list:
            self._show_feedback(message)
            return
        self.listHint.setText(message)
        self.hintTimer.start(2500)
        if self.listSearch.text().strip().casefold() not in name.casefold():
            self.listSearch.clear()
        source = self._active_list.names
        match = source.match(source.index(0, 0), Qt.DisplayRole, name, 1, Qt.MatchExactly)
        if match:
            index = self.listFilter.mapFromSource(match[0])
            self.chatList.setCurrentIndex(index)
            self.chatList.scrollTo(index)

    def _refresh_chat_details(self):
        if self._active_list:
            model = self._active_list.names
            current = self._current_conversation()
            if model.current != current:
                model.current = current
                self.chatList.scheduleDelayedItemsLayout()
            model.relationships = settings.chat_relationships()
            self._filter_chat_list()
            self.chatList.viewport().update()

    def _filter_chat_list(self):
        button = self._active_list
        if not button:
            return
        query = self.listSearch.text().strip()
        self.listFilter.setFilterFixedString(query)
        n = self.listFilter.rowCount()
        count = f"{n} / {button.names.rowCount()}" if query else str(n)
        self.listTitle.setText(button.text())
        self.listCount.setText(count)
        self.listEmpty.setText("没有匹配的会话" if query else "暂无会话")
        self.listBody.setCurrentWidget(self.chatList if n else self.listEmpty)

    # ---------- Tab 1: 回复偏好 ----------
    def _build_tab_pref(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        cp = (16, 6, 16, 6)
        lay.setSpacing(12)
        lay.addWidget(self._make_lbl("对话与口吻", "sectionLabel"))
        g1 = _GroupCard(page)
        # 关系背景
        rel_wrap = QWidget(g1)
        rl = QHBoxLayout(rel_wrap)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(8)
        self.relationshipBox = _ChoiceBox(rel_wrap)
        self.relationshipBox.setAccessibleName("默认对话关系")
        self.relationshipBox.setObjectName("appleCombo")
        self.relationshipBox.setFixedWidth(124)
        self.relationshipBox.addItems([T(name) for name, _ in _RELATIONSHIPS])
        self.relEdit = QLineEdit(rel_wrap)
        self.relEdit.setObjectName("appleInput")
        self.relEdit.setFixedSize(132, 30)
        self.relEdit.setPlaceholderText("如：群友 / 客户")
        self.relationshipBox.currentIndexChanged.connect(
            lambda idx: self.relEdit.setVisible(_RELATIONSHIPS[idx][1] is None)
        )
        rl.addWidget(self.relationshipBox)
        rl.addWidget(self.relEdit)
        g1.add_kv_row("默认对话关系", rel_wrap, "可在挂耳为单个会话更改关系。", padding=cp)

        # 说话风格（样本不足提示直接显示为副标题，不额外占用一行高度）
        style_row = QWidget(g1)
        srl = QHBoxLayout(style_row)
        srl.setContentsMargins(0, 0, 0, 0)
        srl.setSpacing(12)
        s_left = QVBoxLayout()
        s_left.setContentsMargins(0, 0, 0, 0)
        s_left.setSpacing(1)
        s_left.addWidget(self._make_lbl("个人说话风格", "rowTitle"))
        self.styleSubLabel = self._make_lbl("补充希望保留的表达习惯。", "rowSub")
        self.styleSubLabel.setWordWrap(True)
        s_left.addWidget(self.styleSubLabel)
        self.sampleNudge = self._make_lbl("样本较少，可以先描述你的语气。", "warnHint")
        self.sampleNudge.setWordWrap(True)
        self.sampleNudge.hide()
        s_left.addWidget(self.sampleNudge)
        srl.addLayout(s_left, 1)
        self.styleEdit = QLineEdit(style_row)
        self.styleEdit.setObjectName("appleInput")
        self.styleEdit.setFixedSize(224, 30)
        self.styleEdit.setAccessibleName("个人说话风格")
        self.styleEdit.setPlaceholderText("例如，直说重点，少用句号")
        srl.addWidget(self.styleEdit, 0, Qt.AlignVCenter)
        g1.add_row(style_row, padding=cp)

        # 参考消息数
        self.contextBox = QSpinBox(g1)
        self.contextBox.setObjectName("appleSpin")
        self.contextBox.setRange(3, 30)
        self.contextBox.setFixedSize(60, 30)
        self.contextBox.setButtonSymbols(QSpinBox.NoButtons)
        self.contextBox.setAccessibleName("参考消息数")
        self.contextBox.setAlignment(Qt.AlignCenter)
        self.contextBox.setSuffix(" 条")
        count = QFrame()
        count.setObjectName("stepper")
        count_row = QHBoxLayout(count)
        count_row.setContentsMargins(1, 1, 1, 1)
        count_row.setSpacing(0)
        less = self._button("−", self.contextBox.stepDown)
        more = self._button("＋", self.contextBox.stepUp)
        for button, label in ((less, "减少参考消息"), (more, "增加参考消息")):
            button.setObjectName("stepButton")
            button.setAccessibleName(label)
            button.setFixedSize(32, 30)
            button.setAutoRepeat(True)
        count_row.addWidget(less)
        for item in (self.contextBox, more):
            bar = QFrame()
            bar.setObjectName("appleHairline")
            bar.setFixedSize(1, 17)
            count_row.addWidget(bar, 0, Qt.AlignCenter)
            count_row.addWidget(item)
        self.contextBox.valueChanged.connect(lambda n: less.setEnabled(n > self.contextBox.minimum()))
        self.contextBox.valueChanged.connect(lambda n: more.setEnabled(n < self.contextBox.maximum()))
        less.setEnabled(False)
        g1.add_kv_row("参考消息数", count, "3–30 条，群聊建议 15 条", padding=cp)

        # 实时口吻学习（将学习统计合并在副标题里，省去额外一行）
        p_row = QWidget(g1)
        prl = QHBoxLayout(p_row)
        prl.setContentsMargins(0, 0, 0, 0)
        prl.setSpacing(12)
        p_left = QVBoxLayout()
        p_left.setContentsMargins(0, 0, 0, 0)
        p_left.setSpacing(1)
        p_left.addWidget(self._make_lbl("实时口吻学习", "rowTitle"))
        self.personaStatusLabel = self._make_lbl("未采纳建议时自动吸收你的手打回复与纠偏", "rowSub")
        self.personaStatusLabel.setWordWrap(True)
        p_left.addWidget(self.personaStatusLabel)
        prl.addLayout(p_left, 1)
        clear_btn = QPushButton("清空记录…", p_row)
        clear_btn.setObjectName("appleSecondaryBtn")
        clear_btn.setFixedHeight(30)
        clear_btn.setCursor(Qt.PointingHandCursor)
        clear_btn.clicked.connect(self._clear_persona)
        self.personaSwitch = self._new_toggle(p_row)
        self.personaSwitch.setAccessibleName("实时口吻学习")
        self.personaSwitch.checkedChanged.connect(self._persona_toggled)
        prl.addWidget(clear_btn, 0, Qt.AlignVCenter)
        prl.addWidget(self.personaSwitch, 0, Qt.AlignVCenter)
        g1.add_row(p_row, padding=cp)
        lay.addWidget(g1)

        # 组 2：群聊防噪策略
        lay.addWidget(self._make_lbl("群聊", "sectionLabel"))
        g2 = _GroupCard(page)
        self.noiseSwitch = self._new_toggle(g2)
        self.noiseSwitch.checkedChanged.connect(self._noise_toggled)
        g2.add_kv_row("过滤无关消息", self.noiseSwitch, "表情、单字和笑声仍会同步，但不会替换当前建议。", padding=cp)

        self.protectSwitch = self._new_toggle(g2)
        self.protectSwitch.checkedChanged.connect(self._protect_toggled)
        g2.add_kv_row("保留待发建议", self.protectSwitch, "收到新消息后，手动刷新才会替换当前建议。", padding=cp)

        t_wrap = QWidget(g2)
        tl = QHBoxLayout(t_wrap)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(10)
        self.atCheck = QCheckBox("填入带 @", t_wrap)
        self.atCheck.setObjectName("appleCheck")
        self.atCheck.toggled.connect(self._at_prefix_toggled)
        self.atCheck.setCursor(Qt.PointingHandCursor)
        self.targetSwitch = self._new_toggle(t_wrap)
        self.targetSwitch.checkedChanged.connect(self._target_toggled)
        tl.addWidget(self.atCheck)
        tl.addWidget(self.targetSwitch)
        g2.add_kv_row("群聊指定回复对象", t_wrap, "右键点击挂耳选择要回复的群友。", padding=cp)

        lay.addWidget(g2)
        lay.addWidget(self._make_lbl("朋友圈", "sectionLabel"))
        moments = _GroupCard(page)
        self.momentsVisionSwitch = self._new_toggle(moments)
        self.momentsVisionSwitch.checkedChanged.connect(self._moments_vision_toggled)
        moments.add_kv_row("评论参考配图", self.momentsVisionSwitch, "根据所选模型使用配图。")
        self.visionNote = moments.findChild(QLabel, "rowSub")
        lay.addWidget(moments)
        lay.addStretch(1)
        self.stack.addWidget(self._scroll(page))

    # ---------- Tab 2: 模型与 Agent ----------
    def _build_tab_models(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self._fetched = _Fetched()
        self._fetched.done.connect(self._models_fetched)

        self._cli_sig = _CliWorkerSignal()
        self._cli_sig.detect_done.connect(self._on_cli_detect_done)
        self._cli_sig.progress.connect(self._on_cli_progress)
        self._cli_sig.install_done.connect(self._on_cli_install_done)
        self._cli_sig.test_done.connect(self._on_cli_test_done)
        self._cli_selected = settings.cli_agent() or "codex"
        self._cli_statuses: dict[str, dict] = {}
        self._conn_mode = settings.connection_mode()
        self._testing = None
        self._tested_model = None
        self._installing = None
        self._cli_models = {}
        self._status_refresh = False
        lay.setSpacing(12)
        lay.addWidget(self._make_lbl("起草回复", "sectionLabel"))
        self.engineOuterGroup = QFrame(page)
        self.engineOuterGroup.setObjectName("appleGroup")
        eg = QVBoxLayout(self.engineOuterGroup)
        eg.setContentsMargins(16, 8, 16, 6)
        eg.setSpacing(0)

        top = QHBoxLayout()
        top.addWidget(self._make_lbl("连接方式", "rowTitle"))
        top.addStretch()
        self.modeGroup = QButtonGroup(self)
        track = QFrame()
        track.setObjectName("appleSegTrack")
        switches = QHBoxLayout(track)
        switches.setContentsMargins(3, 3, 3, 3)
        switches.setSpacing(2)
        for idx, (label, key) in enumerate((("CLI Agent", "cli"), ("API Key 直连", "api"))):
            button = QPushButton(label)
            button.setObjectName("appleSegBtn")
            button.setFixedSize(100, 28)
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda _, mode=key: self._switch_conn_mode(mode, user_action=True))
            self.modeGroup.addButton(button, idx)
            switches.addWidget(button)
        top.addWidget(track)
        eg.addLayout(top)
        eg.addSpacing(9)
        eg.addWidget(self._separator())

        self.cliAccBody = QWidget(self.engineOuterGroup)
        cb = QVBoxLayout(self.cliAccBody)
        cb.setContentsMargins(0, 0, 0, 0)
        cb.setSpacing(0)
        selector = QHBoxLayout()
        selector.setContentsMargins(0, 11, 0, 8)
        selector.setSpacing(8)
        selector.addWidget(self._make_lbl("CLI 工具", "rowTitle"))
        self.cliBadgeLbl = self._make_lbl("检测中", "idleChip")
        self.cliBadgeLbl.setFixedHeight(22)
        selector.addWidget(self.cliBadgeLbl)
        selector.addStretch()
        self.agentBox = _ChoiceBox(self.cliAccBody)
        self.agentBox.setAccessibleName("选择 CLI 工具")
        self.agentBox.setMinimumWidth(206)
        self.agentBox.setMaxVisibleItems(10)
        self.agentBox.setItemDelegate(_AgentMenuItem(self))
        self.agentBox.view().setMinimumWidth(304)
        for aid, spec in cli_agents.CLI_AGENTS.items():
            self.agentBox.addItem(spec.name, aid)
        self.agentBox.activated.connect(lambda idx: self._select_cli_agent(self.agentBox.itemData(idx)))
        selector.addWidget(self.agentBox)
        cb.addLayout(selector)
        self.cliStatusLabel = self._make_lbl("", "rowSub")
        self.cliStatusLabel.setTextFormat(Qt.PlainText)
        self.cliStatusLabel.setWordWrap(True)
        self.cliStatusLabel.setContentsMargins(0, 2, 0, 4)
        self.cliStatusLabel.hide()
        cb.addWidget(self.cliStatusLabel)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.setContentsMargins(0, 0, 0, 12)
        self.autoButton = self._button("检测并连接", self._auto_detect_and_link_cli)
        self.autoButton.setObjectName("keyLink")
        actions.addWidget(self.autoButton)
        actions.addStretch()
        self.cliInstallBtn = self._button("安装", self._install_selected_cli, primary=True)
        self.cliLoginBtn = self._button("终端登录", self._login_selected_cli)
        self.cliTestBtn = self._button("测试连接", self._test_selected_cli)
        self.cliTestBtn.setToolTip("发送一条固定测试消息，可能消耗额度。测试成功后启用该工具。")
        for b in (self.cliInstallBtn, self.cliLoginBtn, self.cliTestBtn):
            actions.addWidget(b)
        cb.addLayout(actions)
        cb.addWidget(self._separator())
        model_row = QHBoxLayout()
        model_row.setContentsMargins(0, 10, 0, 10)
        model_row.addWidget(self._make_lbl("起草模型", "rowTitle"))
        model_row.addStretch()
        self.cliModelEdit = QLineEdit()
        self.cliModelEdit.setObjectName("appleInput")
        self.cliModelEdit.setFixedSize(206, 30)
        self.cliModelEdit.setAccessibleName("CLI 起草模型")
        self.cliModelEdit.setPlaceholderText("使用 CLI 默认模型")
        self.cliModelEdit.setToolTip("留空使用当前 CLI 的默认模型")
        model_row.addWidget(self.cliModelEdit)
        cb.addLayout(model_row)

        self.codexSpeedRow = QWidget(self.cliAccBody)
        speed = QVBoxLayout(self.codexSpeedRow)
        speed.setSpacing(0)
        speed.setContentsMargins(0, 0, 0, 0)
        speed.addWidget(self._separator())
        speed_row = QHBoxLayout()
        speed_row.setContentsMargins(0, 10, 0, 10)
        speed_row.setSpacing(8)
        speed.addLayout(speed_row)
        copy = QVBoxLayout()
        copy.setSpacing(2)
        copy.addWidget(self._make_lbl("Codex 速度", "rowTitle"))
        self.codexSpeedHint = self._make_lbl("", "rowSub")
        self.codexSpeedHint.setWordWrap(True)
        copy.addWidget(self.codexSpeedHint)
        speed_row.addLayout(copy, 1)
        track = QFrame(self.codexSpeedRow)
        track.setObjectName("appleSegTrack")
        segments = QHBoxLayout(track)
        segments.setContentsMargins(3, 3, 3, 3)
        segments.setSpacing(2)
        self.codexSpeeds = QButtonGroup(track)
        self.codexSpeedButtons = {}
        for label, speed, tip in (
            ("标准", "standard", "伴聊使用标准速度，不影响 Codex 的全局设置"),
            ("Fast", "fast", "仅在伴聊中请求 Fast，需要模型支持，可能消耗更多额度"),
        ):
            btn = QPushButton(label, track)
            btn.setObjectName("appleSegBtn")
            btn.setToolTip(tip)
            btn.setAccessibleName("Codex 速度 · " + label)
            btn.setCheckable(True)
            btn.setFixedSize(76, 28)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, value=speed: self._codex_speed_changed(value))
            self.codexSpeeds.addButton(btn)
            self.codexSpeedButtons[speed] = btn
            segments.addWidget(btn)
        speed_row.addWidget(track)
        cb.addWidget(self.codexSpeedRow)

        eg.addWidget(self.cliAccBody)
        self.apiAccBody = QWidget(self.engineOuterGroup)
        ab = QVBoxLayout(self.apiAccBody)
        ab.setContentsMargins(0, 8, 0, 10)
        ab.setSpacing(8)
        self.apiBadgeLbl = self._make_lbl("未启用", "idleChip")
        self.apiBadgeLbl.setFixedHeight(22)
        self.draft = self._model_row_group(ab, "draft", providers.DRAFT_PROVIDERS)
        eg.addWidget(self.apiAccBody)
        eg.addWidget(self._separator())
        self.sharedThinkCard = QFrame(self.engineOuterGroup)
        self.sharedThinkCard.setObjectName("sharedThinkCard")
        st_row = QHBoxLayout(self.sharedThinkCard)
        st_row.setContentsMargins(0, 6, 0, 0)
        st_row.setSpacing(10)
        stl = QVBoxLayout()
        stl.setContentsMargins(0, 0, 0, 0)
        stl.setSpacing(2)
        stl.addWidget(self._make_lbl("深度思考", "rowTitle"))
        self.thinkingHint = self._make_lbl("支持推理的模型会花更多时间思考。", "rowSub")
        self.thinkingHint.setWordWrap(True)
        stl.addWidget(self.thinkingHint)
        st_row.addLayout(stl, 1)
        self.thinkingSwitch = self._new_toggle(self.sharedThinkCard)
        self.thinkingSwitch.setAccessibleName("深度思考")
        self.thinkingSwitch.checkedChanged.connect(self._thinking_toggled)
        st_row.addWidget(self.thinkingSwitch, 0, Qt.AlignVCenter)
        eg.addWidget(self.sharedThinkCard)

        lay.addWidget(self.engineOuterGroup)

        # ===== 大组 2（并列独立）：判断 · Jev（可选） =====
        lay.addWidget(self._make_lbl("判断与排序", "sectionLabel"))
        self.jevOuterCard = _GroupCard(page)

        jev_head_w = QWidget(self.jevOuterCard)
        jh = QHBoxLayout(jev_head_w)
        jh.setContentsMargins(0, 0, 0, 0)
        jh.setSpacing(10)
        jl = QVBoxLayout()
        jl.setContentsMargins(0, 0, 0, 0)
        jl.setSpacing(2)
        j_title_row = QHBoxLayout()
        j_title_row.setContentsMargins(0, 0, 0, 0)
        j_title_row.setSpacing(7)
        j_title_row.addWidget(self._make_lbl("Jev 情绪分析", "rowTitle"))
        self.jevStateChip = self._make_lbl("已关闭", "idleChip")
        self.jevStateChip.setFixedHeight(22)
        j_title_row.addWidget(self.jevStateChip)
        j_title_row.addStretch(1)
        jl.addLayout(j_title_row)
        detail = self._make_lbl("按单聊情绪为建议排序。需单独配置密钥，服务商可能收费。", "rowSub")
        detail.setWordWrap(True)
        jl.addWidget(detail)
        jh.addLayout(jl, 1)
        self.jevEnableSwitch = self._new_toggle(jev_head_w)
        self.jevEnableSwitch.setAccessibleName("Jev 情绪分析")
        self.jevEnableSwitch.checkedChanged.connect(self._on_jev_enable_toggled)
        jh.addWidget(self.jevEnableSwitch, 0, Qt.AlignVCenter)
        self.jevOuterCard.add_row(jev_head_w, padding=(16, 7, 16, 7))

        self.jevDetailWrap = QWidget(self.jevOuterCard)
        jdl = QVBoxLayout(self.jevDetailWrap)
        jdl.setContentsMargins(16, 0, 16, 12)
        jdl.setSpacing(6)
        jsep = QFrame(self.jevDetailWrap)
        jsep.setObjectName("appleHairline")
        jsep.setFixedHeight(1)
        jdl.addWidget(jsep)
        self.jev = self._model_row_group(jdl, "jev", providers.JEV_PROVIDERS)
        self.jevOuterCard._lay.addWidget(self.jevDetailWrap)
        self.jevDetailWrap.hide()

        lay.addWidget(self.jevOuterCard)
        lay.addStretch(1)
        self.stack.addWidget(self._scroll(page))

    @staticmethod
    def _separator():
        line = QFrame()
        line.setObjectName("appleHairline")
        line.setFixedHeight(1)
        return line

    # ---------- Tab 3: 外观与更新 ----------
    def _build_tab_system(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        self.updateCard = _GroupCard(page)
        u_row = QWidget(self.updateCard)
        ul = QHBoxLayout(u_row)
        ul.setContentsMargins(0, 0, 0, 0)
        self.updateLabel = self._make_lbl("", "rowTitle")
        ul.addWidget(self.updateLabel, 1)
        self.updateLinkBtn = QPushButton("前往下载", u_row)
        self.updateLinkBtn.setObjectName("applePrimaryBtn")
        self.updateLinkBtn.setFixedHeight(26)
        self.updateLinkBtn.setCursor(Qt.PointingHandCursor)
        self.updateLinkBtn.clicked.connect(self._open_update_url)
        ul.addWidget(self.updateLinkBtn)
        self.updateCard.add_row(u_row)
        self.updateCard.hide()
        lay.addWidget(self.updateCard)

        # 外观预览
        lay.addWidget(self._make_lbl("主题", "sectionLabel"))
        g_app = _GroupCard(page)
        app_wrap = QWidget(g_app)
        aw = QVBoxLayout(app_wrap)
        aw.setContentsMargins(0, 0, 0, 0)
        aw.setSpacing(10)

        app_hdr = QHBoxLayout()
        app_hdr.setContentsMargins(0, 0, 0, 0)
        app_hdr.addWidget(self._make_lbl("外观模式", "rowTitle"))
        app_hdr.addStretch(1)
        self.appearHintLbl = self._make_lbl("实时识别当前聊天窗底色，自动切换浅色或深色", "rowSub")
        app_hdr.addWidget(self.appearHintLbl)
        aw.addLayout(app_hdr)

        cards_row = QHBoxLayout()
        cards_row.setContentsMargins(0, 0, 0, 0)
        cards_row.setSpacing(10)
        self.lightCard = _AppearanceCard("light", "浅色", "清爽通透白底", app_wrap)
        self.lightCard.clicked.connect(lambda: self.owner.set_theme("light"))
        self.darkCard = _AppearanceCard("dark", "深色", "低眩光深灰磨砂", app_wrap)
        self.darkCard.clicked.connect(lambda: self.owner.set_theme("dark"))
        self.autoCard = _AppearanceCard("auto", "跟随聊天窗", "自动匹配聊天底色", app_wrap)
        self.autoCard.clicked.connect(lambda: self.owner.set_theme("auto"))
        cards_row.addWidget(self.lightCard, 1)
        cards_row.addWidget(self.darkCard, 1)
        cards_row.addWidget(self.autoCard, 1)
        aw.addLayout(cards_row)
        g_app.add_row(app_wrap, padding=(14, 11, 14, 11))

        self.glowSwitch = self._new_toggle(g_app)
        self.glowSwitch.checkedChanged.connect(self._glow_toggled)
        g_app.add_kv_row("窗口微光边框", self.glowSwitch, "为聊天窗口和挂耳显示蓝紫色细边框。")
        lay.addWidget(g_app)

        # 更新源
        lay.addWidget(self._make_lbl("软件更新", "sectionLabel"))
        g_sys = _GroupCard(page)
        self.updateSwitch = self._new_toggle(g_sys)
        self.updateSwitch.checkedChanged.connect(self._update_toggled)
        g_sys.add_kv_row("启动时检查更新", self.updateSwitch, "有新版本时，设置图标会显示红点。")

        self.repoEdit = QLineEdit(g_sys)
        self.repoEdit.setObjectName("appleInput")
        self.repoEdit.setFixedSize(232, 30)
        self.repoEdit.setPlaceholderText("所有者/仓库名")
        g_sys.add_kv_row("更新来源", self.repoEdit, "从此 GitHub 仓库检查新版本。")
        lay.addWidget(g_sys)
        lay.addStretch(1)
        self.stack.addWidget(self._scroll(page))

    @staticmethod
    def _make_lbl(text: str, obj_name: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName(obj_name)
        return lbl

    def _model_row_group(self, box, kind, table):
        group = SimpleNamespace(kind=kind, table=table, ids=list(table), revision=0)
        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        grid.addWidget(self._make_lbl("服务商", "rowTitle"), 0, 0)
        group.providerBox = _ChoiceBox()
        group.providerBox.setAccessibleName("服务商")
        group.providerBox.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        group.providerBox.addItems([table[i].name for i in group.ids])
        if kind == "draft":
            grid.addWidget(group.providerBox, 0, 1, 1, 2)
            grid.addWidget(self.apiBadgeLbl, 0, 3)
        else:
            grid.addWidget(group.providerBox, 0, 1, 1, 3)

        grid.addWidget(self._make_lbl("API 密钥", "rowTitle"), 1, 0)
        group.keyEdit = QLineEdit()
        group.keyEdit.setObjectName("appleInput")
        group.keyEdit.setAccessibleName("判断密钥" if kind == "jev" else "起草密钥")
        group.keyEdit.setEchoMode(QLineEdit.Password)
        group.keyEdit.setFixedHeight(30)
        group.keyEdit.returnPressed.connect(self._save)
        grid.addWidget(group.keyEdit, 1, 1, 1, 2)
        if kind == "jev":
            group.createKey = self._button("创建密钥 ↗", self._open_jev_keys)
            group.createKey.setObjectName("keyLink")
            grid.addWidget(group.createKey, 1, 3)
        else:
            group.keyState = self._make_lbl("", "rowSub")
            grid.addWidget(group.keyState, 1, 3, Qt.AlignCenter)
        grid.addWidget(self._make_lbl("模型", "rowTitle"), 2, 0)
        group.modelBox = _ChoiceBox()
        group.modelBox.setAccessibleName("模型")
        group.modelBox.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        group.modelBox.setEditable(True)
        group.modelBox.setInsertPolicy(QComboBox.NoInsert)
        grid.addWidget(group.modelBox, 2, 1, 1, 2)
        group.fetchButton = self._button("获取模型", lambda: self._fetch_models(group))
        group.fetchButton.setProperty("fetchModels", True)
        grid.addWidget(group.fetchButton, 2, 3)
        box.addLayout(grid)

        if kind == "draft":
            self.baseRowWidget = QWidget()
            bl = QHBoxLayout(self.baseRowWidget)
            bl.setContentsMargins(0, 2, 0, 0)
            bl.setSpacing(8)
            self.baseLabel = self._make_lbl("Base URL", "rowSub")
            self.baseEdit = QLineEdit()
            self.baseEdit.setObjectName("appleInput")
            self.baseEdit.setFixedHeight(26)
            self.baseEdit.setPlaceholderText("https://你的服务/v1")
            self.baseEdit.textEdited.connect(self._base_edited)
            bl.addWidget(self.baseLabel)
            bl.addWidget(self.baseEdit, 1)
            self.baseRowWidget.hide()
            box.addWidget(self.baseRowWidget)

        group.status = self._make_lbl("", "rowSub")
        group.status.setTextFormat(Qt.PlainText)
        group.status.setWordWrap(True)
        group.status.hide()
        box.addWidget(group.status)
        group.keyEdit.textChanged.connect(lambda: self._key_changed(group))
        group.providerBox.currentIndexChanged.connect(lambda _: self._provider_changed(group))
        group.modelBox.currentTextChanged.connect(group.modelBox.setToolTip)
        if kind == "jev":
            group.modelBox.currentTextChanged.connect(lambda _: self._apply_jev_toggle_ui(self.jevEnableSwitch.isChecked()))
        else:
            group.modelBox.currentTextChanged.connect(lambda _: self._refresh_mode_summaries())
        return group

    @staticmethod
    def _provider_of(group):
        return group.ids[max(0, group.providerBox.currentIndex())]

    def _stored_key(self, group):
        provider = self._provider_of(group)
        if group.kind == "jev":
            return settings.jev_key() if provider == settings.jev_provider() else ""
        if provider != settings.draft_provider():
            return ""
        if provider in providers.CUSTOM and self.baseEdit.text().strip() != settings.draft_base_url():
            return ""
        return settings.llm_key()

    def _open_jev_keys(self):
        spec = self.jev.table[self._provider_of(self.jev)]
        if not QDesktopServices.openUrl(QUrl(spec.keys_url)):
            self.jev.status.setText(f"未能打开浏览器，请访问 {spec.keys_url}")
            self.jev.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.jev.status.show()

    def _key_changed(self, group):
        group.revision += 1
        group.fetchButton.setEnabled(True)
        if group.modelBox.count() and not self._uses_jev_presets(group):
            self._populate_models(group, group.modelBox.currentText())
        group.status.hide()
        if group.kind == "jev":
            self._apply_jev_toggle_ui(self.jevEnableSwitch.isChecked())
        else:
            self._refresh_mode_summaries()

    def _base_edited(self):
        if self.draft.keyEdit.text():
            self.draft.keyEdit.clear()
        else:
            self._key_changed(self.draft)
        self._sync_model_fields()

    def _provider_changed(self, group):
        provider = self._provider_of(group)
        saved = settings.jev_provider() if group.kind == "jev" else settings.draft_provider()
        stored = settings.jev_model() if group.kind == "jev" else settings.draft_model()
        if group.kind == "draft":
            self.baseEdit.setText(settings.draft_base_url() if provider == saved else "")
        self._set_group(group, provider, stored if provider == saved else group.table[provider].default,
                        changed_provider=True)
        self._sync_model_fields()

    def _sync_model_fields(self):
        for group in (self.jev, self.draft):
            provider = self._provider_of(group)
            name = group.table[provider].name
            group.providerBox.setToolTip(name)
            configured = bool(self._stored_key(group))
            if group.kind == "jev":
                group.createKey.setToolTip(f"在浏览器中打开 {name} 的密钥管理页")
                group.createKey.setAccessibleName(f"前往 {name} 创建密钥")
            else:
                group.keyState.setText(T("密钥已存") if configured else T("未填写"))
            group.keyEdit.setToolTip("使用当前 Windows 用户的环境变量，留空保留原密钥。" if configured
                                     else f"请粘贴自己的 {name} 密钥。")
            group.keyEdit.setPlaceholderText("已保存，留空保留" if configured else "粘贴密钥")
        self._apply_jev_toggle_ui(self.jevEnableSwitch.isChecked())
        custom = self._provider_of(self.draft) in providers.CUSTOM
        self.baseRowWidget.setVisible(custom)
        self._refresh_mode_summaries()

    def _refresh_mode_summaries(self):
        if not hasattr(self, "draft"):
            return
        pending = bool(self.draft.keyEdit.text().strip())
        ready = not pending and bool(self._stored_key(self.draft))
        api = self._conn_mode == "api"
        caption = "未启用" if not api else ("● 已配置" if ready else "待保存" if pending else "待填密钥")
        self._set_model_badge(self.apiBadgeLbl, caption, api and ready)
        show_speed = not api and self._cli_selected == "codex"
        self.codexSpeedRow.setVisible(show_speed)
        if show_speed:
            self._refresh_codex_speed()
        st = self._cli_statuses.get(self._cli_selected)
        connected = not api and bool(st and st["logged_in"])
        self._set_model_badge(self.cliBadgeLbl, "未启用" if api else self._agent_caption(st), connected)
        provider = self._provider_of(self.draft)
        agent = None if api else self._cli_selected
        name = (providers.DRAFT_PROVIDERS[provider].name if api else
                cli_agents.CLI_AGENTS[agent].name if agent in cli_agents.CLI_AGENTS else "当前工具")
        thinking = draft.supports_thinking(provider, agent)
        self.thinkingSwitch.setEnabled(thinking)
        self._set_toggle_quiet(self.thinkingSwitch, thinking and settings.thinking())
        self.thinkingHint.setText("开启后请求更深入的推理，可能增加等待时间。" if thinking else
                                  f"伴聊暂不能调整 {name} 的推理深度，沿用模型默认设置。")

        # 这一项位于「回复偏好」，始终反映已生效的连接，避免未登录的候选工具改变隐私设置。
        active = settings.cli_agent() if settings.connection_mode() == "cli" else None
        saved_provider = settings.draft_provider()
        vision = draft.supports_vision(saved_provider, active)
        source = (cli_agents.CLI_AGENTS[active].name if active in cli_agents.CLI_AGENTS
                  else providers.DRAFT_PROVIDERS[saved_provider].name)
        if not vision:
            note = f"{source} 当前仅发送文字，已保留配图偏好。"
        elif active == "claude":
            version = ".".join(map(str, cli_agents.CLAUDE_VISION_MIN_VERSION))
            note = f"Claude Code {version} 起可传图，旧版只发送文字。"
        else:
            note = "开启后发送当前动态的裁剪图，关闭后只发送识别出的文字。"
        self.visionNote.setText(note)
        self.momentsVisionSwitch.setEnabled(vision)
        self._set_toggle_quiet(self.momentsVisionSwitch, vision and settings.moments_vision())
        self._update_save_state()

    @staticmethod
    def _agent_caption(st):
        if not st:
            return "检测中"
        if st["logged_in"]:
            return "● 已登录" if st.get("auth_state") == "signed_in" else "● 检测到凭据"
        if st.get("auth_state") == "unverified":
            return "待验证"
        return "待登录" if st["installed"] else "未安装"

    def _set_model_badge(self, badge, text, active):
        badge.setText(text)
        badge.setObjectName("liveChip" if active else "idleChip")
        self._repolish(badge)

    def _uses_jev_presets(self, group):
        return group.kind == "jev" and self._provider_of(group) == "openrouter"

    def _populate_models(self, group, current, models=None):
        box = group.modelBox
        presets = self._uses_jev_presets(group)
        group.fetchButton.setText("验证密钥" if presets else "获取模型")
        if models is None:
            models = jev_client.OPENROUTER_MODELS if presets else ()
        box.lineEdit().setPlaceholderText("输入模型 ID 或从右侧选择" if models else "输入模型 ID 或获取模型")
        # clear / addItems 会先后选中空值和首项。保留手填 ID，获取列表本身不算改设置。
        with QSignalBlocker(box):
            box.clear()
            box.addItems(models)
            box.setCurrentIndex(box.findText(current))
            if box.currentIndex() < 0:
                box.setEditText(current)
            box.lineEdit().setCursorPosition(0)
        box.setToolTip(current)

    def _fetch_models(self, group):
        provider = self._provider_of(group)
        custom = group.kind == "draft" and provider in providers.CUSTOM
        base = self.baseEdit.text().strip() if custom else None
        key = group.keyEdit.text().strip() or self._stored_key(group)
        if not key:
            if group.kind == "jev":
                self._apply_jev_toggle_ui(True)
            else:
                group.status.setText(T("先填密钥"))
                group.status.show()
            group.keyEdit.setFocus()
            return
        if custom and not base:
            group.status.setText(T("先填 Base URL"))
            group.status.show()
            return
        group.status.setText("正在验证密钥…" if self._uses_jev_presets(group) else T("获取中…"))
        group.status.show()
        group.fetchButton.setEnabled(False)
        threading.Thread(target=self._list_models, args=(group, group.revision, provider, key, base), daemon=True).start()

    def _list_models(self, group, revision, provider, key, base):
        try:
            if group.kind == "jev":
                models = jev_client.list_models(provider, key)
            else:
                spec = providers.DRAFT_PROVIDERS[provider]
                models = llm.list_models(spec.protocol, base or spec.base, key, headers=spec.headers)
                if spec.keep:
                    models = [m for m in models if spec.keep(m)]
            reason = "" if models else "未返回模型"
        except Exception as exc:
            models, reason = [], jev_client.redact_secrets(str(exc).replace(key, "[已隐藏]"))[:100]
        self._fetched.done.emit(group, revision, models, reason)

    def _models_fetched(self, group, revision, models, reason):
        if revision != group.revision:
            return
        group.fetchButton.setEnabled(True)
        if not models:
            group.status.setText(reason or T("获取失败，检查密钥或网络"))
            group.status.show()
            return
        if self._uses_jev_presets(group):
            status = f"密钥验证通过 · {group.modelBox.count()} 个预设可选"
        else:
            self._populate_models(group, group.modelBox.currentText(), models)
            status = f"共 {len(models)} 个模型 · 点击模型框右侧箭头选择"
        if group.keyEdit.text().strip():
            status += " · 点击「保存设置」使用新密钥"
        group.status.setText(status)
        group.status.show()

    def _set_group(self, group, provider, model, *, changed_provider=False):
        group.revision += 1
        group.fetchButton.setEnabled(True)
        # 保存后 load() 仍可继续选择。更换来源、放弃临时密钥或地址时丢弃旧目录。
        typed = group.keyEdit.text().strip()
        same_source = (not changed_provider and provider == self._provider_of(group)
                       and (not typed or typed == self._stored_key(group))
                       and (provider not in providers.CUSTOM or self.baseEdit.text().strip() == settings.draft_base_url()))
        with QSignalBlocker(group.providerBox), QSignalBlocker(group.keyEdit):
            group.providerBox.setCurrentIndex(group.ids.index(provider))
            group.keyEdit.clear()
        box = group.modelBox
        models = [box.itemText(i) for i in range(box.count())] if same_source and box.count() else None
        self._populate_models(group, model, models)
        group.status.setText("")
        group.status.hide()

    # ---------- 连接方式、Jev 与 CLI 状态 ----------
    @staticmethod
    def _repolish(widget: QWidget):
        st = widget.style()
        if st is not None:
            st.unpolish(widget)
            st.polish(widget)
        widget.update()

    def _switch_conn_mode(self, mode: str, user_action: bool = False):
        is_cli = mode == "cli"
        self._conn_mode = "cli" if is_cli else "api"

        self.modeGroup.button(0 if is_cli else 1).setChecked(True)
        self.cliAccBody.setVisible(is_cli)
        self.apiAccBody.setVisible(not is_cli)
        self._sync_cli_action_buttons()
        if is_cli:
            self._refresh_cli_cards_async(auto_link=False)

        # 用户主动点击切换且目标方式已就绪时，立刻保存生效，零模棱两可
        if user_action:
            if is_cli:
                st = self._cli_statuses.get(self._cli_selected)
                if st and st["logged_in"]:
                    settings.save(connection_mode_text="cli", cli_agent_text=self._cli_selected)
                    self._show_feedback(f"已切换为 CLI Agent（{st['name']}），立即生效。")
                else:
                    self._show_feedback("选择已登录的 CLI，或按提示完成登录。")
            else:
                if self._stored_key(self.draft) and not self.draft.keyEdit.text().strip():
                    settings.save(connection_mode_text="api")
                    self._show_feedback(f"已切换为 API Key 直连（{self.draft.table[self._provider_of(self.draft)].name}），立即生效。")
                else:
                    self._show_feedback("请填写 API 密钥后点「保存设置」即可启用。")
        self._refresh_mode_summaries()

    def _apply_jev_toggle_ui(self, on: bool):
        self.jevDetailWrap.setVisible(on)
        typed = bool(self.jev.keyEdit.text().strip())
        stored = bool(self._stored_key(self.jev))
        active = (on and stored and not typed and settings.use_jev()
                  and self.jev.modelBox.currentText().strip() == settings.jev_model())
        if not on:
            label = "已关闭"
        elif active:
            label = "● 已开启"
        elif typed or stored:
            label = "待保存"
        else:
            label = "待填密钥"
            name = self.jev.table[self._provider_of(self.jev)].name.removesuffix(" 直连")
            self.jev.status.setText(f"登录 {name} 创建密钥，复制后粘贴到上方，再点「保存设置」。")
            self.jev.status.show()
        self._set_model_badge(self.jevStateChip, label, active)

    def _on_jev_enable_toggled(self, on: bool):
        if not on:
            settings.save(use_jev_on=False)
            self._show_feedback("已关闭 Jev 情绪分析。")
        elif self._stored_key(self.jev) and not self.jev.keyEdit.text().strip():
            settings.save(use_jev_on=True)
            self._show_feedback("已开启 Jev 情绪分析。")
        else:
            self._show_feedback("")
        self._apply_jev_toggle_ui(on)

    def _apply_cli_statuses(self, statuses: list[dict], auto_link: bool = False):
        self._cli_statuses = {s["id"]: s for s in statuses}
        for idx in range(self.agentBox.count()):
            aid = self.agentBox.itemData(idx)
            st = self._cli_statuses.get(aid)
            self.agentBox.setItemData(idx, self._agent_caption(st), Qt.AccessibleDescriptionRole)
        self.agentBox.view().viewport().update()
        if self._cli_selected not in cli_agents.CLI_AGENTS:
            self._cli_selected = "codex"
        if auto_link and self._conn_mode == "cli":
            current = self._cli_statuses.get(self._cli_selected, {})
            best = self._cli_selected if current.get("logged_in") else next(
                (st["id"] for st in statuses if st["logged_in"]), None
            )
            if self._cli_selected == "antigravity" and not current.get("logged_in"):
                self._cli_note("请先安装 Antigravity CLI。" if not current.get("installed") else "请先完成 Google 授权，或点击「测试连接」。")
            elif best:
                self._select_cli_agent(best)
                self._show_feedback(f"已选用 {self._cli_statuses[best]['name']}，可点击「测试连接」验证。")
                return
            else:
                self._cli_note("还没有已登录的工具。请选择一个 CLI 完成安装和登录。")
        self._sync_cli_action_buttons()
        self._refresh_mode_summaries()

    def _refresh_cli_cards(self):
        """同步刷新（供单测或安装回调后直接更新）。"""
        self._apply_cli_statuses(cli_agents.detect_all(check_login=False), auto_link=False)

    def _refresh_cli_cards_async(self, auto_link: bool = False):
        """在后台线程探测 CLI Agent 状态，绝不阻塞 UI 主线程。"""
        if self._cli_detecting:
            return
        self._cli_detecting = True
        self.autoButton.setEnabled(False)
        self._detect_selection = self._cli_selected
        if auto_link:
            self._cli_note("正在检测本机的 CLI…")

        def _job():
            try:
                statuses = cli_agents.detect_all()
            except Exception:
                statuses = []
            try:
                self._cli_sig.detect_done.emit(statuses, auto_link)
            except RuntimeError:
                pass

        threading.Thread(target=_job, daemon=True).start()

    def _on_cli_detect_done(self, statuses: list, auto_link: bool):
        self._cli_detecting = False
        self.autoButton.setEnabled(True)
        if statuses:
            self._apply_cli_statuses(statuses, auto_link=auto_link and self._detect_selection == self._cli_selected)
        elif self._conn_mode == "cli":
            self._cli_note("检测失败，请重新检测。")
            self._set_model_badge(self.cliBadgeLbl, "检测失败", False)

    def _select_cli_agent(self, agent_id: str):
        if agent_id != self._cli_selected:
            self._cli_models[self._cli_selected] = self.cliModelEdit.text()
            self.feedback.clear()
            self._cli_selected = agent_id
            self.cliModelEdit.setText(self._cli_models.get(agent_id, settings.cli_model(agent_id)))
        self._cli_note("")
        st = self._cli_statuses.get(agent_id)
        if st and st["logged_in"] and self._conn_mode == "cli":
            settings.save(connection_mode_text="cli", cli_agent_text=agent_id)
        elif st and not st["logged_in"]:
            self._cli_note("完成登录后可切换到此工具，当前连接保持不变。" if st["installed"] else
                           "请先安装并登录此工具。当前连接保持不变。")
        self._sync_cli_action_buttons()
        self._refresh_mode_summaries()

    def _cli_note(self, text):
        self.cliStatusLabel.setText(text)
        self.cliStatusLabel.setVisible(bool(text))

    def _refresh_codex_speed(self):
        speed = settings.codex_speed()
        self.codexSpeedButtons[speed].setChecked(True)
        self.codexSpeedHint.setText("Fast 需模型支持，可能消耗更多额度" if speed == "fast"
                                    else "仅影响伴聊，不改变 Codex 全局设置")

    def _codex_speed_changed(self, speed: str):
        try:
            settings.save(codex_speed_text=speed)
        except (OSError, ValueError):
            self._show_feedback("速度设置保存失败，请检查配置文件。", error=True)
        else:
            self._show_feedback("Codex 速度已保存，下次起草生效。")
        self._refresh_codex_speed()

    def _sync_cli_action_buttons(self):
        aid = self._cli_selected
        self.agentBox.setCurrentIndex(self.agentBox.findData(aid))
        self.autoButton.setText("重新检测" if aid == "antigravity" else "检测并连接")
        self.autoButton.setToolTip("重新检查 Antigravity 的安装和登录状态" if aid == "antigravity" else
                                   "检测本机 CLI，优先连接当前已登录的工具")
        st = self._cli_statuses.get(aid)
        installed = bool(st and st["installed"])
        logged_in = bool(st and st["logged_in"])
        self.cliInstallBtn.setVisible(bool(st and not installed))
        self.cliInstallBtn.setEnabled(not self._installing)
        external = aid in cli_agents.CLI_AGENTS and cli_agents.CLI_AGENTS[aid].install_kind == "external"
        self.cliInstallBtn.setText("前往官网安装 ↗" if external else "安装 CLI")
        self.cliModelEdit.setEnabled(not st or installed)
        self.cliLoginBtn.setVisible(installed)
        self.cliLoginBtn.setText("重新登录" if logged_in else "终端登录")
        self.cliTestBtn.setVisible(installed)
        self.cliTestBtn.setEnabled(not self._testing)
        self.cliLoginBtn.setObjectName("appleSecondaryBtn" if logged_in else "applePrimaryBtn")
        self._repolish(self.cliLoginBtn)

    def _auto_detect_and_link_cli(self):
        self._refresh_cli_cards_async(auto_link=True)

    def _install_selected_cli(self):
        aid = self._cli_selected
        spec = cli_agents.CLI_AGENTS[aid]
        if spec.install_kind == "external":
            ok = QDesktopServices.openUrl(QUrl(spec.install_pkg))
            self._status_refresh = ok
            self._cli_note("按 Google 指南安装 agy，返回后重新检测并登录。" if ok else f"请打开 {spec.install_pkg} 安装。")
            return
        self._installing = aid
        self.cliInstallBtn.setEnabled(False)
        self._cli_note(f"正在安装 {spec.name}…")

        def _job():
            ok, msg = cli_agents.install_agent(aid, on_progress=self._cli_sig.progress.emit)
            self._cli_sig.install_done.emit(aid, ok, msg)

        threading.Thread(target=_job, daemon=True).start()

    def _on_cli_progress(self, text: str):
        if self._installing == self._cli_selected:
            self._cli_note(text)

    def _on_cli_install_done(self, agent_id: str, ok: bool, msg: str):
        self._installing = None
        self._sync_cli_action_buttons()
        if agent_id == self._cli_selected:
            self._cli_note(msg)
        self._refresh_cli_cards_async()

    def _login_selected_cli(self):
        _ok, msg = cli_agents.launch_login_terminal(self._cli_selected)
        self._status_refresh = _ok
        self._cli_note(msg)

    def _test_selected_cli(self):
        aid = self._cli_selected
        model = self.cliModelEdit.text().strip() or None
        speed = settings.codex_speed() if aid == "codex" else "standard"
        thinking = self.thinkingSwitch.isEnabled() and self.thinkingSwitch.isChecked()
        self._testing = aid
        self._tested_model = model
        self.cliTestBtn.setEnabled(False)
        self._cli_note(f"正在向 {cli_agents.CLI_AGENTS[aid].name} 发送测试请求…")

        def _job():
            try:
                out = cli_agents.chat(
                    aid, '只输出 JSON 数组 ["连接成功"]', ["测试连接"], model=model, timeout=25,
                    thinking=thinking, codex_speed=speed,
                )
                result = out.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
                try:
                    ok = json.loads(result) == ["连接成功"]
                except ValueError:
                    ok = False
                self._cli_sig.test_done.emit(aid, ok, "连接成功。" if ok else "未收到预期的测试回复，请检查模型和登录状态。")
            except Exception as exc:
                self._cli_sig.test_done.emit(aid, False, f"测试失败：{exc}")

        threading.Thread(target=_job, daemon=True).start()

    def _on_cli_test_done(self, agent_id: str, ok: bool, msg: str):
        self._testing = None
        self.cliTestBtn.setEnabled(True)
        if (agent_id != self._cli_selected or self._conn_mode != "cli" or
                self._tested_model != (self.cliModelEdit.text().strip() or None)):
            return
        self._cli_note(msg)
        if ok:
            if agent_id in self._cli_statuses:
                self._cli_statuses[agent_id].update(installed=True, logged_in=True, auth_state="signed_in")
                self._sync_cli_action_buttons()
            settings.save(connection_mode_text="cli", cli_agent_text=agent_id,
                          cli_model_text=self.cliModelEdit.text().strip())
            self._refresh_mode_summaries()
            self._show_feedback(f"{cli_agents.CLI_AGENTS[agent_id].name} 测试通过并已保存。")

    # ---------- 主题样式 ----------
    def apply_theme(self, mode: str, pref: str | None = None):
        self._theme = "dark" if mode == "dark" else "light"
        if pref is not None:
            self._theme_pref = pref if pref in ("light", "dark", "auto") else self._theme
        else:
            self._theme_pref = self._theme
        pal = _APPLE[self._theme]
        self.listBack.setIcon(FluentIcon.LEFT_ARROW.icon(color=pal["accent"]))
        self.correctNameButton.setIcon(FluentIcon.EDIT.icon(color=pal["accent"]))
        self.searchAction.setIcon(FluentIcon.SEARCH.icon(color=pal["text_sec"]))
        self.chatTags.theme = self._theme
        self.chatList.viewport().update()
        for item in self._nav_items:
            item.set_theme(self._theme)
        for t in self._toggles:
            t.set_theme(self._theme)
        self.agentBox.view().viewport().update()
        self.lightCard.set_theme(self._theme)
        self.darkCard.set_theme(self._theme)
        self.autoCard.set_theme(self._theme)
        self.lightCard.setChecked(self._theme_pref == "light")
        self.darkCard.setChecked(self._theme_pref == "dark")
        self.autoCard.setChecked(self._theme_pref == "auto")
        if self._theme_pref == "auto":
            cur_txt = "深色" if self._theme == "dark" else "浅色"
            self.appearHintLbl.setText(f"自动跟随聊天窗底色（当前识别为{cur_txt}）")
        elif self._theme_pref == "dark":
            self.appearHintLbl.setText("已固定为深色主题")
        else:
            self.appearHintLbl.setText("已固定为浅色主题")
        try:
            if self.internalWinId():
                window_track.set_native_dark_titlebar(int(self.internalWinId()), self._theme == "dark")
        except Exception:
            pass

        self.setStyleSheet(
            "QWidget { font-family: 'SF Pro Text', 'PingFang SC', 'Segoe UI Variable Text', 'Microsoft YaHei UI', 'Segoe UI'; font-size: 13px; }"
            "QScrollArea { border: none; background: transparent; }"
            "QScrollBar:vertical { width: 10px; background: transparent; margin: 0; }"
            f"QScrollBar::handle:vertical {{ background: {pal['seg_border']}; min-height: 32px; margin: 0 2px; border-radius: 3px; }}"
            f"QScrollBar::handle:vertical:hover {{ background: {pal['text_sec']}; }}"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
            f"QWidget#appleSettingsHost {{ background: {pal['canvas']}; }}"
            f"QMessageBox {{ background: {pal['canvas']}; }}"
            f"QMessageBox QLabel {{ color: {pal['text']}; padding: 8px 0; }}"
            f"QMessageBox QPushButton {{ background: {pal['btn_bg']}; color: {pal['text']}; "
            f"border: 1px solid {pal['input_border']}; border-radius: 8px; padding: 6px 16px; }}"
            f"QMessageBox QPushButton:default {{ background: {pal['accent']}; color: white; }}"
            f"QMessageBox QPushButton:focus {{ border-color: {pal['seg_focus']}; }}"
            f"QDialog#nameCorrection, QDialog#chatAppSettings {{ background: {pal['canvas']}; }}"
            f"QPushButton#correctName {{ background: transparent; border: none; border-radius: 6px; "
            f"color: {pal['accent']}; font-size: 12px; }}"
            f"QPushButton#correctName:hover, QPushButton#correctName:focus {{ background: {pal['accent_soft']}; }}"
            f"QFrame#appleShell {{ background: {pal['canvas']}; border: none; }}"
            f"QFrame#appleSidebar {{ background: {pal['sidebar']}; border: none; border-right: 1px solid {pal['hairline']}; }}"
            f"QFrame#appleCanvas {{ background: {pal['canvas']}; border: none; }}"
            f"QLabel#sidebarBrand {{ color: {pal['text']}; font-size: 16px; font-weight: 600; }}"
            f"QLabel#pageTitle {{ color: {pal['text']}; font-size: 21px; font-weight: 600; }}"
            f"QLabel#sectionLabel {{ color: {pal['text_sec']}; font-size: 13px; font-weight: 600; padding-left: 4px; }}"
            f"QLabel#rowTitle {{ color: {pal['text']}; font-size: 14px; font-weight: 500; }}"
            f"QLabel#rowSub, QLabel#feedbackLbl {{ color: {pal['text_sec']}; font-size: 12px; }}"
            f"QLabel#warnHint {{ color: {pal['orange']}; font-size: 12px; }}"
            f"QLabel#liveChip {{ background: {pal['green_soft']}; color: {pal['green_text']}; "
            f"border-radius: 9px; padding: 2px 8px; font-size: 12px; font-weight: 600; }}"
            f"QLabel#idleChip {{ background: {pal['idle_pill_bg']}; color: {pal['text_sec']}; "
            f"border-radius: 9px; padding: 2px 8px; font-size: 12px; font-weight: 500; }}"
            f"QFrame#appleGroup {{ background: {pal['card']}; border: 1px solid {pal['card_border']}; border-radius: 13px; }}"
            f"QFrame#appleHairline {{ background: {pal['hairline']}; border: none; }}"
            f"QLineEdit#appleInput, QSpinBox#appleSpin, QComboBox#appleCombo {{ "
            f"background: {pal['input_bg']}; color: {pal['text']}; border: 1px solid {pal['input_border']}; "
            f"border-radius: 8px; padding: 2px 8px; font-size: 13px; }}"
            f"QFrame#stepper {{ background: {pal['btn_bg']}; border-radius: 9px; border: 1px solid {pal['card_border']}; }}"
            "QSpinBox#appleSpin { padding: 0; border: none; background: transparent; }"
            f"QPushButton#stepButton {{ color: {pal['text']}; background: {pal['btn_bg']}; font-size: 16px;"
            f"border: none; border-radius: 7px; }}"
            f"QPushButton#stepButton:disabled {{ color: {pal['text_sec']}; }}"
            f"QPushButton#stepButton:hover, QPushButton#stepButton:focus {{ background: {pal['accent_soft']}; }}"
            "QComboBox#appleCombo { padding-right: 4px; }"
            "QComboBox#appleCombo::drop-down { border: none; width: 28px; }"
            "QComboBox#appleCombo::drop-down:editable { width: 44px; }"
            "QComboBox#appleCombo::down-arrow { image: none; }"
            "QComboBox#appleCombo QAbstractItemView::item { min-height: 30px; padding: 1px 8px; }"
            f"QComboBox#appleCombo QLineEdit {{ background: transparent; color: {pal['text']}; border: none; }}"
            f"QLineEdit#appleInput:focus, QSpinBox#appleSpin:focus, QComboBox#appleCombo:focus {{ border: 1.5px solid {pal['accent']}; }}"
            f"QComboBox#appleCombo QAbstractItemView {{ background: {pal['card']}; color: {pal['text']}; "
            f"selection-background-color: {pal['accent']}; selection-color: #ffffff; border: 1px solid {pal['card_border']}; }}"
            f"QPlainTextEdit#appleTextArea {{ background: transparent; color: {pal['text']}; border: none; font-size: 12px; }}"
            f"QPushButton#chatListButton {{ background: transparent; border: none; border-radius: 8px; "
            f"text-align: left; padding-left: 16px; color: {pal['text']}; font-size: 14px; font-weight: 500; }}"
            f"QPushButton#chatListButton:enabled:hover, QPushButton#chatListButton:focus {{ background: {pal['nav_hover']}; }}"
            f"QPushButton#chatListButton:pressed {{ background: {pal['accent_soft']}; }}"
            f"QLabel#chatListCount {{ background: transparent; color: {pal['accent']}; font-size: 12px; }}"
            f"QLabel#chatListCount:disabled {{ color: {pal['text_sec']}; }}"
            f"QPushButton#listBack {{ background: {pal['card']}; border: 1px solid {pal['card_border']}; border-radius: 9px; }}"
            f"QPushButton#listBack:hover, QPushButton#listBack:pressed {{ background: {pal['accent_soft']}; }}"
            f"QLabel#listCount {{ background: {pal['outer_well']}; color: {pal['text_sec']}; "
            f"font-size: 12px; font-weight: 600; padding: 0 8px; border-radius: 11px; }}"
            f"QLineEdit#chatSearch {{ background: {pal['outer_well']}; color: {pal['text']}; border: 1px solid transparent; "
            f"font-size: 12px; padding: 0 5px; border-radius: 9px; }}"
            f"QLineEdit#chatSearch:focus {{ border-color: {pal['accent']}; background: {pal['input_bg']}; }}"
            f"QListView#chatList {{ background: transparent; border: none; outline: 0; color: {pal['text']}; font-size: 13px; }}"
            f"QCheckBox#appleCheck {{ color: {pal['text']}; font-size: 12px; spacing: 6px; }}"
            f"QPushButton#applePrimaryBtn {{ background: {pal['accent']}; color: #ffffff; border: none; "
            f"border-radius: 8px; padding: 0 14px; font-size: 13px; font-weight: 500; }}"
            f"QPushButton#applePrimaryBtn:hover {{ background: {pal['accent_hover']}; }}"
            f"QPushButton#applePrimaryBtn:disabled {{ background: {pal['idle_pill_bg']}; color: {pal['text_sec']}; }}"
            f"QPushButton#appleSecondaryBtn {{ background: {pal['btn_bg']}; color: {pal['text']}; "
            f"border: 1px solid {pal['input_border']}; border-radius: 8px; padding: 0 11px; font-size: 13px; }}"
            f"QPushButton#appleSecondaryBtn:hover {{ background: {pal['btn_hover']}; }}"
            f"QPushButton#appleSecondaryBtn[fetchModels=true] {{ padding: 0 6px; }}"
            f"QPushButton#keyLink {{ background: transparent; color: {pal['accent']}; font-size: 12px; "
            f"border: none; border-radius: 4px; padding: 2px 4px; }}"
            f"QPushButton#keyLink:hover, QPushButton#keyLink:focus {{ background: {pal['accent_soft']}; }}"
            f"QPushButton#appleSecondaryBtn:disabled {{ color: {pal['text_sec']}; opacity: 0.5; }}"
            f"QFrame#appleSegTrack {{ background: {pal['seg_track']}; border-radius: 9px; "
            f"border: 1px solid {pal['seg_border']}; }}"
            f"QPushButton#appleSegBtn {{ background: transparent; color: {pal['text']}; "
            f"border: 1px solid transparent; border-radius: 6px; font-size: 12px; font-weight: 500; }}"
            f"QPushButton#appleSegBtn:hover {{ background: {pal['nav_hover']}; }}"
            f"QPushButton#appleSegBtn:checked {{ background: {pal['seg_active']}; color: {pal['text']}; font-weight: 600; }}"
            f"QPushButton#appleSegBtn:focus {{ border-color: {pal['seg_focus']}; }}"
            f"QPushButton#appleSecondaryBtn:focus, QPushButton#applePrimaryBtn:focus {{ border: 1px solid {pal['seg_focus']}; }}"
            f"QPushButton#appleSecondaryBtn:pressed {{ background: {pal['idle_pill_bg']}; }}"
            f"QPushButton#applePrimaryBtn:pressed {{ background: {pal['accent_hover']}; }}"
        )

    # ---------- 数据加载与保存 ----------
    def _open_selected_dir(self):
        path = self.dirEdit.text().strip() or settings.default_collected_dir()
        if path == settings.collected_dir():
            self.owner._open_collected_dir()
        elif not os.path.isdir(path):
            self._show_feedback("所选文件夹不存在，请先选择已有的文件夹。", error=True)
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(path))):
            self._show_feedback("无法打开所选文件夹，请检查访问权限。", error=True)

    def _pick_collected_dir(self):
        cur = self.dirEdit.text().strip() or settings.collected_dir()
        chosen = QFileDialog.getExistingDirectory(self, "选择聊天记录落盘文件夹", cur)
        if chosen:
            norm = os.path.normpath(chosen)
            self.dirEdit.setText(norm)
            self._show_feedback("保存设置后，新的聊天记录将写入所选文件夹。")

    def _open_update_url(self):
        if self._update_info:
            import webbrowser
            webbrowser.open(self._update_info[1])

    def _current_conversation(self) -> str:
        return settings.conversation_name(self.owner.current_chat())

    def _show_chat_app_summary(self, enabled: set[str]):
        summary = f"已开启 {len(enabled)} 个" if enabled else "全部关闭"
        self.chatAppsSummary.setText(f"{summary}  <span style='font-size:16px'>›</span>")
        self.chatAppsButton.setAccessibleName(f"聊天软件，{summary}")

    def refresh_sync_summary(self):
        chat = self._current_conversation()
        self.curChatLabel.set_chat(chat)
        has_chat = bool(chat)
        self.correctNameButton.setVisible(has_chat)
        self.curSyncSwitch.setEnabled(has_chat)
        self.curReplySwitch.setEnabled(has_chat)
        self._set_toggle_quiet(self.curSyncSwitch, settings.is_chat_synced(chat) if has_chat else False)
        self._set_toggle_quiet(self.curReplySwitch, (not settings.is_chat_reply_muted(chat)) if has_chat else False)

        if settings.default_sync_on():
            self.syncListButton.set_chats("已关闭同步", settings.muted_sync_chats())
        else:
            self.syncListButton.set_chats("已开启同步", settings.sync_chats())
        if settings.default_companion_on():
            self.replyListButton.set_chats("已关闭伴聊", settings.muted_reply_chats())
        else:
            self.replyListButton.set_chats("已开启伴聊", settings.enabled_reply_chats())
        self._refresh_chat_details()

    def refresh_sample_nudge(self, sample_count: int):
        total = max(sample_count, persona.stats(path=persona.path_for_chat(self.owner.current_chat()))["samples"])
        show_nudge = total < 2 and not settings.style().strip()
        self.sampleNudge.setVisible(show_nudge)
        self.styleSubLabel.setVisible(not show_nudge)

    def refresh_persona_summary(self):
        title = self.owner.current_chat()
        st = persona.stats(path=persona.path_for_chat(title))
        key, _, label = chatapps.split_title(title)[0].partition(":")
        prefix = dict(_CHAT_APP_NAMES)[key] + (" · " + label if label else "")
        prof = f" · {st['profile']}" if st["profile"] else ""
        self.personaStatusLabel.setText(
            f"{prefix} · 已学习 {st['samples']} 条本人原声 · {st['corrections']} 次人工纠偏{prof}"
        )

    def _clear_persona(self):
        title = self.owner.current_chat()
        key, _, label = chatapps.split_title(title)[0].partition(":")
        scope = dict(_CHAT_APP_NAMES)[key] + (" · " + label if label else "")
        confirm = QMessageBox(self)
        confirm.setWindowTitle("清空口吻学习记录")
        confirm.setText(f"清空「{scope}」本地学习的口吻和纠偏记录？此操作无法撤销。")
        clear = confirm.addButton("清空记录", QMessageBox.DestructiveRole)
        cancel = confirm.addButton("取消", QMessageBox.RejectRole)
        confirm.setDefaultButton(cancel)
        window_track.set_native_dark_titlebar(int(confirm.winId()), self._theme == "dark")
        confirm.exec()
        if confirm.clickedButton() != clear:
            return
        persona.clear(path=persona.path_for_chat(title))
        self.refresh_persona_summary()
        self.refresh_sample_nudge(self.owner._sample_count)
        self._show_feedback("已清空本地口吻学习记录。")

    def set_update_info(self, latest: str, url: str):
        self._update_info = (latest, url)
        self.updateLabel.setText(f"发现新版本 v{latest}")
        self.updateCard.show()
        self._nav_items[3].set_dot(True)

    def _set_toggle_quiet(self, toggle: QCheckBox, checked: bool):
        toggle.blockSignals(True)
        toggle.setChecked(bool(checked))
        toggle.blockSignals(False)

    def load(self):
        self._loading = True
        rel = settings.relationship()
        r_idx = next((i for i, (_, val) in enumerate(_RELATIONSHIPS) if val == rel), len(_RELATIONSHIPS) - 1)
        self.relationshipBox.setCurrentIndex(r_idx)
        self.relEdit.setText(rel if _RELATIONSHIPS[r_idx][1] is None else "")
        self.relEdit.setVisible(_RELATIONSHIPS[r_idx][1] is None)
        self.styleEdit.setText(settings.style())
        self.contextBox.setValue(settings.context())
        self._set_toggle_quiet(self.targetSwitch, settings.reply_target())
        self._set_toggle_quiet(self.atCheck, settings.at_prefix())
        self.atCheck.setEnabled(self.targetSwitch.isChecked())
        self._set_toggle_quiet(self.noiseSwitch, settings.group_noise_filter())
        self._set_toggle_quiet(self.protectSwitch, settings.protect_pending_reply())
        self._set_toggle_quiet(self.personaSwitch, settings.persona_learning())
        self._set_group(self.jev, settings.jev_provider(), settings.jev_model())
        self._set_group(self.draft, settings.draft_provider(), settings.draft_model())
        self.baseEdit.setText(settings.draft_base_url())
        self._cli_selected = settings.cli_agent() or "codex"
        self._cli_models.clear()
        self._cli_note("")
        self.cliModelEdit.setText(settings.cli_model())
        self._switch_conn_mode(settings.connection_mode(), user_action=False)
        jev_on = settings.use_jev()
        self._set_toggle_quiet(self.jevEnableSwitch, jev_on)
        self._apply_jev_toggle_ui(jev_on)
        self._refresh_cli_cards_async(auto_link=False)
        self._set_toggle_quiet(self.updateSwitch, settings.check_update() and update.valid_repo(settings.update_repo()))
        self.repoEdit.setText(settings.update_repo())
        self.dirEdit.setText(settings.collected_dir())
        self._set_toggle_quiet(self.glowSwitch, settings.glow_border())
        self._preview_glow(self.glowSwitch.isChecked())
        self._set_toggle_quiet(self.defaultCompanionSwitch, settings.default_companion_on())
        self._set_toggle_quiet(self.defaultSyncSwitch, settings.default_sync_on())
        self.set_debug_switch(settings.debug_view())
        self._sync_model_fields()
        self._show_chat_app_summary(settings.enabled_apps())
        self.refresh_sync_summary()
        self.refresh_persona_summary()
        self.refresh_sample_nudge(self.owner._sample_count)
        self.feedback.setText("")
        self._saved_fields = self._fields()
        self._loading = False
        self._update_save_state()

    def _thinking_toggled(self, on: bool):
        settings.save(thinking_on=on)
        self._show_feedback("已开启深度思考。" if on else "已关闭深度思考。")

    def _persona_toggled(self, on: bool):
        settings.save(persona_learning_on=on)
        self._show_feedback("已开启实时口吻学习。" if on else "已暂停实时口吻学习。")

    def _noise_toggled(self, on: bool):
        settings.save(group_noise_filter_on=on)
        self._show_feedback("已开启过滤无关消息。" if on else "已关闭过滤无关消息。")

    def _protect_toggled(self, on: bool):
        settings.save(protect_pending_reply_on=on)
        self._show_feedback("已开启保留待发建议。" if on else "已关闭保留待发建议。")

    def _target_toggled(self, on: bool):
        self.atCheck.setEnabled(on)
        settings.save(reply_target_on=on)
        self._show_feedback("已开启群聊指定回复对象。" if on else "已关闭群聊指定回复对象。")

    def _at_prefix_toggled(self, on: bool):
        settings.save(at_prefix_on=on)
        self._show_feedback("填入时添加 @ 和群友名称。" if on else "填入时只写回复正文。")

    def _moments_vision_toggled(self, on: bool):
        settings.save(moments_vision_on=on)
        self._show_feedback("评论将优先参考配图，模型不接受图片时使用文字。" if on else "朋友圈评论只发送文字，不传图。")

    def _update_toggled(self, on: bool):
        if on and not update.valid_repo(settings.update_repo()):
            self._set_toggle_quiet(self.updateSwitch, False)
            self._show_feedback("请先保存有效的更新来源，再开启检查。", error=True)
            self.repoEdit.setFocus()
            return
        settings.save(check_update_on=on)
        self._show_feedback("已开启启动检查更新。" if on else "已关闭启动检查更新。")

    def _default_companion_toggled(self, on: bool):
        settings.save(default_companion_on_val=on)
        chat = self._current_conversation()
        if chat and settings.is_chat_reply_muted(chat):
            self.owner.lyrics.hide()
        self.owner._refresh_rail_buttons()
        self.refresh_sync_summary()
        self._show_feedback(
            "新对话将默认开启伴聊。" if on else "新对话已切为默认关闭伴聊，需在挂耳按需开启。"
        )

    def _default_sync_toggled(self, on: bool):
        settings.save(default_sync_on_val=on)
        self.owner._refresh_rail_buttons()
        self.refresh_sync_summary()
        self._show_feedback(
            "新对话将默认开启本地同步。" if on else "新对话已切为默认关闭同步，需在挂耳按需开启。"
        )

    def _on_cur_sync_toggled(self, on: bool):
        chat = self._current_conversation()
        if chat:
            self.owner._set_chat_synced(chat, on)

    def _on_cur_reply_toggled(self, on: bool):
        chat = self._current_conversation()
        if chat:
            self.owner._set_chat_reply_enabled(chat, on)

    def _debug_toggled(self, on: bool):
        settings.save(debug_view_on=on)
        if self.owner.on_toggle_debug:
            self.owner.on_toggle_debug(on)

    def _preview_glow(self, on: bool):
        for card in (self.lightCard, self.darkCard, self.autoCard):
            card.set_glow(on)

    def _glow_toggled(self, on: bool):
        settings.save(glow_border_on=on)
        self._preview_glow(on)
        self.owner._refresh_glow_visibility()

    def set_debug_switch(self, on: bool):
        self._set_toggle_quiet(self.debugSwitch, on)

    def _show_feedback(self, text: str, error: bool = False):
        pal = _APPLE[self._theme]
        color = pal["red"] if error else pal["green_text"]
        self.feedbackTimer.start(8000 if error else 3500)
        self.feedback.setStyleSheet(f"color: {color}; font-size: 12px; background: transparent;")
        self.feedback.setText(text)

    def _save(self):
        repo = self.repoEdit.text().strip()
        if (self.updateSwitch.isChecked() or repo and repo != settings.update_repo()) and not update.valid_repo(repo):
            self._select_tab(3)
            self.repoEdit.setFocus()
            self._show_feedback("请按「所有者/仓库名」填写更新来源，或先关闭启动检查。", error=True)
            return
        relationship = _RELATIONSHIPS[self.relationshipBox.currentIndex()][1] or self.relEdit.text().strip()
        jev_provider = self._provider_of(self.jev)
        draft_provider = self._provider_of(self.draft)
        base = self.baseEdit.text().strip()
        if not relationship:
            self._show_feedback("请填写关系背景，或选择一个已有选项。", error=True)
            self._select_tab(1)
            return
        conn_mode = self._conn_mode if self._pending_connection() else None
        use_jev_on = self.jevEnableSwitch.isChecked()
        if conn_mode == "api":
            if draft_provider in providers.CUSTOM and not base:
                self._show_feedback("自定义来源要填 Base URL。", error=True)
                self._select_tab(2)
                return
            if not self.draft.keyEdit.text().strip() and not self._stored_key(self.draft):
                self._show_feedback("请先填写起草模型密钥，或切到「CLI Agent」。", error=True)
                self._select_tab(2)
                return
            if not self.draft.modelBox.currentText().strip():
                self._show_feedback(f"{self.draft.table[draft_provider].name} 请先获取并选择模型。", error=True)
                self._select_tab(2)
                return
        if use_jev_on and not self.jev.keyEdit.text().strip() and not self._stored_key(self.jev):
            self._show_feedback("请填写判断密钥，或关闭「Jev 情绪分析」。", error=True)
            self._select_tab(2)
            self.jev.keyEdit.setFocus()
            return
        cdir = self.dirEdit.text().strip()
        if cdir == settings.default_collected_dir():
            cdir = ""
        try:
            settings.save(
                relationship,
                self.contextBox.value(),
                jev_provider_text=jev_provider if use_jev_on else None,
                jev_key_text=self.jev.keyEdit.text().strip() if use_jev_on else None,
                jev_model_text=self.jev.modelBox.currentText().strip() if use_jev_on else None,
                draft_provider_text=draft_provider if conn_mode == "api" else None,
                llm_key_text=self.draft.keyEdit.text().strip() if conn_mode == "api" else None,
                draft_model_text=self.draft.modelBox.currentText().strip() if conn_mode == "api" else None,
                draft_base_url_text=base if conn_mode == "api" else None,
                reply_target_on=self.targetSwitch.isChecked(),
                style_text=self.styleEdit.text().strip(),
                check_update_on=self.updateSwitch.isChecked(),
                update_repo_text=repo,
                collected_dir_text=cdir,
                glow_border_on=self.glowSwitch.isChecked(),
                group_noise_filter_on=self.noiseSwitch.isChecked(),
                protect_pending_reply_on=self.protectSwitch.isChecked(),
                persona_learning_on=self.personaSwitch.isChecked(),
                default_companion_on_val=self.defaultCompanionSwitch.isChecked(),
                default_sync_on_val=self.defaultSyncSwitch.isChecked(),
                connection_mode_text=conn_mode,
                cli_agent_text=self._cli_selected if conn_mode == "cli" else None,
                cli_model_text=self.cliModelEdit.text().strip() if conn_mode == "cli" else None,
                use_jev_on=use_jev_on,
            )
        except Exception:
            self._show_feedback("保存失败，请检查配置文件是否可写。", error=True)
            return
        self.load()
        self.owner._refresh_rail_buttons()
        self.owner._refresh_glow_visibility()
        self._show_feedback("设置已保存。")
