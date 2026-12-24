"""柜位孔图（开孔）模块：六面板面、参数化孔、标注、校验、DXF/PDF 导出。

独立于 harness_window；主窗口只增加菜单入口。
"""
import copy
import io
import json
import math
import os

from PySide6.QtCore import (QBuffer, QByteArray, QItemSelectionModel, QMarginsF, QMimeData,
                            QPointF, QRectF, QSizeF,
                            QSettings, QSignalBlocker, Qt, QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QDrag, QFont, QFontMetricsF, QIcon,
                           QKeySequence, QPageSize, QPainter, QPainterPath, QPicture, QPdfWriter, QPen, QPolygonF,
                           QShortcut, QTransform)
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox,
                               QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFontComboBox, QFormLayout, QFrame,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox, QSplitter,
                               QToolButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout,
                               QWidget, QGraphicsItem, QGraphicsObject,
                               QGraphicsScene, QGraphicsSimpleTextItem,
                               QGraphicsView)

from .color_dialog import choose_color
from .export_target import check_export_target, export_error_message
from .branch_tree import refresh_status_red
from . import canvas_background, drawing_icons, i18n, theme, work_timer
from .cabinet_3d import Cabinet3DView, Cabinet3DWindow, Scene, build_scene
from .cad_tools import annotation_extension_segments
from .cabinet_dialogs import CabinetSizeDialog, ShellDialog
from .cabinet_store import (ALL_FACE_NAMES, CabinetStore, DOOR_FACE_NAMES,
                            FACE_NAMES, FACES, FRAME_FACE_NAMES, MARKER_KINDS,
                            contour_dimension_points, door_frame_width, face_hole_size, face_view_note,
                            front_faces, hole_anchor_coord, hole_bbox,
                            hole_contours, hole_dimension_text, hole_local_to_board, hole_spacing,
                            normalize_hole_contours, placed_hole_contours, rotated_size,
                            shell_frame_faces, slot_arc_centers,
                            validate_holes)
from .cabinet_text_style import (DIMENSION_SIZE_DEFAULT, NameStyleEditor,
                                 default_dimension_size, default_name_style,
                                 dimension_snap_size, name_style)
from .custom_hole_dialog import (CustomHoleDialog, dimension_layout,
                                 placing_geometry)
from .gallery import record_import, type_of_name
from .project_filenames import project_filename, project_import_location
from .gallery_ui import pick_gallery_files
from .import_progress import ExportProgress, run_import
from .text_format import TextFormatButtons, apply_text_format, text_format

MIN_MARGIN = 10.0

# 孔型收敛：方孔 / 圆孔 / 腰孔 / 自定义孔
HOLE_KIND_LABELS = [
    ("rect", "方孔"),
    ("circle", "圆孔"),
    ("slot", "腰孔"),
    ("custom", "自定义孔"),
    ("imported", "导入孔"),
]

# 标注捕捉方式：默认自动捕捉（孔位图不再标半径 / 直径）
DIM_SNAPS = [
    ("auto", "自动"),
    ("edge", "边缘"),
    ("center", "圆心"),
    ("hole_center", "孔位中心"),
]

DIM_SNAP_ICONS = {
    "auto": "dim",
    "edge": "snap_edge",
    "center": "snap_center",
    "hole_center": "snap_hole",
}

# 孔位图标注类型：只要线性与对齐
DIM_KINDS = [
    ("linear", "线性"),
    ("aligned", "对齐"),
]

# 不在孔旁显示名称 / 尺寸的孔型（刻线、十字、文字标注）
HOLE_TEXT_KINDS = ("line", "cross", "text")

# 孔名称 / 尺寸文字在导出图里的字高（mm），与画布 14 / 13 像素同源
HOLE_NAME_MM = 3.7
HOLE_DIM_MM = 3.4
# 导出图统一文字颜色：与尺寸标注同一种绿（手动文字保留自身颜色）
TEXT_GREEN = (0.0, 0.47, 0.42)
HOLE_NAME_BASELINE_UP = 4.5     # 孔上沿 → 名称基线（mm）
HOLE_DIM_BASELINE_DOWN = 14.0   # 孔下沿 → 尺寸基线（mm）
# 关联零部件后：尺寸下一行的基线（孔下沿往下的距离），行距与尺寸文字同高
HOLE_PART_BASELINE_DOWN = HOLE_DIM_BASELINE_DOWN + HOLE_DIM_MM * 1.3
# 画布（场景单位 = 像素）里尺寸行 → 零件行的间距

# 柜内零件拖到孔位建立关联：自定义 MIME
PART_MIME = "application/x-cabinet-hole-part"
# 放置状态是唯一判据：未拖入版面 = 红，已拖入版面 = 绿（与柜内布局图一致）
PART_PLACED_COLOR = "#2e7d32"
PART_NAME_COLOR = PART_PLACED_COLOR   # 兼容旧名：已放置的常态色
PART_DRAG_COLOR = "#ef6c00"           # 拖动进行中的高亮（橙，与状态色区分）
PART_LINK_COLOR = "#c62828"           # 已关联孔位的标注 / 轮廓：红色


def annotated_holes(holes):
    """需要显示名称 / 尺寸的孔：返回 [(序号, 孔)]。

    序号只在可标注孔之间编号，与画布 `refresh_annotations()` 完全一致。
    """
    plain = [h for h in holes
             if (h.get("kind") or "rect") not in HOLE_TEXT_KINDS]
    return list(enumerate(plain, 1))


def hole_annotation_text(hole, index):
    """孔的名称与尺寸文字；画布标注与 PDF / DXF 导出共用这一处，保证同源。"""
    custom = hole.get("dimension_label") if hole.get("kind") in ("custom", "imported") else None
    return (hole.get("label") or ("孔%d" % index),
            hole_dimension_text(hole) if custom is None else custom)


def hole_annotation_name(hole, index):
    """画布 / PDF / DXF 共用的首行：插头名称紧跟在孔名称后面。"""
    name, _dim_text = hole_annotation_text(hole, index)
    part_text = hole_part_text(hole)
    return "%s（%s）" % (name, part_text) if part_text else name


def _hole_label_item(text, style):
    item = QGraphicsSimpleTextItem(text)
    item.setBrush(QBrush(QColor(style["color"])))
    font = QFont(style["font"])
    pixels = max(1, round(style["size"]))
    font.setPixelSize(pixels)
    item.setFont(font)
    item.setScale(style["size"] / pixels)
    item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
    item.setZValue(500)
    return item


def _hole_label_position(item, bbox, board_w, board_h, *, above):
    x, y, bw, bh = bbox
    rect = item.boundingRect()
    width = rect.width() * item.scale()
    height = rect.height() * item.scale()
    left = min(max(0.0, x + bw / 2.0 - width / 2.0), max(0.0, board_w - width))
    top = (max(0.0, board_h - y - bh - height - 1.0) if above
           else min(board_h - y + 3.0, max(0.0, board_h - height)))
    return QPointF(left, top)


def center_aligned_position(x, y, w, h, centers, tolerance):
    """仅按其它孔的实际中心吸附，并返回中心提示线的坐标。

    ``x/y`` 是孔包围盒左下角，``centers`` 是 ``[(cx, cy), ...]``。
    不处理边、网格或尺寸值；这样拖动保持自由，只在中心接近时吸附。
    """
    guide_x = guide_y = None
    if centers:
        cx, cy = float(x) + float(w) / 2.0, float(y) + float(h) / 2.0
        nearest_x = min(centers, key=lambda c: abs(float(c[0]) - cx))
        if abs(float(nearest_x[0]) - cx) <= tolerance:
            guide_x = float(nearest_x[0])
            x = guide_x - float(w) / 2.0
        nearest_y = min(centers, key=lambda c: abs(float(c[1]) - cy))
        if abs(float(nearest_y[1]) - cy) <= tolerance:
            guide_y = float(nearest_y[1])
            y = guide_y - float(h) / 2.0
    return x, y, guide_x, guide_y


def layout_item_display(db, rec):
    """柜内布局项 → 「元件名称-零部件名称」。

    元件名称取布局项标签（放置时写入的项目零部件名），零部件名称取关联设备
    名称（设备库）；无设备型号（导轨 / 线槽 / 固定端子）或两者同名时只保留
    元件名称，避免出现「导轨-导轨」这类重复文字。
    """
    device_id = int(rec.get("device_id") or 0)
    dev = db.get_device_full(device_id) if device_id else None
    comp = str((dev or {}).get("name") or "").strip()
    part = str(rec.get("label") or "").strip()
    if not part:
        part = comp
    if comp and comp != part:
        return "%s-%s" % (part, comp)
    return part


def project_part_display(part):
    """项目零部件 → 「元件名称-零部件名称」（与布局图零件树同一套文字）。

    元件名称 = 项目零部件名（元件列表里的应用名）；零部件名称 = 关联设备名。
    """
    comp = str(part.get("device_name") or "").strip()
    name = str(part.get("name") or "").strip()
    if comp and name and comp != name:
        return "%s-%s" % (name, comp)
    return name or comp


def cabinet_part_names(db, cabinet_id):
    """当前柜子的柜内零件 → {project_parts.id: 「元件名称-零部件名称」}。

    柜内元件和柜本体插头与柜内布局使用同一份清单。
    """
    names = {}
    if cabinet_id is None:
        return names
    for part in db.list_cabinet_drawing_parts(cabinet_id):
        names[int(part.get("id") or 0)] = project_part_display(part)
    return names


def attach_part_text(store, cabinet_id, holes):
    """给孔记录补 part_text（画布 / PDF / DXF 共用，不改数据库）。

    新关联存 cabinet_holes.part_id（project_parts.id）；旧数据里仍可能有
    cabinet_holes.part_item_id（布局项 id），这里按优先级做兼容读取。
    显示文字每次按项目零件 / 布局项实时生成，改名后括号行会跟着变。
    """
    db = store.db
    names = cabinet_part_names(db, cabinet_id)
    legacy = {}
    if cabinet_id is not None:
        for rec in store.layout_items_all(cabinet_id):
            if str(rec.get("kind") or "device") == "note":
                continue
            legacy[int(rec.get("id") or 0)] = layout_item_display(db, rec)
    for hole in holes:
        text = names.get(int(hole.get("part_id") or 0), "")
        if not text:
            text = legacy.get(int(hole.get("part_item_id") or 0), "")
        hole["part_text"] = text
    return names


def hole_part_text(hole):
    """孔已关联零件时返回「元件名称-零部件名称」，否则空串。"""
    return str(hole.get("part_text") or "")


def anchor_pair(text, default_x="center_x", default_y="center_y"):
    """解析对齐标注里保存的 "x锚点|y锚点"；无分隔符时回退默认值。"""
    s = str(text or "")
    if "|" in s:
        px, _, py = s.partition("|")
        return (px or default_x), (py or default_y)
    return default_x, default_y


def _linear_anchor_pair(token, axis):
    """兼容只保存测量轴锚点的旧线性标注。"""
    if "|" in (token or ""):
        return anchor_pair(token)
    if token in ("c1", "c2"):
        return token, token
    if axis == "x":
        return token or "center_x", "center_y"
    return "center_x", token or "center_y"


def _dim_saved_point(dim, key):
    try:
        point = json.loads(dim.get(key) or "")
        if isinstance(point, list) and len(point) == 2:
            return float(point[0]), float(point[1])
    except (ValueError, TypeError):
        return None


def _dim_style(dim):
    try:
        style = json.loads(dim.get("style") or "")
        if isinstance(style, dict):
            return style
    except (ValueError, TypeError):
        pass
    return {}


def _dim_offset(dim):
    return _dim_saved_point(dim, "offset") or (0.0, 0.0)


def _linear_dim_points(dim, holes, bounds):
    """从当前孔锚点解析线性标注的两个延长线起点。"""
    hole = holes.get(dim.get("hole_id"))
    if hole is None:
        return None
    axis = dim.get("axis") or "x"
    xa, ya = _linear_anchor_pair(dim.get("hole_anchor"), axis)
    a = (hole_anchor_coord(hole, "x", xa), hole_anchor_coord(hole, "y", ya))
    token = dim.get("ref_anchor") or ""
    if (dim.get("ref_type") or "face") == "face":
        left, bottom, right, top = bounds
        point = _dim_saved_point(dim, "pt_b") if "|" in (dim.get("hole_anchor") or "") else None
        if axis == "x":
            edge = right if "right" in token else left
            b = (edge, point[1] if point is not None else a[1])
        else:
            edge = top if "top" in token else bottom
            b = (point[0] if point is not None else a[0], edge)
    else:
        ref = holes.get(dim.get("ref_hole_id"))
        if ref is None:
            return None
        xb, yb = _linear_anchor_pair(token, axis)
        b = (hole_anchor_coord(ref, "x", xb), hole_anchor_coord(ref, "y", yb))
    idx = 0 if axis == "x" else 1
    return a, b, abs(a[idx] - b[idx])


def point_seg_dist(pt, a, b):
    """点到线段的最短距离（用于对齐标注的命中测试）。"""
    ax, ay, bx, by = a.x(), a.y(), b.x(), b.y()
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 <= 1e-9:
        return math.hypot(pt.x() - ax, pt.y() - ay)
    t = ((pt.x() - ax) * dx + (pt.y() - ay) * dy) / length2
    t = max(0.0, min(1.0, t))
    return math.hypot(pt.x() - (ax + dx * t), pt.y() - (ay + dy * t))


def _line_endpoint_anchors(rec):
    """刻线两端端点 → 标注锚点（按端点相对包围盒的位置命名）。"""
    pts = rec.get("points") or []
    if isinstance(pts, str):
        try:
            pts = json.loads(pts)
        except (json.JSONDecodeError, TypeError):
            pts = []
    if not isinstance(pts, (list, tuple)) or len(pts) < 2:
        return []
    hx = float(rec.get("x") or 0)
    hy = float(rec.get("y") or 0)
    x, y, bw, bh = hole_bbox(rec)
    cx, cy = x + bw / 2.0, y + bh / 2.0
    eps = 1e-6
    out = []
    for p in pts[:2]:
        try:
            px, py = hx + float(p[0]), hy + float(p[1])
        except (TypeError, ValueError, IndexError):
            continue
        xa = ("left" if px < cx - eps else
              ("right" if px > cx + eps else "center_x"))
        ya = ("bottom" if py < cy - eps else
              ("top" if py > cy + eps else "center_y"))
        out.append(((px, py), xa, ya))
    return out


def _anchor_token(anchor):
    """锚点 → 数据库可读字符串（孔锚点用 "x锚点|y锚点"，柜面边用边名）。"""
    if anchor.get("type") == "hole":
        return "%s|%s" % (anchor.get("x_anchor") or "",
                          anchor.get("y_anchor") or "")
    return anchor.get("name") or ""


def _json_point(text):
    """解析数据库里的 "x,y"（JSON）坐标；失败返回 None。"""
    try:
        vals = json.loads(text or "")
        if isinstance(vals, (list, tuple)) and len(vals) == 2:
            return (float(vals[0]), float(vals[1]))
    except (ValueError, TypeError):
        pass
    return None


def free_dim_points(dim, pw, ph, margin=0.0):
    """边缘 ↔ 边缘标注 → (a, b, value)。

    柜体边的锚点按当前板面尺寸 pw / ph 动态解析；margin 为柜门边框宽度，
    可标注区域从边框内沿算起；其它参考点沿用保存的点击坐标。
    """
    axis = dim.get("axis") or "x"
    pa = _json_point(dim.get("pt_a"))
    pb = _json_point(dim.get("pt_b"))
    if pa is None or pb is None:
        return None
    m = max(0.0, float(margin or 0))
    if axis == "aligned":
        return (pa, pb, math.hypot(pa[0] - pb[0], pa[1] - pb[1]))
    na = (dim.get("hole_anchor") or "").strip()
    nb = (dim.get("ref_anchor") or "").strip()
    if axis == "y":
        def vy(name, fallback):
            if name == "face_bottom":
                return m
            if name == "face_top":
                return max(m, float(ph) - m)
            return fallback
        a = (pa[0], vy(na, pa[1]))
        b = (pa[0], vy(nb, pb[1]))
        return (a, b, abs(a[1] - b[1]))

    def vx(name, fallback):
        if name == "face_left":
            return m
        if name == "face_right":
            return max(m, float(pw) - m)
        return fallback
    a = (vx(na, pa[0]), pa[1])
    b = (vx(nb, pb[0]), pa[1])
    return (a, b, abs(a[0] - b[0]))


# ========================================================================
# 图标 / 设置：操作区尽量用图形代替文字
# ========================================================================
def _icon(kind, color=None):
    """用 QPainter 画 20×20 的矢量图标，颜色跟随主题（深色主题用亮色）。"""
    stroke_width = theme.SECONDARY_TOOL_STROKE
    if kind == "settings":
        return drawing_icons.settings_icon(color, stroke_width=stroke_width)
    if kind in ("fit", "trash", "zoom_in", "zoom_out"):
        return drawing_icons.tool_icon("delete" if kind == "trash" else kind, color, stroke_width=stroke_width)
    if kind == "rotate":
        return drawing_icons.rotate_icon(color, stroke_width=stroke_width)
    if kind == "dim":
        color = color or theme.icon_accent("#2165ad", "#83baff")
        return drawing_icons.dimension_icon(color, stroke_width=stroke_width)
    if kind == "text":
        return drawing_icons.mode_icon("text", color, stroke_width=stroke_width)
    color = color or theme.tool_icon_color()
    def build(stroke):
        drawing = QPicture()
        p = theme.ToolbarIconPainter(drawing, stroke)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 与其它页面的图标视觉尺寸对齐：保持 20×20 画布，只把图形内容放大 10%。
        p.translate(10.0, 10.0)
        p.scale(1.10, 1.10)
        p.translate(-10.0, -10.0)
        pen = QPen(QColor(color), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if kind == "plus":
            p.drawLine(10, 4, 10, 16)
            p.drawLine(4, 10, 16, 10)
        elif kind == "minus":
            p.drawLine(4, 10, 16, 10)
        elif kind == "array":
            for gx in (3, 11):
                for gy in (3, 11):
                    p.drawRect(gx, gy, 6, 6)
        elif kind == "clear":
            p.drawLine(5, 15, 15, 5)
            p.drawLine(5, 5, 15, 15)
        elif kind == "pencil":
            p.drawPolyline(QPolygonF([QPointF(4, 16), QPointF(5, 12),
                                      QPointF(13, 4), QPointF(16, 7),
                                      QPointF(8, 15), QPointF(4, 16)]))
        elif kind == "shape":
            path = QPainterPath()
            path.moveTo(3, 15)
            path.lineTo(6, 5)
            path.lineTo(11, 9)
            path.lineTo(15, 4)
            path.lineTo(17, 15)
            path.closeSubpath()
            p.drawPath(path)
        elif kind == "import":
            p.drawLine(10, 3, 10, 12)
            p.drawPolyline(QPolygonF([QPointF(6, 8), QPointF(10, 12),
                                      QPointF(14, 8)]))
            p.drawPolyline(QPolygonF([QPointF(4, 15), QPointF(4, 17),
                                      QPointF(16, 17), QPointF(16, 15)]))
        elif kind == "export":
            p.drawLine(10, 12, 10, 3)
            p.drawPolyline(QPolygonF([QPointF(6, 7), QPointF(10, 3),
                                      QPointF(14, 7)]))
            p.drawPolyline(QPolygonF([QPointF(4, 15), QPointF(4, 17),
                                      QPointF(16, 17), QPointF(16, 15)]))
        elif kind == "gear":
            p.drawEllipse(QPointF(10, 10), 3.2, 3.2)
            for i in range(8):
                ang = math.radians(i * 45)
                p.drawLine(QPointF(10 + 5.4 * math.cos(ang), 10 + 5.4 * math.sin(ang)),
                           QPointF(10 + 7.4 * math.cos(ang), 10 + 7.4 * math.sin(ang)))
        elif kind == "cube":
            p.drawPolygon(QPolygonF([QPointF(10, 3), QPointF(17, 7),
                                     QPointF(10, 11), QPointF(3, 7)]))
            p.drawPolyline(QPolygonF([QPointF(3, 7), QPointF(3, 13),
                                      QPointF(10, 17), QPointF(17, 13),
                                      QPointF(17, 7)]))
            p.drawLine(10, 11, 10, 17)
        elif kind == "layers":
            p.drawPolygon(QPolygonF([QPointF(10, 3), QPointF(17, 7),
                                     QPointF(10, 11), QPointF(3, 7)]))
            p.drawPolyline(QPolygonF([QPointF(3, 11), QPointF(10, 15),
                                      QPointF(17, 11)]))
        elif kind == "home":
            p.drawPolyline(QPolygonF([QPointF(4, 10), QPointF(10, 4),
                                      QPointF(16, 10)]))
            p.drawPolyline(QPolygonF([QPointF(6, 10), QPointF(6, 16),
                                      QPointF(14, 16), QPointF(14, 10)]))
        elif kind == "edit":
            p.drawRect(4, 4, 12, 12)
            p.drawLine(7, 10, 13, 10)
            p.drawLine(10, 7, 10, 13)
        elif kind == "snap_edge":
            p.drawLine(3, 12, 17, 12)
            p.drawRect(2, 9, 4, 6)
            p.drawRect(14, 9, 4, 6)
        elif kind == "snap_center":
            p.drawEllipse(QPointF(10, 10), 6.4, 6.4)
            p.drawEllipse(QPointF(10, 10), 1.4, 1.4)
        elif kind == "snap_hole":
            p.drawEllipse(QPointF(10, 10), 4.2, 4.2)
            p.drawLine(10, 3, 10, 17)
            p.drawLine(3, 10, 17, 10)
        elif kind == "snap_radius":
            p.drawEllipse(QPointF(10, 10), 6.4, 6.4)
            p.drawLine(QPointF(10, 10), QPointF(16, 6))
            p.drawEllipse(QPointF(10, 10), 1.2, 1.2)
        elif kind == "snap_diameter":
            p.drawEllipse(QPointF(10, 10), 6.4, 6.4)
            p.drawLine(4, 15, 16, 5)
            p.drawLine(4, 15, 7, 15)
            p.drawLine(4, 15, 5, 12)
            p.drawLine(16, 5, 13, 5)
            p.drawLine(16, 5, 15, 8)
        p.end()
        return drawing

    return theme.vector_tool_icon(build, stroke_width=stroke_width)


def _view_scale(painter):
    """当前 painter 的有效视图缩放（均匀变换的屏幕像素 / 场景毫米）。"""
    t = painter.transform()
    return math.hypot(t.m11(), t.m12()) or 1.0


def draw_screen_text(painter, x, y, text, font, color, *, text_sink=None, reference_scale=None):
    """在场景坐标 (x, y) 处按固定屏幕像素居中绘制（可含多行）文字。

    缩放 / 平移视图时字号保持不变，返回文字在场景坐标里的宽 / 高（命中框用）。
    """
    s = reference_scale or _view_scale(painter)
    lines = str(text).split("\n") or [""]
    painter.save()
    painter.translate(x, y)
    painter.scale(1.0 / s, 1.0 / s)     # 抵消视图缩放 → 逻辑单位 = 屏幕像素
    painter.setFont(font)
    painter.setPen(QPen(color))
    fm = QFontMetricsF(font)
    line_h = fm.lineSpacing()
    total_h = line_h * len(lines)
    tw = max([fm.horizontalAdvance(s) for s in lines] + [0])
    top = -total_h / 2.0
    for i, line in enumerate(lines):
        pos = QPointF(-fm.horizontalAdvance(line) / 2.0, top + i * line_h + fm.ascent())
        if text_sink is None:
            painter.drawText(pos, line)
        else:
            text_sink(painter, pos, line)
    painter.restore()
    return tw / s, total_h / s


def draw_scene_text(painter, x, y, text, font, color):
    """在场景坐标 (x, y) 处居中绘制文字，字号随视图缩放一起变大 / 变小。

    返回文字在场景坐标里的宽 / 高（用于命中框），与画布缩放同源。
    """
    lines = str(text).split("\n") or [""]
    painter.save()
    painter.setFont(font)
    painter.setPen(QPen(color))
    fm = QFontMetricsF(font)
    line_h = fm.lineSpacing()
    total_h = line_h * len(lines)
    tw = max([fm.horizontalAdvance(line) for line in lines] + [0])
    top = y - total_h / 2.0
    for i, line in enumerate(lines):
        painter.drawText(
            QPointF(x - fm.horizontalAdvance(line) / 2.0,
                    top + i * line_h + fm.ascent()), line)
    painter.restore()
    return tw, total_h


def _settings():
    return QSettings("laojuzhitu", "hole_panel")


def _bool_setting(key, default=False):
    val = _settings().value(key, default)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return bool(val)


def _bordered(btn):
    """所有操作按钮加可见边框，便于点选；颜色跟随当前主题。"""
    btn.setProperty("themedBorder", True)
    theme.style_toolbar_button(btn)
    return btn


def _tool_btn(kind, tip, slot=None, checkable=False):
    """图标按钮（无文字，悬停显示提示）。"""
    btn = QToolButton()
    btn.setProperty("holeIcon", kind)
    btn.setIcon(_icon(kind))
    btn.setToolTip(tip)
    btn.setCheckable(checkable)
    btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
    _bordered(btn)
    if slot is not None:
        btn.clicked.connect(slot)
    return btn


def _text_btn(text, tip, slot=None):
    """文字按钮（无图标）。"""
    btn = QToolButton()
    btn.setText(text)
    btn.setToolTip(tip)
    _bordered(btn)
    if slot is not None:
        btn.clicked.connect(slot)
    return btn


def _align_btn(kind, tip):
    """创建开孔图工具栏的排列按钮。"""
    btn = QToolButton()
    btn.setProperty("holeAlignIcon", kind)
    btn.setIcon(drawing_icons.align_icon(kind, stroke_width=theme.SECONDARY_TOOL_STROKE))
    btn.setToolTip(i18n.tr(tip))
    btn.setAccessibleName(i18n.tr(tip))
    btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
    _bordered(btn)
    btn.setEnabled(False)
    return btn


# 文字标注默认样式（字号为板面坐标下的毫米高度）
DEFAULT_TEXT = {"font": "Microsoft YaHei", "size": 10.0, "color": "#37474f"}


def text_meta(rec):
    """从孔记录的 points 里读文字样式（字体 / 字号 / 颜色）。"""
    pts = rec.get("points") or {}
    if isinstance(pts, str):
        try:
            pts = json.loads(pts)
        except (json.JSONDecodeError, TypeError):
            pts = {}
    if not isinstance(pts, dict):
        pts = {}
    meta = dict(DEFAULT_TEXT)
    if pts.get("font"):
        meta["font"] = str(pts["font"])
    try:
        meta["size"] = max(1.0, float(pts.get("size") or meta["size"]))
    except (TypeError, ValueError):
        pass
    if pts.get("color"):
        meta["color"] = str(pts["color"])
    meta.update(text_format(pts))
    return meta


def text_size_mm(text, meta):
    """多行文字的包围盒尺寸（mm，板面坐标；随字号缩放）。"""
    font = apply_text_format(QFont(meta.get("font") or DEFAULT_TEXT["font"]), meta)
    font.setPixelSize(max(1, int(round(float(meta.get("size") or 10.0)))))
    fm = QFontMetricsF(font)
    lines = str(text or " ").split("\n")
    width = max(fm.horizontalAdvance(ln) for ln in lines)
    height = fm.lineSpacing() * len(lines)
    return max(4.0, width), max(fm.lineSpacing(), height)


def _dxf_text(text):
    """DXF 文本转义：非 ASCII 字符写成 \\U+XXXX，保证 R12 文件仍是 ASCII。"""
    out = []
    for ch in str(text or ""):
        if ord(ch) < 128:
            out.append(ch)
        else:
            out.append("\\U+%04X" % ord(ch))
    return "".join(out)


# ========================================================================
# 纯函数：DXF 导入 / DXF / PDF 导出（可在离屏脚本里直接断言）
# ========================================================================
def _dxf_pairs(text):
    lines = [ln.strip() for ln in str(text or "").replace("\r\n", "\n").split("\n")]
    out = []
    i = 0
    while i + 1 < len(lines):
        try:
            code = int(lines[i])
        except ValueError:
            i += 1
            continue
        out.append((code, lines[i + 1]))
        i += 2
    return out


def dxf_units(text):
    """返回 DXF 的 $INSUNITS 值（未声明时返回 None）。"""
    pairs = _dxf_pairs(text)
    for i, (code, val) in enumerate(pairs):
        if code == 9 and val.upper() == "$INSUNITS":
            for code2, val2 in pairs[i + 1:i + 3]:
                if code2 == 70:
                    try:
                        return int(float(val2))
                    except ValueError:
                        return None
            return None
    return None


def dxf_unit_scale(units_code):
    """单位代码 → 换算到 mm 的比例；返回 (factor, 单位名)。"""
    mapping = {
        1: (25.4, "英寸"), 2: (304.8, "英尺"), 4: (1.0, "毫米"),
        5: (10.0, "厘米"), 6: (1000.0, "米"), 7: (1_000_000.0, "千米"),
        8: (0.0000254, "微英寸"), 9: (0.0254, "密尔"),
        10: (914.4, "码"),
    }
    if units_code in (None, 0, 4):
        return 1.0, "毫米"
    return mapping.get(units_code, (1.0, "未知单位"))


def cutout_dxf_scale(text):
    """开孔图按 DXF 文件单位换算到 mm，未声明单位时按 mm。"""
    units = dxf_units(text)
    survey_foot = 1_200_000 / 3937
    extra = {
        3: 1_609_344, 11: 1e-7, 12: 1e-6, 13: 0.001, 14: 100,
        15: 10_000, 16: 100_000, 17: 1e12, 18: 149_597_870_700_000,
        19: 9.4607304725808e18, 20: 3.085677581491367e19,
        21: survey_foot, 22: survey_foot / 12, 23: survey_foot * 3,
        24: survey_foot * 5280,
    }
    return extra.get(units, dxf_unit_scale(units)[0])


def _arc_points(cx, cy, radius, a0, a1, segments=24):
    """DXF 圆弧（角度制，逆时针）采样成折线点。"""
    if a1 <= a0:
        a1 += 360.0
    pts = []
    for i in range(segments + 1):
        ang = math.radians(a0 + (a1 - a0) * i / segments)
        pts.append((cx + radius * math.cos(ang), cy + radius * math.sin(ang)))
    return pts


def _same_point(a, b, tol=1e-3):
    """DXF 坐标比较：容忍 CAD 导出时的极小误差。"""
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def _sample_dxf_curve(center, major, minor, start, sweep, scale):
    """采样弧段并保留解析极值点，避免折线近似导致宽高偏小。"""
    radius = max(math.hypot(*major), math.hypot(*minor)) * scale
    step = min(math.radians(3), math.sqrt(0.004 / max(radius, 1e-9)))
    # 小圆弧也保留至少四个采样点，尺寸捕捉可在保存后的轮廓中恢复圆心。
    count = min(4096, max(3, math.ceil(abs(sweep) / step)))
    direction = math.copysign(1, sweep)
    extent = abs(sweep)
    positions = {extent * i / count for i in range(count + 1)}
    for axis in range(2):
        extreme = math.atan2(minor[axis], major[axis])
        for angle in (extreme, extreme + math.pi):
            distance = ((angle - start) * direction) % math.tau
            if distance < extent:
                positions.add(distance)
    return [
        (center[0] + major[0] * math.cos(a) + minor[0] * math.sin(a),
         center[1] + major[1] * math.cos(a) + minor[1] * math.sin(a))
        for a in (start + direction * p for p in sorted(positions))
    ]


def _bulge_arc_points(p1, p2, bulge, outline_scale=None):
    """LWPOLYLINE 凸度（42 组码）对应的圆弧中间点。

    bulge = tan(圆心角 / 4)，正值表示逆时针。很多 CAD 用「2 个顶点 + 凸度」
    画腰形孔，如果不展开就会因为点数不足 3 被判成「无闭口」。
    """
    if abs(bulge) < 1e-9:
        return []
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    chord = math.hypot(dx, dy)
    if chord < 1e-9:
        return []
    theta = 4.0 * math.atan(bulge)
    if abs(theta) < 1e-9:
        return []
    k = (chord / 2.0) / math.tan(theta / 2.0)
    nx, ny = -dy / chord, dx / chord          # 弦的左法线
    cx = (p1[0] + p2[0]) / 2.0 + nx * k
    cy = (p1[1] + p2[1]) / 2.0 + ny * k
    r = math.hypot(p1[0] - cx, p1[1] - cy)
    a0 = math.atan2(p1[1] - cy, p1[0] - cx)
    if outline_scale is not None:
        return _sample_dxf_curve((cx, cy), (r, 0), (0, r), a0,
                                 theta, outline_scale)[1:-1]
    n = max(2, int(math.ceil(abs(theta) / math.radians(12))))
    return [(cx + r * math.cos(a0 + theta * i / n),
             cy + r * math.sin(a0 + theta * i / n)) for i in range(1, n)]


def _expand_polyline(points, bulges, closed, outline_scale=None):
    """把带凸度的多段线展开成折线点（圆弧段按 12° 采样）。"""
    pts = [(float(p[0]), float(p[1])) for p in points]
    if len(pts) < 2:
        return pts
    bul = list(bulges or [])
    same_endpoint = (_same_point(pts[0], pts[-1]) if outline_scale is None
                     else math.dist(pts[0], pts[-1]) <= 0.001 / outline_scale)
    if closed and same_endpoint:
        pts = pts[:-1]
        if len(bul) >= len(points):
            bul = bul[:len(pts)]
    n = len(pts)
    last = n if closed else n - 1
    out = [pts[0]]
    for i in range(last):
        p1, p2 = pts[i], pts[(i + 1) % n]
        b = bul[i] if i < len(bul) else 0.0
        if abs(b) > 1e-9:
            out.extend(_bulge_arc_points(p1, p2, b, outline_scale))
        out.append(p2)
    return out


def _entity_holes(kind, data, scale):
    """把单个 DXF 实体转成孔记录；不支持/不闭合的实体返回 None。"""
    # 本程序导出的板轮廓与标注层不算孔，避免 DXF 往返导入时把外框当成孔
    if str(data.get("layer") or "").upper() in ("PANEL", "DIM"):
        return None
    if kind == "CIRCLE":
        cx, cy = data.get("10", 0.0), data.get("20", 0.0)
        r = data.get("40", 0.0)
        d = 2.0 * r * scale
        return {"kind": "circle", "x": (cx - r) * scale, "y": (cy - r) * scale,
                "w": d, "h": d, "d": d, "r": 0, "rotation": 0, "scale": 1,
                "points": [], "label": "DXF 圆孔"}
    if kind == "ELLIPSE":
        cx, cy = data.get("10", 0.0), data.get("20", 0.0)
        mx, my = data.get("11", cx + 1.0), data.get("21", cy)
        ratio = data.get("40", 1.0) or 1.0
        a0 = data.get("41", 0.0)
        a1 = data.get("42", 2.0 * math.pi)
        if a1 <= a0:
            a1 += 2.0 * math.pi
        a = math.hypot(mx - cx, my - cy)
        b = a * ratio
        rot = math.atan2(my - cy, mx - cx)
        pts = []
        seg = max(12, int(math.ceil((a1 - a0) / math.radians(12))))
        for i in range(seg + 1):
            t = a0 + (a1 - a0) * i / seg
            px = cx + a * math.cos(t) * math.cos(rot) - b * math.sin(t) * math.sin(rot)
            py = cy + a * math.cos(t) * math.sin(rot) + b * math.sin(t) * math.cos(rot)
            pts.append((px, py))
        if pts and _same_point(pts[0], pts[-1]):
            pts = pts[:-1]
        if len(pts) < 3:
            return None
        pts = [(x * scale, y * scale) for x, y in pts]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, y0 = min(xs), min(ys)
        w, h = max(xs) - x0, max(ys) - y0
        return {"kind": "custom", "x": x0, "y": y0, "w": w, "h": h,
                "r": 0, "d": 0, "rotation": 0, "scale": 1,
                "points": [[p[0] - x0, p[1] - y0] for p in pts],
                "label": "DXF 椭圆"}
    if kind in ("LWPOLYLINE", "POLYLINE"):
        raw = data.get("points") or []
        closed = bool(data.get("closed")) or (
            len(raw) >= 3 and _same_point(raw[0], raw[-1]))
        pts = _expand_polyline(raw, data.get("bulges") or [], closed)
        if len(pts) >= 4 and _same_point(pts[0], pts[-1]):
            pts = pts[:-1]
        if len(pts) < 3 or not closed:
            return None
        pts = [(x * scale, y * scale) for x, y in pts]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, y0 = min(xs), min(ys)
        w, h = max(xs) - x0, max(ys) - y0
        rel = [[p[0] - x0, p[1] - y0] for p in pts]
        return {"kind": "custom", "x": x0, "y": y0, "w": w, "h": h,
                "r": 0, "d": 0, "rotation": 0, "scale": 1,
                "points": rel, "label": kind}
    if kind == "ARC":
        cx, cy = data.get("10", 0.0), data.get("20", 0.0)
        r = data.get("40", 0.0)
        a0, a1 = data.get("50", 0.0), data.get("51", 360.0)
        pts = _arc_points(cx, cy, r, a0, a1)
        if pts and pts[0] != pts[-1]:
            pts.append(pts[0])       # 单段圆弧按轮廓闭合成孔
        pts = [(x * scale, y * scale) for x, y in pts]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, y0 = min(xs), min(ys)
        w, h = max(xs) - x0, max(ys) - y0
        return {"kind": "custom", "x": x0, "y": y0, "w": w, "h": h,
                "r": 0, "d": 0, "rotation": 0, "scale": 1,
                "points": [[p[0] - x0, p[1] - y0] for p in pts],
                "label": "DXF 圆弧"}
    return None


def _chain_line_loops(segments, tol=1e-2):
    """把首尾相接的 LINE 线段串成闭合轮廓（很多 CAD 用 4 条 LINE 画方孔）。

    tol 允许 0.01mm 的导出误差：CAD 里看似相接、实际差一点点也能闭合。
    """
    def key(p):
        return (int(math.floor(p[0] / tol + 0.5)),
                int(math.floor(p[1] / tol + 0.5)))

    adj = {}
    for idx, (a, b) in enumerate(segments):
        adj.setdefault(key(a), []).append(idx)
        adj.setdefault(key(b), []).append(idx)
    used = [False] * len(segments)
    loops = []
    for i in range(len(segments)):
        if used[i]:
            continue
        used[i] = True
        chain = [segments[i][0], segments[i][1]]
        for _ in range(len(segments) + 1):
            if key(chain[-1]) == key(chain[0]):
                break
            nxt = [j for j in adj.get(key(chain[-1]), []) if not used[j]]
            if not nxt:
                break
            j = nxt[0]
            used[j] = True
            a, b = segments[j]
            chain.append(b if key(a) == key(chain[-1]) else a)
        # 向后补齐（起始线段可能是链条中间一段）
        for _ in range(len(segments) + 1):
            if key(chain[-1]) == key(chain[0]):
                break
            nxt = [j for j in adj.get(key(chain[0]), []) if not used[j]]
            if not nxt:
                break
            j = nxt[0]
            used[j] = True
            a, b = segments[j]
            chain.insert(0, b if key(a) == key(chain[0]) else a)
        if len(chain) >= 3 and key(chain[-1]) == key(chain[0]):
            loops.append(chain[:-1])
    return loops


def _join_dxf_outlines(paths, tolerance):
    """按端点拼合开放实体，重合的直边只计入一次。"""
    cells = {}
    nodes = []

    def node(point):
        x, y = (math.floor(v / tolerance) for v in point)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for index in cells.get((x + dx, y + dy), ()):
                    if math.dist(point, nodes[index]) <= tolerance:
                        return index
        index = len(nodes)
        cells.setdefault((x, y), []).append(index)
        nodes.append(point)
        return index

    edges = []
    adjacent = {}
    straight_edges = set()
    for path in paths:
        start, end = node(path[0]), node(path[-1])
        if len(path) == 2:
            key = (min(start, end), max(start, end))
            if start == end or key in straight_edges:
                continue
            straight_edges.add(key)
        index = len(edges)
        edges.append((start, end, path))
        adjacent.setdefault(start, []).append(index)
        adjacent.setdefault(end, []).append(index)

    used = set()
    for index, (start, end, path) in enumerate(edges):
        if index in used:
            continue
        used.add(index)
        chain = list(path)
        if len(adjacent[start]) != 2:
            continue
        while end != start and len(adjacent[end]) == 2:
            nxt = next((idx for idx in adjacent[end] if idx not in used), None)
            if nxt is None:
                break
            used.add(nxt)
            a, b, points = edges[nxt]
            if a == end:
                chain.extend(points[1:])
                end = b
            else:
                chain.extend(points[-2::-1])
                end = a
        if end == start:
            yield chain[:-1]


def _dxf_precise_holes(entities, scale):
    holes, outlines, open_paths = [], [], []
    tolerance = 0.001 / scale
    for kind, data in entities:
        if str(data.get("layer") or "").upper() in ("PANEL", "DIM"):
            continue
        mirror_ocs = data.get("230", 1) < 0
        if kind == "CIRCLE":
            if data.get("40", 0) > 0:
                if mirror_ocs:
                    data = {**data, "10": -data.get("10", 0)}
                holes.append(_entity_holes(kind, data, scale))
            continue
        if kind == "LINE":
            if all(k in data for k in ("10", "20", "11", "21")):
                open_paths.append([(data["10"], data["20"]), (data["11"], data["21"])])
            continue
        if kind in ("ARC", "ELLIPSE"):
            center = (data.get("10", 0), data.get("20", 0))
            if kind == "ARC":
                radius = data.get("40", 0)
                if radius <= 0:
                    continue
                major, minor = (radius, 0), (0, radius)
                start, stop = (math.radians(data.get(k, default))
                               for k, default in (("50", 0), ("51", 360)))
            else:
                major = (data.get("11", 0), data.get("21", 0))
                ratio = data.get("40", 1) * (-1 if mirror_ocs else 1)
                minor = (-major[1] * ratio, major[0] * ratio)
                start, stop = data.get("41", 0), data.get("42", math.tau)
            sweep = (stop - start) % math.tau
            closed = math.isclose(sweep, 0, abs_tol=1e-10)
            if closed and kind == "ARC":
                continue
            points = _sample_dxf_curve(center, major, minor, start,
                                       math.tau if closed else sweep, scale)
        else:
            raw = data.get("points") or []
            closed = bool(data.get("closed")) or (
                len(raw) > 2 and math.dist(raw[0], raw[-1]) <= tolerance)
            if not closed:
                # 开放多段线常与拆散前的 LINE 同时存在。按原顶点拆边，
                # 让拼接阶段去掉重合直线，同时保留凸度定义的圆弧。
                bulges = data.get("bulges") or []
                for index, (start, end) in enumerate(zip(raw, raw[1:])):
                    bulge = bulges[index] if index < len(bulges) else 0.0
                    edge = [start, *_bulge_arc_points(start, end, bulge, scale), end]
                    open_paths.append([(-x, y) for x, y in edge] if mirror_ocs else edge)
                continue
            points = _expand_polyline(raw, data.get("bulges"), closed, scale)
        if mirror_ocs and kind != "ELLIPSE":
            points = [(-x, y) for x, y in points]
        if len(points) >= 2:
            (outlines if closed else open_paths).append(points)
    outlines.extend(_join_dxf_outlines(open_paths, tolerance))
    for points in outlines:
        if math.dist(points[0], points[-1]) <= tolerance:
            points = points[:-1]
        if len(points) < 3:
            continue
        x0, y0 = min(x for x, _ in points), min(y for _, y in points)
        width = (max(x for x, _ in points) - x0) * scale
        height = (max(y for _, y in points) - y0) * scale
        if min(width, height) <= 0:
            continue
        holes.append({
            "kind": "custom", "x": x0 * scale, "y": y0 * scale, "w": width,
            "h": height, "rotation": 0, "scale": 1,
            "points": [[(x - x0) * scale, (y - y0) * scale] for x, y in points],
        })
    return holes


def _flatten_cutout_blocks(text):
    """展开模型空间里的块引用，保留变换后的弧和多段线。"""
    import ezdxf
    from ezdxf.lldxf.tagwriter import TagWriter

    def outlines(entities):
        for entity in entities:
            kind = entity.dxftype()
            if kind == "INSERT":
                for insert in entity.multi_insert() if entity.mcount > 1 else (entity,):
                    yield from outlines(insert.virtual_entities())
            elif kind in ("LINE", "ARC", "CIRCLE", "ELLIPSE", "POLYLINE", "LWPOLYLINE"):
                yield entity

    drawing = ezdxf.read(io.StringIO(text))
    stream = io.StringIO()
    stream.write("0\nSECTION\n2\nENTITIES\n")
    writer = TagWriter(stream, dxfversion=drawing.dxfversion, write_handles=False)
    for entity in outlines(drawing.modelspace()):
        entity.export_dxf(writer)
    stream.write("0\nENDSEC\n0\nEOF\n")
    return stream.getvalue()


def dxf_to_holes(text, scale=1.0, *, preserve_outline=False):
    """解析 DXF 的 ENTITIES：闭合多段线、圆、圆弧 → 自定义孔（1:1 mm 换算）。"""
    pairs = _dxf_pairs(text)
    # 只取 ENTITIES 段
    start, end = None, len(pairs)
    for i, (code, val) in enumerate(pairs):
        if code == 2 and val == "ENTITIES":
            start = i + 1
        elif start is not None and code == 0 and val == "ENDSEC":
            end = i
            break
    if start is None:
        return []
    if preserve_outline and any(code == 0 and value.upper() == "INSERT"
                                for code, value in pairs[start:end]):
        import ezdxf
        try:
            return dxf_to_holes(_flatten_cutout_blocks(text), scale, preserve_outline=True)
        except (ezdxf.DXFError, ValueError, RecursionError):
            # 部分 CAD 文件有损坏的块；仍可读取直接画在模型空间里的轮廓。
            pass
    entities = []
    i = start
    while i < end:
        code, val = pairs[i]
        if code != 0:
            i += 1
            continue
        kind = val.upper()
        if kind == "POLYLINE":
            # 旧式 POLYLINE：后续 VERTEX 直到 SEQEND
            data, points, bulges, closed = {}, [], [], False
            i += 1
            while i < end:
                c2, v2 = pairs[i]
                if c2 == 0 and v2.upper() == "SEQEND":
                    i += 1
                    break
                if c2 == 0 and v2.upper() == "VERTEX":
                    i += 1
                    vx = vy = vb = None
                    while i < end and pairs[i][0] != 0:
                        c3, v3 = pairs[i]
                        if c3 == 10:
                            vx = float(v3)
                        elif c3 == 20:
                            vy = float(v3)
                        elif c3 == 42:
                            try:
                                vb = float(v3)
                            except ValueError:
                                vb = None
                        i += 1
                    if vx is not None and vy is not None:
                        points.append((vx, vy))
                        bulges.append(vb or 0.0)
                    continue
                if c2 == 8:
                    data["layer"] = str(v2)
                if c2 == 70 and not data.get("closed"):
                    try:
                        data["closed"] = bool(int(v2) & 1)
                    except ValueError:
                        pass
                if preserve_outline and c2 == 230:
                    try:
                        data["230"] = float(v2)
                    except ValueError:
                        pass
                i += 1
            data["points"] = points
            data["bulges"] = bulges
            entities.append(("POLYLINE", data))
            continue
        if kind not in ("CIRCLE", "ARC", "LWPOLYLINE", "LINE", "ELLIPSE"):
            i += 1
            while i < end and pairs[i][0] != 0:
                i += 1
            continue
        data = {}
        if kind == "LWPOLYLINE":
            data["points"] = []
            data["bulges"] = []
        i += 1
        while i < end and pairs[i][0] != 0:
            c2, v2 = pairs[i]
            if kind == "LWPOLYLINE":
                if c2 == 10:
                    data.setdefault("_x", float(v2))
                elif c2 == 20:
                    data["points"].append((data.pop("_x", 0.0), float(v2)))
                    data["bulges"].append(0.0)
                elif c2 == 42 and data["points"]:
                    try:
                        data["bulges"][-1] = float(v2)
                    except ValueError:
                        pass
                elif c2 == 70:
                    try:
                        data["closed"] = bool(int(v2) & 1)
                    except ValueError:
                        pass
                elif c2 == 8:
                    data["layer"] = str(v2)
                elif preserve_outline and c2 == 230:
                    try:
                        data["230"] = float(v2)
                    except ValueError:
                        pass
                i += 1
                continue
            if c2 == 8:
                data["layer"] = str(v2)
            elif c2 in (10, 20, 11, 21, 40, 41, 42, 50, 51, 230):
                try:
                    data[str(c2)] = float(v2)
                except ValueError:
                    pass
            i += 1
        entities.append((kind, data))
    if preserve_outline:
        return _dxf_precise_holes(entities, float(scale or 1.0))
    # 由若干 LINE 首尾相接围成的轮廓（例如 4 条 LINE 画的正方形）
    segments = []
    for kind, data in entities:
        if kind == "LINE" and all(k in data for k in ("10", "20", "11", "21")):
            segments.append(((data["10"], data["20"]),
                             (data["11"], data["21"])))
    for loop in _chain_line_loops(segments):
        entities.append(("POLYLINE", {"points": loop, "closed": True,
                                      "layer": "LINE"}))
    holes = []
    for kind, data in entities:
        rec = _entity_holes(kind, data, float(scale or 1.0))
        if rec:
            holes.append(rec)
    return holes


def _dxf_decode_str(val):
    """还原 DXF 的 \\U+XXXX 中文转义。"""
    s = str(val or "")
    out = []
    i = 0
    while i < len(s):
        if (s[i] == "\\" and s[i:i + 2] == "\\U" and s[i + 2:i + 3] == "+"
                and len(s) >= i + 7):
            try:
                out.append(chr(int(s[i + 3:i + 7], 16)))
                i += 7
                continue
            except ValueError:
                pass
        out.append(s[i])
        i += 1
    return "".join(out)


def _dxf_fmt_value(kind, value):
    if kind == "radius":
        return "R%.1f mm" % value
    if kind == "diameter":
        return "Φ%.1f mm" % value
    return "%.1f mm" % value


def dxf_to_annotations(text, scale=1.0):
    """解析 DXF 的 ENTITIES 里 DIMENSION / TEXT / MTEXT → 烘焙标注列表。

    返回与 CustomHoleCanvas.export_dims() 同构的 dict：
    ``{kind, la, lb, ext:[p0,p1,...], text_pt, text, style}``。
    坐标按 scale 换算为 mm，随后由调用方归一到所属孔的局部坐标。
    """
    pairs = _dxf_pairs(text)
    start, end = None, len(pairs)
    for i, (code, val) in enumerate(pairs):
        if code == 2 and val == "ENTITIES":
            start = i + 1
        elif start is not None and code == 0 and val == "ENDSEC":
            end = i
            break
    if start is None:
        return []
    s = float(scale or 1.0)
    dim_style = {"font": "Microsoft YaHei", "size": 9.0, "color": "#d84315"}
    out = []

    def scaled(pt):
        return [float(pt[0]) * s, float(pt[1]) * s]

    i = start
    while i < end:
        code, val = pairs[i]
        if code != 0:
            i += 1
            continue
        kind = val.upper()
        if kind not in ("DIMENSION", "TEXT", "MTEXT"):
            i += 1
            continue
        data = {}
        i += 1
        while i < end and pairs[i][0] != 0:
            c2, v2 = pairs[i]
            if c2 in (1, 3):
                data[str(c2)] = data.get(str(c2), "") + _dxf_decode_str(v2)
            elif c2 in (10, 20, 11, 21, 13, 23, 14, 24, 15, 25,
                        40, 41, 42, 50, 70):
                try:
                    data[str(c2)] = (int(float(v2)) if c2 == 70
                                     else float(v2))
                except ValueError:
                    pass
            i += 1
        if kind in ("TEXT", "MTEXT"):
            if "10" not in data or "20" not in data:
                continue
            raw = (data.get("1") or "").strip()
            if not raw:
                continue
            height = float(data.get("40") or 3.5)
            out.append({
                "kind": "text",
                "la": scaled((data["10"], data["20"])),
                "lb": scaled((data["10"], data["20"])),
                "ext": [],
                "text": raw,
                "text_pt": scaled((data["10"], data["20"])),
                "style": {"font": "Microsoft YaHei",
                          "size": max(5.0, height * 72.0 / 25.4),
                          "color": "#37474f"},
            })
            continue
        # DIMENSION：70 低 3 位 = 0 线性 / 1 对齐 / 3 直径 / 4 半径
        dtype = int(data.get("70") or 0) & 0x07
        p1 = (data.get("13"), data.get("23"))
        p2 = (data.get("14"), data.get("24"))
        measure = float(data.get("42") or 0.0) * s
        override = (data.get("1") or "").strip()
        text_mid = (data.get("11"), data.get("21"))
        defpt = (data.get("10"), data.get("20"))
        center = (data.get("15"), data.get("25"))
        if dtype in (3, 4):
            c = center if None not in center else defpt
            p = defpt if None not in defpt else text_mid
            if None in c or None in p:
                continue
            radius = (measure if dtype == 4
                      else measure / 2.0 if measure else 0.0)
            if not radius:
                radius = math.hypot(p[0] - c[0], p[1] - c[1]) * s
            if dtype == 4:
                la = scaled(c)
                lb = scaled(p)
            else:
                la = scaled((2 * c[0] - p[0], 2 * c[1] - p[1]))
                lb = scaled(p)
            tp = (scaled(text_mid) if None not in text_mid else scaled(p))
            value = radius if dtype == 4 else radius * 2.0
            txt = (override.replace("<>", _dxf_fmt_value(
                "radius" if dtype == 4 else "diameter", value))
                if override else _dxf_fmt_value(
                    "radius" if dtype == 4 else "diameter", value))
            ext = []
            if dtype == 4 and tp != lb:
                ext = [lb, tp]
            out.append({"kind": "radius" if dtype == 4 else "diameter",
                        "la": la, "lb": lb, "ext": ext,
                        "text_pt": tp, "text": txt,
                        "style": dict(dim_style)})
            continue
        if None in p1 or None in p2:
            if None in defpt:
                continue
            p1 = defpt
            p2 = text_mid
        if None in p1 or None in p2:
            continue
        if not measure:
            measure = math.hypot(p2[0] - p1[0], p2[1] - p1[1]) * s
        tp = (scaled(text_mid) if None not in text_mid
              else scaled(defpt) if None not in defpt else scaled(p1))
        kind2 = "aligned" if dtype == 1 else "linear"
        txt = (override.replace("<>", _dxf_fmt_value("linear", measure))
               if override else _dxf_fmt_value("linear", measure))
        out.append({"kind": kind2, "la": scaled(p1), "lb": scaled(p2),
                    "ext": [], "text_pt": tp, "text": txt,
                    "style": dict(dim_style)})
    return out


def attach_annotations(holes, anns):
    """把 DXF 标注归一到所属孔的局部坐标；返回与 holes 对齐的 dims 列表。"""
    groups = [[] for _ in holes]
    if not holes:
        return groups
    for ann in anns or []:
        tp = ann.get("text_pt") or ann.get("la") or [0.0, 0.0]
        owner = None
        for idx, rec in enumerate(holes):
            x = float(rec.get("x") or 0.0)
            y = float(rec.get("y") or 0.0)
            w = float(rec.get("w") or 0.0)
            h = float(rec.get("h") or 0.0)
            if (x - 1.0 <= tp[0] <= x + w + 1.0
                    and y - 1.0 <= tp[1] <= y + h + 1.0):
                owner = idx
                break
        if owner is None:
            owner = 0
        ox = float(holes[owner].get("x") or 0.0)
        oy = float(holes[owner].get("y") or 0.0)
        item = json.loads(json.dumps(ann))
        for key in ("la", "lb", "text_pt"):
            if item.get(key):
                item[key] = [item[key][0] - ox, item[key][1] - oy]
        ext = annotation_extension_segments(item.get("ext"))
        item["ext"] = [[pt[0] - ox, pt[1] - oy] for segment in ext for pt in segment]
        groups[owner].append(item)
    return groups


def dxf_hole_contours(holes, *, exact_circles=True):
    """DXF 解析记录还原成原图坐标下的闭合轮廓。"""
    rings = []
    for rec in holes:
        x, y = float(rec["x"]), float(rec["y"])
        if rec["kind"] == "circle":
            r = float(rec["d"]) / 2.0
            cx, cy = x + r, y + r
            if exact_circles:
                ring = _sample_dxf_curve((cx, cy), (r, 0), (0, r), 0, math.tau, 1.0)[:-1]
            else:
                ring = [(cx + r * math.cos(i * math.tau / 48),
                         cy + r * math.sin(i * math.tau / 48)) for i in range(48)]
        else:
            ring = [(x + px, y + py) for px, py in rec.get("points") or []]
        if len(ring) >= 3:
            rings.append(ring)
    return rings


def _rounded_points(w, h, r, seg=6):
    """圆角矩形采样点（逆时针，局部坐标 0..w / 0..h）。"""
    w, h = float(w), float(h)
    r = max(0.0, min(float(r), min(w, h) / 2.0))
    if r <= 0:
        return [(0, 0), (w, 0), (w, h), (0, h)]
    pts = []
    centers = [(r, r, 180, 270), (w - r, r, 270, 360),
               (w - r, h - r, 0, 90), (r, h - r, 90, 180)]
    for cx, cy, a0, a1 in centers:
        for i in range(seg + 1):
            ang = math.radians(a0 + (a1 - a0) * i / seg)
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def _hole_points(rec):
    """孔记录的轮廓点（面坐标，已应用旋转）；刻线返回两端点，中心十字返回 2 条线。"""
    kind = rec.get("kind") or "rect"
    pts = rec.get("points") or []
    try:
        if isinstance(pts, str):
            pts = json.loads(pts)
    except (json.JSONDecodeError, TypeError):
        pts = []
    return pts


def line_endpoints(rec):
    """刻线的两个端点（绝对面坐标）；不是刻线返回 []。"""
    if (rec.get("kind") or "") != "line":
        return []
    pts = _hole_points(rec)
    if len(pts) < 2:
        return []
    x, y = float(rec.get("x") or 0), float(rec.get("y") or 0)
    return [(x + float(pts[0][0]), y + float(pts[0][1])),
            (x + float(pts[1][0]), y + float(pts[1][1]))]


def cross_segments(rec):
    """中心十字的两条线段（绝对面坐标）；不是中心十字返回 []。"""
    if (rec.get("kind") or "") != "cross":
        return []
    x, y, w, h = hole_bbox(rec)
    cx, cy = x + w / 2.0, y + h / 2.0
    hd = min(w, h) / 2.0
    return [((cx - hd, cy), (cx + hd, cy)), ((cx, cy - hd), (cx, cy + hd))]


def _hole_polygons(hole):
    """各闭合轮廓在板面上的坐标。"""
    kind = hole.get("kind") or "rect"
    if kind in ("line", "cross"):
        return []
    if kind in ("custom", "imported"):
        return placed_hole_contours(hole)
    x, y, bw, bh = hole_bbox(hole)
    w, h = float(hole.get("w") or 0), float(hole.get("h") or 0)
    radius = min(w, h) / 2 if kind == "slot" else hole.get("r") or 0
    angle = math.radians(int(round(float(hole.get("rotation") or 0))) % 360)
    c, s = math.cos(angle), math.sin(angle)
    cx, cy = x + bw / 2, y + bh / 2
    return [[(cx + (px - w / 2) * c - (py - h / 2) * s,
              cy + (px - w / 2) * s + (py - h / 2) * c)
             for px, py in _rounded_points(w, h, radius)]]


def _draw_pdf_contours(page, rings, map_point):
    if not rings:
        return
    shape = page.new_shape()
    for ring in rings:
        pts = [map_point(p) for p in ring]
        shape.draw_polyline([*pts, pts[0]])
    shape.finish(color=(0, 0, 0), fill=(0.82, 0.9, 0.95),
                 even_odd=True, closePath=False, width=0.8)
    shape.commit()


class _DxfWriter:
    def __init__(self):
        self.lines = []

    def add(self, code, value):
        self.lines.append(str(code))
        self.lines.append(str(value))

    def text(self):
        return "\n".join(self.lines) + "\n"


def _write_polyline(w, layer, points, closed=True):
    w.add(0, "POLYLINE")
    w.add(8, layer)
    w.add(66, 1)
    w.add(70, 1 if closed else 0)
    w.add(10, 0.0)
    w.add(20, 0.0)
    w.add(30, 0.0)
    for x, y in points:
        w.add(0, "VERTEX")
        w.add(8, layer)
        w.add(10, "%.6f" % x)
        w.add(20, "%.6f" % y)
        w.add(30, 0.0)
        w.add(70, 0)
    w.add(0, "SEQEND")
    w.add(8, layer)


def _write_dxf_line(w, layer, p1, p2):
    w.add(0, "LINE")
    w.add(8, layer)
    w.add(10, "%.6f" % p1[0]); w.add(20, "%.6f" % p1[1]); w.add(30, 0.0)
    w.add(11, "%.6f" % p2[0]); w.add(21, "%.6f" % p2[1]); w.add(31, 0.0)


def export_dxf(path, board_w, board_h, holes):
    """导出 R12 兼容 DXF：PANEL（板面）/ HOLES（每孔一个实体）/ DIM（标注）。"""
    w = _DxfWriter()
    w.add(0, "SECTION"); w.add(2, "HEADER")
    w.add(9, "$ACADVER"); w.add(1, "AC1009")
    w.add(9, "$INSUNITS"); w.add(70, 4)
    w.add(0, "ENDSEC")
    w.add(0, "SECTION"); w.add(2, "TABLES")
    w.add(0, "TABLE"); w.add(2, "LAYER"); w.add(70, 3)
    for name, color in (("PANEL", 7), ("HOLES", 5), ("DIM", 2)):
        w.add(0, "LAYER"); w.add(2, name); w.add(70, 0); w.add(62, color)
        w.add(6, "CONTINUOUS")
    w.add(0, "ENDTAB"); w.add(0, "ENDSEC")
    w.add(0, "SECTION"); w.add(2, "ENTITIES")
    _write_polyline(w, "PANEL", [(0, 0), (board_w, 0), (board_w, board_h),
                                 (0, board_h)])
    for hole in holes:
        kind = hole.get("kind") or "rect"
        if kind == "circle":
            x, y, bw, bh = hole_bbox(hole)
            w.add(0, "CIRCLE"); w.add(8, "HOLES")
            w.add(10, "%.6f" % (x + bw / 2.0))
            w.add(20, "%.6f" % (y + bh / 2.0))
            w.add(30, 0.0)
            w.add(40, "%.6f" % (bw / 2.0))
        elif kind == "line":
            ends = line_endpoints(hole)
            if len(ends) == 2:
                _write_dxf_line(w, "HOLES", ends[0], ends[1])
        elif kind == "cross":
            for p1, p2 in cross_segments(hole):
                _write_dxf_line(w, "HOLES", p1, p2)
        elif kind == "text":
            meta = text_meta(hole)
            size = float(meta["size"])
            tx, ty, tw, th = hole_bbox(hole)
            for i, line in enumerate(str(hole.get("label") or "").split("\n")):
                w.add(0, "TEXT"); w.add(8, "DIM")
                w.add(10, "%.6f" % tx)
                w.add(20, "%.6f" % (ty + th - size * (i + 0.8)))
                w.add(30, 0.0)
                w.add(40, "%.6f" % size)
                w.add(1, _dxf_text(line))
                w.add(72, 0)
        else:
            for ring in _hole_polygons(hole):
                _write_polyline(w, "HOLES", ring)
    w.add(0, "ENDSEC"); w.add(0, "EOF")
    with open(path, "w", encoding="ascii", errors="ignore") as f:
        f.write(w.text())


def write_custom_shape_dxf(path, name, width, height, points):
    """把自定义孔轮廓导出为 DXF（闭合 POLYLINE + 名称文字）。"""
    rings = hole_contours(points) or [[(0.0, 0.0), (float(width), 0.0),
                                      (float(width), float(height)), (0.0, float(height))]]
    w = _DxfWriter()
    w.add(0, "SECTION"); w.add(2, "HEADER")
    w.add(9, "$ACADVER"); w.add(1, "AC1009")
    w.add(9, "$INSUNITS"); w.add(70, 4)
    w.add(0, "ENDSEC")
    w.add(0, "SECTION"); w.add(2, "TABLES")
    w.add(0, "TABLE"); w.add(2, "LAYER"); w.add(70, 2)
    for layer, color in (("HOLES", 5), ("DIM", 2)):
        w.add(0, "LAYER"); w.add(2, layer); w.add(70, 0); w.add(62, color)
        w.add(6, "CONTINUOUS")
    w.add(0, "ENDTAB"); w.add(0, "ENDSEC")
    w.add(0, "SECTION"); w.add(2, "ENTITIES")
    for ring in rings:
        _write_polyline(w, "HOLES", ring)
    if name:
        w.add(0, "TEXT"); w.add(8, "DIM")
        w.add(10, "0.000000")
        w.add(20, "%.6f" % (float(height) + 3.0))
        w.add(30, 0.0)
        w.add(40, 4.0)
        w.add(1, _dxf_text(name))
        w.add(72, 0)
    w.add(0, "ENDSEC"); w.add(0, "EOF")
    with open(path, "w", encoding="ascii", errors="ignore") as f:
        f.write(w.text())


def _mm_to_pt(v):
    return float(v) * 72.0 / 25.4


def export_pdf(path, board_w, board_h, holes, show_dims=True):
    """输出板面范围的 PDF（白底，无灰色画布背景）。"""
    import fitz
    doc = fitz.open()
    page = doc.new_page(width=_mm_to_pt(board_w), height=_mm_to_pt(board_h))
    ph = page.rect.height
    panel = fitz.Rect(0, 0, _mm_to_pt(board_w), ph)
    page.draw_rect(panel, color=(0, 0, 0), width=0.8)
    for hole in holes:
        kind = hole.get("kind") or "rect"
        x, y, bw, bh = hole_bbox(hole)
        rect = fitz.Rect(_mm_to_pt(x), ph - _mm_to_pt(y + bh),
                         _mm_to_pt(x + bw), ph - _mm_to_pt(y))
        if kind == "circle":
            cx = _mm_to_pt(x + bw / 2.0)
            cy = ph - _mm_to_pt(y + bh / 2.0)
            page.draw_circle((cx, cy), _mm_to_pt(bw / 2.0),
                             color=(0, 0, 0), fill=(0.82, 0.9, 0.95), width=0.8)
        elif kind in ("rect", "slot"):
            w_mm = float(hole.get("w") or bw or 0)
            h_mm = float(hole.get("h") or bh or 0)
            if kind == "slot":
                r_mm = min(w_mm, h_mm) / 2.0
            else:
                r_mm = min(float(hole.get("r") or 0), w_mm / 2.0, h_mm / 2.0)
            # PyMuPDF 的 radius 是“短边的 0–0.5 比例”，不能传毫米/点数
            short_pt = min(rect.width, rect.height)
            radius = (r_mm * 72.0 / 25.4 / short_pt) if short_pt > 0 else 0.0
            radius = max(0.0, min(0.5, radius))
            kwargs = dict(color=(0, 0, 0), fill=(0.82, 0.9, 0.95), width=0.8)
            if radius > 0:
                kwargs["radius"] = radius
            try:
                page.draw_rect(rect, **kwargs)
            except TypeError:
                kwargs.pop("radius", None)
                page.draw_rect(rect, **kwargs)
        elif kind == "line":
            ends = line_endpoints(hole)
            if len(ends) == 2:
                page.draw_line((_mm_to_pt(ends[0][0]), ph - _mm_to_pt(ends[0][1])),
                               (_mm_to_pt(ends[1][0]), ph - _mm_to_pt(ends[1][1])),
                               color=(0, 0, 0), width=1.0)
        elif kind == "cross":
            for p1, p2 in cross_segments(hole):
                page.draw_line((_mm_to_pt(p1[0]), ph - _mm_to_pt(p1[1])),
                               (_mm_to_pt(p2[0]), ph - _mm_to_pt(p2[1])),
                               color=(0, 0, 0), width=1.0)
        elif kind == "text":
            meta = text_meta(hole)
            size = float(meta["size"])
            lx, ly, _lw, lh = hole_bbox(hole)
            rgb = QColor(meta["color"])
            col = (rgb.redF(), rgb.greenF(), rgb.blueF())
            for i, line in enumerate(str(hole.get("label") or "").split("\n")):
                baseline = ly + lh - size * 0.8 - i * size * 1.25
                pos = (_mm_to_pt(lx), ph - _mm_to_pt(baseline))
                try:
                    page.insert_text(pos, line, fontsize=size * 72.0 / 25.4,
                                     color=col, fontname="china-s")
                except Exception:
                    page.insert_text(pos, line, fontsize=size * 72.0 / 25.4,
                                     color=col)
        else:
            _draw_pdf_contours(page, _hole_polygons(hole),
                               lambda p: (_mm_to_pt(p[0]), ph - _mm_to_pt(p[1])))
    if show_dims:
        # 与画布同源：孔名在上、尺寸在下（复用 hole_annotation_text）
        for idx, hole in annotated_holes(holes):
            x, y, bw, bh = hole_bbox(hole)
            name, dim_text = hole_annotation_text(hole, idx)
            name = hole_annotation_name(hole, idx)
            try:
                page.insert_text(
                    (_mm_to_pt(x),
                     ph - _mm_to_pt(y + bh + HOLE_NAME_BASELINE_UP)),
                    name, fontsize=_mm_to_pt(HOLE_NAME_MM),
                    color=(0.22, 0.28, 0.31), fontname="china-s")
                if dim_text:
                    page.insert_text(
                        (_mm_to_pt(x),
                         ph - _mm_to_pt(y - HOLE_DIM_BASELINE_DOWN)),
                        dim_text, fontsize=_mm_to_pt(HOLE_DIM_MM),
                        color=(0.0, 0.54, 0.48), fontname="china-s")
            except Exception:
                pass
    doc.save(path)
    doc.close()


# ========================================================================
# 整体工程图导出：主 / 俯 / 仰 / 左 / 右 / 后 六视图
# ========================================================================
EXPORT_VIEW_ORDER = [
    ("front", "主视图"),
    ("top", "俯视图"),
    ("bottom", "仰视图"),
    ("left", "左视图"),
    ("right", "右视图"),
    ("back", "后视图"),
]

# 背视 / 左视在展开图中左右镜像（与三维 face_world 约定一致）
VIEW_MIRROR_X = ("back", "left")


def _round_rect_points(x0, y0, x1, y1, r, seg=6):
    """圆角矩形轮廓点列（逆时针，DXF / PDF 共用）；r 自动收敛到短边一半。"""
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    w, h = x1 - x0, y1 - y0
    r = max(0.0, min(float(r or 0), w / 2.0, h / 2.0))
    if r <= 0:
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    pts = []
    centers = [(x0 + r, y0 + r, 180, 270), (x1 - r, y0 + r, 270, 360),
               (x1 - r, y1 - r, 0, 90), (x0 + r, y1 - r, 90, 180)]
    for cx, cy, a0, a1 in centers:
        for i in range(seg + 1):
            ang = math.radians(a0 + (a1 - a0) * i / seg)
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def _clip_seg_rect(p1, p2, x0, y0, x1, y1):
    """Liang–Barsky：线段裁剪到矩形，完全在外返回 None。"""
    if x0 > x1:
        x0, x1 = x1, x0
    if y0 > y1:
        y0, y1 = y1, y0
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, p1[0] - x0), (dx, x1 - p1[0]),
                 (-dy, p1[1] - y0), (dy, y1 - p1[1])):
        if abs(p) < 1e-12:
            if q < 0:
                return None
            continue
        r = q / p
        if p < 0:
            if r > t1:
                return None
            if r > t0:
                t0 = r
        else:
            if r < t0:
                return None
            if r < t1:
                t1 = r
    if t1 - t0 < 1e-9:
        return None
    return ((p1[0] + dx * t0, p1[1] + dy * t0),
            (p1[0] + dx * t1, p1[1] + dy * t1))


def _hatch_segments(x0, y0, w, h, df, step=10.0):
    """柜门边框区域（矩形扣掉内区）内的 45° 交叉斜线线段列表。"""
    df = max(0.0, min(float(df or 0), w / 2.0, h / 2.0))
    if df <= 0 or w <= 0 or h <= 0:
        return []
    bands = [(x0, y0, x0 + w, y0 + df),
             (x0, y0 + h - df, x0 + w, y0 + h),
             (x0, y0 + df, x0 + df, y0 + h - df),
             (x0 + w - df, y0 + df, x0 + w, y0 + h - df)]
    segs = []
    step = max(4.0, float(step or 10.0))
    c = x0 - h
    while c <= x0 + w:
        for dy in (1.0, -1.0):
            p1 = (c, y0)
            p2 = (c + h, y0 + dy * h)
            for rx0, ry0, rx1, ry1 in bands:
                clip = _clip_seg_rect(p1, p2, rx0, ry0, rx1, ry1)
                if clip is not None:
                    segs.append(clip)
        c += step
    return segs


def build_assembly_views(store, cabinet_id):
    """生成六视图布局：主视图居中，俯/仰在上下，左/右在左右，后视图独列。"""
    cab = store.cabinet(cabinet_id) or {}
    W = float(cab.get("w") or 0) or 400.0
    H = float(cab.get("h") or 0) or 600.0
    D = float(cab.get("d") or 0) or 200.0
    gap = max(30.0, 0.12 * max(W, H, D))
    centers = {
        "front": (0.0, 0.0),
        "top": (0.0, H / 2.0 + gap + D / 2.0),
        "bottom": (0.0, -(H / 2.0 + gap + D / 2.0)),
        "left": (-(W / 2.0 + gap + D / 2.0), 0.0),
        "right": (W / 2.0 + gap + D / 2.0, 0.0),
        "back": (W + D + 3.0 * gap, 0.0),
    }
    shell = store.shell_config(cabinet_id) or {}
    door_frame = door_frame_width(shell)
    views = []
    # 正面：双开门时拆成「主左 / 主右」两个并列主视图
    front_keys = front_faces(shell)
    if len(front_keys) > 1:
        # 两扇门并排，中间只留真实门缝（与柜体门缝一致）
        pair_gap = max(0.0, float(shell.get("door_gap") or 0))
        sizes = [face_hole_size(cab, key, None, shell) for key in front_keys]
        cursor = -(sum(s[0] for s in sizes) + pair_gap * (len(sizes) - 1)) / 2.0
        for key, (vw, vh) in zip(front_keys, sizes):
            label = face_view_note(key).split("（")[0] or key
            views.append({
                "face": key, "label": label,
                "x0": cursor, "y0": -vh / 2.0,
                "w": vw, "h": vh,
                "holes": store.holes(cabinet_id, key),
                "dims": store.dims(cabinet_id, key),
                "door_frame": door_frame,
            })
            cursor += vw + pair_gap
    else:
        face = front_keys[0]
        conf = store.face_config(cabinet_id, face)
        # 主视图尺寸与画布完全一致：按整扇门尺寸出图，安装板只是板面上的零件
        vw, vh = face_hole_size(cab, face, conf, shell)
        cx, cy = centers[face]
        views.append({
            "face": face, "label": "主视图",
            "x0": cx - vw / 2.0, "y0": cy - vh / 2.0,
            "w": vw, "h": vh, "holes": store.holes(cabinet_id, face),
            "dims": store.dims(cabinet_id, face),
            "door_frame": door_frame,
        })
    for face, label in EXPORT_VIEW_ORDER:
        if face == "front":
            continue
        conf = store.face_config(cabinet_id, face)
        # 与画布一致：视图尺寸始终是板面尺寸（安装板不改变板面）
        vw, vh = face_hole_size(cab, face, conf, shell)
        cx, cy = centers[face]
        holes = store.holes(cabinet_id, face)
        views.append({
            "face": face, "label": label,
            "x0": cx - vw / 2.0, "y0": cy - vh / 2.0,
            "w": vw, "h": vh, "holes": holes,
            "dims": store.dims(cabinet_id, face),
        })
    # 有边缘框时：边框属于柜体背面，直接并入后视图四周，不再单独输出边框视图
    if int(shell.get("frame_on") or 0):
        fw = max(0.0, float(shell.get("frame_w") or 0))
        fr = max(0.0, float(shell.get("frame_r") or 0))
        sides = [s for s in (shell.get("frame_sides") or [])
                 if s in ("left", "right", "top", "bottom")]
        back = next((v for v in views if v["face"] == "back"), None)
        if back is not None and fw > 0 and sides:
            bw, bh = back["w"], back["h"]
            bands = []
            for side in sides:
                if side == "left":
                    band = {"face": "frame_left", "x0": back["x0"] + bw,
                            "y0": back["y0"], "w": fw, "h": bh}
                elif side == "right":
                    band = {"face": "frame_right", "x0": back["x0"] - fw,
                            "y0": back["y0"], "w": fw, "h": bh}
                elif side == "top":
                    band = {"face": "frame_top", "x0": back["x0"],
                            "y0": back["y0"] + bh, "w": bw, "h": fw}
                else:
                    band = {"face": "frame_bottom", "x0": back["x0"],
                            "y0": back["y0"] - fw, "w": bw, "h": fw}
                band.update({
                    "label": "",
                    "holes": store.holes(cabinet_id, band["face"]),
                    "dims": store.dims(cabinet_id, band["face"]),
                    "no_size": True,
                    "merged": True,
                    # 边框局部坐标 → 后视图坐标：沿柜体边镜像后贴到后视图外侧
                    "mapper": (lambda pt, b=band: (
                        b["x0"] + b["w"] - float(pt[0]),
                        b["y0"] + float(pt[1]))),
                })
                bands.append(band)
            views.extend(bands)
            if len(sides) == 4 and fr > 0:
                # 四边齐全时外轮廓是一个整体圆角矩形，内部不画分隔线
                back["outer"] = {
                    "x0": back["x0"] - fw, "y0": back["y0"] - fw,
                    "w": bw + 2.0 * fw, "h": bh + 2.0 * fw,
                    "r": min(fr, fw, bw / 2.0, bh / 2.0)}
                for band in bands:
                    band["no_outline"] = True
            back["merged_frame"] = True
    margin = max(20.0, gap * 0.6)
    xs0 = min(v["x0"] for v in views)
    ys0 = min(v["y0"] for v in views)
    xs1 = max(v["x0"] + v["w"] for v in views)
    ys1 = max(v["y0"] + v["h"] for v in views)
    dx, dy = margin - xs0, margin - ys0
    for v in views:
        v["x0"] += dx
        v["y0"] += dy
        outer = v.get("outer")
        if outer:
            outer["x0"] += dx
            outer["y0"] += dy
    total_w = (xs1 - xs0) + 2.0 * margin
    total_h = (ys1 - ys0) + 2.0 * margin + 12.0
    # 关联零部件的括号行：导出时按布局项实时生成文字（与画布同源）
    for view in views:
        attach_part_text(store, cabinet_id, view.get("holes") or [])
    return views, total_w, total_h


def view_face_point(view, pt):
    """面内坐标（左下角原点，Y 向上）→ 工程图坐标（Y 向上）。"""
    mapper = view.get("mapper")
    if mapper is not None:
        return mapper((float(pt[0]), float(pt[1])))
    x, y = float(pt[0]), float(pt[1])
    if view["face"] in VIEW_MIRROR_X:
        x = view["w"] - x
    return (view["x0"] + x, view["y0"] + y)


def assembly_face_dims(dims, holes, pw, ph, margin=0.0, *, db=None):
    """数据库标注意义 → 可直接绘制的线段 / 文字（面内坐标）。

    margin 为柜门边框宽度：柜面边参照可开孔区域的内沿，与画布一致。
    """
    by_id = {h.get("id"): h for h in holes}
    m = max(0.0, float(margin or 0))
    default_size = default_dimension_size(db=db)
    out = []
    for dim in dims or []:
        axis = dim.get("axis") or "x"
        size = _dim_style(dim).get("size") or default_size
        offset = _dim_offset(dim)
        if (dim.get("ref_type") or "") == "free":
            # 边缘 ↔ 边缘：柜体边按当前板面尺寸解析，无驱动孔位
            resolved = free_dim_points(dim, pw, ph, m)
            if resolved is None:
                continue
            a, b, value = resolved
            out.append({"axis": axis, "a": a, "b": b, "value": value,
                        "size": size, "offset": offset})
            continue
        hole = by_id.get(dim.get("hole_id"))
        if hole is None:
            continue
        if (dim.get("ref_type") or "") == "self":
            # 同一孔的两条边：随孔位重算
            xa, ya = anchor_pair(dim.get("hole_anchor"))
            xb, yb = anchor_pair(dim.get("ref_anchor"))
            p1 = (hole_anchor_coord(hole, "x", xa),
                  hole_anchor_coord(hole, "y", ya))
            p2 = (hole_anchor_coord(hole, "x", xb),
                  hole_anchor_coord(hole, "y", yb))
            a, b = p1, p2
            if axis == "aligned":
                value = math.hypot(p1[0] - p2[0], p1[1] - p2[1])
            elif axis == "y":
                value = abs(p1[1] - p2[1])
            else:
                value = abs(p1[0] - p2[0])
            out.append({"axis": axis, "a": a, "b": b, "value": value,
                        "size": size, "offset": offset})
            continue
        if axis == "r":
            x, y, bw, bh = hole_bbox(hole)
            r = min(float(hole.get("w") or bw), float(hole.get("h") or bh)) / 2.0
            center = (x + bw / 2.0, y + bh / 2.0)
            arc = dim.get("ref_anchor") or ""
            if (hole.get("kind") or "") == "slot" and arc in ("c1", "c2"):
                cs = slot_arc_centers(hole)
                if len(cs) == 2:
                    center = cs[0 if arc == "c1" else 1]
            special = dim.get("hole_anchor") or "radius"
            out.append({"special": special, "center": center, "r": r, "size": size,
                        "value": r if special == "radius" else 2.0 * r})
            continue
        if axis == "aligned":
            ref = by_id.get(dim.get("ref_hole_id"))
            if ref is None:
                continue
            xa, ya = anchor_pair(dim.get("hole_anchor"))
            xb, yb = anchor_pair(dim.get("ref_anchor"))
            a = (hole_anchor_coord(hole, "x", xa),
                 hole_anchor_coord(hole, "y", ya))
            b = (hole_anchor_coord(ref, "x", xb),
                 hole_anchor_coord(ref, "y", yb))
            out.append({"axis": "aligned", "a": a, "b": b, "size": size, "offset": offset,
                        "value": math.hypot(a[0] - b[0], a[1] - b[1])})
            continue
        resolved = _linear_dim_points(dim, by_id, (m, m, pw - m, ph - m))
        if resolved is not None:
            a, b, value = resolved
            origin = (_dim_saved_point(dim, "pt_a")
                      if "|" not in (dim.get("hole_anchor") or "") else None)
            out.append({"axis": axis, "a": a, "b": b, "value": value,
                        "size": size, "offset": offset, "layout_origin": origin})
    return out


def assembly_custom_dims(hole):
    """自定义孔里烘焙的标注 → 面内线段 / 文字（跟随孔的缩放与旋转）。"""
    dims = hole.get("dims") or []
    try:
        if isinstance(dims, str):
            dims = json.loads(dims)
    except (json.JSONDecodeError, TypeError):
        dims = []
    if not dims:
        return []
    sc = float(hole.get("scale") or 1)
    x, y, bw, bh = hole_bbox(hole)
    hw = float(hole.get("w") or 0) * sc / 2.0
    hh = float(hole.get("h") or 0) * sc / 2.0
    if hole.get("kind") == "imported":
        cx = float(hole.get("x") or 0) + hw
        cy = float(hole.get("y") or 0) + hh
    else:
        cx, cy = x + bw / 2.0, y + bh / 2.0
    ang = math.radians(float(hole.get("rotation") or 0))
    ca, sa = math.cos(ang), math.sin(ang)

    def M(pt):
        px, py = float(pt[0]) * sc - hw, float(pt[1]) * sc - hh
        return (cx + px * ca - py * sa, cy + px * sa + py * ca)

    out = []
    for dim in dims:
        la, lb = dim.get("la"), dim.get("lb")
        line = (M(la), M(lb)) if la and lb else None
        ext = [(M(a), M(b)) for a, b in annotation_extension_segments(dim.get("ext"))]
        tp = dim.get("text_pt")
        out.append({"line": line, "ext": ext,
                    "text": dim.get("text") or "",
                    "text_pt": M(tp) if tp else None})
    return out


def _dxf_text_at(w, layer, pt, text, height=3.5, centered=False, angle=0.0):
    """写一个 DXF TEXT；centered=True 时以 pt 为水平中点。"""
    w.add(0, "TEXT"); w.add(8, layer)
    w.add(10, "%.6f" % pt[0])
    w.add(20, "%.6f" % pt[1])
    w.add(30, 0.0)
    w.add(40, "%.4f" % height)
    w.add(1, _dxf_text(text))
    if abs(angle) > 1e-9:
        w.add(50, "%.4f" % angle)
    w.add(72, 1 if centered else 0)
    if centered:
        w.add(11, "%.6f" % pt[0])
        w.add(21, "%.6f" % pt[1])
        w.add(31, 0.0)


def _dxf_face_size(w, view):
    """在该视图外圈标注整体宽 / 高（便于查看当前面尺寸）。"""
    x0, y0, vw, vh = view["x0"], view["y0"], view["w"], view["h"]
    yd = y0 - 11.0
    _write_dxf_line(w, "DIM", (x0, y0), (x0, yd))
    _write_dxf_line(w, "DIM", (x0 + vw, y0), (x0 + vw, yd))
    _write_dxf_line(w, "DIM", (x0, yd), (x0 + vw, yd))
    for px in (x0, x0 + vw):
        _write_dxf_line(w, "DIM", (px, yd - 2.0), (px, yd + 2.0))
    _dxf_text_at(w, "TEXT", (x0 + vw / 2.0, yd - 5.0),
                 "宽 %.1f mm" % vw, 4.0, centered=True)
    xd = x0 - 11.0
    _write_dxf_line(w, "DIM", (x0, y0), (xd, y0))
    _write_dxf_line(w, "DIM", (x0, y0 + vh), (xd, y0 + vh))
    _write_dxf_line(w, "DIM", (xd, y0), (xd, y0 + vh))
    for py in (y0, y0 + vh):
        _write_dxf_line(w, "DIM", (xd - 2.0, py), (xd + 2.0, py))
    _dxf_text_at(w, "TEXT", (xd - 4.0, y0 + vh / 2.0),
                 "高 %.1f mm" % vh, 4.0, centered=True, angle=90.0)


def _layout_hole_dimension(dim):
    axis = dim.get("axis") or "x"
    kind = "aligned" if axis == "aligned" else "linear"
    a = dim["a"]
    ox, oy = dim.get("offset") or (0.0, 0.0)
    origin = dim.get("layout_origin")
    if origin is not None:
        # 旧标注的摆放偏移是相对首次点击位置保存的。
        ox += origin[0] - a[0]
        oy += origin[1] - a[1]
    return dimension_layout(a, dim["b"], kind, axis, (ox, oy))


def _assembly_dim_geometry(view, dim):
    """PDF 和 DXF 共用的延长线、尺寸线、刻度和文字位置。"""
    if dim.get("special"):
        c = view_face_point(view, dim["center"])
        end = (c[0] + float(dim.get("r") or 0), c[1])
        text = ("R%.1f mm" if dim["special"] == "radius" else "Φ%.1f mm") % dim["value"]
        return [(c, end)], ((end[0] + 8, c[1]), text, 0)
    a, b, ext, mid = _layout_hole_dimension(dim)
    pa, pb = view_face_point(view, a), view_face_point(view, b)
    mid = view_face_point(view, mid)
    lines = [(view_face_point(view, p), view_face_point(view, q)) for p, q in ext]
    lines.append((pa, pb))
    axis = dim.get("axis")
    angle = 90 if axis == "y" else 0
    if axis == "aligned":
        dx, dy = pb[0] - pa[0], pb[1] - pa[1]
        length = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / length, dx / length
        if ny < 0:
            nx, ny = -nx, -ny
        label = (mid[0] + nx * 5, mid[1] + ny * 5)
    elif axis == "x":
        nx, ny = 0, 1
        label = (mid[0], mid[1] + 5)
    else:
        nx, ny = 1, 0
        label = (mid[0] - 3, mid[1])
    for x, y in (pa, pb):
        lines.append(((x - nx * 3, y - ny * 3), (x + nx * 3, y + ny * 3)))
    return lines, (label, "%.1f mm" % dim["value"], angle)


def _dxf_dim_entities(w, view, dim):
    height = 2.8 * float(dim["size"]) / DIMENSION_SIZE_DEFAULT
    lines, (point, text, angle) = _assembly_dim_geometry(view, dim)
    for a, b in lines:
        _write_dxf_line(w, "DIM", a, b)
    _dxf_text_at(w, "DIM", point, text, height, centered=True, angle=angle)


def _assembly_hole_labels(view, hole, index, defaults, total_h):
    """Place hole labels in sheet coordinates shared by PDF and DXF."""
    _, dim_text = hole_annotation_text(hole, index)
    style = name_style(hole, defaults[bool(hole_part_text(hole))])
    x0, y0, vw, vh = view["x0"], view["y0"], view["w"], view["h"]
    x, y, bw, bh = hole_bbox(hole)
    cx, cy = view_face_point(view, (x + bw / 2.0, y))
    bbox = (cx - x0 - bw / 2.0, cy - y0, bw, bh)
    for text, above in ((hole_annotation_name(hole, index), True), (dim_text, False)):
        if text:
            item = _hole_label_item(text, style)
            local = _hole_label_position(item, bbox, vw, vh, above=above)
            item.setPos(x0 + local.x(), total_h - y0 - vh + local.y())
            yield item, "TEXT" if above else "DIM"


def _assembly_note_item(view, hole, total_h):
    from types import SimpleNamespace

    item = HoleTextItem(SimpleNamespace(board_h=view["h"]), hole)
    x, y, bw, bh = hole_bbox(item.rec)
    cx, cy = view_face_point(view, (x + bw / 2.0, y + bh))
    item.setPos(cx - bw / 2.0, total_h - cy)
    return item


def _dxf_hole_entities(w, view, hole):
    kind = hole.get("kind") or "rect"
    if kind == "circle":
        x, y, bw, bh = hole_bbox(hole)
        c = view_face_point(view, (x + bw / 2.0, y + bh / 2.0))
        w.add(0, "CIRCLE"); w.add(8, "HOLES")
        w.add(10, "%.6f" % c[0]); w.add(20, "%.6f" % c[1]); w.add(30, 0.0)
        w.add(40, "%.6f" % (bw / 2.0))
    elif kind == "line":
        ends = line_endpoints(hole)
        if len(ends) == 2:
            _write_dxf_line(w, "HOLES", view_face_point(view, ends[0]),
                            view_face_point(view, ends[1]))
    elif kind == "cross":
        for p1, p2 in cross_segments(hole):
            _write_dxf_line(w, "HOLES", view_face_point(view, p1),
                            view_face_point(view, p2))
    elif kind != "text":
        for ring in _hole_polygons(hole):
            _write_polyline(w, "HOLES", [view_face_point(view, p) for p in ring])
    # 自定义孔内部标注
    for prim in assembly_custom_dims(hole):
        if prim["line"]:
            _write_dxf_line(w, "DIM", view_face_point(view, prim["line"][0]),
                            view_face_point(view, prim["line"][1]))
        for seg in prim["ext"]:
            _write_dxf_line(w, "DIM", view_face_point(view, seg[0]),
                            view_face_point(view, seg[1]))
        if prim["text"] and prim["text_pt"]:
            for i, line in enumerate(str(prim["text"]).split("\n")):
                p = view_face_point(
                    view, (prim["text_pt"][0], prim["text_pt"][1] - i * 4.0))
                _dxf_text_at(w, "DIM", p, line, 2.5, centered=True)


def export_assembly_dxf(path, views, total_w, total_h, *, db=None, progress=None):
    """六视图整体工程图 DXF（PANEL 视图框 / HOLES 孔 / DIM 标注 / TEXT 文字）。"""
    w = _DxfWriter()
    w.add(0, "SECTION"); w.add(2, "HEADER")
    w.add(9, "$ACADVER"); w.add(1, "AC1009")
    w.add(9, "$INSUNITS"); w.add(70, 4)
    w.add(9, "$EXTMIN"); w.add(10, 0.0); w.add(20, 0.0); w.add(30, 0.0)
    w.add(9, "$EXTMAX"); w.add(10, "%.4f" % total_w)
    w.add(20, "%.4f" % total_h); w.add(30, 0.0)
    w.add(0, "ENDSEC")
    w.add(0, "SECTION"); w.add(2, "TABLES")
    w.add(0, "TABLE"); w.add(2, "LAYER"); w.add(70, 4)
    for name, color in (("PANEL", 7), ("HOLES", 5), ("DIM", 2), ("TEXT", 3)):
        w.add(0, "LAYER"); w.add(2, name); w.add(70, 0); w.add(62, color)
        w.add(6, "CONTINUOUS")
    w.add(0, "ENDTAB"); w.add(0, "ENDSEC")
    w.add(0, "SECTION"); w.add(2, "ENTITIES")
    texts = []
    defaults = {linked: default_name_style("hole", linked=linked, db=db) for linked in (False, True)}

    def record_text(layer, text, baseline, font, color, scale=1.0, angle=0.0):
        if text.strip():
            texts.append((layer, text, (baseline.x(), total_h - baseline.y()),
                          QFontMetricsF(font).capHeight() * scale, angle, font.family(), color))

    for index, view in enumerate(views):
        if progress:
            progress.stage(10 + 65 * index // len(views), f"正在绘制孔位图 {index + 1}/{len(views)}…")
        x0, y0, vw, vh = view["x0"], view["y0"], view["w"], view["h"]
        rr = float(view.get("rounded_r") or 0)
        if view.get("no_outline"):
            pass
        elif rr > 0:
            pts = [(x0 + px, y0 + py)
                   for px, py in _round_rect_points(0.0, 0.0, vw, vh, rr)]
            _write_polyline(w, "PANEL", pts)
        else:
            _write_polyline(w, "PANEL", [(x0, y0), (x0 + vw, y0),
                                         (x0 + vw, y0 + vh), (x0, y0 + vh)])
        # 并入后视图的边缘框：四边齐全时补一条整体圆角外轮廓
        outer = view.get("outer")
        if outer:
            pts = [(outer["x0"] + px, outer["y0"] + py)
                   for px, py in _round_rect_points(0.0, 0.0, outer["w"],
                                                    outer["h"], outer["r"])]
            _write_polyline(w, "PANEL", pts)
        # 柜门边框：内区轮廓 + 交叉斜线（与开孔图画布一致）
        df = float(view.get("door_frame") or 0)
        if df > 0:
            _write_polyline(w, "PANEL", [(x0 + df, y0 + df),
                                         (x0 + vw - df, y0 + df),
                                         (x0 + vw - df, y0 + vh - df),
                                         (x0 + df, y0 + vh - df)])
            step = max(6.0, min(16.0, min(vw, vh) / 18.0))
            for a, b in _hatch_segments(x0, y0, vw, vh, df, step):
                _write_dxf_line(w, "DIM", a, b)
            _dxf_text_at(w, "DIM", (x0 + df + 1.5, y0 + vh - df - 1.0),
                         "边框 %.1f mm" % df, 3.0)
        # 视图名称：视图框上方居中（字号加大，便于读图）
        if view.get("label"):
            _dxf_text_at(w, "TEXT", (x0 + vw / 2.0, y0 + vh + 8.0),
                         view["label"], 7.0, centered=True)
        if not view.get("no_size"):
            _dxf_face_size(w, view)
        hole_index = {id(h): i for i, h in annotated_holes(view["holes"])}
        for hole in view["holes"]:
            _dxf_hole_entities(w, view, hole)
            idx = hole_index.get(id(hole))
            if idx is not None:
                for item, layer in _assembly_hole_labels(view, hole, idx, defaults, total_h):
                    font = item.font()
                    baseline = item.mapToScene(QPointF(0, QFontMetricsF(font).ascent()))
                    record_text(layer, item.text(), baseline, font, item.brush().color(), item.scale())
            elif hole.get("kind") == "text":
                item = _assembly_note_item(view, hole, total_h)
                font, transform = item.text_paint_layout()
                fm = QFontMetricsF(font)
                angle = -float(hole.get("rotation") or 0)
                for row, line in enumerate(str(hole.get("label") or "").split("\n")):
                    point = item.pos() + transform.map(QPointF(0, fm.ascent() + row * fm.lineSpacing()))
                    record_text("TEXT", line, point, font, QColor(text_meta(hole)["color"]), angle=angle)
        for dim in assembly_face_dims(view["dims"], view["holes"], vw, vh, df, db=db):
            _dxf_dim_entities(w, view, dim)
    w.add(0, "ENDSEC"); w.add(0, "EOF")
    from .cabinet_dxf import save_cutout_dxf

    source = w.text()
    if progress:
        progress.stage(80, "正在写入孔位 DXF…")
        progress.write(lambda: save_cutout_dxf(path, source, _dxf_decode_str, texts))
    else:
        save_cutout_dxf(path, source, _dxf_decode_str, texts)


def export_assembly_pdf(path, views, total_w, total_h, *, db=None, progress=None):
    """六视图整体工程图 PDF（矢量，白底，内置中文字体）。"""
    import pymupdf as fitz

    scale = 72.0 / 25.4
    doc = fitz.open()
    page = doc.new_page(width=max(1.0, total_w * scale),
                        height=max(1.0, total_h * scale))
    labels = QGraphicsScene()
    defaults = {linked: default_name_style("hole", linked=linked, db=db) for linked in (False, True)}

    def X(x):
        return float(x) * scale

    def Y(y):
        return (total_h - float(y)) * scale

    def P(pt):
        return (X(pt[0]), Y(pt[1]))

    def seg(a, b, color=(0, 0, 0), width=0.8):
        page.draw_line(P(a), P(b), color=color, width=width)

    def text_at(pt, text, mm, color=(0, 0, 0), center=False, angle=0):
        if not text:
            return
        size = mm * scale
        x, y = P(pt)
        if center:
            try:
                length = fitz.get_text_length(text, fontname="china-s",
                                              fontsize=size)
            except Exception:
                length = len(text) * size * 0.3
            if angle in (90, 270):
                y -= length / 2.0      # 竖排：沿竖直方向居中
            else:
                x -= length / 2.0
        kwargs = dict(fontsize=size, color=color, fontname="china-s")
        if angle:
            kwargs["rotate"] = angle
        try:
            page.insert_text((x, y), text, **kwargs)
        except Exception:
            kwargs.pop("fontname", None)
            kwargs.pop("rotate", None)
            page.insert_text((x, y), text, **kwargs)

    for index, view in enumerate(views):
        if progress:
            progress.stage(10 + 65 * index // len(views), f"正在绘制孔位图 {index + 1}/{len(views)}…")
        x0, y0, vw, vh = view["x0"], view["y0"], view["w"], view["h"]
        rr = float(view.get("rounded_r") or 0)
        if view.get("no_outline"):
            pass
        elif rr > 0:
            pts = [(x0 + px, y0 + py)
                   for px, py in _round_rect_points(0.0, 0.0, vw, vh, rr)]
            page.draw_polyline([P(p) for p in pts] + [P(pts[0])],
                               color=(0, 0, 0), width=0.6)
        else:
            page.draw_rect(fitz.Rect(X(x0), Y(y0 + vh), X(x0 + vw), Y(y0)),
                           color=(0, 0, 0), width=0.6)
        # 并入后视图的边缘框：四边齐全时补一条整体圆角外轮廓
        outer = view.get("outer")
        if outer:
            pts = [(outer["x0"] + px, outer["y0"] + py)
                   for px, py in _round_rect_points(0.0, 0.0, outer["w"],
                                                    outer["h"], outer["r"])]
            page.draw_polyline([P(p) for p in pts] + [P(pts[0])],
                               color=(0, 0, 0), width=0.6)
        # 柜门边框：内区轮廓 + 交叉斜线（与开孔图画布一致）
        df = float(view.get("door_frame") or 0)
        if df > 0:
            page.draw_rect(fitz.Rect(X(x0 + df), Y(y0 + vh - df),
                                     X(x0 + vw - df), Y(y0 + df)),
                           color=(0.3, 0.35, 0.38), width=0.5)
            step = max(6.0, min(16.0, min(vw, vh) / 18.0))
            for a, b in _hatch_segments(x0, y0, vw, vh, df, step):
                seg(a, b, color=(0.72, 0.76, 0.79), width=0.4)
            text_at((x0 + df + 1.5, y0 + vh - df - 1.0),
                    "边框 %.1f mm" % df, 4.2 if df >= 12 else 3.1,
                    color=TEXT_GREEN)
        text_at((x0 + vw / 2.0, y0 + vh + 12.0), view["label"], 8.8,
                color=TEXT_GREEN, center=True)
        if not view.get("no_size"):
            # 当前面整体尺寸（宽 / 高）
            yd = y0 - 11.0
            seg((x0, y0), (x0, yd), color=(0.1, 0.14, 0.49), width=0.5)
            seg((x0 + vw, y0), (x0 + vw, yd), color=(0.1, 0.14, 0.49), width=0.5)
            seg((x0, yd), (x0 + vw, yd), color=(0.1, 0.14, 0.49), width=0.6)
            text_at((x0 + vw / 2.0, yd - 6.0), "宽 %.1f mm" % vw, 5.2,
                    color=TEXT_GREEN, center=True)
            xd = x0 - 11.0
            seg((x0, y0), (xd, y0), color=(0.1, 0.14, 0.49), width=0.5)
            seg((x0, y0 + vh), (xd, y0 + vh), color=(0.1, 0.14, 0.49), width=0.5)
            seg((xd, y0), (xd, y0 + vh), color=(0.1, 0.14, 0.49), width=0.6)
            text_at((xd - 6.0, y0 + vh / 2.0), "高 %.1f mm" % vh, 5.2,
                    color=TEXT_GREEN, center=True, angle=90)
        hole_index = {id(h): i for i, h in annotated_holes(view["holes"])}
        for hole in view["holes"]:
            kind = hole.get("kind") or "rect"
            if kind == "circle":
                x, y, bw, bh = hole_bbox(hole)
                c = view_face_point(view, (x + bw / 2.0, y + bh / 2.0))
                page.draw_circle(P(c), X(bw / 2.0), color=(0, 0, 0),
                                 fill=(0.82, 0.9, 0.95), width=0.8)
            elif kind == "line":
                ends = line_endpoints(hole)
                if len(ends) == 2:
                    seg(view_face_point(view, ends[0]),
                        view_face_point(view, ends[1]), width=1.0)
            elif kind == "cross":
                for p1, p2 in cross_segments(hole):
                    seg(view_face_point(view, p1),
                        view_face_point(view, p2), width=1.0)
            elif kind == "text":
                labels.addItem(_assembly_note_item(view, hole, total_h))
            else:
                # 统一按真实轮廓（含旋转 / 圆角 / 自定义点位）绘制，保证与开孔图一致
                _draw_pdf_contours(page, _hole_polygons(hole),
                                   lambda p: P(view_face_point(view, p)))
            idx = hole_index.get(id(hole))
            if idx is not None:
                for item, _layer in _assembly_hole_labels(view, hole, idx, defaults, total_h):
                    labels.addItem(item)
            # 自定义孔内部标注
            for prim in assembly_custom_dims(hole):
                if prim["line"]:
                    seg(view_face_point(view, prim["line"][0]),
                        view_face_point(view, prim["line"][1]),
                        color=(0.85, 0.26, 0.08), width=0.6)
                for a, b in prim["ext"]:
                    seg(view_face_point(view, a), view_face_point(view, b),
                        color=(0.85, 0.26, 0.08), width=0.6)
                if prim["text"] and prim["text_pt"]:
                    for i, line in enumerate(str(prim["text"]).split("\n")):
                        text_at(view_face_point(
                            view, (prim["text_pt"][0],
                                   prim["text_pt"][1] - i * 4.0)),
                            line, 2.5, color=TEXT_GREEN,
                            center=True)
        # 线性 / 对齐 / 半径标注
        for dim in assembly_face_dims(view["dims"], view["holes"], vw, vh, df, db=db):
            color = (0.0, 0.47, 0.42)
            height = 2.8 * float(dim["size"]) / DIMENSION_SIZE_DEFAULT
            lines, (point, text, angle) = _assembly_dim_geometry(view, dim)
            for a, b in lines:
                seg(a, b, color=color, width=0.6)
            text_at(point, text, height, color=color, center=True, angle=angle)
    if labels.items():
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QBuffer.OpenModeFlag.WriteOnly)
        writer = QPdfWriter(buffer)
        writer.setResolution(254)
        writer.setPageSize(QPageSize(QSizeF(total_w, total_h), QPageSize.Unit.Millimeter))
        writer.setPageMargins(QMarginsF(0, 0, 0, 0))
        painter = QPainter(writer)
        try:
            labels.render(painter, QRectF(0, 0, writer.width(), writer.height()),
                          QRectF(0, 0, total_w, total_h), Qt.AspectRatioMode.IgnoreAspectRatio)
        finally:
            painter.end()
            buffer.close()
        with fitz.open(stream=bytes(data), filetype="pdf") as overlay:
            page.show_pdf_page(page.rect, overlay, 0, keep_proportion=False)
    if progress:
        progress.stage(90, "正在保存孔位 PDF…")
    doc.save(path)
    doc.close()


# ========================================================================
# 画布与图元
# ========================================================================
class HoleItem(QGraphicsObject):
    def __init__(self, canvas, rec):
        super().__init__()
        self.canvas_ref = canvas
        self.rec = dict(rec)
        self.invalid = False
        self._press_scene = None
        self._start_xy = None
        self._moved = False
        self._dim_points_source = None
        self._dim_points = []
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self._update_geometry()

    def contour_anchors(self, mode):
        points = self.rec.get("points")
        if points is not self._dim_points_source:
            self._dim_points = list(contour_dimension_points(points))
            self._dim_points_source = points
        place = hole_local_to_board(self.rec)
        for kind, (x, y) in self._dim_points:
            if mode == "auto" or (mode == "edge" and kind == "edge") or (
                    mode in ("center", "hole_center") and kind == "center"):
                token = f"point:{x:.12g},{y:.12g}"
                yield place(x, y), token, token

    def _sizes(self):
        kind = self.rec.get("kind") or "rect"
        if kind == "circle":
            d = float(self.rec.get("d") or 0)
            return (d, d)
        w, h = float(self.rec.get("w") or 0), float(self.rec.get("h") or 0)
        if kind in ("custom", "imported"):
            sc = float(self.rec.get("scale") or 1)
            return (w * sc, h * sc)
        return (w, h)

    def bbox_size(self):
        if self.rec.get("kind") == "imported":
            return hole_bbox(self.rec)[2:]
        uw, uh = self._sizes()
        return rotated_size(uw, uh, self.rec.get("rotation"))

    def _update_geometry(self):
        self.prepareGeometryChange()
        bx, by, bw, bh = hole_bbox(self.rec)
        # 非导入类型保留图元原有的角度与包围盒规则。
        if self.rec.get("kind") != "imported":
            bw, bh = self.bbox_size()
        self._bw, self._bh = max(0.0, bw), max(0.0, bh)
        self.setPos(bx, self.canvas_ref.board_h - by - self._bh)

    def refresh_from_record(self):
        self._update_geometry()
        self.update()

    def boundingRect(self):
        return QRectF(-2, -2, self._bw + 4, self._bh + 4)

    def shape(self):
        path = QPainterPath()
        if (self.rec.get("kind") or "") == "line":
            path.addRect(QRectF(-3, -3, self._bw + 6, self._bh + 6))
            return path
        path.addRect(QRectF(0, 0, self._bw, self._bh))
        return path

    def paint(self, painter, option, widget=None):
        uw, uh = self._sizes()
        bw, bh = self._bw, self._bh
        kind = self.rec.get("kind") or "rect"
        angle = float(self.rec.get("rotation") or 0) % 360.0
        painter.save()
        if kind in ("imported", "custom"):
            center_x = float(self.rec.get("x") or 0) + uw / 2.0 - self.pos().x()
            center_y = (self.canvas_ref.board_h - float(self.rec.get("y") or 0)
                        - uh / 2.0 - self.pos().y())
            painter.translate(center_x, center_y)
        else:
            painter.translate(bw / 2.0, bh / 2.0)
        painter.rotate(-angle if kind in ("custom", "imported") else angle)
        painter.translate(-uw / 2.0, -uh / 2.0)
        color = QColor("#d32f2f") if self.invalid else QColor("#37474f")
        if (int(self.rec.get("part_id") or 0)
                or int(self.rec.get("part_item_id") or 0)):
            # 已关联柜内零件：孔轮廓转红，与标注文字同步
            color = QColor(PART_LINK_COLOR)
        if self.isSelected():
            color = QColor("#d94f04")
        painter.setPen(QPen(color, 0.6))
        painter.setBrush(QBrush(QColor(128, 200, 225, 90)))
        if kind == "circle":
            d = float(self.rec.get("d") or 0)
            painter.drawEllipse(QRectF(0, 0, d, d))
        elif kind == "line":
            pts = _hole_points(self.rec)
            painter.setPen(QPen(color, 1.3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if len(pts) >= 2:
                painter.drawLine(QPointF(float(pts[0][0]), bh - float(pts[0][1])),
                                 QPointF(float(pts[1][0]), bh - float(pts[1][1])))
        elif kind == "cross":
            d = float(self.rec.get("d") or 0)
            cx, cy = uw / 2.0, uh / 2.0
            painter.setPen(QPen(color, 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(cx - d / 2.0, cy), QPointF(cx + d / 2.0, cy))
            painter.drawLine(QPointF(cx, cy - d / 2.0), QPointF(cx, cy + d / 2.0))
        elif kind == "slot":
            w, h = float(self.rec.get("w") or 0), float(self.rec.get("h") or 0)
            r = min(w, h) / 2.0
            painter.drawRoundedRect(QRectF(0, 0, w, h), r, r)
        elif kind in ("custom", "imported"):
            sc = float(self.rec.get("scale") or 1)
            painter.drawPath(self._outline_path(uw, uh, sc))
            self._paint_dims(painter, sc, uh)
        else:
            w, h = float(self.rec.get("w") or 0), float(self.rec.get("h") or 0)
            r = min(float(self.rec.get("r") or 0), min(w, h) / 2.0)
            painter.drawRoundedRect(QRectF(0, 0, w, h), r, r)
        if self.rec.get("locked"):
            # 位置锁定：点线外框提示
            painter.setPen(QPen(QColor("#00695c"), 0.8, Qt.PenStyle.DotLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(-1.5, -1.5, bw + 3, bh + 3))
        painter.restore()
        if self.isSelected():
            painter.setPen(QPen(QColor("#d94f04"), 0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(-1, -1, bw + 2, bh + 2))

    def _outline_path(self, w, h, scale):
        key = (self.rec.get("points"), w, h, scale)
        if key != getattr(self, "_outline_key", None):
            path = QPainterPath()
            path.setFillRule(Qt.FillRule.OddEvenFill)
            rings = hole_contours(self.rec.get("points"))
            if not rings:
                path.addRect(QRectF(0, 0, w, h))
            for ring in rings:
                path.addPolygon(QPolygonF([QPointF(float(x) * scale, h - float(y) * scale)
                                           for x, y in ring]))
                path.closeSubpath()
            self._outline_cache = path
            self._outline_key = key
        return self._outline_cache

    def _paint_dims(self, painter, sc, uh):
        """把自定义孔里绘制的标注一起画到板面上（公开属性，随孔保存）。"""
        dims = self.rec.get("dims") or []
        try:
            if isinstance(dims, str):
                dims = json.loads(dims)
        except (json.JSONDecodeError, TypeError):
            dims = []
        if not dims:
            return

        def P(pt):
            return QPointF(float(pt[0]) * sc, uh - float(pt[1]) * sc)

        for dim in dims:
            style = dim.get("style") or {}
            color = QColor(style.get("color") or "#d84315")
            pen = QPen(color)
            pen.setWidthF(0.2)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            la, lb = dim.get("la"), dim.get("lb")
            if la and lb:
                painter.drawLine(P(la), P(lb))
                dx, dy = lb[0] - la[0], lb[1] - la[1]
                length = math.hypot(dx, dy)
                if length > 1e-9:
                    ux, uy = dx / length, dy / length
                    size = min(1.2, length / 3.0)
                    for tip, px, py in ((lb, ux, uy), (la, -ux, -uy)):
                        base = P(tip)
                        back = QPointF(base.x() - px * size,
                                       base.y() + py * size)
                        painter.drawPolygon(QPolygonF([
                            base,
                            QPointF(back.x() - py * size * 0.4,
                                    back.y() - px * size * 0.4),
                            QPointF(back.x() + py * size * 0.4,
                                    back.y() + px * size * 0.4)]))
            for a, b in annotation_extension_segments(dim.get("ext")):
                painter.drawLine(P(a), P(b))
            text = dim.get("text") or ""
            tp = dim.get("text_pt") or la
            if not text or not tp:
                continue
            font = apply_text_format(QFont(style.get("font") or "Microsoft YaHei"), style)
            # 与画布其它标注一致：字号按场景单位绘制，随视图缩放一起放大缩小
            font.setPixelSize(max(1, int(round(float(style.get("size") or 9.0)))))
            anchor = P(tp)
            draw_scene_text(painter, anchor.x(), anchor.y(),
                            text, font, color)

    # 拖动
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                selected = set(self.scene().selectedItems())
                self.canvas_ref.set_hole_selection(selected ^ {self})
                event.accept()
                return
            self.canvas_ref.set_hole_selection({self})
            self.canvas_ref.note_selected(self)
            if self.rec.get("locked"):
                # 位置锁定：可选中看属性，但不能拖动
                self._press_scene = None
                self.canvas_ref.window_ref.show_status(
                    "该孔位置已锁定，右键可解锁。", warn=True)
                event.accept()
                return
            self._press_scene = event.scenePos()
            self._start_xy = (float(self.rec.get("x") or 0),
                              float(self.rec.get("y") or 0))
            self._moved = False
            self.canvas_ref.window_ref.begin_position_edit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_scene is None:
            return
        d = event.scenePos() - self._press_scene
        if abs(d.x()) > 0.3 or abs(d.y()) > 0.3:
            self._moved = True
        nx = self._start_xy[0] + d.x()
        ny = self._start_xy[1] - d.y()
        self.canvas_ref.move_item(self, nx, ny, snap=False)
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._press_scene is not None and self._moved:
            self.canvas_ref.commit_item(self)
            self.canvas_ref.window_ref.commit_position_edit("移动孔位")
        else:
            self.canvas_ref.window_ref.cancel_position_edit()
        self.canvas_ref.clear_drag_guides()
        self._press_scene = None
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.canvas_ref.set_hole_selection({self})
                self.canvas_ref.window_ref.edit_hole(self)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event):
        if self.canvas_ref.dim_mode:
            event.ignore()
            return
        self.canvas_ref.item_menu(self, event.screenPos())
        event.accept()


class HoleTextItem(HoleItem):
    """文字标注（多行）：字号按板面毫米缩放，双击编辑字体 / 颜色 / 大小。"""

    def _overlaps_hole_at(self, point):
        return any(isinstance(item, HoleItem) and not isinstance(item, HoleTextItem)
                   for item in self.scene().items(point))

    def mousePressEvent(self, event):
        if self._overlaps_hole_at(event.scenePos()):
            event.ignore()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._overlaps_hole_at(event.scenePos()):
            event.ignore()
            return
        super().mouseDoubleClickEvent(event)

    def _sizes(self):
        meta = text_meta(self.rec)
        source = self.rec.get("label") or ""
        w, h = text_size_mm(source, meta)
        self.rec["w"], self.rec["h"] = w, h
        return w, h

    def text_paint_layout(self):
        meta = text_meta(self.rec)
        uw, uh = self._sizes()
        font = apply_text_format(QFont(meta.get("font") or DEFAULT_TEXT["font"]), meta)
        font.setPixelSize(max(1, int(round(float(meta.get("size") or 10.0)))))
        transform = (QTransform().translate(self._bw / 2.0, self._bh / 2.0)
                     .rotate(float(self.rec.get("rotation") or 0) % 360.0)
                     .translate(-uw / 2.0, -uh / 2.0))
        return font, transform

    def paint(self, painter, option, widget=None):
        meta = text_meta(self.rec)
        font, transform = self.text_paint_layout()
        bw, bh = self._bw, self._bh
        painter.save()
        painter.setWorldTransform(transform, True)
        painter.setFont(font)
        color = QColor("#d94f04") if self.isSelected() else QColor(meta["color"])
        painter.setPen(QPen(color))
        fm = QFontMetricsF(font)
        y = fm.ascent()
        for line in str(self.rec.get("label") or "").split("\n"):
            painter.drawText(QPointF(0, y), line)
            y += fm.lineSpacing()
        painter.restore()
        if self.isSelected():
            painter.setPen(QPen(QColor("#d94f04"), 0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(-1, -1, bw + 2, bh + 2))


class HoleCanvas(QGraphicsView):
    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.window_ref = window
        self.scene_ref = QGraphicsScene(self)
        self.setScene(self.scene_ref)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 柜内零件拖入：接受自定义 MIME，落到孔位上建立关联
        self.setAcceptDrops(True)
        self.part_names = {}         # 项目零件 id → 「元件名称-零部件名称」
        self._bg_cfg = canvas_background.load("hole")
        self.setBackgroundBrush(QColor(theme.canvas(theme.current())["workspace"]))
        self.board_w = 0.0
        self.board_h = 0.0
        self.door_frame_w = 0.0     # 柜门边框宽度（斜线填充，不放孔）
        self.grid_step = 10.0
        self.items = []
        self.sel_order = []          # 选择顺序（排列以最后选中者为基准）
        self.annotation_items = []
        self.annotation_map = {}     # 孔 id → (名称, 尺寸, 零件括号行)
        self.dim_views = []
        self.dim_rects = []
        self.dim_mode = False
        self.dim_snap = "auto"       # 标注捕捉方式（默认自动）
        self.dim_snap_size = dimension_snap_size()
        self.dim_kind = "linear"     # 标注类型：线性 / 对齐
        self.selected_dim = None     # 选中的标注下标（Delete 删除）
        self.dim_style = {"font": "Microsoft YaHei",
                          "size": default_dimension_size(db=getattr(window, "db", None)),
                          "color": "#00796b"}   # 新标注默认字体 / 字号 / 颜色
        self._drag_dim = None         # 正在拖动摆放的标注下标
        self._drag_dim_start = None   # (起始板面坐标, 起始 offset)
        self._clear_selection_box()
        self.hover_item = None       # 选择模式下鼠标靠近的孔（高亮提示）
        self.pending_anchor = None
        self.pending_dim = None       # 已选两个锚点，等待鼠标定摆放位置
        self.dim_preview_offset = (0.0, 0.0)
        self.dim_preview_axis = "x"
        self.hover_anchor = None
        self.drag_guides = {}
        # 缩放 / 平移
        self._fitted = False
        self._view_custom = False
        self._right_press = None
        self._panning = False
        self._pan_last = None
        self._suppress_right = False
        self._hole_clipboard = []   # 复制粘贴：内部孔剪贴板（含轮廓 / 尺寸）
        self.invert_pan_x = False
        self.invert_pan_y = False
        self.reload_pan_settings()
        self.setMouseTracking(True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)

    def reload_pan_settings(self):
        """方向翻转设置只作用于三维旋转，这里保留入口以兼容调用方。"""
        pass

    def refresh_dimension_style(self):
        self.dim_style["size"] = default_dimension_size(db=getattr(self.window_ref, "db", None))
        self.dim_snap_size = dimension_snap_size()
        self.hover_anchor = None
        self.viewport().update()

    def _board_rect(self):
        return QRectF(0, 0, self.board_w, self.board_h)

    def frame_width(self):
        """柜门边框宽度（限制在板面一半以内）。"""
        return min(max(0.0, float(getattr(self, "door_frame_w", 0.0) or 0.0)),
                   self.board_w / 2.0, self.board_h / 2.0)

    def hole_area(self):
        """可开孔 / 可标注区域：有柜门边框时从边框内沿算起。"""
        df = self.frame_width()
        return (df, df,
                max(df, self.board_w - df), max(df, self.board_h - df))

    def clamp_hole_pos(self, x, y, w, h):
        """把孔位左上角限制在可开孔区域内。"""
        ix0, iy0, ix1, iy1 = self.hole_area()
        nx = min(max(ix0, float(x)), max(ix0, ix1 - float(w)))
        ny = min(max(iy0, float(y)), max(iy0, iy1 - float(h)))
        return nx, ny

    def _padded_rect(self):
        """场景范围按当前缩放外扩，保证任何缩放级别都可用滚动条平移。"""
        if self.board_w <= 0 or self.board_h <= 0:
            return QRectF(0, 0, 1, 1)
        scale = abs(self.transform().m11()) or 1.0
        vw = max(200, self.viewport().width()) / scale
        vh = max(200, self.viewport().height()) / scale
        mx = max(self.board_w, vw)
        my = max(self.board_h, vh)
        return QRectF(-mx, -my, self.board_w + 2 * mx, self.board_h + 2 * my)

    def refresh_scene_rect(self):
        """缩放变化后重算场景范围，避免缩小到内容小于视口时无法平移。"""
        if self.board_w > 0 and self.board_h > 0:
            self.scene_ref.setSceneRect(self._padded_rect())

    def set_board(self, w, h):
        w, h = max(0.0, float(w)), max(0.0, float(h))
        same = (w > 0 and h > 0
                and abs(w - self.board_w) < 1e-9
                and abs(h - self.board_h) < 1e-9)
        old_transform = self.transform()
        old_center = self.mapToScene(self.viewport().rect().center())
        self.board_w, self.board_h = w, h
        self.scene_ref.setSceneRect(QRectF(0, 0, max(w, 1), max(h, 1)))
        self.items = []
        self.sel_order = []
        self.annotation_items = []
        self.dim_rects = []
        self._clear_selection_box()
        self.hover_item = None
        self.pending_anchor = None
        self.pending_dim = None
        self.selected_dim = None
        self.drag_guides = {}
        self.scene_ref.clear()
        if w > 0 and h > 0:
            if same and self._view_custom:
                # 同一块板重新载入（加孔 / 切标注）时保留当前缩放与平移
                self.setTransform(old_transform)
                self.centerOn(old_center)
            else:
                self.fitInView(self._board_rect(),
                               Qt.AspectRatioMode.KeepAspectRatio)
                self._fitted = True
                self._view_custom = False
        else:
            self._fitted = False
            self._view_custom = False
        self.refresh_scene_rect()
        self.viewport().update()

    def showEvent(self, event):
        super().showEvent(event)
        if (not self._fitted and not self._view_custom
                and self.board_w > 0 and self.board_h > 0):
            self.fitInView(self._board_rect(),
                           Qt.AspectRatioMode.KeepAspectRatio)
            self._fitted = True
            self.refresh_scene_rect()

    def drawBackground(self, painter, rect):
        pal = theme.canvas(theme.current())
        painter.fillRect(rect, QColor(pal["workspace"]))
        # 背景只显示在安装板之外，板面不叠加图片，避免影响孔位判读。
        canvas_background.paint(
            painter, rect.united(self.sceneRect()), self._bg_cfg)
        if self.board_w <= 0 or self.board_h <= 0:
            return
        board = QRectF(0, 0, self.board_w, self.board_h)
        r = min(max(0.0, float(getattr(self, "frame_r", 0.0) or 0.0)),
                self.board_w / 2.0, self.board_h / 2.0)
        rounded = bool(getattr(self, "frame_face", False)) and r > 0
        path = None
        if rounded:
            path = QPainterPath()
            path.addRoundedRect(board, r, r)
            painter.fillPath(path, QColor(pal["board_paper"]))
            painter.save()
            painter.setClipPath(path)
        else:
            painter.fillRect(board, QColor(pal["board_paper"]))
        painter.setPen(QPen(QColor(pal["board_grid"]), 0))
        x = 0.0
        while x <= self.board_w:
            painter.drawLine(QPointF(x, 0), QPointF(x, self.board_h))
            x += self.grid_step
        y = 0.0
        while y <= self.board_h:
            painter.drawLine(QPointF(0, y), QPointF(self.board_w, y))
            y += self.grid_step
        painter.setPen(QPen(QColor("#e04b1a"), 0))
        if rounded:
            painter.drawPath(path)
            painter.restore()
        else:
            painter.drawRect(board)
        # 柜门边框：独立的固定框，交叉斜线填充表示不放孔
        df = self.frame_width()
        if df > 0:
            inner = QRectF(df, df, max(0.0, self.board_w - 2 * df),
                           max(0.0, self.board_h - 2 * df))
            band = QPainterPath()
            band.setFillRule(Qt.FillRule.OddEvenFill)
            band.addRect(board)
            band.addRect(inner)
            painter.fillPath(band, QColor("#f2f5f7"))
            painter.save()
            painter.setClipPath(band)
            painter.setPen(QPen(QColor("#b0bec5"), 0))
            step = max(6.0, min(16.0, min(self.board_w, self.board_h) / 18.0))
            x0 = -self.board_h
            while x0 <= self.board_w + self.board_h:
                painter.drawLine(QPointF(x0, 0),
                                 QPointF(x0 + self.board_h, self.board_h))
                painter.drawLine(QPointF(x0, self.board_h),
                                 QPointF(x0 + self.board_h, 0))
                x0 += step
            painter.restore()
            painter.setPen(QPen(QColor("#90a4ae"), 0))
            painter.drawRect(inner)
            # 边框宽度标注：画在边框带内左上角，与导出图同源
            painter.setPen(QColor("#546e7a"))
            font = QFont("Microsoft YaHei")
            font.setPixelSize(13)
            painter.setFont(font)
            painter.drawText(QPointF(df + 4.0, df + 15.0),
                             "边框 %.1f mm" % df)

    def add_item(self, rec):
        if (rec.get("kind") or "") == "text":
            item = HoleTextItem(self, rec)
            # 手动文字是说明层，不能被随后新增或拖动的孔位图形盖住。
            item.setZValue(450)
        else:
            item = HoleItem(self, rec)
        self.scene_ref.addItem(item)
        self.items.append(item)
        return item

    def note_selected(self, item):
        """记录选择顺序，排列时以最后选中者为基准。"""
        try:
            if item in self.sel_order:
                self.sel_order.remove(item)
            self.sel_order.append(item)
        except (ValueError, RuntimeError):
            pass

    def item_by_id(self, hole_id):
        for it in self.items:
            if it.rec.get("id") == hole_id:
                return it
        return None

    # ----- CAD 精确画线 -----
    def _board_pos(self, view_pos):
        p = self.mapToScene(view_pos.toPoint())
        return (p.x(), self.board_h - p.y())

    def _tol_mm(self):
        scale = abs(self.transform().m11()) or 1.0
        return (self.dim_snap_size / 2.0 + 4.0) / scale

    def clear_drag_guides(self):
        if self.drag_guides:
            self.drag_guides = {}
            self.viewport().update()

    # ----- 标注（智能定位） -----
    def set_dim_mode(self, on):
        self.dim_mode = bool(on)
        self._clear_selection_box()
        self.pending_anchor = None
        self.pending_dim = None
        self.dim_preview_offset = (0.0, 0.0)
        self.dim_preview_axis = "x"
        self.hover_anchor = None
        self.selected_dim = None
        self.setCursor(Qt.CursorShape.CrossCursor if on
                       else Qt.CursorShape.ArrowCursor)
        self.viewport().update()

    def cancel_dim(self):
        self.pending_anchor = None
        self.pending_dim = None
        self.dim_preview_offset = (0.0, 0.0)
        self.dim_preview_axis = "x"
        self.hover_anchor = None
        self.viewport().update()

    def set_dim_snap(self, key):
        self.dim_snap = key
        QSettings().setValue("ui/hole_dim_snap", key)
        self.window_ref.sync_dim_snap_combo(key)
        self.window_ref.show_status(
            "标注捕捉：%s（中键可切换类型）" % dict(DIM_SNAPS).get(key, key))

    def set_dim_kind(self, kind):
        """孔位图只保留线性 / 对齐两种标注类型。"""
        self.dim_kind = kind if kind in ("linear", "aligned") else "linear"
        QSettings().setValue("ui/hole_dim_kind", self.dim_kind)
        self.window_ref.sync_dim_kind_combo(self.dim_kind)
        self.window_ref.show_status(
            "标注类型：%s" % dict(DIM_KINDS).get(self.dim_kind, self.dim_kind))

    def show_dim_snap_menu(self, screen_pos):
        menu = QMenu(self)
        for key, label in DIM_SNAPS:
            act = menu.addAction(_icon(DIM_SNAP_ICONS.get(key, "dim")), label)
            act.setCheckable(True)
            act.setChecked(key == self.dim_snap)
            act.triggered.connect(lambda _c=False, k=key: self.set_dim_snap(k))
        menu.exec(screen_pos)

    def dim_anchor_candidates(self):
        """标注模式下所有可高亮的孔锚点与柜面角点 / 边中点。"""
        mode = self.dim_snap
        out = []
        for it in self.items:
            rec = it.rec
            kind = rec.get("kind") or "rect"
            if kind in ("custom", "imported"):
                cand = it.contour_anchors(mode)
                out.extend({"type": "hole", "id": rec.get("id"),
                            "x_anchor": xa, "y_anchor": ya, "ref": rec, "pt": pt}
                           for pt, xa, ya in cand)
                continue
            x, y, bw, bh = hole_bbox(rec)
            cx, cy = x + bw / 2.0, y + bh / 2.0
            if kind in ("line", "cross"):
                # 刻线 / 十字标记：端点与两臂端头同样可作为标注边缘
                cand = []
                if mode in ("auto", "center", "hole_center"):
                    cand.append(((cx, cy), "center_x", "center_y"))
                if mode in ("auto", "edge"):
                    if kind == "line":
                        cand.extend(_line_endpoint_anchors(rec))
                    else:
                        cand.extend([((x, cy), "left", "center_y"),
                                     ((x + bw, cy), "right", "center_y"),
                                     ((cx, y), "center_x", "bottom"),
                                     ((cx, y + bh), "center_x", "top")])
            elif kind == "text":
                if mode == "edge":
                    continue
                cand = [((cx, cy), "center_x", "center_y")]
            else:
                cand = []
                if mode in ("auto", "center", "hole_center"):
                    cand.append(((cx, cy), "center_x", "center_y"))
                    if kind == "slot" and mode in ("auto", "center"):
                        for i, (px, py) in enumerate(slot_arc_centers(rec)):
                            name = "c%d" % (i + 1)
                            cand.append(((px, py), name, name))
                if mode in ("auto", "edge"):
                    for xa, px in (("left", x), ("center_x", cx),
                                   ("right", x + bw)):
                        for ya, py in (("bottom", y), ("center_y", cy),
                                       ("top", y + bh)):
                            cand.append(((px, py), xa, ya))
            for (px, py), xa, ya in cand:
                out.append({"type": "hole", "id": rec.get("id"),
                            "x_anchor": xa, "y_anchor": ya,
                            "ref": rec, "pt": (px, py)})
        if mode in ("auto", "edge") and self.board_w > 0 and self.board_h > 0:
            ix0, iy0, ix1, iy1 = self.hole_area()
            for name, pt in (("face_left", (ix0, iy0)),
                             ("face_left", (ix0, (iy0 + iy1) / 2.0)),
                             ("face_left", (ix0, iy1)),
                             ("face_right", (ix1, iy0)),
                             ("face_right", (ix1, (iy0 + iy1) / 2.0)),
                             ("face_right", (ix1, iy1)),
                             ("face_bottom", ((ix0 + ix1) / 2.0, iy0)),
                             ("face_top", ((ix0 + ix1) / 2.0, iy1))):
                out.append({"type": "face", "name": name, "pt": pt})
        # 同一位置只画一个点，避免中心与九宫格重叠造成亮斑
        seen = set()
        unique = []
        for anchor in out:
            p = anchor["pt"]
            key = (anchor.get("type"), anchor.get("id"),
                   round(p[0], 6), round(p[1], 6))
            if key in seen:
                continue
            seen.add(key)
            unique.append(anchor)
        return unique

    def anchor_at(self, bx, by):
        """自动捕捉最近锚点；也支持手动指定只捕捉边缘 / 圆心。"""
        tol = self._tol_mm()
        mode = self.dim_snap
        best = None
        for anchor in self.dim_anchor_candidates():
            if anchor.get("type") != "hole":
                continue
            rec = anchor["ref"]
            inside = False
            if (rec.get("kind") or "") not in ("line", "custom", "imported"):
                x, y, bw, bh = hole_bbox(rec)
                inside = x - tol <= bx <= x + bw + tol and y - tol <= by <= y + bh + tol
            px, py = anchor["pt"]
            d = math.hypot(px - bx, py - by)
            if (d <= tol or inside) and (best is None or d < best[0]):
                best = (d, anchor)
        if mode in ("auto", "edge"):
            ix0, iy0, ix1, iy1 = self.hole_area()
            for name, pt in (("face_left", (ix0, by)),
                             ("face_right", (ix1, by)),
                             ("face_bottom", (bx, iy0)),
                             ("face_top", (bx, iy1))):
                d = math.hypot(pt[0] - bx, pt[1] - by)
                if d <= tol and (best is None or d < best[0]):
                    best = (d, {"type": "face", "name": name, "pt": pt})
        return best[1] if best else None

    @staticmethod
    def layout_dim(dim):
        return _layout_hole_dimension(dim)

    def _pending_kind(self):
        if (self.dim_kind == "aligned" and self.pending_dim
                and all(a.get("type") == "hole" for a in self.pending_dim)):
            return "aligned"
        return "linear"

    def handle_dim_click(self, scene_pos):
        bx, by = scene_pos.x(), self.board_h - scene_pos.y()
        if self.pending_dim is not None:
            # 第三次点击：按当前鼠标预览的轴 / 偏移落位
            a, b = self.pending_dim
            off = self.dim_preview_offset
            axis = self.dim_preview_axis
            if self.window_ref.create_dimension(a, b, offset=off, axis=axis):
                self.pending_dim = None
                self.dim_preview_offset = (0.0, 0.0)
                self.dim_preview_axis = "x"
            self.viewport().update()
            return
        anchor = self.anchor_at(bx, by)
        if anchor is None:
            self.window_ref.show_status(
                "标注：没点中锚点，请靠近孔边 / 柜体边 / 刻线端点再点。", warn=True)
            return
        if self.pending_anchor is None:
            self.pending_anchor = anchor
            self.window_ref.show_status(
                "标注：已选第一个参考点，再点第二个锚点生成尺寸。")
            self.viewport().update()
            return
        # 两个锚点已选：进入「移动鼠标定位置」预览，等待第三次点击
        self.pending_dim = (self.pending_anchor, anchor)
        self.pending_anchor = None
        self.dim_preview_offset = (0.0, 0.0)
        dx = abs(self.pending_dim[0]["pt"][0] - anchor["pt"][0])
        dy = abs(self.pending_dim[0]["pt"][1] - anchor["pt"][1])
        self.dim_preview_axis = ("aligned" if self._pending_kind() == "aligned"
                                 else ("x" if dx >= dy else "y"))
        self.window_ref.show_status(
            "标注：移动鼠标确定标注摆放位置，再次点击落位。")
        self.viewport().update()

    def _select_dim(self, index):
        self.selected_dim = index
        self.scene_ref.clearSelection()
        self.viewport().update()

    def _hit_dim(self, scene_pt):
        """点选标注：命中文字框或尺寸线附近的延长矩形。"""
        for box, index in self.dim_rects:
            if box.contains(scene_pt):
                return index
        tolerance = 8.0 / (abs(self.transform().m11()) or 1.0)
        for index, dim in enumerate(self.dim_views):
            if dim.get("special"):
                continue
            la, lb, ext, _text = self.layout_dim(dim)
            for p0, p1 in [(la, lb)] + list(ext):
                pa = QPointF(p0[0], self.board_h - p0[1])
                pb = QPointF(p1[0], self.board_h - p1[1])
                if point_seg_dist(scene_pt, pa, pb) <= tolerance:
                    return index
        return None

    def delete_selected_dim(self):
        if self.selected_dim is None:
            return False
        views = self.dim_views
        if 0 <= self.selected_dim < len(views):
            self.window_ref.delete_dimension(views[self.selected_dim].get("id"))
        self.selected_dim = None
        self.viewport().update()
        return True

    def _clear_selection_box(self):
        self._box_start = None
        self._box_rect = QRectF()
        self._box_touching = False
        self._box_base = set()

    def _update_selection_box(self, pos):
        self._box_rect = QRectF(self._box_start, pos).normalized()
        self._box_touching = pos.x() < self._box_start.x()
        path = QPainterPath()
        path.addRect(self._box_rect)
        hit = path.intersects if self._box_touching else path.contains
        selection = self._box_base | {
            item for item in self.items if item.isVisible() and item.isEnabled()
            and not self._box_rect.isEmpty() and hit(item.mapToScene(item.shape()))
        }
        self.set_hole_selection(selection)
        self.viewport().update()

    def set_hole_selection(self, selection):
        previous = set(self.scene_ref.selectedItems())
        if selection != previous:
            with QSignalBlocker(self.scene_ref):
                for item in previous - selection:
                    item.setSelected(False)
                for item in selection - previous:
                    item.setSelected(True)
            self.sel_order = [item for item in self.sel_order if item in selection]
            self.sel_order.extend(item for item in self.items
                                  if item in selection and item not in self.sel_order)
            self.scene_ref.selectionChanged.emit()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            # 右键：拖动平移；原地点击弹图元菜单
            self._right_press = event.position()
            self._pan_last = event.position()
            self._panning = False
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            if self.dim_mode:
                # 标注模式：中键弹捕捉类型菜单（右键留给平移）
                self.show_dim_snap_menu(event.globalPosition().toPoint())
                event.accept()
                return
            self._pan_last = event.position()
            self._panning = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if self.dim_mode and event.button() == Qt.MouseButton.LeftButton:
            self.handle_dim_click(self.mapToScene(event.position().toPoint()))
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            view_pos = event.position().toPoint()
            scene_pt = self.mapToScene(view_pos)
            item = self.item_at_hole(view_pos)
            hit = self._hit_dim(scene_pt) if item is None or isinstance(item, HoleTextItem) else None
            if hit is not None:
                self._select_dim(hit)
                # 已生成的线性 / 对齐标注：可拖动摆放位置（只改 offset，不改测量值）
                dim = self.dim_views[hit] if 0 <= hit < len(self.dim_views) else {}
                if dim.get("id") is not None and not dim.get("special"):
                    bx, by = self._board_pos(event.position())
                    self._drag_dim = hit
                    self._drag_dim_start = ((bx, by), dim.get("offset") or (0.0, 0.0))
                    self.setCursor(Qt.CursorShape.SizeAllCursor)
                event.accept()
                return
            if self.selected_dim is not None:
                self.selected_dim = None
                self.viewport().update()
            if item is None:
                self._box_start = scene_pt
                if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    self._box_base = set(self.scene_ref.selectedItems())
                else:
                    self.scene_ref.clearSelection()
                    self.sel_order.clear()
                self.hover_item = None
                self.viewport().update()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._box_start is not None:
            self._update_selection_box(self.mapToScene(event.position().toPoint()))
            event.accept()
            return
        if self._drag_dim is not None:
            bx, by = self._board_pos(event.position())
            (sx, sy), soff = self._drag_dim_start
            new_off = (float(soff[0]) + (bx - sx), float(soff[1]) + (by - sy))
            if 0 <= self._drag_dim < len(self.dim_views):
                self.dim_views[self._drag_dim]["offset"] = new_off
            self.viewport().update()
            event.accept()
            return
        if self._right_press is not None and not self._panning:
            delta = event.position() - self._right_press
            if abs(delta.x()) + abs(delta.y()) > 4:
                self._panning = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
        if self._panning and self._pan_last is not None:
            delta = event.position() - self._pan_last
            self._pan_last = event.position()
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - int(delta.x()))
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - int(delta.y()))
            self._view_custom = True
            event.accept()
            return
        if self.dim_mode and self.board_w > 0 and self.board_h > 0:
            bx, by = self._board_pos(event.position())
            self.hover_anchor = self.anchor_at(bx, by)
        else:
            self.hover_anchor = None
        if self.pending_dim is not None:
            # 与自定义画孔一致：鼠标方位决定线性轴，偏移只沿尺寸线法向
            bx, by = self._board_pos(event.position())
            a, b = self.pending_dim
            axis, offset = placing_geometry(
                a["pt"], b["pt"], self._pending_kind(), bx, by)
            if axis is not None:
                self.dim_preview_axis = axis
                self.dim_preview_offset = offset
            self.viewport().update()
        if not self.dim_mode and not self._panning:
            hover = self.item_at_hole(event.position().toPoint())
            if hover is not self.hover_item:
                self.hover_item = hover
                self.viewport().update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._box_start is not None and event.button() == Qt.MouseButton.LeftButton:
            self._update_selection_box(self.mapToScene(event.position().toPoint()))
            self._clear_selection_box()
            self.viewport().update()
            event.accept()
            return
        if self._drag_dim is not None and event.button() == Qt.MouseButton.LeftButton:
            idx = self._drag_dim
            self._drag_dim = None
            self._drag_dim_start = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if 0 <= idx < len(self.dim_views):
                view = self.dim_views[idx]
                self.window_ref.update_dim_offset(view.get("id"),
                                                  view.get("offset"))
                self.window_ref.show_status("已调整标注摆放位置。")
            event.accept()
            return
        if event.button() in (Qt.MouseButton.RightButton,
                              Qt.MouseButton.MiddleButton):
            moved = self._panning
            self._panning = False
            self._pan_last = None
            self._right_press = None
            self.setCursor(Qt.CursorShape.CrossCursor if self.dim_mode
                           else Qt.CursorShape.ArrowCursor)
            if not moved and event.button() == Qt.MouseButton.RightButton:
                item = self.item_at_hole(event.position().toPoint())
                if item is not None:
                    self.item_menu(item, event.globalPosition().toPoint())
                else:
                    self.blank_menu(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def blank_menu(self, screen_pos):
        """空白处右键：粘贴（配合 Ctrl+C / Ctrl+V 复制粘贴孔）。"""
        menu = QMenu(self)
        act_paste = menu.addAction("粘贴孔（Ctrl+V）")
        clip = getattr(self, "_hole_clipboard", []) or []
        act_paste.setEnabled(bool(clip))
        menu.addSeparator()
        act_undo = menu.addAction("撤销孔位移动（Ctrl+Z）")
        act_undo.setEnabled(bool(self.window_ref._position_undo))
        act_redo = menu.addAction("重做孔位移动（Ctrl+Y）")
        act_redo.setEnabled(bool(self.window_ref._position_redo))
        chosen = menu.exec(screen_pos)
        if chosen is act_paste:
            self.window_ref.paste_holes()
        elif chosen is act_undo:
            self.window_ref.undo_position_edit()
        elif chosen is act_redo:
            self.window_ref.redo_position_edit()

    def item_at_hole(self, view_pos):
        text = None
        for item in self.scene_ref.items(self.mapToScene(view_pos)):
            if isinstance(item, HoleTextItem):
                if text is None:
                    text = item
            elif isinstance(item, HoleItem):
                return item
        return text

    # ----- 柜内零件拖到孔位：命中判定 + 建立关联 -----
    def _part_drag_id(self, mime):
        """从拖放数据里取项目零件 id（project_parts.id）；不是零件拖放返回 0。"""
        if not mime.hasFormat(PART_MIME):
            return 0
        try:
            return int(bytes(mime.data(PART_MIME)).decode("utf-8"))
        except (TypeError, ValueError, UnicodeDecodeError):
            return 0

    def _hole_at_view_pos(self, view_pos):
        """板面坐标命中孔的外接矩形；有重叠时取面积最小的孔。

        容差按屏幕 6 像素换算成毫米，保证小孔也能拖中，缩放到任何级别手感一致。
        """
        if self.board_w <= 0 or self.board_h <= 0:
            return None
        pos = self.mapToScene(view_pos)
        bx, by = pos.x(), self.board_h - pos.y()
        scale = abs(self.transform().m11()) or 1.0
        tol = 6.0 / scale
        best, best_area = None, None
        for it in self.items:
            if (it.rec.get("kind") or "rect") in HOLE_TEXT_KINDS:
                continue
            x, y, bw, bh = hole_bbox(it.rec)
            if bw <= 0 or bh <= 0:
                continue
            if not (x - tol <= bx <= x + bw + tol
                    and y - tol <= by <= y + bh + tol):
                continue
            area = bw * bh
            if best is None or area < best_area:
                best, best_area = it, area
        return best

    def dragEnterEvent(self, event):
        if self._part_drag_id(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if not self._part_drag_id(event.mimeData()):
            event.ignore()
            return
        target = self._hole_at_view_pos(event.position().toPoint())
        if target is not self.hover_item:
            self.hover_item = target
            self.viewport().update()
        event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        if self.hover_item is not None:
            self.hover_item = None
            self.viewport().update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        part_id = self._part_drag_id(event.mimeData())
        if not part_id:
            event.ignore()
            return
        name = str(event.mimeData().text() or "")
        target = self._hole_at_view_pos(event.position().toPoint())
        self.hover_item = None
        self.viewport().update()
        if target is None:
            self.window_ref.show_status(
                "请把柜内零件拖到某个孔位上建立关联。", warn=True)
            event.ignore()
            return
        self.window_ref.link_part_to_hole(target.rec.get("id"), part_id, name)
        event.acceptProposedAction()

    def contextMenuEvent(self, event):
        # 右键菜单统一在 mouseReleaseEvent 里按“点击 / 拖动”区分
        event.accept()

    @staticmethod
    def _dim_text_shift(axis, pa, pb, th, scale):
        """文字偏移：移到尺寸线上方（屏幕固定间距），不压在线身上。

        th 为文字在场景坐标里的高度，scale 为屏幕像素 / 场景毫米。
        """
        gap = th / 2.0 + 2.0
        if axis == "aligned":
            dx, dy = pb.x() - pa.x(), pb.y() - pa.y()
            length = math.hypot(dx, dy) or 1.0
            # 沿法向把文字抬到尺寸线上方，方向固定朝上
            nx, ny = -dy / length, dx / length
            if ny > 0:
                nx, ny = -nx, -ny
            return QPointF(nx * gap, ny * gap)
        if axis == "x":
            return QPointF(0.0, -gap)
        return QPointF(gap, 0.0)

    def drawForeground(self, painter, rect):
        """绘制尺寸标注：线性 / 对齐（可驱动）+ 只读的半径 / 直径。"""
        self.dim_rects = []
        if self.board_w <= 0 or self.board_h <= 0:
            return
        if self.drag_guides:
            painter.save()
            pen = QPen(QColor("#00897b"), 0, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            gx = self.drag_guides.get("x")
            gy = self.drag_guides.get("y")
            if gx is not None:
                painter.drawLine(QPointF(gx, 0.0), QPointF(gx, self.board_h))
            if gy is not None:
                sy = self.board_h - gy
                painter.drawLine(QPointF(0.0, sy), QPointF(self.board_w, sy))
            painter.restore()
        if self._box_start is not None and not self._box_rect.isEmpty():
            color = QColor("#2e7d32" if self._box_touching else "#1565c0")
            painter.save()
            painter.setPen(QPen(color, 1.2, Qt.PenStyle.DashLine))
            color.setAlpha(30 if self._box_touching else 28)
            painter.setBrush(color)
            painter.drawRect(self._box_rect)
            painter.restore()
        scale = _view_scale(painter)
        for index, dim in enumerate(self.dim_views):
            picked = (index == self.selected_dim)
            style = dim.get("style") or {}
            font = QFont(style.get("font")
                         or self.dim_style.get("font") or "Microsoft YaHei")
            apply_text_format(font, {**self.dim_style, **style})
            font.setPointSizeF(float(style.get("size")
                                     or self.dim_style.get("size") or 8.0))
            base = QColor(style.get("color")
                          or self.dim_style.get("color") or "#00796b")
            color = QColor("#e65100") if picked else base
            if dim.get("special"):
                c = dim["center"]
                r = float(dim.get("r") or 0)
                cy = self.board_h - c[1]
                pc = QPointF(c[0], cy)
                pe = QPointF(c[0] + r, cy)
                painter.setPen(QPen(color, 2 if picked else 0))
                painter.drawLine(pc, pe)
                painter.setBrush(QBrush(color))
                painter.drawEllipse(pe, 2.5, 2.5)
                text = (("R%.1f mm" if dim["special"] == "radius"
                         else "Φ%.1f mm") % float(dim.get("value") or 0))
                th = QFontMetricsF(font).lineSpacing()
                tw, th = draw_scene_text(
                    painter, pe.x() + 3.0, cy - th * 0.75, text, font, color)
                box = QRectF(pe.x() + 3.0 - tw / 2.0 - 1.5,
                             cy - th * 0.75 - th / 2.0 - 1.0,
                             tw + 3.0, th + 2.0)
                self.dim_rects.append((box, index))
                continue
            la, lb, ext, text_pt = self.layout_dim(dim)
            pa = QPointF(la[0], self.board_h - la[1])
            pb = QPointF(lb[0], self.board_h - lb[1])
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(color, 0))
            for p0, p1 in ext:
                painter.drawLine(QPointF(p0[0], self.board_h - p0[1]),
                                 QPointF(p1[0], self.board_h - p1[1]))
            painter.setPen(QPen(color, 2 if picked else 0))
            painter.drawLine(pa, pb)
            aligned = (dim["axis"] == "aligned")
            for p in (la, lb):
                py = self.board_h - p[1]
                if aligned:
                    dx, dy = pb.x() - pa.x(), pb.y() - pa.y()
                    n = math.hypot(dx, dy) or 1.0
                    nx, ny = -dy / n * 5.0, dx / n * 5.0
                    painter.drawLine(QPointF(p[0] - nx, py - ny),
                                     QPointF(p[0] + nx, py + ny))
                elif dim["axis"] == "x":
                    painter.drawLine(QPointF(p[0], py - 5), QPointF(p[0], py + 5))
                else:
                    painter.drawLine(QPointF(p[0] - 5, py), QPointF(p[0] + 5, py))
            text = "%.1f mm" % dim["value"]
            th = QFontMetricsF(font).lineSpacing()
            if dim["axis"] == "y":
                # 竖向标注：逆时针旋转 90°（自下而上），放在尺寸线左侧
                mid = QPointF(text_pt[0] - (th / 2.0 + 2.0),
                              self.board_h - text_pt[1])
                painter.save()
                painter.translate(mid)
                painter.rotate(-90)
                tw, tv = draw_scene_text(painter, 0.0, 0.0, text, font, color)
                painter.restore()
                box = QRectF(mid.x() - tv / 2.0 - 1.0,
                             mid.y() - tw / 2.0 - 1.5,
                             tv + 2.0, tw + 3.0)
            else:
                shift = self._dim_text_shift(dim["axis"], pa, pb, th, scale)
                mid = QPointF(text_pt[0], self.board_h - text_pt[1]) + shift
                tw, th = draw_scene_text(painter, mid.x(), mid.y(),
                                         text, font, color)
                box = QRectF(mid.x() - tw / 2.0 - 1.5,
                             mid.y() - th / 2.0 - 1.0,
                             tw + 3.0, th + 2.0)
            self.dim_rects.append((box, index))
        # 标注模式：所有可捕捉点常亮，悬停点放大
        anchor_radius = self.dim_snap_size / (2 * scale)
        if self.dim_mode:
            painter.setPen(QPen(QColor("#42a5f5"), 0))
            painter.setBrush(QBrush(QColor(66, 165, 245, 70)))
            for anchor in self.dim_anchor_candidates():
                p = anchor["pt"]
                painter.drawEllipse(QPointF(p[0], self.board_h - p[1]), anchor_radius, anchor_radius)
            if self.hover_anchor:
                p = self.hover_anchor["pt"]
                hover_pen = QPen(QColor("#ef6c00"), 1.6)
                hover_pen.setCosmetic(True)
                painter.setPen(hover_pen)
                painter.setBrush(QBrush(QColor("#ffcc80")))
                radius = anchor_radius * 1.5
                painter.drawEllipse(QPointF(p[0], self.board_h - p[1]), radius, radius)
        if self.dim_mode and self.pending_anchor is not None:
            p = self.pending_anchor["pt"]
            painter.setPen(QPen(QColor("#00695c"), 0))
            painter.setBrush(QBrush(QColor("#80cbc4")))
            radius = anchor_radius * 1.25
            painter.drawEllipse(QPointF(p[0], self.board_h - p[1]), radius, radius)
        if self.dim_mode and self.pending_dim is not None:
            # 与自定义画孔一致：先画延长线和尺寸预览，再移动鼠标落位
            a, b = self.pending_dim
            kind = self._pending_kind()
            la, lb, ext, text_pt = dimension_layout(
                a["pt"], b["pt"], kind, self.dim_preview_axis,
                self.dim_preview_offset)
            color = QColor("#00695c")
            preview_font = QFont(self.dim_style.get("font") or "Microsoft YaHei")
            apply_text_format(preview_font, self.dim_style)
            preview_font.setPointSizeF(float(self.dim_style.get("size") or 8.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(color, 0, Qt.PenStyle.DashLine))
            for p0, p1 in ext:
                painter.drawLine(QPointF(p0[0], self.board_h - p0[1]),
                                 QPointF(p1[0], self.board_h - p1[1]))
            painter.setPen(QPen(color, 1.2))
            pa = QPointF(la[0], self.board_h - la[1])
            pb = QPointF(lb[0], self.board_h - lb[1])
            painter.drawLine(pa, pb)
            for p in (la, lb):
                py = self.board_h - p[1]
                if kind == "aligned":
                    dx, dy = pb.x() - pa.x(), pb.y() - pa.y()
                    n = math.hypot(dx, dy) or 1.0
                    nx, ny = -dy / n * 5.0, dx / n * 5.0
                    painter.drawLine(QPointF(p[0] - nx, py - ny),
                                     QPointF(p[0] + nx, py + ny))
                elif self.dim_preview_axis == "x":
                    painter.drawLine(QPointF(p[0], py - 5), QPointF(p[0], py + 5))
                else:
                    painter.drawLine(QPointF(p[0] - 5, py), QPointF(p[0] + 5, py))
            value = (math.hypot(b["pt"][0] - a["pt"][0],
                                b["pt"][1] - a["pt"][1]) if kind == "aligned"
                     else abs(a["pt"][0] - b["pt"][0]) if self.dim_preview_axis == "x"
                     else abs(a["pt"][1] - b["pt"][1]))
            th = QFontMetricsF(preview_font).lineSpacing()
            if self.dim_preview_axis == "y":
                mid = QPointF(text_pt[0] - (th / 2.0 + 2.0),
                              self.board_h - text_pt[1])
                painter.save()
                painter.translate(mid)
                painter.rotate(-90)
                draw_scene_text(painter, 0.0, 0.0,
                                "%.1f mm" % value, preview_font, color)
                painter.restore()
            else:
                shift = self._dim_text_shift(self.dim_preview_axis,
                                             pa, pb, th, scale)
                mid = QPointF(text_pt[0], self.board_h - text_pt[1]) + shift
                draw_scene_text(painter, mid.x(), mid.y(),
                                "%.1f mm" % value, preview_font, color)
        # 选择模式：鼠标靠近可选中孔时高亮提示
        hover = self.hover_item
        if (hover is not None and not self.dim_mode
                and not hover.isSelected()):
            try:
                box = hover.sceneBoundingRect()
            except RuntimeError:
                self.hover_item = None
                return
            painter.setBrush(QBrush(QColor(30, 136, 229, 26)))
            painter.setPen(QPen(QColor("#1e88e5"), 1.6, Qt.PenStyle.DashLine))
            painter.drawRect(box.adjusted(-1.5, -1.5, 1.5, 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)

    def leaveEvent(self, event):
        if self.hover_item is not None or self.hover_anchor is not None:
            self.hover_item = None
            self.hover_anchor = None
            self.viewport().update()
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            scene_pt = self.mapToScene(event.position().toPoint())
            for box, index in self.dim_rects:
                if box.contains(scene_pt):
                    self.window_ref.edit_dimension_at(index)
                    event.accept()
                    return
        super().mouseDoubleClickEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh_scene_rect()
        place = getattr(self.window_ref, "_place_preview", None)
        if callable(place):
            place()

    def move_item(self, item, x, y, snap=False, align=True):
        bw, bh = item.bbox_size()
        if snap and self.grid_step > 0:
            x = round(x / self.grid_step) * self.grid_step
            y = round(y / self.grid_step) * self.grid_step
        dx = dy = 0.0
        if item.rec.get("kind") == "imported":
            left, bottom, bw, bh = hole_bbox(item.rec)
            dx = left - float(item.rec["x"])
            dy = bottom - float(item.rec["y"])
        centers = []
        if align:
            for other in self.items:
                if other is item or (other.rec.get("kind") or "rect") in HOLE_TEXT_KINDS:
                    continue
                ox, oy, ow, oh = hole_bbox(other.rec)
                centers.append((ox + ow / 2.0, oy + oh / 2.0))
            scale = abs(self.transform().m11()) or 1.0
            aligned_x, aligned_y, gx, gy = center_aligned_position(
                x + dx, y + dy, bw, bh, centers, 7.0 / scale)
        else:
            aligned_x, aligned_y, gx, gy = x + dx, y + dy, None, None
        nx, ny = self.clamp_hole_pos(aligned_x, aligned_y, bw, bh)
        nx, ny = nx - dx, ny - dy
        self.drag_guides = {"x": gx, "y": gy} if gx is not None or gy is not None else {}
        item.rec["x"], item.rec["y"] = nx, ny
        item.refresh_from_record()
        self.update_annotation_position(item.rec)
        self.window_ref.refresh_dims()
        self.viewport().update()
        self.window_ref.show_status("孔：X=%.1f Y=%.1f mm" % (nx, ny))

    def commit_item(self, item):
        self.window_ref.store.update_hole(
            item.rec["id"], x=item.rec["x"], y=item.rec["y"],
            rotation=item.rec.get("rotation") or 0)
        self.window_ref.revalidate()

    def item_menu(self, item, screen_pos):
        menu = QMenu(self)
        act_prop = menu.addAction("属性…")
        if item.rec.get("kind") == "imported":
            menu.addAction("查看与标注 DXF 孔…",
                           lambda: self.window_ref.draw_custom_shape(item=item))
        act_copy = menu.addAction("复制…")
        act_cut_copy = menu.addAction("复制到剪贴板")
        act_paste = menu.addAction("粘贴")
        act_rot = menu.addAction("旋转（输入角度）…")
        act_array = menu.addAction("阵列…")
        locked = bool(item.rec.get("locked"))
        act_lock = menu.addAction("解锁位置" if locked else "锁定位置")
        part_id = (int(item.rec.get("part_id") or 0)
                   or int(item.rec.get("part_item_id") or 0))
        act_unlink = menu.addAction("解除零件关联")
        act_unlink.setEnabled(bool(part_id))
        menu.addSeparator()
        act_undo = menu.addAction("撤销孔位移动（Ctrl+Z）")
        act_undo.setEnabled(bool(self.window_ref._position_undo))
        act_redo = menu.addAction("重做孔位移动（Ctrl+Y）")
        act_redo.setEnabled(bool(self.window_ref._position_redo))
        menu.addSeparator()
        act_del = menu.addAction("删除")
        chosen = menu.exec(screen_pos)
        if chosen is act_prop:
            self.window_ref.edit_hole(item)
        elif chosen is act_copy:
            self.window_ref.duplicate_hole(item)
        elif chosen is act_cut_copy:
            self.window_ref.copy_selected_holes()
        elif chosen is act_paste:
            self.window_ref.paste_holes()
        elif chosen is act_rot:
            self.window_ref.rotate_hole(item)
        elif chosen is act_array:
            self.window_ref.array_hole(item)
        elif chosen is act_lock:
            self.window_ref.toggle_hole_lock(item)
        elif chosen is act_unlink:
            self.window_ref.unlink_part(item)
        elif chosen is act_undo:
            self.window_ref.undo_position_edit()
        elif chosen is act_redo:
            self.window_ref.redo_position_edit()
        elif chosen is act_del:
            # 只删右键指向的这个孔，避免误删其它已选孔
            self.window_ref.delete_hole_item(item)

    def keyPressEvent(self, event):
        from .selection import is_select_all, select_scene_items
        if is_select_all(event) and select_scene_items(self.scene()):
            self.sel_order = [item for item in self.items if item.isSelected()]
            self.viewport().update()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self._clear_selection_box()
            if self.dim_mode or self.pending_anchor is not None:
                self.window_ref.exit_dim_mode()
            self.cancel_dim()
            self.selected_dim = None
            self.viewport().update()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Delete:
            if not self.delete_selected_dim():
                self.window_ref.delete_selected()
            event.accept()
            return
        if event.key() == Qt.Key.Key_R:
            for it in self.items:
                if it.isSelected():
                    self.window_ref.rotate_hole(it)
                    break
            event.accept()
            return
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            if event.key() == Qt.Key.Key_C:
                self.window_ref.copy_selected_holes()
                event.accept()
                return
            if event.key() == Qt.Key.Key_V:
                self.window_ref.paste_holes()
                event.accept()
                return
        super().keyPressEvent(event)

    def _scale_factor_ok(self, factor):
        cur = abs(self.transform().m11())
        target = cur * factor
        return 0.02 <= target <= 80.0

    def wheelEvent(self, event):
        """滚轮任意缩放（以鼠标位置为锚点），右键拖动平移。"""
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        factor = 1.15 if delta > 0 else 1 / 1.15
        self._apply_zoom(factor, event.position().toPoint())
        event.accept()

    def _apply_zoom(self, factor, anchor_pt):
        """按视口锚点缩放，并同步外扩场景范围（保证缩小后仍可平移）。"""
        if not self._scale_factor_ok(factor):
            return
        sp = self.mapToScene(anchor_pt)
        old_anchor = self.transformationAnchor()
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.scale(factor, factor)
        self.setTransformationAnchor(old_anchor)
        self.refresh_scene_rect()
        dp = self.mapFromScene(sp) - anchor_pt
        self.horizontalScrollBar().setValue(
            self.horizontalScrollBar().value() + dp.x())
        self.verticalScrollBar().setValue(
            self.verticalScrollBar().value() + dp.y())
        self._view_custom = True
        place = getattr(self.window_ref, "_place_preview", None)
        if callable(place):
            place()

    def zoom_by(self, factor):
        self._apply_zoom(factor, self.viewport().rect().center())

    def fit_board(self):
        if self.board_w > 0 and self.board_h > 0:
            self.fitInView(self._board_rect(),
                           Qt.AspectRatioMode.KeepAspectRatio)
            self._fitted = True
            self._view_custom = False
            self.refresh_scene_rect()
            self.centerOn(self._board_rect().center())
            place = getattr(self.window_ref, "_place_preview", None)
            if callable(place):
                place()

    # ----- 标注 -----
    def clear_annotations(self):
        for it in self.annotation_items:
            self.scene_ref.removeItem(it)
        self.annotation_items = []
        self.annotation_map = {}

    def _add_text(self, text, x, y, style):
        t = _hole_label_item(text, style)
        t.setPos(QPointF(x, y))
        self.scene_ref.addItem(t)
        self.annotation_items.append(t)
        return t

    def part_text_of(self, hole):
        """孔已关联零件时的「元件名称-零部件名称」；未关联返回空串。"""
        if not (int(hole.get("part_id") or 0)
                or int(hole.get("part_item_id") or 0)):
            return ""
        return str(hole.get("part_text") or "")

    def refresh_annotations(self, holes, show=True):
        self.clear_annotations()
        if not show:
            return
        # 孔名称显示在孔的上方，孔自带尺寸标注显示在孔的下方（不显示孔边距）
        db = getattr(self.window_ref, "db", None)
        defaults = {linked: default_name_style("hole", linked=linked, db=db)
                    for linked in (False, True)}
        for idx, hole in annotated_holes(holes):
            name, dim_text = hole_annotation_text(hole, idx)
            part_text = self.part_text_of(hole)
            style = name_style(hole, defaults[bool(part_text)])
            name = hole_annotation_name(hole, idx)
            self.annotation_map[hole.get("id")] = (
                self._add_text(name, 0, 0, style),
                self._add_text(dim_text, 0, 0, style) if dim_text else None,
                None,
            )
            self.update_annotation_position(hole)

    def update_annotation_position(self, hole):
        """拖动孔时文字跟随移动（不重建图元，避免闪烁）。"""
        pair = self.annotation_map.get(hole.get("id"))
        if not pair:
            return
        bbox = hole_bbox(hole)
        name_item, dim_item, part_item = pair
        try:
            name_item.setPos(_hole_label_position(
                name_item, bbox, self.board_w, self.board_h, above=True))
            below = self.board_h - bbox[1] + 3.0
            if dim_item is not None:
                pos = _hole_label_position(dim_item, bbox, self.board_w, self.board_h, above=False)
                dim_item.setPos(pos)
                below = pos.y()
            if part_item is not None:
                # 兼容旧版三行标注：插头名称现在已合并到孔名后面。
                part_item.setPos(bbox[0], below)
        except RuntimeError:
            pass


class TextItemDialog(QDialog):
    """文字标注对话框：多行文字 + 字体 / 字号 / 颜色。"""

    def __init__(self, text, meta, parent=None):
        super().__init__(parent)
        self.setWindowTitle("文字标注")
        self.resize(360, 300)
        self._color = QColor((meta or {}).get("color") or DEFAULT_TEXT["color"])
        form = QFormLayout(self)

        self.ed_text = QPlainTextEdit(self)
        self.ed_text.setPlainText(str(text or ""))
        self.ed_text.setPlaceholderText("输入文字，可多行（回车换行）")
        form.addRow("文字", self.ed_text)

        self.cb_font = QFontComboBox(self)
        self.cb_font.setCurrentFont(QFont((meta or {}).get("font")
                                          or DEFAULT_TEXT["font"]))
        form.addRow("字体", self.cb_font)
        self.format_buttons = TextFormatButtons(meta, self, preview=self.ed_text)
        form.addRow(i18n.tr("文字格式"), self.format_buttons)

        self.sp_size = QSpinBox(self)
        self.sp_size.setRange(1, 300)
        self.sp_size.setSuffix(" mm")
        self.sp_size.setValue(int(round(float((meta or {}).get("size")
                                               or DEFAULT_TEXT["size"]))))
        form.addRow("大小", self.sp_size)

        row = QWidget(self)
        hbox = QHBoxLayout(row)
        hbox.setContentsMargins(0, 0, 0, 0)
        self.btn_color = QPushButton(self)
        self.btn_color.setFixedSize(60, 24)
        self.btn_color.setToolTip("选择文字颜色")
        self.btn_color.clicked.connect(self._pick_color)
        self._sync_color()
        hbox.addWidget(self.btn_color)
        hbox.addStretch(1)
        form.addRow("颜色", row)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel, self)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form.addRow(self.buttons)

    def _sync_color(self):
        self.btn_color.setStyleSheet(
            "background-color:%s;border:1px solid #90a4ae;border-radius:3px;"
            % self._color.name())

    def _pick_color(self):
        col = choose_color(self._color, self, "文字颜色")
        if col.isValid():
            self._color = col
            self._sync_color()

    def text(self):
        return self.ed_text.toPlainText()

    def meta(self):
        return {"font": self.cb_font.currentFont().family(),
                "size": float(self.sp_size.value()),
                "color": self._color.name(),
                **self.format_buttons.values()}


class HolePropertyDialog(QDialog):
    def __init__(self, item, parent=None):
        super().__init__(parent)
        self.item = item
        self.setWindowTitle("孔属性")
        form = QFormLayout(self)
        self.sp_x = QDoubleSpinBox(); self.sp_y = QDoubleSpinBox()
        for sp in (self.sp_x, self.sp_y):
            sp.setRange(-10000, 10000); sp.setDecimals(1); sp.setSuffix(" mm")
        self.sp_x.setValue(float(item.rec.get("x") or 0))
        self.sp_y.setValue(float(item.rec.get("y") or 0))
        self.sp_rot = QDoubleSpinBox()
        self.sp_rot.setRange(0, 359.9)
        self.sp_rot.setDecimals(1)
        self.sp_rot.setSingleStep(5)
        self.sp_rot.setSuffix("°")
        self.sp_rot.setValue(float(item.rec.get("rotation") or 0) % 360)
        self.position_inputs = [(key, spin, spin.value())
                                for key, spin in (("x", self.sp_x), ("y", self.sp_y),
                                                  ("rotation", self.sp_rot))]
        self.ed_label = QLineEdit(str(item.rec.get("label") or ""))
        form.addRow("名称:", self.ed_label)
        form.addRow("X:", self.sp_x)
        form.addRow("Y:", self.sp_y)
        form.addRow("旋转角:", self.sp_rot)
        kind = item.rec.get("kind") or "rect"
        self.kind = kind
        self.ed_dimension_label = None
        if kind == "circle":
            self.sp_d = QDoubleSpinBox(); self.sp_d.setRange(0.1, 2000)
            self.sp_d.setValue(float(item.rec.get("d") or 1))
            form.addRow("直径:", self.sp_d)
        elif kind in ("rect", "slot"):
            self.sp_w = QDoubleSpinBox(); self.sp_w.setRange(0.1, 5000)
            self.sp_w.setValue(float(item.rec.get("w") or 1))
            self.sp_h = QDoubleSpinBox(); self.sp_h.setRange(0.1, 5000)
            self.sp_h.setValue(float(item.rec.get("h") or 1))
            form.addRow("宽/长:", self.sp_w)
            form.addRow("高/宽:", self.sp_h)
            if kind == "rect":
                self.sp_r = QDoubleSpinBox(); self.sp_r.setRange(0, 2000)
                self.sp_r.setValue(float(item.rec.get("r") or 0))
                form.addRow("圆角 R:", self.sp_r)
        elif kind == "line":
            pts = _hole_points(item.rec)
            if len(pts) >= 2:
                length = math.hypot(float(pts[1][0]) - float(pts[0][0]),
                                    float(pts[1][1]) - float(pts[0][1]))
            else:
                length = float(item.rec.get("w") or 1)
            self.sp_len = QDoubleSpinBox()
            self.sp_len.setRange(0.1, 20000)
            self.sp_len.setValue(max(0.1, length))
            form.addRow("长度:", self.sp_len)
            form.addRow(QLabel("刻线方向沿用当前绘制方向。"))
        elif kind == "cross":
            self.sp_d = QDoubleSpinBox(); self.sp_d.setRange(0.1, 2000)
            self.sp_d.setValue(float(item.rec.get("d") or 1))
            form.addRow("十字尺寸:", self.sp_d)
        elif kind == "custom":
            self.sp_scale = QDoubleSpinBox(); self.sp_scale.setRange(0.05, 20)
            self.sp_scale.setDecimals(3)
            self.sp_scale.setValue(float(item.rec.get("scale") or 1))
            form.addRow("缩放:", self.sp_scale)
            form.addRow(QLabel("DXF 自定义孔不可改孔型。"))
        elif kind == "imported":
            self.sp_scale = QDoubleSpinBox(); self.sp_scale.setRange(0.05, 20)
            self.sp_scale.setDecimals(3)
            self.sp_scale.setValue(float(item.rec.get("scale") or 1))
            self.sp_scale.setEnabled(False)
            form.addRow("缩放:", self.sp_scale)
            form.addRow(i18n.tr("显示尺寸:"), QLabel(hole_dimension_text(item.rec) + " mm"))
        if kind in ("custom", "imported"):
            self._default_dimension_label = hole_dimension_text(item.rec)
            self.ed_dimension_label = QLineEdit(hole_annotation_text(item.rec, 0)[1])
            self.ed_dimension_label.setToolTip(
                i18n.tr("清空则完全不显示这一行；需要时可用“恢复默认”找回。"))
            self.ed_dimension_label.setPlaceholderText(
                i18n.tr("留空则不显示 DXF 尺寸行"))
            reset = QPushButton(i18n.tr("恢复默认"))
            reset.setAutoDefault(False)
            reset.clicked.connect(
                lambda: self.ed_dimension_label.setText(self._default_dimension_label))
            row = QHBoxLayout()
            row.addWidget(self.ed_dimension_label, 1)
            row.addWidget(reset)
            form.addRow(i18n.tr("DXF 尺寸显示文字"), row)
        db = getattr(getattr(getattr(item, "canvas_ref", None), "window_ref", None), "db", None)
        self.name_style = NameStyleEditor(
            default_name_style("hole", linked=bool(item.rec.get("part_text")), db=db), self,
            override=item.rec.get("name_style") or "")
        form.addRow(i18n.tr("孔位备注文字样式"), self.name_style)
        self.size_values = {key: getattr(self, "sp_" + key).value()
                            for key in ("w", "h", "r", "d", "len", "scale")
                            if hasattr(self, "sp_" + key)}
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def apply(self):
        for key, spin, initial in self.position_inputs:
            if spin.value() != initial:
                self.item.rec[key] = spin.value()
        self.item.rec["label"] = self.ed_label.text().strip()
        self.item.rec["name_style"] = self.name_style.stored_override()
        if self.ed_dimension_label is not None:
            text = self.ed_dimension_label.text().strip()
            self.item.rec["dimension_label"] = None if text == self._default_dimension_label else text
        size_changes = {}
        for key, initial in self.size_values.items():
            spin = getattr(self, "sp_" + key)
            if spin.isEnabled() and spin.value() != initial:
                size_changes[key] = spin.value()
        length = size_changes.pop("len", None)
        self.item.rec.update(size_changes)
        if self.kind == "line" and length is not None:
            pts = _hole_points(self.item.rec)
            if len(pts) >= 2:
                old = math.hypot(float(pts[1][0]) - float(pts[0][0]),
                                 float(pts[1][1]) - float(pts[0][1]))
                k = length / old if old > 1e-9 else 1.0
                new = [[float(p[0]) * k, float(p[1]) * k] for p in pts]
                xs = [p[0] for p in new]
                ys = [p[1] for p in new]
                self.item.rec["points"] = new
                self.item.rec["w"] = max(xs) - min(xs)
                self.item.rec["h"] = max(ys) - min(ys)
        elif self.kind == "cross" and "d" in size_changes:
            self.item.rec["w"] = self.item.rec["h"] = size_changes["d"]
        self.item.refresh_from_record()


class _PreviewGrip(QWidget):
    """预览框左下角的大小调节手柄。

    内层的三维视图会吃掉落在自己区域里的鼠标事件，所以在边框上再叠一个
    独立的子控件专门负责拖动改变宽高。
    """

    def __init__(self, box):
        super().__init__(box)
        self.setObjectName("previewGrip")
        self.box = box
        self._drag = None
        self.setFixedSize(box.GRIP, box.GRIP)
        self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        self.setToolTip("拖动调整三维预览大小")

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setPen(QPen(QColor(theme.palette(theme.current())["border_strong"]), 1.2))
        h, w = self.height(), self.width()
        for i in range(3):
            off = 3 + i * 4
            p.drawLine(1, h - 1 - off, 1 + off, h - 1)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = (event.globalPosition().toPoint(),
                          self.box.width(), self.box.height())
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag is None:
            return
        start, w0, h0 = self._drag
        gp = event.globalPosition().toPoint()
        self.box.resize(max(self.box.MIN_W, w0 - (gp.x() - start.x())),
                        max(self.box.MIN_H, h0 + (gp.y() - start.y())))
        self.box.restore()
        event.accept()

    def mouseReleaseEvent(self, event):
        self._drag = None
        event.accept()


class PreviewBox(QFrame):
    """固定在绘图视口右上角的三维预览（带边框与恢复默认位置按钮）。"""

    MARGIN = 12
    GRIP = 16          # 左下角可拖动调整大小的热区
    MIN_W = 200
    MIN_H = 160

    def __init__(self, host, view):
        # 注意：必须挂在 QGraphicsView 本身（而不是 viewport）上。
        # viewport 在滚动时会连子控件一起平移，挂在其上会导致预览跟着漂。
        super().__init__(host)
        self.setObjectName("previewBox")
        self.setMinimumSize(self.MIN_W, self.MIN_H)
        self.resize(302, 244)
        self.setMouseTracking(True)
        self._resize_drag = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)
        header = QFrame(self)
        header.setObjectName("previewHeader")
        head = QHBoxLayout(header)
        head.setContentsMargins(6, 1, 2, 1)
        title = QLabel("三维")
        head.addWidget(title)
        head.addStretch(1)
        self.b_reset = _tool_btn("home", "恢复默认位置（绘图区右上角）")
        head.addWidget(self.b_reset)
        lay.addWidget(header)
        self.host = host
        self.view = view
        lay.addWidget(view, 1)
        # 左下角大小调节手柄：浮在内层视图之上，否则事件被视图吃掉
        self.grip = _PreviewGrip(self)
        self.grip.raise_()

    def apply_ui_theme(self):
        self.b_reset.setIcon(_icon("home"))
        theme.style_toolbar_button(self.b_reset)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        grip = getattr(self, "grip", None)
        if grip is not None:
            grip.move(1, self.height() - grip.height() - 1)
            grip.raise_()

    def restore(self):
        """定位到绘图视口的右上角（视口滚动不会改变这里的屏幕位置）。"""
        host = getattr(self, "host", None)
        if host is None:
            return
        g = host.viewport().geometry()
        x = g.x() + max(0, g.width() - self.width() - self.MARGIN)
        y = g.y() + self.MARGIN
        self.move(x, y)
        self.raise_()

    # ----- 左下角拖动调整大小（右上角保持不动） -----
    def _on_grip(self, pos):
        return (pos.x() <= self.GRIP
                and pos.y() >= self.height() - self.GRIP)

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self._on_grip(event.position())):
            self._resize_drag = (event.globalPosition().toPoint(),
                                 self.width(), self.height())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resize_drag is not None:
            start, w0, h0 = self._resize_drag
            gp = event.globalPosition().toPoint()
            w = max(self.MIN_W, w0 - (gp.x() - start.x()))
            h = max(self.MIN_H, h0 + (gp.y() - start.y()))
            self.resize(w, h)
            self.restore()
            event.accept()
            return
        if self._on_grip(event.position()):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._resize_drag is not None:
            self._resize_drag = None
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ArrayDialog(QDialog):
    """阵列复制：行 / 列与间距。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("阵列复制孔位")
        form = QFormLayout(self)
        self.sp_rows = QSpinBox()
        self.sp_rows.setRange(1, 50)
        self.sp_rows.setValue(2)
        self.sp_cols = QSpinBox()
        self.sp_cols.setRange(1, 50)
        self.sp_cols.setValue(1)
        self.sp_dx = QDoubleSpinBox()
        self.sp_dx.setRange(-5000, 5000)
        self.sp_dx.setDecimals(1)
        self.sp_dx.setSuffix(" mm")
        self.sp_dx.setValue(60)
        self.sp_dy = QDoubleSpinBox()
        self.sp_dy.setRange(-5000, 5000)
        self.sp_dy.setDecimals(1)
        self.sp_dy.setSuffix(" mm")
        self.sp_dy.setValue(60)
        form.addRow(i18n.tr("行数:"), self.sp_rows)
        form.addRow(i18n.tr("列数:"), self.sp_cols)
        form.addRow(i18n.tr("行间距（正数向上）:"), self.sp_dy)
        form.addRow(i18n.tr("列间距（正数向右）:"), self.sp_dx)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)


class _HoleList(QTreeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

    def selectionCommand(self, index, event=None):
        if event is not None and hasattr(event, "modifiers"):
            modifiers = event.modifiers()
            if (modifiers & Qt.KeyboardModifier.ShiftModifier
                    and not modifiers & Qt.KeyboardModifier.ControlModifier):
                return QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
        return super().selectionCommand(index, event)


class _PartList(QTreeWidget):
    """柜内零件方框：与柜内布局同一套分类树（可折叠）。

    分组顺序 / 组名来自 cabinet_layout.part_category_groups；辅件组
    「导轨、线槽、固定端子」与布局图的辅件框同名（始终保留）。
    状态色：未关联且未放置 = 红（可拖去关联孔位）；已关联到孔、或已放入
    版面 = 绿（拦截拖动）；拖动进行中 = 橙。辅件没有项目零件 id，不可关联。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(True)
        self.setIndentation(12)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setExpandsOnDoubleClick(True)

    @staticmethod
    def payload(item):
        data = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        return data if isinstance(data, dict) else {}

    def drag_mime(self, item):
        """未关联且未放置（红色）零件 → 拖放 MIME；绿色 / 辅件 / 组头返回 None。"""
        data = self.payload(item)
        if (data.get("kind") != "part" or not data.get("part_id")
                or data.get("placed") or data.get("associated")):
            return None
        mime = QMimeData()
        mime.setData(PART_MIME, str(int(data["part_id"])).encode("utf-8"))
        mime.setText(str(data.get("name") or ""))
        return mime

    def startDrag(self, actions):
        item = self.currentItem()
        data = self.payload(item)
        if data.get("kind") != "part" or not data.get("part_id"):
            return
        name = str(data.get("name") or item.text(0))
        mime = self.drag_mime(item)
        if mime is None:
            win = self.window()
            if hasattr(win, "show_status"):
                if data.get("associated"):
                    win.show_status(
                        "「%s」已关联到孔「%s」，一个零件只能关联一次；"
                        "请先右键「解除关联」再重新关联。"
                        % (name, data.get("hole_text") or ""), warn=True)
                else:
                    win.show_status(
                        "「%s」已放入柜内布局图（绿色），不能关联孔位；"
                        "请拖动红色（未关联）零件。" % name, warn=True)
            return
        item.setForeground(0, QBrush(QColor(PART_DRAG_COLOR)))
        self.viewport().update()
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)
        # 拖放成功后 link_part_to_hole 会重建整棵树，旧 item 可能已被销毁
        try:
            item.setForeground(0, QBrush(QColor(theme.status_red())))
            self.viewport().update()
        except RuntimeError:
            pass

    def contextMenuEvent(self, event):
        item = self.itemAt(event.pos())
        data = self.payload(item)
        menu = QMenu(self)
        is_part = (data.get("kind") == "part" and bool(data.get("part_id")))
        act_link = menu.addAction("关联孔位…")
        act_link.setEnabled(is_part and not data.get("placed")
                            and not data.get("associated"))
        act_unlink = menu.addAction("解除关联")
        act_unlink.setEnabled(is_part and bool(data.get("associated")))
        chosen = menu.exec(event.globalPos())
        win = self.window()
        if chosen is act_link and hasattr(win, "link_part_from_menu"):
            win.link_part_from_menu(data)
        elif chosen is act_unlink and hasattr(win, "unlink_part_by_id"):
            win.unlink_part_by_id(int(data.get("part_id") or 0))


class HoleWindow(QWidget):
    """柜位孔图独立窗口（每面独立绘制与保存）。"""

    settings_requested = Signal()

    def __init__(self, db, cabinet_id=None, parent=None):
        super().__init__(parent)
        # 独立顶层窗口（与线束图一致），不嵌入主界面
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.Window)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowTitle("柜位孔图（开孔）")
        self.resize(1180, 780)
        self.db = db
        self.store = CabinetStore(db)
        self.current_cabinet_id = cabinet_id
        self.current_face = "front"
        self.last_messages = []
        self._win3d = None
        self._position_undo = []
        self._position_redo = []
        self._position_edit_before = None

        bar = QHBoxLayout()
        bar.addWidget(QLabel("柜体:"))
        self.cb_cab = QComboBox()
        self.cb_cab.setFont(theme.cabinet_name_font())
        self.cb_cab.setMinimumWidth(180)
        bar.addWidget(self.cb_cab)
        bar.addWidget(QLabel("面:"))
        self.cb_face = QComboBox()
        for key, label in FACES:
            self.cb_face.addItem(label, key)
        bar.addWidget(self.cb_face)
        self.lbl_view = QLabel("")
        self.lbl_view.setProperty("muted", True)
        bar.addWidget(self.lbl_view)
        self.b_cab = _text_btn("柜体尺寸", "修改柜体外尺寸…")
        self.b_shell = _text_btn("柜壳设置", "开门 / 底座 / 边缘边框…")
        self.b_3d = _text_btn("三维预览", "打开三维预览窗口…")
        self.b_clear_3d = _text_btn("清除三维", "清除当前柜体外形尺寸，保留孔位和布局")
        self.b_clear_3d.clicked.connect(self._clear_cabinet_3d)
        for wgt in (self.b_cab, self.b_clear_3d, self.b_shell, self.b_3d):
            bar.addWidget(wgt)
        bar.addSpacing(12)
        bar.addStretch(1)
        self.b_settings = _tool_btn("settings", "打开开孔与布局图设置",
                                    lambda: self.settings_requested.emit())
        bar.addWidget(self.b_settings)
        # 导出在第一排右侧，导入在第二排右侧
        self.b_import = _text_btn("导入 DXF 孔", "导入 DXF 文件里的闭合轮廓为导入孔")
        self.b_import_gallery = _text_btn("从图库导入", "从本地图库选择 DXF 导入为孔")
        self.b_import_gallery.setIcon(theme.gallery_icon(stroke_width=theme.SECONDARY_TOOL_STROKE))
        self.b_import_gallery.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        theme.style_toolbar_button(self.b_import_gallery)
        self.b_dxf = _text_btn("导出 DXF…", "把当前开孔图导出为 DXF")
        self.b_pdf = _text_btn("导出 PDF…", "把当前开孔图导出为 PDF")
        for wgt in (self.b_dxf, self.b_pdf):
            bar.addWidget(wgt)

        bar2 = QHBoxLayout()
        bar2.addWidget(QLabel("孔型:"))
        self.cb_kind = QComboBox()
        for key, label in HOLE_KIND_LABELS:
            self.cb_kind.addItem(label, key)
        bar2.addWidget(self.cb_kind)
        self.lbl_a = QLabel("宽:")
        self.sp_a = QDoubleSpinBox()
        self.sp_a.setRange(0.1, 5000)
        self.sp_a.setDecimals(1)
        self.sp_a.setValue(40)
        self.lbl_b = QLabel("高:")
        self.sp_b = QDoubleSpinBox()
        self.sp_b.setRange(0.1, 5000)
        self.sp_b.setDecimals(1)
        self.sp_b.setValue(30)
        self.lbl_r = QLabel("圆角 R:")
        self.sp_r = QDoubleSpinBox()
        self.sp_r.setRange(0, 2000)
        self.sp_r.setDecimals(1)
        self.sp_r.setValue(0)
        self.lbl_shape = QLabel("形状:")
        self.cb_shape = QComboBox()
        self.cb_shape.setMinimumWidth(150)
        self.b_draw_shape = _tool_btn("pencil", "编辑孔图形…")
        self.b_new_shape = _tool_btn("plus", "新建自定义孔…")
        self.b_new_shape.setToolTip("新建一个自定义孔轮廓（保存为当前项目的模板）")
        self.b_rename_shape = _tool_btn("edit", "重命名自定义孔…")
        self.b_rename_shape.setToolTip("修改下拉中当前自定义孔模板的名称")
        self.b_del_shape = _tool_btn("trash", "删除自定义孔")
        self.b_del_shape.setToolTip(
            "删除：画布上选中了自定义孔时只删该孔位（模板保留）；\n"
            "未选中孔位时删除下拉中的自定义孔模板（需二次确认）")
        self.b_export_shape = _text_btn("导出 DXF…", "把当前自定义孔模板导出为 DXF")
        for wgt in (self.lbl_a, self.sp_a, self.lbl_b, self.sp_b,
                    self.lbl_r, self.sp_r, self.lbl_shape, self.cb_shape,
                    self.b_draw_shape, self.b_new_shape, self.b_rename_shape,
                    self.b_del_shape, self.b_export_shape):
            bar2.addWidget(wgt)
        self.b_add = QToolButton()
        self.b_add.setText("生成")
        self.b_add.setToolTip("生成孔（在当前面中心）")
        self.b_add.setProperty("drawingActionTone", "generate")
        _bordered(self.b_add)
        bar2.addWidget(self.b_add)
        bar2.addStretch(1)
        bar2.addWidget(self.b_import)
        bar2.addWidget(self.b_import_gallery)
        self.b_zoom_in = _tool_btn("zoom_in", "放大")
        self.b_zoom_out = _tool_btn("zoom_out", "缩小")
        self.b_fit = _tool_btn("fit", "适应窗口")
        self.chk_dim = QCheckBox("名称")
        self.chk_dim.setChecked(QSettings().value("ui/hole_names_visible", True, type=bool))
        self.chk_dim.setToolTip("显示孔名称（图上标注文字）")
        bar3 = QHBoxLayout()
        self.b_dim = _tool_btn("dim", "标注尺寸（点两个锚点；双击数字改值驱动孔位）",
                               checkable=True)
        self.cb_dim_snap = QComboBox()
        self.cb_dim_snap.setToolTip("标注捕捉方式（默认自动；也可在画布上按中键切换）")
        for key, label in DIM_SNAPS:
            self.cb_dim_snap.addItem(_icon(DIM_SNAP_ICONS.get(key, "dim")), label, key)
        self.cb_dim_snap.setFixedWidth(96)
        self.cb_dim_kind = QComboBox()
        self.cb_dim_kind.setToolTip("标注类型：线性 / 对齐")
        for key, label in DIM_KINDS:
            self.cb_dim_kind.addItem(label, key)
        self.cb_dim_kind.setFixedWidth(80)
        self.b_array = _tool_btn("array", "阵列复制…")
        self.b_rot = _tool_btn("rotate", "旋转（输入角度）…")
        self.b_del = _tool_btn("trash", "删除选中")
        self.b_text = _tool_btn("text", "文字标注…（双击文字改字体/颜色/大小）")
        self.b_align_h = _align_btn("h", "水平对齐（Y 对齐到最后选中的孔）")
        self.b_align_v = _align_btn("v", "垂直对齐（X 对齐到最后选中的孔）")
        self.b_align_hd = _align_btn("hdist", "水平均分（左右两个不动，中间等距）")
        self.b_align_vd = _align_btn("vdist", "垂直均分（上下两个不动，中间等距）")
        self.b_center_h = _align_btn("hcenter", "水平居中（选中孔位整体对齐当前面的左右中心）")
        self.b_center_v = _align_btn("vcenter", "竖直居中（选中孔位整体对齐当前面的上下中心）")
        for wgt in (self.b_dim, self.cb_dim_snap, self.cb_dim_kind, self.b_text,
                    self.b_array, self.b_rot, self.b_del, self.b_align_h,
                    self.b_align_v, self.b_align_hd, self.b_align_vd,
                    self.b_center_h, self.b_center_v):
            bar3.addWidget(wgt)
        bar3.addStretch(1)
        for wgt in (self.chk_dim, self.b_zoom_in, self.b_zoom_out, self.b_fit):
            bar3.addWidget(wgt)

        self.canvas = HoleCanvas(self)
        # 三维预览：带边框的小窗，固定在绘图视口右上角
        self.preview = Cabinet3DView(cache_frame=True)
        self.preview.setMinimumSize(160, 120)
        self.preview.set_labels(False)
        self.preview.setToolTip(
            "当前面的三维位置（橙色高亮）；左键旋转、中键平移、滚轮缩放")
        self.preview_box = PreviewBox(self.canvas, self.preview)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(60)
        self._preview_timer.timeout.connect(self._rebuild_preview)

        self.hole_list = _HoleList()
        self.hole_list.setMinimumWidth(120)
        self.hole_list.setHeaderHidden(True)
        self.hole_list.setRootIsDecorated(True)
        self.hole_list.setIndentation(14)
        self.hole_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.hole_list.setToolTip(i18n.tr("单击单选孔位，按住 Ctrl 单击多选，双击修改属性"))
        self._group_open = {}        # 分组折叠状态：kind → bool
        # 柜内零件：与柜内布局同一套分类树（可折叠，含辅件组）
        self.part_list = _PartList()
        self.part_list.setMinimumHeight(80)
        self.part_list.setToolTip(
            "柜内零件，分类与柜内布局图一致（可折叠）；\n"
            "红色 = 未关联：拖到孔位或右键「关联孔位」建立关联；\n"
            "绿色 = 已关联孔位，或已放入版面（不能再关联）；\n"
            "拖动中 = 橙色。一个零件只能关联一个孔，右键「解除关联」可改。")
        self.part_names = {}         # 项目零件 id → 「元件名称-零部件名称」
        self._part_state = {}        # 项目零件 id → (是否已放置, 布局项 id)
        self._part_group_open = {}   # 分类折叠状态：组名 → bool
        self._part_sig = None
        self._part_timer = QTimer(self)
        self._part_timer.setInterval(1000)
        self._part_timer.timeout.connect(self._sync_parts_if_changed)
        self.left_splitter = QSplitter(Qt.Orientation.Vertical)
        self.left_splitter.setMinimumWidth(120)
        self.left_splitter.setChildrenCollapsible(False)
        for title, tree in (("孔位列表", self.hole_list), ("柜内零件", self.part_list)):
            section = QWidget()
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(0, 0, 0, 0)
            label = QLabel(title)
            label.setProperty("muted", True)
            section_layout.addWidget(label)
            section_layout.addWidget(tree, 1)
            self.left_splitter.addWidget(section)
        self.left_splitter.setSizes([400, 200])
        left_state = _settings().value("left_splitter_state")
        if left_state is not None:
            try:
                self.left_splitter.restoreState(left_state)
            except (TypeError, RuntimeError):
                pass
        self.left_splitter.splitterMoved.connect(
            lambda: _settings().setValue("left_splitter_state", self.left_splitter.saveState()))
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.left_splitter)
        self.splitter.addWidget(self.canvas)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([260, 900])
        state = _settings().value("splitter_state")
        if state is not None:
            try:
                self.splitter.restoreState(state)
            except (TypeError, RuntimeError):
                pass
        self.splitter.splitterMoved.connect(self._save_splitter)

        self.status = QLabel("")
        self.status.setStyleSheet("padding:4px;")
        root = QVBoxLayout(self)
        root.addWidget(theme.drawing_toolbar(bar, bar2))
        root.addLayout(bar3)
        root.addWidget(self.splitter, 1)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        # 右下角工作计时（与主窗口共用同一进程时钟）
        self.work_timer_label = work_timer.WorkTimerLabel(self)
        bottom.addWidget(self.work_timer_label)
        root.addLayout(bottom)

        self.cb_cab.currentIndexChanged.connect(self._on_cabinet_changed)
        self.cb_face.currentIndexChanged.connect(self._on_face_changed)
        self.b_cab.clicked.connect(self._edit_cabinet)
        self.b_shell.clicked.connect(self._edit_shell)
        self.b_3d.clicked.connect(self.open_3d)
        self.cb_kind.currentIndexChanged.connect(self._sync_kind)
        self.b_add.clicked.connect(self.add_hole)
        self.b_draw_shape.clicked.connect(lambda: self.draw_custom_shape())
        self.b_new_shape.clicked.connect(self.new_custom_shape)
        self.b_rename_shape.clicked.connect(self.rename_custom_shape)
        self.b_del_shape.clicked.connect(self.delete_custom_shape)
        self.b_export_shape.clicked.connect(self.export_custom_shape)
        self.b_import.clicked.connect(lambda: self.import_dxf())
        self.b_import_gallery.clicked.connect(self.import_dxf_from_gallery)
        self.b_dxf.clicked.connect(self.export_dxf_file)
        self.b_pdf.clicked.connect(self.export_pdf_file)
        self.chk_dim.toggled.connect(self._on_hole_names_toggled)
        self.b_zoom_in.clicked.connect(lambda: self.canvas.zoom_by(1.2))
        self.b_zoom_out.clicked.connect(lambda: self.canvas.zoom_by(1 / 1.2))
        self.b_fit.clicked.connect(self._fit)
        self.b_dim.toggled.connect(self._toggle_dim)
        self.canvas.dim_snap = QSettings().value("ui/hole_dim_snap", "auto")
        self.cb_dim_snap.setCurrentIndex(max(0, self.cb_dim_snap.findData(self.canvas.dim_snap)))
        self.canvas.dim_snap = self.cb_dim_snap.currentData()
        self.cb_dim_kind.setCurrentIndex(max(0, self.cb_dim_kind.findData(
            QSettings().value("ui/hole_dim_kind", "linear"))))
        self.canvas.dim_kind = self.cb_dim_kind.currentData()
        self.cb_dim_snap.currentIndexChanged.connect(
            lambda *_: self.canvas.set_dim_snap(self.cb_dim_snap.currentData()))
        self.cb_dim_kind.currentIndexChanged.connect(
            lambda *_: self.canvas.set_dim_kind(self.cb_dim_kind.currentData()))
        self.b_array.clicked.connect(self._array_selected)
        self.b_rot.clicked.connect(self._rotate_selected)
        self.b_del.clicked.connect(self.delete_selected)
        self.b_text.clicked.connect(self.add_text)
        self.b_align_h.clicked.connect(lambda: self._align_holes("h"))
        self.b_align_v.clicked.connect(lambda: self._align_holes("v"))
        self.b_align_hd.clicked.connect(lambda: self._align_holes("hdist"))
        self.b_align_vd.clicked.connect(lambda: self._align_holes("vdist"))
        self.b_center_h.clicked.connect(lambda: self._center_holes("x"))
        self.b_center_v.clicked.connect(lambda: self._center_holes("y"))
        self.hole_list.itemDoubleClicked.connect(self._edit_from_list)
        self.hole_list.itemSelectionChanged.connect(self._on_list_selection)
        self.hole_list.customContextMenuRequested.connect(self._hole_list_menu)
        self.preview_box.b_reset.clicked.connect(self._place_preview)
        self.canvas.scene_ref.selectionChanged.connect(self._on_canvas_selection)
        self._undo_shortcut = QShortcut(QKeySequence.StandardKey.Undo, self)
        self._undo_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._undo_shortcut.activated.connect(self.undo_position_edit)
        self._redo_shortcut = QShortcut(QKeySequence.StandardKey.Redo, self)
        self._redo_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._redo_shortcut.activated.connect(self.redo_position_edit)
        self._reload_shapes()
        self._sync_kind()
        self.refresh_cabinets()

    # ----- 通用 -----
    def _save_splitter(self, *_):
        _settings().setValue("splitter_state", self.splitter.saveState())

    def show_status(self, text, warn=False):
        self.status.setProperty("warning", bool(warn))
        self.status.setText(i18n.tr(text))
        if warn:
            self.status.setStyleSheet(f"padding:4px;color:{theme.status_red()};")
        else:
            p = theme.palette(theme.current())
            self.status.setStyleSheet("padding:4px;color:%s;" % p["sub"])

    def _position_state(self):
        state = {}
        for item in self.canvas.items:
            hole_id = item.rec.get("id")
            if hole_id is None:
                continue
            state[hole_id] = (float(item.rec.get("x") or 0),
                              float(item.rec.get("y") or 0),
                              float(item.rec.get("rotation") or 0))
        return state

    def begin_position_edit(self):
        """记录一次位置编辑开始时的孔位，松开鼠标后再整体入撤销栈。"""
        if self._position_edit_before is None:
            self._position_edit_before = self._position_state()

    def cancel_position_edit(self):
        self._position_edit_before = None

    def commit_position_edit(self, label="移动孔位"):
        before = self._position_edit_before
        self._position_edit_before = None
        after = self._position_state()
        if before is None or before == after:
            return False
        record = {
            "label": label,
            "before": before,
            "after": after,
            "cabinet_id": self.current_cabinet_id,
            "face": self.current_face,
        }
        self._position_undo.append(record)
        self._position_undo = self._position_undo[-100:]
        self._position_redo.clear()
        return True

    def _activate_position_record(self, record):
        cabinet_id = record.get("cabinet_id")
        face = record.get("face") or "front"
        if cabinet_id is not None and cabinet_id != self.current_cabinet_id:
            self.current_cabinet_id = cabinet_id
            self.current_face = face
            self.refresh_faces()
            self.reload()
        elif face != self.current_face:
            self.current_face = face
            idx = self.cb_face.findData(face)
            if idx >= 0:
                self.cb_face.blockSignals(True)
                self.cb_face.setCurrentIndex(idx)
                self.cb_face.blockSignals(False)
            self.reload()

    def _apply_position_state(self, state):
        by_id = {item.rec.get("id"): item for item in self.canvas.items}
        changed = False
        for hole_id, (x, y, rotation) in state.items():
            item = by_id.get(hole_id)
            if item is None:
                continue
            if (abs(float(item.rec.get("x") or 0) - x) < 1e-9
                    and abs(float(item.rec.get("y") or 0) - y) < 1e-9
                    and abs(float(item.rec.get("rotation") or 0) - rotation) < 1e-9):
                continue
            item.rec["x"], item.rec["y"] = x, y
            item.rec["rotation"] = rotation
            item.refresh_from_record()
            self.store.update_hole(hole_id, x=x, y=y, rotation=rotation)
            self.canvas.update_annotation_position(item.rec)
            changed = True
        if changed:
            self.canvas.clear_drag_guides()
            self.revalidate(silent=True)
        return changed

    def undo_position_edit(self):
        if not self._position_undo:
            return False
        record = self._position_undo.pop()
        self._activate_position_record(record)
        if self._apply_position_state(record["before"]):
            self._position_redo.append(record)
            self.show_status("已撤销：%s" % record.get("label", "孔位移动"))
            return True
        return False

    def redo_position_edit(self):
        if not self._position_redo:
            return False
        record = self._position_redo.pop()
        self._activate_position_record(record)
        if self._apply_position_state(record["after"]):
            self._position_undo.append(record)
            self.show_status("已重做：%s" % record.get("label", "孔位移动"))
            return True
        return False

    def _reload_background(self):
        self.canvas._bg_cfg = canvas_background.load("hole")
        self.canvas.viewport().update()

    def apply_ui_theme(self):
        """主题切换：刷新画布外围、局部按钮边框与状态文字颜色。"""
        self.canvas.setBackgroundBrush(
            QColor(theme.canvas(theme.current())["workspace"]))
        for btn in self.findChildren(QToolButton):
            if btn.property("themedBorder"):
                theme.style_toolbar_button(btn)
            if btn.property("holeIcon"):
                btn.setIcon(_icon(btn.property("holeIcon")))
            if btn.property("holeAlignIcon"):
                btn.setIcon(drawing_icons.align_icon(
                    btn.property("holeAlignIcon"), stroke_width=theme.SECONDARY_TOOL_STROKE))
        self.b_import_gallery.setIcon(theme.gallery_icon(stroke_width=theme.SECONDARY_TOOL_STROKE))
        for index in range(self.cb_dim_snap.count()):
            key = self.cb_dim_snap.itemData(index)
            self.cb_dim_snap.setItemIcon(index, _icon(DIM_SNAP_ICONS.get(key, "dim")))
        if getattr(self, "work_timer_label", None) is not None:
            self.work_timer_label.refresh()
        self.canvas.viewport().update()
        refresh_status_red(self.part_list, self.hole_list)
        self.show_status(self.status.text(), warn=bool(self.status.property("warning")))

    def _toggle_dim(self, on):
        self.canvas.set_dim_mode(bool(on))
        if on:
            self.show_status(
                "标注模式：左键点选锚点（自动捕捉）；右侧可选线性 / 对齐；"
                "中键切换捕捉方式；ESC 退出。")
        else:
            self.show_status("已退出标注模式（已有标注保留）。")

    def exit_dim_mode(self):
        """ESC：退出标注模式但不清除已有标注。"""
        if self.b_dim.isChecked():
            self.b_dim.setChecked(False)
        else:
            self.canvas.set_dim_mode(False)

    # ----- 自定义孔形状 -----
    def _reload_shapes(self, select_name=None):
        """按当前孔型分别刷新自定义孔 / 导入孔模板下拉。"""
        current = self.cb_shape.currentData() or {}
        cur = select_name or current.get("name")
        cur_id = None if select_name else current.get("id")
        active_kind = self.cb_kind.currentData() or "rect"
        filter_kind = active_kind if active_kind in ("custom", "imported") else None
        # 分类切换后旧 id 属于另一类模板，按 id 匹配会失配；只在同类时保留 id
        if filter_kind and (current.get("kind") or "custom") != filter_kind:
            cur_id = None
        self.cb_shape.blockSignals(True)
        self.cb_shape.clear()
        for sh in self.store.custom_shapes():
            shape_kind = sh.get("kind") or "custom"
            if filter_kind and shape_kind != filter_kind:
                continue
            try:
                pts = json.loads(sh.get("points") or "[]")
            except (ValueError, TypeError):
                pts = []
            try:
                dims = json.loads(sh.get("dims") or "[]")
            except (ValueError, TypeError):
                dims = []
            self.cb_shape.addItem(
                "%s  %.1f×%.1f" % (sh["name"], sh.get("w") or 0,
                                   sh.get("h") or 0),
                {"id": sh.get("id"), "name": sh["name"],
                 "w": float(sh.get("w") or 0),
                 "h": float(sh.get("h") or 0), "points": pts,
                 "kind": shape_kind, "dims": dims})
        idx = -1
        if cur or cur_id is not None:
            for i in range(self.cb_shape.count()):
                data = self.cb_shape.itemData(i, Qt.ItemDataRole.UserRole) or {}
                if ((cur_id is not None and data.get("id") == cur_id)
                        or (cur and data.get("name") == cur
                            and (filter_kind is None
                                 or data.get("kind") == filter_kind))):
                    idx = i
                    break
        if idx >= 0:
            self.cb_shape.setCurrentIndex(idx)
        self.cb_shape.blockSignals(False)
        has = self.cb_shape.count() > 0
        self.b_del_shape.setEnabled(has)
        self.b_export_shape.setEnabled(has)

    def _current_shape(self):
        """下拉里当前选中的模板（含图形数据）。"""
        data = self.cb_shape.currentData() or {}
        if not data.get("name"):
            return None
        active_kind = self.cb_kind.currentData() or "rect"
        for sh in self.store.custom_shapes():
            shape_kind = sh.get("kind") or "custom"
            if active_kind in ("custom", "imported") and shape_kind != active_kind:
                continue
            if data.get("id") is not None and sh.get("id") != data.get("id"):
                continue
            if data.get("id") is None and sh["name"] != data["name"]:
                continue
            try:
                pts = json.loads(sh.get("points") or "[]")
            except (ValueError, TypeError):
                pts = []
            try:
                dims = json.loads(sh.get("dims") or "[]")
            except (ValueError, TypeError):
                dims = []
            return {"id": sh.get("id"), "name": sh["name"],
                    "w": float(sh.get("w") or 0), "h": float(sh.get("h") or 0),
                    "points": pts, "kind": sh.get("kind") or "custom",
                    "dims": dims}
        return None

    def _selected_custom_item(self):
        """画布上当前选中的自定义孔 / 导入孔。"""
        try:
            items = self.canvas.scene_ref.selectedItems()
        except Exception:
            return None
        for item in items:
            rec = getattr(item, "rec", None)
            if rec and (rec.get("kind") or "") in ("custom", "imported"):
                return item
        return None

    def draw_custom_shape(self, *, item=None):
        """编辑画布上的孔或下拉中的模板。"""
        if item is None:
            selected = self._selected_custom_item()
            if selected is not None and selected.rec["kind"] == self.cb_kind.currentData():
                item = selected
        if item is not None:
            rec = item.rec
            imported = rec["kind"] == "imported"
            dims = rec.get("dims") or []
            if isinstance(dims, str):
                try:
                    dims = json.loads(dims)
                except (ValueError, TypeError):
                    dims = []
            dlg = CustomHoleDialog(self.store, self,
                                   name=rec.get("label") or "", points=_hole_points(rec),
                                   dims=dims, kind=rec["kind"], save_template=not imported)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return None
            fields = {"dims": dlg.result_dims}
            if not imported:
                fields.update(label=dlg.result_name, w=dlg.result_w,
                              h=dlg.result_h, points=dlg.result_points)
            self.store.update_hole(rec["id"], **fields)
            rec.update(fields)
            item.refresh_from_record()
            self.canvas.viewport().update()
            if imported:
                self.show_status("已保存当前 DXF 孔的标注。")
                return dlg
            self.revalidate()
            self._reload_shapes(select_name=dlg.result_name)
            self.show_status("已更新选中的自定义孔「%s」（%.1f×%.1f mm）。"
                             % (dlg.result_name, dlg.result_w, dlg.result_h))
            return dlg
        # 没有选中孔位：直接编辑下拉选中的模板（不要求已放置到图上）
        shape = self._current_shape()
        if shape is None:
            self.show_status("请在下拉列表中选择要编辑的孔模板。",
                             warn=True)
            return None
        dlg = CustomHoleDialog(self.store, self, name=shape["name"],
                               points=shape["points"],
                               dims=shape.get("dims") or [],
                               kind=shape["kind"], shape_id=shape["id"])
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        self._reload_shapes(select_name=dlg.result_name)
        self.show_status("已更新孔模板「%s」。"
                         % dlg.result_name)
        return dlg

    def new_custom_shape(self):
        """新建一个自定义孔轮廓（存到当前项目）。"""
        dlg = CustomHoleDialog(self.store, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        self._reload_shapes(select_name=dlg.result_name)
        self.show_status("已新建自定义孔模板「%s」，可在形状下拉中选择后生成。"
                         % dlg.result_name)
        return dlg

    def rename_custom_shape(self):
        """重命名当前下拉选中的自定义孔 / 导入孔模板（仅改名称，不改轮廓）。"""
        shape = self._current_shape()
        if shape is None:
            self.show_status("请先在模板下拉中选择要改名的孔模板。")
            return
        name, ok = QInputDialog.getText(
            self, i18n.tr("重命名"), i18n.tr("新的名称："), text=shape["name"])
        name = str(name or "").strip()
        if not ok or not name or name == shape["name"]:
            return
        if name in [s["name"] for s in self.store.custom_shapes()]:
            self.show_status("已存在同名模板「%s」，请换一个名称。" % name,
                             warn=True)
            return
        self.store.save_custom_shape(
            name, shape["w"], shape["h"], shape["points"],
            kind=shape.get("kind") or "custom",
            dims=shape.get("dims") or [], shape_id=shape.get("id"))
        self._reload_shapes(select_name=name)
        self.show_status("已重命名为「%s」。" % name)

    def delete_custom_shape(self):
        """删除孔模板：画布上选中了自定义/导入孔位时只删孔位，模板保留。"""
        item = self._selected_custom_item()
        if item is not None:
            label = item.rec.get("label") or ""
            ret = QMessageBox.question(
                self, "删除孔位",
                "只删除画布上选中的这个孔位%s？\n"
                "（孔模板会保留，之后仍可继续放置）"
                % ("「%s」" % label if label else ""),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if ret != QMessageBox.StandardButton.Yes:
                return
            self.delete_hole_item(item)
            self.refresh_hole_list()
            self.show_status("已删除画布上的孔位，孔模板保留。")
            return
        shape = self._current_shape()
        if shape is None:
            self.show_status("请先在模板下拉中选择要删除的孔模板。")
            return
        ret = QMessageBox.question(
            self, "删除孔模板",
            "确定删除孔模板「%s」？\n"
            "（已放置到板面上的孔不受影响，仅删除模板）" % shape["name"],
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if ret != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_custom_shape(shape["id"])
        self._reload_shapes()
        self.show_status("已删除孔模板「%s」。" % shape["name"])

    def export_custom_shape(self):
        """把当前自定义孔模板导出为 DXF。"""
        shape = self._current_shape()
        if shape is None:
            self.show_status("请先在形状下拉中选择要导出的自定义孔。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("导出自定义孔 DXF"),
            project_filename(self.db, shape["name"] + ".dxf"), "DXF (*.dxf)")
        if not path:
            return
        try:
            check_export_target(path)
            with ExportProgress(self, "导出自定义孔") as progress:
                progress.stage(30, "正在写入自定义孔 DXF…")
                progress.write(lambda: write_custom_shape_dxf(
                    path, shape["name"], shape["w"], shape["h"], shape["points"]))
        except OSError as exc:
            QMessageBox.warning(self, "导出自定义孔", export_error_message(exc, path))
            return
        self.show_status("已导出自定义孔「%s」到 %s" % (shape["name"], path))

    def set_cabinet(self, cabinet_id):
        """外部（主窗口）指定当前柜子。"""
        if cabinet_id is None:
            return
        changed = self.current_cabinet_id != cabinet_id
        self.current_cabinet_id = cabinet_id
        if changed:
            self.refresh_cabinets()
        else:
            self.reload()

    def _face_conf(self):
        if self.current_cabinet_id is None:
            return {}
        return self.store.face_config(self.current_cabinet_id, self.current_face)

    def _cab(self):
        return (self.db.get_cabinet(self.current_cabinet_id)
                if self.current_cabinet_id is not None else None)

    def _sync_kind(self, *_):
        kind = self.cb_kind.currentData() or "rect"
        custom = kind in ("custom", "imported")
        self.lbl_shape.setText("模板:" if kind == "imported" else "形状:")
        self.lbl_shape.setVisible(custom)
        self.cb_shape.setVisible(custom)
        self.b_draw_shape.setVisible(custom)
        self.b_draw_shape.setToolTip("查看与标注 DXF 孔…" if kind == "imported"
                                    else "编辑自定义孔…")
        self.b_new_shape.setVisible(kind == "custom")
        self.b_export_shape.setVisible(kind == "custom")
        self.b_rename_shape.setVisible(custom)
        self.b_del_shape.setVisible(custom)
        if custom:
            self._reload_shapes()
        if kind == "rect":
            self.lbl_a.setText("宽:"); self.lbl_a.show()
            self.sp_a.show()
            self.lbl_b.setText("高:"); self.lbl_b.show(); self.sp_b.show()
            self.lbl_r.show(); self.sp_r.show()
            self.sp_a.setValue(40); self.sp_b.setValue(30); self.sp_r.setValue(0)
        elif kind == "circle":
            self.lbl_a.setText("直径:"); self.lbl_a.show()
            self.sp_a.show()
            self.lbl_b.hide(); self.sp_b.hide()
            self.lbl_r.hide(); self.sp_r.hide()
            self.sp_a.setValue(6)
        elif kind == "slot":
            self.lbl_a.setText("长:"); self.lbl_a.show()
            self.sp_a.show()
            self.lbl_b.setText("宽:"); self.lbl_b.show(); self.sp_b.show()
            self.lbl_r.hide(); self.sp_r.hide()
            self.sp_a.setValue(30); self.sp_b.setValue(12)
        else:
            self.lbl_a.hide(); self.sp_a.hide()
            self.lbl_b.hide(); self.sp_b.hide()
            self.lbl_r.hide(); self.sp_r.hide()

    def refresh_cabinets(self):
        cabs = self.db.list_cabinets()
        none_id = self.db.get_none_cabinet_id()
        if none_id is not None:
            cabs = [c for c in cabs if int(c["id"]) != int(none_id)]
        cur = self.current_cabinet_id
        self.cb_cab.blockSignals(True)
        self.cb_cab.clear()
        for cab in cabs:
            label = cab["name"]
            w, h, d = (float(cab.get("w") or 0), float(cab.get("h") or 0),
                       float(cab.get("d") or 0))
            if w > 0 and h > 0 and d > 0:
                label += "  %.0f×%.0f×%.0f" % (w, h, d)
            self.cb_cab.addItem(label, cab["id"])
        self.cb_cab.blockSignals(False)
        if cabs:
            idx = self.cb_cab.findData(cur) if cur is not None else 0
            self.cb_cab.setCurrentIndex(max(0, idx))
            self.current_cabinet_id = self.cb_cab.currentData()
        else:
            self.current_cabinet_id = None
        self.refresh_faces()
        self.reload()

    def refresh_faces(self):
        """面下拉：正面（双开门为主左/主右）+ 其余主面 + 已启用的边框面。"""
        shell = (self.store.shell_config(self.current_cabinet_id)
                 if self.current_cabinet_id is not None else {})
        items = [(key, ALL_FACE_NAMES.get(key, key))
                 for key in front_faces(shell)]
        items += [(key, label) for key, label in FACES if key != "front"]
        for key in shell_frame_faces(shell):
            items.append((key, FRAME_FACE_NAMES.get(key, key)))
        cur = self.current_face
        self.cb_face.blockSignals(True)
        self.cb_face.clear()
        for key, label in items:
            self.cb_face.addItem(label, key)
        idx = self.cb_face.findData(cur)
        if idx < 0:
            idx = 0
            cur = self.cb_face.itemData(0) or "front"
        self.cb_face.setCurrentIndex(idx)
        self.cb_face.blockSignals(False)
        self.current_face = cur
        self.lbl_view.setText(face_view_note(cur))

    def _on_cabinet_changed(self, *_):
        self.current_cabinet_id = self.cb_cab.currentData()
        self.refresh_faces()
        self.reload()

    def _on_face_changed(self, *_):
        self.current_face = self.cb_face.currentData() or "front"
        self.lbl_view.setText(face_view_note(self.current_face))
        self._highlight_preview_face(self.preview, orient=True)
        if self._win3d is not None and self._win3d.cabinet_id == self.current_cabinet_id:
            self._highlight_preview_face(self._win3d.view, orient=True)
        self.reload()

    def _clear_cabinet_3d(self):
        cab = self._cab()
        if not cab or not any(cab.get(k) for k in ("w", "h", "d")):
            return
        if QMessageBox.question(self, "清除三维",
                "清除「%s」的柜体宽、高、深？孔位和布局数据会保留，重新填写尺寸后可查看。"
                % cab["name"], QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.store.set_cabinet_size(self.current_cabinet_id, 0, 0, 0)
        self.refresh_cabinets()

    def _edit_cabinet(self):
        """只能对已有柜体填写 / 修正尺寸，不再新建柜体。"""
        if self.current_cabinet_id is None:
            QMessageBox.information(
                self, "柜体尺寸",
                "当前工程里还没有柜体。\n请先在「柜内布局」中创建柜体，"
                "再回到开孔图设置尺寸并打孔。")
            return
        dlg = CabinetSizeDialog(self.db, self.current_cabinet_id, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh_cabinets()

    def _on_hole_names_toggled(self, shown):
        QSettings().setValue("ui/hole_names_visible", shown)
        self.refresh_annotations()

    def sync_dim_snap_combo(self, key):
        """捕捉类型变化时同步右侧下拉，避免两处状态不一致。"""
        combo = getattr(self, "cb_dim_snap", None)
        if combo is None:
            return
        idx = combo.findData(key)
        if idx >= 0 and idx != combo.currentIndex():
            combo.blockSignals(True)
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def sync_dim_kind_combo(self, key):
        combo = getattr(self, "cb_dim_kind", None)
        if combo is None:
            return
        idx = combo.findData(key)
        if idx >= 0 and idx != combo.currentIndex():
            combo.blockSignals(True)
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def _fit(self):
        self.canvas.fit_board()

    def _edit_shell(self):
        if self.current_cabinet_id is None:
            QMessageBox.information(self, "柜壳设置", "请先选择柜体。")
            return
        dlg = ShellDialog(self.store, self.current_cabinet_id, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh_faces()
            self.reload()
            # 已打开的三维窗口同步重建：切换开门方式后不留上一形态的几何
            if self._win3d is not None:
                self._win3d.set_cabinet(self.current_cabinet_id)

    def open_3d(self):
        """打开（或复用）示意级三维预览窗口。"""
        if self.current_cabinet_id is None:
            QMessageBox.information(self, "三维预览", "请先新建或选择柜体。")
            return None
        if self._win3d is None:
            self._win3d = Cabinet3DWindow(self.db, self.current_cabinet_id, self,
                                          annotations=False,
                                          include_parts=False)
            self._win3d.destroyed.connect(self._on_3d_closed)
        else:
            self._win3d.set_cabinet(self.current_cabinet_id)
        self._highlight_preview_face(self._win3d.view, orient=True)
        self._win3d.show()
        self._win3d.raise_()
        self._win3d.activateWindow()
        return self._win3d

    def _on_3d_closed(self, *_):
        self._win3d = None

    # ----- 柜内零件（与柜内布局同一份数据） -----
    def _part_records(self):
        """当前柜子的柜内零部件原始记录 + {part_id: 布局项}。

        数据源与布局图一致，包含柜本体的各个插头。
        放置状态按整个柜子统计：该 part_id 只要在任一面有布局项即为已放置。
        """
        cid = self.current_cabinet_id
        if cid is None:
            return [], {}
        parts = self.db.list_cabinet_drawing_parts(cid)
        placed = {}
        for rec in self.store.layout_items_all(cid):
            if str(rec.get("kind") or "device") == "note":
                continue
            pid = int(rec.get("part_id") or 0)
            if pid and pid not in placed:
                placed[pid] = rec
        return parts, placed

    def _part_entries(self):
        """柜内元件清单（平铺）：[(part_id, 显示名, 版面名, 已放置, 布局项 id)]。"""
        from .cabinet_layout import layout_face_label
        parts, placed = self._part_records()
        rows = []
        for part in parts:
            pid = int(part.get("id") or 0)
            rec = placed.get(pid)
            rows.append((pid, project_part_display(part),
                         layout_face_label(rec.get("face")) if rec else "",
                         rec is not None,
                         int(rec.get("id") or 0) if rec else 0))
        return rows

    def _aux_entries(self):
        """已放置的辅件（导轨 / 线槽 / 固定端子）：[(布局项 id, 名称, 版面名)]。"""
        from .cabinet_layout import AUX_KINDS, layout_face_label
        rows = []
        cid = self.current_cabinet_id
        if cid is None:
            return rows
        for rec in self.store.layout_items_all(cid):
            if (rec.get("kind") or "") in AUX_KINDS:
                rows.append((int(rec.get("id") or 0),
                             str(rec.get("label") or
                                 rec.get("kind") or "辅件"),
                             layout_face_label(rec.get("face") or "back")))
        return rows

    def _linked_holes(self):
        """整柜 {part_id: {hole_id, label, face, face_text}}。

        一个零部件只能关联一个孔：先调用 dedupe_hole_parts 收敛旧数据，
        再按整柜（所有面）建立映射，避免当前面看不到另一面上的关联。
        """
        cid = self.current_cabinet_id
        if cid is None:
            return {}
        self.store.dedupe_hole_parts(cid)
        from .cabinet_layout import layout_face_label
        links = {}
        for hole in self.store.all_holes(cid):
            pid = int(hole.get("part_id") or 0)
            if not pid or pid in links:
                continue
            label = str(hole.get("label") or "").strip()
            face = hole.get("face") or "back"
            links[pid] = {
                "hole_id": int(hole.get("id") or 0),
                "label": label or ("孔#%d" % int(hole.get("id") or 0)),
                "face": face,
                "face_text": layout_face_label(face),
            }
        return links

    @staticmethod
    def _part_signature(entries, aux=(), links=()):
        """清单签名：名称 / 放置状态 / 版面 / 布局项 / 孔关联任一变化即重建。"""
        return (tuple((pid, name, face, placed, item_id)
                      for pid, name, face, placed, item_id in entries),
                tuple(aux),
                tuple(sorted((int(pid), int(info.get("hole_id") or 0))
                             for pid, info in dict(links).items())))

    def refresh_part_list(self):
        """重建「柜内零件」树：与布局图同一套分类，可折叠。

        状态色（唯一判据 = 已关联，或已放入版面导致不可再关联）：
        - 未关联且未放置 = 红；
        - 已关联到孔，或已放入柜内布局图 = 绿；
        - 拖动进行中 = 橙（见 _PartList.startDrag）。
        辅件组「导轨、线槽、固定端子」与布局图辅件框同名；辅件没有项目
        零件 id，因此不可关联孔位（只作分类展示）。
        """
        from .cabinet_layout import (AUX_GROUP_TITLE, layout_face_label,
                                     part_category_groups)
        entries = self._part_entries()
        parts, placed = self._part_records()
        aux = self._aux_entries()
        links = self._linked_holes()
        # 记住分类折叠状态（组名 → 是否展开）
        for i in range(self.part_list.topLevelItemCount()):
            group = self.part_list.topLevelItem(i)
            meta = group.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(meta, dict) and meta.get("kind") == "group":
                self._part_group_open[meta.get("key")] = group.isExpanded()
        # 关联零件后只改变颜色 / 提示，不应把用户正在浏览的清单滚回顶部。
        current_part = _PartList.payload(self.part_list.currentItem())
        current_part_id = int(current_part.get("part_id") or 0)
        scroll_x = self.part_list.horizontalScrollBar().value()
        scroll_y = self.part_list.verticalScrollBar().value()
        self.part_names = cabinet_part_names(self.db, self.current_cabinet_id)
        self._part_state = {
            pid: (pid in placed,
                  int((placed.get(pid) or {}).get("id") or 0))
            for pid in self.part_names}
        self.canvas.part_names = self.part_names
        self.part_list.blockSignals(True)
        self.part_list.clear()
        for key, label, rows in part_category_groups(parts):
            group = QTreeWidgetItem(
                self.part_list, ["%s（%d）" % (label, len(rows))])
            group.setFlags(Qt.ItemFlag.ItemIsEnabled)
            group.setFirstColumnSpanned(True)
            group.setData(0, Qt.ItemDataRole.UserRole,
                          {"kind": "group", "key": key})
            for part in rows:
                pid = int(part.get("id") or 0)
                rec = placed.get(pid)
                link = links.get(pid)
                name = project_part_display(part)
                face = layout_face_label(rec.get("face")) if rec else ""
                text = ("%s（%s）" % (name, face)) if face else name
                it = QTreeWidgetItem(group, [text])
                it.setData(0, Qt.ItemDataRole.UserRole, {
                    "kind": "part", "part_id": pid, "name": name,
                    "placed": rec is not None,
                    "associated": link is not None,
                    "hole_id": int(link.get("hole_id") or 0) if link else 0,
                    "hole_text": ("%s（%s）" % (link.get("label"),
                                               link.get("face_text")))
                                 if link else "",
                    "item_id": int(rec.get("id") or 0) if rec else 0,
                    "face": face})
                green = (rec is not None) or (link is not None)
                it.setForeground(0, QBrush(QColor(
                    PART_PLACED_COLOR if green else theme.status_red())))
                if link:
                    tip = "已关联孔「%s（%s）」：一个零件只能关联一次；" \
                          "右键「解除关联」后可改关联" % (
                              link.get("label"), link.get("face_text"))
                    if rec is not None:
                        tip += "；且已放入柜内布局图"
                elif rec is not None:
                    tip = "已放入柜内布局图（绿色）：不能关联孔位"
                else:
                    tip = ("未关联（红色）：拖到孔位，或右键「关联孔位…」")
                it.setToolTip(0, tip)
            group.setExpanded(self._part_group_open.get(key, True))
        # 辅件组：布局图辅件框同名，始终保留，便于两边分类结构一致
        aux_group = QTreeWidgetItem(
            self.part_list, ["%s（%d）" % (AUX_GROUP_TITLE, len(aux))])
        aux_group.setFlags(Qt.ItemFlag.ItemIsEnabled)
        aux_group.setFirstColumnSpanned(True)
        aux_group.setData(0, Qt.ItemDataRole.UserRole,
                          {"kind": "group", "key": "aux"})
        for item_id, label, face in aux:
            it = QTreeWidgetItem(aux_group, ["%s（%s）" % (label, face)])
            it.setData(0, Qt.ItemDataRole.UserRole, {
                "kind": "aux", "part_id": 0, "name": label,
                "placed": True, "associated": False, "item_id": item_id,
                "face": face})
            it.setForeground(0, QBrush(QColor(PART_PLACED_COLOR)))
            it.setToolTip(0, "辅件没有项目零部件 id，不能关联孔位（仅作分类展示）")
        aux_group.setExpanded(self._part_group_open.get("aux", True))
        current_row = None
        if current_part_id:
            for index in range(self.part_list.topLevelItemCount()):
                group = self.part_list.topLevelItem(index)
                for child_index in range(group.childCount()):
                    row = group.child(child_index)
                    payload = _PartList.payload(row)
                    if int(payload.get("part_id") or 0) == current_part_id:
                        current_row = row
                        break
                if current_row is not None:
                    break
        if current_row is not None:
            self.part_list.setCurrentItem(
                current_row, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
        self.part_list.horizontalScrollBar().setValue(
            min(scroll_x, self.part_list.horizontalScrollBar().maximum()))
        self.part_list.verticalScrollBar().setValue(
            min(scroll_y, self.part_list.verticalScrollBar().maximum()))
        self.part_list.blockSignals(False)
        # 关联文字按项目零件实时生成；旧布局项关联也在这里兼容解析
        attach_part_text(self.store, self.current_cabinet_id,
                         [it.rec for it in self.canvas.items])
        self._part_sig = self._part_signature(entries, aux, links)
        return self.part_names

    def _sync_parts_if_changed(self):
        """布局图增删改后同步：签名变化才重建，避免定时刷新导致闪烁。"""
        if self.current_cabinet_id is None:
            return
        entries = self._part_entries()
        links = self._linked_holes()
        if self._part_signature(entries, self._aux_entries(), links) \
                == self._part_sig:
            return
        # 删除布局项时 delete_layout_item 已清库里的关联；先把库里的
        # part_id / part_item_id 回写画布记录，再重建清单（会重算显示文字）。
        self._sync_linked_parts()
        self.refresh_part_list()
        self.refresh_annotations()
        self.refresh_hole_list()

    def _sync_linked_parts(self):
        """库里的孔关联状态 → 画布记录（布局图增删后调用）。"""
        if self.current_cabinet_id is None:
            return
        rows = {int(r.get("id") or 0): r for r in self.store.holes(
            self.current_cabinet_id, self.current_face)}
        for it in self.canvas.items:
            row = rows.get(int(it.rec.get("id") or 0))
            if row is None:
                continue
            it.rec["part_id"] = int(row.get("part_id") or 0)
            it.rec["part_item_id"] = int(row.get("part_item_id") or 0)

    def showEvent(self, event):
        super().showEvent(event)
        # 从柜内布局切回来时重新读取零部件，保证「柜内零件」与布局图一致
        self._sync_parts_if_changed()
        self._refresh_preview()
        if not self._part_timer.isActive():
            self._part_timer.start()

    def hideEvent(self, event):
        self._part_timer.stop()
        self._preview_timer.stop()
        super().hideEvent(event)

    def link_part_to_hole(self, hole_id, part_id, name=""):
        """把未关联零件关联到孔位（一孔一零件：孔上已有其它零件则直接替换）。

        规则：
        - 只允许红色（未关联且未放入柜内布局图）零件，绿色零件拦截；
        - 一个零部件只能关联一个孔（整柜、跨面判定）：已关联到其它孔时
          拦截并说明落点，必须先「解除关联」才能改关联；
        - 关联写入 cabinet_holes.part_id = project_parts.id。
        """
        item = self.canvas.item_by_id(hole_id)
        new_id = int(part_id or 0)
        if item is None or not new_id:
            return False
        rec = item.rec
        if (rec.get("kind") or "rect") in HOLE_TEXT_KINDS:
            self.show_status("该图元没有孔标注，不能关联零件。", warn=True)
            return False
        part_text = self.part_names.get(new_id) or str(name or "")
        if new_id not in self.part_names:
            self.show_status("该零件不在当前柜子的柜内零件清单里。", warn=True)
            return False
        placed, _item_id = self._part_state.get(new_id, (False, 0))
        if placed:
            self.show_status(
                "「%s」已放入柜内布局图（绿色），不能关联孔位；"
                "只能关联未放置（红色）零件。" % part_text, warn=True)
            return False
        old_id, old_text = self._linked_part(rec)
        if old_id == new_id:
            self.show_status(
                "孔「%s」已关联「%s」，无需重复放置。" % (
                    rec.get("label") or "", part_text), warn=True)
            return False
        # 一个零部件只能关联一次：整柜（含其它面）已有关联 → 拦截，不覆盖
        link = self._linked_holes().get(new_id)
        if link and int(link.get("hole_id") or 0) != int(hole_id):
            self.show_status(
                "「%s」已关联到孔「%s（%s）」，一个零件只能关联一次；"
                "请先右键「解除关联」再重新关联。" % (
                    part_text, link.get("label"), link.get("face_text")),
                warn=True)
            return False
        # 直接替换：目标孔原有零件被新零件覆盖（旧零件自动恢复红色）
        self.store.update_hole(hole_id, part_id=new_id, part_item_id=0)
        rec["part_id"] = new_id
        rec["part_item_id"] = 0
        rec["part_text"] = part_text
        self.refresh_annotations()
        self.refresh_hole_list()
        # 关联成功后立刻变绿（同时清掉可能残留的重复关联）
        self.refresh_part_list()
        if old_id:
            self.show_status(
                "孔「%s」的零件已由「%s」替换为「%s」。"
                % (rec.get("label") or "", old_text, part_text))
        else:
            self.show_status("孔「%s」已关联零件「%s」。"
                             % (rec.get("label") or "", part_text))
        return True

    def _linked_part(self, rec):
        """孔已关联零件的 (id, 显示文字)；无关联返回 (0, "")。"""
        pid = int(rec.get("part_id") or 0)
        if pid:
            return pid, self.part_names.get(pid, "")
        legacy = int(rec.get("part_item_id") or 0)
        if legacy:
            return legacy, str(rec.get("part_text") or "")
        return 0, ""

    def link_part_from_menu(self, data):
        """零件右键「关联孔位…」：弹出当前面的孔位列表供选择。"""
        part_id = int(data.get("part_id") or 0)
        name = str(data.get("name") or "")
        if not part_id or data.get("placed"):
            self.show_status("只能关联未放置（红色）零件。", warn=True)
            return False
        link = self._linked_holes().get(part_id)
        if link:
            self.show_status(
                "「%s」已关联到孔「%s（%s）」，一个零件只能关联一次；"
                "请先右键「解除关联」再重新关联。" % (
                    name, link.get("label"), link.get("face_text")),
                warn=True)
            return False
        holes = [it.rec for it in self.canvas.items
                 if (it.rec.get("kind") or "rect") not in HOLE_TEXT_KINDS]
        if not holes:
            self.show_status("当前面没有可关联的孔位。", warn=True)
            return False
        labels, ids = [], []
        for idx, hole in annotated_holes(holes):
            hname, dim_text = hole_annotation_text(hole, idx)
            labels.append("%s（%s）" % (hname, dim_text))
            ids.append(hole.get("id"))
        text, ok = QInputDialog.getItem(
            self, i18n.tr("关联孔位"), i18n.tr("选择要关联的孔位："), labels, 0, False)
        if not ok:
            return False
        return self.link_part_to_hole(ids[labels.index(text)], part_id, name)

    def unlink_part_by_id(self, part_id):
        """按项目零件 id 解除关联（零件右键「解除关联」）。

        关联可能在其它面上：用整柜映射定位孔，再同步画布 / 标注 / 清单。
        """
        pid = int(part_id or 0)
        if not pid:
            return False
        link = self._linked_holes().get(pid)
        if not link:
            self.show_status("该零件当前没有关联的孔位。", warn=True)
            return False
        hole_id = int(link.get("hole_id") or 0)
        self.store.update_hole(hole_id, part_id=0, part_item_id=0)
        item = self.canvas.item_by_id(hole_id)
        if item is not None:
            item.rec["part_id"] = 0
            item.rec["part_item_id"] = 0
            item.rec["part_text"] = ""
        self.refresh_annotations()
        self.refresh_hole_list()
        # 解除后零件立刻恢复红色，可再次关联
        self.refresh_part_list()
        self.show_status("已解除零件与孔「%s（%s）」的关联。"
                         % (link.get("label"), link.get("face_text")))
        return True

    def unlink_part(self, item):
        """解除孔位与零件的关联，标注恢复绿色。"""
        pid, _text = self._linked_part(item.rec)
        if not pid:
            return False
        self.store.update_hole(item.rec["id"], part_id=0, part_item_id=0)
        item.rec["part_id"] = 0
        item.rec["part_item_id"] = 0
        item.rec["part_text"] = ""
        self.refresh_annotations()
        self.refresh_hole_list()
        # 解除后零件恢复红色（可再次关联）
        self.refresh_part_list()
        self.show_status("已解除孔「%s」的零件关联。"
                         % (item.rec.get("label") or ""))
        return True

    def reload(self):
        self._position_edit_before = None
        self.canvas.clear_drag_guides()
        self.hole_list.clear()
        self.refresh_part_list()
        cab = self._cab()
        if cab is None:
            self.canvas.set_board(0, 0)
            self.show_status(
                "没有可用的柜体：请先在「柜内布局」创建柜体，"
                "再回到开孔图选择该柜体并填写尺寸。", warn=True)
            self._refresh_preview()
            return
        w, h, d = (float(cab.get("w") or 0), float(cab.get("h") or 0),
                   float(cab.get("d") or 0))
        if w <= 0 or h <= 0 or d <= 0:
            self.canvas.set_board(0, 0)
            self.show_status("请先填写柜体宽 W、高 H、深 D（mm）。", warn=True)
            self._refresh_preview()
            return
        conf = self._face_conf()
        shell = (self.store.shell_config(self.current_cabinet_id)
                 if self.current_cabinet_id is not None else {})
        bw, bh = face_hole_size(cab, self.current_face, conf, shell)
        if bw <= 0 or bh <= 0:
            self.canvas.set_board(0, 0)
            self.show_status(
                "该面尺寸为 0：请先在「柜壳设置」中启用边框并填写宽度。", warn=True)
            self._refresh_preview()
            return
        self.canvas.frame_face = self.current_face in FRAME_FACE_NAMES
        self.canvas.frame_r = (float(shell.get("frame_r") or 0)
                               if self.canvas.frame_face else 0.0)
        # 柜门边框：板面仍按整扇门绘制，边框区域内斜线填充、不放孔
        door_faces = set(DOOR_FACE_NAMES) | {"front"}
        self.canvas.door_frame_w = (door_frame_width(shell)
                                    if self.current_face in door_faces else 0.0)
        self.canvas.set_board(bw, bh)
        recs = self.store.holes(self.current_cabinet_id, self.current_face)
        # part_id 新关联 + part_item_id 旧关联统一解析成显示文字
        attach_part_text(self.store, self.current_cabinet_id, recs)
        for rec in recs:
            self.canvas.add_item(rec)
        self.revalidate(silent=True)

    def _refresh_preview(self):
        """先更新二维操作，再合并这一批变更的三维刷新。"""
        if self.isVisible():
            self._preview_timer.start()

    def _rebuild_preview(self):
        if self.current_cabinet_id is None:
            self.preview.set_scene(Scene())
            self.preview.set_highlight(None)
            return
        scene = build_scene(self.db, self.store, self.current_cabinet_id,
                            show_dims=False, show_hole_text=False,
                            show_labels=False, include_parts=False,
                            hole_preview_tolerance=0.15)
        self.preview.set_scene(scene)
        self._highlight_preview_face(self.preview)

    def _highlight_preview_face(self, view, *, orient=False):
        face = self.current_face
        highlight = face if face.startswith(("front", "frame_")) else "shell:" + face
        view.set_highlight(highlight)
        if orient:
            axis = "front" if face.startswith("front") else "back" if face in FRAME_FACE_NAMES else face
            view.set_axial_view(axis)

    def _place_preview(self):
        """把三维预览框固定在绘图视口右上角（缩放/平移都不漂移）。"""
        box = getattr(self, "preview_box", None)
        if box is not None:
            box.restore()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_preview()

    # ----- 孔位列表 -----
    def _list_rows(self):
        """遍历列表里的孔行（跳过分组标题行）。"""
        for i in range(self.hole_list.topLevelItemCount()):
            group = self.hole_list.topLevelItem(i)
            for j in range(group.childCount()):
                yield group.child(j)

    def refresh_hole_list(self):
        sel_ids = {it.rec.get("id") for it in self.canvas.items if it.isSelected()}
        current = self.hole_list.currentItem()
        current_id = current.data(0, Qt.ItemDataRole.UserRole) if current is not None else None
        # 记住当前折叠状态，重建后恢复
        for i in range(self.hole_list.topLevelItemCount()):
            group = self.hole_list.topLevelItem(i)
            meta = group.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(meta, tuple) and meta[0] == "group":
                self._group_open[meta[1]] = group.isExpanded()
        order = [k for k, _ in HOLE_KIND_LABELS] + ["text", "other"]
        groups = {}
        ordered = sorted(self.canvas.items, key=lambda it: (
            it.rec.get("list_order") or it.rec["id"]))
        for idx, it in enumerate(ordered, 1):
            rec = it.rec
            kind_key = rec.get("kind") or "rect"
            if kind_key == "text":
                # 文字标注：列表里只显示首行，避免多行撑乱列表
                first = (rec.get("label") or "").split("\n")[0][:14] or "文字"
                name = first + ("…" if "\n" in (rec.get("label") or "")
                                or len(first) >= 14 else "")
                kind = "文字"
            else:
                name = rec.get("label") or ("孔%d" % idx)
                kind = dict(HOLE_KIND_LABELS).get(kind_key, "孔")
            key = kind_key if kind_key in order else "other"
            groups.setdefault(key, []).append((idx, name, kind, it))
        self.hole_list.blockSignals(True)
        self.hole_list.clear()
        for key in order:
            rows = groups.get(key)
            if not rows:
                continue
            label = dict(HOLE_KIND_LABELS).get(key, "其他")
            if key == "text":
                label = "文字"
            elif key == "other":
                label = "其他"
            group = QTreeWidgetItem(self.hole_list,
                                    ["%s（%d）" % (label, len(rows))])
            group.setData(0, Qt.ItemDataRole.UserRole, ("group", key))
            group.setFirstColumnSpanned(True)
            for idx, name, kind, it in rows:
                row = QTreeWidgetItem(group, ["%2d   %s（%s）" % (idx, name, kind)])
                row.setData(0, Qt.ItemDataRole.UserRole, it.rec.get("id"))
                if (it.rec.get("kind") or "rect") not in HOLE_TEXT_KINDS:
                    linked_id, _ = self._linked_part(it.rec)
                    row.setForeground(0, QBrush(QColor(
                        PART_PLACED_COLOR if linked_id else theme.status_red())))
                elif it.invalid:
                    row.setForeground(0, QBrush(QColor(theme.status_red())))
                if it.rec.get("id") in sel_ids:
                    row.setSelected(True)
                if it.rec.get("id") == current_id:
                    self.hole_list.setCurrentItem(row, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
            group.setExpanded(self._group_open.get(key, True))
        self.hole_list.blockSignals(False)

    def _selected_hole_ids(self):
        """安全读取画布上选中孔的 id（忽略已随场景销毁的图元）。"""
        ids = set()
        for it in list(self.canvas.items):
            try:
                if it.isSelected():
                    ids.add(it.rec.get("id"))
            except RuntimeError:
                continue
        return ids

    def _on_canvas_selection(self):
        """画布上选中的孔 → 列表同步高亮。"""
        sel = self._selected_hole_ids()
        self.hole_list.blockSignals(True)
        for row in self._list_rows():
            row.setSelected(row.data(0, Qt.ItemDataRole.UserRole) in sel)
        picked = [r for r in self.hole_list.selectedItems()
                  if not isinstance(r.data(0, Qt.ItemDataRole.UserRole), tuple)]
        if picked:
            self.hole_list.scrollToItem(picked[0])
        self.hole_list.blockSignals(False)
        self._sync_align_buttons()

    def _on_list_selection(self):
        role = Qt.ItemDataRole.UserRole
        ids = {row.data(0, role) for row in self.hole_list.selectedItems()}
        selected = {item for item in self.canvas.items if item.rec.get("id") in ids}
        self.canvas.set_hole_selection(selected)
        current = self.hole_list.currentItem()
        if current is not None:
            item = self.canvas.item_by_id(current.data(0, role))
            if item in selected:
                self.canvas.note_selected(item)
                self.canvas.ensureVisible(item)

    def _selected_item(self):
        for it in self.canvas.items:
            if it.isSelected():
                return it
        return None

    def _hole_list_menu(self, pos):
        row = self.hole_list.itemAt(pos)
        group = row.parent() if row is not None else None
        if group is None:
            return
        role = Qt.ItemDataRole.UserRole
        item = self.canvas.item_by_id(row.data(0, role))
        if item is None:
            return
        index = group.indexOfChild(row)
        menu = QMenu(self.hole_list)
        if item.rec.get("kind") == "imported":
            menu.addAction("查看与标注 DXF 孔…", lambda: self.draw_custom_shape(item=item))
        if item.rec.get("kind") in ("custom", "imported"):
            menu.addAction(i18n.tr("编辑 DXF 尺寸文字…"),
                           lambda: self.edit_hole(item, focus_dimension_label=True))
        up = menu.addAction("上移")
        down = menu.addAction("下移")
        up.setEnabled(index > 0)
        down.setEnabled(index + 1 < group.childCount())
        rename = (menu.addAction(i18n.tr("重命名…"))
                  if item.rec.get("kind") != "text" else None)
        delete = menu.addAction("删除")
        chosen = menu.exec(self.hole_list.viewport().mapToGlobal(pos))
        if chosen is delete:
            self.delete_hole_item(item)
        elif rename is not None and chosen is rename:
            self._rename_hole(item)
        elif chosen is up or chosen is down:
            neighbor = group.child(index + (-1 if chosen is up else 1))
            if neighbor is None:
                return
            other = self.canvas.item_by_id(neighbor.data(0, role))
            if other is not None:
                self._swap_hole_list_rows(item, other)

    def _rename_hole(self, item):
        current = str(item.rec.get("label") or "")
        name, accepted = QInputDialog.getText(
            self, i18n.tr("重命名孔位"), i18n.tr("请输入新的孔位名称："), text=current)
        if not accepted:
            return
        name = name.strip()
        if not name:
            self.show_status("名称不能为空。", warn=True)
            return
        if name == current:
            return
        self.store.update_hole(item.rec["id"], label=name)
        item.rec["label"] = name
        self.refresh_hole_list()
        self.refresh_annotations()

    def _swap_hole_list_rows(self, item, other):
        self.store.swap_hole_order(item.rec, other.rec)
        self.canvas.scene_ref.clearSelection()
        item.setSelected(True)
        self.refresh_hole_list()
        self._on_canvas_selection()

    def _edit_from_list(self, row):
        meta = row.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(meta, tuple):
            row.setExpanded(not row.isExpanded())   # 双击分组标题：折叠 / 展开
            return
        item = self.canvas.item_by_id(meta)
        if item is not None:
            self.edit_hole(item)

    # ----- 文字标注 -----
    def add_text(self):
        """新建多行文字标注（字体 / 颜色 / 大小在对话框里设置）。"""
        if self.current_cabinet_id is None or self.canvas.board_w <= 0:
            self.show_status("当前面没有板面，无法添加文字。", warn=True)
            return None
        dlg = TextItemDialog("", dict(DEFAULT_TEXT), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        text = dlg.text()
        if not text.strip():
            self.show_status("文字内容不能为空。", warn=True)
            return None
        meta = dlg.meta()
        w, h = text_size_mm(text, meta)
        ix0, iy0, ix1, iy1 = self.canvas.hole_area()
        x = max(ix0, (ix0 + ix1 - w) / 2.0)
        y = max(iy0, (iy0 + iy1 - h) / 2.0)
        hid = self.store.add_hole(self.current_cabinet_id, self.current_face,
                                  "text", x, y, w=w, h=h, points=meta,
                                  label=text)
        rec = {"id": hid, "kind": "text", "x": x, "y": y, "w": w, "h": h,
               "r": 0, "d": 0, "rotation": 0, "scale": 1,
               "points": meta, "label": text}
        self.canvas.scene_ref.clearSelection()
        item = self.canvas.add_item(rec)
        item.setSelected(True)
        self.canvas.note_selected(item)
        self.revalidate()
        self.show_status("已添加文字标注，双击可修改字体 / 颜色 / 大小。")
        return item

    def edit_text(self, item):
        meta = text_meta(item.rec)
        dlg = TextItemDialog(item.rec.get("label") or "", meta, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        text = dlg.text()
        if not text.strip():
            self.show_status("文字内容不能为空。", warn=True)
            return False
        meta = dlg.meta()
        item.rec["label"] = text
        item.rec["points"] = meta
        item.refresh_from_record()
        self.store.update_hole(item.rec.get("id"), label=text, points=meta,
                               w=item.rec.get("w") or 0,
                               h=item.rec.get("h") or 0)
        self.revalidate()
        return True

    # ----- 排列（与原理图一致） -----
    def _selected_items_in_order(self):
        live = [it for it in self.canvas.sel_order
                if it in self.canvas.items and it.isSelected()]
        for it in self.canvas.items:
            if it.isSelected() and it not in live:
                live.append(it)
        return live

    def _sync_align_buttons(self):
        items = self._selected_items_in_order()
        enough = len(items) >= 2
        for btn in (self.b_align_h, self.b_align_v,
                    self.b_align_hd, self.b_align_vd):
            btn.setEnabled(enough)
        movable = bool(self._movable_center_holes(items))
        for btn in (self.b_center_h, self.b_center_v):
            btn.setEnabled(movable)

    @staticmethod
    def _movable_center_holes(items):
        return [it for it in items if not it.rec.get("locked")
                and it.rec.get("kind") not in MARKER_KINDS]

    def _center_holes(self, axis):
        items = self._movable_center_holes(self._selected_items_in_order())
        if not items:
            return False
        idx = 0 if axis == "x" else 1
        bounds = [hole_bbox(it.rec) for it in items]
        low = min(box[idx] for box in bounds)
        high = max(box[idx] + box[idx + 2] for box in bounds)
        area = self.canvas.hole_area()
        if high - low > area[idx + 2] - area[idx] + 1e-7:
            self.show_status(i18n.tr("所选孔位的范围超过当前面的可开孔区域，无法居中。"), warn=True)
            return False
        offset = (area[idx] + area[idx + 2] - low - high) / 2.0
        if abs(offset) > 1e-7:
            self.begin_position_edit()
            for item in items:
                item.rec[axis] += offset
                self.store.update_hole(item.rec["id"], **{axis: item.rec[axis]})
                item.refresh_from_record()
            self.commit_position_edit("居中孔位")
            self.revalidate()
        self.show_status(i18n.tr("已水平居中。" if axis == "x" else "已竖直居中。"))
        return True

    def _place_item_scene(self, item, sx, sy):
        """按场景坐标放置孔位（自动换算板面坐标并写到存储）。"""
        bw, bh = item.bbox_size()
        self.canvas.move_item(item, sx, self.canvas.board_h - sy - bh,
                              snap=False, align=False)
        self.store.update_hole(item.rec.get("id"),
                               x=item.rec.get("x"), y=item.rec.get("y"))

    def _align_holes(self, kind):
        items = self._selected_items_in_order()
        if len(items) < 2:
            self.show_status("请先选中至少两个孔位再排列。", warn=True)
            return False
        self.begin_position_edit()
        if kind in ("h", "v"):
            ref = items[-1]                 # 最后选中的为基准
            if kind == "h":
                target = ref.pos().y()
                for it in items:
                    self._place_item_scene(it, it.pos().x(), target)
            else:
                target = ref.pos().x()
                for it in items:
                    self._place_item_scene(it, target, it.pos().y())
        else:
            axis = 0 if kind == "hdist" else 1
            items.sort(key=lambda it: it.pos().x() if axis == 0 else it.pos().y())
            first, last = items[0], items[-1]
            span = (last.pos().x() - first.pos().x()) if axis == 0 \
                else (last.pos().y() - first.pos().y())
            step = span / (len(items) - 1)
            for i, it in enumerate(items[1:-1], start=1):
                if axis == 0:
                    self._place_item_scene(it, first.pos().x() + step * i,
                                           it.pos().y())
                else:
                    self._place_item_scene(it, it.pos().x(),
                                           first.pos().y() + step * i)
        self.commit_position_edit("排列孔位")
        self.revalidate()
        self.show_status("已排列 %d 个孔位。" % len(items))
        return True

    def _array_selected(self):
        item = self._selected_item()
        if item is None:
            self.show_status("请先在画布或列表中选择一个孔。", warn=True)
            return
        self.array_hole(item)

    def _rotate_selected(self):
        item = self._selected_item()
        if item is None:
            self.show_status("请先在画布或列表中选择一个孔。", warn=True)
            return
        self.rotate_hole(item)

    # ----- 标注（智能定位） -----
    def _dim_reference(self, dim, holes):
        """返回 (轴, 被标孔, 锚点名, 参考点坐标)。"""
        axis = dim.get("axis") or "x"
        hole = holes.get(dim.get("hole_id"))
        if hole is None:
            return None
        resolved = _linear_dim_points(dim, holes, self.canvas.hole_area())
        if resolved is None:
            return None
        idx = 0 if axis == "x" else 1
        anchor = _linear_anchor_pair(dim.get("hole_anchor"), axis)[idx]
        return axis, hole, anchor, resolved[1][idx]

    @staticmethod
    def _dim_offset(dim):
        """解析标注的摆放偏移 "dx,dy"（JSON）。"""
        return _dim_offset(dim)

    def refresh_dims(self):
        """按数据库标注重建画布上的尺寸线（供绘制与双击改值）。

        延长线从孔的当前锚点出发。旧版点击坐标用于保留原有标注摆放位置。
        """
        self.canvas.dim_views = []
        self.canvas.selected_dim = None
        if self.current_cabinet_id is not None and self.canvas.board_w > 0:
            holes = {it.rec.get("id"): it.rec for it in self.canvas.items}
            for dim in self.store.dims(self.current_cabinet_id, self.current_face):
                off = self._dim_offset(dim)
                style = _dim_style(dim)
                if (dim.get("axis") or "") == "r":
                    # 半径 / 直径：只读显示，不参与驱动
                    rec2 = holes.get(dim.get("hole_id"))
                    if rec2 is None:
                        continue
                    x, y, bw, bh = hole_bbox(rec2)
                    r = min(float(rec2.get("w") or bw),
                            float(rec2.get("h") or bh)) / 2.0
                    center = (x + bw / 2.0, y + bh / 2.0)
                    arc = dim.get("ref_anchor") or ""
                    if (rec2.get("kind") or "") == "slot" and arc in ("c1", "c2"):
                        centers = slot_arc_centers(rec2)
                        idx = 0 if arc == "c1" else 1
                        if len(centers) == 2:
                            center = centers[idx]
                    special = dim.get("hole_anchor") or "radius"
                    self.canvas.dim_views.append(
                        {"id": dim.get("id"), "special": special,
                         "center": center, "r": r,
                         "value": r if special == "radius" else 2.0 * r,
                         "style": style})
                    continue
                dim_axis = dim.get("axis") or "x"
                if (dim.get("ref_type") or "") == "free":
                    # 边缘 ↔ 边缘：柜体边按当前板面尺寸动态解析（柜门边框从内沿算）
                    resolved = free_dim_points(
                        dim, self.canvas.board_w, self.canvas.board_h,
                        self.canvas.frame_width())
                    if resolved is None:
                        continue
                    a, b, value = resolved
                    self.canvas.dim_views.append(
                        {"id": dim.get("id"), "axis": dim_axis, "a": a, "b": b,
                         "value": value, "offset": off, "style": style})
                    continue
                if (dim.get("ref_type") or "") == "self":
                    # 同一孔的两条边：锚点随孔位实时重算
                    hole = holes.get(dim.get("hole_id"))
                    if hole is None:
                        continue
                    xa, ya = anchor_pair(dim.get("hole_anchor"))
                    xb, yb = anchor_pair(dim.get("ref_anchor"))
                    p1 = (hole_anchor_coord(hole, "x", xa),
                          hole_anchor_coord(hole, "y", ya))
                    p2 = (hole_anchor_coord(hole, "x", xb),
                          hole_anchor_coord(hole, "y", yb))
                    if dim_axis == "aligned":
                        value = math.hypot(p1[0] - p2[0], p1[1] - p2[1])
                    elif dim_axis == "y":
                        value = abs(p1[1] - p2[1])
                    else:
                        value = abs(p1[0] - p2[0])
                    self.canvas.dim_views.append(
                        {"id": dim.get("id"), "axis": dim_axis, "a": p1, "b": p2,
                         "value": value, "offset": off, "style": style})
                    continue
                if dim_axis == "aligned":
                    # 对齐标注：两个孔位锚点之间的直线距离（随孔位实时重算）
                    hole = holes.get(dim.get("hole_id"))
                    ref = holes.get(dim.get("ref_hole_id"))
                    if hole is None or ref is None:
                        continue
                    xa, ya = anchor_pair(dim.get("hole_anchor"))
                    xb, yb = anchor_pair(dim.get("ref_anchor"))
                    a = (hole_anchor_coord(hole, "x", xa),
                         hole_anchor_coord(hole, "y", ya))
                    b = (hole_anchor_coord(ref, "x", xb),
                         hole_anchor_coord(ref, "y", yb))
                    self.canvas.dim_views.append(
                        {"id": dim.get("id"), "axis": "aligned", "a": a,
                         "b": b, "value": math.hypot(a[0] - b[0], a[1] - b[1]),
                         "offset": off, "style": style})
                    continue
                resolved = _linear_dim_points(dim, holes, self.canvas.hole_area())
                if resolved is None:
                    continue
                a, b, value = resolved
                origin = (_dim_saved_point(dim, "pt_a")
                          if "|" not in (dim.get("hole_anchor") or "") else None)
                self.canvas.dim_views.append(
                    {"id": dim.get("id"), "axis": dim_axis, "a": a, "b": b,
                     "value": value, "offset": off, "style": style,
                     "layout_origin": origin})
        self.canvas.viewport().update()

    def create_round_dim(self, anchor):
        """半径 / 直径标注：支持圆孔与腰孔圆弧，只显示不驱动孔尺寸。"""
        if self.current_cabinet_id is None:
            return False
        rec = anchor.get("ref") or {}
        if (rec.get("kind") or "") not in ("circle", "slot"):
            self.show_status("半径 / 直径只能标注圆孔或腰孔圆弧。", warn=True)
            return False
        special = anchor.get("special") or "radius"
        _, _, bw, bh = hole_bbox(rec)
        r = min(float(rec.get("w") or bw), float(rec.get("h") or bh)) / 2.0
        self.store.add_dim(
            self.current_cabinet_id, self.current_face, rec.get("id"),
            special, "self", anchor.get("arc") or "", "r", 1,
            r if special == "radius" else 2.0 * r)
        self.refresh_dims()
        self.show_status(
            "%s标注已添加（只显示，不能通过标注改孔尺寸；请改孔参数）。"
            % ("半径" if special == "radius" else "直径"))
        return True

    def delete_dimension(self, dim_id):
        if dim_id is None:
            return False
        self.store.delete_dim(dim_id)
        self.refresh_dims()
        self.show_status("已删除选中标注。")
        return True

    def create_dimension(self, a, b, offset=None, axis=None, style=None):
        """两个锚点 → 生成可驱动孔位的尺寸标注（线性 / 对齐）。

        记录孔的锚点与尺寸线偏移，第三次点击位置与预览一致。
        """
        if self.current_cabinet_id is None:
            return False
        dx = abs(a["pt"][0] - b["pt"][0])
        dy = abs(a["pt"][1] - b["pt"][1])
        if max(dx, dy) <= 1e-6:
            self.show_status("标注：两个锚点重合，无法标注。", warn=True)
            return False
        a_hole = a.get("type") == "hole"
        b_hole = b.get("type") == "hole"
        same_hole = a_hole and b_hole and a.get("id") == b.get("id")
        target = b if b_hole else (a if a_hole else None)
        dim_kind = ("aligned" if axis == "aligned" or
                    (axis is None and self.canvas.dim_kind == "aligned")
                    else "linear")
        if target is None:
            # 柜体边 ↔ 柜体边 / 孔边：没有可驱动对象，退化为“仅测量”标注
            return self._create_free_dim(a, b, dim_kind, offset, style)
        if same_hole:
            # 同一孔的两条边（宽 / 高）：跟随孔位实时重算，不改孔参数
            return self._create_self_dim(target, a, b, dim_kind, offset, style)
        other = a if target is b else b
        hole = target["ref"]
        # 对齐标注：仅用于两个孔位之间；参考面时退回线性（沿预览方向）
        if dim_kind == "aligned" and other.get("type") == "hole":
            ax, ay = target["pt"]
            bx, by = other["pt"]
            dist = math.hypot(ax - bx, ay - by)
            if dist <= 1e-6:
                self.show_status("标注：该方向尺寸为 0，请换一个锚点。", warn=True)
                return False
            self.store.add_dim(
                self.current_cabinet_id, self.current_face, hole.get("id"),
                "%s|%s" % (target["x_anchor"], target["y_anchor"]),
                "hole", "%s|%s" % (other["x_anchor"], other["y_anchor"]),
                "aligned", 1, dist, other.get("id"), offset=offset, style=style,
                pt_a=a["pt"], pt_b=b["pt"])
            self.refresh_dims()
            self.show_status("已对齐标注 %.1f mm；双击数字可直接改值驱动孔位。"
                             % dist)
            return True
        axis = axis if axis in ("x", "y") else ("x" if dx >= dy else "y")
        hole_anchor = target["x_anchor"] if axis == "x" else target["y_anchor"]
        t = hole_anchor_coord(hole, axis, hole_anchor)
        if other.get("type") == "face":
            # 角点同时落在两条边上：按最终测量轴归一到对应柜面边（柜门边框取内沿）
            ix0, iy0, ix1, iy1 = self.canvas.hole_area()
            if axis == "x":
                ref_anchor = ("face_left" if other["pt"][0] <= (ix0 + ix1) / 2.0
                              else "face_right")
                o = ix1 if ref_anchor == "face_right" else ix0
            else:
                ref_anchor = ("face_bottom" if other["pt"][1] <= (iy0 + iy1) / 2.0
                              else "face_top")
                o = iy1 if ref_anchor == "face_top" else iy0
            ref_type, ref_hole_id = "face", None
        else:
            ref_anchor = "%s|%s" % (other["x_anchor"], other["y_anchor"])
            ref_type, ref_hole_id = "hole", other["id"]
            o = other["pt"][0 if axis == "x" else 1]
        if abs(t - o) <= 1e-6:
            self.show_status("标注：该方向尺寸为 0，请换一个锚点。", warn=True)
            return False
        ox, oy = offset or (0.0, 0.0)
        offset = (ox + a["pt"][0] - target["pt"][0],
                  oy + a["pt"][1] - target["pt"][1])
        self.store.add_dim(
            self.current_cabinet_id, self.current_face, hole.get("id"),
            "%s|%s" % (target["x_anchor"], target["y_anchor"]), ref_type, ref_anchor, axis,
            1 if t >= o else -1, abs(t - o), ref_hole_id, offset=offset,
            style=style, pt_b=other["pt"] if ref_type == "face" else None)
        self.refresh_dims()
        self.show_status("已标注 %.1f mm；双击数字可直接改值驱动孔位。"
                         % abs(t - o))
        return True

    def _create_free_dim(self, a, b, dim_kind, offset, style):
        """边缘 ↔ 边缘（柜体边 / 孔边 / 刻线边）：只测量，不驱动任何孔位。"""
        dx = abs(a["pt"][0] - b["pt"][0])
        dy = abs(a["pt"][1] - b["pt"][1])
        if dim_kind == "aligned":
            axis = "aligned"
            value = math.hypot(dx, dy)
        else:
            axis = "x" if dx >= dy else "y"
            value = dx if axis == "x" else dy
        if value <= 1e-6:
            self.show_status("标注：该方向尺寸为 0，请换一个锚点。", warn=True)
            return False
        self.store.add_dim(
            self.current_cabinet_id, self.current_face, 0, _anchor_token(a),
            "free", _anchor_token(b), axis, 1, value,
            offset=offset, style=style, pt_a=a["pt"], pt_b=b["pt"])
        self.refresh_dims()
        self.show_status("已标注 %.1f mm（边缘—边缘，仅测量）。" % value)
        return True

    def _create_self_dim(self, target, a, b, dim_kind, offset, style):
        """同一孔的两条边（宽 / 高）：锚点随孔位实时重算，仅测量不改孔参数。"""
        hole = target["ref"]

        def cpt(anchor):
            return (hole_anchor_coord(hole, "x", anchor.get("x_anchor")),
                    hole_anchor_coord(hole, "y", anchor.get("y_anchor")))
        pa, pb = cpt(a), cpt(b)
        dx, dy = abs(pa[0] - pb[0]), abs(pa[1] - pb[1])
        if dim_kind == "aligned":
            axis = "aligned"
            value = math.hypot(dx, dy)
        else:
            axis = "x" if dx >= dy else "y"
            value = dx if axis == "x" else dy
        if value <= 1e-6:
            self.show_status("标注：该方向尺寸为 0，请换一个锚点。", warn=True)
            return False
        self.store.add_dim(
            self.current_cabinet_id, self.current_face, hole.get("id"),
            "%s|%s" % (a.get("x_anchor") or "", a.get("y_anchor") or ""),
            "self",
            "%s|%s" % (b.get("x_anchor") or "", b.get("y_anchor") or ""),
            axis, 1, value, offset=offset, style=style,
            pt_a=a["pt"], pt_b=b["pt"])
        self.refresh_dims()
        self.show_status("已标注 %.1f mm（同一孔的两条边，仅测量）。" % value)
        return True

    def update_dim_offset(self, dim_id, offset):
        """拖动标注摆放位置：只改 offset，不改测量值 / 锚点。"""
        if dim_id is None or offset is None:
            return False
        self.store.update_dim(dim_id, offset=offset)
        # 保留当前选中的标注（refresh_dims 会清空选中）
        selected = self.canvas.selected_dim
        self.refresh_dims()
        self.canvas.selected_dim = selected
        self.canvas.viewport().update()
        return True

    def update_dim_style(self, dim_id, style):
        """改标注字体 / 字号 / 颜色（只影响显示，不影响测量值）。"""
        if dim_id is None:
            return False
        self.store.update_dim(dim_id, style=style)
        selected = self.canvas.selected_dim
        self.refresh_dims()
        self.canvas.selected_dim = selected
        self.canvas.viewport().update()
        return True

    def edit_dimension_at(self, index):
        """双击标注：改数值，并可改字体 / 字号 / 颜色。"""
        views = self.canvas.dim_views
        if not (0 <= index < len(views)):
            return False
        view = views[index]
        if view.get("special"):
            QMessageBox.information(
                self, "半径 / 直径标注",
                "半径 / 直径只用于显示，不能通过标注修改孔尺寸。\n"
                "请双击孔位打开属性，在孔参数里修改直径。")
            return False
        style = dict(self.canvas.dim_style)
        style.update(view.get("style") or {})
        dlg = QDialog(self)
        dlg.setWindowTitle("标注设置")
        form = QFormLayout(dlg)
        sp_val = QDoubleSpinBox(dlg)
        sp_val.setRange(0.0, 100000.0)
        sp_val.setDecimals(2)
        sp_val.setSuffix(" mm")
        sp_val.setValue(float(view.get("value") or 0))
        form.addRow("尺寸", sp_val)
        cb_font = QFontComboBox(dlg)
        cb_font.setCurrentFont(QFont(style.get("font") or "Microsoft YaHei"))
        form.addRow("字体", cb_font)
        formatting = TextFormatButtons(style, dlg)
        form.addRow(i18n.tr("文字格式"), formatting)
        sp_size = QDoubleSpinBox(dlg)
        sp_size.setRange(5, 96)
        sp_size.setDecimals(1)
        sp_size.setSingleStep(0.5)
        sp_size.setValue(float(style.get("size") or default_dimension_size(db=self.db)))
        form.addRow("字号", sp_size)
        color = QColor(style.get("color") or "#00796b")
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
        new_style = {"font": cb_font.currentFont().family(),
                     "size": float(sp_size.value()),
                     "color": color.name(), **formatting.values()}
        self.update_dim_style(view["id"], new_style)
        # 字号的默认值由全局设置决定，单条标注的字号保存在其自身样式中。
        self.canvas.dim_style.update({key: value for key, value in new_style.items() if key != "size"})
        if abs(sp_val.value() - float(view.get("value") or 0)) > 1e-9:
            return self.apply_dim_value(view["id"], sp_val.value())
        return True

    def _dimension_driver(self, target_item, reference_item=None):
        """选择智能标注要移动的孔：优先未锁定的目标孔，其次未锁定的参考孔。"""
        if not target_item.rec.get("locked"):
            return target_item, 1.0
        if reference_item is not None and not reference_item.rec.get("locked"):
            return reference_item, -1.0
        if reference_item is None:
            self.show_status("关联孔位置已锁定，智能标注不能移动它；请先解锁。",
                             warn=True)
        else:
            self.show_status(
                "标注两端的孔都已锁定，智能标注不能修改；请先解锁其中一个。",
                warn=True)
        return None

    def apply_dim_value(self, dim_id, value):
        """改标注数值 → 沿轴平移孔位（智能定位）。"""
        if self.current_cabinet_id is None:
            return False
        dim = next((d for d in self.store.dims(self.current_cabinet_id,
                                               self.current_face)
                    if d.get("id") == dim_id), None)
        if dim is None:
            return False
        if (dim.get("ref_type") or "") in ("free", "self"):
            self.show_status(
                "边缘—边缘标注只用于测量，不能驱动孔位；请改孔参数。", warn=True)
            return False
        holes = {it.rec.get("id"): it.rec for it in self.canvas.items}
        if (dim.get("axis") or "") == "aligned":
            hole = holes.get(dim.get("hole_id"))
            ref = holes.get(dim.get("ref_hole_id"))
            item = self.canvas.item_by_id(dim.get("hole_id"))
            ref_item = self.canvas.item_by_id(dim.get("ref_hole_id"))
            if hole is None or ref is None or item is None or ref_item is None:
                return False
            driver = self._dimension_driver(item, ref_item)
            if driver is None:
                return False
            driver_item, direction = driver
            xa, ya = anchor_pair(dim.get("hole_anchor"))
            xb, yb = anchor_pair(dim.get("ref_anchor"))
            ax = hole_anchor_coord(hole, "x", xa)
            ay = hole_anchor_coord(hole, "y", ya)
            bx = hole_anchor_coord(ref, "x", xb)
            by = hole_anchor_coord(ref, "y", yb)
            dist = math.hypot(ax - bx, ay - by)
            delta = float(value) - dist
            if dist <= 1e-9 or abs(delta) < 1e-9:
                return False
            ux, uy = (ax - bx) / dist, (ay - by) / dist
            nx = float(driver_item.rec.get("x") or 0) + direction * ux * delta
            ny = float(driver_item.rec.get("y") or 0) + direction * uy * delta
            self.begin_position_edit()
            self.canvas.move_item(driver_item, nx, ny, snap=False, align=False)
            self.store.update_hole(driver_item.rec["id"],
                                   x=driver_item.rec["x"], y=driver_item.rec["y"])
            self.commit_position_edit("按对齐标注移动孔位")
            self.revalidate()
            self.show_status("已按对齐标注移动孔「%s」：%.1f mm"
                             % (driver_item.rec.get("label") or "", value))
            return True
        info = self._dim_reference(dim, holes)
        item = self.canvas.item_by_id(dim.get("hole_id"))
        if info is None or item is None:
            return False
        axis, hole, anchor, o = info
        ref_item = None
        if (dim.get("ref_type") or "face") == "hole":
            ref_item = self.canvas.item_by_id(dim.get("ref_hole_id"))
            if ref_item is None:
                return False
        driver = self._dimension_driver(item, ref_item)
        if driver is None:
            return False
        driver_item, direction = driver
        t = hole_anchor_coord(hole, axis, anchor)
        side = 1.0 if t >= o else -1.0
        delta = (o + side * float(value)) - t
        if abs(delta) < 1e-9:
            return False
        move = direction * delta
        nx = float(driver_item.rec.get("x") or 0) + (move if axis == "x" else 0.0)
        ny = float(driver_item.rec.get("y") or 0) + (move if axis == "y" else 0.0)
        self.begin_position_edit()
        self.canvas.move_item(driver_item, nx, ny, snap=False, align=False)
        self.store.update_hole(driver_item.rec["id"],
                               x=driver_item.rec["x"], y=driver_item.rec["y"])
        self.commit_position_edit("按标注值移动孔位")
        self.revalidate()
        self.show_status("已按标注值移动孔「%s」：%s = %.1f mm"
                         % (driver_item.rec.get("label") or "",
                            "X" if axis == "x" else "Y", value))
        return True

    def refresh_annotations(self):
        if self.canvas.board_w <= 0:
            return
        holes = [it.rec for it in self.canvas.items]
        self.canvas.refresh_annotations(holes, self.chk_dim.isChecked())

    def revalidate(self, silent=False):
        holes = [it.rec for it in self.canvas.items]
        messages, bad = validate_holes(holes, self.canvas.board_w,
                                       self.canvas.board_h, MIN_MARGIN)
        self.last_messages = messages
        for it in self.canvas.items:
            it.invalid = it.rec.get("id") in bad
            it.update()
        overlaps = sum(1 for m in messages if "重叠" in m)
        margins = sum(1 for m in messages if "板边" in m)
        outside = sum(1 for m in messages if "超出" in m)
        self.refresh_annotations()
        self.refresh_dims()
        self.refresh_hole_list()
        self._refresh_preview()
        if not silent or messages:
            text = "校验：重叠 %d · 边距过小 %d · 超出板面 %d" % (
                overlaps, margins, outside)
            if messages:
                text += "　|　" + "；".join(messages[:3])
            self.show_status(text, warn=bool(messages))

    # ----- 孔操作 -----
    def _next_label(self, kind):
        base = dict(HOLE_KIND_LABELS).get(kind, "孔")
        used = {it.rec.get("label") or "" for it in self.canvas.items}
        n = 1
        while "%s%d" % (base, n) in used:
            n += 1
        return "%s%d" % (base, n)

    def _unique_label(self, base):
        """重名时追加 -2、-3…，保证每个孔名字可区分。"""
        base = str(base or "孔")
        used = {it.rec.get("label") or "" for it in self.canvas.items}
        if base not in used:
            return base
        n = 2
        while "%s-%d" % (base, n) in used:
            n += 1
        return "%s-%d" % (base, n)

    def add_hole(self):
        if self.canvas.board_w <= 0:
            self.show_status("当前面无板面，无法生成孔。", warn=True)
            return None
        kind = self.cb_kind.currentData() or "rect"
        a, b, r = self.sp_a.value(), self.sp_b.value(), self.sp_r.value()
        label = self._next_label(kind)
        w = h = 0.0
        points = []
        if kind == "rect":
            w, h = a, b
            rec = {"kind": "rect", "w": w, "h": h, "r": r, "d": 0,
                   "rotation": 0, "scale": 1, "points": []}
        elif kind == "circle":
            w = h = a
            rec = {"kind": "circle", "w": w, "h": h, "r": 0, "d": a,
                   "rotation": 0, "scale": 1, "points": []}
        elif kind == "slot":
            w, h = a, b
            rec = {"kind": "slot", "w": w, "h": h, "r": 0, "d": 0,
                   "rotation": 0, "scale": 1, "points": []}
        else:
            shape = self._current_shape()
            if not shape:
                if kind == "imported":
                    self.show_status("请先通过「导入 DXF」添加导入孔模板。", warn=True)
                    return None
                dlg = self.new_custom_shape()
                if dlg is None:
                    return None
                shape = {"name": dlg.result_name, "w": dlg.result_w,
                         "h": dlg.result_h, "points": dlg.result_points,
                         "kind": "custom", "dims": dlg.result_dims}
            if (shape.get("kind") or "custom") != kind:
                self.show_status("模板分类与当前孔型不一致，请重新选择。", warn=True)
                return None
            w, h = float(shape["w"]), float(shape["h"])
            points = shape["points"]
            dims = shape.get("dims") or []
            label = self._unique_label(shape["name"])
            rec = {"kind": kind, "w": w, "h": h,
                   "r": 0, "d": 0, "rotation": 0, "scale": 1,
                   "points": points, "dims": dims}
        rec["x"], rec["y"] = self.canvas.clamp_hole_pos(
            self.canvas.board_w / 2 - w / 2,
            self.canvas.board_h / 2 - h / 2, w, h)
        rec["label"] = label
        hole_id = self.store.add_hole(
            self.current_cabinet_id, self.current_face, rec["kind"],
            rec["x"], rec["y"], w=rec["w"], h=rec["h"], r=rec["r"], d=rec["d"],
            points=points or None, label=label, dims=rec.get("dims") or None)
        rec["id"] = hole_id
        self.canvas.scene_ref.clearSelection()
        item = self.canvas.add_item(rec)
        item.setSelected(True)
        self.revalidate()
        return item

    def duplicate_hole(self, item):
        """复制孔位：弹框输入新名称，偏移 10mm 便于区分。"""
        if self.current_cabinet_id is None:
            return None
        rec = item.rec
        if (rec.get("kind") or "") == "text":
            # 文字标注：直接复制内容（不需要为副本另起名字）
            bw, bh = item.bbox_size()
            nx, ny = self.canvas.clamp_hole_pos(
                float(rec.get("x") or 0) + 10.0,
                float(rec.get("y") or 0) - 10.0, bw, bh)
            meta = text_meta(rec)
            text = str(rec.get("label") or "")
            hole_id = self.store.add_hole(
                self.current_cabinet_id, self.current_face, "text",
                nx, ny, w=bw, h=bh, points=meta, label=text)
            new_rec = dict(rec)
            new_rec.update({"id": hole_id, "x": nx, "y": ny,
                            "w": bw, "h": bh, "points": meta})
            self.canvas.scene_ref.clearSelection()
            new_item = self.canvas.add_item(new_rec)
            new_item.setSelected(True)
            self.canvas.note_selected(new_item)
            self.revalidate()
            self.show_status("已复制文字标注。")
            return new_item
        base = rec.get("label") or "孔"
        default = self._unique_label(base + "-副本")
        name, ok = QInputDialog.getText(
            self, i18n.tr("复制孔位"), i18n.tr("新孔名称："), QLineEdit.EchoMode.Normal, default)
        if not ok:
            return None
        name = str(name or "").strip()
        if not name:
            self.show_status("孔名称不能为空。", warn=True)
            return None
        if name in {it.rec.get("label") for it in self.canvas.items}:
            self.show_status("孔名「%s」已存在，请换个名称。" % name, warn=True)
            return None
        bw, bh = item.bbox_size()
        nx, ny = self.canvas.clamp_hole_pos(
            float(rec.get("x") or 0) + 10.0,
            float(rec.get("y") or 0) - 10.0, bw, bh)
        points = rec.get("points") or []
        if isinstance(points, str):
            try:
                points = json.loads(points)
            except (json.JSONDecodeError, TypeError):
                points = []
        hole_id = self.store.add_hole(
            self.current_cabinet_id, self.current_face, rec.get("kind") or "rect",
            nx, ny, w=rec.get("w") or 0, h=rec.get("h") or 0,
            r=rec.get("r") or 0, d=rec.get("d") or 0,
            rotation=rec.get("rotation") or 0, scale=rec.get("scale") or 1,
            points=points or None, label=name, dims=rec.get("dims"),
            name_style=rec.get("name_style") or "", dimension_label=rec.get("dimension_label"))
        new_rec = dict(rec)
        new_rec.update({"id": hole_id, "x": nx, "y": ny, "label": name,
                        "points": points})
        self.canvas.scene_ref.clearSelection()
        new_item = self.canvas.add_item(new_rec)
        new_item.setSelected(True)
        self.revalidate()
        self.show_status("已复制孔位「%s」。" % name)
        return new_item

    def copy_selected_holes(self):
        """把当前选中的孔（含导入孔 / 文字）放进内部剪贴板，可跨面粘贴。"""
        items = [it for it in self.canvas.items if it.isSelected()]
        if not items:
            self.show_status("请先选中要复制的孔。", warn=True)
            return False
        self.canvas._hole_clipboard = []
        for it in items:
            rec = it.rec
            self.canvas._hole_clipboard.append({
                "kind": rec.get("kind") or "rect",
                "x": float(rec.get("x") or 0),
                "y": float(rec.get("y") or 0),
                "w": float(rec.get("w") or 0), "h": float(rec.get("h") or 0),
                "r": float(rec.get("r") or 0), "d": float(rec.get("d") or 0),
                "rotation": float(rec.get("rotation") or 0),
                "scale": float(rec.get("scale") or 1),
                "name_style": rec.get("name_style") or "",
                "dimension_label": rec.get("dimension_label"),
                "points": copy.deepcopy(rec.get("points") or []),
                "dims": copy.deepcopy(rec.get("dims") or []),
                "label": rec.get("label") or "",
            })
        self.show_status("已复制 %d 个孔，可在任意面粘贴。"
                         % len(items))
        return True

    def paste_holes(self):
        """粘贴剪贴板里的孔：错位 10mm 避免重叠，名称自动去重。"""
        if self.current_cabinet_id is None:
            return False
        clip = getattr(self.canvas, "_hole_clipboard", []) or []
        if not clip:
            self.show_status("剪贴板为空，请先选中孔并复制。", warn=True)
            return False
        if self.canvas.board_w <= 0 or self.canvas.board_h <= 0:
            self.show_status("当前面无板面，无法粘贴。", warn=True)
            return False
        created = []
        self.canvas.scene_ref.clearSelection()
        for rec in clip:
            bw, bh = rotated_size(rec.get("w") or 0, rec.get("h") or 0,
                                  rec.get("rotation") or 0)
            nx, ny = self.canvas.clamp_hole_pos(
                rec["x"] + 10.0, rec["y"] - 10.0, bw, bh)
            name = self._unique_label(rec.get("label") or "孔")
            points = rec.get("points") or []
            if isinstance(points, str):
                try:
                    points = json.loads(points)
                except (json.JSONDecodeError, TypeError):
                    points = []
            hole_id = self.store.add_hole(
                self.current_cabinet_id, self.current_face,
                rec.get("kind") or "rect", nx, ny,
                w=rec.get("w") or 0, h=rec.get("h") or 0,
                r=rec.get("r") or 0, d=rec.get("d") or 0,
                rotation=rec.get("rotation") or 0,
                scale=rec.get("scale") or 1,
                points=points or None, label=name,
                dims=rec.get("dims") or None, name_style=rec.get("name_style") or "",
                dimension_label=rec.get("dimension_label"))
            new_rec = dict(rec)
            new_rec.update({"id": hole_id, "x": nx, "y": ny,
                            "label": name, "points": points})
            item = self.canvas.add_item(new_rec)
            item.setSelected(True)
            self.canvas.note_selected(item)
            created.append(item)
        self.revalidate()
        self.show_status("已粘贴 %d 个孔。" % len(created))
        return True

    def edit_hole(self, item, *, focus_dimension_label=False):
        if (item.rec.get("kind") or "") == "text":
            self.edit_text(item)
            return
        dlg = HolePropertyDialog(item, self)
        if focus_dimension_label and dlg.ed_dimension_label is not None:
            dlg.ed_dimension_label.setFocus()
            dlg.ed_dimension_label.selectAll()
        if dlg.exec() == QDialog.DialogCode.Accepted:
            geometry = {key: item.rec.get(key)
                        for key in ("x", "y", "rotation", "w", "h", "r", "d", "scale", "points")}
            self.begin_position_edit()
            dlg.apply()
            fields = {key: item.rec[key]
                      for key in ("x", "y", "rotation", "label", "name_style")}
            if dlg.ed_dimension_label is not None:
                fields["dimension_label"] = item.rec["dimension_label"]
            if item.rec.get("kind") != "imported":
                fields.update(w=item.rec.get("w") or 0, h=item.rec.get("h") or 0,
                              r=item.rec.get("r") or 0, d=item.rec.get("d") or 0,
                              scale=item.rec.get("scale") or 1, points=_hole_points(item.rec))
            self.store.update_hole(item.rec["id"], **fields)
            if any(item.rec.get(key) != value for key, value in geometry.items()):
                self.canvas.move_item(item, item.rec["x"], item.rec["y"],
                                      snap=False, align=False)
            self.commit_position_edit("修改孔位")
            self.revalidate()

    def rotate_hole(self, item):
        """选孔 → 点旋转 → 输入角度（绝对角度，0–359.9°）。"""
        cur = float(item.rec.get("rotation") or 0) % 360.0
        value, ok = QInputDialog.getDouble(
            self, "旋转孔位", "旋转角度 (°):", cur, -3600.0, 3600.0, 1)
        if not ok:
            return
        rot = value % 360.0
        self.begin_position_edit()
        # 旋转以孔自身的几何中心为基准，保持位置不动
        item.rec["rotation"] = rot
        item.refresh_from_record()
        self.canvas.move_item(item, float(item.rec.get("x") or 0),
                              float(item.rec.get("y") or 0),
                              snap=False, align=False)
        self.store.update_hole(item.rec["id"], rotation=rot,
                               x=item.rec["x"], y=item.rec["y"])
        self.commit_position_edit("旋转孔位")
        self.revalidate()
        self.show_status("%s 旋转到 %.1f°" % (
            item.rec.get("label") or "孔", rot))

    def toggle_hole_lock(self, item):
        """右键菜单：锁定 / 解锁孔位（锁定后智能标注不能驱动它）。"""
        if item is None or "id" not in item.rec:
            return
        locked = 0 if item.rec.get("locked") else 1
        item.rec["locked"] = locked
        self.store.update_hole(item.rec["id"], locked=locked)
        item.update()
        self._sync_align_buttons()
        self.show_status("%s 位置%s。" % (
            item.rec.get("label") or "孔", "已锁定" if locked else "已解锁"))

    def array_hole(self, item):
        """阵列复制当前孔（行 / 列 + 间距），便于批量放置。"""
        if self.current_cabinet_id is None:
            return 0
        if (item.rec.get("kind") or "") == "text":
            self.show_status("文字标注不支持阵列，请用复制作多份。", warn=True)
            return 0
        dlg = ArrayDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return 0
        rows, cols = dlg.sp_rows.value(), dlg.sp_cols.value()
        dx, dy = dlg.sp_dx.value(), dlg.sp_dy.value()
        if rows * cols <= 1:
            self.show_status("阵列：行×列需大于 1。", warn=True)
            return 0
        base = dict(item.rec)
        points = base.get("points") or []
        if isinstance(points, str):
            try:
                points = json.loads(points)
            except (ValueError, TypeError):
                points = []
        base_label = base.get("label") or ""
        self.canvas.scene_ref.clearSelection()
        count = 0
        for r in range(rows):
            for c in range(cols):
                if r == 0 and c == 0:
                    continue
                count += 1
                x = float(base.get("x") or 0) + c * dx
                y = float(base.get("y") or 0) + r * dy
                label = self._unique_label(base_label) if base_label else ""
                hole_id = self.store.add_hole(
                    self.current_cabinet_id, self.current_face,
                    base.get("kind") or "rect", x, y,
                    w=base.get("w") or 0, h=base.get("h") or 0,
                    r=base.get("r") or 0, d=base.get("d") or 0,
                    rotation=base.get("rotation") or 0,
                    scale=base.get("scale") or 1,
                    points=points or None, label=label, dims=base.get("dims"),
                    name_style=base.get("name_style") or "",
                    dimension_label=base.get("dimension_label"))
                rec = dict(base)
                rec.update(id=hole_id, x=x, y=y, label=label, points=points)
                self.canvas.add_item(rec)
        self.revalidate()
        self.show_status("阵列完成：新增 %d 个孔（%d 行 × %d 列）。"
                         % (count, rows, cols))
        return count

    def delete_hole_item(self, item):
        """只删除指定孔（右键菜单 / 单体删除）。"""
        hole_id = item.rec.get("id")
        if hole_id is None:
            return
        self.store.delete_hole(hole_id)
        self.store.delete_dims_for_hole(hole_id)
        self.canvas.scene_ref.removeItem(item)
        if item in self.canvas.items:
            self.canvas.items.remove(item)
        self.revalidate()
        # 孔没了 → 关联随之消失，零件立即恢复红色并可再次关联
        self.refresh_part_list()

    def delete_selected(self):
        sel = [it for it in self.canvas.items if it.isSelected()]
        for it in sel:
            self.store.delete_hole(it.rec["id"])
            self.store.delete_dims_for_hole(it.rec["id"])
            self.canvas.scene_ref.removeItem(it)
            self.canvas.items.remove(it)
        if sel:
            self.revalidate()
            self.refresh_part_list()

    # ----- DXF / PDF -----
    def import_dxf(self, path=None):
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, "导入 DXF", project_import_location(self.db), "DXF (*.dxf)")
        if not path:
            return 0

        def load():
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            record_import(path, "开孔图 · 导入 DXF 孔")
            return text, cutout_dxf_scale(text)

        try:
            text, factor = run_import(self, "导入 DXF", "正在读取 DXF 文件…", load)
        except OSError as exc:
            QMessageBox.warning(self, "导入 DXF", "无法读取文件：%s" % exc)
            return 0
        def parse():
            rings = dxf_hole_contours(dxf_to_holes(text, factor, preserve_outline=True))
            if not rings:
                return None
            x, y, w, h, points = normalize_hole_contours(rings)
            hole = {"x": x, "y": y, "w": w, "h": h}
            dims, = attach_annotations([hole], dxf_to_annotations(text, factor))
            return w, h, points, dims

        result = run_import(self, "导入 DXF", "正在解析孔位与标注…", parse)
        if result is None:
            QMessageBox.information(self, "导入 DXF",
                                    "没有找到闭合多段线、圆或圆弧轮廓。")
            return 0
        default = project_filename(self.db, os.path.splitext(os.path.basename(path))[0] or "导入孔")
        base, ok = QInputDialog.getText(self, "导入 DXF", "请输入导入孔模板名称：", text=default)
        if not ok or not str(base).strip():
            return 0
        base = str(base).strip()
        used_names = {shape["name"] for shape in self.store.custom_shapes()}
        label = base
        next_number = 2
        while label in used_names:
            label = "%s-%d" % (base, next_number)
            next_number += 1
        w, h, points, dims = result
        self.store.save_custom_shape(label, w, h, points, kind="imported", dims=dims)
        self.canvas.scene_ref.clearSelection()
        self.cb_kind.setCurrentIndex(self.cb_kind.findData("imported"))
        self._reload_shapes(select_name=label)
        QMessageBox.information(self, "导入 DXF",
                                "已导入 1 个孔模板。请选择模板，再点击「生成」放置孔位。")
        return 1

    def import_dxf_from_gallery(self):
        paths = pick_gallery_files(self, multi=False, types=("dxf",),
                                   title="从图库导入 DXF 孔")
        if not paths:
            return
        if type_of_name(paths[0]) != "dxf":
            QMessageBox.information(self, "从图库导入", "请选择 DXF 类型的图库条目。")
            return
        self.import_dxf(paths[0])

    def _export_context(self):
        holes = [it.rec for it in self.canvas.items]
        return self.canvas.board_w, self.canvas.board_h, holes

    def _sync_before_export(self):
        """导出前按当前柜体记录重建画布与面列表。

        门型（单 / 双开）改了以后，窗口里的面列表和板面尺寸可能还是上一次的，
        直接导出会沿用旧的双开视图；这里强制重新读取当前记录再出图。
        """
        if self.current_cabinet_id is None:
            return
        self.refresh_faces()
        self.reload()

    def export_dxf_file(self):
        if self.canvas.board_w <= 0 or self.current_cabinet_id is None:
            return False
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("导出 DXF（整体工程图）"), project_filename(self.db, "孔位图.dxf"),
            "DXF (*.dxf)")
        if not path:
            return False
        if not path.lower().endswith(".dxf"):
            path += ".dxf"
        try:
            check_export_target(path)
            with ExportProgress(self, "导出孔位图 DXF") as progress:
                progress.stage(5, "正在整理孔位与标注…")
                self._sync_before_export()
                views, total_w, total_h = build_assembly_views(self.store, self.current_cabinet_id)
                export_assembly_dxf(path, views, total_w, total_h, db=self.db, progress=progress)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "导出 DXF", export_error_message(exc, path))
            return False
        self.show_status("已导出六视图 DXF：%s" % path)
        return True

    def export_pdf_file(self):
        if self.canvas.board_w <= 0 or self.current_cabinet_id is None:
            return False
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("导出 PDF（整体工程图）"), project_filename(self.db, "孔位图.pdf"),
            "PDF (*.pdf)")
        if not path:
            return False
        try:
            check_export_target(path)
            with ExportProgress(self, "导出孔位图 PDF") as progress:
                progress.stage(5, "正在整理孔位与标注…")
                self._sync_before_export()
                views, total_w, total_h = build_assembly_views(self.store, self.current_cabinet_id)
                export_assembly_pdf(path, views, total_w, total_h, db=self.db, progress=progress)
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, "导出 PDF", export_error_message(exc, path))
            return False
        self.show_status("已导出六视图 PDF：%s" % path)
        return True
