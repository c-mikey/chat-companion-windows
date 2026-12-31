"""挂耳、窗框与设置缩略图共用的停靠轮廓。"""
from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainterPath

RAIL_WIDTH = 44
RAIL_HEIGHT = 246


def rail_outline(width=RAIL_WIDTH, height=RAIL_HEIGHT, *, left=False, collapsed=False):
    """从上到下的外侧描边，贴窗一边保持开口。"""
    inner, outer = (width, 1.5) if left else (0.0, width - 1.5)
    run, a, b = (22.0, 0.68, 0.34) if collapsed else (38.0, 0.66, 0.30)
    path = QPainterPath()
    path.moveTo(inner, 0.5)
    path.cubicTo(inner, run * a, outer, run * b, outer, run)
    path.lineTo(outer, height - run)
    path.cubicTo(outer, height - run * b, inner, height - run * a, inner, height - 0.5)
    return path


def frame_outline(rect: QRectF, ear: QPainterPath, *, left=False, radius=8.0) -> QPainterPath:
    """从挂耳上端沿弧线向下，绕过窗框四角后闭合。接点没有端帽或竖线。"""
    path = QPainterPath(ear)
    size = 2 * radius
    x, y = rect.left(), rect.top()
    right, bottom = rect.right() - size, rect.bottom() - size
    if left:
        corners = ((x, bottom, 180), (right, bottom, 270), (right, y, 0), (x, y, 90))
    else:
        corners = ((right, bottom, 0), (x, bottom, -90), (x, y, 180), (right, y, 90))
    for cx, cy, start in corners:
        path.arcTo(QRectF(cx, cy, size, size), start, 90 if left else -90)
    path.closeSubpath()
    return path
