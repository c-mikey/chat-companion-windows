"""挂耳与设置缩略图共用的停靠轮廓。"""
from PySide6.QtGui import QPainterPath

RAIL_WIDTH = 44
RAIL_HEIGHT = 246


def rail_outline(width=RAIL_WIDTH, height=RAIL_HEIGHT, *, left=False, collapsed=False):
    """从上到下的外侧描边，贴窗一边保持开口。"""
    inner, outer = (width - 2.0, 1.5) if left else (2.0, width - 1.5)
    run, a, b = (22.0, 0.68, 0.34) if collapsed else (38.0, 0.66, 0.30)
    path = QPainterPath()
    path.moveTo(inner, 0.5)
    path.cubicTo(inner, run * a, outer, run * b, outer, run)
    path.lineTo(outer, height - run)
    path.cubicTo(outer, height - run * b, inner, height - run * a, inner, height - 0.5)
    return path
