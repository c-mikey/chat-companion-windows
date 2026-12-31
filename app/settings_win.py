# -*- coding: utf-8 -*-
"""Apple HIG 风格设置窗口（原生 Windows 标题栏 + Apple 视觉规范）。

设计规范：
- 窗口框架尊重 Windows 原生系统标题栏与最小化/关闭按钮，并通过 DWM 属性随深浅色同步标题栏外观；
- 内部严格采用 Apple 系统语义色（浅色 #F5F5F7 / #ECEEF1 / #FFFFFF / #007AFF；深色 #1C1C1E / #242528 / #2C2C2E / #0A84FF）；
- 经典全高侧边导航栏 + 彩色圆角方底矢量图标 + 胶囊拨动开关（#34C759）+ 凹槽分段控制器 + 圆角分组卡片与发丝线；
- 浅色 / 深色可视化缩略图外观卡片，支持一键切换；
- CLI Agent 状态在后台线程异步检测，打开设置页零阻塞；关闭窗口仅隐藏，绝不退出后台运行。
"""
from __future__ import annotations

import os
import threading
from html import escape
from types import SimpleNamespace

from PySide6.QtCore import QObject, QPointF, QRectF, QSize, QSortFilterProxyModel, QStringListModel, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush, QColor, QDesktopServices, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QTextLayout,
)
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QListView, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
    QStackedWidget, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)
from qfluentwidgets import FluentIcon

from app import collector, persona, settings, window_track
from app.i18n import T
from app.version import VERSION
from core import cli_agents, jev_client, llm, providers

_LOG_LINES = 300
_RELATIONSHIPS = list(settings.RELATIONSHIP_PRESETS) + [("自定义", None)]

_APPLE = {
    "light": {
        "canvas": "#f5f5f7",
        "sidebar": "#eceef1",
        "card": "#ffffff",
        "card_dim": "#f2f3f6",
        "outer_well": "#ebedf1",
        "card_border": "rgba(0, 0, 0, 18)",
        "win_border": "rgba(0, 0, 0, 28)",
        "hairline": "rgba(0, 0, 0, 15)",
        "text": "#1d1d1f",
        "text_sec": "#86868b",
        "accent": "#007aff",
        "accent_hover": "#0066d6",
        "accent_soft": "rgba(0, 122, 255, 24)",
        "green": "#34c759",
        "green_soft": "rgba(52, 199, 89, 36)",
        "green_text": "#1d8a3a",
        "idle_pill_bg": "rgba(120, 120, 128, 28)",
        "orange": "#ff9500",
        "red": "#ff3b30",
        "input_bg": "#ffffff",
        "input_border": "rgba(0, 0, 0, 32)",
        "btn_bg": "#ffffff",
        "btn_hover": "#f0f0f2",
        "seg_track": "#e3e3e8",
        "seg_active": "#ffffff",
        "toggle_off": "#d1d1d6",
        "nav_hover": "rgba(0, 0, 0, 12)",
    },
    "dark": {
        "canvas": "#1c1c1e",
        "sidebar": "#242528",
        "card": "#2c2c2e",
        "card_dim": "#242427",
        "outer_well": "#222327",
        "card_border": "rgba(255, 255, 255, 20)",
        "win_border": "rgba(255, 255, 255, 28)",
        "hairline": "rgba(255, 255, 255, 18)",
        "text": "#f5f5f7",
        "text_sec": "#98989d",
        "accent": "#0a84ff",
        "accent_hover": "#3399ff",
        "accent_soft": "rgba(10, 132, 255, 42)",
        "green": "#30d158",
        "green_soft": "rgba(48, 209, 88, 48)",
        "green_text": "#4cd964",
        "idle_pill_bg": "rgba(255, 255, 255, 22)",
        "orange": "#ff9f0a",
        "red": "#ff453a",
        "input_bg": "#3a3a3c",
        "input_border": "rgba(255, 255, 255, 28)",
        "btn_bg": "#3a3a3c",
        "btn_hover": "#48484a",
        "seg_track": "#2c2c2e",
        "seg_active": "#48484a",
        "toggle_off": "#48484a",
        "nav_hover": "rgba(255, 255, 255, 14)",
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
    """原生 macOS / iOS 胶囊拨动开关（38×22px，#34C759 苹果绿，带柔和白圆滑块）。"""

    checkedChanged = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme = "light"
        self.setFixedSize(38, 22)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.toggled.connect(self.checkedChanged.emit)

    def set_theme(self, mode: str):
        self._theme = mode
        self.update()

    def setOnText(self, _text: str):
        pass

    def setOffText(self, _text: str):
        pass

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        pal = _APPLE[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.42)
        track_color = QColor(pal["green"] if self.isChecked() else pal["toggle_off"])
        p.setPen(Qt.NoPen)
        p.setBrush(track_color)
        p.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 11.0, 11.0)

        # 白色圆形滑块 + 极轻投影
        kx = self.width() - 20.0 if self.isChecked() else 2.0
        p.setBrush(QColor(0, 0, 0, 26))
        p.drawEllipse(QRectF(kx, 2.6, 18.0, 18.0))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(kx, 2.0, 18.0, 18.0))


class _NavItem(QPushButton):
    """左侧导航项：22×22 彩色圆角图标 + 清晰文字，选中态为 Apple 系统蓝胶囊。"""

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
        self.setFixedHeight(34)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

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
        r = QRectF(self.rect())

        if self.isChecked():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(pal["accent"]))
            p.drawRoundedRect(r, 7.0, 7.0)
        elif self._hovered:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 14) if self._theme == "dark" else QColor(0, 0, 0, 12))
            p.drawRoundedRect(r, 7.0, 7.0)

        # 22x22 苹果彩色圆角小底块
        icon_r = QRectF(8, (self.height() - 22.0) / 2.0, 22, 22)
        p.setPen(Qt.NoPen)
        if self.isChecked():
            p.setBrush(QColor(255, 255, 255, 48))
        else:
            p.setBrush(QColor(self._badge_bg))
        p.drawRoundedRect(icon_r, 5.5, 5.5)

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
        p.setPen(QColor("#ffffff" if self.isChecked() else pal["text"]))
        f = QFont(self.font())
        f.setPointSizeF(9.5)
        f.setWeight(QFont.Medium if self.isChecked() else QFont.Normal)
        p.setFont(f)
        p.drawText(QRectF(38, 0, self.width() - 46, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self._title)

        # 更新红点
        if self._has_dot:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#ffffff" if self.isChecked() else pal["red"]))
            p.drawEllipse(QPointF(self.width() - 12, self.height() / 2.0), 3.2, 3.2)


class _AppearanceCard(QPushButton):
    """三选一对称外观可视化卡片（浅色 / 深色 / 跟随聊天窗，内含聊天窗气泡与迷你挂耳示意）。"""

    def __init__(self, preview_mode: str, title: str, subtitle: str, parent=None):
        super().__init__(parent)
        self._preview_mode = preview_mode  # "light" | "dark" | "auto"
        self._title = title
        self._subtitle = subtitle
        self._theme = "light"
        self._hovered = False
        self.setCheckable(True)
        self.setMinimumSize(148, 134)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(134)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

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

    def _draw_mini_scene(self, p: QPainter, thumb: QRectF, dark: bool):
        bg_grad = QLinearGradient(thumb.topLeft(), thumb.bottomRight())
        if dark:
            bg_grad.setColorAt(0.0, QColor("#1e293b"))
            bg_grad.setColorAt(1.0, QColor("#0f172a"))
        else:
            bg_grad.setColorAt(0.0, QColor("#dbeafe"))
            bg_grad.setColorAt(1.0, QColor("#ede9fe"))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(bg_grad))
        p.drawRoundedRect(thumb, 8.0, 8.0)

        # 微型聊天窗口
        mini = QRectF(thumb.left() + thumb.width() * 0.14, thumb.top() + 12.0,
                      thumb.width() * 0.68, thumb.height() - 22.0)
        p.setBrush(QColor("#2c2c2e" if dark else "#ffffff"))
        p.setPen(QPen(QColor(139, 92, 246, 150) if dark else QColor(99, 102, 241, 130), 1.0))
        p.drawRoundedRect(mini, 5.0, 5.0)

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

        # 右侧迷你蓝紫挂耳
        ear = QRectF(mini.right() - 0.5, mini.top() + 13.0, 7.5, 22.0)
        p.setBrush(QColor("#1e222b" if dark else "#ffffff"))
        p.setPen(QPen(QColor("#6366f1"), 1.0))
        p.drawRoundedRect(ear, 3.5, 3.5)

    def paintEvent(self, event):
        pal = _APPLE[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        outer = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)

        # 外卡选中/悬停轻底
        if self.isChecked():
            bg = QColor(10, 132, 255, 38) if self._theme == "dark" else QColor(0, 122, 255, 20)
            p.setBrush(bg)
            p.setPen(QPen(QColor(pal["accent"]), 1.6))
            p.drawRoundedRect(outer, 10.0, 10.0)
        elif self._hovered:
            bg = QColor(255, 255, 255, 12) if self._theme == "dark" else QColor(0, 0, 0, 9)
            p.setBrush(bg)
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(outer, 10.0, 10.0)

        thumb = QRectF(9.0, 9.0, self.width() - 18.0, 74.0)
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

        # 标题 + 说明
        p.setPen(QColor(pal["accent"] if self.isChecked() else pal["text"]))
        f = QFont(self.font())
        f.setPointSizeF(9.5)
        f.setWeight(QFont.DemiBold if self.isChecked() else QFont.Medium)
        p.setFont(f)
        p.drawText(QRectF(4, 89, self.width() - 8, 20), Qt.AlignCenter, self._title)

        p.setPen(QColor(pal["text_sec"]))
        fs = QFont(self.font())
        fs.setPointSizeF(8.0)
        fs.setWeight(QFont.Normal)
        p.setFont(fs)
        p.drawText(QRectF(4, 108, self.width() - 8, 18), Qt.AlignCenter, self._subtitle)


class _RadioDot(QWidget):
    """苹果风单选圆点（选中时实心 Apple 蓝 + 中心白点，未选中时柔和灰空心环）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._checked = False
        self._theme = "light"
        self.setFixedSize(18, 18)

    def set_checked(self, on: bool):
        if self._checked != on:
            self._checked = on
            self.update()

    def set_theme(self, mode: str):
        self._theme = mode
        self.update()

    def paintEvent(self, event):
        pal = _APPLE[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if self._checked:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(pal["accent"]))
            p.drawEllipse(QPointF(cx, cy), 8.2, 8.2)
            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QPointF(cx, cy), 3.0, 3.0)
        else:
            p.setPen(QPen(QColor(pal["text_sec"]), 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), 7.5, 7.5)


class _ClickableHeader(QWidget):
    """可整行点击的手风琴表头。"""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class _AgentTagCard(QPushButton):
    """macOS 风格大厂 CLI Agent 标签卡：清晰两行排版 + 真实彩色状态微点 + Apple 蓝选中环。"""

    def __init__(self, name: str, vendor: str, parent=None):
        super().__init__(parent)
        self._name = name
        self._vendor = vendor
        self._status = "未安装"
        self._state = "missing"  # "ready" | "installed" | "missing"
        self._theme = "light"
        self._hovered = False
        self.setCheckable(True)
        self.setFixedHeight(50)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

    def set_status(self, status_text: str, state: str):
        self._status = status_text
        self._state = state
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
        pal = _APPLE[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)

        if self.isChecked():
            bg = QColor(10, 132, 255, 36) if self._theme == "dark" else QColor(0, 122, 255, 18)
            pen = QPen(QColor(pal["accent"]), 1.6)
        elif self._hovered:
            bg = QColor(58, 58, 60) if self._theme == "dark" else QColor(242, 242, 247)
            pen = QPen(QColor(pal["accent"]), 1.0)
        else:
            bg = QColor("#252528") if self._theme == "dark" else QColor("#f9f9fb")
            pen = QPen(QColor(255, 255, 255, 22) if self._theme == "dark" else QColor(0, 0, 0, 20), 1.0)
        p.setBrush(bg)
        p.setPen(pen)
        p.drawRoundedRect(r, 9.0, 9.0)

        # 第一行：Agent 名称（左）+ 厂商（右）
        f_title = QFont(self.font())
        f_title.setPointSizeF(9.2)
        f_title.setWeight(QFont.DemiBold if self.isChecked() else QFont.Medium)
        p.setFont(f_title)
        p.setPen(QColor(pal["text"]))
        p.drawText(QRectF(10, 7, self.width() - 20, 17), Qt.AlignLeft | Qt.AlignVCenter, self._name)

        f_sub = QFont(self.font())
        f_sub.setPointSizeF(7.8)
        f_sub.setWeight(QFont.Normal)
        p.setFont(f_sub)
        p.setPen(QColor(pal["text_sec"]))
        p.drawText(QRectF(10, 7, self.width() - 20, 17), Qt.AlignRight | Qt.AlignVCenter, self._vendor)

        # 第二行：彩色状态微点 + 状态文案
        dot_color = pal["green"] if self._state == "ready" else (
            pal["accent"] if self._state == "installed" else "#aeaeb2"
        )
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(dot_color))
        p.drawEllipse(QPointF(13.5, 35.0), 3.0, 3.0)

        p.setPen(QColor(pal["text"] if self._state == "ready" else pal["text_sec"]))
        p.drawText(QRectF(21, 26, self.width() - 28, 18), Qt.AlignLeft | Qt.AlignVCenter, self._status)


class _GroupCard(QFrame):
    """Apple 系统设置分组白卡片（圆角 10px，内部每行之间带 14px 左缩进发丝线）。"""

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
        padding: tuple[int, int, int, int] = (14, 8, 14, 8),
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


class _NameCorrection(QDialog):
    """编辑打开时的会话，即使用户随后切换了聊天窗口。"""

    def __init__(self, window, name: str):
        super().__init__(window)
        self.window_owner = window
        self.original = name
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
        self.nameEdit = QLineEdit(name, self)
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
        self.confirm.setEnabled(bool(name) and name != self.original)
        self.confirm.setText("保存更正")
        self.confirm.setDefault(True)
        self._note("Jev 会记住这个名字。微信备注和已有聊天记录保持不变。", "text_sec")

    def accept(self):
        if not self.confirm.isEnabled():
            return
        try:
            target = self.window_owner.owner.correct_chat_name(
                self.original, self.nameEdit.text().strip(), merge=self.merging)
        except settings.ChatNameConflict:
            self.merging = True
            self.confirm.setDefault(False)
            self.confirm.setText("确认合并")
            self._note("已有同名会话。合并后优先保留该名称下的同步、伴聊和关系设置，未设置的沿用原会话。", "text")
            return
        except ValueError as exc:
            self._note(str(exc), "red")
            return
        except OSError:
            self._note("无法保存更正，请检查设置文件是否可写。", "red")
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
        initial = next((c for c in name if c.isalnum()), name[0])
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
    """原生 Windows 标题栏 + Apple HIG 内部视觉规范设置窗（840×588，全高侧栏 + 一屏展示）。"""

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
        self.setWindowTitle("Jev 伴聊 · 设置")
        self.setWindowFlags(
            Qt.Window
            | Qt.WindowTitleHint
            | Qt.WindowSystemMenuHint
            | Qt.WindowMinimizeButtonHint
            | Qt.WindowCloseButtonHint
        )
        self.setMinimumSize(780, 614)
        self.resize(830, 636)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.shell = QFrame(self)
        self.shell.setObjectName("appleShell")
        outer.addWidget(self.shell)

        main_row = QHBoxLayout(self.shell)
        main_row.setContentsMargins(0, 0, 0, 0)
        main_row.setSpacing(0)

        # ---- 左侧全高侧边导航栏（196px）----
        self.sidebar = QFrame(self.shell)
        self.sidebar.setObjectName("appleSidebar")
        self.sidebar.setFixedWidth(196)
        sb = QVBoxLayout(self.sidebar)
        sb.setContentsMargins(12, 16, 12, 14)
        sb.setSpacing(4)

        app_name = QLabel("Jev 伴聊", self.sidebar)
        app_name.setObjectName("sidebarBrand")
        sb.addWidget(app_name)
        self.verLabel = QLabel(f"版本 {VERSION}", self.sidebar)
        self.verLabel.setObjectName("rowSub")
        sb.addWidget(self.verLabel)
        sb.addSpacing(12)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        nav_defs = (
            ("sync", "同步与记录", "#007aff"),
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
        bg_hint = QLabel("关闭窗口将保持后台静默运行", self.sidebar)
        bg_hint.setObjectName("rowSub")
        bg_hint.setWordWrap(True)
        sb.addWidget(bg_hint)
        main_row.addWidget(self.sidebar)

        # ---- 右侧内容主画布 ----
        self.contentFrame = QFrame(self.shell)
        self.contentFrame.setObjectName("appleCanvas")
        self.contentFrame.setFocusPolicy(Qt.ClickFocus)
        rl = QVBoxLayout(self.contentFrame)
        rl.setContentsMargins(24, 16, 24, 14)
        rl.setSpacing(10)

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
        self.feedback = QLabel("", self.contentFrame)
        self.feedback.setObjectName("feedbackLbl")
        foot.addWidget(self.feedback, 1)

        done_btn = QPushButton("完成", self.contentFrame)
        done_btn.setObjectName("appleSecondaryBtn")
        done_btn.setFixedHeight(28)
        done_btn.setCursor(Qt.PointingHandCursor)
        done_btn.clicked.connect(self.hide)
        foot.addWidget(done_btn)

        self.saveButton = QPushButton("保存设置", self.contentFrame)
        self.saveButton.setObjectName("applePrimaryBtn")
        self.saveButton.setFixedHeight(28)
        self.saveButton.setCursor(Qt.PointingHandCursor)
        self.saveButton.clicked.connect(self._save)
        foot.addWidget(self.saveButton)
        rl.addWidget(self.footer)

        main_row.addWidget(self.contentFrame, 1)
        self._select_tab(0)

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

    def hideEvent(self, event):
        if not event.spontaneous() and self.internalWinId():
            window_track.set_taskbar_identity(int(self.internalWinId()), clear=True)
        super().hideEvent(event)

    def closeEvent(self, event):
        event.ignore()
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

        # 组 1：聊天记录落盘目录
        dir_group = _GroupCard(page)
        dir_row = QWidget(dir_group)
        dl = QVBoxLayout(dir_row)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(6)
        dl.addWidget(self._make_lbl("聊天记录落盘目录（JSONL）", "rowTitle"))
        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self.dirEdit = QLineEdit(dir_row)
        self.dirEdit.setObjectName("appleInput")
        self.dirEdit.setFixedHeight(28)
        self.dirEdit.setPlaceholderText(settings.default_collected_dir())
        ctrl.addWidget(self.dirEdit, 1)
        for text, cb in (
            ("选择文件夹…", self._pick_collected_dir),
            ("恢复默认", lambda: self.dirEdit.setText(settings.default_collected_dir())),
            ("打开", self.owner._open_collected_dir),
        ):
            b = QPushButton(text, dir_row)
            b.setObjectName("appleSecondaryBtn")
            b.setFixedHeight(28)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(cb)
            ctrl.addWidget(b)
        dl.addLayout(ctrl)
        dir_group.add_row(dir_row)
        lay.addWidget(dir_group)

        # 下半部左右两列：左=当前会话开关组，右=实时 OCR 原文记录
        mid = QHBoxLayout()
        mid.setSpacing(12)

        left_col = QVBoxLayout()
        left_col.setSpacing(8)
        cp = (12, 8, 12, 8)
        heading = QHBoxLayout()
        heading.setSpacing(4)
        self.curChatLabel = _ChatHeading()
        self.curChatLabel.setFixedHeight(24)
        heading.addWidget(self.curChatLabel, 1)
        self.correctNameButton = QPushButton("更正", page)
        self.correctNameButton.setObjectName("correctName")
        self.correctNameButton.setAccessibleName("更正当前会话名称")
        self.correctNameButton.setToolTip("更正当前会话名称")
        self.correctNameButton.setCursor(Qt.PointingHandCursor)
        self.correctNameButton.setFixedSize(58, 24)
        self.correctNameButton.setIconSize(QSize(12, 12))
        self.correctNameButton.clicked.connect(lambda: self._correct_name(self._current_conversation()))
        heading.addWidget(self.correctNameButton)
        left_col.addLayout(heading)

        sess_group = _GroupCard(page)
        self.curSyncSwitch = self._new_toggle(sess_group)
        self.curSyncSwitch.checkedChanged.connect(self._on_cur_sync_toggled)
        sess_group.add_kv_row("同步聊天记录", self.curSyncSwitch, "按会话追加写入本地 JSONL 文件", padding=cp)

        self.curReplySwitch = self._new_toggle(sess_group)
        self.curReplySwitch.checkedChanged.connect(self._on_cur_reply_toggled)
        sess_group.add_kv_row("启用伴聊建议", self.curReplySwitch, "关闭后隐藏建议，不调用模型", padding=cp)

        self.debugSwitch = self._new_toggle(sess_group)
        self.debugSwitch.checkedChanged.connect(self._debug_toggled)
        sess_group.add_kv_row("OCR 调试窗口", self.debugSwitch, "实时可视化识别框", padding=cp)
        left_col.addWidget(sess_group)

        # 新对话默认策略（默认伴聊与同步均关闭，按需开启）
        left_col.addWidget(self._make_lbl("新对话默认策略", "sectionLabel"))
        def_group = _GroupCard(page)
        self.defaultCompanionSwitch = self._new_toggle(def_group)
        self.defaultCompanionSwitch.checkedChanged.connect(self._default_companion_toggled)
        def_group.add_kv_row("新对话默认开启伴聊", self.defaultCompanionSwitch,
                             "关闭时，可在挂耳单独开启伴聊", padding=cp)

        self.defaultSyncSwitch = self._new_toggle(def_group)
        self.defaultSyncSwitch.checkedChanged.connect(self._default_sync_toggled)
        def_group.add_kv_row("新对话默认开启同步", self.defaultSyncSwitch,
                             "关闭时，可在挂耳单独开启同步", padding=cp)
        left_col.addWidget(def_group)

        left_col.addWidget(self._make_lbl("会话名单", "sectionLabel"))
        lists = _GroupCard(page)
        self.syncListButton = _ChatListButton()
        self.replyListButton = _ChatListButton()
        for button in (self.syncListButton, self.replyListButton):
            button.clicked.connect(lambda checked=False, b=button: self._open_chat_list(b))
            lists.add_row(button, padding=(0, 0, 0, 0))
        left_col.addWidget(lists)
        left_col.addStretch(1)
        mid.addLayout(left_col, 1)

        right_col = QVBoxLayout()
        right_col.setSpacing(8)
        feed_heading = self._make_lbl("实时识别记录（OCR 原文）", "sectionLabel")
        feed_heading.setFixedHeight(self.curChatLabel.height())
        right_col.addWidget(feed_heading)
        ocr_group = _GroupCard(page)
        self.feed = QPlainTextEdit(ocr_group)
        self.feed.setObjectName("appleTextArea")
        self.feed.setReadOnly(True)
        self.feed.setMaximumBlockCount(_LOG_LINES)
        self.feed.setPlaceholderText("OCR 识别到的当前会话聊天内容会显示在这里")
        ocr_group.add_row(self.feed, padding=(8, 8, 8, 8))
        right_col.addWidget(ocr_group, 1)
        mid.addLayout(right_col, 1)

        lay.addLayout(mid, 1)
        self.syncPages = QStackedWidget()
        self.syncPages.addWidget(page)
        self.syncPages.addWidget(self._build_chat_list())
        self.stack.addWidget(self.syncPages)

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
        if self._active_list and event.key() == Qt.Key_Escape:
            self._close_chat_list()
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

        cp = (14, 6, 14, 6)
        g1 = _GroupCard(page)
        # 关系背景
        rel_wrap = QWidget(g1)
        rl = QHBoxLayout(rel_wrap)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(8)
        self.relationshipBox = QComboBox(rel_wrap)
        self.relationshipBox.setObjectName("appleCombo")
        self.relationshipBox.setFixedSize(112, 26)
        self.relationshipBox.addItems([T(name) for name, _ in _RELATIONSHIPS])
        self.relEdit = QLineEdit(rel_wrap)
        self.relEdit.setObjectName("appleInput")
        self.relEdit.setFixedSize(140, 26)
        self.relEdit.setPlaceholderText("如：群友 / 客户")
        self.relationshipBox.currentIndexChanged.connect(
            lambda idx: self.relEdit.setVisible(_RELATIONSHIPS[idx][1] is None)
        )
        rl.addWidget(self.relationshipBox)
        rl.addWidget(self.relEdit)
        g1.add_kv_row("默认对话关系", rel_wrap, "未单独设定时的默认关系；可在挂耳按对话 1 秒切换并记住", padding=cp)

        # 说话风格（样本不足提示直接显示为副标题，不额外占用一行高度）
        style_row = QWidget(g1)
        srl = QHBoxLayout(style_row)
        srl.setContentsMargins(0, 0, 0, 0)
        srl.setSpacing(12)
        s_left = QVBoxLayout()
        s_left.setContentsMargins(0, 0, 0, 0)
        s_left.setSpacing(1)
        s_left.addWidget(self._make_lbl("个人说话风格", "rowTitle"))
        self.styleSubLabel = self._make_lbl("叠加在实时学习的口吻画像之上", "rowSub")
        self.styleSubLabel.setWordWrap(True)
        s_left.addWidget(self.styleSubLabel)
        self.sampleNudge = self._make_lbl("样本不足 2 条，建议补一句说话风格更像本人", "warnHint")
        self.sampleNudge.hide()
        s_left.addWidget(self.sampleNudge)
        srl.addLayout(s_left, 1)
        self.styleEdit = QLineEdit(style_row)
        self.styleEdit.setObjectName("appleInput")
        self.styleEdit.setFixedSize(260, 26)
        self.styleEdit.setPlaceholderText("例如：话少、不用句号、直说重点")
        srl.addWidget(self.styleEdit, 0, Qt.AlignVCenter)
        g1.add_row(style_row, padding=cp)

        # 参考上下文条数
        self.contextBox = QSpinBox(g1)
        self.contextBox.setObjectName("appleSpin")
        self.contextBox.setRange(3, 30)
        self.contextBox.setFixedSize(76, 26)
        g1.add_kv_row("参考上下文条数", self.contextBox, "3–30 条，群聊建议 15 条", padding=cp)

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
        clear_btn = QPushButton("清空学习", p_row)
        clear_btn.setObjectName("appleSecondaryBtn")
        clear_btn.setFixedHeight(24)
        clear_btn.setCursor(Qt.PointingHandCursor)
        clear_btn.clicked.connect(self._clear_persona)
        self.personaSwitch = self._new_toggle(p_row)
        self.personaSwitch.checkedChanged.connect(self._persona_toggled)
        prl.addWidget(clear_btn, 0, Qt.AlignVCenter)
        prl.addWidget(self.personaSwitch, 0, Qt.AlignVCenter)
        g1.add_row(p_row, padding=cp)
        lay.addWidget(g1)

        # 组 2：群聊防噪策略
        lay.addWidget(self._make_lbl("群聊策略", "sectionLabel"))
        g2 = _GroupCard(page)
        self.noiseSwitch = self._new_toggle(g2)
        self.noiseSwitch.checkedChanged.connect(self._noise_toggled)
        g2.add_kv_row("群聊噪点过滤", self.noiseSwitch, "纯表情/单字/笑声不冲掉合理建议（仍照常落盘同步）", padding=cp)

        self.protectSwitch = self._new_toggle(g2)
        self.protectSwitch.checkedChanged.connect(self._protect_toggled)
        g2.add_kv_row("待发建议保护", self.protectSwitch, "已有建议展示时，新消息仅显示刷新按钮不强行覆盖", padding=cp)

        t_wrap = QWidget(g2)
        tl = QHBoxLayout(t_wrap)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(10)
        self.atCheck = QCheckBox("填入带 @", t_wrap)
        self.atCheck.setObjectName("appleCheck")
        self.atCheck.setChecked(True)
        self.targetSwitch = self._new_toggle(t_wrap)
        self.targetSwitch.checkedChanged.connect(self._target_toggled)
        tl.addWidget(self.atCheck)
        tl.addWidget(self.targetSwitch)
        g2.add_kv_row("群聊指定回复对象", t_wrap, "右键侧耳可切换针对特定群友回复", padding=cp)

        self.momentsVisionSwitch = self._new_toggle(g2)
        self.momentsVisionSwitch.checkedChanged.connect(self._moments_vision_toggled)
        g2.add_kv_row("朋友圈评论看图", self.momentsVisionSwitch,
                      "点开微信朋友圈评论框自动给建议；开启支持看图+读文，关闭仅用离线 OCR 文字", padding=cp)
        lay.addWidget(g2)
        lay.addStretch(1)
        self.stack.addWidget(page)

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
        self._cli_cards: dict[str, _AgentTagCard] = {}
        self._conn_mode = settings.connection_mode()

        # ===== 大组 1：起草 · 语言模型（外层大框内分 CLI 与 API Key 二选一两组） =====
        lay.addWidget(self._make_lbl("起草 · 语言模型", "sectionLabel"))
        self.engineOuterGroup = QFrame(page)
        self.engineOuterGroup.setObjectName("engineOuterGroup")
        eg = QVBoxLayout(self.engineOuterGroup)
        eg.setContentsMargins(7, 6, 7, 6)
        eg.setSpacing(5)

        # ---- 子组 1A：CLI Agent（免 API Key） ----
        self.cliAccCard = QFrame(self.engineOuterGroup)
        self.cliAccCard.setObjectName("accCardActive")
        cl_v = QVBoxLayout(self.cliAccCard)
        cl_v.setContentsMargins(0, 0, 0, 0)
        cl_v.setSpacing(0)

        cli_hdr = _ClickableHeader(self.cliAccCard)
        cli_hdr.clicked.connect(lambda: self._switch_conn_mode("cli", user_action=True))
        ch = QHBoxLayout(cli_hdr)
        ch.setContentsMargins(12, 7, 12, 7)
        ch.setSpacing(9)
        self.cliRadioDot = _RadioDot(cli_hdr)
        ch.addWidget(self.cliRadioDot)
        ch.addWidget(self._make_lbl("CLI Agent（免 API Key）", "accTitle"))
        self.cliSummaryLbl = self._make_lbl("Codex CLI · OpenAI", "rowSub")
        ch.addWidget(self.cliSummaryLbl, 1)
        self.cliBadgeLbl = self._make_lbl("● 运行中", "liveChip")
        ch.addWidget(self.cliBadgeLbl)
        cl_v.addWidget(cli_hdr)

        self.cliAccBody = QWidget(self.cliAccCard)
        cb = QVBoxLayout(self.cliAccBody)
        cb.setContentsMargins(12, 2, 12, 8)
        cb.setSpacing(6)

        sep1 = QFrame(self.cliAccBody)
        sep1.setObjectName("appleHairline")
        sep1.setFixedHeight(1)
        cb.addWidget(sep1)

        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 0)
        grid.setHorizontalSpacing(7)
        grid.setVerticalSpacing(7)
        for idx, (aid, spec) in enumerate(cli_agents.CLI_AGENTS.items()):
            btn = _AgentTagCard(spec.name, spec.vendor, self.cliAccBody)
            btn.clicked.connect(lambda _=False, a=aid: self._select_cli_agent(a))
            self._cli_cards[aid] = btn
            grid.addWidget(btn, idx // 3, idx % 3)
        cb.addLayout(grid)

        arow = QHBoxLayout()
        arow.setSpacing(6)
        auto_btn = QPushButton("自动检测并连接", self.cliAccBody)
        auto_btn.setObjectName("applePrimaryBtn")
        auto_btn.setFixedHeight(25)
        auto_btn.setCursor(Qt.PointingHandCursor)
        auto_btn.clicked.connect(self._auto_detect_and_link_cli)
        arow.addWidget(auto_btn)

        self.cliInstallBtn = QPushButton("一键安装", self.cliAccBody)
        self.cliInstallBtn.setObjectName("appleSecondaryBtn")
        self.cliInstallBtn.setFixedHeight(25)
        self.cliInstallBtn.setCursor(Qt.PointingHandCursor)
        self.cliInstallBtn.clicked.connect(self._install_selected_cli)
        arow.addWidget(self.cliInstallBtn)

        self.cliLoginBtn = QPushButton("打开终端登录", self.cliAccBody)
        self.cliLoginBtn.setObjectName("appleSecondaryBtn")
        self.cliLoginBtn.setFixedHeight(25)
        self.cliLoginBtn.setCursor(Qt.PointingHandCursor)
        self.cliLoginBtn.clicked.connect(self._login_selected_cli)
        arow.addWidget(self.cliLoginBtn)

        self.cliTestBtn = QPushButton("测试连接", self.cliAccBody)
        self.cliTestBtn.setObjectName("appleSecondaryBtn")
        self.cliTestBtn.setFixedHeight(25)
        self.cliTestBtn.setCursor(Qt.PointingHandCursor)
        self.cliTestBtn.clicked.connect(self._test_selected_cli)
        arow.addWidget(self.cliTestBtn)

        self.cliModelEdit = QLineEdit(self.cliAccBody)
        self.cliModelEdit.setObjectName("appleInput")
        self.cliModelEdit.setFixedHeight(25)
        self.cliModelEdit.setPlaceholderText("默认模型")
        self.cliModelEdit.setToolTip("输入模型名称可覆盖 CLI 的默认模型")
        arow.addWidget(self.cliModelEdit, 1)
        cb.addLayout(arow)

        self.cliStatusLabel = self._make_lbl("点击「自动检测并连接」自动发现本机已登录 Agent。", "rowSub")
        self.cliStatusLabel.setWordWrap(True)
        cb.addWidget(self.cliStatusLabel)

        cl_v.addWidget(self.cliAccBody)
        eg.addWidget(self.cliAccCard)

        # ---- 子组 1B：API Key 直连 ----
        self.apiAccCard = QFrame(self.engineOuterGroup)
        self.apiAccCard.setObjectName("accCardIdle")
        ap_v = QVBoxLayout(self.apiAccCard)
        ap_v.setContentsMargins(0, 0, 0, 0)
        ap_v.setSpacing(0)

        api_hdr = _ClickableHeader(self.apiAccCard)
        api_hdr.clicked.connect(lambda: self._switch_conn_mode("api", user_action=True))
        ah = QHBoxLayout(api_hdr)
        ah.setContentsMargins(12, 7, 12, 7)
        ah.setSpacing(9)
        self.apiRadioDot = _RadioDot(api_hdr)
        ah.addWidget(self.apiRadioDot)
        ah.addWidget(self._make_lbl("API Key 直连", "accTitle"))
        self.apiSummaryLbl = self._make_lbl("", "rowSub")
        ah.addWidget(self.apiSummaryLbl, 1)
        self.apiBadgeLbl = self._make_lbl("未启用", "idleChip")
        ah.addWidget(self.apiBadgeLbl)
        ap_v.addWidget(api_hdr)

        self.apiAccBody = QWidget(self.apiAccCard)
        ab = QVBoxLayout(self.apiAccBody)
        ab.setContentsMargins(12, 2, 12, 11)
        ab.setSpacing(8)

        sep2 = QFrame(self.apiAccBody)
        sep2.setObjectName("appleHairline")
        sep2.setFixedHeight(1)
        ab.addWidget(sep2)

        self.draft = self._model_row_group(ab, "draft", providers.DRAFT_PROVIDERS)

        ap_v.addWidget(self.apiAccBody)
        eg.addWidget(self.apiAccCard)

        # ---- 大框内共享区：深度思考模式（CLI 与 API Key 均生效，置于两卡之外、大框之内） ----
        self.sharedThinkCard = QFrame(self.engineOuterGroup)
        self.sharedThinkCard.setObjectName("sharedThinkCard")
        st_row = QHBoxLayout(self.sharedThinkCard)
        st_row.setContentsMargins(12, 6, 12, 6)
        st_row.setSpacing(10)
        stl = QVBoxLayout()
        stl.setContentsMargins(0, 0, 0, 0)
        stl.setSpacing(2)
        st_hdr = QHBoxLayout()
        st_hdr.setContentsMargins(0, 0, 0, 0)
        st_hdr.setSpacing(6)
        st_hdr.addWidget(self._make_lbl("深度思考模式", "rowTitle"))
        st_hdr.addWidget(self._make_lbl("CLI + API 通用", "accentChip"))
        st_hdr.addStretch(1)
        stl.addLayout(st_hdr)
        stl.addWidget(self._make_lbl("开启后，支持推理的模型会花更多时间思考。", "rowSub"))
        st_row.addLayout(stl, 1)
        self.thinkingSwitch = self._new_toggle(self.sharedThinkCard)
        self.thinkingSwitch.checkedChanged.connect(self._thinking_toggled)
        st_row.addWidget(self.thinkingSwitch, 0, Qt.AlignVCenter)
        eg.addWidget(self.sharedThinkCard)

        lay.addWidget(self.engineOuterGroup)

        # ===== 大组 2（并列独立）：判断 · Jev（可选） =====
        lay.addWidget(self._make_lbl("判断 · Jev（可选）", "sectionLabel"))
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
        j_title_row.addWidget(self._make_lbl("启用判断 · Jev 情感裁判与排序", "rowTitle"))
        self.jevStateChip = self._make_lbl("已关闭", "idleChip")
        j_title_row.addWidget(self.jevStateChip)
        j_title_row.addStretch(1)
        jl.addLayout(j_title_row)
        jl.addWidget(self._make_lbl("分析单聊情绪并为建议排序。需单独配置密钥，服务商可能收费。", "rowSub"))
        jh.addLayout(jl, 1)
        self.jevEnableSwitch = self._new_toggle(jev_head_w)
        self.jevEnableSwitch.checkedChanged.connect(self._on_jev_enable_toggled)
        jh.addWidget(self.jevEnableSwitch, 0, Qt.AlignVCenter)
        self.jevOuterCard.add_row(jev_head_w, padding=(14, 8, 14, 8))

        self.jevDetailWrap = QWidget(self.jevOuterCard)
        jdl = QVBoxLayout(self.jevDetailWrap)
        jdl.setContentsMargins(14, 2, 14, 9)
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
        # 小窗口或多行错误提示占用更多高度时，保留完整表单和底部保存按钮。
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        scroll.viewport().setAutoFillBackground(False)
        page.setAutoFillBackground(False)
        self.stack.addWidget(scroll)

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

        # 外观可视化三选一卡片组（浅色 / 深色 / 跟随聊天窗，三列等宽对称填满，零左侧空洞）
        g_app = _GroupCard(page)
        app_wrap = QWidget(g_app)
        aw = QVBoxLayout(app_wrap)
        aw.setContentsMargins(0, 0, 0, 0)
        aw.setSpacing(10)

        app_hdr = QHBoxLayout()
        app_hdr.setContentsMargins(0, 0, 0, 0)
        app_hdr.addWidget(self._make_lbl("主题外观", "rowTitle"))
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
        g_app.add_kv_row("窗口蓝紫微光细框", self.glowSwitch, "Win11 隐藏系统粗黄框，贴合聊天窗口绘制 1.5px 无缝渐变外框")
        lay.addWidget(g_app)

        # 更新源
        g_sys = _GroupCard(page)
        self.updateSwitch = self._new_toggle(g_sys)
        self.updateSwitch.checkedChanged.connect(self._update_toggled)
        g_sys.add_kv_row("启动时检查更新", self.updateSwitch, "有新版仅在设置图标右上角亮小红点")

        self.repoEdit = QLineEdit(g_sys)
        self.repoEdit.setObjectName("appleInput")
        self.repoEdit.setFixedSize(250, 26)
        self.repoEdit.setPlaceholderText("owner/repo（留空不检查）")
        g_sys.add_kv_row("更新仓库（GitHub）", self.repoEdit, "开源可改为你自己的仓库地址")
        lay.addWidget(g_sys)
        lay.addStretch(1)
        self.stack.addWidget(page)

    @staticmethod
    def _make_lbl(text: str, obj_name: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName(obj_name)
        return lbl

    def _model_row_group(self, box, kind, table):
        """紧凑三栏横排模型配置表单（来源 | 密钥 | 模型 + 获取），自定义来源自动显隐 Base URL。"""
        group = SimpleNamespace(
            kind=kind, table=table, ids=list(table), revision=0,
        )
        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(0, 8)
        grid.setColumnStretch(1, 10)
        grid.setColumnStretch(2, 17)

        grid.addWidget(self._make_lbl("来源", "rowSub"), 0, 0)
        key_hdr = QHBoxLayout()
        key_hdr.setContentsMargins(0, 0, 0, 0)
        key_hdr.addWidget(self._make_lbl("API 密钥", "rowSub"))
        key_hdr.addStretch(1)
        if kind == "jev":
            group.createKey = QPushButton("创建密钥 ↗")
            group.createKey.setObjectName("keyLink")
            group.createKey.setCursor(Qt.PointingHandCursor)
            group.createKey.clicked.connect(self._open_jev_keys)
            key_hdr.addWidget(group.createKey)
        else:
            group.keyState = self._make_lbl("", "rowSub")
            key_hdr.addWidget(group.keyState)
        grid.addLayout(key_hdr, 0, 1)
        grid.addWidget(self._make_lbl("模型", "rowSub"), 0, 2)

        group.providerBox = QComboBox()
        group.providerBox.setObjectName("appleCombo")
        group.providerBox.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        group.providerBox.setMinimumWidth(128)
        group.providerBox.setFixedHeight(26)
        group.providerBox.addItems([table[i].name for i in group.ids])
        grid.addWidget(group.providerBox, 1, 0)

        group.keyEdit = QLineEdit()
        group.keyEdit.setObjectName("appleInput")
        group.keyEdit.setEchoMode(QLineEdit.Password)
        group.keyEdit.setFixedHeight(26)
        group.keyEdit.returnPressed.connect(self._save)
        grid.addWidget(group.keyEdit, 1, 1)

        mrow = QHBoxLayout()
        mrow.setContentsMargins(0, 0, 0, 0)
        mrow.setSpacing(5)
        group.modelBox = QComboBox()
        group.modelBox.setObjectName("appleCombo")
        group.modelBox.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        group.modelBox.setEditable(True)
        group.modelBox.setFixedHeight(26)
        mrow.addWidget(group.modelBox, 1)
        group.fetchButton = QPushButton("获取模型")
        group.fetchButton.setObjectName("appleSecondaryBtn")
        group.fetchButton.setProperty("fetchModels", True)
        group.fetchButton.setFixedHeight(26)
        group.fetchButton.setCursor(Qt.PointingHandCursor)
        group.fetchButton.clicked.connect(lambda: self._fetch_models(group))
        mrow.addWidget(group.fetchButton)
        grid.addLayout(mrow, 1, 2)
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
        group.keyEdit.clear()
        group.revision += 1
        if group.kind == "draft":
            self.baseEdit.setText(settings.draft_base_url() if provider == saved else "")
        group.modelBox.clear()
        group.modelBox.setCurrentText(stored if provider == saved else group.table[provider].default)
        group.status.setText("")
        group.status.hide()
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
        # 刷新两张互斥卡头部的一行精炼摘要
        if hasattr(self, "apiSummaryLbl"):
            dp = self._provider_of(self.draft)
            dname = self.draft.table[dp].name
            dmodel = self.draft.modelBox.currentText().strip() or self.draft.table[dp].default
            pending = bool(self.draft.keyEdit.text().strip())
            ready = not pending and bool(self._stored_key(self.draft))
            self.apiSummaryLbl.setText(f"{dname} · {dmodel}" if dmodel else dname)
            if self._conn_mode != "api":
                caption = "未启用"
            elif ready:
                caption = "● 已配置"
            else:
                caption = "待保存" if pending else "待填密钥"
            self._set_model_badge(self.apiBadgeLbl, caption, ready and self._conn_mode == "api")
        if hasattr(self, "cliSummaryLbl"):
            spec = cli_agents.CLI_AGENTS.get(self._cli_selected)
            st = self._cli_statuses.get(self._cli_selected)
            if spec:
                self.cliSummaryLbl.setText(f"{spec.name} · {spec.vendor}")
                connected = self._conn_mode == "cli" and bool(st and st["logged_in"])
                if self._conn_mode != "cli":
                    caption = "未启用"
                elif not st:
                    caption = "检测中"
                elif connected:
                    caption = "● 已登录"
                else:
                    caption = "待登录" if st["installed"] else "未安装"
                self._set_model_badge(self.cliBadgeLbl, caption, connected)

    def _set_model_badge(self, badge, text, active):
        badge.setText(text)
        badge.setObjectName("liveChip" if active else "idleChip")
        self._repolish(badge)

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
        group.status.setText(T("获取中…"))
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
        group.fetchButton.setEnabled(True)
        if revision != group.revision:
            return
        if not models:
            group.status.setText(reason or T("获取失败，检查密钥或网络"))
            group.status.show()
            return
        current = group.modelBox.currentText().strip()
        group.modelBox.clear()
        group.modelBox.addItems(models)
        if current in models:
            group.modelBox.setCurrentIndex(models.index(current))
        else:
            group.modelBox.setCurrentText(current)
        status = f"共 {len(models)} 个模型"
        if group.keyEdit.text().strip():
            status += " · 点击「保存设置」使用新密钥"
        group.status.setText(status)
        group.status.show()

    def _set_group(self, group, provider, model):
        group.revision += 1
        group.providerBox.blockSignals(True)
        group.providerBox.setCurrentIndex(group.ids.index(provider))
        group.providerBox.blockSignals(False)
        group.keyEdit.clear()
        group.modelBox.clear()
        group.modelBox.setCurrentText(model)
        if group.modelBox.lineEdit() is not None:
            group.modelBox.lineEdit().setCursorPosition(0)
        group.status.setText("")
        group.status.hide()

    # ---------- 二选一手风琴 + Jev 独立开关 + CLI Agent 逻辑 ----------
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

        self.cliRadioDot.set_checked(is_cli)
        self.apiRadioDot.set_checked(not is_cli)
        self.cliAccBody.setVisible(is_cli)
        self.apiAccBody.setVisible(not is_cli)

        self.cliAccCard.setObjectName("accCardActive" if is_cli else "accCardIdle")
        self.apiAccCard.setObjectName("accCardActive" if not is_cli else "accCardIdle")
        self._repolish(self.cliAccCard)
        self._repolish(self.apiAccCard)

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
                    self._show_feedback("已展开 CLI Agent，选中已登录的 Agent 或安装登录后即生效。")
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
        active = on and stored and not typed and settings.use_jev()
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
            self._show_feedback("已关闭判断 · Jev。")
        elif self._stored_key(self.jev) and not self.jev.keyEdit.text().strip():
            settings.save(use_jev_on=True)
            self._show_feedback("已开启判断 · Jev，将在 1 对 1 聊天叠加紧张度分析与打分排序。")
        else:
            self._show_feedback("")
        self._apply_jev_toggle_ui(on)

    def _apply_cli_statuses(self, statuses: list[dict], auto_link: bool = False):
        self._cli_statuses = {s["id"]: s for s in statuses}
        if self._cli_selected not in self._cli_cards:
            best = next((s["id"] for s in statuses if s["logged_in"]), None) or next(
                (s["id"] for s in statuses if s["installed"]), None
            )
            self._cli_selected = best or "codex"
        for aid, btn in self._cli_cards.items():
            st = self._cli_statuses.get(aid)
            if not st:
                continue
            state = "ready" if st["logged_in"] else ("installed" if st["installed"] else "missing")
            btn.set_status(st["status_text"], state)
            btn.setChecked(aid == self._cli_selected)
        self._sync_cli_action_buttons()
        self._refresh_mode_summaries()

        if auto_link:
            best = next((s["id"] for s in statuses if s["logged_in"]), None) or next(
                (s["id"] for s in statuses if s["installed"]), None
            )
            if not best:
                self.cliStatusLabel.setText("暂未检测到已安装的 CLI Agent，请先选中一个大厂标签并点「一键安装」。")
                return
            self._cli_selected = best
            for aid, btn in self._cli_cards.items():
                btn.setChecked(aid == best)
            self._sync_cli_action_buttons()
            self._refresh_mode_summaries()
            st = self._cli_statuses[best]
            settings.save(connection_mode_text="cli", cli_agent_text=best, cli_model_text=self.cliModelEdit.text().strip())
            if st["logged_in"]:
                self.cliStatusLabel.setText(f"已自动连接 {st['name']}（{st['vendor']}），免 API Key 立即生效。")
                self._show_feedback(f"已自动连接 {st['name']}。")
            else:
                self.cliStatusLabel.setText(f"已选中 {st['name']}，建议点「打开终端登录」或「测试连接」。")

    def _refresh_cli_cards(self):
        """同步刷新（供单测或安装回调后直接更新）。"""
        self._apply_cli_statuses(cli_agents.detect_all(), auto_link=False)

    def _refresh_cli_cards_async(self, auto_link: bool = False):
        """在后台线程探测 CLI Agent 状态，绝不阻塞 UI 主线程。"""
        if self._cli_detecting:
            return
        self._cli_detecting = True
        if auto_link:
            self.cliStatusLabel.setText("正在后台扫描本机已安装的 CLI Agent…")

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
        if statuses:
            self._apply_cli_statuses(statuses, auto_link=auto_link)
        elif self._conn_mode == "cli":
            self._set_model_badge(self.cliBadgeLbl, "检测失败", False)

    def _select_cli_agent(self, agent_id: str):
        self._cli_selected = agent_id
        for aid, btn in self._cli_cards.items():
            btn.setChecked(aid == agent_id)
        self._sync_cli_action_buttons()
        self._refresh_mode_summaries()
        st = self._cli_statuses.get(agent_id)
        if st and st["logged_in"]:
            settings.save(connection_mode_text="cli", cli_agent_text=agent_id)
            self.cliStatusLabel.setText(f"已自动连接 {st['name']}（已登录可用），免 API Key 即刻生效。")
        elif st and st["installed"]:
            self.cliStatusLabel.setText(f"{st['name']} 已安装，点「打开终端登录」完成授权或直接点「测试连接」。")
        else:
            spec = cli_agents.CLI_AGENTS[agent_id]
            self.cliStatusLabel.setText(f"{spec.name} 尚未安装，点「一键安装」自动部署（{spec.install_pkg}）。")

    def _sync_cli_action_buttons(self):
        st = self._cli_statuses.get(self._cli_selected)
        if not st:
            return
        self.cliInstallBtn.setEnabled(not st["installed"])
        self.cliInstallBtn.setText("已安装" if st["installed"] else f"一键安装 {st['name']}")
        self.cliLoginBtn.setEnabled(st["installed"])
        self.cliTestBtn.setEnabled(st["installed"])

    def _auto_detect_and_link_cli(self):
        self._refresh_cli_cards_async(auto_link=True)

    def _install_selected_cli(self):
        aid = self._cli_selected
        self.cliInstallBtn.setEnabled(False)
        self.cliStatusLabel.setText(f"正在后台安装 {cli_agents.CLI_AGENTS[aid].name}…")

        def _job():
            ok, msg = cli_agents.install_agent(aid, on_progress=self._cli_sig.progress.emit)
            self._cli_sig.install_done.emit(aid, ok, msg)

        threading.Thread(target=_job, daemon=True).start()

    def _on_cli_progress(self, text: str):
        self.cliStatusLabel.setText(text)

    def _on_cli_install_done(self, agent_id: str, ok: bool, msg: str):
        self._refresh_cli_cards()
        self.cliStatusLabel.setText(msg)
        if ok and self._cli_statuses.get(agent_id, {}).get("logged_in"):
            settings.save(connection_mode_text="cli", cli_agent_text=agent_id)
            self._show_feedback(f"{cli_agents.CLI_AGENTS[agent_id].name} 已安装并连接。")

    def _login_selected_cli(self):
        _ok, msg = cli_agents.launch_login_terminal(self._cli_selected)
        self.cliStatusLabel.setText(msg)

    def _test_selected_cli(self):
        aid = self._cli_selected
        model = self.cliModelEdit.text().strip() or None
        self.cliTestBtn.setEnabled(False)
        self.cliStatusLabel.setText(f"正在向 {cli_agents.CLI_AGENTS[aid].name} 发送测试请求…")

        def _job():
            try:
                out = cli_agents.chat(
                    aid, '只输出 JSON 数组 ["连接成功"]', ["测试连接"], model=model, timeout=25
                )
                self._cli_sig.test_done.emit(aid, True, f"连接成功，返回：{out[:60]}")
            except Exception as exc:
                self._cli_sig.test_done.emit(aid, False, f"测试失败：{exc}")

        threading.Thread(target=_job, daemon=True).start()

    def _on_cli_test_done(self, agent_id: str, ok: bool, msg: str):
        self.cliTestBtn.setEnabled(True)
        self.cliStatusLabel.setText(msg)
        if ok:
            settings.save(connection_mode_text="cli", cli_agent_text=agent_id,
                          cli_model_text=self.cliModelEdit.text().strip())
            self._show_feedback(f"{cli_agents.CLI_AGENTS[agent_id].name} 测试通过并已保存。")

    # ---------- 主题样式（严格 Apple HIG 语义色） ----------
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
        for c in self._cli_cards.values():
            c.set_theme(self._theme)
        self.cliRadioDot.set_theme(self._theme)
        self.apiRadioDot.set_theme(self._theme)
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
            f"QWidget {{ font-family: 'SF Pro Text', 'PingFang SC', 'Microsoft YaHei UI', 'Segoe UI', sans-serif; }}"
            f"QWidget#appleSettingsHost {{ background: {pal['canvas']}; }}"
            f"QDialog#nameCorrection {{ background: {pal['canvas']}; }}"
            f"QPushButton#correctName {{ background: transparent; border: none; border-radius: 6px; "
            f"color: {pal['accent']}; font-size: 12px; }}"
            f"QPushButton#correctName:hover, QPushButton#correctName:focus {{ background: {pal['accent_soft']}; }}"
            f"QFrame#appleShell {{ background: {pal['canvas']}; border: none; }}"
            f"QFrame#appleSidebar {{ background: {pal['sidebar']}; border: none; border-right: 1px solid {pal['hairline']}; }}"
            f"QFrame#appleCanvas {{ background: {pal['canvas']}; border: none; }}"
            f"QLabel#sidebarBrand {{ color: {pal['text']}; font-size: 14px; font-weight: 600; background: transparent; }}"
            f"QLabel#pageTitle {{ color: {pal['text']}; font-size: 18px; font-weight: 600; background: transparent; }}"
            f"QLabel#sectionLabel {{ color: {pal['text_sec']}; font-size: 11.5px; font-weight: 600; padding-left: 4px; background: transparent; }}"
            f"QLabel#rowTitle {{ color: {pal['text']}; font-size: 12.5px; font-weight: 500; background: transparent; }}"
            f"QLabel#accTitle {{ color: {pal['text']}; font-size: 13px; font-weight: 600; background: transparent; }}"
            f"QLabel#rowSub {{ color: {pal['text_sec']}; font-size: 11px; background: transparent; }}"
            f"QLabel#warnHint {{ color: {pal['orange']}; font-size: 11px; background: transparent; }}"
            f"QLabel#okHint {{ color: {pal['green']}; font-size: 11px; font-weight: 500; background: transparent; }}"
            f"QLabel#feedbackLbl {{ color: {pal['green']}; font-size: 11.5px; background: transparent; }}"
            f"QLabel#liveChip {{ background: {pal['green_soft']}; color: {pal['green_text']}; "
            f"border-radius: 9px; padding: 2px 8px; font-size: 10.5px; font-weight: 600; }}"
            f"QLabel#idleChip {{ background: {pal['idle_pill_bg']}; color: {pal['text_sec']}; "
            f"border-radius: 9px; padding: 2px 8px; font-size: 10.5px; font-weight: 500; }}"
            f"QLabel#accentChip {{ background: {pal['accent_soft']}; color: {pal['accent']}; "
            f"border-radius: 8px; padding: 1px 6px; font-size: 10px; font-weight: 600; }}"
            f"QFrame#engineOuterGroup {{ background: {pal['outer_well']}; border: 1px solid {pal['card_border']}; border-radius: 12px; }}"
            f"QFrame#accCardActive {{ background: {pal['card']}; border: 1.5px solid {pal['accent']}; border-radius: 9px; }}"
            f"QFrame#accCardIdle {{ background: {pal['card_dim']}; border: 1px solid {pal['card_border']}; border-radius: 9px; }}"
            f"QFrame#sharedThinkCard {{ background: {pal['card']}; border: 1px solid {pal['card_border']}; border-radius: 9px; }}"
            f"QFrame#appleGroup {{ background: {pal['card']}; border: 1px solid {pal['card_border']}; border-radius: 10px; }}"
            f"QFrame#appleHairline {{ background: {pal['hairline']}; border: none; }}"
            f"QLineEdit#appleInput, QSpinBox#appleSpin, QComboBox#appleCombo {{ "
            f"background: {pal['input_bg']}; color: {pal['text']}; border: 1px solid {pal['input_border']}; "
            f"border-radius: 6px; padding: 2px 8px; font-size: 12px; }}"
            f"QSpinBox#appleSpin::up-button, QSpinBox#appleSpin::down-button {{ "
            f"width: 16px; border: none; background: transparent; }}"
            f"QComboBox#appleCombo::drop-down {{ border: none; width: 20px; }}"
            f"QLineEdit#appleInput:focus, QSpinBox#appleSpin:focus, QComboBox#appleCombo:focus {{ border: 1.5px solid {pal['accent']}; }}"
            f"QComboBox#appleCombo QAbstractItemView {{ background: {pal['card']}; color: {pal['text']}; "
            f"selection-background-color: {pal['accent']}; selection-color: #ffffff; border: 1px solid {pal['card_border']}; }}"
            f"QPlainTextEdit#appleTextArea {{ background: transparent; color: {pal['text']}; border: none; font-size: 11.5px; }}"
            f"QPushButton#chatListButton {{ background: transparent; border: none; border-radius: 8px; "
            f"text-align: left; padding-left: 12px; color: {pal['text']}; font-size: 12.5px; font-weight: 500; }}"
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
            f"border-radius: 6px; padding: 0 14px; font-size: 12px; font-weight: 500; }}"
            f"QPushButton#applePrimaryBtn:hover {{ background: {pal['accent_hover']}; }}"
            f"QPushButton#applePrimaryBtn:disabled {{ background: {pal['idle_pill_bg']}; color: {pal['text_sec']}; }}"
            f"QPushButton#appleSecondaryBtn {{ background: {pal['btn_bg']}; color: {pal['text']}; "
            f"border: 1px solid {pal['input_border']}; border-radius: 6px; padding: 0 11px; font-size: 12px; }}"
            f"QPushButton#appleSecondaryBtn:hover {{ background: {pal['btn_hover']}; }}"
            f"QPushButton#appleSecondaryBtn[fetchModels=true] {{ padding: 0 6px; }}"
            f"QPushButton#keyLink {{ background: transparent; color: {pal['accent']}; font-size: 12px; "
            f"border: none; border-radius: 4px; padding: 2px 4px; }}"
            f"QPushButton#keyLink:hover, QPushButton#keyLink:focus {{ background: {pal['accent_soft']}; }}"
            f"QPushButton#appleSecondaryBtn:disabled {{ color: {pal['text_sec']}; opacity: 0.5; }}"
            f"QFrame#appleSegTrack {{ background: {pal['seg_track']}; border-radius: 8px; border: none; }}"
            f"QPushButton#appleSegBtn {{ background: transparent; color: {pal['text']}; border: none; "
            f"border-radius: 6px; font-size: 12px; font-weight: 500; }}"
            f"QPushButton#appleSegBtn:checked {{ background: {pal['seg_active']}; color: {pal['text']}; font-weight: 600; }}"
            f"QPushButton#agentTagBtn {{ background: {pal['canvas']}; color: {pal['text']}; "
            f"border: 1px solid {pal['card_border']}; border-radius: 9px; padding: 6px 10px; "
            f"text-align: left; font-size: 11.5px; }}"
            f"QPushButton#agentTagBtn:hover {{ border-color: {pal['accent']}; }}"
            f"QPushButton#agentTagBtn:checked {{ background: {pal['accent_soft']}; border: 1.5px solid {pal['accent']}; font-weight: 600; }}"
        )

    # ---------- 数据加载与保存 ----------
    def _pick_collected_dir(self):
        cur = self.dirEdit.text().strip() or settings.collected_dir()
        chosen = QFileDialog.getExistingDirectory(self, "选择聊天记录落盘文件夹", cur)
        if chosen:
            norm = os.path.normpath(chosen)
            self.dirEdit.setText(norm)
            settings.save(collected_dir_text=norm)
            self._show_feedback("落盘目录已更新。")

    def _open_update_url(self):
        if self._update_info:
            import webbrowser
            webbrowser.open(self._update_info[1])

    def _current_conversation(self) -> str:
        return settings.conversation_name(self.owner.current_chat())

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
        total = max(sample_count, persona.stats()["samples"])
        show_nudge = total < 2 and not settings.style().strip()
        self.sampleNudge.setVisible(show_nudge)
        self.styleSubLabel.setVisible(not show_nudge)

    def refresh_persona_summary(self):
        st = persona.stats()
        prof = f" · {st['profile']}" if st["profile"] else ""
        self.personaStatusLabel.setText(
            f"已学习 {st['samples']} 条本人原声 · {st['corrections']} 次人工纠偏{prof}"
        )

    def _clear_persona(self):
        persona.clear()
        self.refresh_persona_summary()
        self.refresh_sample_nudge(self.owner._sample_count)
        self._show_feedback("已清空本地口吻学习记录。")

    def set_update_info(self, latest: str, url: str):
        self._update_info = (latest, url)
        self.updateLabel.setText(f"发现新版本 v{latest}")
        self.updateCard.show()
        self._nav_items[3].set_dot(True)

    def _set_toggle_quiet(self, toggle: _AppleToggle, checked: bool):
        toggle.blockSignals(True)
        toggle.setChecked(bool(checked))
        toggle.blockSignals(False)

    def load(self):
        rel = settings.relationship()
        r_idx = next((i for i, (_, val) in enumerate(_RELATIONSHIPS) if val == rel), len(_RELATIONSHIPS) - 1)
        self.relationshipBox.setCurrentIndex(r_idx)
        self.relEdit.setText(rel if _RELATIONSHIPS[r_idx][1] is None else "")
        self.relEdit.setVisible(_RELATIONSHIPS[r_idx][1] is None)
        self.styleEdit.setText(settings.style())
        self.contextBox.setValue(settings.context())
        self._set_toggle_quiet(self.targetSwitch, settings.reply_target())
        self._set_toggle_quiet(self.noiseSwitch, settings.group_noise_filter())
        self._set_toggle_quiet(self.protectSwitch, settings.protect_pending_reply())
        self._set_toggle_quiet(self.personaSwitch, settings.persona_learning())
        self._set_toggle_quiet(self.momentsVisionSwitch, settings.moments_vision())
        self._set_group(self.jev, settings.jev_provider(), settings.jev_model())
        self._set_group(self.draft, settings.draft_provider(), settings.draft_model())
        self.baseEdit.setText(settings.draft_base_url())
        self._set_toggle_quiet(self.thinkingSwitch, settings.thinking())
        self._cli_selected = settings.cli_agent() or self._cli_selected or "codex"
        self.cliModelEdit.setText(settings.cli_model())
        self._switch_conn_mode(settings.connection_mode(), user_action=False)
        jev_on = settings.use_jev()
        self._set_toggle_quiet(self.jevEnableSwitch, jev_on)
        self._apply_jev_toggle_ui(jev_on)
        self._refresh_cli_cards_async(auto_link=False)
        self._set_toggle_quiet(self.updateSwitch, settings.check_update())
        self.repoEdit.setText(settings.update_repo())
        self.dirEdit.setText(settings.collected_dir())
        self._set_toggle_quiet(self.glowSwitch, settings.glow_border())
        self._set_toggle_quiet(self.defaultCompanionSwitch, settings.default_companion_on())
        self._set_toggle_quiet(self.defaultSyncSwitch, settings.default_sync_on())
        self.set_debug_switch(settings.debug_view())
        self._sync_model_fields()
        self.refresh_sync_summary()
        self.refresh_persona_summary()
        self.refresh_sample_nudge(self.owner._sample_count)
        self.feedback.setText("")

    def _thinking_toggled(self, on: bool):
        settings.save(thinking_on=on)
        self._show_feedback("深度思考模式已开启（慢但更细）。" if on else "已切回快速模式（响应更快）。")

    def _persona_toggled(self, on: bool):
        settings.save(persona_learning_on=on)
        self._show_feedback("已开启实时口吻学习。" if on else "已暂停实时口吻学习。")

    def _noise_toggled(self, on: bool):
        settings.save(group_noise_filter_on=on)
        self._show_feedback("已开启群聊噪点过滤。" if on else "已关闭群聊噪点过滤。")

    def _protect_toggled(self, on: bool):
        settings.save(protect_pending_reply_on=on)
        self._show_feedback("已开启待发建议保护。" if on else "已关闭待发建议保护。")

    def _target_toggled(self, on: bool):
        settings.save(reply_target_on=on)
        self._show_feedback("已开启群聊指定回复对象。" if on else "已关闭群聊指定回复对象。")

    def _moments_vision_toggled(self, on: bool):
        settings.save(moments_vision_on=on)
        self._show_feedback("朋友圈评论已开启看图 + 读文模式。" if on else "朋友圈评论已切为仅离线 OCR 文字模式（绝不传图）。")

    def _update_toggled(self, on: bool):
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

    def _glow_toggled(self, on: bool):
        settings.save(glow_border_on=on)
        self.owner._refresh_glow_visibility()

    def set_debug_switch(self, on: bool):
        self._set_toggle_quiet(self.debugSwitch, on)

    def _show_feedback(self, text: str, error: bool = False):
        pal = _APPLE[self._theme]
        color = pal["red"] if error else pal["green"]
        self.feedback.setStyleSheet(f"color: {color}; font-size: 11.5px; background: transparent;")
        self.feedback.setText(text)

    def _save(self):
        relationship = _RELATIONSHIPS[self.relationshipBox.currentIndex()][1] or self.relEdit.text().strip()
        jev_provider = self._provider_of(self.jev)
        draft_provider = self._provider_of(self.draft)
        base = self.baseEdit.text().strip()
        if not relationship:
            self._show_feedback("请填写关系背景，或选择一个已有选项。", error=True)
            self._select_tab(1)
            return
        conn_mode = self._conn_mode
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
            self._show_feedback("请填写所选来源的判断密钥，或关闭「判断 · Jev」。", error=True)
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
                thinking_on=self.thinkingSwitch.isChecked(),
                check_update_on=self.updateSwitch.isChecked(),
                update_repo_text=self.repoEdit.text().strip(),
                collected_dir_text=cdir,
                glow_border_on=self.glowSwitch.isChecked(),
                group_noise_filter_on=self.noiseSwitch.isChecked(),
                protect_pending_reply_on=self.protectSwitch.isChecked(),
                persona_learning_on=self.personaSwitch.isChecked(),
                moments_vision_on=self.momentsVisionSwitch.isChecked(),
                default_companion_on_val=self.defaultCompanionSwitch.isChecked(),
                default_sync_on_val=self.defaultSyncSwitch.isChecked(),
                connection_mode_text=conn_mode,
                cli_agent_text=self._cli_selected,
                cli_model_text=self.cliModelEdit.text().strip(),
                use_jev_on=use_jev_on,
            )
        except Exception:
            self._show_feedback("保存失败，请检查配置文件是否可写。", error=True)
            return
        self.load()
        self.owner._refresh_rail_buttons()
        self.owner._refresh_glow_visibility()
        self._show_feedback("设置已保存，立即生效。")
