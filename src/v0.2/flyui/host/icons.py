"""矢量图标（宿主层）。

为什么不放 .svg 文件：项目里没有图标资源目录，为几个图标引入一整套资源管线
不划算；而且 SVG 在 Qt 里要占 QtSvg 模块（运行时里已被裁剪掉的边缘）。
用 QPainter 直接画路径反而最省——几十行代码换来任意主题色、任意缩放都清晰。

画法统一：24×24 逻辑画布、1.7 宽描边、圆头圆角，
和 vsp-copilot 那套内联 SVG 的视觉规格一致，两边看起来像一家人。

数据结构：每个图标是一组条目，每条是 ("path", (指令, 指令, …)) 或
("fill", (指令, …))。指令由 `_path()` 解释，
路径数据与画法分开，以后加图标不用碰渲染代码。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

CANVAS = 24.0
STROKE = 1.7


def _path(*cmds):
    """把一串指令画成一条 Path。

    指令：
      ("M", x, y)                起点
      ("L", x, y)                直线
      ("C", x1,y1,x2,y2,x,y)     三次贝塞尔
      ("Z",)                     闭合
      ("R", x,y,w,h,r)           圆角矩形
      ("E", x,y,d)               圆
    """
    p = QPainterPath()
    i = 0
    while i < len(cmds):
        c = cmds[i]
        kind = c[0]
        if kind == "M":
            p.moveTo(c[1], c[2])
            i += 1
        elif kind == "L":
            p.lineTo(c[1], c[2])
            i += 1
        elif kind == "C":
            p.cubicTo(c[1], c[2], c[3], c[4], c[5], c[6])
            i += 1
        elif kind == "Z":
            p.closeSubpath()
            i += 1
        elif kind == "R":
            p.addRoundedRect(QRectF(c[1], c[2], c[3], c[4]), c[5], c[5])
            i += 1
        elif kind == "E":
            p.addEllipse(QRectF(c[1], c[2], c[3], c[3]))
            i += 1
        else:                                   # pragma: no cover - 编程错误
            raise ValueError(f"unknown path cmd {kind!r}")
    return p


# ---------------------------------------------------------------- 图标定义

_ICONS = {
    # 地面网格：透视的地面网格（近大远小）
    "grid": [
        ("path", ("M", 2, 19), ("L", 12, 7)),
        ("path", ("M", 12, 7), ("L", 22, 19)),
        ("path", ("M", 5.5, 15), ("L", 18.5, 15)),
        ("path", ("M", 8.8, 11), ("L", 15.2, 11)),
        ("path", ("M", 2, 19), ("L", 22, 19)),
    ],
    # 坐标轴：三条从原点发散的轴
    "axes": [
        ("path", ("M", 4, 20), ("L", 4, 5)),
        ("path", ("M", 4, 20), ("L", 20, 20)),
        ("path", ("M", 4, 20), ("L", 15, 9)),
        ("path", ("M", 4, 5), ("L", 6.5, 8.5)),
        ("path", ("M", 4, 5), ("L", 1.5, 8.5)),
    ],
    # 剖切：一个外形被一条竖直切面切开（右侧是切掉的半边）
    "clip": [
        ("path", ("R", 3, 7, 18, 11, 3)),
        ("path", ("M", 13, 4), ("L", 13, 21)),
        ("path", ("M", 9.5, 12.5), ("L", 11.5, 12.5)),
    ],
    # 预览带：上下两块，中间一条分隔
    "band": [
        ("path", ("R", 3, 4, 18, 6, 2)),
        ("path", ("R", 3, 14, 18, 6, 2)),
    ],
    # 截图：相机
    "camera": [
        ("path", ("R", 3, 7, 18, 13, 2)),
        ("path", ("M", 9, 7), ("L", 10.5, 4.5), ("L", 13.5, 4.5), ("L", 15, 7)),
        ("path", ("E", 8.5, 11.5, 7)),
    ],
    # 适配视图：四角括号包一个立方体
    "fit": [
        ("path", ("M", 4, 9), ("L", 4, 4), ("L", 9, 4)),
        ("path", ("M", 15, 4), ("L", 20, 4), ("L", 20, 9)),
        ("path", ("M", 20, 15), ("L", 20, 20), ("L", 15, 20)),
        ("path", ("M", 9, 20), ("L", 4, 20), ("L", 4, 15)),
        ("path", ("M", 12, 7.5), ("L", 17, 10), ("L", 17, 15), ("L", 12, 17.5),
               ("L", 7, 15), ("L", 7, 10), ("Z",)),
    ],
    # 撤销：逆时针回转箭头
    "undo": [
        ("path", ("M", 4, 10), ("L", 4, 5), ("L", 9, 5)),
        ("path", ("M", 4, 9), ("C", 6, 6, 10, 5.5, 13, 6.5)),
        ("path", ("C", 18, 8, 19, 13, 16, 16.5)),
        ("path", ("C", 13, 20, 7, 19, 5, 15)),
    ],
    # 重做：顺时针回转箭头
    "redo": [
        ("path", ("M", 20, 10), ("L", 20, 5), ("L", 15, 5)),
        ("path", ("M", 20, 9), ("C", 18, 6, 14, 5.5, 11, 6.5)),
        ("path", ("C", 6, 8, 5, 13, 8, 16.5)),
        ("path", ("C", 11, 20, 17, 19, 19, 15)),
    ],
    # 部件树：三个层级方块
    "tree": [
        ("path", ("R", 3, 4, 8, 6, 1.5)),
        ("path", ("R", 13, 10, 8, 6, 1.5)),
        ("path", ("R", 13, 17, 8, 4, 1.5)),
        ("path", ("M", 7, 10), ("L", 7, 13), ("L", 13, 13)),
        ("path", ("M", 7, 10), ("L", 7, 19), ("L", 13, 19)),
    ],
    # 可见性：眼睛
    "eye": [
        ("path", ("M", 2, 12), ("C", 5, 7, 9, 5, 12, 5), ("C", 15, 5, 19, 7, 22, 12)),
        ("path", ("C", 19, 17, 15, 19, 12, 19), ("C", 9, 19, 5, 17, 2, 12), ("Z",)),
        ("path", ("E", 9.5, 9.5, 5)),
    ],
    # 主题：明暗切换（圆 + 直径 + 半边填充）
    "theme": [
        ("path", ("E", 4, 4, 16)),
        ("path", ("M", 12, 4), ("L", 12, 20)),
        ("fill", ("M", 12, 4), ("C", 17, 4, 20, 7.5, 20, 12),
                ("C", 20, 16.5, 17, 20, 12, 20), ("Z",)),
    ],
    # 参数：两条滑杆
    "params": [
        ("path", ("M", 4, 8), ("L", 20, 8)),
        ("path", ("M", 4, 16), ("L", 20, 16)),
        ("path", ("E", 8.5, 6.5, 3)),
        ("path", ("E", 15.5, 14.5, 3)),
    ],
    # 数据：表格
    "data": [
        ("path", ("R", 3, 4, 18, 16, 2)),
        ("path", ("M", 3, 9.5), ("L", 21, 9.5)),
        ("path", ("M", 3, 15), ("L", 21, 15)),
        ("path", ("M", 10, 9.5), ("L", 10, 20)),
    ],
    # 校验：盾牌里一个勾
    "check": [
        ("path", ("M", 12, 3), ("L", 20, 6), ("L", 20, 12),
               ("C", 20, 17, 16, 20, 12, 21)),
        ("path", ("C", 8, 20, 4, 17, 4, 12), ("L", 4, 6), ("Z",)),
        ("path", ("M", 8.5, 12.5), ("L", 11, 15), ("L", 15.5, 9.5)),
    ],
    # 模型：等轴测立方体（与"部件"语义对应，和 fit 的取景括号区分开）
    "model": [
        ("path", ("M", 12, 3), ("L", 21, 8), ("L", 21, 16), ("L", 12, 21),
               ("L", 3, 16), ("L", 3, 8), ("Z",)),
        ("path", ("M", 3, 8), ("L", 12, 13), ("L", 21, 8)),
        ("path", ("M", 12, 13), ("L", 12, 21)),
    ],
    # 渲染：球体 + 高光弧（"把一个外形渲出来"的直观隐喻）
    "render": [
        ("path", ("E", 4, 4, 16)),
        ("path", ("M", 7.8, 8.6), ("C", 9.6, 6.6, 13, 6.4, 15.4, 8.2)),
        ("path", ("M", 5.4, 15.6), ("C", 8.6, 18.4, 15.4, 18.4, 18.6, 15.6)),
    ],
    # 导出：容器 + 向外的箭头
    "export": [
        ("path", ("M", 4, 13), ("L", 4, 19), ("L", 20, 19), ("L", 20, 13)),
        ("path", ("M", 12, 15), ("L", 12, 4)),
        ("path", ("M", 8.4, 7.6), ("L", 12, 4), ("L", 15.6, 7.6)),
    ],
    # 报告：文档 + 一条趋势线
    "report": [
        ("path", ("R", 4, 3, 16, 18, 2)),
        ("path", ("M", 8, 16), ("L", 11, 11.5), ("L", 14, 13.5), ("L", 17, 8.5)),
    ],
    # AI：主星 + 辅星
    "ai": [
        ("path", ("M", 10, 3), ("L", 11.8, 8.2), ("L", 17, 10),
               ("L", 11.8, 11.8), ("L", 10, 17), ("L", 8.2, 11.8),
               ("L", 3, 10), ("L", 8.2, 8.2), ("Z",)),
        ("path", ("M", 18, 15), ("L", 18.8, 17.2), ("L", 21, 18),
               ("L", 18.8, 18.8), ("L", 18, 21), ("L", 17.2, 18.8),
               ("L", 15, 18), ("L", 17.2, 17.2), ("Z",)),
    ],
    # 下拉提示三角（2026-11-22）：实心，且尽量占满 24 画布——QSS 里按 10 px
    # 显示，画小了会缩成一粒灰点，起不到"这里能展开"的提示作用。
    "chevron_down": [
        ("fill", ("M", 4, 7.5), ("L", 20, 7.5), ("L", 12, 17.5), ("Z",)),
    ],
    "chevron_right": [
        ("fill", ("M", 8.5, 4), ("L", 16.5, 12), ("L", 8.5, 20), ("Z",)),
    ],
}


def _draw(painter, items, color):
    pen = QPen(QColor(color))
    pen.setWidthF(STROKE)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    for item in items:
        kind = item[0]
        cmds = item[1:]
        if kind == "path":
            painter.drawPath(_path(*cmds))
        elif kind == "fill":
            painter.setBrush(QColor(color))
            painter.drawPath(_path(*cmds))
            painter.setBrush(Qt.NoBrush)
        else:                                   # pragma: no cover - 编程错误
            raise ValueError(f"unknown icon item {kind!r}")


def render(name, color="#dbe2ea", size=24, ratio=2):
    """画一个图标，返回 QPixmap。ratio 是设备像素比（默认 2，高清屏不糊）。"""
    pm = QPixmap(int(size * ratio), int(size * ratio))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(size * ratio / CANVAS, size * ratio / CANVAS)
    _draw(p, _ICONS[name], color)
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


def icon(name, color="#dbe2ea", size=24, ratio=2):
    """返回 QIcon。"""
    return QIcon(render(name, color, size, ratio))
