"""原理图与手绘孔位、柜内布局共用的操作图标。"""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPicture
from . import theme
from .branch_tree import branch_triangle

_MAIN_GLYPH_SCALE = 0.77
_WIRE_STROKE_WIDTH = 1.65


def settings_icon(color=None, *, stroke_width=theme.TOOL_STROKE_WIDTH):
    """线束图、开孔图和布局图共用的齿轮。"""
    def build(stroke):
        drawing = QPicture()
        painter = theme.ToolbarIconPainter(drawing, stroke)
        painter.scale(20.0 / 24.0, 20.0 / 24.0)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        ink = QColor(color or theme.tool_icon_color())
        pen = QPen(ink, 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(12, 12), 7.2, 7.2)
        painter.drawEllipse(QPointF(12, 12), 3.3, 3.3)
        for index in range(8):
            angle = math.radians(index * 45.0)
            dx, dy = math.cos(angle), math.sin(angle)
            painter.drawLine(QPointF(12 + 7.0 * dx, 12 + 7.0 * dy),
                             QPointF(12 + 10.6 * dx, 12 + 10.6 * dy))
        painter.end()
        return drawing

    return theme.vector_tool_icon(build, stroke_width=stroke_width)


def mode_icon(kind, color=None, *, stroke_width=theme.TOOL_STROKE_WIDTH):
    """绘图指令小图标（统一 20×20 绘图区）：画线 / 跨接 / 查找 / 箭头 / 文字。

    kind 带 "_xref" 后缀表示交叉引用备注模式（加角标区分）。
    """
    color = color or theme.tool_icon_color()
    xref = kind.endswith("_xref")
    branch = kind.endswith("_branch")
    base_kind = kind[:-5] if xref else kind
    if branch:
        base_kind = kind[:-7]
    def build(stroke):
        drawing = QPicture()
        p = theme.ToolbarIconPainter(drawing, stroke)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(color)

        def _pen():
            pen = QPen(col)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            return pen

        kind = base_kind
        if kind == "annotate":
            p.translate(20, 0)
            p.scale(-1, 1)

        if kind == "line":
            # 正交折线 + 起点圆点
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline([QPointF(3, 18), QPointF(3, 10), QPointF(12, 10),
                            QPointF(12, 5), QPointF(19, 5)])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(3, 18), 2.2, 2.2)
        elif kind == "line_diagonal":
            p.setPen(_pen())
            p.drawLine(QPointF(3, 17), QPointF(17, 3))
        elif kind == "repeat_connect":
            # 一根主线接三处并排点位。
            p.setPen(_pen())
            p.drawLine(QPointF(2, 5), QPointF(18, 5))
            for x in (4, 10, 16):
                p.drawLine(QPointF(x, 5), QPointF(x, 13))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for x in (4, 10, 16):
                p.drawEllipse(QPointF(x, 15), 2, 2)
        elif kind == "text":
            p.setPen(_pen())
            if xref:
                # 交叉引用标注：字母 A（偏左下）+ 右上角 X（与普通备注图标可区分）
                p.drawLine(QPointF(3.5, 18.5), QPointF(8.8, 7.0))
                p.drawLine(QPointF(8.8, 7.0), QPointF(14.1, 18.5))
                p.drawLine(QPointF(5.6, 14.5), QPointF(12.0, 14.5))
                p.setPen(_pen())
                p.drawLine(QPointF(13.8, 1.6), QPointF(18.7, 6.4))
                p.drawLine(QPointF(18.7, 1.6), QPointF(13.8, 6.4))
            else:
                # 普通备注：字母 A（表示添加说明文字）
                p.drawLine(QPointF(4, 18), QPointF(11, 4))
                p.drawLine(QPointF(11, 4), QPointF(18, 18))
                p.drawLine(QPointF(7, 12), QPointF(15, 12))
        elif kind == "rect":
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(3.5, 5.5, 15.0, 11.0))
        elif kind == "ellipse":
            # 椭圆工具：空心椭圆
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(2.5, 5.5, 17.0, 11.0))
        elif kind == "arrow":
            p.setPen(_pen())
            p.drawLine(QPointF(3, 10), QPointF(17.8, 10))
            p.drawPolyline([QPointF(12, 5.5), QPointF(17.8, 10), QPointF(12, 14.5)])
        elif kind == "cross":
            # 跨接点：Ø 居中于 20×20 画布（小三角由按钮独立绘制，不再挤进图标）
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = 6.0
            cx, cy = 10.0, 10.0
            p.drawEllipse(QPointF(cx, cy), r, r)
            d = (r + 1.4) * 0.7071
            p.drawLine(QPointF(cx - d, cy + d), QPointF(cx + d, cy - d))
        elif kind == "crossblock":
            # 跨接块：正方形外框 + 中心实心跨接节点
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(3.5, 3.5, 13.0, 13.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(10.0, 10.0), 2.6, 2.6)
        elif kind == "annotate":
            # 线号标注：横向线束 + 中段 45° 短斜线（原竖直图标旋转 90°）
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(3.0, 10.0), QPointF(17.0, 10.0))
            p.drawLine(QPointF(6.5, 6.5), QPointF(13.5, 13.5))
            if branch:
                # 分支标注：主体不变，右上角加字母 Y（不挤压横线与斜线）
                p.setPen(_pen())
                p.drawLine(QPointF(13.6, 1.5), QPointF(15.7, 3.9))
                p.drawLine(QPointF(18.6, 1.5), QPointF(15.7, 3.9))
                p.drawLine(QPointF(15.7, 3.9), QPointF(15.7, 6.4))
        elif kind == "wire_trim":
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            for y in (5, 15):
                p.drawEllipse(QPointF(5, y), 2.6, 2.6)
                p.drawLine(QPointF(7, y + (10-y)*0.4), QPointF(18, 10+(10-y)*1.3))
        elif kind == "wire_break":
            # 中断点：一条横线 + 横线中间一个叉（×），横线穿过叉的中心
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(2.8, 10.0), QPointF(17.2, 10.0))
            p.drawLine(QPointF(7.0, 7.0), QPointF(13.0, 13.0))
            p.drawLine(QPointF(13.0, 7.0), QPointF(7.0, 13.0))
        elif kind == "wire_glue":
            # 粘合线束：一条横线 + 中间一个实心圆点（连接点）
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(2.5, 10.0), QPointF(17.5, 10.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(10.0, 10.0), 3.0, 3.0)
        elif kind == "terminal":
            # 端子排：左右对称的居中外框 + 两条等距竖分隔线 + 顶部中央放置点
            # （端子按钮已无子菜单，右侧不再画小三角）
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(5.0, 7.0, 12.0, 8.0))
            p.drawLine(QPointF(9.0, 7.0), QPointF(9.0, 15.0))
            p.drawLine(QPointF(13.0, 7.0), QPointF(13.0, 15.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(11.0, 5.0), 2.2, 2.2)
        elif kind == "cabinet_term":
            # 电控柜端子放置：一个方块 + 顶部中央放置点
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(4.5, 7.0, 13.0, 9.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(11.0, 4.6), 2.2, 2.2)
        elif kind == "ortho":
            # 正交模式：一条横线 + 一条竖线组成的“十”
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(4.5, 11.0), QPointF(17.5, 11.0))
            p.drawLine(QPointF(11.0, 4.5), QPointF(11.0, 17.5))
        else:
            # 放大镜 + 手柄：整体几何在 20×20 画布内居中（含描边余量）
            p.setPen(_pen())
            p.setBrush(Qt.BrushStyle.NoBrush)
            # 圆环中心 (8.2,8.2) r=5.0，手柄从 (12.2,12.2) 到 (17.0,17.0)
            # 外接框 x[3.2,17] y[3.2,17]，中心 ≈ (10.1,10.1)，居中
            p.drawEllipse(QPointF(8.2, 8.2), 5.0, 5.0)
            p.drawLine(QPointF(12.2, 12.2), QPointF(17.0, 17.0))
        p.end()
        return drawing

    if base_kind == "text" and not xref:
        return theme.vector_tool_icon(build, glyph_scale=0.61, stroke_width=stroke_width)
    if base_kind in ("line", "line_diagonal"):
        return theme.vector_tool_icon(build, glyph_scale=_MAIN_GLYPH_SCALE,
                                      stroke_width=_WIRE_STROKE_WIDTH)
    if base_kind in ("cross", "annotate", "find"):
        return theme.vector_tool_icon(build, glyph_scale=_MAIN_GLYPH_SCALE, stroke_width=stroke_width)
    if base_kind in ("terminal", "cabinet_term"):
        return theme.vector_tool_icon(build, glyph_scale=0.64, stroke_width=stroke_width)
    if base_kind == "wire_break":
        return theme.vector_tool_icon(build, glyph_scale=0.76, stroke_width=stroke_width)
    return theme.vector_tool_icon(build, stroke_width=stroke_width)


def tool_icon(kind, color=None, *, stroke_width=theme.TOOL_STROKE_WIDTH):
    """工具栏小图标（20×20）：删除 / 放大 / 缩小 / 适应窗口。"""
    if kind == "gallery":
        return theme.gallery_icon(20, stroke_width=stroke_width)
    tree_action = kind in ("tree_expand", "tree_collapse")
    def build(stroke):
        drawing = QPicture()
        p = theme.ToolbarIconPainter(drawing, stroke)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(color or theme.tool_icon_color())
        pen = QPen(col, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if kind == "delete":
            # 垃圾桶：盖 + 提手 + 桶身 + 两条竖线
            p.drawLine(QPointF(3.5, 6), QPointF(16.5, 6))
            p.drawPolyline([QPointF(8, 6), QPointF(8, 3.6), QPointF(12, 3.6), QPointF(12, 6)])
            p.drawPolyline([QPointF(5, 6), QPointF(6, 17), QPointF(14, 17), QPointF(15, 6)])
            p.drawLine(QPointF(8.4, 9), QPointF(8.4, 14.5))
            p.drawLine(QPointF(11.6, 9), QPointF(11.6, 14.5))
        elif kind in ("zoom_in", "zoom_out"):
            # 放大镜：圆 + 手柄 + 中间的 + / −
            p.drawEllipse(QPointF(8.5, 8.5), 5.2, 5.2)
            p.drawLine(QPointF(12.4, 12.4), QPointF(17.2, 17.2))
            p.drawLine(QPointF(5.9, 8.5), QPointF(11.1, 8.5))
            if kind == "zoom_in":
                p.drawLine(QPointF(8.5, 5.9), QPointF(8.5, 11.1))
        elif kind in ("undo", "redo"):
            # 撤销 / 重做：折线箭头（横杆 + 竖尾钩），与圆形旋转图标明显区分
            if kind == "undo":
                p.drawPolyline([QPointF(17, 16), QPointF(17, 9), QPointF(7.5, 9)])
                tri = QPainterPath()
                tri.moveTo(3.4, 9)
                tri.lineTo(8.4, 5.4)
                tri.lineTo(8.4, 12.6)
            else:
                p.drawPolyline([QPointF(3, 16), QPointF(3, 9), QPointF(12.5, 9)])
                tri = QPainterPath()
                tri.moveTo(16.6, 9)
                tri.lineTo(11.6, 5.4)
                tri.lineTo(11.6, 12.6)
            tri.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawPath(tri)
        elif kind in ("attachment_add", "attachment_export"):
            p.drawPolyline([QPointF(11, 17.5), QPointF(3.5, 17.5), QPointF(3.5, 2.5),
                            QPointF(9, 2.5), QPointF(13, 6.5), QPointF(13, 8)])
            p.drawPolyline([QPointF(9, 2.5), QPointF(9, 6.5), QPointF(13, 6.5)])
            if kind == "attachment_add":
                p.drawLine(QPointF(10, 13), QPointF(18, 13))
                p.drawLine(QPointF(14, 9), QPointF(14, 17))
            else:
                p.drawLine(QPointF(9, 13), QPointF(18, 13))
                p.drawPolyline([QPointF(14.5, 9.5), QPointF(18, 13), QPointF(14.5, 16.5)])
        elif kind == "sync":
            circle = QRectF(4, 4, 12, 12)
            p.drawArc(circle, 25 * 16, 152 * 16)
            p.drawArc(circle, 205 * 16, 152 * 16)
            p.drawPolyline([QPointF(2.4, 7.6), QPointF(4, 9.7), QPointF(6.3, 8.1)])
            p.drawPolyline([QPointF(13.7, 11.9), QPointF(16, 10.3), QPointF(17.6, 12.4)])
        elif kind == "copy":
            p.drawRect(QRectF(6.5, 6.5, 10, 11))
            p.drawPolyline([QPointF(12.5, 5), QPointF(12.5, 2.5),
                            QPointF(2.5, 2.5), QPointF(2.5, 13.5), QPointF(5, 13.5)])
        elif kind == "folder_add":
            p.drawPolyline([QPointF(17, 8), QPointF(17, 6), QPointF(10, 6),
                            QPointF(8, 3.5), QPointF(3, 3.5), QPointF(3, 16), QPointF(10, 16)])
            p.drawLine(QPointF(11, 13.5), QPointF(18, 13.5))
            p.drawLine(QPointF(14.5, 10), QPointF(14.5, 17))
        elif kind == "rename":
            p.drawPolyline([QPointF(4, 15.5), QPointF(5, 11.5), QPointF(13.5, 3),
                            QPointF(17, 6.5), QPointF(8.5, 15), QPointF(4, 15.5)])
            p.drawLine(QPointF(11.5, 5), QPointF(15, 8.5))
            p.drawLine(QPointF(4, 18), QPointF(16, 18))
        elif kind == "paste":
            p.drawPolyline([QPointF(6, 4.5), QPointF(3.5, 4.5), QPointF(3.5, 17.5),
                            QPointF(16.5, 17.5), QPointF(16.5, 4.5), QPointF(14, 4.5)])
            p.drawRect(QRectF(7, 2.5, 6, 4))
            p.drawLine(QPointF(7, 10), QPointF(13, 10))
            p.drawLine(QPointF(7, 13.5), QPointF(13, 13.5))
        elif kind in ("sidebar_expand", "sidebar_collapse"):
            direction = 1 if kind == "sidebar_expand" else -1
            for y in (6.5, 12.5):
                p.drawPolyline([QPointF(5, y - direction * 2), QPointF(10, y + direction * 2),
                                QPointF(15, y - direction * 2)])
        elif tree_action:
            opened = kind == "tree_expand"
            p.setPen(pen)
            p.setBrush(col if opened else Qt.BrushStyle.NoBrush)
            p.drawPolygon(branch_triangle(6.2, 12.6, 4.3, opened))
            font = QFont()
            font.setPixelSize(7)
            font.setBold(True)
            p.setFont(font)
            p.drawText(QRectF(7, 0, 13, 9), Qt.AlignmentFlag.AlignCenter, "ALL")
        elif kind == "capture":
            # 四角框选标记，中心留空表示截图区域。
            for x, y, dx, dy in ((3, 3, 1, 1), (17, 3, -1, 1),
                                 (3, 17, 1, -1), (17, 17, -1, -1)):
                p.drawLine(QPointF(x, y), QPointF(x + dx*4, y))
                p.drawLine(QPointF(x, y), QPointF(x, y + dy*4))
            p.drawRect(QRectF(6.5, 6.5, 7, 7))
        elif kind == "image":
            # 图片：外框 + 山峰 + 太阳
            p.drawRect(QRectF(3, 4.5, 14, 11))
            p.drawPolyline([QPointF(4.5, 13.8), QPointF(8.2, 9.0), QPointF(11.2, 12.2),
                            QPointF(13.2, 10.2), QPointF(15.6, 13.8)])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(13.4, 7.4), 1.4, 1.4)
        elif kind == "harness":
            # 主插头与两路分支，右侧是两个小插头。
            p.drawRoundedRect(QRectF(1.8, 6, 4.5, 8), 0.8, 0.8)
            p.drawRoundedRect(QRectF(14.5, 2.8, 3.7, 4.4), 0.7, 0.7)
            p.drawRoundedRect(QRectF(14.5, 12.8, 3.7, 4.4), 0.7, 0.7)
            for y, end_y in ((8.5, 5), (11.5, 15)):
                p.drawPolyline([QPointF(6.3, y), QPointF(9.2, y),
                                QPointF(12, end_y), QPointF(14.5, end_y)])
        elif kind == "reference_file":
            p.drawPolyline([QPointF(4, 2.5), QPointF(11, 2.5), QPointF(16, 7.5),
                            QPointF(16, 17.5), QPointF(4, 17.5), QPointF(4, 2.5)])
            p.drawPolyline([QPointF(11, 2.5), QPointF(11, 7.5), QPointF(16, 7.5)])
            p.drawLine(QPointF(7, 11), QPointF(13, 11))
            p.drawLine(QPointF(7, 14), QPointF(13, 14))
        elif kind == "cabinet_open":
            # 一块面板上的圆孔和矩形切口。
            p.drawRoundedRect(QRectF(2, 3.5, 16, 13), 1.1, 1.1)
            p.drawEllipse(QPointF(6.6, 10), 2.2, 2.2)
            p.drawRect(QRectF(11.8, 7.4, 3.3, 5.2))
        elif kind in ("lock", "unlock"):
            p.drawRoundedRect(QRectF(4.5, 9, 11, 8), 1.3, 1.3)
            p.drawArc(QRectF(7, 3, 6, 8), 0, 180 * 16)
            p.drawLine(QPointF(13, 7), QPointF(13, 9))
            if kind == "lock":
                p.drawLine(QPointF(7, 7), QPointF(7, 9))
            p.drawLine(QPointF(10, 12), QPointF(10, 14))
        elif kind == "cabinet_arrange":
            # 安装板、导轨和大小不同的器件。
            p.drawRoundedRect(QRectF(2.4, 1.9, 15.2, 16.2), 1.1, 1.1)
            p.drawRect(QRectF(5.2, 5.2, 3.4, 4.6))
            p.drawRect(QRectF(11, 4.8, 3.9, 5))
            p.drawLine(QPointF(4.6, 10.2), QPointF(15.4, 10.2))
            p.drawRoundedRect(QRectF(5.2, 13.1, 9.7, 2.6), 0.65, 0.65)
        else:
            p.drawRect(QRectF(4, 4, 12, 12))
            for x, y, dx, dy in ((4, 4, -1, -1), (16, 4, 1, -1),
                                 (4, 16, -1, 1), (16, 16, 1, 1)):
                p.drawLine(QPointF(x, y), QPointF(x + dx * 3.2, y + dy * 3.2))
        p.end()
        return drawing

    return theme.vector_tool_icon(build, stroke_width=stroke_width)


def harness_icon(kind):
    """Linework for harness-specific operations, in a 24-unit vector drawing."""
    stroke = theme.SECONDARY_TOOL_STROKE
    if kind == "settings":
        return settings_icon(stroke_width=stroke)
    if kind in ("delete", "fit"):
        return tool_icon(kind, stroke_width=stroke)
    if kind in ("split", "merge", "text"):
        return mode_icon({"split": "wire_break", "merge": "wire_glue", "text": "text"}[kind],
                         stroke_width=stroke)

    def build(stroke):
        drawing = QPicture()
        painter = theme.ToolbarIconPainter(drawing, stroke)
        painter.scale(20 / 24, 20 / 24)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = QColor(theme.icon_accent("#315c94", "#91bdff"))
        if kind in ("cable", "polyline", "ortho"):
            ink = QColor(theme.wire_tool_color())
        painter.setPen(QPen(ink, 1.8, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        if kind == "select":
            painter.setBrush(theme.icon_fill(ink))
            painter.drawPolygon([QPointF(x, y) for x, y in
                ((6, 3), (19, 13), (13.6, 14), (16.2, 19.4), (13.4, 21), (10.4, 15.3), (6, 19))])
        elif kind == "ortho":
            painter.drawPolyline([QPointF(4, 19), QPointF(4, 5), QPointF(20, 5)])
            painter.drawPolyline([QPointF(8, 5), QPointF(8, 9), QPointF(4, 9)])
        elif kind in ("cable", "polyline"):
            joints = ((4, 18), (10, 18), (10, 6), (20, 6)) if kind == "cable" else (
                (4, 18), (9, 18), (15, 6), (20, 6))
            painter.drawPolyline([QPointF(x, y) for x, y in joints])
            painter.setBrush(ink)
            for x, y in (joints[0], joints[-1]):
                painter.drawEllipse(QPointF(x, y), 1.6, 1.6)
        elif kind in ("note", "conn_note"):
            painter.setBrush(theme.icon_fill(ink))
            bubble = QPainterPath(QPointF(4, 4))
            for x, y in ((20, 4), (20, 15), (12, 15), (7, 19), (7, 15), (4, 15)):
                bubble.lineTo(x, y)
            bubble.closeSubpath()
            painter.drawPath(bubble)
            painter.drawLine(QPointF(8, 8), QPointF(16, 8))
            painter.drawLine(QPointF(8, 11), QPointF(13, 11))
            if kind == "conn_note":
                painter.setBrush(ink)
                painter.drawEllipse(QPointF(18.5, 19.5), 1.5, 1.5)
            else:
                painter.drawLine(QPointF(4, 22), QPointF(20, 22))
        painter.end()
        return drawing

    if kind in ("cable", "polyline"):
        return theme.vector_tool_icon(build, glyph_scale=_MAIN_GLYPH_SCALE,
                                      stroke_width=theme.TOOL_STROKE_WIDTH)
    if kind in ("note", "conn_note"):
        return theme.vector_tool_icon(build, glyph_scale=_MAIN_GLYPH_SCALE, stroke_width=stroke)
    return theme.vector_tool_icon(build, stroke_width=stroke)


def dimension_icon(color=None, *, stroke_width=theme.TOOL_STROKE_WIDTH):
    """Dimension line and extension marks shared by the hole and layout tools."""
    def build(stroke):
        drawing = QPicture()
        painter = theme.ToolbarIconPainter(drawing, stroke)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(color or theme.tool_icon_color()), 1.6,
                            Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for line in ((2, 4, 2, 16), (18, 4, 18, 16), (2, 10, 18, 10),
                     (2, 10, 5, 7), (2, 10, 5, 13), (18, 10, 15, 7), (18, 10, 15, 13)):
            painter.drawLine(*line)
        painter.end()
        return drawing

    return theme.vector_tool_icon(build, glyph_scale=_MAIN_GLYPH_SCALE, stroke_width=stroke_width)


def rotate_icon(color=None, *, stroke_width=theme.TOOL_STROKE_WIDTH):
    """右旋 90° 图标（20×20）：顺时针圆弧箭头。"""
    def build(stroke):
        drawing = QPicture()
        p = theme.ToolbarIconPainter(drawing, stroke)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(color or theme.tool_icon_color())
        pen = QPen(col, 1.9)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        # 缺口留在右上，箭头指向顺时针方向
        p.drawArc(QRectF(3.5, 3.5, 13, 13), 60 * 16, 270 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        tri = QPainterPath()
        tri.moveTo(13.0, 1.2)
        tri.lineTo(18.8, 4.6)
        tri.lineTo(12.4, 8.2)
        tri.closeSubpath()
        p.drawPath(tri)
        p.end()
        return drawing

    return theme.vector_tool_icon(build, stroke_width=stroke_width)


def mirror_icon(kind, color=None):
    """镜像图标（20×20）：虚线对称轴 + 两侧不对称图形，箭头指向翻转结果。"""
    def build(stroke):
        drawing = QPicture()
        p = theme.ToolbarIconPainter(drawing, stroke)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(color or theme.tool_icon_color())
        pen = QPen(col, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        mirror_h = (kind == "mirror_h")
        if mirror_h:
            p.drawLine(QPointF(10, 1.5), QPointF(10, 18.5))
            p.drawPolygon([QPointF(2.5, 4.5), QPointF(8, 8), QPointF(2.5, 11.5)])
            p.drawPolygon([QPointF(17.5, 4.5), QPointF(12, 8), QPointF(17.5, 11.5)])
        else:
            # 以画布中心 x=10 严格对称（原 x 范围 4.5~11.5 中心在 8，整体偏左）
            p.drawLine(QPointF(1.5, 10), QPointF(18.5, 10))
            p.drawPolygon([QPointF(6.5, 2.5), QPointF(10, 8), QPointF(13.5, 2.5)])
            p.drawPolygon([QPointF(6.5, 17.5), QPointF(10, 12), QPointF(13.5, 17.5)])
        p.end()
        return drawing

    return theme.vector_tool_icon(build)


def align_icon(kind, color=None, *, stroke_width=theme.TOOL_STROKE_WIDTH):
    """排列图标：参考线表示对齐，等距方块表示均分，相向箭头表示居中。"""
    def build(stroke):
        drawing = QPicture()
        p = theme.ToolbarIconPainter(drawing, stroke)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(color or theme.tool_icon_color())
        if kind in ("v", "vdist", "vcenter"):
            p.translate(20, 0)
            p.rotate(90)
        if kind in ("h", "v"):
            p.setPen(QPen(col, 1.0))
            p.drawLine(QPointF(1, 10), QPointF(19, 10))
            p.setPen(QPen(col, 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for x in (3, 10, 17):
                p.drawEllipse(QPointF(x, 10), 2.4, 2.4)
        elif kind in ("hcenter", "vcenter"):
            p.setPen(QPen(col, 1.1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(10, 2), QPointF(10, 18))
            p.setPen(QPen(col, 1.4))
            for start, tip, shoulder in ((2, 7, 4.5), (18, 13, 15.5)):
                p.drawLine(QPointF(start, 10), QPointF(tip, 10))
                p.drawPolyline([QPointF(shoulder, 7), QPointF(tip, 10), QPointF(shoulder, 13)])
        else:
            p.setPen(QPen(col))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for x in (3, 10, 17):
                p.drawRect(QRectF(x - 2, 8, 4, 4))
        p.end()
        return drawing

    return theme.vector_tool_icon(build, stroke_width=stroke_width)
