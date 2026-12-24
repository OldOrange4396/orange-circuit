"""自定义孔绘制对话框：类 CAD 的绘图 + 智能标注 + 修剪 + 变换 + DXF 导入。

工具（每个指令独立图标）：
- 选择：点选图形 / 线段（同时作为修剪基准）；可输入 X、Y 移动图形。
- 直线 / 圆 / 方块：各自的绘制图标；拖拽时有动态预览，坐标行可精确输入。
- 标注：点两个锚点（顶点 / 边中点 / 圆心）生成尺寸；双击尺寸数字改值，
  直接驱动图形改变（矩形改边、折线改顶点、圆改半径，跨图形则平移）。
- 修剪（剪刀）：先选基准线，再点击要删除的一侧，剪掉与之相交的线段；
  只生效一次，剪完自动回到选择模式。
- 操作：撤销（响应设置里的撤销快捷键）、闭合线段（合并重叠线成轮廓）、
  适应（原点落在图形中心）、旋转、水平 / 垂直镜像、导入 DXF。
- 滚轮缩放，右键拖动平移，Shift 正交；画线时自动捕捉圆心 / 切点 / 端点及端点的水平、竖直延长线。
"""
import copy
import json
import math
import os

from PySide6.QtCore import QEvent, QLineF, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QIcon, QKeySequence, QPainter,
                           QPen, QPixmap, QPolygonF, QShortcut)
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFontComboBox, QFormLayout, QFrame, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox,
                               QToolButton, QVBoxLayout, QWidget,
                               QGraphicsScene, QGraphicsView)

from .color_dialog import choose_color
from . import drawing_icons, i18n, theme
from .cabinet_store import hole_contours, normalize_hole_contours
from .cad_tools import annotation_extension_segments, circumcircle
from .gallery import record_import, type_of_name
from .gallery_ui import pick_gallery_files
from .project_filenames import project_filename, project_import_location
from .import_progress import run_import
from .text_format import TextFormatButtons, apply_text_format

GRID_MM = 10.0
SNAP_MM = 1.0
ANCHOR_TOL = 7.0

# 标注捕捉类型（保留常量以兼容旧接口；界面已改为自动识别）
DIM_SNAPS = [
    ("edge", "边缘"),
    ("center", "圆心"),
    ("hole_center", "孔位中心"),
    ("radius", "半径"),
    ("diameter", "直径"),
]

# 标注类型：线性（只标 X 或 Y）/ 对齐（两点直线距离）/ 半径 / 直径
DIM_TYPES = [
    ("linear", "线性"),
    ("aligned", "对齐"),
    ("radius", "半径"),
    ("diameter", "直径"),
]


def dimension_layout(a, b, kind="linear", axis="x", offset=(0.0, 0.0)):
    """线性/对齐标注几何（mm 坐标）：返回 la, lb, ext, text_pt。"""
    off = offset or (0.0, 0.0)
    if kind == "linear":
        if axis == "x":
            y = a[1] + off[1]
            la, lb = (a[0], y), (b[0], y)
            ext = [((a[0], a[1]), la), ((b[0], b[1]), lb)]
            text_pt = ((la[0] + lb[0]) / 2.0, y)
        else:
            x = a[0] + off[0]
            la, lb = (x, a[1]), (x, b[1])
            ext = [((a[0], a[1]), la), ((b[0], b[1]), lb)]
            text_pt = (x, (la[1] + lb[1]) / 2.0)
        return la, lb, ext, text_pt
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return a, b, [], a
    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux
    if kind == "aligned":
        t = off[0] * nx + off[1] * ny
        la = (a[0] + nx * t, a[1] + ny * t)
        lb = (b[0] + nx * t, b[1] + ny * t)
        ext = [(a, la), (b, lb)]
        text_pt = ((la[0] + lb[0]) / 2.0, (la[1] + lb[1]) / 2.0)
        return la, lb, ext, text_pt
    return None


def placing_geometry(a, b, kind, x, y):
    """移动鼠标确定标注位置：返回 (axis, offset)；kind 为 linear/aligned。"""
    if kind == "linear":
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        out_x = max(x0 - x, 0.0, x - x1)
        out_y = max(y0 - y, 0.0, y - y1)
        axis = "y" if out_x > out_y else "x"
        if abs(a[1] - b[1]) < 1e-9:
            axis = "x"
        elif abs(a[0] - b[0]) < 1e-9:
            axis = "y"
        if axis == "y":
            return "y", (x - a[0], 0.0)
        return "x", (0.0, y - a[1])
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return None, (0.0, 0.0)
    nx, ny = -dy / length, dx / length
    t = (x - a[0]) * nx + (y - a[1]) * ny
    return "aligned", (nx * t, ny * t)


def _tool_icon(kind, color=None):
    """自定义画孔工具图标（每个指令独立图形）；颜色跟随主题。"""
    modes = {"line": "line", "circle": "ellipse", "rect": "rect", "text": "text", "ortho": "ortho"}
    if kind in modes:
        return drawing_icons.mode_icon(modes[kind], color)
    if kind in ("undo", "trash", "fit", "gallery", "import", "copy", "paste"):
        mapped = {"trash": "delete", "import": "image"}.get(kind, kind)
        return drawing_icons.tool_icon(mapped, color)
    if kind == "rotate":
        return drawing_icons.rotate_icon(color)
    if kind in ("align_x", "align_y"):
        return drawing_icons.align_icon("v" if kind == "align_x" else "h", color)
    if kind in ("mirror_x", "mirror_y"):
        return drawing_icons.mirror_icon("mirror_v" if kind == "mirror_x" else "mirror_h", color)
    color = color or (theme.drawing_action_color("close") if kind == "close"
                      else theme.tool_icon_color())
    pm = QPixmap(22, 22)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color), 1.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if kind == "move":
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            tip = QPointF(11 + 9*dx, 11 + 9*dy)
            p.drawLine(QPointF(11, 11), tip)
            for side in (-1, 1):
                p.drawLine(tip, tip + QPointF(-3*dx + side*3*dy, -3*dy + side*3*dx))
    elif kind == "select":
        p.drawPolyline(QPolygonF([
            QPointF(5, 3), QPointF(5, 17), QPointF(9, 13), QPointF(12, 19),
            QPointF(14.5, 17.8), QPointF(11.5, 12), QPointF(16, 11.5),
            QPointF(5, 3)]))
    elif kind == "dim":
        p.drawLine(QPointF(4, 6), QPointF(4, 16))
        p.drawLine(QPointF(18, 6), QPointF(18, 16))
        p.drawLine(QPointF(4, 11), QPointF(18, 11))
        p.drawLine(QPointF(4, 11), QPointF(7, 9))
        p.drawLine(QPointF(4, 11), QPointF(7, 13))
        p.drawLine(QPointF(18, 11), QPointF(15, 9))
        p.drawLine(QPointF(18, 11), QPointF(15, 13))
    elif kind == "trim":            # 剪刀
        p.drawLine(QPointF(7.5, 3.5), QPointF(14.5, 12.5))
        p.drawLine(QPointF(14.5, 3.5), QPointF(7.5, 12.5))
        p.drawEllipse(QPointF(6.2, 15.6), 2.2, 2.2)
        p.drawEllipse(QPointF(15.8, 15.6), 2.2, 2.2)
    elif kind == "close":
        p.drawPolygon(QPolygonF([QPointF(11, 3), QPointF(19, 9),
                                 QPointF(16, 18), QPointF(6, 18),
                                 QPointF(3, 9)]))
        p.setBrush(QBrush(QColor(color)))
        p.drawEllipse(QPointF(11, 3), 1.6, 1.6)
    p.end()
    return theme.icon_from_pixmap(pm)


def _tool_btn(kind, label, tip):
    btn = QToolButton()
    btn.setText(label)
    btn.setToolTip(tip)
    btn.setProperty("handDrawIcon", kind)
    btn.setIcon(_tool_icon(kind))
    btn.setIconSize(QSize(20, 20))
    btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
    btn.setCheckable(True)
    btn.setAutoRaise(False)
    btn.setProperty("themedBorder", True)
    btn.setStyleSheet(theme.border_qss())
    btn.setMinimumWidth(56)
    return btn


def _op_btn(kind, label, tip, text_only=False):
    """操作按钮（撤销 / 闭合 / 适应 / 旋转 / 镜像 / 导入）。"""
    btn = QToolButton()
    btn.setText(label)
    btn.setToolTip(tip)
    if not text_only:
        btn.setProperty("handDrawIcon", kind)
        btn.setIcon(_tool_icon(kind))
        btn.setIconSize(QSize(20, 20))
        btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    btn.setAutoRaise(False)
    btn.setProperty("themedBorder", True)
    css = theme.border_qss()
    if kind == "close":
        css += theme.drawing_action_qss("QToolButton", "close")
    btn.setStyleSheet(css)
    return btn


def _poly_area(pts):
    area = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return abs(area) / 2.0


def _circle_pts(cx, cy, r, seg=48):
    return [(cx + r * math.cos(2 * math.pi * i / seg),
             cy + r * math.sin(2 * math.pi * i / seg)) for i in range(seg)]


def shape_outline(shape):
    """图形 → 闭合轮廓点（多边形近似）；开放折线返回 None。"""
    kind = shape.get("type")
    if kind == "rect":
        x0, x1 = sorted((shape["x0"], shape["x1"]))
        y0, y1 = sorted((shape["y0"], shape["y1"]))
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if kind == "circle":
        return _circle_pts(shape["cx"], shape["cy"], shape["r"])
    pts = shape.get("pts") or []
    if len(pts) >= 3 and shape.get("closed"):
        return list(pts)
    return None


def shape_area(shape):
    pts = shape_outline(shape)
    return _poly_area(pts) if pts else 0.0


def shape_edges(shape):
    """图形边列表（用于中点锚点 / 截断）。"""
    if shape.get("type") == "rect":
        pts = shape_outline(shape) or []
        return [(pts[i], pts[(i + 1) % 4]) for i in range(4)] if pts else []
    if shape.get("type") == "circle":
        return []
    pts = shape.get("pts") or []
    segs = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    if shape.get("closed") and len(pts) >= 3:
        segs.append((pts[-1], pts[0]))
    return segs


def shape_anchor_point(shape, kind, idx):
    """图形上某个锚点坐标（kind: vertex / edge / center / point）。"""
    if shape is None:
        return None
    if kind == "point":
        return None
    if kind == "center":
        pts = shape_outline(shape) or []
        if not pts:
            return None
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)
    if kind == "edge":
        segs = shape_edges(shape)
        if 0 <= idx < len(segs):
            a, b = segs[idx]
            return ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        return None
    if shape["type"] == "rect":
        pts = shape_outline(shape)
        return pts[idx % 4]
    if shape["type"] == "circle":
        cx, cy, r = shape["cx"], shape["cy"], shape["r"]
        return [(cx + r, cy), (cx, cy + r), (cx - r, cy), (cx, cy - r)][idx % 4]
    pts = shape.get("pts") or []
    if 0 <= idx < len(pts):
        return pts[idx]
    return None


def shape_anchors(shape):
    """图形上可选的锚点：线段端点及图形中心（智能标注用）。"""
    kind = shape["type"]
    if kind == "rect":
        return [("vertex", i) for i in range(4)] + [("center", 0)]
    if kind == "circle":
        return [("vertex", i) for i in range(4)] + [("center", 0)]
    n = len(shape.get("pts") or [])
    anchors = [("vertex", i) for i in range(n)]
    if shape.get("closed") and n >= 3:
        anchors.append(("center", 0))
    return anchors


def shape_segments(shape):
    """图形 → 线段列表（可被截断 / 作为截断基准）。"""
    if shape.get("type") in ("rect", "circle"):
        pts = shape_outline(shape) or []
        return [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))] if pts else []
    if shape.get("type") != "poly":
        return []
    pts = shape.get("pts") or []
    segs = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    if shape.get("closed") and len(pts) >= 3:
        segs.append((pts[-1], pts[0]))
    return segs


def shape_points(shape):
    """图形 → (点序列, 是否闭合)；矩形 / 圆转成多边形。"""
    kind = shape.get("type")
    if kind in ("rect", "circle"):
        return list(shape_outline(shape) or []), True
    pts = [(float(p[0]), float(p[1])) for p in (shape.get("pts") or [])]
    return pts, bool(shape.get("closed"))


def shape_bbox(shape):
    pts, _closed = shape_points(shape)
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def shape_center(shape):
    bb = shape_bbox(shape)
    if bb is None:
        return (0.0, 0.0)
    return ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)


def translate_shape(shape, dx, dy):
    """整体平移图形（就地修改）。"""
    kind = shape.get("type")
    if kind == "rect":
        shape["x0"] += dx
        shape["x1"] += dx
        shape["y0"] += dy
        shape["y1"] += dy
    elif kind == "circle":
        shape["cx"] += dx
        shape["cy"] += dy
    else:
        shape["pts"] = [(p[0] + dx, p[1] + dy) for p in shape.get("pts") or []]
    return shape


def transform_points(pts, fn):
    return [fn(p) for p in pts]


def point_seg_distance(p, a, b):
    """点到线段 ab 的距离与投影参数 t（0..1）。"""
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return math.hypot(px - ax, py - ay), 0.0
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy)), t


def seg_intersection(a1, a2, b1, b2):
    """两线段交点参数 (t, u)；不相交返回 None。"""
    x1, y1 = a1
    x2, y2 = a2
    x3, y3 = b1
    x4, y4 = b2
    d = (x2 - x1) * (y4 - y3) - (y2 - y1) * (x4 - x3)
    if abs(d) < 1e-9:
        return None
    t = ((x3 - x1) * (y4 - y3) - (y3 - y1) * (x4 - x3)) / d
    u = ((x3 - x1) * (y2 - y1) - (y3 - y1) * (x2 - x1)) / d
    if -1e-6 <= t <= 1 + 1e-6 and -1e-6 <= u <= 1 + 1e-6:
        return (t, u)
    return None


class CustomHoleCanvas(QGraphicsView):
    """画布：毫米坐标、Y 向上；所有图形在 drawForeground 里自绘。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene_ref = QGraphicsScene(self)
        self.setScene(self.scene_ref)
        self.scene_ref.setSceneRect(QRectF(-5000, -5000, 10000, 10000))
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setBackgroundBrush(QBrush(QColor("#fafafa")))
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)

        self.shapes = []
        self.dims = []
        self.outline_locked = False
        self.keep_all_contours = True
        self.tool = "select"
        self.draft = []
        self.hover = None
        self.snap_guides = []
        self.snap_pt = None          # 当前捕捉点（高亮提示）
        self.pending = None          # 标注的第一个锚点
        self.sel_segment = None      # 选中的基准线：{"si","gi"}（坐标实时取，避免残影）
        self._selection = set()
        self._marquee = None
        self.sel_dim = None          # 选中的标注下标（Del 删除）
        self.dim_style = {"font": "Microsoft YaHei", "size": 9,
                          "color": "#d84315"}   # 标注字体 / 字号 / 颜色
        self.hover_anchor = None     # 标注模式下靠近的锚点（高亮提示）
        self._drag = None            # 手动拖动图形：{"si","last","moved"}
        self._drag_dim = None        # 拖动标注：{"index","last","moved","mode"}
        self.dim_snap = "auto"       # 捕捉：auto=自动识别（兼容旧值 edge/center…）
        self.dim_type = "linear"     # 标注类型：linear / aligned / radius / diameter
        self.placing = None          # 标注落位：{"index","moved"}
        self.ortho = False           # 正交：只能横线 / 竖线
        self.align = None            # "x" / "y"：与上一点保持同 X / 同 Y
        self.status_cb = None        # 状态提示回调（由对话框注入）
        self.coord_cb = None         # 坐标回填回调（由对话框注入）
        self.sel_changed_cb = None   # 选择变化回调
        self.tool_changed_cb = None  # 工具变化回调（ESC 回到选择模式）
        self.enter_cb = None         # 回车执行回调（由对话框注入）
        self._history = []           # 撤销栈（深拷贝快照）
        self._dim_rects = []         # 尺寸文字命中框
        self._right_press = None
        self._panning = False
        self._pan_last = None
        self._fitted = False

    # ---------- 坐标 ----------
    def to_mm(self, pt):
        return (pt.x(), -pt.y())

    def to_scene(self, x, y):
        return QPointF(x, -y)

    def _tolerance(self):
        try:
            scale = abs(self.transform().m11()) or 1.0
        except AttributeError:
            scale = 1.0
        return ANCHOR_TOL / scale

    # ---------- 捕捉 ----------
    def geometry_snap(self, x, y, *, axes=None):
        """直接捕捉圆或端点，同时记录两个方向上最近的端点。"""
        tol = self._tolerance()
        best = None

        def consider(px, py):
            nonlocal best
            d = math.hypot(px - x, py - y)
            if d <= tol and (best is None or d < best[0]):
                best = (d, (px, py))

        for sh in self.shapes:
            kind = sh.get("type")
            if kind == "circle":
                cx, cy = sh["cx"], sh["cy"]
                r = max(0.0, sh.get("r") or 0.0)
                consider(cx, cy)                       # 圆心
                dx, dy = x - cx, y - cy
                dist = math.hypot(dx, dy)
                if dist > 1e-9 and r > 0:
                    consider(cx + dx / dist * r, cy + dy / dist * r)  # 切点
                for ang in (0.0, 90.0, 180.0, 270.0):
                    rad = math.radians(ang)
                    consider(cx + r * math.cos(rad), cy + r * math.sin(rad))
                continue
            pts = shape_outline(sh) if kind == "rect" else sh.get("pts", ())
            for px, py in pts:
                consider(px, py)
                if axes is not None:
                    self._consider_axes(axes, x, y, px, py, tol)
        return best[1] if best else None

    @staticmethod
    def _consider_axes(axes, x, y, px, py, tol):
        dx, dy = abs(px - x), abs(py - y)
        # 同一坐标有多处端点时，辅助线从距离鼠标最近的一处开始。
        for axis, delta, along in ((0, dx, dy), (1, dy, dx)):
            if delta <= tol:
                candidate = (delta, along, (px, py))
                if axes[axis] is None or candidate < axes[axis]:
                    axes[axis] = candidate

    def snap_point(self, x, y, ref=None, ortho=False, geom=True):
        self.snap_pt = None
        self.snap_guides = []
        lock = None
        if ref is not None and self.tool in ("line", "move"):
            lock = self.align
            if not lock and (ortho or self.ortho):
                lock = "y" if abs(x - ref[0]) >= abs(y - ref[1]) else "x"
            if lock == "x":
                x = ref[0]
            elif lock == "y":
                y = ref[1]

        grid = (round(x / SNAP_MM) * SNAP_MM, round(y / SNAP_MM) * SNAP_MM)
        if not geom:
            return grid
        axes = [None, None]
        direct = self.geometry_snap(x, y, axes=axes)
        if direct is not None and (lock != "x" or direct[0] == x) and (lock != "y" or direct[1] == y):
            self.snap_pt = direct
            return direct

        if ref is not None and self.tool in ("line", "move"):
            self._consider_axes(axes, x, y, *ref, self._tolerance())
        # 正交或手动锁轴时只吸附自由方向，避免破坏指定方向。
        result = [x, y] if lock else list(grid)
        for i, candidate in enumerate(axes):
            if candidate is None or lock == ("x", "y")[i]:
                continue
            source = candidate[2]
            result[i] = source[i]
            self.snap_guides.append(source)
        if self.snap_guides:
            self.snap_pt = tuple(result)
        return tuple(result)

    # ---------- 历史 ----------
    def _snapshot(self):
        return (json.loads(json.dumps(self.shapes)),
                json.loads(json.dumps(self.dims)))

    def push_history(self):
        """在每次几何变化前记录快照（最多 80 步）。"""
        self._history.append(self._snapshot())
        if len(self._history) > 80:
            self._history.pop(0)

    def clear_history(self):
        self._history = []

    def undo(self):
        if self.tool == "move":
            self.set_tool("select")
            return
        if self.draft:
            self.draft.pop()
        elif self._history:
            shapes, dims = self._history.pop()
            self.shapes = shapes
            self.dims = dims
        self.sel_segment = None
        self.sel_shape = None
        self.sel_dim = None
        self.pending = None
        if callable(self.sel_changed_cb):
            self.sel_changed_cb()
        self.viewport().update()

    # ---------- 图元增删 ----------
    def clear_all(self):
        self.shapes = []
        self.dims = []
        self.draft = []
        self.pending = None
        self.sel_segment = None
        self.sel_shape = None
        self.sel_dim = None
        self._history = []
        self.viewport().update()

    def add_rect(self, x0, y0, x1, y1):
        if abs(x1 - x0) < 0.5 or abs(y1 - y0) < 0.5:
            return False
        self.push_history()
        self.shapes.append({"type": "rect",
                            "x0": min(x0, x1), "y0": min(y0, y1),
                            "x1": max(x0, x1), "y1": max(y0, y1)})
        self.viewport().update()
        return True

    def add_circle(self, cx, cy, r):
        if r <= 0.5:
            return False
        self.push_history()
        self.shapes.append({"type": "circle", "cx": cx, "cy": cy, "r": r})
        self.viewport().update()
        return True

    def add_poly(self, pts, closed=False):
        if len(pts) < 2:
            return False
        self.push_history()
        self.shapes.append({"type": "poly",
                            "pts": [(float(p[0]), float(p[1])) for p in pts],
                            "closed": bool(closed)})
        self.viewport().update()
        return True

    def add_segment(self, p1, p2):
        """直线：每一段独立成一个图形，方便分段选择 / 修改端点。"""
        if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 1e-9:
            return False
        return self.add_poly([p1, p2], closed=False)

    def commit_draft(self, close=False):
        pts = list(self.draft)
        closed = bool(close and len(pts) >= 3
                      and self._near(pts[0], pts[-1]))
        if closed:
            pts = pts[:-1]
        if len(pts) >= 2:
            self.add_poly(pts, closed)
        self.draft = []
        self.viewport().update()

    def _remove_shapes(self, indices):
        """删除若干图形并同步标注索引。"""
        indices = set(indices)
        keep = [i for i in range(len(self.shapes)) if i not in indices]
        mapping = {old: new for new, old in enumerate(keep)}
        self.shapes = [self.shapes[i] for i in keep]
        new_dims = []
        for dim in self.dims:
            if "a" not in dim or "b" not in dim:
                new_dims.append(dim)
                continue
            sa = dim["a"].get("shape")
            sb = dim["b"].get("shape")
            if (sa is not None and sa not in mapping) or \
                    (sb is not None and sb not in mapping):
                continue
            d2 = dict(dim)
            d2["a"] = dict(dim["a"])
            d2["b"] = dict(dim["b"])
            if "offset" in d2:
                d2["offset"] = tuple(d2["offset"])
            if "text_off" in d2:
                d2["text_off"] = tuple(d2["text_off"])
            if sa is not None:
                d2["a"]["shape"] = mapping[sa]
            if sb is not None:
                d2["b"]["shape"] = mapping[sb]
            new_dims.append(d2)
        self.dims = new_dims
        self.sel_shape = None
        self.sel_segment = None
        self.sel_dim = None

    # ---------- 闭合线段（合并重叠线） ----------
    def _near(self, a, b, tol=1e-6):
        return math.hypot(a[0] - b[0], a[1] - b[1]) <= tol

    def _merge_open_shapes(self, chain, skip=()):
        """把与 chain 首尾重合的开放折线依次并入，返回 (chain, used_indices)。"""
        used = list(skip)
        changed = True
        while changed:
            changed = False
            for si, sh in enumerate(self.shapes):
                if si in used:
                    continue
                pts, closed = shape_points(sh)
                if closed or len(pts) < 2:
                    continue
                if self._near(pts[0], chain[-1]):
                    chain = chain + pts[1:]
                elif self._near(pts[-1], chain[-1]):
                    chain = chain + list(reversed(pts))[1:]
                elif self._near(pts[-1], chain[0]):
                    chain = pts[:-1] + chain
                elif self._near(pts[0], chain[0]):
                    chain = list(reversed(pts))[:-1] + chain
                else:
                    continue
                used.append(si)
                changed = True
                break
        return chain, used

    def close_polyline(self):
        """把当前折线 / 选中的开口线闭合成一个轮廓，并合并首尾相接的线。"""
        chain = []
        used = []
        if len(self.draft) >= 2:
            chain = list(self.draft)
        else:
            si = self.selected_index()
            if si is not None:
                pts, closed = shape_points(self.shapes[si])
                if len(pts) >= 2 and not closed:
                    chain = list(pts)
                    used = [si]
        if len(chain) < 2:
            return "闭合线段：请先画一条折线，或在选择模式下点选一条开口线。"
        chain, more = self._merge_open_shapes(chain, skip=used)
        used += [i for i in more if i not in used]
        closed = self._near(chain[0], chain[-1]) and len(chain) >= 4
        if closed:
            chain = chain[:-1]
        if len(chain) < 3:
            return "闭合线段：至少需要三段首尾相接的线才能闭合。"
        self.push_history()
        if used:
            self._remove_shapes(used)
        else:
            self.shapes = self.shapes
        self.draft = []
        self.shapes.append({"type": "poly",
                            "pts": [(float(p[0]), float(p[1])) for p in chain],
                            "closed": True})
        if callable(self.sel_changed_cb):
            self.sel_changed_cb()
        self.viewport().update()
        return "闭合线段：已合并 %d 段线为一个轮廓。" % max(1, len(used) + 1)

    def cancel_draft(self):
        """退出草稿 / 标注起点（保留修剪基准线，便于直接切到剪刀）。"""
        self.draft = []
        self.pending = None
        self.viewport().update()

    # ---------- 工具 ----------
    def set_tool(self, tool):
        if self.outline_locked and tool not in ("select", "text", "dim"):
            return
        if tool == "move" and not self._selection:
            self.set_tool("select")
            if callable(self.status_cb):
                self.status_cb("移动：请先选择线段或图形，再点击移动。")
            return
        self._marquee = None
        self.tool = tool
        self.draft = []
        self.pending = None
        self.placing = None
        self.snap_pt = None
        self.sel_dim = None
        self._drag = None
        self._drag_dim = None
        if callable(self.tool_changed_cb):
            self.tool_changed_cb(tool)
        self.viewport().update()

    def escape(self):
        """ESC：结束当前操作并回到选择模式（不清图形）。"""
        self.cancel_draft()
        if self.tool == "select":
            self.sel_shape = None
        self.sel_segment = None
        self.sel_dim = None
        self._drag = None
        self._drag_dim = None
        self.set_tool("select")
        return "已回到选择模式。"

    @property
    def sel_shape(self):
        # 单图形参数编辑、修剪等操作只在恰好选中一个图形时可用。
        return next(iter(self._selection)) if len(self._selection) == 1 else None

    @sel_shape.setter
    def sel_shape(self, index):
        self._selection = set() if index is None else {index}

    @staticmethod
    def _box_hit(shape, box, crossing):
        if shape.get("type") == "circle":
            x, y, r = shape["cx"], shape["cy"], shape["r"]
            if not crossing:
                return box.contains(QRectF(x-r, y-r, 2*r, 2*r))
            dx = max(box.left()-x, 0, x-box.right())
            dy = max(box.top()-y, 0, y-box.bottom())
            far_x = max(abs(x-box.left()), abs(x-box.right()))
            far_y = max(abs(y-box.top()), abs(y-box.bottom()))
            return dx*dx + dy*dy <= r*r <= far_x*far_x + far_y*far_y
        pts, closed = shape_points(shape)
        if not pts:
            return False
        if not crossing:
            return all(box.contains(QPointF(*pt)) for pt in pts)
        if any(box.contains(QPointF(*pt)) for pt in pts):
            return True
        corners = [box.topLeft(), box.topRight(), box.bottomRight(), box.bottomLeft()]
        edges = [QLineF(a, b) for a, b in zip(corners, corners[1:] + corners[:1])]
        for a, b in zip(pts, pts[1:] + (pts[:1] if closed else [])):
            segment = QLineF(QPointF(*a), QPointF(*b))
            if any(segment.intersects(edge)[0] == QLineF.IntersectionType.BoundedIntersection
                   for edge in edges):
                return True
        return False

    def _finish_marquee(self, end):
        start, _ = self._marquee
        self._marquee = None
        self.viewport().update()
        if (end - start).manhattanLength() < 4:
            return
        a, b = [QPointF(*self.to_mm(self.mapToScene(p))) for p in (start, end)]
        box = QRectF(a, b).normalized()
        crossing = end.x() < start.x()
        self._selection = {i for i, shape in enumerate(self.shapes)
                           if self._box_hit(shape, box, crossing)}
        self.sel_segment = None
        if self.selected_line_ends() is not None:
            self.sel_segment = {"si": self.sel_shape, "gi": 0}
        if callable(self.sel_changed_cb):
            self.sel_changed_cb()
        if callable(self.status_cb):
            self.status_cb("框选了 %d 个图形，可拖动、移动、复制或删除。" % len(self._selection)
                           if self._selection else "框内没有选中的图形。")

    def selected_index(self):
        if self.sel_shape is None or not (0 <= self.sel_shape < len(self.shapes)):
            return None
        return self.sel_shape

    def selected_shape(self):
        si = self.selected_index()
        return self.shapes[si] if si is not None else None

    # ---------- 选择 / 修剪 ----------
    def _find_shape(self, x, y, tol):
        best = None
        for si, sh in enumerate(self.shapes):
            pts, closed = shape_points(sh)
            if len(pts) < 2:
                continue
            seq = pts + [pts[0]] if closed and len(pts) >= 3 else pts
            for gi in range(len(seq) - 1):
                d, _t = point_seg_distance((x, y), seq[gi], seq[gi + 1])
                if d <= tol and (best is None or d < best[0]):
                    best = (d, si, gi, (seq[gi], seq[gi + 1]))
        return best

    def find_segment(self, x, y, tol):
        best = None
        for si, sh in enumerate(self.shapes):
            for gi, (a, b) in enumerate(shape_segments(sh)):
                d, _t = point_seg_distance((x, y), a, b)
                if d <= tol and (best is None or d < best[0]):
                    best = (d, si, gi, (a, b))
        return best

    def select_at(self, x, y):
        """点选图形；矩形 / 折线同时记下线段作为修剪基准。"""
        if self.outline_locked:
            self.sel_dim = None
            self.viewport().update()
            return "DXF 轮廓已锁定；可选择尺寸或文字标注。"
        hit = self._find_shape(x, y, self._tolerance())
        if hit is None:
            self.sel_segment = None
            self.sel_shape = None
            # 点空白处也取消标注选中状态
            self.sel_dim = None
            if callable(self.sel_changed_cb):
                self.sel_changed_cb()
            self.viewport().update()
            return "选择：没点到图形，请点击图形轮廓。"
        _d, si, gi, seg = hit
        if len(self._selection) > 1 and si in self._selection:
            return "已选中 %d 个图形，拖动可整体移动。" % len(self._selection)
        self.sel_shape = si
        self.sel_segment = None
        self.sel_dim = None
        if self.shapes[si].get("type") in ("rect", "poly", "circle"):
            # 只记下标；坐标每次现取，移动图形后不会留下旧位置的残影
            self.sel_segment = {"si": si, "gi": gi}
        if callable(self.coord_cb):
            cx, cy = shape_center(self.shapes[si])
            self.coord_cb(cx, cy)
        if callable(self.sel_changed_cb):
            self.sel_changed_cb()
        self.viewport().update()
        name = {"rect": "方块", "circle": "圆", "poly": "折线"}.get(
            self.shapes[si].get("type"), "图形")
        if self.sel_segment is not None:
            return "已选中%s，可移动、复制（Ctrl+C）或用作修剪基准。" % name
        return "已选中%s。" % name

    def sel_segment_pts(self):
        """当前选中线段的两端点（实时从图形上取）。"""
        info = self.sel_segment or {}
        si, gi = info.get("si"), info.get("gi")
        if si is None or not (0 <= si < len(self.shapes)):
            return None
        segs = shape_segments(self.shapes[si])
        if gi is None or not (0 <= gi < len(segs)):
            return None
        return segs[gi]

    def delete_selected(self):
        """删除选中的标注或图形（可撤销）。"""
        if self.sel_dim is not None and 0 <= self.sel_dim < len(self.dims):
            self.push_history()
            del self.dims[self.sel_dim]
            self.sel_dim = None
            self.placing = None
            self.viewport().update()
            return "已删除选中标注。"
        if not self._selection:
            return "删除：请先在「选择」模式下点选图形或标注。"
        self.push_history()
        self._remove_shapes(self._selection)
        if self.tool == "move":
            self.set_tool("select")
        self.draft = []
        self.pending = None
        self.placing = None
        if callable(self.sel_changed_cb):
            self.sel_changed_cb()
        self.viewport().update()
        return "已删除选中图形。"

    def dim_at(self, scene_pt):
        """命中标注文字框（scene 坐标）→ 标注下标。"""
        for rect, index in self._dim_rects:
            if rect.contains(scene_pt):
                return index
        return None

    def dim_layout(self, dim):
        """按 kind 计算标注几何（mm 坐标）。

        返回 (la, lb, ext, text_pt)：la / lb 为标注线两端；ext 为延长线
        （每项 (起点, 终点)）；text_pt 为文字默认位置（未含 text_off）。
        """
        if dim.get("kind") == "text":
            # 多行文字图元：没有标注线 / 延长线，文字锚点即图元位置
            p = tuple(dim.get("pt") or (0.0, 0.0))
            return p, p, [], p
        if "a" not in dim:
            return (dim["la"], dim["lb"], annotation_extension_segments(dim.get("ext")),
                    dim.get("text_pt") or dim["la"])
        a = self.anchor_pt(dim["a"])
        b = self.anchor_pt(dim["b"])
        off = dim.get("offset") or (0.0, 0.0)
        kind = dim.get("kind", "linear")
        if kind in ("linear", "aligned"):
            return dimension_layout(a, b, kind, dim.get("axis", "x"), off)
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length < 1e-9:
            return a, b, [], a
        ux, uy = dx / length, dy / length
        # 半径 / 直径：圆心 → 圆周引线，offset 决定文字 / 延长线位置
        si = dim["a"].get("shape")
        sh = (self.shapes[si] if si is not None
              and si < len(self.shapes) else None)
        if (sh is not None and sh.get("type") == "circle"
                and (sh.get("r") or 0) > 1e-9):
            # 圆心在图形上时按当前半径实时取圆周点，改半径后标注同步
            length = float(sh["r"])
            b = (a[0] + ux * length, a[1] + uy * length)
        la = (a[0] - ux * length, a[1] - uy * length) if kind == "diameter" else a
        lb = b
        tip = (b[0] + off[0], b[1] + off[1])
        # 文字可自由拖动（text_off）：引导线终点必须跟着文字走，否则会脱开
        toff = dim.get("text_off") or (0.0, 0.0)
        leader_end = (tip[0] + toff[0], tip[1] + toff[1])
        moved = (abs(tip[0] - b[0]) + abs(tip[1] - b[1])
                 + abs(toff[0]) + abs(toff[1]))
        ext = [(b, leader_end)] if moved > 1e-9 else []
        return la, lb, ext, tip

    def dim_line_at(self, scene_pt, tol=None):
        """命中标注线 / 延长线（scene 坐标）→ 标注下标；tol 缺省按屏幕 5px 换算。"""
        if tol is None:
            try:
                tol = 5.0 / (abs(self.transform().m11()) or 1.0)
            except AttributeError:
                tol = 5.0
        px, py = scene_pt.x(), scene_pt.y()
        for index, dim in enumerate(self.dims):
            la, lb, ext, _text = self.dim_layout(dim)
            best = None
            for p0, p1 in [(la, lb)] + list(ext):
                pa = self.to_scene(*p0)
                pb = self.to_scene(*p1)
                ax, ay, bx, by = pa.x(), pa.y(), pb.x(), pb.y()
                dx, dy = bx - ax, by - ay
                length2 = dx * dx + dy * dy
                if length2 < 1e-9:
                    dist = math.hypot(px - ax, py - ay)
                else:
                    t = max(0.0, min(1.0,
                                     ((px - ax) * dx + (py - ay) * dy) / length2))
                    dist = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
                if best is None or dist < best:
                    best = dist
            if best is not None and best <= tol:
                return index
        return None

    def delete_dimension(self, index):
        """删除指定标注（可撤销）。"""
        if not (0 <= index < len(self.dims)):
            return False
        self.push_history()
        del self.dims[index]
        self.sel_dim = None
        self.placing = None
        self.viewport().update()
        return True

    def selected_line_ends(self):
        """选中独立直线段时返回 ((x1,y1),(x2,y2))，否则 None。"""
        si = self.selected_index()
        if si is None:
            return None
        sh = self.shapes[si]
        pts = sh.get("pts") or []
        if sh.get("type") == "poly" and not sh.get("closed") and len(pts) == 2:
            return ((float(pts[0][0]), float(pts[0][1])),
                    (float(pts[1][0]), float(pts[1][1])))
        return None

    def set_line_ends(self, x1, y1, x2, y2):
        """直接修改选中直线段的起点 / 终点坐标。"""
        si = self.selected_index()
        if si is None or self.selected_line_ends() is None:
            return "线段：请先选中一条独立的直线段。"
        if math.hypot(x2 - x1, y2 - y1) < 1e-9:
            return "线段：起点与终点不能重合。"
        self.push_history()
        self.shapes[si]["pts"] = [(float(x1), float(y1)), (float(x2), float(y2))]
        if callable(self.sel_changed_cb):
            self.sel_changed_cb()
        self.viewport().update()
        return "已修改线段端点。"

    @staticmethod
    def _side(base, p):
        (ax, ay), (bx, by) = base
        return (bx - ax) * (p[1] - ay) - (by - ay) * (p[0] - ax)

    def trim_click(self, x, y):
        """修剪：以选中线 / 闭合轮廓为界，删掉鼠标点中的那一段。

        基准为直线段时按左右两侧裁剪；基准为圆 / 方块 / 闭合折线或圆弧（开口
        折线）时，按交点点把相交线切成若干段，只删除离鼠标最近的那一段，
        其余段（相邻的）重新接成整条线，便于继续修剪。
        """
        if not self.sel_segment:
            return "修剪：请先用「选择」点一条线作为基准。"
        base_si = (self.sel_segment or {}).get("si")
        base_sh = self.shapes[base_si] if base_si is not None else None
        if base_sh is not None:
            bpts, bclosed = shape_points(base_sh)
            if bclosed and len(bpts) >= 3:
                return self._trim_by_loop(bpts, base_si, x, y)
            if len(bpts) >= 3:
                # 开口折线（圆弧 / 多段线）：整条线都作为剪切边界
                return self._trim_by_curve(bpts, base_si, x, y)
        base = self.sel_segment_pts()
        if base is None:
            return "修剪：基准线已失效，请重新选择。"
        (ax, ay), (bx, by) = base
        if math.hypot(bx - ax, by - ay) < 1e-6:
            return "修剪：基准线长度过小。"
        click_side = self._side(base, (x, y)) >= 0
        new_shapes, remap, changed = [], {}, 0
        for si, sh in enumerate(self.shapes):
            if si == base_si:
                # 基准图形自身不参与截断，否则会把自己剪没
                remap[si] = len(new_shapes)
                new_shapes.append(sh)
                continue
            pts, closed = shape_points(sh)
            chains = self._split_keep(pts, closed, base, click_side)
            if chains is None:
                remap[si] = len(new_shapes)
                new_shapes.append(sh)
                continue
            changed += 1
            first = len(new_shapes)
            for chain in chains:
                if len(chain) >= 2:
                    new_shapes.append({"type": "poly", "pts": chain,
                                       "closed": False})
            remap[si] = first if first < len(new_shapes) else None
        if not changed:
            return "修剪：没有与基准线相交的线。"
        return self._commit_trim(new_shapes, remap)

    def _trim_by_loop(self, loop, base_si, x, y):
        """以闭合轮廓为基准：只删除鼠标点中的那一段线。"""
        ring = list(loop) + ([loop[0]] if len(loop) >= 3 else [])
        return self._trim_by_curve(ring, base_si, x, y)

    def _trim_by_curve(self, curve, base_si, x, y):
        """开口折线（圆弧等）作基准：只删除鼠标点中的那一段。"""
        tol = max(self._tolerance(), 1e-6)
        plans, best = {}, None
        for si, sh in enumerate(self.shapes):
            if si == base_si:
                continue
            pts, closed = shape_points(sh)
            if closed or sh.get("type") in ("rect", "circle"):
                continue
            pieces = self._split_by_curve(pts, curve)
            if len(pieces) <= 1:
                continue
            plans[si] = pieces
            for k, piece in enumerate(pieces):
                d = self._piece_distance(piece, x, y)
                if best is None or d < best[0]:
                    best = (d, si, k)
        if not plans:
            return "修剪：没有与基准轮廓相交的线。"
        if best is None or best[0] > tol:
            return "修剪：请点击要删除的那一段线。"
        _, hit_si, hit_k = best
        new_shapes, remap = [], {}
        for si, sh in enumerate(self.shapes):
            if si == base_si or si not in plans:
                remap[si] = len(new_shapes)
                new_shapes.append(sh)
                continue
            first = len(new_shapes)
            kept = []
            for k, piece in enumerate(plans[si]):
                if si == hit_si and k == hit_k:
                    continue
                if len(piece) < 2:
                    continue
                if (kept and len(kept[-1]) >= 2
                        and self._same_pt(kept[-1][-1], piece[0])):
                    # 相邻段重新接成一条线，避免残留成独立线段
                    kept[-1] = kept[-1] + piece[1:]
                else:
                    kept.append(list(piece))
            for piece in kept:
                new_shapes.append({"type": "poly", "pts": piece,
                                   "closed": False})
            remap[si] = first if first < len(new_shapes) else None
        return self._commit_trim(new_shapes, remap)

    @staticmethod
    def _same_pt(a, b, tol=1e-6):
        return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol

    @staticmethod
    def _piece_distance(piece, x, y):
        """点到折线段的最近距离。"""
        best = float("inf")
        for i in range(len(piece) - 1):
            ax, ay = piece[i]
            bx, by = piece[i + 1]
            dx, dy = bx - ax, by - ay
            l2 = dx * dx + dy * dy
            t = 0.0 if l2 < 1e-12 else max(
                0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / l2))
            best = min(best, math.hypot(x - (ax + t * dx), y - (ay + t * dy)))
        return best

    @staticmethod
    def _inside_loop(pt, loop):
        """射线法判断点是否在闭合多边形内。"""
        x, y = pt
        inside = False
        n = len(loop)
        for i in range(n):
            x1, y1 = loop[i]
            x2, y2 = loop[(i + 1) % n]
            if (y1 > y) != (y2 > y):
                xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
                if x < xi:
                    inside = not inside
        return inside

    def _split_by_curve(self, pts, curve):
        """把开口折线按剪切曲线（点列，逐段求交）切成若干段。

        交点落在折线原有顶点上时同样要切开（相邻两段共用该顶点，只切一次），
        否则第一次修剪后剩余线段的交点全在顶点上，第二次就无法再剪。
        """
        if len(pts) < 2 or len(curve) < 2:
            return [list(pts)]
        tol = 1e-7
        seg_hits, vertex_cut = [], [False] * len(pts)
        for i in range(len(pts) - 1):
            p, q = pts[i], pts[i + 1]
            dx, dy = q[0] - p[0], q[1] - p[1]
            hits = []
            for j in range(len(curve) - 1):
                a, b = curve[j], curve[j + 1]
                ex, ey = b[0] - a[0], b[1] - a[1]
                den = dx * ey - dy * ex
                if abs(den) < 1e-12:
                    continue
                t = ((a[0] - p[0]) * ey - (a[1] - p[1]) * ex) / den
                u = ((a[0] - p[0]) * dy - (a[1] - p[1]) * dx) / den
                if t < -tol or t > 1 + tol or u < -tol or u > 1 + tol:
                    continue
                t = max(0.0, min(1.0, t))
                if t <= tol:
                    vertex_cut[i] = True
                elif t >= 1 - tol:
                    vertex_cut[i + 1] = True
                else:
                    hits.append((t, (p[0] + t * dx, p[1] + t * dy)))
            hits.sort(key=lambda h: h[0])
            dedup = []
            for hit in hits:
                if not dedup or abs(hit[0] - dedup[-1][0]) > 1e-9:
                    dedup.append(hit)
            seg_hits.append(dedup)
        if not any(seg_hits) and not any(vertex_cut):
            return [list(pts)]
        pieces, cur = [], [pts[0]]
        for i in range(len(pts) - 1):
            for _t, ip in seg_hits[i]:
                cur.append(ip)
                pieces.append(cur)
                cur = [ip]
            cur.append(pts[i + 1])
            # 顶点落在剪切曲线上：在这里断开（最后一段之后再断没有意义）
            if vertex_cut[i + 1] and i + 1 < len(pts) - 1:
                pieces.append(cur)
                cur = [pts[i + 1]]
        pieces.append(cur)
        return [piece for piece in pieces if len(piece) >= 2]

    def _commit_trim(self, new_shapes, remap):
        """应用修剪结果：压历史、标注跟随、回到选择模式。"""
        self.push_history()
        # 标注索引跟随图形重建；找不到对应图形则丢弃该标注
        new_dims = []
        for dim in self.dims:
            sa, sb = dim["a"].get("shape"), dim["b"].get("shape")
            na = None if sa is None else remap.get(sa)
            nb = None if sb is None else remap.get(sb)
            if (sa is not None and na is None) or (sb is not None and nb is None):
                continue
            d2 = dict(dim)
            d2["a"] = dict(dim["a"])
            d2["b"] = dict(dim["b"])
            if "offset" in d2:
                d2["offset"] = tuple(d2["offset"])
            if "text_off" in d2:
                d2["text_off"] = tuple(d2["text_off"])
            if sa is not None:
                d2["a"]["shape"] = na
            if sb is not None:
                d2["b"]["shape"] = nb
            new_dims.append(d2)
        self.shapes = new_shapes
        self.dims = new_dims
        self.sel_segment = None
        self.sel_shape = None
        # 修剪只生效一次：剪完回到选择模式
        self.set_tool("select")
        return "修剪完成：已删除点击一侧的线段，已回到选择模式。"

    def _split_keep(self, pts, closed, base, click_side):
        """按基准线切分折线，保留点击侧的反面；无交点返回 None。"""
        if len(pts) < 2:
            return None
        seq = list(pts) + ([pts[0]] if closed else [])
        cuts, has_cut = [], False
        for i in range(len(seq) - 1):
            ts = []
            inter = seg_intersection(seq[i], seq[i + 1], base[0], base[1])
            if inter is not None:
                t = max(0.0, min(1.0, inter[0]))
                ts.append(t)
                has_cut = True
            cuts.append(ts)
        if not has_cut:
            return None
        kept = []
        for i in range(len(seq) - 1):
            p, q = seq[i], seq[i + 1]
            ts = [0.0] + sorted(cuts[i]) + [1.0]
            for j in range(len(ts) - 1):
                t0, t1 = ts[j], ts[j + 1]
                if t1 - t0 < 1e-9:
                    continue
                mid = (p[0] + (q[0] - p[0]) * (t0 + t1) / 2.0,
                       p[1] + (q[1] - p[1]) * (t0 + t1) / 2.0)
                side = self._side(base, mid)
                if abs(side) < 1e-9 or (side >= 0) != click_side:
                    s0 = (p[0] + (q[0] - p[0]) * t0,
                          p[1] + (q[1] - p[1]) * t0)
                    s1 = (p[0] + (q[0] - p[0]) * t1,
                          p[1] + (q[1] - p[1]) * t1)
                    kept.append((s0, s1))
        chains = [[s0, s1] for s0, s1 in kept]
        # 相邻分段方向可能相反：按端点相接合并，必要时反转 / 前插
        merged = True
        while merged:
            merged = False
            for i in range(len(chains)):
                for j in range(len(chains)):
                    if i == j:
                        continue
                    a, b = chains[i], chains[j]
                    if math.hypot(a[-1][0] - b[0][0], a[-1][1] - b[0][1]) < 1e-6:
                        a.extend(b[1:])
                    elif math.hypot(a[-1][0] - b[-1][0], a[-1][1] - b[-1][1]) < 1e-6:
                        a.extend(list(reversed(b))[1:])
                    elif math.hypot(a[0][0] - b[-1][0], a[0][1] - b[-1][1]) < 1e-6:
                        chains[i] = b[:-1] + a
                    elif math.hypot(a[0][0] - b[0][0], a[0][1] - b[0][1]) < 1e-6:
                        chains[i] = list(reversed(b))[:-1] + a
                    else:
                        continue
                    del chains[j]
                    merged = True
                    break
                if merged:
                    break
        return [c for c in chains if len(c) >= 2]

    # ---------- 变换 ----------
    # 手绘窗口之间共享几何副本，不携带引用原图形下标的标注。
    _copied_shapes = None
    _paste_count = 0

    def copy_selected(self):
        if self.outline_locked or not self._selection:
            return "复制：请先选择线段或图形。"
        CustomHoleCanvas._copied_shapes = copy.deepcopy([self.shapes[i] for i in sorted(self._selection)])
        CustomHoleCanvas._paste_count = 0
        return "已复制，可按 Ctrl+V 粘贴。"

    def paste_shape(self):
        if self.outline_locked or self._copied_shapes is None:
            return "粘贴：请先复制线段或图形。"
        self.push_history()
        CustomHoleCanvas._paste_count += 1
        offset = self._paste_count * max(1, round(3 * self._tolerance()))
        shapes = copy.deepcopy(self._copied_shapes)
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        cx, cy = self._group_center(shapes)
        dx, dy = offset, -offset
        if not visible.contains(self.to_scene(cx + dx, cy + dy)):
            x, y = self.to_mm(visible.center())
            dx, dy = x - cx, y - cy
        start = len(self.shapes)
        self.shapes.extend(translate_shape(shape, dx, dy) for shape in shapes)
        self._selection = set(range(start, len(self.shapes)))
        self.sel_segment = {"si": start, "gi": 0} if len(shapes) == 1 else None
        self.set_tool("select")
        return "已粘贴并选中副本，可拖动或点击「移动」精确定位。"

    @staticmethod
    def _group_center(shapes):
        boxes = [shape_bbox(shape) for shape in shapes]
        return tuple((min(b[i] for b in boxes) + max(b[i+2] for b in boxes)) / 2
                     for i in (0, 1))

    def _translate_selection(self, dx, dy):
        for i in self._selection:
            translate_shape(self.shapes[i], dx, dy)

    def move_click(self, x, y):
        if self.outline_locked or not self._selection:
            self.set_tool("select")
            return "请先选择要移动的线段或图形。"
        if not self.draft:
            self.draft = [(x, y)]
            self.hover = (x, y)
            self.viewport().update()
            return "移动：请选择终点，Esc 取消。"
        x0, y0 = self.draft[0]
        dx, dy = x - x0, y - y0
        if math.hypot(dx, dy) > 1e-9:
            self.push_history()
            self._translate_selection(dx, dy)
        self.set_tool("select")
        return "移动完成：ΔX %.2f mm，ΔY %.2f mm。" % (dx, dy)

    def move_selected_to(self, x, y):
        si = self.selected_index()
        if si is None:
            return "移动：请先在「选择」模式下点选一个图形。"
        cx, cy = shape_center(self.shapes[si])
        if abs(cx - x) < 1e-9 and abs(cy - y) < 1e-9:
            return "移动：图形已在该坐标。"
        self.push_history()
        translate_shape(self.shapes[si], x - cx, y - cy)
        if callable(self.sel_changed_cb):
            self.sel_changed_cb()
        self.viewport().update()
        return "已移动到 X=%.2f Y=%.2f（图形中心）。" % (x, y)

    def resize_selected(self, w=None, h=None, r=None):
        si = self.selected_index()
        if si is None or (w is None and h is None and r is None):
            return None
        sh = self.shapes[si]
        kind = sh.get("type")
        changed = False
        self.push_history()
        if kind == "rect" and (w is not None or h is not None):
            x0, x1 = sorted((sh["x0"], sh["x1"]))
            y0, y1 = sorted((sh["y0"], sh["y1"]))
            cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
            if w is not None and w > 0.5:
                sh["x0"], sh["x1"] = cx - w / 2.0, cx + w / 2.0
                changed = True
            if h is not None and h > 0.5:
                sh["y0"], sh["y1"] = cy - h / 2.0, cy + h / 2.0
                changed = True
        elif kind == "circle" and r is not None and r > 0.5:
            sh["r"] = r
            changed = True
        if changed:
            if callable(self.sel_changed_cb):
                self.sel_changed_cb()
            self.viewport().update()
            return "已修改尺寸。"
        self._history.pop()
        return None

    def apply_coords(self, x, y, w=None, h=None, r=None):
        """按输入框精确绘制 / 移动（方块可给宽高，圆可给半径）。"""
        if self.tool == "line":
            if self.draft:
                p0 = self.draft[-1]
                if self.add_segment(p0, (x, y)):
                    self.draft = [(x, y)]
                    return "线段已生成，可继续输入下一点。"
                return "线段：起点与终点不能重合。"
            self.draft = [(x, y)]
            self.viewport().update()
            return "已确定起点：X=%.2f Y=%.2f。" % (x, y)
        if self.tool == "rect":
            if self.draft:
                ok = self.add_rect(self.draft[0][0], self.draft[0][1], x, y)
                self.draft = []
                return "方块已生成。" if ok else "方块：宽 / 高不能为 0。"
            if w and h:
                ok = self.add_rect(x, y, x + w, y + h)
                return "方块已生成。" if ok else "方块：宽 / 高不能为 0。"
            self.draft = [(x, y)]
            self.viewport().update()
            return "已确定方块第一个角点，请点击或输入对角点。"
        if self.tool == "circle":
            if self.draft:
                cx, cy = self.draft[0]
                rr = math.hypot(x - cx, y - cy)
                ok = self.add_circle(cx, cy, rr)
                self.draft = []
                return "圆已生成。" if ok else "圆：半径不能为 0。"
            if r:
                ok = self.add_circle(x, y, r)
                return "圆已生成。" if ok else "圆：半径不能为 0。"
            self.draft = [(x, y)]
            self.viewport().update()
            return "已确定圆心，请点击或输入半径。"
        if self.tool == "select":
            # 移动只改 X / Y；尺寸修改走「图形设定」
            return self.move_selected_to(x, y)
        return "当前工具不支持坐标输入。"

    def rotate_selected(self, angle):
        si = self.selected_index()
        if si is None:
            return "旋转：请先在「选择」模式下点选一个图形。"
        sh = self.shapes[si]
        if sh.get("type") == "circle":
            return "旋转：圆旋转后形状不变。"
        cx, cy = shape_center(sh)
        ang = math.radians(angle)
        cos_a, sin_a = math.cos(ang), math.sin(ang)
        if sh.get("type") == "rect":
            pts, closed = shape_points(sh)
        else:
            pts, closed = shape_points(sh)
        new_pts = [(cx + (px - cx) * cos_a - (py - cy) * sin_a,
                    cy + (px - cx) * sin_a + (py - cy) * cos_a)
                   for px, py in pts]
        self.push_history()
        self.shapes[si] = {"type": "poly", "pts": new_pts,
                           "closed": bool(closed)}
        if callable(self.sel_changed_cb):
            self.sel_changed_cb()
        self.viewport().update()
        return "已旋转 %.2f°。" % angle

    def mirror_selected(self, axis, keep=True):
        """以坐标轴为基准镜像：axis="x" 关于 X 轴（上下翻），
        axis="y" 关于 Y 轴（左右翻）；keep=True 保留原图形。"""
        axis = {"h": "y", "v": "x"}.get(axis, axis)     # 兼容旧参数
        si = self.selected_index()
        if si is None:
            return "镜像：请先在「选择」模式下点选一个图形。"
        src = copy.deepcopy(self.shapes[si])
        self.push_history()

        def flip(shape):
            if shape.get("type") == "rect":
                if axis == "y":
                    shape["x0"], shape["x1"] = -shape["x1"], -shape["x0"]
                else:
                    shape["y0"], shape["y1"] = -shape["y1"], -shape["y0"]
            elif shape.get("type") == "circle":
                if axis == "y":
                    shape["cx"] = -shape["cx"]
                else:
                    shape["cy"] = -shape["cy"]
            else:
                shape["pts"] = [((-p[0]) if axis == "y" else p[0],
                                 (-p[1]) if axis == "x" else p[1])
                                for p in shape.get("pts") or []]
            return shape

        label = "水平（X 轴）" if axis == "x" else "垂直（Y 轴）"
        if keep:
            self.shapes.append(flip(copy.deepcopy(src)))
            if callable(self.sel_changed_cb):
                self.sel_changed_cb()
            self.viewport().update()
            return "已生成%s镜像副本，原图形保留。" % label
        self.shapes[si] = flip(src)
        if callable(self.sel_changed_cb):
            self.sel_changed_cb()
        self.viewport().update()
        return "已%s镜像。" % label

    # ---------- 适应 / 原点 ----------
    def _all_bbox(self):
        box = None
        for sh in self.shapes:
            bb = shape_bbox(sh)
            if bb is None:
                continue
            if box is None:
                box = list(bb)
            else:
                box = [min(box[0], bb[0]), min(box[1], bb[1]),
                       max(box[2], bb[2]), max(box[3], bb[3])]
        return box

    def _translate_all(self, dx, dy):
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            return
        for sh in self.shapes:
            translate_shape(sh, dx, dy)
        for dim in self.dims:
            if dim.get("kind") == "text":
                p = dim.get("pt") or (0.0, 0.0)
                dim["pt"] = (p[0] + dx, p[1] + dy)
                continue
            for key in ("a", "b"):
                if dim[key].get("shape") is None:
                    p = dim[key].get("pt") or (0.0, 0.0)
                    dim[key]["pt"] = (p[0] + dx, p[1] + dy)
        self.draft = [(p[0] + dx, p[1] + dy) for p in self.draft]

    def fit_view(self):
        """适应：把图形中心移到坐标原点（原点位于视图中心）。"""
        if not self.shapes:
            self.fitInView(QRectF(-150, -150, 300, 300),
                           Qt.AspectRatioMode.KeepAspectRatio)
            self._fitted = True
            self.viewport().update()
            return
        box = self._all_bbox()
        if box is None:
            return
        cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
        if not self.outline_locked:
            self._translate_all(-cx, -cy)
            cx, cy = 0.0, 0.0
        half = max(box[2] - box[0], box[3] - box[1]) / 2.0 * 1.25 + 25.0
        half = max(half, 80.0)
        self.fitInView(QRectF(cx - half, -cy - half, 2 * half, 2 * half),
                       Qt.AspectRatioMode.KeepAspectRatio)
        self._fitted = True
        self.viewport().update()

    # ---------- 标注 ----------
    def _anchor_allowed(self, kind):
        """捕捉过滤：auto（默认）自动识别全部锚点；其余值兼容旧接口。"""
        mode = self.dim_snap
        if mode in (None, "", "auto"):
            return True
        if mode in ("center", "hole_center", "radius", "diameter"):
            return kind == "center"
        return kind in ("vertex", "edge")

    def anchors_at(self, x, y):
        """离 (x,y) 最近的可见锚点；返回 {"shape","kind","idx","pt"}。

        auto 模式额外识别圆周上的任意点（便于任意角度的线性 / 对齐标注）。
        """
        tol = self._tolerance()
        auto = self.dim_snap in (None, "", "auto")
        best = None
        for i, sh in enumerate(self.shapes):
            if auto and sh.get("type") == "circle":
                cx, cy = sh["cx"], sh["cy"]
                r = max(0.0, sh.get("r") or 0.0)
                dist = math.hypot(x - cx, y - cy)
                if r > 1e-9 and abs(dist - r) <= tol:
                    ang = math.atan2(y - cy, x - cx)
                    p = (cx + r * math.cos(ang), cy + r * math.sin(ang))
                    d = abs(dist - r)
                    if best is None or d < best[0]:
                        best = (d, {"shape": i, "kind": "point", "idx": 0,
                                    "pt": p})
            for kind, idx in shape_anchors(sh):
                if not self._anchor_allowed(kind):
                    continue
                p = shape_anchor_point(sh, kind, idx)
                if p is None:
                    continue
                d = math.hypot(p[0] - x, p[1] - y)
                if d <= tol and (best is None or d < best[0]):
                    best = (d, {"shape": i, "kind": kind, "idx": idx, "pt": p})
        if best:
            return best[1]
        return {"shape": None, "kind": "point", "idx": 0, "pt": (x, y)}

    def _nearest_arc(self, x, y):
        """离鼠标最近的圆 / 圆弧。

        返回 (score, kind, si, cx, cy, r, pt)；kind 为 "circle" 或 "arc"。
        圆弧通过局部三点拟合圆得到，因此任意导入的圆弧也能标半径。
        """
        tol = max(self._tolerance() * 2.0, 0.5)
        best = None
        for i, sh in enumerate(self.shapes):
            if sh.get("type") == "circle":
                cx, cy = sh["cx"], sh["cy"]
                r = max(0.0, sh.get("r") or 0.0)
                if r <= 1e-9:
                    continue
                dist = math.hypot(x - cx, y - cy)
                # 圆周附近命中；点在圆内较深处也允许命中，方便直接点圆标直径
                if abs(dist - r) > tol and dist > r * 0.5:
                    continue
                ang = math.atan2(y - cy, x - cx) if dist > 1e-9 else 0.0
                pt = (cx + r * math.cos(ang), cy + r * math.sin(ang))
                score = abs(dist - r)
                if best is None or score < best[0]:
                    best = (score, "circle", i, cx, cy, r, pt)
                continue
            if sh.get("type") != "poly":
                continue
            pts, _closed = shape_points(sh)
            if len(pts) < 5:
                continue
            seg_i, seg_d = None, None
            for k in range(len(pts) - 1):
                d = self._piece_distance([pts[k], pts[k + 1]], x, y)
                if seg_d is None or d < seg_d:
                    seg_i, seg_d = k, d
            if seg_i is None or seg_d > tol:
                continue
            i0 = max(0, seg_i - 2)
            i1 = min(len(pts) - 1, seg_i + 2)
            fit = circumcircle(pts[i0], pts[(i0 + i1) // 2], pts[i1])
            if fit is None:
                continue
            ux, uy, rr = fit
            if all(abs(math.hypot(p[0] - ux, p[1] - uy) - rr)
                   <= max(rr * 0.06, 0.8) for p in pts[i0:i1 + 1]):
                ang = math.atan2(y - uy, x - ux)
                pt = (ux + rr * math.cos(ang), uy + rr * math.sin(ang))
                if best is None or seg_d < best[0]:
                    best = (seg_d, "arc", i, ux, uy, rr, pt)
        return best

    def dim_pick(self, x, y):
        """标注工具的一次点击：自动识别锚点；点击后移动鼠标确定摆放位置。"""
        if self.placing is not None:
            if self.placing.get("moved"):
                self.placing = None
                self.viewport().update()
                return "标注位置已确定。"
            self.placing = None
        kind = self.dim_type or "linear"
        if self.dim_snap in ("radius", "diameter"):
            kind = self.dim_snap
        if kind in ("radius", "diameter"):
            hit = self._nearest_arc(x, y)
            if hit is None:
                self.pending = None
                self.viewport().update()
                return "标注：请点击一个圆或圆弧来标注半径。"
            _score, arc_kind, si, cx, cy, r, pt = hit
            if kind == "diameter" and arc_kind != "circle":
                self.pending = None
                self.viewport().update()
                return "标注：直径只对纯圆形有效。"
            if kind == "radius":
                a = {"shape": si if arc_kind == "circle" else None,
                     "kind": "center" if arc_kind == "circle" else "point",
                     "idx": 0, "pt": (cx, cy)}
                b = {"shape": None, "kind": "point", "idx": 0, "pt": pt}
            else:
                a = {"shape": si, "kind": "center", "idx": 0, "pt": (cx, cy)}
                b = {"shape": None, "kind": "point", "idx": 0, "pt": pt}
            if not self.add_dimension(a, b, kind=kind):
                return "标注：无法创建该标注。"
            self.placing = {"index": len(self.dims) - 1, "moved": False,
                            "start": (x, y)}
            return "已添加%s标注：移动鼠标确定位置，再点击落定。" % (
                "半径" if kind == "radius" else "直径")
        if self.pending is None:
            self.pending = self.anchors_at(x, y)
            self.viewport().update()
            return "标注：已选第一个锚点，请再点第二个。"
        if not self.add_dimension(self.pending, self.anchors_at(x, y),
                                  kind=kind):
            return "标注：两点位置相同，请重新选择。"
        self.placing = {"index": len(self.dims) - 1, "moved": False,
                        "start": (x, y)}
        self.viewport().update()
        return "已添加标注：移动鼠标确定位置，再点击落定。"

    def _update_placing(self, x, y):
        """标注落位：拖动鼠标决定标注线位置；线性按鼠标方位自动判 X / Y。"""
        info = self.placing
        if not info:
            return False
        index = info.get("index")
        if index is None or not (0 <= index < len(self.dims)):
            self.placing = None
            return False
        start = info.get("start")
        try:
            scale = abs(self.transform().m11()) or 1.0
        except AttributeError:
            scale = 1.0
        if (start is not None
                and math.hypot(x - start[0], y - start[1]) <= 2.0 / scale):
            return False
        dim = self.dims[index]
        a = self.anchor_pt(dim["a"])
        b = self.anchor_pt(dim["b"])
        kind = dim.get("kind", "linear")
        if kind in ("linear", "aligned"):
            axis, offset = placing_geometry(a, b, kind, x, y)
            if axis is None:
                return False
            dim["axis"] = axis
            dim["offset"] = offset
        else:
            dim["offset"] = (x - b[0], y - b[1])
        info["moved"] = True
        return True

    def _drag_dim_line(self, dim, dx, dy):
        """拖动标注线：只允许正交移动（线性沿垂直方向，其它取主轴）。"""
        kind = dim.get("kind", "linear")
        off = dim.get("offset") or (0.0, 0.0)
        if kind == "linear":
            if dim.get("axis", "x") == "x":
                dim["offset"] = (off[0], off[1] + dy)
            else:
                dim["offset"] = (off[0] + dx, off[1])
            return
        if kind == "aligned":
            a = self.anchor_pt(dim["a"])
            b = self.anchor_pt(dim["b"])
            vx, vy = b[0] - a[0], b[1] - a[1]
            length = math.hypot(vx, vy)
            if length < 1e-9:
                return
            nx, ny = -vy / length, vx / length
            t = off[0] * nx + off[1] * ny + (dx * nx + dy * ny)
            dim["offset"] = (nx * t, ny * t)
            return
        # 半径 / 直径：取位移较大的一个方向
        if abs(dx) >= abs(dy):
            dim["offset"] = (off[0] + dx, off[1])
        else:
            dim["offset"] = (off[0], off[1] + dy)

    def anchor_pt(self, anchor):
        sh = (self.shapes[anchor["shape"]]
              if anchor.get("shape") is not None
              and anchor["shape"] < len(self.shapes) else None)
        if sh is None:
            return anchor["pt"]
        p = shape_anchor_point(sh, anchor["kind"], anchor["idx"])
        return p or anchor["pt"]

    def _dim_value(self, dim):
        a = self.anchor_pt(dim["a"])
        b = self.anchor_pt(dim["b"])
        kind = dim.get("kind", "linear")
        if kind == "linear":
            i = 0 if dim.get("axis", "x") == "x" else 1
            return abs(a[i] - b[i])
        if kind in ("radius", "diameter"):
            si = dim["a"].get("shape")
            sh = (self.shapes[si] if si is not None
                  and si < len(self.shapes) else None)
            if sh is not None and sh.get("type") == "circle":
                r = float(sh.get("r") or 0.0)
                return r * (2.0 if kind == "diameter" else 1.0)
        dist = math.hypot(b[0] - a[0], b[1] - a[1])
        if kind == "diameter":
            return dist * 2.0
        return dist

    def dim_text(self, dim):
        """标注显示文字：半径加 R、直径加 Φ，统一带 mm 单位；文字图元原样返回。"""
        if dim.get("kind") == "text" or "a" not in dim:
            return str(dim.get("text") or "")
        value = self._dim_value(dim)
        kind = dim.get("kind", "linear")
        if kind == "radius":
            return "R%.2f mm" % value
        if kind == "diameter":
            return "Φ%.2f mm" % value
        return "%.2f mm" % value

    def _closed_contours(self):
        rings = [ring for shape in self.shapes
                 if (ring := shape_outline(shape)) and _poly_area(ring) > 0]
        if rings and not self.keep_all_contours:
            return [max(rings, key=_poly_area)]
        return rings

    def outline_offset(self):
        """所有导出轮廓与附带标注共用同一个坐标原点。"""
        rings = self._closed_contours()
        return (min(x for ring in rings for x, _ in ring),
                min(y for ring in rings for _, y in ring)) if rings else (0.0, 0.0)

    def export_dims(self):
        """烘焙标注：保留可再编辑的锚点，同时给出可直接绘制的线段与文字位置。

        坐标统一平移到导出轮廓的 (0,0)，这样放到孔位图时与孔轮廓同坐标系。
        """
        ox, oy = (0.0, 0.0) if self.outline_locked else self.outline_offset()

        def shift(pt):
            return (pt[0] - ox, pt[1] - oy)

        out = []
        for dim in self.dims:
            la, lb, ext, text_pt = self.dim_layout(dim)
            toff = dim.get("text_off") or (0.0, 0.0)
            style = dict(self.dim_style)
            style.update(dim.get("style") or {})
            if dim.get("kind") == "text":
                # 多行文字图元：没有锚点 / 线段，只带文字与位置
                out.append({
                    "kind": "text", "axis": None,
                    "text": dim.get("text") or "",
                    "style": style,
                    "la": shift(text_pt), "lb": shift(text_pt), "ext": [],
                    "text_pt": shift((text_pt[0] + toff[0],
                                      text_pt[1] + toff[1])),
                })
                continue
            if "a" not in dim:
                saved = {**dim, "style": style, "ext": [pt for segment in ext for pt in segment],
                         "text_pt": (text_pt[0] + toff[0], text_pt[1] + toff[1])}
                saved.pop("text_off", None)
                out.append(saved)
                continue
            # 延长线拍平成点列，放到板面上按相邻两点成段绘制
            ext_flat = []
            for p0, p1 in (ext or []):
                ext_flat.extend([list(shift(p0)), list(shift(p1))])
            out.append({
                "kind": dim.get("kind", "linear"),
                "axis": dim.get("axis"),
                "a": {"shape": None, "kind": "point", "idx": 0,
                      "pt": shift(self.anchor_pt(dim["a"]))},
                "b": {"shape": None, "kind": "point", "idx": 0,
                      "pt": shift(self.anchor_pt(dim["b"]))},
                "offset": tuple(dim.get("offset") or (0.0, 0.0)),
                "text_off": tuple(toff),
                "text": self.dim_text(dim),
                "style": style,
                "la": shift(la),
                "lb": shift(lb),
                "ext": ext_flat,
                "text_pt": shift((text_pt[0] + toff[0], text_pt[1] + toff[1])),
            })
        return out

    def add_dimension(self, a, b, kind="linear", offset=None, text_off=None):
        """新增标注。kind: linear / aligned / radius / diameter。"""
        kind = kind or "linear"
        dim = {"kind": kind, "a": a, "b": b,
               "offset": tuple(offset or (0.0, 0.0)),
               "text_off": tuple(text_off or (0.0, 0.0))}
        if kind == "linear":
            i = 0 if abs(a["pt"][0] - b["pt"][0]) >= abs(
                a["pt"][1] - b["pt"][1]) else 1
            if abs(a["pt"][i] - b["pt"][i]) <= 1e-6:
                self.pending = None
                self.viewport().update()
                return False
            dim["axis"] = "x" if i == 0 else "y"
        elif math.hypot(b["pt"][0] - a["pt"][0],
                        b["pt"][1] - a["pt"][1]) <= 1e-6:
            self.pending = None
            self.viewport().update()
            return False
        self.push_history()
        self.dims.append(dim)
        self.pending = None
        self.viewport().update()
        return True

    def add_text(self, pt, text, style=None):
        """新增多行文字图元（存进 dims，随孔模板一起持久化）。"""
        text = str(text or "")
        if not text.strip():
            return False
        self.push_history()
        self.dims.append({"kind": "text", "text": text,
                          "pt": (float(pt[0]), float(pt[1])),
                          "text_off": (0.0, 0.0),
                          "style": dict(style or {})})
        self.sel_dim = len(self.dims) - 1
        self.sel_shape = None
        self.viewport().update()
        return True

    def text_dialog(self, text="", style=None, parent=None):
        """多行文字 + 字体 / 字号 / 颜色；返回 (文字, 样式) 或 None。"""
        style = dict(style or {})
        dlg = QDialog(parent or self.window())
        dlg.setWindowTitle("文字")
        form = QFormLayout(dlg)
        ed = QPlainTextEdit(dlg)
        ed.setPlainText(str(text or ""))
        ed.setMinimumHeight(110)
        ed.setPlaceholderText("可输入多行文字")
        form.addRow("文字", ed)
        cb_font = QFontComboBox(dlg)
        cb_font.setCurrentFont(QFont(style.get("font") or "Microsoft YaHei"))
        form.addRow("字体", cb_font)
        formatting = TextFormatButtons(style, dlg, preview=ed)
        form.addRow(i18n.tr("文字格式"), formatting)
        sp_size = QSpinBox(dlg)
        sp_size.setRange(5, 96)
        sp_size.setValue(int(round(float(style.get("size") or 12))))
        form.addRow("字号", sp_size)
        color = QColor(style.get("color") or "#1565c0")
        btn_color = QPushButton(color.name(), dlg)
        btn_color.setStyleSheet("background:%s;color:#ffffff;" % color.name())

        def pick_color():
            nonlocal color
            picked = choose_color(color, dlg, "文字颜色")
            if picked.isValid():
                color = picked
                btn_color.setText(color.name())
                btn_color.setStyleSheet(
                    "background:%s;color:#ffffff;" % color.name())
        btn_color.clicked.connect(pick_color)
        form.addRow("颜色", btn_color)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel, dlg)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        return ed.toPlainText(), {
            "font": cb_font.currentFont().family(),
            "size": float(sp_size.value()),
            "color": color.name(),
            **formatting.values(),
        }

    def edit_dimension_at(self, pt):
        for rect, index in self._dim_rects:
            if rect.contains(pt):
                self.edit_dimension(index)
                return True
        return False

    def edit_dimension(self, index, parent=None):
        """双击标注：改数值，并可改字体 / 字号 / 颜色。"""
        if not (0 <= index < len(self.dims)):
            return False
        dim = self.dims[index]
        if dim.get("kind") == "text":
            style = dict(self.dim_style)
            style.update(dim.get("style") or {})
            res = self.text_dialog(dim.get("text") or "", style, parent)
            if res is None:
                return False
            txt, new_style = res
            self.push_history()
            self.dims[index]["text"] = txt
            self.dims[index]["style"] = new_style
            self.viewport().update()
            return True
        cur = self._dim_value(dim) if "a" in dim else None
        style = dict(self.dim_style)
        style.update(dim.get("style") or {})
        dlg = QDialog(parent or self.window())
        dlg.setWindowTitle("标注设置")
        form = QFormLayout(dlg)
        sp_val = QDoubleSpinBox(dlg)
        sp_val.setRange(0.0, 100000.0)
        sp_val.setDecimals(2)
        sp_val.setSuffix(" mm")
        if cur is not None:
            sp_val.setValue(cur)
            sp_val.setEnabled(not self.outline_locked)
            form.addRow("尺寸", sp_val)
        cb_font = QFontComboBox(dlg)
        cb_font.setCurrentFont(QFont(style.get("font") or "Microsoft YaHei"))
        form.addRow("字体", cb_font)
        formatting = TextFormatButtons(style, dlg)
        form.addRow(i18n.tr("文字格式"), formatting)
        sp_size = QSpinBox(dlg)
        sp_size.setRange(5, 96)
        sp_size.setValue(int(round(float(style.get("size") or 9))))
        form.addRow("字号", sp_size)
        color = QColor(style.get("color") or "#d84315")
        btn_color = QPushButton(color.name(), dlg)
        btn_color.setStyleSheet("background:%s;color:#ffffff;" % color.name())

        def pick_color():
            nonlocal color
            picked = choose_color(color, dlg, "标注颜色")
            if picked.isValid():
                color = picked
                btn_color.setText(color.name())
                btn_color.setStyleSheet(
                    "background:%s;color:#ffffff;" % color.name())
        btn_color.clicked.connect(pick_color)
        form.addRow("颜色", btn_color)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel, dlg)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        if self.outline_locked:
            self.push_history()
        self.dims[index]["style"] = {
            "font": cb_font.currentFont().family(),
            "size": float(sp_size.value()),
            "color": color.name(),
            **formatting.values(),
        }
        if cur is not None and abs(sp_val.value() - cur) > 1e-9:
            self.set_dimension_value(index, sp_val.value(), parent)
        self.viewport().update()
        return True

    def set_dimension_value(self, index, val, parent=None):
        """改标注数值 → 直接驱动几何（供双击编辑与自检调用）。"""
        if self.outline_locked or not (0 <= index < len(self.dims)):
            return False
        dim = self.dims[index]
        kind = dim.get("kind", "linear")
        if kind in ("radius", "diameter"):
            si = dim["a"].get("shape")
            sh = (self.shapes[si] if si is not None
                  and si < len(self.shapes) else None)
            if sh is None or sh.get("type") != "circle":
                QMessageBox.information(
                    parent or self.window(), "修改标注",
                    "该圆弧来自折线轮廓，无法通过改数值调整半径。")
                return False
            self.push_history()
            sh["r"] = max(0.5, float(val) / (2.0 if kind == "diameter" else 1.0))
            self.viewport().update()
            return True
        if kind == "aligned":
            pa = self.anchor_pt(dim["a"])
            pb = self.anchor_pt(dim["b"])
            length = math.hypot(pb[0] - pa[0], pb[1] - pa[1])
            if length < 1e-9:
                return False
            ux = (pb[0] - pa[0]) / length
            uy = (pb[1] - pa[1]) / length
            tgt = dim["b"] if dim["b"].get("shape") is not None else dim["a"]
            oth = dim["a"] if tgt is dim["b"] else dim["b"]
            if tgt.get("shape") is None or tgt.get("shape") == oth.get("shape"):
                QMessageBox.information(
                    parent or self.window(), "修改标注",
                    "对齐标注需要两个锚点分属不同图形，才能通过改数值移动。")
                return False
            delta = float(val) - length
            sign = 1.0 if tgt is dim["b"] else -1.0
            self.push_history()
            translate_shape(self.shapes[tgt["shape"]],
                            sign * ux * delta, sign * uy * delta)
            self.viewport().update()
            return True
        target = None
        if dim["b"].get("shape") is not None:
            target = dim["b"]
        elif dim["a"].get("shape") is not None:
            target = dim["a"]
        if target is None:
            QMessageBox.information(parent or self.window(), "修改标注",
                                    "两个参考点都是固定网格点，无法驱动图形。")
            return False
        other = dim["a"] if target is dim["b"] else dim["b"]
        # 直径标注（圆上两个对径点）：直接按数值设置半径
        if (self.shapes[target["shape"]].get("type") == "circle"
                and target.get("kind") == "vertex"
                and other.get("kind") == "vertex"):
            self.push_history()
            self.shapes[target["shape"]]["r"] = max(0.5, float(val) / 2.0)
            self.viewport().update()
            return True
        axis = dim.get("axis", "x")
        i = 0 if axis == "x" else 1
        t = self.anchor_pt(target)[i]
        o = self.anchor_pt(other)[i]
        side = 1.0 if t >= o else -1.0
        desired = o + side * val
        self.push_history()
        if other.get("shape") == target.get("shape"):
            if self._resize_same_shape(target, other, i, desired, o):
                self.viewport().update()
                return True
            self._history.pop()
            QMessageBox.information(
                parent or self.window(), "修改标注",
                "这两个锚点不能直接改尺寸。\n"
                "可标注顶点 / 边中点到其它图形，或圆的圆心与圆周。")
            return False
        delta = desired - t
        if abs(delta) < 1e-9:
            self._history.pop()
            return True
        self._translate_shape(target["shape"], axis, delta)
        self.viewport().update()
        return True

    def _resize_same_shape(self, target, other, axis_i, desired, ref):
        """同图形内的标注：直接改几何（矩形边 / 折线顶点 / 圆半径）。"""
        idx = target.get("shape")
        if idx is None or idx >= len(self.shapes):
            return False
        sh = self.shapes[idx]
        kind = sh.get("type")
        if kind == "circle":
            if {target.get("kind"), other.get("kind")} == {"center", "vertex"}:
                sh["r"] = max(0.5, abs(desired - ref))
                return True
            return False
        if kind == "rect":
            if target.get("kind") != "vertex":
                return False
            vi = int(target.get("idx") or 0) % 4
            if axis_i == 0:
                if vi in (0, 3):
                    sh["x0"] = desired
                else:
                    sh["x1"] = desired
            else:
                if vi in (0, 1):
                    sh["y0"] = desired
                else:
                    sh["y1"] = desired
            return True
        if kind == "poly":
            if target.get("kind") != "vertex":
                return False
            pts = sh.get("pts") or []
            vi = int(target.get("idx") or 0)
            if not (0 <= vi < len(pts)):
                return False
            px, py = pts[vi]
            pts[vi] = (desired, py) if axis_i == 0 else (px, desired)
            return True
        return False

    def _translate_shape(self, index, axis, delta):
        sh = self.shapes[index]
        translate_shape(sh, delta if axis == "x" else 0.0,
                        delta if axis == "y" else 0.0)

    # ---------- 输出 ----------
    def outline(self):
        _, _, w, h, points = normalize_hole_contours(self._closed_contours())
        return points, w, h

    # ---------- 鼠标 / 键盘 ----------
    def mousePressEvent(self, event):
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if event.button() == Qt.MouseButton.RightButton:
            self._right_press = event.position()
            self._pan_last = event.position()
            self._panning = False
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_last = event.position()
            self._panning = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        scene_pt = self.mapToScene(event.position().toPoint())
        x, y = self.to_mm(scene_pt)
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        ref = self.draft[-1] if self.draft else None
        drawing = self.tool in ("line", "rect", "circle", "move")
        x, y = self.snap_point(x, y, ref, shift, geom=drawing)
        if callable(self.coord_cb) and drawing:
            self.coord_cb(x, y)
        if self.tool == "dim":
            msg = None
            if self.placing is None and self.edit_dimension_at(scene_pt):
                msg = None
            else:
                msg = self.dim_pick(x, y)
            if msg and callable(self.status_cb):
                self.status_cb(msg)
            event.accept()
            return
        if self.tool == "text":
            raw_x, raw_y = self.to_mm(scene_pt)
            res = self.text_dialog("", dict(self.dim_style))
            if res is not None and self.add_text((raw_x, raw_y), *res):
                if callable(self.status_cb):
                    self.status_cb("已添加文字：选择模式下可拖动，双击可改字体 / 字号 / 颜色。")
            event.accept()
            return
        if self.tool == "select":
            # 命中优先级：标注文字 > 图形轮廓 > 标注线
            # 圆上常有直径标注，引线经过圆周；若标注线优先，点击圆周就无法选中圆改半径。
            dim_index = self.dim_at(scene_pt)
            dim_mode = "text"
            if dim_index is None:
                line_index = self.dim_line_at(scene_pt)
                hit = self._find_shape(x, y, self._tolerance())
                on_circle = (hit is not None
                             and self.shapes[hit[1]].get("type") == "circle")
                # 圆上的直径引线会经过圆周：此时优先选圆，方便改半径
                if line_index is not None and not on_circle:
                    dim_index = line_index
                    dim_mode = "line"
            msg = self.select_at(x, y)
            if dim_index is not None:
                # 点中标注线 / 文字：选中标注（Del 删除，按住可拖动）
                self.sel_dim = dim_index
                self.sel_shape = None
                self.sel_segment = None
                if dim_mode == "line" and "a" not in self.dims[dim_index]:
                    msg = "已选中 DXF 原有标注线。"
                else:
                    self._drag_dim = {"index": dim_index, "last": (x, y),
                                      "moved": False, "mode": dim_mode}
                    msg = ("已选中标注文字：可自由拖动文字。" if dim_mode == "text"
                           else "已选中标注线：拖动时只沿正交方向移动。")
            elif self._selection:
                self._drag = {"last": self.to_mm(scene_pt), "moved": False}
            elif not self.outline_locked:
                pos = event.position().toPoint()
                self._marquee = (pos, pos)
                msg = "向右拖动框选完整图形，向左拖动选中与框相交的图形。"
            if callable(self.status_cb):
                self.status_cb(msg)
            event.accept()
            return
        if self.tool == "move":
            msg = self.move_click(x, y)
            if callable(self.status_cb):
                self.status_cb(msg)
            event.accept()
            return
        if self.tool == "trim":
            msg = self.trim_click(x, y)
            if callable(self.status_cb):
                self.status_cb(msg)
            event.accept()
            return
        if self.tool == "line":
            if self.draft:
                p0 = self.draft[-1]
                if self.add_segment(p0, (x, y)):
                    self.draft = [(x, y)]
                    if callable(self.status_cb):
                        self.status_cb("线段已生成，可继续点击下一点。")
                else:
                    if callable(self.status_cb):
                        self.status_cb("线段：起点与终点不能重合。")
            else:
                self.draft = [(x, y)]
        elif self.tool == "rect":
            if not self.draft:
                self.draft.append((x, y))
            else:
                self.add_rect(self.draft[0][0], self.draft[0][1], x, y)
                self.draft = []
        elif self.tool == "circle":
            if not self.draft:
                self.draft.append((x, y))
            else:
                cx, cy = self.draft[0]
                self.add_circle(cx, cy, math.hypot(x - cx, y - cy))
                self.draft = []
        self.viewport().update()
        event.accept()

    def mouseMoveEvent(self, event):
        if self._right_press is not None and not self._panning:
            d = event.position() - self._right_press
            if abs(d.x()) + abs(d.y()) > 4:
                self._panning = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
        if self._panning and self._pan_last is not None:
            delta = event.position() - self._pan_last
            self._pan_last = event.position()
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - int(delta.x()))
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - int(delta.y()))
            event.accept()
            return
        x, y = self.to_mm(self.mapToScene(event.position().toPoint()))
        if (self.tool == "dim" and self.placing is not None
                and self._update_placing(x, y)):
            self.viewport().update()
            super().mouseMoveEvent(event)
            return
        if self._drag_dim is not None and self.tool == "select":
            index = self._drag_dim["index"]
            if 0 <= index < len(self.dims):
                last = self._drag_dim["last"]
                dx, dy = x - last[0], y - last[1]
                if abs(dx) > 1e-9 or abs(dy) > 1e-9:
                    if not self._drag_dim["moved"]:
                        self.push_history()
                        self._drag_dim["moved"] = True
                    dim = self.dims[index]
                    if self._drag_dim.get("mode") == "text":
                        # 数字独立移动：只改文字偏移，不动标注线
                        toff = dim.get("text_off") or (0.0, 0.0)
                        dim["text_off"] = (toff[0] + dx, toff[1] + dy)
                    else:
                        self._drag_dim_line(dim, dx, dy)
                    self._drag_dim["last"] = (x, y)
                    self.viewport().update()
            event.accept()
            return
        if self._marquee is not None:
            self._marquee = (self._marquee[0], event.position().toPoint())
            self.viewport().update()
            event.accept()
            return
        if self._drag is not None and self.tool == "select":
            if self._selection:
                last = self._drag["last"]
                dx, dy = x - last[0], y - last[1]
                if abs(dx) > 1e-9 or abs(dy) > 1e-9:
                    if not self._drag["moved"]:
                        self.push_history()
                        self._drag["moved"] = True
                    self._translate_selection(dx, dy)
                    self._drag["last"] = (x, y)
                    if callable(self.coord_cb):
                        cx, cy = self._group_center(self.shapes[i] for i in self._selection)
                        self.coord_cb(cx, cy)
                    self.viewport().update()
            event.accept()
            return
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        ref = self.draft[-1] if self.draft else None
        drawing = self.tool in ("line", "rect", "circle", "move")
        self.hover = self.snap_point(x, y, ref, shift, geom=drawing)
        # 标注模式：靠近可捕捉锚点时高亮提示
        if self.tool == "dim":
            near = self.anchors_at(x, y)
            self.hover_anchor = near if near.get("shape") is not None else None
        else:
            self.hover_anchor = None
        self.viewport().update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.hover = None
        self.snap_pt = None
        self.hover_anchor = None
        self.viewport().update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._marquee is not None:
                self._finish_marquee(event.position().toPoint())
                event.accept()
                return
            if self._drag and not self._drag["moved"] and len(self._selection) > 1:
                # 按住拖动时保留整组，单击松开时切回单图形编辑。
                self.sel_shape = None
                msg = self.select_at(*self._drag["last"])
                if callable(self.status_cb):
                    self.status_cb(msg)
            self._drag = None
            self._drag_dim = None
        if event.button() in (Qt.MouseButton.RightButton,
                              Qt.MouseButton.MiddleButton):
            moved = self._panning
            self._panning = False
            self._pan_last = None
            self._right_press = None
            self._sync_cursor()
            if not moved and event.button() == Qt.MouseButton.RightButton:
                self.cancel_draft()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        # 双击标注文字：改尺寸 / 字体 / 字号 / 颜色（任意工具下都生效）
        scene_pt = self.mapToScene(event.position().toPoint())
        index = self.dim_at(scene_pt)
        if index is not None:
            self.edit_dimension(index)
            event.accept()
            return
        if self.tool == "line":
            self.draft = []
            if callable(self.status_cb):
                self.status_cb("直线已结束。")
            self.viewport().update()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            # ESC 进入选择模式（结束当前绘制，不清图形）
            msg = self.escape()
            if callable(self.status_cb):
                self.status_cb(msg)
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            msg = self.delete_selected()
            if callable(self.status_cb):
                self.status_cb(msg)
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.tool == "line" and self.draft:
                self.draft = []
                self.viewport().update()
                if callable(self.status_cb):
                    self.status_cb("直线已结束。")
                return
            if callable(self.enter_cb):
                self.enter_cb()
                return
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if not delta:
            super().wheelEvent(event)
            return
        self.scale(1.15 if delta > 0 else 1 / 1.15, 1.15 if delta > 0 else 1 / 1.15)
        event.accept()

    def _sync_cursor(self):
        if self.tool in ("select", "trim"):
            self.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self.setCursor(Qt.CursorShape.CrossCursor)

    def showEvent(self, event):
        super().showEvent(event)
        if self._fitted:
            return
        self._fitted = True
        box = self._all_bbox()
        if box is None:
            self.fitInView(QRectF(-150, -150, 300, 300),
                           Qt.AspectRatioMode.KeepAspectRatio)
        else:
            cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
            if self.shapes and not self.outline_locked:
                # 编辑已有图形：先把图形中心移到原点，再按真实视口适应；
                # 这样既保持“居中显示”，又不会因为构造期视口未布局而缩放过度。
                self._translate_all(-cx, -cy)
                cx, cy = 0.0, 0.0
            # 留出更宽的边距，避免小孔被放大到失真
            half = max(box[2] - box[0], box[3] - box[1]) / 2.0 * 1.8 + 30.0
            half = max(half, 60.0)
            self.fitInView(QRectF(cx - half, -cy - half, 2 * half, 2 * half),
                           Qt.AspectRatioMode.KeepAspectRatio)
        self.viewport().update()

    # ---------- 绘制 ----------
    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)
        left = math.floor(rect.left() / GRID_MM) * GRID_MM
        top = math.floor(rect.top() / GRID_MM) * GRID_MM
        pen = QPen(QColor("#eceff1"), 0)
        painter.setPen(pen)
        x = left
        while x <= rect.right():
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += GRID_MM
        y = top
        while y <= rect.bottom():
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += GRID_MM
        painter.setPen(QPen(QColor("#b0bec5"), 0))
        painter.drawLine(QPointF(0, rect.top()), QPointF(0, rect.bottom()))
        painter.drawLine(QPointF(rect.left(), 0), QPointF(rect.right(), 0))

    def _draw_info_text(self, painter, text, scene_pt):
        fm = painter.fontMetrics()
        tw, th = fm.horizontalAdvance(text) + 8, fm.height() + 4
        box = QRectF(scene_pt.x() + 8, scene_pt.y() - th - 6, tw, th)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(255, 255, 255, 235)))
        painter.drawRect(box)
        painter.setPen(QPen(QColor("#ef6c00")))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def _dim_arrow(self, painter, tip, back, size=4.0):
        """在 tip 处画箭头，back 为箭头尾部方向点（mm 坐标）。"""
        ang = math.atan2(tip[1] - back[1], tip[0] - back[0])
        for delta in (math.radians(22), -math.radians(22)):
            p = (tip[0] - size * math.cos(ang + delta),
                 tip[1] - size * math.sin(ang + delta))
            painter.drawLine(self.to_scene(*tip), self.to_scene(*p))

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        painter.setFont(QFont("Microsoft YaHei", 9))
        # 图形
        for si, sh in enumerate(self.shapes):
            selected = si in self._selection
            color = QColor("#e65100") if selected else QColor("#1565c0")
            pts = shape_outline(sh)
            if pts:
                poly = QPolygonF([self.to_scene(x, y) for x, y in pts])
                painter.setPen(QPen(color, 1.4 if selected else 0))
                painter.setBrush(QBrush(QColor(21, 101, 192, 26)))
                painter.drawPolygon(poly)
            else:
                pts = sh.get("pts") or []
                painter.setPen(QPen(color, 1.4 if selected else 0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                for i in range(len(pts) - 1):
                    painter.drawLine(self.to_scene(*pts[i]),
                                     self.to_scene(*pts[i + 1]))
            if sh.get("type") == "circle":
                # 圆显示圆心
                c = self.to_scene(sh["cx"], sh["cy"])
                painter.setPen(QPen(QColor("#1565c0"), 0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawLine(QPointF(c.x() - 4, c.y()), QPointF(c.x() + 4, c.y()))
                painter.drawLine(QPointF(c.x(), c.y() - 4), QPointF(c.x(), c.y() + 4))
                painter.drawEllipse(c, 1.6, 1.6)
        if self._marquee is not None:
            start, end = self._marquee
            crossing = end.x() < start.x()
            color = QColor("#159267" if crossing else "#1976d2")
            style = Qt.PenStyle.DashLine if crossing else Qt.PenStyle.SolidLine
            painter.setPen(QPen(color, 0, style))
            color.setAlpha(40)
            painter.setBrush(color)
            painter.drawRect(QRectF(self.mapToScene(start), self.mapToScene(end)).normalized())
        # 草稿 / 动态预览
        if self.draft and self.hover:
            pen = QPen(QColor("#ef6c00"), 0, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self.tool == "move" and self._selection:
                x0, y0 = self.draft[0]
                dx, dy = self.hover[0] - x0, self.hover[1] - y0
                for i in self._selection:
                    pts, closed = shape_points(self.shapes[i])
                    poly = QPolygonF([self.to_scene(x + dx, y + dy) for x, y in pts])
                    if closed:
                        painter.drawPolygon(poly)
                    else:
                        painter.drawPolyline(poly)
                painter.drawLine(self.to_scene(x0, y0), self.to_scene(*self.hover))
                self._draw_info_text(painter, "ΔX %.2f  ΔY %.2f" % (dx, dy),
                                     self.to_scene(*self.hover))
            elif self.tool == "rect":
                x0, y0 = self.draft[0]
                x1, y1 = self.hover
                painter.setBrush(QBrush(QColor(239, 108, 0, 34)))
                painter.drawRect(QRectF(min(x0, x1), -max(y0, y1),
                                        abs(x1 - x0), abs(y1 - y0)))
                self._draw_info_text(
                    painter, "%.1f × %.1f" % (abs(x1 - x0), abs(y1 - y0)),
                    self.to_scene(x1, y1))
            elif self.tool == "circle":
                cx, cy = self.draft[0]
                r = math.hypot(self.hover[0] - cx, self.hover[1] - cy)
                painter.setBrush(QBrush(QColor(239, 108, 0, 34)))
                painter.drawEllipse(self.to_scene(cx, cy), r, r)
                self._draw_info_text(painter, "R%.1f" % r,
                                     self.to_scene(cx + r, cy))
            else:
                pts = list(self.draft) + [self.hover]
                for i in range(len(pts) - 1):
                    painter.drawLine(self.to_scene(*pts[i]),
                                     self.to_scene(*pts[i + 1]))
        # 捕捉标记
        if self.snap_pt and self.tool in ("line", "rect", "circle", "move"):
            p = self.to_scene(*self.snap_pt)
            painter.setPen(QPen(QColor("#00acc1"), 0, Qt.PenStyle.DashLine))
            for source in self.snap_guides:
                painter.drawLine(self.to_scene(*source), p)
            painter.setPen(QPen(QColor("#00acc1"), 0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(p.x() - 3, p.y() - 3, 6, 6))
        # 选中的基准线（修剪用）——坐标实时取自图形，移动后不会留残影
        seg = self.sel_segment_pts()
        if seg is not None:
            a, b = seg
            painter.setPen(QPen(QColor("#f57c00"), 1.6))
            painter.drawLine(self.to_scene(*a), self.to_scene(*b))
        # 标注
        self._dim_rects = []
        for index, dim in enumerate(self.dims):
            style = dim.get("style") or {}
            dcolor = QColor(style.get("color")
                            or self.dim_style.get("color") or "#d84315")
            dim_font = QFont(style.get("font")
                             or self.dim_style.get("font") or "Microsoft YaHei")
            apply_text_format(dim_font, {**self.dim_style, **style})
            dim_font.setPointSizeF(float(style.get("size")
                                        or self.dim_style.get("size") or 9))
            la, lb, ext, text_pt = self.dim_layout(dim)
            picked = (index == self.sel_dim)
            width = 1.6 if picked else 0
            kind = dim.get("kind", "linear")
            if kind == "text":
                # 多行文字：没有线 / 箭头，按样式逐行居中绘制，可拖动可双击修改
                toff = dim.get("text_off") or (0.0, 0.0)
                base = self.to_scene(text_pt[0] + toff[0],
                                     text_pt[1] + toff[1])
                lines = self.dim_text(dim).split("\n") or [""]
                painter.setFont(dim_font)
                fm = painter.fontMetrics()
                line_h = fm.height()
                tw = max([fm.horizontalAdvance(s) for s in lines] + [0]) + 8
                th = line_h * len(lines) + 4
                box = QRectF(base.x() - tw / 2.0, base.y() - th / 2.0, tw, th)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(QColor(255, 245, 157, 60)) if picked
                                 else Qt.BrushStyle.NoBrush)
                painter.drawRect(box)
                painter.setPen(QPen(dcolor))
                for i, line in enumerate(lines):
                    painter.drawText(
                        QRectF(box.x(), box.y() + 2 + i * line_h, tw, line_h),
                        Qt.AlignmentFlag.AlignCenter, line)
                self._dim_rects.append((box, index))
                continue
            # 延长线（细线）：指示锚点到标注线的偏移关系
            painter.setPen(QPen(dcolor, 0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for p0, p1 in ext:
                painter.drawLine(self.to_scene(*p0), self.to_scene(*p1))
            # 标注线
            painter.setPen(QPen(dcolor, width))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(self.to_scene(*la), self.to_scene(*lb))
            if kind in ("radius", "diameter"):
                self._dim_arrow(painter, lb, la)
                if kind == "diameter":
                    self._dim_arrow(painter, la, lb)
            else:
                ang = math.atan2(lb[1] - la[1], lb[0] - la[0])
                nx, ny = -math.sin(ang), math.cos(ang)
                for p in (la, lb):
                    painter.drawLine(
                        self.to_scene(p[0] - nx * 3.0, p[1] - ny * 3.0),
                        self.to_scene(p[0] + nx * 3.0, p[1] + ny * 3.0))
            toff = dim.get("text_off") or (0.0, 0.0)
            mid = self.to_scene(text_pt[0] + toff[0], text_pt[1] + toff[1])
            text = self.dim_text(dim)
            painter.setFont(dim_font)
            fm = painter.fontMetrics()
            tw, th = fm.horizontalAdvance(text) + 8, fm.height() + 4
            box = QRectF(mid.x() - tw / 2.0, mid.y() - th / 2.0, tw, th)
            # 透明底：不铺白底，选中时只加一层很淡的高亮
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor(255, 245, 157, 60)) if picked
                             else Qt.BrushStyle.NoBrush)
            painter.drawRect(box)
            painter.setPen(QPen(dcolor))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
            self._dim_rects.append((box, index))
        painter.setFont(QFont("Microsoft YaHei", 9))
        # 标注模式：高亮所有可捕捉锚点，最近的一个放大
        if self.tool == "dim":
            for sh in self.shapes:
                for kind, idx in shape_anchors(sh):
                    if not self._anchor_allowed(kind):
                        continue
                    p = shape_anchor_point(sh, kind, idx)
                    if p is None:
                        continue
                    painter.setPen(QPen(QColor("#42a5f5"), 0))
                    painter.setBrush(QBrush(QColor(66, 165, 245, 70)))
                    painter.drawEllipse(self.to_scene(*p), 2.6, 2.6)
            if self.hover_anchor:
                p = self.hover_anchor["pt"]
                painter.setPen(QPen(QColor("#ef6c00"), 1.6))
                painter.setBrush(QBrush(QColor("#ffcc80")))
                painter.drawEllipse(self.to_scene(*p), 5.5, 5.5)
        # 标注时的第一个锚点
        if self.pending is not None:
            p = self.pending["pt"]
            painter.setPen(QPen(QColor("#d84315"), 0))
            painter.setBrush(QBrush(QColor("#ffcc80")))
            painter.drawEllipse(self.to_scene(*p), 4, 4)


class CustomHoleDialog(QDialog):
    """绘制 / 命名自定义孔，并保存为可复用模板。"""

    def __init__(self, store, parent=None, name="", points=None, dims=None,
                 kind="custom", shape_id=None, save_template=True,
                 title="绘制自定义孔", name_label="孔名称", *, outline_target="hole"):
        super().__init__(parent)
        self.drawing = outline_target == "drawing"
        self.store = store
        self.result_name = ""
        self.result_points = []
        self.result_w = 0.0
        self.result_h = 0.0
        self.result_dims = []
        self.shape_kind = kind or "custom"
        outline_locked = self.shape_kind == "imported"
        self.shape_id = shape_id
        # 柜内布局的「手动绘制」复用同一个绘图对话框，但不写入自定义孔模板库
        self.save_template = bool(save_template)
        self.setWindowTitle("查看与标注 DXF 孔" if outline_locked else title)
        self.setMinimumSize(1180, 720)

        self.canvas = CustomHoleCanvas(self)
        self.canvas.outline_locked = outline_locked
        self.canvas.keep_all_contours = self.save_template or outline_locked
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet(
            "color:%s;padding:2px;" % theme.palette(theme.current())["sub"])
        self.canvas.status_cb = self.lbl_status.setText
        self.canvas.coord_cb = self._on_coord
        self.canvas.sel_changed_cb = self._sync_inputs
        self.canvas.tool_changed_cb = self._on_tool_changed
        self.canvas.enter_cb = self._apply_main

        # 第一行：绘制 / 选择 / 标注 / 修剪（每个指令独立图标）
        bar = QHBoxLayout()
        self.tool_group = QButtonGroup(self)
        self.tool_group.setExclusive(True)
        self.tool_btns = {}
        tools = (
            ("select", "选择", "选择：从空白处向右框选完整图形，向左框选相交图形；"
                               "选中直线段可改起终点坐标"),
            ("move", "移动", "先选中线段或图形，再依次点击移动起点和终点"),
            ("line", "直线", "直线：每次点击生成一段独立线段；回车 / 双击结束"),
            ("circle", "圆", "圆：先点圆心，再点圆周（可输入半径）"),
            ("rect", "方块", "方块：两次点击确定对角点（可输入起点 / 终点）"),
            ("text", "文字", "文字：点击画布落点后输入多行文字；双击文字可改字体 / 字号 / 颜色"),
            ("trim", "修剪", "修剪（剪刀）：点要删除的一侧，"
                             "以选中线为基准剪掉相交线段（只生效一次）"),
            ("dim", "标注", "标注：自动识别端点 / 圆心 / 圆周；选择线性 / 对齐 / "
                             "半径 / 直径，点两点后拖动鼠标定位置，双击数字改值"),
        )
        for key, label, tip in tools:
            btn = _tool_btn(key, label, tip)
            self.tool_group.addButton(btn)
            self.tool_btns[key] = btn
            bar.addWidget(btn)
        bar.addSpacing(8)
        bar.addWidget(QLabel("标注类型"))
        self.cb_dim_type = QComboBox()
        for key, label in DIM_TYPES:
            self.cb_dim_type.addItem(label, key)
        self.cb_dim_type.setToolTip(
            "标注类型：线性（只标 X 或 Y）/ 对齐（两点直线距离）/ "
            "半径（任意圆弧）/ 直径（纯圆）；捕捉自动识别")
        self.cb_dim_type.setMinimumWidth(96)
        bar.addWidget(self.cb_dim_type)
        self.btn_dim_style = _op_btn("dim", "标注样式", "设置标注的颜色 / 字体 / 字号",
                                     text_only=True)
        bar.addWidget(self.btn_dim_style)
        bar.addStretch(1)

        # 正交 / X 对齐 / Y 对齐（画线约束）
        self.btn_ortho = _op_btn("ortho", "正交", "正交模式：只能画横线或竖线")
        self.btn_align_x = _op_btn("align_x", "X 对齐",
                                   "X 对齐：下一点与上一点保持相同的 X（竖线）")
        self.btn_align_y = _op_btn("align_y", "Y 对齐",
                                   "Y 对齐：下一点与上一点保持相同的 Y（横线）")
        for btn in (self.btn_ortho, self.btn_align_x, self.btn_align_y):
            btn.setCheckable(True)
            bar.addWidget(btn)

        # 第二行：编辑操作（撤销 / 闭合 / 适应 / 删除 / 旋转 / 镜像 / 导入）
        ops = QHBoxLayout()
        self.btn_undo = _op_btn("undo", "撤销", "撤销上一步（响应设置里的撤销快捷键）")
        self.btn_copy = _op_btn("copy", "复制", "复制选中的线段或图形（Ctrl+C）")
        self.btn_paste = _op_btn("paste", "粘贴", "粘贴图形副本（Ctrl+V）")
        self.btn_copy.clicked.connect(lambda: self._clipboard_action(False))
        self.btn_paste.clicked.connect(lambda: self._clipboard_action(True))
        self.btn_close = _op_btn("close", "闭合线段",
                                 "把当前折线 / 选中的开口线与重叠线段合并成轮廓")
        if self.drawing:
            self.btn_close.hide()
        self.btn_fit = _op_btn("fit", "适应", "把图形中心移到坐标原点并铺满视图")
        self.btn_delete = _op_btn("trash", "删除", "删除选中的图形（Del）")
        self.btn_rotate = _op_btn("rotate", "旋转", "选中图形后输入角度旋转")
        self.btn_mirror_h = _op_btn("mirror_x", "水平镜像",
                                    "水平镜像：以 X 轴为基准上下翻转（可保留原图形）")
        self.btn_mirror_v = _op_btn("mirror_y", "垂直镜像",
                                    "垂直镜像：以 Y 轴为基准左右翻转（可保留原图形）")
        self.btn_import = _op_btn("import", "导入 DXF", "导入已有 DXF 图形")
        self.btn_import_gallery = _op_btn("gallery", "从图库导入",
                                          "从本地图库选择 DXF 图形")
        for wgt in (self.btn_undo, self.btn_copy, self.btn_paste, self.btn_close, self.btn_fit, self.btn_delete,
                    self.btn_rotate, self.btn_mirror_h, self.btn_mirror_v,
                    self.btn_import, self.btn_import_gallery):
            ops.addWidget(wgt)
        ops.addStretch(1)

        # 第三行：按当前工具显示参数（移动 / 起点角度长度 / 起点终点 / 圆心半径）
        # 固定高度容器：未选中图形时内容为空，但区域始终占位，避免界面框跳动
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.sp_x = self._spin(-100000.0, 100000.0)
        self.sp_y = self._spin(-100000.0, 100000.0)
        self.sp_w = self._spin(0.0, 100000.0, 10.0)
        self.sp_h = self._spin(0.0, 100000.0, 10.0)
        self.sp_r = self._spin(0.0, 100000.0, 10.0)
        self.sp_x1 = self._spin(-100000.0, 100000.0)
        self.sp_y1 = self._spin(-100000.0, 100000.0)
        self.sp_x2 = self._spin(-100000.0, 100000.0)
        self.sp_y2 = self._spin(-100000.0, 100000.0)
        self.sp_angle = self._spin(0.0, 360.0, 15.0)
        self.sp_angle.setSuffix(" °")
        self.sp_len = self._spin(0.0, 100000.0, 10.0)
        self.lbl_w = QLabel("宽")
        self.lbl_h = QLabel("高")
        self.lbl_r = QLabel("半径")
        self.lbl_x1 = QLabel("X1")
        self.lbl_y1 = QLabel("Y1")
        self.lbl_x2 = QLabel("X2")
        self.lbl_y2 = QLabel("Y2")
        self.lbl_x = QLabel("X")
        self.lbl_y = QLabel("Y")
        self.lbl_angle = QLabel("角度")
        self.lbl_len = QLabel("长度")

        self.lbl_move = QLabel("移动")
        self.lbl_move.setStyleSheet(
            "color:%s;font-weight:bold;" % theme.icon_fg())
        row.addWidget(self.lbl_move)
        row.addWidget(self.lbl_x)
        row.addWidget(self.sp_x)
        row.addWidget(self.lbl_y)
        row.addWidget(self.sp_y)
        row.addWidget(self.lbl_angle)
        row.addWidget(self.sp_angle)
        row.addWidget(self.lbl_len)
        row.addWidget(self.sp_len)
        self.btn_apply = QPushButton("移动")
        self.btn_apply.setToolTip("按输入的起点 / 尺寸生成图形；选择模式下只移动 X / Y")
        self._apply_default_index = row.count()
        row.addWidget(self.btn_apply)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        self.sep_set = sep
        row.addWidget(sep)

        self.lbl_set = QLabel("图形设定")
        self.lbl_set.setStyleSheet(
            "color:%s;font-weight:bold;" % theme.icon_fg())
        row.addWidget(self.lbl_set)
        for wgt in (self.lbl_w, self.sp_w, self.lbl_h, self.sp_h,
                    self.lbl_r, self.sp_r,
                    self.lbl_x1, self.sp_x1, self.lbl_y1, self.sp_y1,
                    self.lbl_x2, self.sp_x2, self.lbl_y2, self.sp_y2):
            row.addWidget(wgt)
        self.btn_resize = QPushButton("设定")
        self.btn_resize.setToolTip("设定：修改宽 / 高 / 半径，或线段的起终点坐标")
        row.addWidget(self.btn_resize)
        row.addStretch(1)

        self.param_row = QWidget()
        self.param_row.setLayout(row)
        self.param_row.setFixedHeight(36)

        form = QFormLayout()
        self.ed_name = QLineEdit(name)
        self.ed_name.setPlaceholderText("例如：继电器外形" if name_label == "零部件名称" else "例如：L 形散热孔")
        form.addRow(name_label + ":", self.ed_name)
        tip = QLabel("直线 / 圆 / 方块：各自图标绘制，拖拽时有动态预览，"
                     "也可在坐标行输入精确数值后点「移动 / 绘制」。\n"
                     "直线每次点击生成一段独立线段，双击结束；"
                     "可开「正交」或「X / Y 对齐」只画横线 / 竖线。\n"
                     "选择：点中图形后输入 X / Y 移动；「图形设定」改尺寸；"
                     "选中直线段可直接改起点、终点坐标。\n"
                     "标注：捕捉自动识别（端点 / 圆心 / 圆周 / 孔位中心），"
                     "选择线性 / 对齐 / 半径 / 直径后点两点，再拖动鼠标定位置；"
                     "双击数字改值即可驱动图形；选择模式下可拖标注线（正交）或数字（自由）。\n"
                     "修剪：先用「选择」点一条线，再点剪刀，点击要删除的一侧；"
                     "剪完自动回到选择模式。\n"
                     "镜像以坐标轴为基准：水平镜像 = X 轴，垂直镜像 = Y 轴。")
        tip.setStyleSheet("color:palette(mid);")
        tip.setWordWrap(True)
        form.addRow(tip)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        if not outline_locked:
            btns.button(QDialogButtonBox.StandardButton.Ok).setProperty(
                "drawingActionTone", "generate")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        for b in btns.buttons():
            b.setAutoDefault(False)
            b.setDefault(False)
        root = QVBoxLayout(self)
        root.addLayout(bar)
        root.addLayout(ops)
        root.addWidget(self.param_row)
        root.addWidget(self.canvas, 1)
        root.addWidget(self.lbl_status)
        root.addLayout(form)
        if not outline_locked and not self.drawing:
            closure_tip = QLabel(i18n.tr({
                "hole": "线段绘制完成后，需闭合线段才可打孔。",
                "layout": "线段绘制完成后，需闭合线段才可生成图形。",
                "3d": "线段绘制完成后，需闭合线段才可生成三维。",
            }[outline_target]))
            closure_tip.setObjectName("outlineClosureHint")
            closure_tip.setWordWrap(True)
            theme.set_text_tone(closure_tip, "error")
            root.addWidget(closure_tip)
        root.addWidget(btns)

        self.btn_undo.clicked.connect(self._undo)
        self.btn_close.clicked.connect(self._close_polyline)
        self.btn_fit.clicked.connect(self._fit)
        self.btn_delete.clicked.connect(self._delete_selected)
        self.btn_rotate.clicked.connect(self._rotate)
        self.btn_mirror_h.clicked.connect(lambda: self._mirror("x"))
        self.btn_mirror_v.clicked.connect(lambda: self._mirror("y"))
        self.btn_import.clicked.connect(lambda: self._import_dxf())
        self.btn_import_gallery.clicked.connect(self._import_dxf_from_gallery)
        self.btn_apply.clicked.connect(self._apply_main)
        self.btn_resize.clicked.connect(self._resize_selected)
        self.cb_dim_type.currentIndexChanged.connect(self._on_dim_type)
        for btn, mode in ((self.btn_ortho, "ortho"),
                          (self.btn_align_x, "x"),
                          (self.btn_align_y, "y")):
            btn.clicked.connect(lambda _c=False, m=mode: self._set_align(m))
        self.tool_group.buttonClicked.connect(
            lambda b: self._set_tool(next(k for k, v in self.tool_btns.items()
                                          if v is b)))

        # 撤销：沿用设定里的快捷键
        self.undo_key = ""
        try:
            from PySide6.QtCore import QSettings
            self.undo_key = str(QSettings().value("shortcuts/undo", "Ctrl+Z") or "")
        except Exception:
            self.undo_key = "Ctrl+Z"
        if self.undo_key:
            seq = QKeySequence(self.undo_key)
            if not seq.isEmpty():
                sc = QShortcut(seq, self)
                sc.setContext(Qt.ShortcutContext.WindowShortcut)
                sc.activated.connect(self._undo)
                self.btn_undo.setToolTip("撤销（%s）" % self.undo_key)
        del_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self)
        del_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        del_shortcut.activated.connect(self._delete_selected)
        # ESC：无论在画布还是输入框里，都退出标注 / 绘制模式并清除选中
        esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        esc_shortcut.activated.connect(self._on_escape)

        # 坐标输入框里按回车 = 执行（不再触发「确定」）
        self._spins = [self.sp_x, self.sp_y, self.sp_w, self.sp_h, self.sp_r,
                       self.sp_x1, self.sp_y1, self.sp_x2, self.sp_y2,
                       self.sp_angle, self.sp_len]
        for sp in self._spins:
            sp.installEventFilter(self)
        self.btn_dim_style.clicked.connect(self._dim_style_dialog)

        if outline_locked:
            for key in ("move", "line", "circle", "rect", "trim"):
                self.tool_btns[key].hide()
            for button in (self.btn_copy, self.btn_paste, self.btn_ortho, self.btn_align_x, self.btn_align_y,
                           self.btn_close, self.btn_rotate, self.btn_mirror_h,
                           self.btn_mirror_v, self.btn_import, self.btn_import_gallery):
                button.hide()
            self.param_row.hide()
            self.ed_name.setReadOnly(True)
            self.tool_btns["select"].setToolTip("选择并移动已有标注")
            self.tool_btns["dim"].setToolTip("添加尺寸标注")
            self.btn_fit.setToolTip("适应窗口")
            self.btn_delete.setToolTip("删除选中的标注（Del）")
            tip.setText("DXF 轮廓和尺寸已锁定。可添加尺寸与文字标注，"
                        "拖动标注调整位置，双击标注可修改文字样式。")
        rings = hole_contours(points)
        if rings:
            self.canvas.shapes.extend({"type": "poly",
                                       "pts": [(p[0], p[1]) for p in ring],
                                       "closed": True}
                                      for ring in rings)
            self.canvas.viewport().update()
        if dims:
            self.canvas.dims = copy.deepcopy(list(dims))
            if outline_locked:
                for dim in self.canvas.dims:
                    if dim.get("kind") == "text":
                        dim["pt"] = dim.get("text_pt") or dim.get("la") or (0.0, 0.0)

        if rings:
            # 不在构造期 fit_view：此时视图还没布局，缩放会算错；
            # 交给 showEvent 按真实视口做一次「适应」，保证编辑时比例正常。
            self._set_tool("select")
        else:
            self._set_tool("line")
        self._sync_inputs()

    # ---------- 输入行 ----------
    def _spin(self, minimum, maximum, step=1.0):
        sp = QDoubleSpinBox(self)
        sp.setRange(minimum, maximum)
        sp.setDecimals(2)
        sp.setSingleStep(step)
        sp.setSuffix(" mm")
        sp.setMinimumWidth(84)
        return sp

    def apply_ui_theme(self):
        """主题切换时立即刷新对话框内按钮 / 标签样式。"""
        css = theme.border_qss()
        for btn in self.findChildren(QToolButton):
            if btn.property("themedBorder"):
                btn.setStyleSheet(css + theme.drawing_action_qss("QToolButton", "close")
                                  if btn is self.btn_close else css)
            kind = btn.property("handDrawIcon")
            if kind:
                btn.setIcon(_tool_icon(kind))
        sub = theme.palette(theme.current())["sub"]
        self.lbl_status.setStyleSheet("color:%s;padding:2px;" % sub)
        for lbl in (getattr(self, "lbl_move", None), getattr(self, "lbl_set", None)):
            if lbl is not None:
                lbl.setStyleSheet("color:%s;font-weight:bold;" % theme.icon_fg())
        theme.repolish_all(self)

    def _on_coord(self, x, y):
        for sp, val in ((self.sp_x, x), (self.sp_y, y)):
            sp.blockSignals(True)
            sp.setValue(val)
            sp.blockSignals(False)

    def _sync_inputs(self):
        tool = self.canvas.tool
        sel = self.canvas.selected_shape()
        sel_type = (sel or {}).get("type")
        ends = self.canvas.selected_line_ends() if tool == "select" else None

        # 参数区固定高度占位：未选中图形时整行没有内容（子控件全部隐藏），
        # 只保留空位；选中图形或绘图工具下才显示对应参数，避免界面框跳动
        draw_tool = tool in ("line", "circle", "rect")
        draw_outline = tool in ("circle", "rect")
        tone = "generate" if draw_outline else None
        if self.btn_apply.property("drawingActionTone") != tone:
            row = self.param_row.layout()
            row.removeWidget(self.btn_apply)
            index = row.indexOf(self.sp_y2) + 1 if draw_outline else self._apply_default_index
            row.insertWidget(index, self.btn_apply)
            self.btn_apply.setProperty("drawingActionTone", tone)
            theme.repolish(self.btn_apply)
        selected = tool == "select" and sel is not None
        show_move = draw_tool or selected
        for wgt in (self.lbl_move, self.lbl_x, self.sp_x,
                    self.lbl_y, self.sp_y, self.btn_apply):
            wgt.setVisible(show_move)
        show_angle = tool == "line"
        for wgt in (self.lbl_angle, self.sp_angle, self.lbl_len, self.sp_len):
            wgt.setVisible(show_angle)

        if tool == "line":
            self.lbl_move.setText("起始点")
            self.lbl_x.setText("X")
            self.lbl_y.setText("Y")
            self.btn_apply.setText("画线")
        elif tool == "circle":
            self.lbl_move.setText("圆心")
            self.lbl_x.setText("X")
            self.lbl_y.setText("Y")
            self.btn_apply.setText("画圆")
        elif tool == "rect":
            self.lbl_move.setText("起点")
            self.lbl_x.setText("X")
            self.lbl_y.setText("Y")
            self.btn_apply.setText("画方块")
        else:
            self.lbl_move.setText("移动")
            self.lbl_x.setText("X")
            self.lbl_y.setText("Y")
            self.btn_apply.setText("移动")

        # 图形设定区同样固定占位：只在需要时显示对应参数，其余隐藏
        show_rect = tool == "select" and sel_type == "rect"
        show_circle = tool == "circle" or (
            tool == "select" and sel_type == "circle")
        show_line = ends is not None
        show_end = tool == "rect"
        if tool == "circle":
            self.lbl_set.setText("半径")
        elif tool == "rect":
            self.lbl_set.setText("终点")
        else:
            self.lbl_set.setText("图形设定")
        for wgt in (self.lbl_w, self.sp_w, self.lbl_h, self.sp_h):
            wgt.setVisible(show_rect)
        for wgt in (self.lbl_r, self.sp_r):
            wgt.setVisible(show_circle)
        self.lbl_x1.setText("X1")
        self.lbl_y1.setText("Y1")
        self.lbl_x2.setText("X" if show_end else "X2")
        self.lbl_y2.setText("Y" if show_end else "Y2")
        for wgt in (self.lbl_x1, self.sp_x1, self.lbl_y1, self.sp_y1):
            wgt.setVisible(show_line)
        for wgt in (self.lbl_x2, self.sp_x2, self.lbl_y2, self.sp_y2):
            wgt.setVisible(show_line or show_end)
        show_set = show_rect or show_circle or show_line or show_end
        self.sep_set.setVisible(show_set)
        self.lbl_set.setVisible(show_set)
        self.btn_resize.setVisible(selected)

        if selected:
            cx, cy = shape_center(sel)
            self._on_coord(cx, cy)
            bb = shape_bbox(sel)
            if sel_type == "rect" and bb is not None:
                self.sp_w.setValue(bb[2] - bb[0])
                self.sp_h.setValue(bb[3] - bb[1])
            if sel_type == "circle":
                self.sp_r.setValue(float(sel.get("r") or 0))
        if ends is not None:
            (x1, y1), (x2, y2) = ends
            for sp, val in ((self.sp_x1, x1), (self.sp_y1, y1),
                            (self.sp_x2, x2), (self.sp_y2, y2)):
                sp.blockSignals(True)
                sp.setValue(val)
                sp.blockSignals(False)

    def _apply_main(self):
        """「移动 / 画线 / 画圆 / 画方块」按钮：按当前工具执行。"""
        if self.canvas.outline_locked:
            return
        tool = self.canvas.tool
        if tool == "select":
            if self.canvas.selected_shape() is None:
                msg = "移动：请先在画布上选中一个图形。"
            else:
                msg = self.canvas.move_selected_to(self.sp_x.value(),
                                                   self.sp_y.value())
        elif tool == "line":
            start = (self.canvas.draft[-1] if self.canvas.draft
                     else (self.sp_x.value(), self.sp_y.value()))
            deg = self.sp_angle.value()
            length = self.sp_len.value()
            if length <= 1e-9:
                self.canvas.draft = [start]
                msg = "已设置起点，可输入长度或直接点下一点。"
            else:
                rad = math.radians(deg)
                end = (start[0] + length * math.cos(rad),
                       start[1] + length * math.sin(rad))
                if self.canvas.add_segment(start, end):
                    self.canvas.draft = [end]
                    msg = "线段已生成：起点 (%.2f, %.2f)，角度 %.1f°，长度 %.2f" % (
                        start[0], start[1], deg, length)
                else:
                    msg = "线段：长度过小，未生成。"
        elif tool == "circle":
            r = self.sp_r.value()
            msg = self.canvas.apply_coords(self.sp_x.value(), self.sp_y.value(),
                                           r=r if r > 1e-9 else None)
        elif tool == "rect":
            start = (self.canvas.draft[0] if self.canvas.draft
                     else (self.sp_x.value(), self.sp_y.value()))
            end = (self.sp_x2.value(), self.sp_y2.value())
            if (abs(end[0] - start[0]) < 1e-9
                    and abs(end[1] - start[1]) < 1e-9):
                self.canvas.draft = [start]
                msg = "已设置起点，可输入终点 X / Y 或直接点对角点。"
            else:
                if self.canvas.add_rect(start[0], start[1], end[0], end[1]):
                    self.canvas.draft = []
                    msg = "方块已生成：起点 (%.2f, %.2f)，终点 (%.2f, %.2f)" % (
                        start[0], start[1], end[0], end[1])
                else:
                    msg = "方块：起点与终点不能重合。"
        else:
            msg = ""
        self.lbl_status.setText(msg or "")
        self._sync_inputs()

    def _resize_selected(self):
        """「图形设定」按钮：改宽 / 高 / 半径，或线段起点、终点坐标。"""
        if self.canvas.selected_line_ends() is not None:
            msg = self.canvas.set_line_ends(
                self.sp_x1.value(), self.sp_y1.value(),
                self.sp_x2.value(), self.sp_y2.value())
        else:
            sel = self.canvas.selected_shape()
            st = (sel or {}).get("type")
            msg = self.canvas.resize_selected(
                w=self.sp_w.value() if st == "rect" else None,
                h=self.sp_h.value() if st == "rect" else None,
                r=self.sp_r.value() if st == "circle" else None)
            if msg is None:
                msg = "设定：当前选中的图形没有可改的尺寸。"
        self.lbl_status.setText(msg)
        self._sync_inputs()

    def _apply_coords(self):
        self._apply_main()

    # ---------- 工具 ----------
    def _set_tool(self, tool):
        self.canvas.set_tool(tool)

    def _on_tool_changed(self, tool):
        btn = self.tool_btns.get(tool)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self.canvas._sync_cursor()
        self._sync_inputs()
        hints = {
            "select": "选择：从空白处向右框选完整图形，向左框选相交图形。选中后可整体移动、复制或删除。",
            "move": "移动：请选择起点，再选择终点。Esc 取消。",
            "line": "直线：捕捉端点，靠近端点所在的水平线或竖直线时自动对齐。双击结束。",
            "rect": "方块：点第一个角点后移动鼠标预览，再点对角点；也可输入 X / Y / 宽 / 高。",
            "circle": "圆：点圆心后移动鼠标预览半径，再点圆周；也可输入圆心 / 半径。",
            "text": "文字：点击画布落点后输入多行文字；选择模式下可拖动，双击可改字体 / 字号 / 颜色。",
            "dim": "标注：捕捉自动识别；选线性 / 对齐 / 半径 / 直径，点两点后拖动鼠标定位置；双击数字改值。",
            "trim": "修剪：先点一条线作为基准，再点要删除的一侧（只生效一次）。",
        }
        if self.canvas.outline_locked and tool in ("select", "dim"):
            hints["select"] = "查看 DXF 轮廓，点击、拖动或删除标注。"
            hints["dim"] = "选择测量锚点并放置尺寸标注。"
        self.lbl_status.setText(hints.get(tool, ""))

    def _undo(self):
        self.canvas.undo()
        self.lbl_status.setText("已撤销上一步。")

    def _close_polyline(self):
        msg = self.canvas.close_polyline()
        self.lbl_status.setText(msg)
        self._sync_inputs()

    def _fit(self):
        self.canvas.fit_view()
        self.lbl_status.setText("适应窗口。" if self.canvas.outline_locked
                                else "适应：原点已放到图形中心。")

    def _dim_style_dialog(self):
        """标注样式：颜色 / 字体 / 字号。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("标注样式")
        form = QFormLayout(dlg)
        font_cb = QFontComboBox(dlg)
        font_cb.setCurrentFont(QFont(self.canvas.dim_style.get("font")
                                     or "Microsoft YaHei"))
        size_sp = QSpinBox(dlg)
        size_sp.setRange(5, 72)
        size_sp.setValue(int(float(self.canvas.dim_style.get("size") or 9)))
        color_btn = QPushButton(dlg)
        color = QColor(self.canvas.dim_style.get("color") or "#d84315")

        def _pick_color():
            nonlocal color
            picked = choose_color(color, dlg, "标注颜色")
            if picked.isValid():
                color = picked
                color_btn.setStyleSheet(
                    "background:%s;min-width:80px;" % picked.name())
                color_btn.setText(picked.name())

        color_btn.setText(color.name())
        color_btn.setStyleSheet("background:%s;min-width:80px;" % color.name())
        color_btn.clicked.connect(_pick_color)
        form.addRow("字体:", font_cb)
        formatting = TextFormatButtons(self.canvas.dim_style, dlg)
        form.addRow(i18n.tr("文字格式"), formatting)
        form.addRow("字号:", size_sp)
        form.addRow("颜色:", color_btn)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel, dlg)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.canvas.dim_style = {
                "font": font_cb.currentFont().family(),
                "size": float(size_sp.value()),
                "color": color.name(),
                **formatting.values(),
            }
            self.canvas.viewport().update()
            self.lbl_status.setText("标注样式已更新。")

    def _rotate(self):
        si = self.canvas.selected_index()
        if si is None:
            self.lbl_status.setText("旋转：请先在「选择」模式下点选一个图形。")
            return
        val, ok = QInputDialog.getDouble(self, "旋转", "旋转角度 (°)：",
                                         90.0, -3600.0, 3600.0, 2)
        if not ok:
            return
        self.lbl_status.setText(self.canvas.rotate_selected(val))
        self._sync_inputs()

    def _mirror(self, axis):
        si = self.canvas.selected_index()
        if si is None:
            self.lbl_status.setText("镜像：请先在「选择」模式下点选一个图形。")
            return
        text = "是否保留原图形？\n是：保留原图形并生成镜像副本；否：直接镜像替换。"
        ret = QMessageBox.question(
            self, "镜像", text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel)
        if ret == QMessageBox.StandardButton.Cancel:
            return
        keep = ret == QMessageBox.StandardButton.Yes
        self.lbl_status.setText(self.canvas.mirror_selected(axis, keep=keep))
        self._sync_inputs()

    def _delete_selected(self):
        msg = self.canvas.delete_selected()
        self.lbl_status.setText(msg)
        self._sync_inputs()

    def _on_dim_type(self, _index):
        self.canvas.dim_type = self.cb_dim_type.currentData() or "linear"
        self.canvas.dim_snap = "auto"
        self.canvas.pending = None
        self.canvas.placing = None
        self.canvas.viewport().update()
        if self.canvas.dim_type in ("radius", "diameter"):
            self.lbl_status.setText("标注类型：%s（点击圆的内部或圆周）"
                                    % self.cb_dim_type.currentText())

    def _set_align(self, mode):
        """正交 / X 对齐 / Y 对齐 三选一。"""
        btn = {"ortho": self.btn_ortho, "x": self.btn_align_x,
               "y": self.btn_align_y}[mode]
        on = btn.isChecked()
        for other in (self.btn_ortho, self.btn_align_x, self.btn_align_y):
            if other is not btn:
                other.setChecked(False)
        self.canvas.ortho = bool(on and mode == "ortho")
        self.canvas.align = mode if (on and mode in ("x", "y")) else None
        names = {"ortho": "正交模式", "x": "X 对齐", "y": "Y 对齐"}
        self.lbl_status.setText(
            ("已开启" + names[mode] + "：画线只能沿横 / 竖方向。") if on
            else ("已关闭" + names[mode] + "。"))

    def eventFilter(self, obj, event):
        # 坐标输入框里按回车 = 执行（只应用数值，不触发创建）
        if (event.type() == QEvent.Type.KeyPress
                and obj in getattr(self, "_spins", [])
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            self._apply_main()
            return True
        return super().eventFilter(obj, event)

    def _import_dxf(self, path=None):
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, "导入 DXF", project_import_location(self.store.db) if self.store else "", "DXF (*.dxf)")
        if not path:
            return
        from .hole_panel import (cutout_dxf_scale, dxf_hole_contours, dxf_to_annotations,
                                 dxf_to_holes, dxf_unit_scale, dxf_units)

        def load():
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            record_import(path, "绘图 · 导入 DXF" if self.drawing else "开孔图 · 自定义孔导入 DXF")
            scale = ((cutout_dxf_scale(text), "") if self.save_template
                     else dxf_unit_scale(dxf_units(text)))
            return text, scale

        try:
            text, (factor, unit) = run_import(self, "导入 DXF", "正在读取 DXF 文件…", load)
        except OSError as exc:
            QMessageBox.warning(self, "导入 DXF", "无法读取文件：%s" % exc)
            return
        if not self.save_template and factor != 1.0:
            value, ok = QInputDialog.getDouble(
                self, "DXF 单位换算",
                "文件单位为%s，非 mm。请确认 1 %s = ? mm：" % (unit, unit),
                factor, 0.000001, 100000, 6)
            if not ok:
                return
            factor = value
        if self.drawing:
            from .manual_dxf import load_graphic
            try:
                shapes, dims = run_import(self, "导入 DXF", "正在解析图形…",
                                          lambda: load_graphic(path, factor))
            except Exception as exc:
                QMessageBox.warning(self, "导入 DXF", str(exc))
                return
            if not shapes and not dims:
                QMessageBox.information(self, "导入 DXF", "没有找到可编辑的图形或文字。")
                return
            self._load_geometry(shapes, dims, path)
            return

        def parse():
            holes = dxf_to_holes(text, factor, preserve_outline=self.save_template)
            rings = dxf_hole_contours(holes, exact_circles=self.save_template)
            return rings, dxf_to_annotations(text, factor) if rings else []

        rings, annotations = run_import(self, "导入 DXF", "正在解析轮廓与标注…", parse)
        shapes = [{"type": "poly", "pts": ring, "closed": True} for ring in rings]
        if not shapes:
            QMessageBox.information(self, "导入 DXF",
                                    "没有找到闭合多段线、圆或圆弧轮廓。")
            return
        # DXF 里已有的标注 / 文字一并导入（自定义画孔里可继续编辑）
        dims = []
        for ann in annotations:
            kind = ann.get("kind")
            if kind == "text":
                if ann.get("text_pt"):
                    dims.append({"kind": "text",
                                 "text": ann.get("text") or "",
                                 "pt": tuple(ann["text_pt"]),
                                 "text_off": (0.0, 0.0),
                                 "style": dict(ann.get("style") or {})})
                continue
            la, lb = ann.get("la"), ann.get("lb")
            if not la or not lb:
                continue
            tp = ann.get("text_pt") or la
            if kind == "diameter":
                a_pt = ((la[0] + lb[0]) / 2.0, (la[1] + lb[1]) / 2.0)
            else:
                a_pt = tuple(la)
            if kind in ("radius", "diameter"):
                offset = (tp[0] - lb[0], tp[1] - lb[1])
                toff = (0.0, 0.0)
            else:
                offset = (0.0, 0.0)
                mid = ((la[0] + lb[0]) / 2.0, (la[1] + lb[1]) / 2.0)
                toff = (tp[0] - mid[0], tp[1] - mid[1])
            dims.append({
                "kind": kind, "a": {"shape": None, "pt": a_pt},
                "b": {"shape": None, "pt": tuple(lb)},
                "offset": offset, "text_off": toff,
                "style": dict(ann.get("style") or {}),
            })
        self._load_geometry(shapes, dims, path)

    def _load_geometry(self, shapes, dims, path):
        self.canvas.push_history()
        self.canvas.shapes = shapes
        self.canvas.dims = dims
        self.canvas.draft = []
        self.canvas.sel_segment = None
        self.canvas.sel_shape = None
        self.canvas.fit_view()
        name = self.ed_name.text().strip()
        if not name and self.store:
            name = project_filename(self.store.db, os.path.splitext(os.path.basename(path))[0] or "导入孔")
            self.ed_name.setText(name)
        self._sync_inputs()
        self.lbl_status.setText("已导入 %d 个 DXF 图形。" % len(shapes))

    def _import_dxf_from_gallery(self):
        paths = pick_gallery_files(self, multi=False, types=("dxf",),
                                   title="从图库导入 DXF")
        if not paths:
            return
        if type_of_name(paths[0]) != "dxf":
            QMessageBox.information(self, "从图库导入", "请选择 DXF 类型的图库条目。")
            return
        self._import_dxf(paths[0])

    def _clipboard_action(self, paste):
        action = self.canvas.paste_shape if paste else self.canvas.copy_selected
        self.lbl_status.setText(action())
        self.canvas.setFocus()

    def keyPressEvent(self, event):
        if not self.canvas.outline_locked:
            for key, paste in ((QKeySequence.StandardKey.Copy, False),
                               (QKeySequence.StandardKey.Paste, True)):
                if event.matches(key):
                    self._clipboard_action(paste)
                    event.accept()
                    return
        if event.key() == Qt.Key.Key_Escape:
            # ESC 只回到选择模式，不关闭对话框
            self._on_escape()
            return
        super().keyPressEvent(event)

    def _on_escape(self):
        """ESC：退出标注 / 绘制模式，并清除标注选中状态。"""
        msg = self.canvas.escape()
        self.lbl_status.setText(msg)
        self._sync_inputs()

    def showEvent(self, event):
        super().showEvent(event)
        # QDialogButtonBox 显示后会把「确定」设成默认按钮（回车即创建孔），
        # 这里再压一次：回车只做执行操作，创建孔必须点「确定」。
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
            b.setDefault(False)

    def accept(self):
        name = self.ed_name.text().strip()
        if self.canvas.outline_locked:
            self.result_name = name
            self.result_dims = self.canvas.export_dims()
            if self.save_template and self.shape_id is not None:
                self.store.update_custom_shape_dims(self.shape_id, self.result_dims)
            super().accept()
            return
        if not name:
            QMessageBox.warning(self, self.windowTitle(), "请填写名称。")
            return
        if self.drawing:
            self.canvas.commit_draft()
            if not self.canvas.shapes and not self.canvas.dims:
                QMessageBox.warning(self, self.windowTitle(), "请先绘制图形。")
                return
            self.result_name = name
            super().accept()
            return
        pts, w, h = self.canvas.outline()
        if not pts or w <= 0.1 or h <= 0.1:
            QMessageBox.warning(
                self, self.windowTitle(),
                "轮廓未闭合，无法生成图形。\n"
                "请让首尾线段重合，或选中开口线后点「闭合线段」。")
            return
        self.result_name = name
        self.result_points = pts
        self.result_w = w
        self.result_h = h
        self.result_dims = self.canvas.export_dims()
        if self.save_template:
            from .manual_dxf import save_new
            try:
                save_new(self, "hole")
            except Exception as exc:
                QMessageBox.warning(self, "保存孔位 DXF", str(exc))
                return
            self.store.save_custom_shape(
                name, w, h, pts, kind=self.shape_kind, dims=self.result_dims,
                shape_id=self.shape_id)
        super().accept()
