"""线束图窗口：左侧柜外零部件 / 柜子插头，右侧画布拖入插头卡片并绘制线束。

所有布局状态（图框尺寸、已放置卡片的图片块/表格块位置与大小、线束标注）
都保存在工程 settings 表的 harness_state（JSON）里，关闭窗口再打开时恢复。
线号高亮只在用户主动选择线时出现，不随图纸切换恢复。
"""
import heapq
import json
import math
import os
import re
import sqlite3
import time
import uuid
from bisect import bisect_right
from pathlib import Path

from PySide6.QtCore import (QBuffer, QByteArray, QEvent, QLineF, QMarginsF, QMimeData, QPoint, QPointF, QRect, QRectF,
                            QSettings, QSize, QSizeF, Qt, QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QDrag, QFont, QFontMetricsF, QKeySequence,
                          QImage, QPageSize, QPainter, QPalette, QPainterPath, QPdfWriter, QPen, QPixmap,
                          QRegion, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
                               QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFontComboBox, QFormLayout, QFrame,
                               QGraphicsProxyWidget, QGridLayout,
                               QGraphicsScene, QGraphicsView, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMenu, QMessageBox,
                               QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QSplitter, QTableWidget,
                               QTableWidgetItem, QTabWidget, QToolButton, QToolTip, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from .color_dialog import choose_color
from .import_progress import ExportProgress
from .export_target import check_export_target, export_error_message
from .layout_state import remember_splitter
from .harness_graphics import HarnessGraphics, SHAPE_MODES
from .image_asset_library import IMAGE_ASSET_MIME, ImageAssetLibrary
from .branch_tree import SIDEBAR_INDENT, iter_tree_items, refresh_status_red
from . import drawing_icons, drawing_languages
from . import canvas_background, category_icons, harness_config, theme, work_timer
from . import i18n
from .text_format import TextFormatButtons, apply_text_format, text_format
from .project_filenames import project_name
from .canvas import (SchematicScene, _dist_to_polyline, _fit_frame_text, _frame_text_font,
                     _wire_at_break, _with_opacity, cross_block_wire_names, cross_blocks_by_uid,
                     wire_color_hex, wire_color_name,
                     ImageItem, ShapeItem, WIRE_FIND_COLORS, wire_bundle_color, wire_find_color, wires_joined)
from .db import (FRAME_CONTENT_DEFAULTS, FRAME_CONTENT_KEYS, FRAME_DEFAULTS, harness_page_numbers,
                 frame_size_px, plug_display_name)

MIME_HARNESS = "application/x-harness-connector"
STATE_KEY = "harness_state"
DOC_VERSION = 3
FRAME_MAX = 20000
USED_COLOR = "#2e7d32"
CONN_BLACK = "#000000"
CONN_RADIUS = 3.5          # 实心圆半径 → 直径 7px（要求 6~8px）
CONN_HIT_TOL = 12.0        # 命中半径（要求 ≥12px）
CONN_FOCUS_COLOR = "#ffd400"   # 连接点被选中：黄色环（悬停仍为蓝环）
# 18：未连接端头的小叉（×）。固定屏幕像素，正交/缩放不改变大小。
OPEN_END_ARM = 4.0             # 叉臂半长 → 总宽 8px，只压住端头不沿线段延伸
OPEN_END_PEN = 1.2
# 15：连接点/锚点的统一容差口径（命中判定、孤立点清理、整条拖动判定共用）
CONNECT_TOL = 3.0
# 15：整条拖动后仍认为端点挂在锚点上的最大偏移；超过即解挂，避免红点漂移。
# 与 CONNECT_TOL 同一口径：≤3px 视为抖动（吸回锚点），>3px 视为已离开（解挂），
# 保证整条拖动始终是刚性平移，不会因为“一端吸回”把线拽成斜线/折线。
ANCHOR_KEEP_TOL = CONNECT_TOL
TEXT_PT = 7.2              # 画布标注基准字号

# 线束图的横向纸张规格，单位 mm。
PAPER_SIZES = {"A3": (420, 297), "A4": (297, 210),
               "A2": (594, 420), "A1": (841, 594)}
CUSTOM_PAPER = "custom"
# 29：图纸文字（“A”工具）的默认样式
TEXT_FONT_DEFAULT = "Microsoft YaHei"
TEXT_SIZE_DEFAULT = 10.0
TEXT_COLOR_DEFAULT = "#000000"
TEXT_WRAP_W = 420.0        # 文字块自动换行宽度（px）
TEXT_PAD = 3.0             # 文字块命中框内边距

# 31：左侧「图纸」列表固定紧凑行距 —— 行高只由字体度量 + 固定内边距决定，
# 普通 / 悬停 / 选中三态完全一致，选中只换背景与文字色。
DRAWING_LIST_NAME = "harnessDrawingList"
DRAWING_ROW_PAD = 2        # 条目上下内边距（px）
DRAWING_ROW_EXTRA = 2      # 行高余量，避免文字贴边
# 41：「原理图的线」列表固定行高 —— 与全局 QSS 的 item 上下 padding 3px*2 对应。
# 首帧和刷新后都用同一公式，禁止由 polish / 视口宽度重新推导行距。


def _drawing_list_qss():
    """图纸列表三态内边距完全相同，避免选中后行高变大。

    Qt 样式表在部分平台/样式下只有在条目处于某个伪状态时才采用
    ``::item`` 的 padding；这里把普通、悬停、选中三态都显式写成同一份
    内边距，选中态只改背景与文字色，不参与行高计算。
    """
    pad = DRAWING_ROW_PAD
    return (
        f"QListWidget#{DRAWING_LIST_NAME}::item {{"
        f" padding: {pad}px 6px; border-radius: 4px; }}"
        f"QListWidget#{DRAWING_LIST_NAME}::item:hover {{"
        f" padding: {pad}px 6px; border-radius: 4px; }}"
        f"QListWidget#{DRAWING_LIST_NAME}::item:selected {{"
        f" padding: {pad}px 6px; border-radius: 4px; }}"
    )


class _FrameLayoutProxy:
    """给 SchematicScene.title_block_layout 提供最小属性，直接复用原理图版式。"""

    def __init__(self, frame_inner, frame_cfg, page_name):
        self.frame_inner = frame_inner
        self.frame_cfg = dict(frame_cfg or {})
        self.page_name = page_name or ""


def _clean_texts(items):
    """图纸文字归一化（读取旧工程 / 外部 JSON 时统一走这里）。"""
    out = []
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "")
        if not text.strip():
            continue
        try:
            x, y = float(raw.get("x") or 0.0), float(raw.get("y") or 0.0)
            size = float(raw.get("size") or TEXT_SIZE_DEFAULT)
        except (TypeError, ValueError):
            continue
        out.append({
            "uid": str(raw.get("uid") or uuid.uuid4().hex),
            "x": x, "y": y, "text": text,
            "font": str(raw.get("font") or TEXT_FONT_DEFAULT),
            "size": max(4.0, min(200.0, size)),
            "color": str(raw.get("color") or TEXT_COLOR_DEFAULT),
            **text_format(raw),
        })
    return out


FRAME_MARGIN = 40
FRAME_INSET = 20      # 与原理图 FRAME_MARGIN 一致：外框与内框之间 20px 刻度带
HANDLE = 12
COMPACT_W = 300        # 表格宽度低于该值时转为紧凑模式（只显示引脚号）
SCALE_MIN = 0.5
SCALE_MAX = 3.0
DESK_COLOR = "#dfe3e8"       # 画布外围（纸张之外）的灰底（导出/兼容用固定值）
PAGE_COLOR = "#ffffff"       # 图纸纸张白底（导出固定白纸）


def desk_color():
    """屏幕画布外围底色：跟随当前主题。"""
    return QColor(theme.canvas(theme.current())["workspace"])


def page_color():
    """屏幕纸面底色：跟随主题；导出时由 export_mode 强制回白纸。"""
    key = theme.current()
    return QColor(theme.canvas(key)["paper" if key in ("black", "lightgray") else "board_paper"])
GRID_STEP = 20               # 网格间距（px，合 5 mm）
GRID_MAJOR = 5               # 每 5 格一条主线
GRID_MINOR_COLOR = "#eceff3"
GRID_MAJOR_COLOR = "#cfd6de"
BUNDLE_COLOR = "#000000"
HIGHLIGHT_COLOR = "#c62828"


def _pin_label(pin):
    return str(pin.get("number") or pin.get("name") or pin.get("id") or "")


def _plug_seq(conn, conns=None):
    """插头序号：优先 plug_no；历史数据为空时按在设备插头列表中的 1 基序号。

    与原理图交叉引用同一口径（型号是零件端插头型号，不能当序号用）。
    """
    conn = conn or {}
    seq = str(conn.get("plug_no") or "").strip()
    if seq:
        return seq
    cid = conn.get("id")
    for i, c in enumerate(conns or []):
        if c is conn or (cid is not None and c.get("id") == cid):
            return str(i + 1)
    return ""


def _seq_key(value):
    """插头序号排序键：纯数字按数值排，其余按文本排。"""
    try:
        return (0, float(value), "")
    except (TypeError, ValueError):
        return (1, 0.0, str(value or ""))


def _connector_title_text(part_name, conn, conns=None):
    """元件名-插头序号（左侧树与卡片标题共用的唯一取名口径）。"""
    plug = _plug_seq(conn, conns) or i18n.tr("插头")
    name = str(part_name or "").strip() or i18n.tr("未命名")
    return f"{name}-{plug}"


def _harness_connector(db, part_id, connector_id):
    part, device = db.get_part_context(part_id)
    if not part or not device:
        return None
    connectors = device.get("connectors") or []
    for connector in connectors:
        if connector.get("id") != connector_id:
            continue
        part_name = part.get("name") or device.get("name") or ""
        if part.get("kind") == "cabinet" and part.get("link_cabinet_id"):
            cabinet = db.get_cabinet(part["link_cabinet_id"])
            if cabinet:
                part_name = cabinet.get("name") or part_name
        title = _connector_title_text(part_name, connector, connectors)
        model = str(connector.get("model_wire") or "").strip()
        if model:
            title = f"{title}（{model}）"
        return title, connector.get("pins") or []
    return None


def _connector_rows(part_id, connector_id, pins, wire_map):
    rows = []
    for index, pin in enumerate(pins):
        key = (part_id, connector_id, pin.get("id"))
        wires = wire_map.get(key, wire_map.get((part_id, None, pin.get("id"))))
        for wire in wires or ({},):
            width = wire.get("width")
            width_text = "—"
            if width not in (None, ""):
                try:
                    width_text = f"{float(width):g}"
                except (TypeError, ValueError):
                    width_text = str(width)
            rows.append([_pin_label(pin) or "—", wire.get("designation") or "—",
                         width_text, wire.get("color_name") or "—", wire.get("color") or "", index])
    return rows


def _segment_length_text(length):
    try:
        number = float(length)
        if number > 0:
            return f"{number:g} mm"
    except (TypeError, ValueError):
        pass
    return "—"


def _fmt_width(value):
    try:
        return f"{float(value):g} px"
    except (TypeError, ValueError):
        return "—"


def _fmt_len_short(value):
    """右侧列表用的紧凑长度，统一以 mm 显示。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if v <= 0:
        return "—"
    return f"{v:.0f}mm"


def _fmt_text(value):
    s = str(value or "").strip()
    return s if s else "—"


# 标准线色名（与原理图调色板一致）：自定义色按 RGB 最近邻归到其中一个
_COLOR_NAME_PALETTE = (
    ("黑", "#000000"), ("白", "#ffffff"), ("红", "#c62828"), ("橙", "#f9a825"),
    ("黄", "#ffff00"), ("绿", "#2e7d32"), ("青", "#0097a7"), ("蓝", "#1565c0"),
    ("紫", "#6a1b9a"), ("粉", "#ec407a"),
)


def _nearest_color_name(hexv):
    """任意 #hex → 中文颜色名（自定义色按最近邻/灰度归名，绝不返回 #hex）。"""
    c = QColor(str(hexv or ""))
    if not c.isValid():
        return ""
    _h, sat, lum, _a = c.getHslF()
    if sat < 0.12:                     # 灰度：按亮度归到白/灰/黑
        if lum >= 0.85:
            return "白"
        if lum <= 0.18:
            return "黑"
        return "灰"
    best, dist = "", None
    for name, ph in _COLOR_NAME_PALETTE:
        p = QColor(ph)
        d = ((c.red() - p.red()) ** 2 + (c.green() - p.green()) ** 2
             + (c.blue() - p.blue()) ** 2)
        if dist is None or d < dist:
            best, dist = name, d
    return best


def _wire_color_label(value):
    """#hex / 颜色名 → 中文颜色名；任何有效颜色都有名字（绝不回退 #hex）。"""
    h = wire_color_hex(value)
    if not h:
        return ""
    name = wire_color_name(h)
    if name and not str(name).startswith("#"):
        return name
    return _nearest_color_name(h)


def _annot_color_label(value):
    """原理图标注颜色（线束实物颜色）→ 表格/Excel 的显示文本。

    规则（用户定）：表格颜色列只能取自原理图导线的 annot_color。
    - 中文名原样保留（“白色”就是“白色”，不归一成“白”）；
    - 标注写成 #hex 时归到颜色名，避免表格出现 hex；
    - 没有标注返回空串，绝不回落到画图颜色。
    """
    s = str(value or "").strip()
    if not s:
        return ""
    if s.startswith("#"):
        return _wire_color_label(s)
    return s


def _legacy_bundle_color():
    """Read the old local preference as a default for new drawings."""
    return wire_color_hex(harness_config.text("bundle_color", ""))


def _default_drawing_color():
    return (wire_color_hex(harness_config.text("drawing_color", ""))
            or _legacy_bundle_color() or BUNDLE_COLOR)


def _segment_colors(bundle, count):
    colors = bundle.get("segment_colors")
    colors = colors if isinstance(colors, list) else []
    return (colors + [""] * max(0, count - len(colors)))[:count]


def _remap_segment_colors(bundle, old_breaks, new_breaks):
    colors = bundle.get("segment_colors")
    if not colors:
        return
    colors = _segment_colors(bundle, len(old_breaks) + 1)
    bounds = [0.0, *new_breaks, 1.0]
    bundle["segment_colors"] = [colors[bisect_right(old_breaks, (start + end) / 2)]
                                for start, end in zip(bounds, bounds[1:])]


def natural_text_key(value):
    """Natural sort key for labels such as W1, W2, W10 and W1/2/10."""
    text = str(value or "")
    chunks = tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in re.split(r"(\d+)", text)
    )
    return chunks, text.casefold()


def _safe_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_pos(value, fallback):
    """把 [x, y] 转成 QPoint；非法值返回 fallback。"""
    try:
        return QPoint(int(float(value[0])), int(float(value[1])))
    except (TypeError, ValueError, IndexError, KeyError):
        return QPoint(fallback.x(), fallback.y())


def _point_line_dist(px, py, a, b, length):
    """点到线段所在直线的垂距。"""
    if length < 0.001:
        return math.hypot(px - a[0], py - a[1])
    dx, dy = float(b[0]) - float(a[0]), float(b[1]) - float(a[1])
    return abs((px - a[0]) * dy - (py - a[1]) * dx) / length


def _offset_polyline(pts, offset):
    """把二维折线沿法线方向平移 offset 像素（用于主/子线共束时的并排多色绘制）。"""
    if abs(offset) < 1e-6 or len(pts) < 2:
        return [tuple(p[:2]) for p in pts]
    coords = [(float(p[0]), float(p[1])) for p in pts]
    normals = []
    for i in range(len(coords) - 1):
        dx = coords[i + 1][0] - coords[i][0]
        dy = coords[i + 1][1] - coords[i][1]
        seg_len = math.hypot(dx, dy)
        if seg_len > 1e-6:
            normals.append((-dy / seg_len, dx / seg_len))
        else:
            normals.append((0.0, 0.0))
    out = []
    for i, (x, y) in enumerate(coords):
        if i == 0:
            nx, ny = normals[0]
            out.append((x + nx * offset, y + ny * offset))
        elif i == len(coords) - 1:
            nx, ny = normals[-1]
            out.append((x + nx * offset, y + ny * offset))
        else:
            n1, n2 = normals[i - 1], normals[i]
            mx, my = n1[0] + n2[0], n1[1] + n2[1]
            mlen = math.hypot(mx, my)
            if mlen < 1e-6:
                nx, ny = n2
                out.append((x + nx * offset, y + ny * offset))
            else:
                mx /= mlen
                my /= mlen
                dot = max(0.35, mx * n2[0] + my * n2[1])
                scale = min(1.8, 1.0 / dot)
                out.append((x + mx * offset * scale, y + my * offset * scale))
    return out


def _segments_overlap(a1, a2, b1, b2, tol=3.0):
    """两条线段是否“共线且区间相交”；首尾相接 / 仅端点相交不算重叠。"""
    ax = float(a2[0]) - float(a1[0])
    ay = float(a2[1]) - float(a1[1])
    alen = math.hypot(ax, ay)
    blen = math.hypot(float(b2[0]) - float(b1[0]), float(b2[1]) - float(b1[1]))
    if alen < 0.5 or blen < 0.5:
        return False
    # 共线：双方端点到对方直线的距离都在容差内（排除平行错位）
    if (_point_line_dist(float(b1[0]), float(b1[1]), a1, a2, alen) > tol
            or _point_line_dist(float(b2[0]), float(b2[1]), a1, a2, alen) > tol
            or _point_line_dist(float(a1[0]), float(a1[1]), b1, b2, blen) > tol
            or _point_line_dist(float(a2[0]), float(a2[1]), b1, b2, blen) > tol):
        return False
    t1 = ((float(b1[0]) - float(a1[0]) * 1.0) * ax
          + (float(b1[1]) - float(a1[1])) * ay) / (alen * alen)
    t2 = ((float(b2[0]) - float(a1[0])) * ax
          + (float(b2[1]) - float(a1[1])) * ay) / (alen * alen)
    lo, hi = min(t1, t2), max(t1, t2)
    overlap_len = (min(1.0, hi) - max(0.0, lo)) * alen
    return overlap_len > tol


def bundle_can_move_whole(bundle, bundles=None, index=None, tol=CONNECT_TOL,
                          ignore_anchors=False):
    """电缆能否整条平移（唯一判定入口）。

    规则（第 15 批修正）：只有**两端都连到东西**（两端都有锚点 / 接点）时才
    锁死；单端锚定或两端都未连接 → 允许整条拖动。
    其它约束：自身存在连接点（break_fracs，几何上已切成独立段）→ False
    （按段操作）；与其它电缆存在交点/共享顶点/端点挂接（分支）→ False，
    避免整条拖动把分支拽散。ignore_anchors=True 只用于端点/折点拖动：
    锚定端不能拖，但未锚定的自由端仍可单独拖动（交叉校验另由拖动路径负责）。
    """
    if not isinstance(bundle, dict):
        return False
    if not ignore_anchors and (bundle.get("anchor_start")
                               and bundle.get("anchor_end")):
        # 两端都锚接 → 整条锁定；只有单端锚定时仍允许整体移动
        return False
    pts = []
    for p in (bundle.get("points") or []):
        try:
            pts.append((float(p[0]), float(p[1])))
        except (TypeError, ValueError, IndexError):
            return False
    if len(pts) < 2:
        return True
    # 23：折点会被 normalize_breaks 自动写成断点；落在顶点上的断点不阻止整条
    # 拖动（几何上仍是一条连续折线），只有中段分支点才必须按段操作。
    cuts = _HarnessCanvas.break_fracs(bundle)
    if cuts:
        cum = [0.0]
        for i in range(len(pts) - 1):
            cum.append(cum[-1] + math.hypot(pts[i + 1][0] - pts[i][0],
                                            pts[i + 1][1] - pts[i][1]))
        total = cum[-1]
        if total <= 1e-6:
            return False
        verts = [v / total for v in cum[1:-1]]
        if any(not any(abs(f - v) <= 0.02 for v in verts) for f in cuts):
            return False
    if not bundles:
        return True
    for j, other in enumerate(bundles):
        if other is bundle or (index is not None and j == index):
            continue
        if not isinstance(other, dict):
            continue
        op = []
        for p in (other.get("points") or []):
            try:
                op.append((float(p[0]), float(p[1])))
            except (TypeError, ValueError, IndexError):
                op = []
                break
        if len(op) < 2:
            continue
        for ep in (pts[0], pts[-1]):
            hit = _nearest_on_polyline(op, QPointF(ep[0], ep[1]))
            if hit is not None and math.hypot(
                    hit[0].x() - ep[0], hit[0].y() - ep[1]) <= tol:
                return False
        for ep in (op[0], op[-1]):
            hit = _nearest_on_polyline(pts, QPointF(ep[0], ep[1]))
            if hit is not None and math.hypot(
                    hit[0].x() - ep[0], hit[0].y() - ep[1]) <= tol:
                return False
        for v in pts:
            if any(math.hypot(v[0] - w[0], v[1] - w[1]) <= tol for w in op):
                return False
    return True


def _bbox_of(pts):
    """折线的包围盒 (minx, miny, maxx, maxy)；无点返回 None。"""
    if not pts:
        return None
    xs = [p.x() for p in pts]
    ys = [p.y() for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _bbox_near(a, b, tol):
    """两个包围盒在 tol 内是否可能相交（用于连通判定的初筛）。"""
    if a is None or b is None:
        return False
    return not (a[2] + tol < b[0] or b[2] + tol < a[0]
                or a[3] + tol < b[1] or b[3] + tol < a[1])


def _wires_touch(a_wire, a_pts, b_wire, b_pts, tol=CONNECT_TOL):
    """两根导线是否有「端点搭在对方路径上」的几何接触（含端点重合）。

    与原理图线束识别 `canvas.wire_bundles` 的几何并查同一口径：读线号/线束时，
    只要一根线的端点搭在另一根线路径上（T 接、追加分支），就按同一根线处理。
    `wires_joined` 对无 `end_conn` 标记的 T 接不算连通（标记在拖动/拆分后常丢失），
    若这里也只看标记，后接入的那段会自成一组、拿不到主线号 —— 线束图便会显示
    别的线号（如 W1），且该段无法按主线号标注长度。
    所有接触点都落在断口上时仍按电气断开处理。
    """
    if len(a_pts) < 2 or len(b_pts) < 2:
        return False
    hits = []
    for pt in (a_pts[0], a_pts[-1]):
        if _dist_to_polyline(b_pts, pt) <= tol:
            hits.append((pt, a_wire, b_wire))
    for pt in (b_pts[0], b_pts[-1]):
        if _dist_to_polyline(a_pts, pt) <= tol:
            hits.append((pt, b_wire, a_wire))
    if not hits:
        return False
    return not all(_wire_at_break(w1, pt) or _wire_at_break(w2, pt)
                   for pt, w1, w2 in hits)


def _nearest_on_polyline(pts, pos):
    """折线上离 pos 最近的点 → (QPointF, 段索引)；无有效段返回 None。"""
    best = None
    for i in range(len(pts) - 1):
        p0, p1 = QPointF(pts[i][0], pts[i][1]), QPointF(pts[i + 1][0], pts[i + 1][1])
        dx, dy = p1.x() - p0.x(), p1.y() - p0.y()
        ln = math.hypot(dx, dy)
        if ln < 0.01:
            continue
        t = max(0.0, min(1.0, ((pos.x() - p0.x()) * dx
                               + (pos.y() - p0.y()) * dy) / (ln * ln)))
        c = QPointF(p0.x() + t * dx, p0.y() + t * dy)
        d = math.hypot(c.x() - pos.x(), c.y() - pos.y())
        if best is None or d < best[0]:
            best = (d, c, i)
    if best is None:
        return None
    return best[1], best[2]


class WireColorLegend(QWidget):
    """查找与线束图共用的线号层级色标。"""

    def __init__(self, *, columns, dark, even_columns=False, parent=None):
        super().__init__(parent)
        self.setObjectName("wireColorLegend")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        grid = QGridLayout(self)
        grid.setContentsMargins(6, 3, 6, 3)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        self._swatches = []
        minimum_width = 0
        for depth in range(len(WIRE_FIND_COLORS)):
            cell = QHBoxLayout()
            cell.setSpacing(4)
            swatch = QFrame(self)
            swatch.setFixedSize(12, 3)
            self._swatches.append(swatch)
            cell.addWidget(swatch)
            if not depth:
                text = i18n.tr("主线")
            elif depth == len(WIRE_FIND_COLORS) - 1:
                text = i18n.trf("{n}级及以上子线", n=depth)
            else:
                text = i18n.trf("{n}级子线", n=depth)
            cell.addWidget(QLabel(text, self))
            cell.addStretch(1)
            grid.addLayout(cell, depth // columns, depth % columns)
            minimum_width = max(minimum_width, cell.minimumSize().width())
        if even_columns:
            for column in range(columns):
                grid.setColumnMinimumWidth(column, minimum_width)
                grid.setColumnStretch(column, 1)
        self.refresh_colors(dark)

    def refresh_colors(self, dark):
        for depth, swatch in enumerate(self._swatches):
            swatch.setStyleSheet(f"background:{wire_find_color(depth, dark=dark).name()};border:none;")


class _HarnessTree(QTreeWidget):
    """可按插头节点拖出的树；拖拽载荷为 part_id + connector_id。"""

    KEY_ROLE = Qt.ItemDataRole.UserRole + 1
    SEARCH_ROLE = Qt.ItemDataRole.UserRole + 2
    PLACED_ROLE = Qt.ItemDataRole.UserRole + 3

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setIndentation(SIDEBAR_INDENT)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        # 41：行高统一由首行决定，避免首帧与刷新后因字体/宽度重算出现行距跳变
        self.setUniformRowHeights(True)
        self._keywords = []
        self._unplaced_only = False
        self._unfiltered_state = None

    def browse_state(self):
        expanded = {item.data(0, self.KEY_ROLE) for item in iter_tree_items(self)
                    if item.childCount() and item.isExpanded()}
        current = self.currentItem()
        top = self.itemAt(0, 0)
        return (expanded, current.data(0, self.KEY_ROLE) if current else None,
                top.data(0, self.KEY_ROLE) if top else None,
                self.verticalScrollBar().value(), self.horizontalScrollBar().value())

    def restore_browse_state(self, state):
        expanded, current, top, vertical, horizontal = state
        items = {item.data(0, self.KEY_ROLE): item for item in iter_tree_items(self)
                 if item.data(0, self.KEY_ROLE) is not None}
        # 先恢复选择。Qt 选择条目时可能自动滚动或打开它的父节点。
        self.setCurrentItem(items.get(current))
        for key, item in items.items():
            if item.childCount():
                item.setExpanded(key in expanded)
        self.doItemsLayout()
        anchor = items.get(top)
        if anchor is not None and not self.visualItemRect(anchor).isEmpty():
            self.scrollToItem(anchor, QAbstractItemView.ScrollHint.PositionAtTop)
        else:
            self.verticalScrollBar().setValue(vertical)
        self.horizontalScrollBar().setValue(horizontal)

    def filter_parts(self, text):
        self._set_filter(text.casefold().split(), self._unplaced_only)

    def set_unplaced_only(self, enabled):
        self._set_filter(self._keywords, enabled)

    def _set_filter(self, keywords, unplaced_only):
        active = bool(keywords) or unplaced_only
        if active and not (self._keywords or self._unplaced_only):
            self._unfiltered_state = self.browse_state()
        self._keywords = keywords
        self._unplaced_only = unplaced_only
        self.apply_filter(reveal=True)
        if not active and self._unfiltered_state is not None:
            self.restore_browse_state(self._unfiltered_state)
            self._unfiltered_state = None

    def apply_filter(self, *, reveal=False):
        """筛选柜名、元件及插头，保留命中条目的上级分组。"""
        active = bool(self._keywords) or self._unplaced_only
        if not active and not reveal:
            return

        def walk(item, parent_text):
            text = " ".join((parent_text, item.text(0), item.data(0, self.SEARCH_ROLE) or "")).casefold()
            if item.childCount():
                children = [walk(item.child(i), text) for i in range(item.childCount())]
                matches = any(children)
            else:
                matches = (not item.isDisabled() and all(word in text for word in self._keywords)
                           and (not self._unplaced_only or item.data(0, self.PLACED_ROLE) is False))
            visible = not active or matches
            item.setHidden(not visible)
            if reveal and active and matches and item.childCount():
                item.setExpanded(True)
            return visible

        for i in range(self.topLevelItemCount()):
            walk(self.topLevelItem(i), "")

    def startDrag(self, supported_actions):
        item = self.currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if not data or data.get("type") != "connector":
            return
        mime = QMimeData()
        mime.setData(MIME_HARNESS, json.dumps(data, ensure_ascii=False).encode("utf-8"))
        mime.setText(str(data.get("label") or ""))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


class _DragBlock(QWidget):
    """可拖动、可拉伸的块；图片块与表格块各自独立拖动，仅受最大间距约束。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.other_block = None
        self.card = None             # 所属 _HarnessCard（由 _HarnessCard 设置）
        self.on_moved = None
        self.on_resized = None
        self.resizable = True
        self.min_size = (80, 40)
        self.selected = False        # 选中态：绘制蓝色虚线边框
        self._press_global = None
        self._defer_card_toggle = False
        self._press_pos = QPoint()
        self._drag_moved = False
        self._pair_drag = False       # Ctrl + 拖动：本卡图片块与表格块联动
        self._resizing = False
        self._dragging_table_anchor = False
        self._rsz_start = QPoint()
        self._rsz_size = None
        self._rsz_geo = None
        self._rsz_corner = "br"
        self._dim = 1.0
        # 20：只保留右下角缩放手柄，用蓝色小方块明确可拖
        self.resize_grip = QWidget(self)
        self.resize_grip.setObjectName("resizeGrip")
        self.resize_grip.setStyleSheet(
            "#resizeGrip{background:#1565c0;border:1px solid #0d47a1;}")
        self.resize_grip.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.resize_grip.hide()
        # 鼠标悬停需要实时更新光标（右下角缩放 / 表格列宽行高）
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def _handle_rects(self):
        """20：只保留右下角缩放手柄。"""
        return {"br": QRect(self.width() - HANDLE, self.height() - HANDLE,
                           HANDLE, HANDLE)}

    def _place_resize_grip(self):
        """把蓝色小方块放到右下角手柄内（视觉 8px，命中区 12px）。"""
        if not self.resizable:
            self.resize_grip.hide()
            return
        self.resize_grip.setGeometry(self.width() - 10, self.height() - 10,
                                     8, 8)
        self.resize_grip.show()
        self.resize_grip.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_resize_grip()

    def _handle_at(self, pos):
        """返回 pos 命中的手柄名（20：仅右下角）。"""
        if not self.resizable:
            return None
        rect = self._handle_rects()["br"]
        return "br" if rect.contains(pos) else None

    def _corner_cursor(self, handle):
        return Qt.CursorShape.SizeFDiagCursor

    def set_dim(self, value):
        """默认块不支持落点提示；表格块重写为绿色覆盖层。"""
        try:
            self._dim = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return

    def dim_opacity(self):
        return float(self._dim)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            canvas = self.card.canvas if self.card is not None else None
            if canvas is not None and canvas.view is not None:
                canvas.view.begin_right_pan(event.globalPosition().toPoint())
                self._right_pan = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton:
            self.raise_()
            corner = self._handle_at(event.position().toPoint())
            if corner:
                self._resizing = True
                self._rsz_corner = corner
                self._rsz_start = event.globalPosition().toPoint()
                self._rsz_geo = QRect(self.geometry())
                self.setCursor(self._corner_cursor(corner))
                event.accept()
                return
            self._press_global = event.globalPosition().toPoint()
            self._press_pos = self.pos()
            self._drag_moved = False
            self._pair_drag = bool(
                event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            canvas = self.card.canvas if self.card is not None else None
            if canvas is not None:
                extend = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self._defer_card_toggle = (
                    self._pair_drag and not extend and self.card in canvas._selected_cards)
                if not self._defer_card_toggle:
                    canvas.select_card(self.card, self._pair_drag, extend)
                # 多选后拖动任一块 = 所有选中块同 Δ 平移
                canvas.begin_group_drag(self)
                # Ctrl + 拖动 = 图片块与表格块联动平移
                if self._pair_drag:
                    canvas.begin_pair_drag(self)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._dragging_table_anchor:
            self.card.canvas.move_table_anchor(QPointF(self.pos()) + event.position())
            event.accept()
            return
        if getattr(self, "_right_pan", False) \
                and event.buttons() & Qt.MouseButton.RightButton:
            canvas = self.card.canvas if self.card is not None else None
            if canvas is not None and canvas.view is not None:
                canvas.view.right_pan_to(event.globalPosition().toPoint())
            event.accept()
            return
        if self._resizing and self._rsz_geo is not None:
            delta = event.globalPosition().toPoint() - self._rsz_start
            geo = self._resize_geometry(self._rsz_corner, delta.x(), delta.y())
            # 图片块同步“显式高度”；表格块的高度由内容/缩放决定
            if hasattr(self, "_explicit_h") and not hasattr(self, "table"):
                self._explicit_h = max(0, int(geo.height()))
            self.setGeometry(geo)
            event.accept()
            return
        if self._press_global is None:
            handle = self._handle_at(event.position().toPoint())
            if handle:
                self.setCursor(self._corner_cursor(handle))
            else:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            super().mouseMoveEvent(event)
            return
        delta = event.globalPosition() - QPointF(self._press_global)
        canvas = self.card.canvas if self.card is not None else None
        if canvas is not None:
            delta = delta / canvas.view_zoom
        delta = delta.toPoint()
        guides = []
        if canvas is not None:
            if canvas.group_drag_active(self):
                origins = canvas._group_origins
            elif canvas.pair_drag_active(self):
                origins = canvas._pair_origins
            else:
                origins = [(self, self._press_pos)]
            delta, guides = canvas.snap_card_wire_drag(origins, delta)
        if canvas is not None and canvas.group_drag_active(self):
            # 多选：所有被选块（含本块）整体平移
            canvas.update_group_drag(delta.x(), delta.y())
        elif canvas is not None and canvas.pair_drag_active(self):
            # Ctrl + 拖动：图片块与表格块一起平移，相对偏移不变，不做 pair 夹取
            canvas.update_pair_drag(delta.x(), delta.y())
        else:
            # 只移动当前块：图片与表格各自独立拖动
            dx, dy = self._clamp_delta(delta.x(), delta.y())
            self.move(self._press_pos + QPoint(dx, dy))
            if canvas is not None:
                # 相对另一块超过“图片与表格最大距离”时夹回上限
                canvas.clamp_pair(self)
                canvas.sync_card_links()
        if canvas is not None:
            canvas.update_drag_guides(self)
            canvas._guides.extend((kind, value) for kind, value, widget, expected in guides
                                  if (widget.pos() - expected).manhattanLength() == 0)
        if abs(delta.x()) > 1 or abs(delta.y()) > 1:
            self._drag_moved = True
        event.accept()

    def _resize_geometry(self, handle, dx, dy):
        """20：只按右下角手柄计算新几何（宽高同时增加）。"""
        geo = QRect(self._rsz_geo)
        w = max(self.min_size[0], geo.width() + dx)
        h = max(self.min_size[1], geo.height() + dy)
        return QRect(geo.x(), geo.y(), w, h)

    def mouseReleaseEvent(self, event):
        if self._dragging_table_anchor and event.button() == Qt.MouseButton.LeftButton:
            self._dragging_table_anchor = False
            self.card.canvas.end_table_anchor_drag()
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton and getattr(self, "_right_pan", False):
            self._right_pan = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            canvas = self.card.canvas if self.card is not None else None
            if canvas is not None and canvas.view is not None:
                canvas.view.end_right_pan()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._resizing:
            self._resizing = False
            self._rsz_geo = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if self.on_resized is not None:
                self.on_resized(self)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._press_global is not None:
            self._press_global = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            canvas = self.card.canvas if self.card is not None else None
            if canvas is not None:
                canvas.end_group_drag()
                canvas.end_pair_drag()
                canvas.clear_guides()
                if self._defer_card_toggle and not self._drag_moved:
                    canvas.select_card(self.card, additive=True)
            self._defer_card_toggle = False
            self._pair_drag = False
            if self._drag_moved and self.on_moved is not None:
                self.on_moved(self)
            self._drag_moved = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        """Ctrl + 滚轮 = 整卡等比缩放（图片、表格、字号、行列一起缩放）。"""
        card = self.card
        canvas = card.canvas if card is not None else None
        if canvas is not None and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                factor = 1.1 if delta > 0 else 1.0 / 1.1
                canvas.card_scale_requested.emit(card, card.scale * factor)
                event.accept()
                return
        super().wheelEvent(event)

    def contextMenuEvent(self, event):
        """线束模式右键不再弹菜单：右键固定为平移视图。"""
        event.accept()

    def mouseDoubleClickEvent(self, event):
        """右键菜单改为双击入口：表格 → 表格样式，Ctrl+双击 → 列数。"""
        card = self.card
        canvas = card.canvas if card is not None else None
        if canvas is not None and event.button() == Qt.MouseButton.LeftButton:
            canvas.select_card(card)
            if self is getattr(card, "table", None):
                if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    canvas.card_columns_requested.emit(card)
                else:
                    canvas.table_style_requested.emit(card)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.selected:
            p = QPainter(self)
            p.setPen(QPen(QColor("#1565c0"), 2.0, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(self.rect().adjusted(1, 1, -1, -1))
            p.end()
        # 20：缩放手柄只保留右下角，由 resize_grip 蓝色小方块呈现

    def _block_bounds(self):
        """块可移动范围：优先纸张内框，其次父控件。"""
        if self.card is not None and self.card.canvas is not None:
            try:
                return self.card.canvas._paper_bounds()
            except RuntimeError:
                pass
        parent = self.parentWidget()
        if parent is None:
            return QRect()
        return QRect(0, 0, parent.width(), parent.height())

    def _clamp_delta(self, dx, dy):
        """以拖动块的中心判断边界；表格尺寸不限制移动距离。"""
        bounds = self._block_bounds()
        if bounds.isNull():
            return dx, dy
        origin = self._press_pos + self.rect().center()
        return (max(bounds.left() - origin.x(), min(bounds.right() - origin.x(), dx)),
                max(bounds.top() - origin.y(), min(bounds.bottom() - origin.y(), dy)))

    def _clamp_bounds(self, pos):
        parent = self.parentWidget()
        if parent is None:
            return pos
        max_x = max(0, parent.width() - self.width())
        max_y = max(0, parent.height() - self.height())
        return QPoint(max(0, min(pos.x(), max_x)), max(0, min(pos.y(), max_y)))


class _PanImage(QWidget):
    """插头图示：鼠标滚轮缩放、右键拖动平移（左键留给外层块整体拖动）。"""

    view_changed = Signal()
    view_edited = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._dark_dxf = QPixmap()
        self.zoom = 1.0
        self.offset = QPointF(0, 0)
        self._panning = False
        self._pan_start = None
        self.setStyleSheet("background: transparent; border: none;")
        self.setToolTip(i18n.tr("滚轮缩放图示，按住右键拖动平移"))
        self.setMouseTracking(True)

    def set_pixmap(self, pm):
        self._pixmap = QPixmap(pm) if pm is not None else QPixmap()
        self.zoom = 1.0
        self.offset = QPointF(0, 0)
        self.update()
        self.view_changed.emit()

    def set_view(self, zoom, offset):
        try:
            zoom = float(zoom)
        except (TypeError, ValueError):
            zoom = 1.0
        self.zoom = max(0.2, min(8.0, zoom))
        try:
            self.offset = QPointF(float(offset[0]), float(offset[1]))
        except (TypeError, ValueError, IndexError, TypeError):
            self.offset = QPointF(0, 0)
        self.update()
        self.view_changed.emit()

    def wheelEvent(self, event):
        if self._pixmap.isNull():
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        self.zoom = max(0.2, min(8.0,
                                 self.zoom * (1.15 if delta > 0 else 1 / 1.15)))
        self.update()
        self.view_changed.emit()
        self.view_edited.emit()
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self._panning = True
            self._pan_start = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        # 左键交给外层块拖动
        event.ignore()

    def mouseMoveEvent(self, event):
        if self._panning and self._pan_start is not None:
            cur = event.position().toPoint()
            self.offset += QPointF(cur - self._pan_start)
            self._pan_start = cur
            self.update()
            self.view_changed.emit()
            event.accept()
            return
        event.ignore()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton and self._panning:
            self._panning = False
            self._pan_start = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.view_edited.emit()
            event.accept()
            return
        event.ignore()

    def image_rect(self):
        base = self._pixmap.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        w, h = base.width() * self.zoom, base.height() * self.zoom
        center = QRectF(self.rect()).center() + self.offset
        return QRectF(center.x() - w / 2.0, center.y() - h / 2.0, w, h)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if not self._pixmap.isNull():
            canvas = self.parentWidget().parentWidget()
            exporting = getattr(canvas, "export_mode", False)
            pixmap = (self._dark_dxf if not exporting and theme.is_dark(theme.current())
                      and not self._dark_dxf.isNull() else self._pixmap)
            p.drawPixmap(self.image_rect(), pixmap, QRectF(pixmap.rect()))
        p.end()


class _CardImage(_DragBlock):
    """透明插头图示块，支持缩放和平移。"""

    def __init__(self, w, h, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("background: transparent; border: none;")
        self.min_size = (40, 26)
        self.has_image = False       # 是否真的导入了插头图示（无图时画 X 占位）
        self._dxf_outline = []
        self.pan = _PanImage(self)
        self.pan.view_changed.connect(self._update_outline)
        self.set_missing()
        self.resize(max(self.min_size[0], int(w)), max(self.min_size[1], int(h)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.pan.setGeometry(5, 5, max(10, self.width() - 10),
                             max(10, self.height() - 10))
        self._update_outline()

    def _outline_rect(self):
        visible = self.pan.image_rect().intersected(QRectF(self.pan.rect()))
        if visible.isEmpty():
            return self.rect().adjusted(1, 1, -1, -1)
        return visible.translated(QPointF(self.pan.pos())).toAlignedRect().adjusted(
            -4, -4, 4, 4).intersected(self.rect().adjusted(1, 1, -1, -1))

    def _handle_rects(self):
        corner = self._outline_rect().bottomRight()
        return {"br": QRect(corner - QPoint(HANDLE - 1, HANDLE - 1), QSize(HANDLE, HANDLE))}

    def _place_resize_grip(self):
        if not hasattr(self, "pan"):
            return
        super()._place_resize_grip()
        corner = self._outline_rect().bottomRight()
        self.resize_grip.move(corner - QPoint(8, 8))

    def _update_outline(self):
        self._place_resize_grip()
        self.update()

    def paintEvent(self, event):
        QWidget.paintEvent(self, event)
        if self.selected and not getattr(self.parentWidget(), "export_mode", False):
            painter = QPainter(self)
            painter.setPen(QPen(QColor("#1565c0"), 2.0, Qt.PenStyle.DashLine))
            painter.drawRect(self._outline_rect())

    def set_image(self, data):
        image = QImage.fromData(bytes(data)) if data else QImage()
        self._dxf_outline = []
        self.pan._dark_dxf = QPixmap()
        if not image.isNull():
            try:
                outline = json.loads(image.text("oc_dxf_outline") or "[]")
                if isinstance(outline, list):
                    self._dxf_outline = [
                        row for row in outline
                        if isinstance(row, list) and len(row) == 4
                        and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in row)
                    ]
            except ValueError:
                pass
            image = image.convertToFormat(QImage.Format.Format_RGBA8888)
            if not self._dxf_outline:
                pixels = image.bits()
                # 旧 DXF 图示和普通图片保留非白色像素。
                for i in range(0, len(pixels), 4):
                    if pixels[i + 3] and min(pixels[i], pixels[i + 1], pixels[i + 2]) >= 248:
                        pixels[i + 3] = 0
            if self._dxf_outline:
                source = image.copy()
                painter = QPainter(image)
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
                painter.fillRect(image.rect(), QColor("#202020"))
                painter.end()
                light = source
                painter = QPainter(light)
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
                painter.fillRect(light.rect(), QColor("#ffffff"))
                painter.end()
                self.pan._dark_dxf = QPixmap.fromImage(light)
            else:
                # 图片提取的黑白/深色线稿插头图：暗色模式下反色为亮白线条，避免黑线隐身在暗色画布上
                dark_img = self._make_dark_lineart(image)
                if dark_img is not None:
                    self.pan._dark_dxf = QPixmap.fromImage(dark_img)
            self.has_image = True
            self.pan.set_pixmap(QPixmap.fromImage(image))
            return
        self.has_image = False
        # 没有导入插头图示 → 画叉占位，界面上一眼可辨
        self.pan.set_pixmap(self._placeholder(i18n.tr("（未导入插头图示）"), cross=True))

    @staticmethod
    def _make_dark_lineart(image):
        """判断去白底后的普通图片是否为深色/黑白线稿；若是则返回 RGB 反色版本供暗色模式显示。"""
        w, h = image.width(), image.height()
        total = w * h
        if total <= 0:
            return None
        pixels = image.constBits()
        step = max(1, total // 4000)
        opaque = 0
        colorful = 0
        dark = 0
        for idx in range(0, total, step):
            o = idx * 4
            r, g, b, a = pixels[o], pixels[o + 1], pixels[o + 2], pixels[o + 3]
            if a < 24:
                continue
            opaque += 1
            if max(r, g, b) - min(r, g, b) > 36:
                colorful += 1
            if (r + g + b) < 450:
                dark += 1
        if opaque == 0:
            return None
        if colorful / opaque <= 0.15 and dark / opaque >= 0.55:
            inv = image.copy()
            inv.invertPixels(QImage.InvertMode.InvertRgb)
            return inv
        return None

    def outline_segments(self):
        """DXF 保留原线段，普通图片沿透明区域边缘提取轮廓。"""
        if not self.has_image:
            return
        rect = self.pan.image_rect().translated(QPointF(self.pos() + self.pan.pos()))
        segments = self._dxf_outline or self._raster_outline()
        for x1, y1, x2, y2 in segments:
            yield (rect.x() + x1 * rect.width(), rect.y() + y1 * rect.height(),
                   rect.x() + x2 * rect.width(), rect.y() + y2 * rect.height())

    def _raster_outline(self):
        raster = self.pan._pixmap.toImage().scaled(
            384, 384, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation).convertToFormat(
                QImage.Format.Format_RGBA8888)
        w, h = raster.width(), raster.height()
        pixels = raster.constBits()
        stride = raster.bytesPerLine()

        def opaque(x, y):
            return 0 <= x < w and 0 <= y < h and pixels[y * stride + x * 4 + 3] >= 64

        for y in range(h + 1):
            for x in range(w):
                if opaque(x, y - 1) != opaque(x, y):
                    yield x / w, y / h, (x + 1) / w, y / h
        for x in range(w + 1):
            for y in range(h):
                if opaque(x - 1, y) != opaque(x, y):
                    yield x / w, y / h, x / w, (y + 1) / h

    def set_missing(self):
        self.has_image = False
        self.pan.set_pixmap(self._placeholder(i18n.tr("（该零部件或插头已删除）")))

    def apply_view(self, zoom, offset):
        self.pan.set_view(zoom, offset)

    def view_state(self):
        return self.pan.zoom, [self.pan.offset.x(), self.pan.offset.y()]

    def _placeholder(self, text, cross=False):
        w = max(60, self.width() - 12)
        h = max(40, self.height() - 12)
        pm = QPixmap(w, h)
        pm.fill(QColor("#ffffff"))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor("#000000"), 1.0))
        p.drawRect(1, 1, w - 3, h - 3)
        box_w, box_h = min(96, w - 20), min(46, h - 30)
        bx, by = (w - box_w) // 2, (h - box_h) // 2 - 8
        p.drawRect(bx, by, box_w, box_h)
        for i in range(6):
            p.drawRect(bx + 8 + i * 14, by + 8, 8, box_h - 16)
        if cross:
            p.setPen(QPen(QColor(HIGHLIGHT_COLOR), 2.0))
            p.drawLine(4, 4, w - 5, h - 5)
            p.drawLine(w - 5, 4, 4, h - 5)
            p.setPen(QColor("#000000"))
        p.drawText(pm.rect().adjusted(0, 0, 0, -8),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, text)
        p.end()
        return pm


class _CardGridHeader(QHeaderView):
    def paintEvent(self, event):
        super().paintEvent(event)
        viewport = self.viewport()
        painter = QPainter(viewport)
        ink = self.palette().color(QPalette.ColorRole.WindowText)
        painter.fillRect(0, 0, viewport.width(), 1, ink)
        for first in range(0, self.count(), _CardGridTable.STRIDE):
            last = first + _CardGridTable.GROUP - 1
            left = self.sectionViewportPosition(first)
            right = self.sectionViewportPosition(last) + self.sectionSize(last)
            painter.fillRect(left, viewport.height() - 1, right - left, 1, ink)
        self.paint_column_dividers(painter, viewport.height())
        painter.end()

    def paint_column_dividers(self, painter, height):
        ink = self.palette().color(QPalette.ColorRole.WindowText)
        for col in range(1, self.count()):
            # 给间距两侧分别画边线，空白列本身不画网格。
            x = self.sectionViewportPosition(col) - int(col % _CardGridTable.STRIDE != 0)
            painter.fillRect(x, 0, 1, height, ink)


class _CardGridTable(QTableWidget):
    """引脚表的表头和正文共用列分隔坐标，外框由卡片绘制。"""

    GROUP = 4
    STRIDE = GROUP + 1
    GROUP_GAP = 8
    GROUP_ALT_COLOR = "#eef3f8"

    def __init__(self, rows, cols, parent=None):
        super().__init__(rows, cols, parent)
        self.setHorizontalHeader(_CardGridHeader(Qt.Orientation.Horizontal, self))
        self.setAlternatingRowColors(False)
        self.setShowGrid(False)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self.viewport())
        ink = self.palette().color(QPalette.ColorRole.WindowText)
        # 外边缘交给表格块的边框绘制，只画内部网格。
        self.horizontalHeader().paint_column_dividers(painter, self.viewport().height())
        for row in range(1, self.rowCount()):
            y = self.rowViewportPosition(row) - 1
            for col in range(0, self.columnCount(), self.STRIDE):
                above, below = self.item(row - 1, col), self.item(row, col)
                x = self.columnViewportPosition(col)
                if above is not None and below is not None:
                    pin = below.data(Qt.ItemDataRole.UserRole)
                    if pin is not None and pin == above.data(Qt.ItemDataRole.UserRole):
                        x += self.columnWidth(col)
                right = col + self.GROUP - 1
                edge = self.columnViewportPosition(right) + self.columnWidth(right)
                painter.fillRect(x, y, edge - x, 1, ink)
        painter.end()


class _DropHint(QWidget):
    """表格落点提示：绿色 30% 透明填充 + 绿色描边，覆盖在表格上。

    不改变表格本身的透明度；隐藏时完全不存在（不占鼠标事件）。
    """

    FILL_ALPHA = 77          # 0.3 × 255
    BORDER_COLOR = "#2e7d32"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setVisible(False)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        fill = QColor(self.BORDER_COLOR)
        fill.setAlpha(self.FILL_ALPHA)
        p.fillRect(self.rect(), fill)
        p.setPen(QPen(QColor(self.BORDER_COLOR), 2.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(self.rect().adjusted(1, 1, -2, -2))
        p.end()


class _CardTable(_DragBlock):
    """引脚线号表块：标题行 + 表头行 + 数据行，整体就是一个 QTableWidget。

    标题、表头和正文使用「表格样式」设置的固定字号。
    拖列分隔线只影响相邻两列，不镜像到其它字段组。
    """

    HEADERS = ("引脚号", "线号", "线径", "颜色")
    WIRE_NUMBER_COLUMN = 1
    FIELD_COUNT = _CardGridTable.GROUP
    DEFAULT_COL_WIDTHS = (40, 76, 52, 46)
    TITLE_H = 26

    def __init__(self, width, cols, height=0, parent=None,
                 col_widths=None, row_h=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("QWidget{background:#ffffff;border:1px solid #000000;}")
        self._cols = max(1, int(cols))
        # 高度是否为用户显式设定：是 → 行高按总高等分；否 → 按内容自动
        try:
            self._explicit_h = max(0, int(height or 0))
        except (TypeError, ValueError):
            self._explicit_h = 0
        self._height_fixed = bool(self._explicit_h)
        self._needed_h = 60
        self._min_fit_h = 60
        self._table_h = 40
        self._head_h = 16
        self._row_min = 12
        self._title_h = 20
        self._title = ""
        self._rows = []
        self._compact = False
        self._folded = False
        self._rebuilding = False
        self._geom_guard = False
        self._base_w = max(1.0, float(width))
        self._base_h = max(0.0, float(height)) if height else 0.0
        self._sync_guard = False
        self.min_size = (160, 50)
        # 每张卡片独立的列宽（实际像素，按列保存，可跨多组）；未保存时用全局比例
        try:
            raw = [int(v) for v in (col_widths or []) if int(v) > 0]
        except (TypeError, ValueError):
            raw = []
        self._saved_px = raw
        style = harness_config.table_style()
        if len(raw) >= self.FIELD_COUNT:
            self._col_weights = raw
        elif style.get("col_widths"):
            self._col_weights = [float(v) for v in style["col_widths"]]
        else:
            self._col_weights = harness_config.ratio_widths(style["ratio"])
        self._col_px = []           # 当前实际列宽（长度 = 列总数）
        self._min_col_widths = self.DEFAULT_COL_WIDTHS
        self._row_h = 0             # 保留字段：行高由总高/字体决定
        self.on_layout_changed = None      # 列宽 / 行高拖动后通知窗口存盘
        self.on_style_requested = None
        self._col_drag = None              # (列索引, 按下全局 x, 左列宽, 右列宽)
        self._row_drag = None              # (按下全局 y, 起始行高)
        # 卡片顶部标题栏：元件名称 · 零件名称 · 插头型号（过长中间省略）
        self.title_label = QLabel(self)
        self.title_label.setStyleSheet(
            "QLabel{background:#ffffff;color:#000000;border:none;"
            "padding-left:4px;font-weight:bold;}")
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.table = _CardGridTable(0, self.FIELD_COUNT, self)
        self.table.setProperty("drawingLanguageHeaders", True)
        self.table.setFrameShape(QFrame.Shape.NoFrame)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setVisible(True)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().setSectionsClickable(False)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        # 表格只用于展示，鼠标事件交给外层块处理（拖动/缩放/列宽行高拖动）
        self.table.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setMinimumSectionSize(6)
        self.table.setIconSize(QSize(8, 8))
        self.table.verticalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Interactive)
        self.table.verticalHeader().setMinimumSectionSize(4)
        # 落点提示覆盖层：绿色描边 + 30% 绿色填充，表格本身保持原样可见
        self.drop_hint = _DropHint(self)
        self.resize(max(self.min_size[0], int(width)),
                    max(self.min_size[1], self._explicit_h)
                    if self._explicit_h else self._needed_h)
        # 41：先完成 polish（应用全局 QSS 的字体/内边距）再首次构建，
        # 首帧就用最终度量，不再依赖显示后的延迟重建。
        self.ensurePolished()
        self.table.ensurePolished()
        self.table.horizontalHeader().ensurePolished()
        self._rebuild()

    def showEvent(self, event):
        """显示后仅在 polish 真的改了字号时补一次重建。

        首帧已按最终字号构建（见 __init__ 的 ensurePolished），这里的检查
        通常直接返回，不会产生“显示后一次性跳变”。
        """
        super().showEvent(event)
        QTimer.singleShot(0, self, self._rebuild_after_polish)

    def _rebuild_after_polish(self):
        if self._rebuilding:
            return
        body = float(getattr(self, "_body_pt", 0.0) or 0.0)
        head = float(getattr(self, "_head_pt", 0.0) or 0.0)
        cur_body = self.table.font().pointSizeF()
        cur_head = self.table.horizontalHeader().font().pointSizeF()
        body_ok = body <= 0 or abs(cur_body - body) < 0.01
        head_ok = head <= 0 or abs(cur_head - head) < 0.01
        if body_ok and head_ok:
            return
        self._rebuild()

    def refresh_theme(self):
        style = harness_config.table_style()
        self._apply_stylesheet(max(6.0, float(style["body_pt"])),
                               max(6.0, float(style["head_pt"])))

    def _apply_stylesheet(self, body_pt, head_pt):
        """设置表头背景和字号，边线由表头和表格的绘制方法统一定位。"""
        dark = self.parentWidget() is not None and not getattr(
            self.parentWidget(), "export_mode", False) and theme.is_dark(theme.current())
        ink = "#e8e8e8" if dark else "#000000"
        paper = "transparent" if dark else "#ffffff"
        self.setStyleSheet(f"QWidget{{background:{paper};border:1px solid {ink};}}")
        self.title_label.setStyleSheet(
            f"QLabel{{background:{paper};color:{ink};border:none;"
            "padding-left:4px;font-weight:bold;}")
        self.table.setStyleSheet(
            f"QTableWidget{{background:{paper};color:{ink};border:none;font-size:{body_pt:.2f}pt;}}"
            f"QTableWidget::item{{background:{paper};color:{ink};padding:1px 2px;}}")
        header = self.table.horizontalHeader()
        header.setStyleSheet(
            f"QHeaderView{{background:transparent;border:none;}}"
            f"QHeaderView::section{{background:transparent;color:{ink};"
            f"border:none;padding:0 2px;font-size:{head_pt:.2f}pt;}}")
        for widget in (self.table, header):
            palette = widget.palette()
            palette.setColor(QPalette.ColorRole.WindowText, QColor(ink))
            widget.setPalette(palette)
            widget.viewport().setAutoFillBackground(widget is self.table and not dark)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._geom_guard or self._rebuilding:
            self._layout_children()
            return
        self._relayout()

    # ---------- 列宽 / 行高拖动（表格本身鼠标穿透，由块级事件统一处理） ----------
    def _header_band(self):
        head = self.table.horizontalHeader()
        top = self.TITLE_H + self.table.y()
        return top, top + head.height()

    def _column_boundary_at(self, pos):
        """表头带内、距列边界 4px 以内 → 返回列索引（1..N-1），否则 None。"""
        top, bottom = self._header_band()
        if not (top <= pos.y() <= bottom + 2):
            return None
        if pos.x() < self.table.x() or pos.x() > self.table.x() + self.table.width():
            return None
        hx = pos.x() - self.table.x()
        header = self.table.horizontalHeader()
        best = None
        for i in range(1, self._field_columns()):
            if i % self.FIELD_COUNT == 0:
                continue
            d = abs(hx - header.sectionViewportPosition(self._visual_column(i)))
            if d <= 5 and (best is None or d < best[0]):
                best = (d, i)
        return None if best is None else best[1]

    def _row_boundary_at(self, pos):
        """表格左侧 24px 内、距行边界 3px 以内 → 返回行索引，否则 None。"""
        tx = self.table.x()
        ty = self.table.y()
        head_h = self.table.horizontalHeader().height()
        if pos.x() < tx or pos.x() > tx + 24:
            return None
        if pos.y() < ty or pos.y() > ty + self.table.height():
            return None
        hy = pos.y() - ty - head_h
        rows = self.table.rowCount()
        best = None
        for r in range(rows + 1):
            if r < rows:
                y = self.table.rowViewportPosition(r)
            else:
                y = (self.table.rowViewportPosition(rows - 1)
                     + self.table.rowHeight(rows - 1))
            d = abs(hy - y)
            if d <= 3 and (best is None or d < best[0]):
                best = (d, r)
        return None if best is None else best[1]

    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton:
            if self._handle_at(pos):
                self._saved_px = self.layout_state()[0]
                super().mousePressEvent(event)
                return
            canvas = self.card.canvas if self.card is not None else None
            if canvas is not None and canvas.begin_table_anchor_drag(
                    QPointF(self.pos()) + event.position(), table=self):
                self._dragging_table_anchor = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
            idx = self._column_boundary_at(pos)
            if idx is not None:
                # 只记录被拖分隔线两侧的两列，拖动时只在这两列之间重新分配
                a = self.table.columnWidth(self._visual_column(idx - 1))
                b = self.table.columnWidth(self._visual_column(idx))
                self._col_drag = (idx, event.globalPosition().toPoint().x(), a, b)
                self.setCursor(Qt.CursorShape.SplitHCursor)
                event.accept()
                return
            ridx = self._row_boundary_at(pos)
            if ridx is not None and self.table.rowCount():
                r = min(ridx, self.table.rowCount() - 1)
                self._row_drag = (event.globalPosition().toPoint().y(),
                                  self.table.rowHeight(r))
                self.setCursor(Qt.CursorShape.SplitVCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resizing or self._dragging_table_anchor:
            super().mouseMoveEvent(event)
            return
        if self._col_drag is not None:
            idx, gx, a0, b0 = self._col_drag
            delta = event.globalPosition().toPoint().x() - gx
            mins = self._min_col_widths
            min_a = mins[(idx - 1) % self.FIELD_COUNT]
            min_b = mins[idx % self.FIELD_COUNT]
            total = a0 + b0
            a = max(min_a, min(total - min_b, a0 + delta))
            b = total - a
            left, right = self._visual_column(idx - 1), self._visual_column(idx)
            if a != self.table.columnWidth(left) or b != self.table.columnWidth(right):
                self._col_px[idx - 1] = a
                self._col_px[idx] = b
                self._rebuilding = True
                try:
                    self.table.setColumnWidth(left, a)
                    self.table.setColumnWidth(right, b)
                finally:
                    self._rebuilding = False
                self._notify_layout()
                QToolTip.showText(event.globalPosition().toPoint(),
                                  self._col_pct_text(idx - 1, idx))
            event.accept()
            return
        if self._row_drag is not None:
            gy, h0 = self._row_drag
            delta = event.globalPosition().toPoint().y() - gy
            rows = max(1, self.table.rowCount())
            new_h = max(self._row_min, h0 + delta)
            self._height_fixed = True
            self._explicit_h = new_h
            self.resize(self.width(),
                        self.TITLE_H + self._head_h + new_h * rows + 1)
            self._relayout()
            self._notify_layout()
            event.accept()
            return
        if self._press_global is not None:
            super().mouseMoveEvent(event)
            return
        pos = event.position().toPoint()
        if self._column_boundary_at(pos) is not None:
            self.setCursor(Qt.CursorShape.SplitHCursor)
            event.accept()
            return
        if self._row_boundary_at(pos) is not None:
            self.setCursor(Qt.CursorShape.SplitVCursor)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._col_drag is not None or self._row_drag is not None:
            self._col_drag = None
            self._row_drag = None
            QToolTip.hideText()
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._notify_layout()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def col_pct(self):
        """逐列百分比（总和恒为 100）。"""
        widths = self.layout_state()[0]
        total = max(1, sum(widths))
        return [100.0 * w / total for w in widths]

    def _col_pct_text(self, i=None, j=None):
        pcts = self.col_pct()
        if i is None:
            return " · ".join(f"列 {k + 1}: {p:.1f}%" for k, p in enumerate(pcts))
        if j is None:
            return f"列 {i + 1}: {pcts[i]:.1f}%"
        return (f"列 {i + 1}: {pcts[i]:.1f}% · "
                f"列 {j + 1}: {pcts[j]:.1f}%")

    def _notify_layout(self):
        # 用户拖动后的列宽即视为该表最新的“已保存”宽度，字号/列数重排时不再回弹
        if len(self._col_px) == self._field_columns():
            self._saved_px = [int(v) for v in self._col_px]
        if callable(self.on_layout_changed):
            self.on_layout_changed(self)

    def layout_state(self):
        """返回可持久化的 (列宽像素列表, 行高基准值)。"""
        count = self._field_columns()
        if len(self._col_px) != count:
            self._col_px = [self.table.columnWidth(self._visual_column(c)) for c in range(count)]
        return list(self._col_px), 0

    # ---------- 尺寸 / 样式 ----------
    def set_base_size(self, width, height):
        """记录设计基准尺寸（整卡缩放时用于换算），字号不受影响。"""
        try:
            self._base_w = max(1.0, float(width or 0))
            self._base_h = max(0.0, float(height or 0))
        except (TypeError, ValueError):
            return

    def effective_scale(self):
        """实际宽度相对基准宽度的比例（仅用于整卡缩放记忆）。"""
        return max(0.1, min(3.0, self.width() / max(1e-6, self._base_w)))

    def _sync_scale_from_size(self):
        """兼容旧调用：字号固定，不再按尺寸推导。"""

    def set_display_size(self, width, height):
        """按实际显示尺寸重排（height=0 表示按内容）。"""
        try:
            width = int(width)
            height = int(height)
        except (TypeError, ValueError):
            return
        self._explicit_h = max(0, height)
        self._height_fixed = height > 0
        self.resize(max(self.min_size[0], width),
                    max(self.min_size[1], height) if height
                    else max(self.min_size[1], self._needed_h))
        self._rebuild()

    def set_global_geometry(self, base_w, base_h, card_scale):
        """表格样式对话框里显式改宽高：已有表格按新值重排。"""
        try:
            self._base_w = max(1.0, float(base_w or 0))
            self._base_h = max(0.0, float(base_h or 0))
            scale = max(0.1, min(3.0, float(card_scale or 1.0)))
        except (TypeError, ValueError):
            return
        self._explicit_h = (int(round(self._base_h * scale))
                            if self._base_h > 0 else 0)
        self._height_fixed = self._explicit_h > 0
        w = max(self.min_size[0], int(round(self._base_w * scale)))
        self.resize(w, max(self._min_total_h(),
                           self._explicit_h or self._needed_h))
        self._rebuild()

    def _resize_geometry(self, handle, dx, dy):
        """右下角手柄调整宽高，保留表头和全部数据行。"""
        geo = QRect(self._rsz_geo)
        w = max(self._min_width(), int(geo.width() + dx))
        h = max(self._min_total_h(), int(geo.height() + dy))
        self._height_fixed = True
        self._explicit_h = h
        return QRect(geo.x(), geo.y(), w, h)

    def _layout_children(self):
        """表格控件铺满块内除标题栏与 1px 边框外的全部区域（无额外留白）。"""
        self.title_label.setGeometry(4, 1, max(10, self.width() - 8),
                                     max(10, self.TITLE_H - 1))
        self.table.setGeometry(1, self.TITLE_H, max(10, self.width() - 2),
                               max(10, self._table_h))
        self.title_label.raise_()
        if hasattr(self, "drop_hint"):
            self.drop_hint.setGeometry(self.table.geometry())
            self.drop_hint.raise_()
        if hasattr(self, "resize_grip"):
            self._place_resize_grip()

    def set_dim(self, value):
        """落点提示：显示绿色 30% 覆盖层，不改变表格自身透明度。"""
        try:
            v = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return
        self._dim = v
        self.drop_hint.setGeometry(self.table.geometry())
        self.drop_hint.setVisible(v < 0.999)
        if v < 0.999:
            self.drop_hint.raise_()

    def dim_opacity(self):
        return float(self._dim)

    def apply_table_style(self, style, *, columns=None, apply_widths=True, fit_widths=False):
        """应用全局表格样式，可同时修改本表的列组数。"""
        widths = self.layout_state()[0]
        changed_groups = columns is not None and columns != self._cols
        if columns is not None:
            self._cols = max(1, int(columns))
        style = style or harness_config.table_style()
        cw = [float(v) for v in (style.get("col_widths") or []) if float(v) > 0]
        if cw:
            self._col_weights = cw
        else:
            try:
                self._col_weights = harness_config.ratio_widths(style.get("ratio"))
            except (TypeError, ValueError):
                pass
        self._saved_px = [] if apply_widths else widths
        self._col_px = []
        self._rebuild(fit_widths=fit_widths, previous_widths=widths if changed_groups else None)

    def _elide_title(self):
        """标题过长时中间省略，完整文本进 tooltip。"""
        fm = self.title_label.fontMetrics()
        title = drawing_languages.display(self.parentWidget(), "harness", self._title,
                                          connector_title=True)
        self.title_label.setText(
            fm.elidedText(title, Qt.TextElideMode.ElideMiddle,
                          max(10, self.title_label.width())))
        self.title_label.setToolTip(title)

    def update_data(self, title, rows):
        """标题栏 = 元件名称 · 零件名称 · 插头型号。"""
        self._title = str(title or "").strip() or i18n.tr("插头")
        self._rows = [list(r) for r in (rows or [])]
        self._elide_title()
        self._rebuild()

    def set_columns(self, cols):
        """“表格列数”变更后，已放置的插头表格跟着重排。"""
        cols = max(1, int(cols))
        if cols == self._cols:
            return
        widths = self.layout_state()[0]
        self._cols = cols
        self._saved_px = widths
        self._rebuild(previous_widths=widths)

    def set_explicit_size(self, width, height):
        """按表格宽 / 高重排；height=0 表示按行数自动展开。"""
        try:
            self._explicit_h = max(0, int(height or 0))
            width = max(self._min_width(), int(width))
        except (TypeError, ValueError):
            return
        self._height_fixed = self._explicit_h > 0
        self.resize(width, max(self._min_total_h(), self._explicit_h))
        self._rebuild()

    def adopt_size(self):
        """拖动结束：把当前宽高记为该表的显式尺寸，保存后不回弹。"""
        self._explicit_h = max(0, int(self.height()))
        self._height_fixed = True
        self._base_h = float(self._explicit_h)
        self._relayout()
        self._notify_layout()

    def set_missing(self):
        self._title = i18n.tr("（该零部件或插头已删除）")
        self._rows = []
        self._elide_title()
        self._rebuild()

    def set_compact(self, compact):
        """保留接口：固定四列字段，不做紧凑折叠。"""
        self._compact = bool(compact)

    def set_folded(self, folded):
        """折叠/展开已移除：卡片始终展开显示。"""
        self._folded = False
        self.table.setVisible(True)
        self._layout_children()

    def is_folded(self):
        return self._folded

    def set_group_width(self, width):
        """整体缩放时由卡片调用：只改宽度，高度由总高/行数决定。"""
        width = max(self.min_size[0], int(width))
        if width == self.width():
            return
        self.resize(width, self.height())

    @staticmethod
    def column_counts(n, cols):
        """按列均衡分配 N 个引脚：C 列，前 C-1 列 ceil(N/C) 行，最后一列吃余数。

        返回每列行数列表；总和恒等于 N，顺序为列优先（第 1 列从上到下，再第 2 列…）。
        """
        if n <= 0:
            return [0]
        cols = max(1, min(int(cols), n))
        if cols == 1:
            return [n]
        per = math.ceil(n / cols)
        used = max(1, math.ceil(n / per))
        if used == 1:
            return [n]
        return [per] * (used - 1) + [n - per * (used - 1)]

    @staticmethod
    def _width_text(row):
        """线径列：有值显示数值，缺失显示“—”。"""
        val = row[2] if len(row) > 2 else None
        try:
            return f"{float(val):g}" if val not in (None, "") else "—"
        except (TypeError, ValueError):
            return str(val) if str(val or "").strip() else "—"

    def _field_item(self, row, field):
        """按 序号/线号/线径/颜色 生成单元格（26：颜色只写文字，不画色块）。"""
        values = [str(row[0] if len(row) > 0 else "").strip() or "—",
                  str(row[1] if len(row) > 1 else "").strip() or "—",
                  self._width_text(row),
                  str(row[3] if len(row) > 3 else "").strip() or "—"]
        text = values[field]
        if field not in (0, self.WIRE_NUMBER_COLUMN):
            text = drawing_languages.display(self.parentWidget(), "harness", text)
        item = QTableWidgetItem(text)
        item.setToolTip(" · ".join(v for v in values if v and v != "—"))
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        return item

    # ---------- 几何 / 列宽（随卡片保存，不写全局设置） ----------
    def _group_count(self):
        return (self.table.columnCount() + 1) // _CardGridTable.STRIDE

    def _field_columns(self):
        return self._group_count() * self.FIELD_COUNT

    def _visual_column(self, field_column):
        return field_column + field_column // self.FIELD_COUNT

    def _gap_width(self):
        return max(0, self._group_count() - 1) * _CardGridTable.GROUP_GAP

    def _min_width(self):
        return max(80, sum(self._min_col_widths) * self._group_count() + self._gap_width() + 2)

    def _min_total_h(self):
        rows = max(1, self.table.rowCount())
        return self.TITLE_H + self._head_h + self._row_min * rows + 1

    def _measure(self):
        """按表格样式的固定字号计算表头、行高和标题。"""
        style = harness_config.table_style()
        body_pt = max(6.0, float(style["body_pt"]))
        head_pt = max(6.0, float(style["head_pt"]))
        font = QFont(self.table.font())
        font.setPointSizeF(body_pt)
        self.table.setFont(font)
        head_font = QFont(self.table.horizontalHeader().font())
        head_font.setPointSizeF(head_pt)
        self.table.horizontalHeader().setFont(head_font)
        self._apply_stylesheet(body_pt, head_pt)
        self._body_pt = body_pt
        self._head_pt = head_pt
        title_font = QFont(self.title_label.font())
        title_font.setPointSizeF(head_pt)
        title_font.setBold(True)
        self.title_label.setFont(title_font)
        fm_head = QFontMetricsF(head_font)
        fm_body = QFontMetricsF(font)
        fm_title = QFontMetricsF(title_font)
        # 表头行高独立计算；行高 = 字高 + 4px（上下 padding + 2px 余量）
        self._head_h = max(14, int(round(fm_head.height())) + 4)
        self._row_min = max(8, int(round(fm_body.height())) + 4)
        self._title_h = max(16, int(round(fm_title.height())) + 4)
        self.TITLE_H = self._title_h + 2

    def _initial_col_px(self, avail, mins):
        """按比例分配整表宽度，先固定触及最小宽度的列。"""
        basis = self._saved_px or self._col_weights
        weights = [basis[i % len(basis)] for i in range(len(mins))]
        active = list(range(len(mins)))
        widths = list(mins)
        while active:
            unit = avail / sum(weights[i] for i in active)
            clamped = [i for i in active if weights[i] * unit < mins[i]]
            if not clamped:
                position = 0.0
                for i in active:
                    left = round(position)
                    position += weights[i] * unit
                    widths[i] = round(position) - left
                break
            avail -= sum(mins[i] for i in clamped)
            active = [i for i in active if i not in clamped]
        return widths

    def _apply_col_widths(self):
        mins = list(self._min_col_widths) * self._group_count()
        avail = self.width() - self._gap_width() - 2
        if (len(self._col_px) != len(mins) or sum(self._col_px) != avail
                or any(w < m for w, m in zip(self._col_px, mins))):
            self._col_px = self._initial_col_px(avail, mins)
        self._rebuilding = True
        try:
            for c, width in enumerate(self._col_px):
                self.table.setColumnWidth(self._visual_column(c), width)
            for gap in range(self.FIELD_COUNT, self.table.columnCount(), _CardGridTable.STRIDE):
                self.table.setColumnWidth(gap, _CardGridTable.GROUP_GAP)
        finally:
            self._rebuilding = False

    def _relayout(self):
        """按当前块宽高重排行高、表格高度、列宽；高度不足时自动回弹增高。"""
        if self._rebuilding or self._geom_guard:
            return
        self._geom_guard = True
        try:
            rows = max(1, self.table.rowCount())
            min_h = self._min_total_h()
            w = max(self._min_width(), self.width())
            h = max(min_h, self.height())
            if self._height_fixed and h > min_h:
                avail = h - self.TITLE_H - self._head_h - 1
                base = avail // rows
                rem = avail - base * rows
                heights = [base + (1 if i < rem else 0) for i in range(rows)]
            else:
                if not self._height_fixed:
                    h = min_h
                heights = [self._row_min] * rows
            self._rebuilding = True
            try:
                for r in range(rows):
                    self.table.setRowHeight(r, max(self._row_min, heights[r]))
                self._table_h = self._head_h + sum(
                    self.table.rowHeight(r) for r in range(rows))
            finally:
                self._rebuilding = False
            need = self.TITLE_H + self._table_h + 1
            if not self._height_fixed:
                h = need
            else:
                h = max(h, need)
            self._needed_h = need
            self.min_size = (self._min_width(), min_h)
            if w != self.width() or h != self.height():
                self.resize(w, h)
            self._layout_children()
            self._elide_title()
            self._apply_col_widths()
        finally:
            self._geom_guard = False

    def _rebuild(self, *, fit_widths=False, previous_widths=None):
        old_rows = self.table.rowCount()
        old_body_h = self._table_h - self._head_h
        self._rebuilding = True
        try:
            t = self.table
            pins = {}
            for index, row in enumerate(self._rows):
                pins.setdefault(row[5] if len(row) > 5 else index, []).append(row)
            pin_rows = list(pins.items())
            t.clearSpans()
            t.clearContents()
            counts = self.column_counts(len(pin_rows), self._cols)
            groups = len(counts)
            columns = []
            start = 0
            for count in counts:
                columns.append(pin_rows[start:start + count])
                start += count
            data_rows = max(sum(len(rows) for _, rows in column) for column in columns)
            t.setColumnCount(groups * _CardGridTable.STRIDE - 1)
            t.setRowCount(max(1, data_rows))
            self._measure()
            t.horizontalHeader().setFixedHeight(self._head_h)
            headers = [i18n.tr(text) if field == self.WIRE_NUMBER_COLUMN
                       else drawing_languages.display(self.parentWidget(), "harness", text)
                       for field, text in enumerate(self.HEADERS)]
            t.setHorizontalHeaderLabels((headers + [""]) * (groups - 1) + headers)
            # 保持紧凑的列宽下限，不因后续标注了较长线号（如 GND/2/3/10）或切换 DPI 就强制撑大用户已排好版的表格宽度
            mins = [16] * self.FIELD_COUNT
            for c, column in enumerate(columns):
                r = 0
                for pin_index, wires in column:
                    first_col = c * _CardGridTable.STRIDE
                    if len(wires) > 1:
                        t.setSpan(r, first_col, len(wires), 1)
                    for row in wires:
                        for f in range(self.FIELD_COUNT):
                            item = self._field_item(row, f)
                            if f == 0:
                                item.setData(Qt.ItemDataRole.UserRole, pin_index)
                            t.setItem(r, first_col + f, item)
                        r += 1
            alt = QColor(_CardGridTable.GROUP_ALT_COLOR)
            for r in range(t.rowCount()):
                for c in range(t.columnCount()):
                    if c % _CardGridTable.STRIDE == self.FIELD_COUNT:
                        continue
                    item = t.item(r, c)
                    if item is None:
                        item = QTableWidgetItem("")
                        t.setItem(r, c, item)
                    if (c // _CardGridTable.STRIDE) % 2 == 1:
                        item.setBackground(alt)
            self._min_col_widths = mins
        finally:
            self._rebuilding = False
        self._col_px = []       # 列数可能变化，重新按比例铺满
        width = self.width()
        height = self.height()
        count = self._field_columns()
        if previous_widths and len(previous_widths) != count:
            widths = list(previous_widths[:count])
            first_group = previous_widths[:self.FIELD_COUNT]
            while len(widths) < count:
                widths.extend(first_group)
            width = sum(widths) + self._gap_width() + 2
            if not fit_widths:
                self._saved_px = widths
            if self._height_fixed and old_rows:
                # 只重排数据行，标题和表头各保留一行。多根线占用的行数也计入新高度。
                rows = t.rowCount()
                body_h = max(self._row_min * rows, round(old_body_h * rows / old_rows))
                height = self.TITLE_H + self._head_h + body_h + 1
                self._explicit_h = height
        if width != self.width() or height != self.height():
            self.resize(width, height)
        self._relayout()


class _HarnessCard:
    """一对块（图片 + 表格）+ 缩放 / 折叠状态。

    持久化的是最终尺寸；scale 用于界面回显与整体缩放，基准尺寸 = 最终尺寸 / scale。
    """

    def __init__(self, part_id, connector_id, image_block, table_block,
                 canvas=None, scale=1.0):
        self.part_id = part_id
        self.connector_id = connector_id
        self.canvas = canvas
        self.image = image_block
        self.table = table_block
        image_block.card = self
        table_block.card = self
        image_block.other_block = table_block
        table_block.other_block = image_block
        try:
            self.scale = max(SCALE_MIN, min(SCALE_MAX, float(scale)))
        except (TypeError, ValueError):
            self.scale = 1.0
        self.base_iw = max(1.0, image_block.width() / self.scale)
        self.base_ih = max(1.0, image_block.height() / self.scale)
        self.base_tw = max(1.0, table_block.width() / self.scale)
        self.base_th = max(1.0, table_block.height() / self.scale)
        # 整卡缩放的表格内容（字号 / 行高 / 列宽）随比例同步
        table_block.set_base_size(self.base_tw, self.base_th)
        # 图片与表格的相对位置（按 scale=1 的偏移保存），缩放时同步跟随
        self.base_dx = (table_block.x() - image_block.x()) / self.scale
        self.base_dy = (table_block.y() - image_block.y()) / self.scale
        self._sig = None      # 上一次同步的原理图数据，用于提示“需要更新”

    def apply_info(self, info, fit_image=True):
        """把原理图数据刷到卡片；返回是否与上次不同（用于同步提示）。"""
        previous = self._sig
        if info is not None and info == previous:
            return False
        self._sig = info
        if info is None:
            self.image.hide()
            self.table.set_missing()
            return previous is not None
        title, image_bytes, rows = info
        self.table.update_data(title, rows)
        if previous is None or previous[1] != image_bytes:
            zoom, pan = self.image.view_state()
            was_visible = not self.image.isHidden()
            self.image.set_image(image_bytes)
            if self.image.has_image and was_visible:
                self.image.apply_view(zoom, pan)
            if self.image.has_image and not was_visible:
                if fit_image:
                    self.image.resize(max(self.image.min_size[0], self.table.width()),
                                      max(self.image.min_size[1], self.table.height(), 90))
                    self.image.move(self.table.x(), self.image.y())
                    self.base_iw = self.image.width() / self.scale
                    self.base_ih = self.image.height() / self.scale
                    if self.image.geometry().intersects(self.table.geometry()):
                        gap = int(round(harness_config.num("pair_gap") * self.scale))
                        self.image.move(self.table.x(), self.table.y() + self.table.height() + gap)
                self.update_offsets()
            self.image.setVisible(self.image.has_image)
        return previous != info

    def update_offsets(self):
        """表格被单独拖动后，重新记录两块相对位置。"""
        self.base_dx = (self.table.x() - self.image.x()) / max(1e-6, self.scale)
        self.base_dy = (self.table.y() - self.image.y()) / max(1e-6, self.scale)

    def update_table_base_size(self):
        self.base_tw = self.table.width() / self.scale
        self.base_th = self.table.height() / self.scale
        self.table.set_base_size(self.base_tw, self.base_th)

    def set_scale(self, scale):
        """整体缩放：图片块与表格块按基准尺寸同比缩放，并保持相对位置。"""
        try:
            scale = float(scale)
        except (TypeError, ValueError):
            return
        scale = max(SCALE_MIN, min(SCALE_MAX, scale))
        self.scale = scale
        self.image.resize(
            max(self.image.min_size[0], int(round(self.base_iw * scale))),
            max(self.image.min_size[1], int(round(self.base_ih * scale))))
        self.table.set_explicit_size(int(round(self.base_tw * scale)),
                                     int(round(self.base_th * scale)))
        self.table.move(int(round(self.image.x() + self.base_dx * scale)),
                        int(round(self.image.y() + self.base_dy * scale)))
        if self.canvas is not None:
            self.canvas.sync_card_links()

    def apply_sizes(self, iw, ih, tw, th):
        """按设置里的图片 / 表格宽高重排已放置的卡片（不动用户拖动过的相对位置）。

        设置值是 100% 基准尺寸；卡片若已缩放到 scale，则按 base*scale 显示。
        """
        old_bottom = self.image.y() + self.image.height()
        gap = harness_config.num("pair_gap")
        s = max(1e-6, self.scale)
        # 表格仍在图片正下方（默认排版）时保持贴合；用户拖动过的位置保持不变
        stacked = abs(self.table.y() - (old_bottom + int(round(gap * s)))) <= 2
        self.image.resize(
            max(self.image.min_size[0], int(round(iw * s))),
            max(self.image.min_size[1], int(round(ih * s))))
        if stacked:
            self.table.move(self.table.x(),
                            self.image.y() + self.image.height()
                            + int(round(gap * s)))
        # 基准尺寸保持首次创建时的设计值：显示尺寸变化 → 字号按比例变化
        self.table.set_display_size(int(round(tw * s)), int(round(th * s)))
        self.update_offsets()

    def image_effective_scale(self):
        """图片实际尺寸相对设计基准的等效比例。"""
        return max(SCALE_MIN, min(SCALE_MAX,
                   min(self.image.width() / max(1e-6, self.base_iw),
                       self.image.height() / max(1e-6, self.base_ih))))

    def adopt_image_size(self):
        """拖动图片角手柄后只记录相对位置；基准尺寸不随显示尺寸变化。"""
        self.update_offsets()



class _TableStyleDialog(QDialog):
    """预览当前表格的列组数，并编辑共用的列宽比例和字号。"""

    PREVIEW_W = 560
    FIELD_COUNT = 4
    HEADERS = ("引脚号", "线号", "线径", "颜色")

    def __init__(self, parent=None, *, columns=None, column_widths=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr("表格样式"))
        style = harness_config.table_style()
        self._preview_guard = False
        self._ratio = [max(0.1, float(v)) for v in style["ratio"]]
        self._style_col_widths = harness_config.parse_col_widths(column_widths or style["col_widths"])
        self._col_widths = []      # 预览逐列宽度（长度 = 组数 × 4）
        self.widths_changed = False
        self._preview_total = 0    # 预览表格固定总宽（拖动列线时不变）
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.sp_cols = QSpinBox()
        self.sp_cols.setRange(1, 16)
        default_columns = 1 if columns is None else columns
        self.sp_cols.setValue(int(default_columns))
        self.sp_cols.setSuffix(i18n.tr(" 组"))
        form.addRow(i18n.tr("列数（每组 4 列）"), self.sp_cols)
        self.sp_head = QDoubleSpinBox()
        self.sp_head.setRange(harness_config.TABLE_PT_MIN,
                              harness_config.TABLE_PT_MAX)
        self.sp_head.setDecimals(1)
        self.sp_head.setSuffix(" pt")
        self.sp_head.setValue(float(style["head_pt"]))
        form.addRow(i18n.tr("表头字号"), self.sp_head)
        self.sp_body = QDoubleSpinBox()
        self.sp_body.setRange(harness_config.TABLE_PT_MIN,
                              harness_config.TABLE_PT_MAX)
        self.sp_body.setDecimals(1)
        self.sp_body.setSuffix(" pt")
        self.sp_body.setValue(float(style["body_pt"]))
        form.addRow(i18n.tr("正文字号"), self.sp_body)
        assets = Path(__file__).with_name("assets")
        arrow = "light" if theme.is_dark(theme.current()) else "dark"
        arrow_style = f'''
            QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
                image: url("{(assets / f'spin_up_{arrow}.svg').as_posix()}"); width: 7px; height: 6px;
            }}
            QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
                image: url("{(assets / f'dropdown_{arrow}.svg').as_posix()}"); width: 7px; height: 6px;
            }}
        '''
        for spin in (self.sp_cols, self.sp_head, self.sp_body):
            spin.setStyleSheet(arrow_style)
        lay.addLayout(form)

        tip = QLabel(i18n.tr("拖动下方预览表格的列分隔线即可调整列宽比例。"))
        tip.setProperty("muted", True)
        tip.setStyleSheet("background:transparent;font-size:11px;")
        lay.addWidget(tip)

        self.preview = QTableWidget(3, 4, self)
        self.preview.setFrameShape(QFrame.Shape.NoFrame)
        self.preview.verticalHeader().setVisible(False)
        self.preview.setShowGrid(True)
        self.preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.preview.horizontalHeader().setMinimumSectionSize(8)
        self.preview.verticalHeader().setMinimumSectionSize(4)
        self.preview.setIconSize(QSize(8, 8))
        self.preview.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.preview.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        header = self.preview.horizontalHeader()
        header.setSectionsClickable(False)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(8)
        header.sectionResized.connect(self._on_preview_section_resized)
        self.preview_scroll = QScrollArea(self)
        self.preview_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.preview_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.preview_scroll.setWidget(self.preview)
        self.preview_scroll.setMinimumWidth(self.PREVIEW_W)
        lay.addWidget(self.preview_scroll)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.sp_cols.valueChanged.connect(self._rebuild_preview)
        self.sp_head.valueChanged.connect(self._refresh_preview)
        self.sp_body.valueChanged.connect(self._refresh_preview)
        self._rebuild_preview()

    # ---------- 预览表格 ----------
    def _rebuild_preview(self):
        cols = max(1, int(self.sp_cols.value()))
        self._preview_guard = True
        try:
            self.preview.setColumnCount(cols * self.FIELD_COUNT)
            self.preview.setHorizontalHeaderLabels(list(self.HEADERS) * cols)
            for r in range(self.preview.rowCount()):
                for c in range(self.preview.columnCount()):
                    f = c % self.FIELD_COUNT
                    text = (("1", "2", "3")[r],
                            ("W1", "W2", "W3")[r],
                            ("0.75", "1.0", "1.5")[r],
                            ("白色", "红色", "蓝色")[r])[f]
                    item = QTableWidgetItem(text)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if (c // self.FIELD_COUNT) % 2 == 1:
                        item.setBackground(QColor(_CardGridTable.GROUP_ALT_COLOR))
                    self.preview.setItem(r, c, item)
        finally:
            self._preview_guard = False
        self._refresh_preview()

    def _preview_mins(self):
        """预览每列最小可读宽度（表头文字宽 + 内边距）。"""
        head = QFont(self.preview.horizontalHeader().font())
        head.setPointSizeF(max(6.0, float(self.sp_head.value())))
        fm_h = QFontMetricsF(head)
        mins = []
        for f in range(self.FIELD_COUNT):
            m = int(round(fm_h.horizontalAdvance(self.HEADERS[f]))) + 8
            if f == self.FIELD_COUNT - 1:
                m += 22
            mins.append(max(10, m))
        return mins

    def _pad_widths(self, n):
        """把逐列权重补足/截断到 n 列：旧 4 值按索引循环补足。"""
        src = list(self._col_widths) or list(self._style_col_widths)
        if not src:
            src = [max(0.1, float(v)) for v in self._ratio]
        src = [max(0.1, float(v)) for v in src]
        if len(src) == n:
            return src
        if len(src) > n:
            return src[:n]
        return [src[i % len(src)] for i in range(n)]

    def _apply_ratio_widths(self):
        """按逐列宽度铺满预览：每列独立，不镜像到其它组。"""
        n = self.preview.columnCount()
        if n <= 0:
            return
        cols = max(1, n // self.FIELD_COUNT)
        mins = self._preview_mins()
        mins_all = mins * cols
        # 即使字号较大，也给拖动分隔线留出可重新分配的空间。
        avail = max(self.PREVIEW_W - 2, cols * 220 - 2, sum(mins_all) + 32 * cols)
        self._col_widths = self._pad_widths(n)
        total = max(0.1, float(sum(self._col_widths)))
        widths = [max(mins_all[i], int(round(avail * self._col_widths[i] / total)))
                  for i in range(n)]
        excess = sum(widths) - avail
        if excess > 0:
            for i in sorted(range(n), key=lambda k: widths[k], reverse=True):
                if excess <= 0:
                    break
                take = min(int(excess), widths[i] - mins_all[i])
                widths[i] -= take
                excess -= take
            if excess > 0:
                scale = avail / max(1.0, float(sum(widths)))
                widths = [max(6, int(round(v * scale))) for v in widths]
        diff = avail - sum(widths)
        if diff:
            widths[-1] = max(6, widths[-1] + diff)
        self._preview_total = sum(widths)
        self._col_widths = [float(v) for v in widths]
        self._preview_guard = True
        try:
            for c in range(n):
                self.preview.setColumnWidth(c, widths[c])
            # 总宽只在这里固定一次；拖动列线时不再改变表格宽度
            self.preview.setFixedWidth(self._preview_total + 2)
        finally:
            self._preview_guard = False

    def _on_preview_section_resized(self, index, old, new):
        if self._preview_guard:
            return
        n = self.preview.columnCount()
        # Qt 报告分隔线左边那一列的索引。最右边缘没有相邻列。
        if index + 1 >= n:
            self._preview_guard = True
            try:
                self.preview.setColumnWidth(index, old)
            finally:
                self._preview_guard = False
            return
        right = self.preview.columnWidth(index + 1)
        pair_total = old + right
        mins = self._preview_mins()
        min_a = min(old, mins[index % self.FIELD_COUNT])
        min_b = min(right, mins[(index + 1) % self.FIELD_COUNT])
        a = max(min_a, min(pair_total - min_b, int(new)))
        b = pair_total - a
        self.widths_changed |= a != old
        if len(self._col_widths) != n:
            self._col_widths = [float(self.preview.columnWidth(c)) for c in range(n)]
        self._col_widths[index] = float(a)
        self._col_widths[index + 1] = float(b)
        self._preview_guard = True
        try:
            self.preview.setColumnWidth(index, a)
            self.preview.setColumnWidth(index + 1, b)
        finally:
            self._preview_guard = False
        # 兼容旧字段：仅用第一组换算比例；其它组列宽保持独立
        g0 = self._col_widths[:self.FIELD_COUNT]
        base = max(1.0, min(g0))
        self._ratio = [max(0.1, w / base) for w in g0]

    def _refresh_preview(self):
        head = QFont(self.preview.horizontalHeader().font())
        head.setPointSizeF(max(6.0, float(self.sp_head.value())))
        body = QFont(self.preview.font())
        body.setPointSizeF(max(6.0, float(self.sp_body.value())))
        fm_h = QFontMetricsF(head)
        fm_b = QFontMetricsF(body)
        head_h = max(16, int(round(fm_h.height() + 4)))
        row_h = max(6, int(round(fm_b.height() + 4)))
        self._apply_stylesheet_fonts(body.pointSizeF(), head.pointSizeF())
        self.preview.horizontalHeader().setFixedHeight(head_h)
        for r in range(self.preview.rowCount()):
            self.preview.setRowHeight(r, row_h)
        actual_rows_h = sum(self.preview.rowHeight(r)
                            for r in range(self.preview.rowCount()))
        self.preview.setFixedHeight(head_h + actual_rows_h)
        self._apply_ratio_widths()
        scrollbar = self.preview_scroll.horizontalScrollBar()
        self.preview_scroll.setFixedHeight(self.preview.height() + scrollbar.sizeHint().height())

    def _apply_stylesheet_fonts(self, body_pt, head_pt):
        self.preview.setStyleSheet(
            "QTableWidget{background:#ffffff;color:#000000;border:none;"
            "gridline-color:#000000;font-size:%.2fpt;}"
            "QTableWidget::item{color:#000000;padding:1px 2px;"
            "font-size:%.2fpt;}" % (body_pt, body_pt))
        self.preview.horizontalHeader().setStyleSheet(
            "QHeaderView{background:transparent;border:none;}"
            "QHeaderView::section{background:transparent;color:#000000;"
            "border:none;border-right:1px solid #000000;"
            "border-bottom:1px solid #000000;padding:0 2px;"
            "font-size:%.2fpt;}" % head_pt)

    # ---------- 保存 ----------
    def _accept(self):
        widths = self._col_widths if self.widths_changed else None
        harness_config.set_table_style(
            ratio=self._ratio if self.widths_changed else None,
            col_widths=widths,
            head_pt=self.sp_head.value(),
            body_pt=self.sp_body.value())
        self.accept()

    def style(self):
        return harness_config.table_style()

    def table_cols(self):
        return max(1, int(self.sp_cols.value()))


class _TextDialog(QDialog):
    """图纸文字编辑：多行内容 + 字体 / 字号 / 颜色（放置与再次双击编辑共用）。"""

    def __init__(self, text="", font=None, size=None, color=None, parent=None, *, formatting=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr("图纸文字"))
        self.resize(440, 320)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(i18n.tr("文字内容（支持多行）：")))
        self.ed = QPlainTextEdit()
        self.ed.setPlainText(str(text or ""))
        self.ed.setMinimumHeight(120)
        lay.addWidget(self.ed, 1)
        form = QFormLayout()
        self.cmb_font = QFontComboBox()
        self.cmb_font.setCurrentFont(QFont(str(font or TEXT_FONT_DEFAULT)))
        form.addRow(i18n.tr("字体"), self.cmb_font)
        self.format_buttons = TextFormatButtons(formatting, self, preview=self.ed)
        form.addRow(i18n.tr("文字格式"), self.format_buttons)
        self.sp_size = QDoubleSpinBox()
        self.sp_size.setRange(4.0, 200.0)
        self.sp_size.setDecimals(1)
        self.sp_size.setSuffix(" pt")
        self.sp_size.setValue(float(size or TEXT_SIZE_DEFAULT))
        form.addRow(i18n.tr("字号"), self.sp_size)
        self._color = str(color or TEXT_COLOR_DEFAULT)
        self.btn_color = QPushButton()
        self.btn_color.setFixedSize(110, 26)
        self.btn_color.clicked.connect(self._pick_color)
        self._style_color_btn()
        form.addRow(i18n.tr("颜色"), self.btn_color)
        lay.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.ed.setFocus()

    def _style_color_btn(self):
        c = QColor(self._color)
        if not c.isValid():
            c = QColor(TEXT_COLOR_DEFAULT)
            self._color = c.name()
        fg = "#000000" if c.lightness() >= 145 else "#ffffff"
        self.btn_color.setText(c.name())
        self.btn_color.setStyleSheet(
            f"QPushButton{{background:{c.name()};color:{fg};"
            f"border:1px solid #888888;border-radius:3px;}}")

    def _pick_color(self):
        c = choose_color(QColor(self._color), self,
                                  i18n.tr("文字颜色"))
        if not c.isValid():
            return
        self._color = c.name()
        self._style_color_btn()

    def values(self):
        return {
            "text": self.ed.toPlainText(),
            "font": self.cmb_font.currentFont().family(),
            "size": float(self.sp_size.value()),
            "color": self._color,
            **self.format_buttons.values(),
        }


class _HarnessView(QGraphicsView):
    """线束图视图：用场景代理整块画布，支持右键拖动平移与连续滚轮缩放。"""

    ZOOM_MIN = 0.001    # 大图框可继续缩小查看整体与图框外背景
    ZOOM_MAX = 12.0
    ZOOM_STEP = 1.15

    def __init__(self, canvas, parent=None):
        super().__init__(parent)
        self.canvas = canvas
        canvas.view = self
        self.zoom = 1.0
        self._pan_from = None
        self._right_click_start = None
        self._pan_moved = False
        self._pan_button = Qt.MouseButton.RightButton
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.proxy = self._scene.addWidget(canvas)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        # 拖放统一由视图处理，代理画布不再重复接收
        canvas.setAcceptDrops(False)
        self.viewport().installEventFilter(self)
        self._frame_last_click = (0.0, QPoint())
        self._frame_click_guard = 0.0
        self.sync_canvas()

    # ---------- 尺寸 ----------
    def sync_canvas(self):
        """画布尺寸取最小尺寸与视口较大者，场景四周留出平移余量。"""
        w = max(self.canvas.minimumWidth(), self.viewport().width())
        h = max(self.canvas.minimumHeight(), self.viewport().height())
        self.canvas.resize(w, h)
        self.proxy.setGeometry(QRectF(0, 0, w, h))
        self.scene().setSceneRect(QRectF(-400, -300, w + 800, h + 600))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync_canvas()

    # ---------- 缩放 ----------
    def _frame_dbl_at(self, vp_point):
        local = self.proxy.mapFromScene(self.mapToScene(vp_point))
        if self.canvas.childAt(local.toPoint()) is not None:
            return False
        return bool(self.canvas.handle_double_click(QPointF(local)))

    def eventFilter(self, obj, event):
        # 视口先截获滚轮，避免被画布内的图示块吞掉
        if obj is self.viewport() and event.type() == QEvent.Type.Wheel:
            self._zoom_by(event)
            return True
        if obj is self.viewport():
            et = event.type()
            # 真实鼠标：自行判定“两次左键按下”，不依赖 Qt 的 MouseButtonDblClick
            if et == QEvent.Type.MouseButtonPress \
                    and event.button() == Qt.MouseButton.LeftButton:
                now = time.monotonic()
                pt = event.position().toPoint()
                t0, p0 = self._frame_last_click
                self._frame_last_click = (now, pt)
                if now - t0 <= 0.6 and (pt - p0).manhattanLength() <= 12:
                    if self._frame_dbl_at(pt):
                        self._frame_click_guard = now
                        event.accept()
                        return True
                return super().eventFilter(obj, event)
            if et == QEvent.Type.MouseButtonDblClick \
                    and event.button() == Qt.MouseButton.LeftButton:
                if time.monotonic() - self._frame_click_guard > 0.4 \
                        and self._frame_dbl_at(event.position().toPoint()):
                    event.accept()
                    return True
        return super().eventFilter(obj, event)

    def mouseDoubleClickEvent(self, event):
        """双击兜底转发：画布被 QGraphicsProxyWidget 包着时 Qt 不会把双击送进
        内嵌 widget，这里自行换算到画布坐标再交给画布处理。"""
        if event.button() == Qt.MouseButton.LeftButton:
            local = self.proxy.mapFromScene(
                self.mapToScene(event.position().toPoint()))
            # 卡片 / 图片块等是画布内的子控件，双击留给它们自己（表格编辑等）
            if self.canvas.childAt(local.toPoint()) is None \
                    and self.canvas.handle_double_click(QPointF(local)):
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):
        self._zoom_by(event)

    def _zoom_by(self, event):
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        factor = self.ZOOM_STEP if delta > 0 else 1 / self.ZOOM_STEP
        new_zoom = max(self.ZOOM_MIN, min(self.ZOOM_MAX, self.zoom * factor))
        if abs(new_zoom - self.zoom) < 1e-6:
            event.accept()
            return
        ratio = new_zoom / self.zoom
        # 以鼠标位置为中心缩放：缩放前后该屏幕点对应的场景点保持不动
        anchor = event.position().toPoint()
        before = self.mapToScene(anchor)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.scale(ratio, ratio)
        after = self.mapToScene(anchor)
        delta_scene = after - before
        self.translate(delta_scene.x(), delta_scene.y())
        self.zoom = new_zoom
        # 同步给画布：吸附容差按屏幕像素 → 画布坐标换算
        self.canvas.view_zoom = new_zoom
        self.canvas.update()
        event.accept()

    def fit_view(self, margin=10):
        """缩放适配：整张图纸（画布）刚好落入视口，用于工具栏“缩放适配”按钮。"""
        vw, vh = self.viewport().width(), self.viewport().height()
        cw, ch = max(1, self.canvas.width()), max(1, self.canvas.height())
        if vw < 20 or vh < 20:
            return
        scale = min((vw - margin * 2) / cw, (vh - margin * 2) / ch)
        scale = max(self.ZOOM_MIN, min(self.ZOOM_MAX, scale))
        self.resetTransform()
        self.scale(scale, scale)
        self.zoom = scale
        self.centerOn(cw / 2.0, ch / 2.0)
        self.canvas.view_zoom = scale
        self.canvas.update()

    # ---------- 平移（线束模式：右键 / 中键按住拖动都平移视图） ----------
    def begin_right_pan(self, global_pos):
        self._pan_from = QPoint(global_pos)
        self._pan_moved = False
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def begin_middle_pan(self, global_pos):
        """中键平移：与右键同一套滚动条逻辑，只是用中键触发。"""
        self.begin_right_pan(global_pos)

    def right_pan_to(self, global_pos):
        if self._pan_from is None:
            return
        cur = QPoint(global_pos)
        delta = cur - self._pan_from
        if abs(delta.x()) > 4 or abs(delta.y()) > 4:
            self._pan_moved = True
        hbar = self.horizontalScrollBar()
        vbar = self.verticalScrollBar()
        hbar.setValue(hbar.value() - delta.x())
        vbar.setValue(vbar.value() - delta.y())
        self._pan_from = cur

    def end_right_pan(self):
        self._pan_from = None
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self._right_click_start = event.globalPosition().toPoint()
            self._pan_button = Qt.MouseButton.RightButton
            self.begin_right_pan(event.globalPosition().toPoint())
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_button = Qt.MouseButton.MiddleButton
            self.begin_middle_pan(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pan_from is not None \
                and event.buttons() & self._pan_button:
            if (self._right_click_start is not None
                    and (event.globalPosition().toPoint() - self._right_click_start).manhattanLength()
                    >= QApplication.startDragDistance()):
                self._right_click_start = None
            self.right_pan_to(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pan_from is not None and event.button() == self._pan_button:
            start = self._right_click_start
            self._right_click_start = None
            self.end_right_pan()
            if start is not None and self.canvas.interaction == "none":
                pos = self.proxy.mapFromScene(self.mapToScene(event.position().toPoint()))
                if self.canvas.childAt(pos.toPoint()) is None:
                    item = self.canvas.graphics.object_at(pos)
                    if item is not None:
                        self.canvas.graphic_context_requested.emit(item, start)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        # 2/4：线束模式一律不弹右键菜单
        event.accept()

    # ---------- 拖放 ----------
    def dragEnterEvent(self, event):
        if any(event.mimeData().hasFormat(fmt) for fmt in (MIME_HARNESS, IMAGE_ASSET_MIME)):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if any(event.mimeData().hasFormat(fmt) for fmt in (MIME_HARNESS, IMAGE_ASSET_MIME)):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        if event.mimeData().hasFormat(IMAGE_ASSET_MIME):
            try:
                asset_id = int(bytes(event.mimeData().data(IMAGE_ASSET_MIME)))
            except ValueError:
                event.ignore()
                return
            pos = self.proxy.mapFromScene(self.mapToScene(event.position().toPoint()))
            if self.canvas.place_graphic_image(asset_id, pos):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if not event.mimeData().hasFormat(MIME_HARNESS):
            event.ignore()
            return
        try:
            data = json.loads(bytes(event.mimeData().data(MIME_HARNESS)).decode("utf-8"))
            part_id = int(data["part_id"])
            connector_id = int(data["connector_id"])
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            event.ignore()
            return
        pos = self.mapToScene(event.position().toPoint()).toPoint()
        self.canvas.connector_dropped.emit(part_id, connector_id, pos)
        event.acceptProposedAction()


class _HarnessCanvas(QWidget):
    """右侧放置区：图框、插头卡片拖放、折线线束绘制与标注。"""

    connector_dropped = Signal(int, int, QPoint)
    line_done = Signal(list, list)
    bundle_edit_requested = Signal(int)
    bundle_label_requested = Signal(int, object)
    connection_label_requested = Signal(int, str)
    bundles_changed = Signal()
    selection_changed = Signal()
    mode_exited = Signal()                 # Esc 退出绘制等：主窗口据此复位工具按钮
    cross_blocked = Signal()               # 新线与已有电缆交叉，禁止落点
    overlap_blocked = Signal()             # 新线与已有电缆重叠（共线相交），拒绝落点
    connection_blocked = Signal()          # 移动会拉断连接点，拒绝本次拖动
    card_delete_requested = Signal(object)
    card_scale_requested = Signal(object, float)
    card_columns_requested = Signal(object)
    table_style_requested = Signal(object)
    # 29：双击图纸名称 → 编辑图框内容；文字工具放置 / 双击编辑文字
    frame_edit_requested = Signal()
    text_create_requested = Signal(float, float)
    text_edit_requested = Signal(str)
    graphic_edit_requested = Signal(object)
    graphic_context_requested = Signal(object, QPoint)

    def __init__(self, parent=None, *, db=None):
        super().__init__(parent)
        self.graphics = HarnessGraphics(self, db)
        self._graphic_draft = None
        self.setAcceptDrops(True)
        self.setMouseTracking(True)   # 绘制时移动鼠标即实时预览橡皮筋 / 对齐虚线
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.frame_w = harness_config.num("frame_w")
        self.frame_h = harness_config.num("frame_h")
        self.bundles = []
        self.bundle_color_map = {}   # 线号 → 线束颜色（由窗口 refresh 注入，只读）
        self.broken_uids = set()     # 原理图插头已删除的电缆：红色虚线 + “断开”
        self.selected_wire = ""
        self.selected_wires = set()
        # 2：选中线号的连通路径（电缆 uid → 需要高亮的段索引集合）。
        # 由 HarnessWindow._compute_wire_path() 计算注入，按段判定、不跨连接点合并。
        self.wire_path_segments = {}
        self.wire_path_styles = {}
        self.wire_path_branch_edges = {}
        self.wire_path_junctions = []
        self.interaction = "none"     # none / draw / length
        self._points = []
        self._cursor = None
        self._snap_pt = None
        self._snap_ortho = False
        self._drag_vtx = None          # 选择模式下正在拖动的电缆折点 (电缆索引, 点索引)
        self._drag_anchor = None       # 拖端点时吸附到的表格锚点
        self._bundle_drag = None       # (电缆索引, 按下点, 原始顶点) 整体平移
        self._bundle_moved = False
        self._drag_snapshot = None     # 拖动前几何快照 (电缆索引, 点列表)
        self._drag_backup = None       # 拖动前所有缆的几何快照（联动端点回滚用）
        self._drag_blocked = False     # 本次拖动是否被交叉/重叠/连接保持拒绝
        self._label_drag = None
        self._label_selected = None  # 选中的标注：("bundle", bi) / ("conn", bi, key) / ("length", bi, si)
        self._length_drag = None       # (电缆索引, 段索引, 按下点, 原始偏移) 段长度标注拖动
        self._overlap_notified = False # 一次拖动只提示一次重叠
        self._hover_conn = None        # 光标悬停的连接点 (电缆索引, 锚点键)
        self._conn_focus = None        # 选中的连接点（Tab 循环 / 高亮）
        self._start_table = None
        self.ortho = False             # 正交默认关闭：Shift 临时启用 / 按钮切换
        self._selected_bundle = None   # 选择模式下选中的整条电缆索引
        self.selected_segments = []    # 按段选择：[(电缆索引, 段索引)]，最多一个
        self._merge_first = None       # 28：合并模式下已选中的第一条电缆
        # 39：合并两段线号不同时，由主窗口弹窗选择保留哪个；返回 None = 取消
        self.merge_designation_cb = None
        self._guides = []              # 绘制时的水平 / 竖直对齐虚线
        self._mouse_through_saved = {} # 绘制模式鼠标穿透：控件 → 原始属性
        self._image_blocks = []
        self._cards = []
        self._selected_cards = []
        self._group_origins = None
        self._group_anchor = None
        self._group_cables = {}
        self._group_wire_press = None
        self._group_delta = (0, 0)
        self._table_anchor_drag = None
        # Ctrl + 拖动：同一卡片的图片块与表格块一起平移（保持相对偏移）
        self._pair_origins = None
        self._pair_anchor = None
        self._band = None             # 橡皮筋框选：(起点, 当前点)
        self._band_additive = False
        self._band_extend = False
        self._content_w = 0
        self._content_h = 0
        self.view_zoom = 1.0          # 由视图滚轮缩放同步，用于按屏幕像素换算吸附容差
        self._snap_kind = None        # table / junction / cable，用于吸附视觉反馈
        # 画布背景图与导出标记（导出时固定白纸、不画背景图）
        self._bg_cfg = canvas_background.load("harness")
        self.export_mode = False
        self.grid_visible = False     # 线束图不再绘制背景网格，也不再按网格吸附
        self.grid_step = harness_config.mm_to_px(harness_config.num("grid_step")) or GRID_STEP
        self.view = None              # 由 _HarnessView 注入，用于右键平移
        self._right_pan = False
        self.text_scale = 1.0         # 导出 PDF 时临时放大标注字号，屏幕上保持原样
        # 纸张左上角的图名标题条（每张图纸一份，随图纸保存）
        self.title_text = ""
        self.title_changed_cb = None
        self.show_title = True        # 导出 PDF 时先关掉，改用真实文本输出
        self._title_edit = None
        # 图框版式共用，纸张和标题栏尺寸独立配置
        self.frame_cfg = dict(FRAME_DEFAULTS)
        self.texts = []
        self._selected_text = None
        self._text_drag = None
        self.texts_changed_cb = None
        # 22：轻量 HUD（交叉拦截等提示）。固定屏幕像素，随画布顶部居中显示。
        self._hud_text = ""
        self._hud_timer = QTimer(self)
        self._hud_timer.setSingleShot(True)
        self._hud_timer.timeout.connect(self._clear_hud)
        self._update_min_size()

    def set_grid_visible(self, flag):
        self.grid_visible = bool(flag)
        self.update()

    def show_hud(self, text, ms=2200):
        """22：在画布顶部显示一条临时提示（交叉拦截等），到期自动消失。"""
        self._hud_text = str(text or "")
        self._hud_timer.start(max(400, int(ms)))
        self.update()

    def _clear_hud(self):
        if self._hud_text:
            self._hud_text = ""
            self.update()

    def _paint_hud(self, p):
        """HUD：顶部居中、深红圆角底 + 白字；固定屏幕像素，不随缩放变化。"""
        if not self._hud_text:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        f = QFont()
        f.setPointSizeF(9.0)
        f.setBold(True)
        p.setFont(f)
        fm = QFontMetricsF(f)
        text = self._hud_text
        w = fm.horizontalAdvance(text) + 28
        h = fm.height() + 14
        rect = QRectF((self.width() - w) / 2.0, 28.0, w, h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(183, 28, 28, 232))
        p.drawRoundedRect(rect, 6.0, 6.0)
        p.setPen(QColor("#ffffff"))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        p.restore()

    def set_grid_step(self, step_px):
        """网格间距（像素）：设置变更后立即生效。"""
        try:
            step = int(step_px)
        except (TypeError, ValueError):
            return
        self.grid_step = max(2, step)
        self.update()

    def clear_guides(self):
        """清掉对齐指引虚线（拖动 / 绘制结束后调用，平时完全隐藏）。"""
        if self._guides:
            self._guides = []
            self.update()

    def update_drag_guides(self, block):
        """拖动卡片时按需给出对齐虚线：仅当边/中心接近其它块的边/中心才出现。"""
        self._guides = []
        card = getattr(block, "card", None)
        if card is None:
            return
        try:
            rect = QRectF(block.geometry())
        except RuntimeError:
            return
        tol = max(2.0, 4.0 / max(0.2, float(self.view_zoom or 1.0)))
        xs, ys = [], []
        for other in self._cards:
            if other is card:
                continue
            for blk in (getattr(other, "image", None), getattr(other, "table", None)):
                if blk is None:
                    continue
                try:
                    geo = QRectF(blk.geometry())
                except RuntimeError:
                    continue
                xs.extend((geo.left(), geo.center().x(), geo.right()))
                ys.extend((geo.top(), geo.center().y(), geo.bottom()))
        best_x = best_y = None
        for value in (rect.left(), rect.center().x(), rect.right()):
            for x in xs:
                d = abs(value - x)
                if d <= tol and (best_x is None or d < best_x[0]):
                    best_x = (d, x)
        for value in (rect.top(), rect.center().y(), rect.bottom()):
            for y in ys:
                d = abs(value - y)
                if d <= tol and (best_y is None or d < best_y[0]):
                    best_y = (d, y)
        if best_x is not None:
            self._guides.append(("v", float(best_x[1])))
        if best_y is not None:
            self._guides.append(("h", float(best_y[1])))
        self.update()

    def snap_card_wire_drag(self, origins, delta):
        """Snap the moving cable ends to their neighboring route points."""
        origins = dict(origins)
        tolerance = 8.0 / max(0.2, self.view_zoom)
        closest = {}

        for index, bundle in enumerate(self.bundles):
            if self._group_cables.get(index, (False,))[0]:
                continue
            blocks = [self._anchor_block(bundle.get(key)) for key in ("anchor_start", "anchor_end")]
            if not any(block in origins for block in blocks):
                continue
            segments = self.bundle_segments(bundle)
            if not segments:
                continue
            for side, key in enumerate(("anchor_start", "anchor_end")):
                block = blocks[side]
                if block not in origins:
                    continue
                sub = segments[0 if side == 0 else -1][0]
                if len(sub) < 2 or (len(segments) == 1 and len(sub) == 2
                                    and blocks[1 - side] in origins):
                    continue
                anchor = self.anchor_point(bundle[key])
                if anchor is None:
                    continue
                moving = anchor + QPointF(origins[block] + delta - block.pos())
                neighbor = QPointF(*sub[1 if side == 0 else -2])
                for kind, current, target in (("wire_v", moving.x(), neighbor.x()),
                                              ("wire_h", moving.y(), neighbor.y())):
                    error = target - current
                    if (abs(error) <= tolerance
                            and (kind not in closest or abs(error) < abs(closest[kind][0]))):
                        closest[kind] = (error, target, block)

        dx = round(closest["wire_v"][0]) if "wire_v" in closest else 0
        dy = round(closest["wire_h"][0]) if "wire_h" in closest else 0
        snapped = delta + QPoint(dx, dy)
        guides = [(kind, target, block, origins[block] + snapped)
                  for kind, (_, target, block) in closest.items()]
        return snapped, guides

    def clamp_card_into_frame(self, card):
        """把整张卡片（图片 + 表格）夹进纸张内，保证落点/还原后一定可见。"""
        rect = self._paper_bounds()
        blocks = [b for b in (card.image, card.table) if b is not None and not b.isHidden()]
        if not blocks:
            return
        left = min(b.x() for b in blocks)
        top = min(b.y() for b in blocks)
        right = max(b.x() + b.width() for b in blocks)
        bottom = max(b.y() + b.height() for b in blocks)
        dx = dy = 0
        if left < rect.left():
            dx = int(rect.left() - left)
        elif right > rect.right():
            dx = int(rect.right() - right)
        if top < rect.top():
            dy = int(rect.top() - top)
        elif bottom > rect.bottom():
            dy = int(rect.bottom() - bottom)
        for block in blocks:
            block.move(block.x() + dx, block.y() + dy)
        self.sync_card_links()

    # ---------- 纸张左上角图名标题条 ----------
    def _title_font(self):
        font = QFont(self.font())
        font.setPointSize(10)
        font.setBold(True)
        if self.export_mode:
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
        return font

    def title_band_rect(self):
        """标题条矩形：左上角起、宽按文字自适应（不超过内框宽），高度按字号+内边距。"""
        inner = self.frame_rect().adjusted(FRAME_INSET + 2, FRAME_INSET + 2,
                                           -FRAME_INSET - 2, -FRAME_INSET - 2)
        fm = QFontMetricsF(self._title_font())
        text = self.title_text or ""
        pad = 8
        w = max(120, int(round(fm.horizontalAdvance(text))) + 2 * pad)
        w = min(int(inner.width()), w)
        h = max(20, int(round(fm.height())) + 8)
        return QRectF(inner.left(), inner.top(), w, h)

    def set_title_text(self, text, notify=False):
        self.title_text = str(text or "").strip()
        self._update_min_size()
        self.update()
        if notify and callable(self.title_changed_cb):
            self.title_changed_cb(self.title_text)

    # ---------- 29：图框内容（按图纸独立）与文字块 ----------
    def set_frame_cfg(self, cfg):
        """应用当前线束图的纸张和标题栏配置。"""
        self.frame_cfg = dict(FRAME_DEFAULTS)
        if isinstance(cfg, dict):
            self.frame_cfg.update(cfg)
        try:
            w, h = frame_size_px(self.frame_cfg)
        except Exception:
            w, h = harness_config.num("frame_w"), harness_config.num("frame_h")
        self.set_frame_size(w, h)
        self.update()

    def frame_field(self, key):
        return str(self.frame_cfg.get(key) or "")

    def _text_qfont(self, item):
        f = QFont(str(item.get("font") or TEXT_FONT_DEFAULT))
        try:
            f.setPointSizeF(float(item.get("size") or TEXT_SIZE_DEFAULT))
        except (TypeError, ValueError):
            f.setPointSizeF(TEXT_SIZE_DEFAULT)
        return apply_text_format(f, item)

    @staticmethod
    def _text_flags():
        return (int(Qt.AlignmentFlag.AlignLeft)
                | int(Qt.AlignmentFlag.AlignTop)
                | int(Qt.TextFlag.TextWordWrap))

    def text_rect(self, item):
        """文字块在画布上的外框（自动换行 + 多行，随字号变化）。"""
        if not isinstance(item, dict):
            return QRectF()
        fm = QFontMetricsF(self._text_qfont(item))
        text = drawing_languages.display(self, "harness", item.get("text"))
        br = fm.boundingRect(QRectF(0, 0, TEXT_WRAP_W, 100000),
                             self._text_flags(), text)
        w = max(24.0, br.width()) + TEXT_PAD * 2
        h = max(fm.height(), br.height()) + TEXT_PAD * 2
        return QRectF(float(item.get("x") or 0.0), float(item.get("y") or 0.0), w, h)

    def text_at(self, pos):
        """命中最上层文字块（后放置的优先）。"""
        pt = QPointF(pos)
        for item in reversed(self.texts):
            if self.text_rect(item).contains(pt):
                return item
        return None

    def set_texts(self, items):
        self.texts = _clean_texts(items)
        self._selected_text = None
        self.update()

    def add_text(self, x, y, text, font=None, size=None, color=None, uid=None, *, formatting=None):
        item = {
            "uid": str(uid or uuid.uuid4().hex),
            "x": float(x), "y": float(y), "text": str(text or ""),
            "font": str(font or TEXT_FONT_DEFAULT),
            "size": float(size or TEXT_SIZE_DEFAULT),
            "color": str(color or TEXT_COLOR_DEFAULT),
            **text_format(formatting),
        }
        self.texts.append(item)
        self._selected_text = item["uid"]
        self.update()
        if callable(self.texts_changed_cb):
            self.texts_changed_cb()
        return item["uid"]

    def update_text(self, uid, text, font=None, size=None, color=None, *, formatting=None):
        for item in self.texts:
            if item.get("uid") == uid:
                item["text"] = str(text or "")
                item["font"] = str(font or item.get("font") or TEXT_FONT_DEFAULT)
                try:
                    item["size"] = float(size or item.get("size") or TEXT_SIZE_DEFAULT)
                except (TypeError, ValueError):
                    item["size"] = TEXT_SIZE_DEFAULT
                item["color"] = str(color or item.get("color") or TEXT_COLOR_DEFAULT)
                if formatting is not None:
                    item.update(text_format(formatting))
                self.update()
                if callable(self.texts_changed_cb):
                    self.texts_changed_cb()
                return True
        return False

    def delete_selected_text(self):
        """删除当前选中的图纸文字；删除成功返回 True。"""
        uid = self._selected_text
        if not uid:
            return False
        before = len(self.texts)
        self.texts = [t for t in self.texts if t.get("uid") != uid]
        self._selected_text = None
        if len(self.texts) != before:
            self.update()
            if callable(self.texts_changed_cb):
                self.texts_changed_cb()
            return True
        return False

    def _paint_texts(self, p):
        """绘制图纸文字 + 选中虚线框（线束图专用，不参与电缆吸附）。"""
        if not self.texts:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for item in self.texts:
            rect = self.text_rect(item)
            p.setFont(self._text_qfont(item))
            p.setPen(self._drawing_ink(item.get("color") or TEXT_COLOR_DEFAULT))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawText(rect.adjusted(TEXT_PAD, TEXT_PAD, -TEXT_PAD, -TEXT_PAD),
                       self._text_flags(), drawing_languages.display(self, "harness", item.get("text")))
            if item.get("uid") == self._selected_text:
                p.setPen(QPen(QColor("#1565c0"), 1.0, Qt.PenStyle.DashLine))
                p.drawRect(rect)
        p.restore()

    def title_block_layout(self):
        """标题栏版式直接复用原理图实现，保证两边行列/字号/字段完全一致。"""
        proxy = _FrameLayoutProxy(self._frame_inner(), self.frame_cfg,
                                  self.title_text)
        return SchematicScene.title_block_layout(proxy, self.title_block_rect())


    def _paper_bounds(self):
        """可放置图元的纸张内框（标题条下方起算，卡片不会压住图名）。"""
        rect = self.frame_rect().adjusted(FRAME_INSET + 2, FRAME_INSET + 2,
                                          -FRAME_INSET - 2, -FRAME_INSET - 2)
        band = self.title_band_rect()
        if band.height() > 0:
            rect.setTop(band.bottom() + 2)
        return rect.toRect()

    # ---------- 图框 ----------
    def set_frame_size(self, w, h):
        try:
            w, h = int(w), int(h)
        except (TypeError, ValueError):
            return
        self.frame_w = max(200, min(FRAME_MAX, w))
        self.frame_h = max(200, min(FRAME_MAX, h))
        self._update_min_size()
        self.update()

    def frame_rect(self):
        """按输入尺寸生成图框（不按窗口缩放，窗口不够大时出现滚动条）。

        x/y 固定锚在 FRAME_MARGIN：画布宽度会随内容范围/图纸切换而变化，
        若按宽度居中，切换图纸时图框（含左上角标题条）会整体横移。
        """
        fw = max(200, int(self.frame_w))
        fh = max(200, int(self.frame_h))
        return QRectF(float(FRAME_MARGIN), float(FRAME_MARGIN), fw, fh)

    def _frame_inner(self):
        return self.frame_rect().adjusted(FRAME_INSET, FRAME_INSET,
                                          -FRAME_INSET, -FRAME_INSET)

    def title_block_rect(self):
        """全局标题栏尺寸，纸张过小时限制在内框范围内。"""
        inner = self._frame_inner()
        tw = min(self.frame_cfg["tb_w"], inner.width())
        th = min(self.frame_cfg["tb_h"], inner.height())
        return QRectF(inner.right() - tw, inner.bottom() - th, tw, th)

    def set_content_size(self, w, h):
        self._content_w = max(0, int(w))
        self._content_h = max(0, int(h))
        self._update_min_size()

    def _update_min_size(self):
        self.setMinimumSize(max(640, int(self.frame_w) + 2 * FRAME_MARGIN,
                                self._content_w),
                            max(480, int(self.frame_h) + 2 * FRAME_MARGIN,
                                self._content_h))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update()

    def register_image_block(self, block):
        if block not in self._image_blocks:
            self._image_blocks.append(block)

    def unregister_image_block(self, block):
        if block in self._image_blocks:
            self._image_blocks.remove(block)

    def register_card(self, card):
        if card not in self._cards:
            self._cards.append(card)
        # 绘制模式下新拖入的卡片同样要鼠标穿透，否则点击会被图片/表格块吞掉
        if self.interaction == "draw":
            for block in (getattr(card, "image", None), getattr(card, "table", None)):
                self._set_block_through(block, True)

    def unregister_card(self, card):
        if card in self._selected_cards:
            self._selected_cards.remove(card)
            self.selection_changed.emit()
        if card in self._cards:
            self._cards.remove(card)
        for block in (getattr(card, "image", None), getattr(card, "table", None)):
            self._set_block_through(block, False)

    def _set_block_through(self, block, on):
        """绘制模式下让图片块 / 表格块及全部子控件鼠标穿透；退出时恢复原属性。"""
        if block is None:
            return
        try:
            widgets = [block] + list(block.findChildren(QWidget))
        except RuntimeError:
            return
        for widget in widgets:
            try:
                if on:
                    if widget not in self._mouse_through_saved:
                        self._mouse_through_saved[widget] = widget.testAttribute(
                            Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                    widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                                         True)
                elif widget in self._mouse_through_saved:
                    orig = self._mouse_through_saved.pop(widget)
                    widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                                         orig)
            except RuntimeError:
                continue

    def _set_cards_mouse_transparent(self, on):
        for card in list(self._cards):
            self._set_block_through(getattr(card, "image", None), on)
            self._set_block_through(getattr(card, "table", None), on)

    def card_for(self, part_id, connector_id):
        for card in self._cards:
            if card.part_id == part_id and card.connector_id == connector_id:
                return card
        return None

    def card_centers(self):
        out = []
        for b in self._image_blocks:
            try:
                if b.isVisible():
                    out.append(QPointF(b.geometry().center()))
            except RuntimeError:
                continue
        return out

    def _center_tol(self):
        """图片中心吸附容差：屏幕 ≥24px，按当前缩放换算到画布坐标。"""
        zoom = max(0.2, float(getattr(self, "view_zoom", 1.0) or 1.0))
        return max(12.0, 24.0 / zoom)

    def _center_near(self, pos, tol=None):
        tol = self._center_tol() if tol is None else tol
        best = None
        for c in self.card_centers():
            d = math.hypot(c.x() - pos.x(), c.y() - pos.y())
            if d <= tol and (best is None or d < best[0]):
                best = (d, QPointF(c))
        return best[1] if best else None

    # ---------- 选中 / 整体移动 ----------
    @property
    def selected_connection(self):
        """1：当前选中的连接点 (bundle_index, key)；未选中时为 None。"""
        return self._conn_focus

    def select_card(self, card, additive=False, extend=False):
        """单击选中卡片；Ctrl 追加/取消，Shift 连续范围（按卡片顺序）。"""
        if card is None:
            return
        if not additive and not extend and card not in self._selected_cards:
            self._selected_bundle = None
            self.selected_segments = []
        if extend and self._selected_cards:
            try:
                a = self._cards.index(self._selected_cards[-1])
                b = self._cards.index(card)
                lo, hi = min(a, b), max(a, b)
                self._selected_cards = list(self._cards[lo:hi + 1])
            except ValueError:
                self._selected_cards = [card]
        elif additive:
            if card in self._selected_cards:
                self._selected_cards.remove(card)
            else:
                self._selected_cards.append(card)
        elif card not in self._selected_cards:
            self._selected_cards = [card]
        self._apply_selection()
        self.selection_changed.emit()

    def select_bundle(self, index, additive=False, extend=False):
        """选择模式下单击电缆 → 选中整条电缆，供 Delete / 工具栏删除按钮删除。"""
        try:
            index = int(index)
        except (TypeError, ValueError):
            return
        if not 0 <= index < len(self.bundles):
            return
        if self.break_fracs(self.bundles[index]):
            # 5/6：含连接点的电缆 = 独立段，禁止整条选中 / 整条移动
            self.select_segment(index, 0, additive=additive, extend=extend)
            return
        if extend and self._selected_bundle is not None:
            lo, hi = sorted((self._selected_bundle, index))
            segs = []
            for bi in range(lo, hi + 1):
                for si in range(len(self.bundle_segments(self.bundles[bi] or {}))):
                    segs.append((bi, si))
            self._selected_cards = []
            self.selected_segments = segs
            self._selected_bundle = index
        elif additive:
            self._selected_bundle = index
            for si in range(len(self.bundle_segments(self.bundles[index] or {}))):
                if (index, si) not in self.selected_segments:
                    self.selected_segments.append((index, si))
        else:
            self._selected_bundle = index
            self._selected_cards = []
            self.selected_segments = []
        self._apply_selection()
        self.update()
        self.selection_changed.emit()

    def select_segment(self, bi, si, additive=False, extend=False, *, anchor_pos=None):
        """按段选择：默认只选鼠标下方那一段；Ctrl 追加/取消，Shift 连续范围。"""
        try:
            bi, si = int(bi), int(si)
        except (TypeError, ValueError):
            return
        if not 0 <= bi < len(self.bundles):
            return
        if not 0 <= si < len(self.bundle_segments(self.bundles[bi])):
            return
        self._note_selection_anchor = (
            bi, si, self._note_anchor_fraction(bi, si, anchor_pos)
        ) if anchor_pos is not None else None
        if not additive and not extend:
            self._selected_cards = []
        if extend and self.selected_segments:
            last_bi = self.selected_segments[-1][0]
            lo, hi = sorted((last_bi, bi))
            segs = []
            for k in range(lo, hi + 1):
                for j in range(len(self.bundle_segments(self.bundles[k] or {}))):
                    segs.append((k, j))
            self.selected_segments = segs
        elif additive:
            key = (bi, si)
            if key in self.selected_segments:
                self.selected_segments.remove(key)
            else:
                self.selected_segments.append(key)
        else:
            self.selected_segments = [(bi, si)]
        # 5：断开的电缆只用段高亮，不给整条橙色光晕
        self._selected_bundle = (bi if self.selected_segments
                                 and not self.break_fracs(self.bundles[bi]) else None)
        self._apply_selection()
        self.update()
        self.selection_changed.emit()

    def has_selection(self):
        """23：当前是否存在任何选中态（供 Esc 统一退出选择）。"""
        return (bool(self._selected_cards) or self._selected_bundle is not None
                or bool(self.selected_segments) or self._conn_focus is not None
                or self._label_selected is not None or bool(self.selected_wires)
                or bool(self.graphics.selectedItems()))

    def clear_selection(self, *, keep_graphics=False):
        if not keep_graphics:
            self.graphics.clearSelection()
        changed = (bool(self._selected_cards) or self._selected_bundle is not None
                   or bool(self.selected_segments) or self._conn_focus is not None
                   or self._hover_conn is not None or self._label_selected is not None
                   or bool(self.selected_wires) or self._selected_text is not None)
        self._selected_cards = []
        self._selected_bundle = None
        self.selected_segments = []
        self._conn_focus = None
        self._hover_conn = None
        self._label_drag = None
        self._label_selected = None
        self._selected_text = None
        # 2：点图纸空白处 → 线号选择（列表选中态 + 画布高亮）一起清除
        self.set_selected_wires([])
        self._apply_selection()
        self.update()
        if changed:
            self.selection_changed.emit()

    def remove_bundle(self, index):
        """删除一条电缆（其分段长度标注随电缆一起消失）。

        28：删除不得清理任何已存在的连接点 —— 其它电缆的 break_fracs / 段长
        原样保留，也不做自动合并（合并只能走手动“合并”指令）。
        """
        if not 0 <= index < len(self.bundles):
            return False
        del self.bundles[index]
        self._selected_bundle = None
        self.selected_segments = []
        # 只补末端接点，不删除任何既有连接点
        self._refresh_endpoint_joints()
        self.update()
        self.bundles_changed.emit()
        return True

    @staticmethod
    def _join_subs(subs):
        """把连续的子折线拼回一条折线（去掉重复的公共端点）。"""
        out = []
        for sub in subs:
            for pt in sub or []:
                try:
                    x, y = float(pt[0]), float(pt[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if out and abs(out[-1][0] - x) < 0.5 and abs(out[-1][1] - y) < 0.5:
                    continue
                out.append([x, y])
        return out

    @staticmethod
    def _frac_of_point(pts, pt):
        """把折线外一点投影到折线上，返回沿总长的比例（0..1）。"""
        try:
            if hasattr(pt, "x"):
                px, py = float(pt.x()), float(pt.y())
            else:
                px, py = float(pt[0]), float(pt[1])
        except (TypeError, ValueError, IndexError, AttributeError):
            return 0.0
        lengths = []
        total = 0.0
        for i in range(len(pts) - 1):
            ln = math.hypot(float(pts[i + 1][0]) - float(pts[i][0]),
                            float(pts[i + 1][1]) - float(pts[i][1]))
            lengths.append(ln)
            total += ln
        if total < 0.001:
            return 0.0
        best = None
        acc = 0.0
        for i, ln in enumerate(lengths):
            if ln < 0.001:
                continue
            ax, ay = float(pts[i][0]), float(pts[i][1])
            bx, by = float(pts[i + 1][0]), float(pts[i + 1][1])
            t = max(0.0, min(1.0, ((px - ax) * (bx - ax)
                                   + (py - ay) * (by - ay)) / (ln * ln)))
            cx, cy = ax + t * (bx - ax), ay + t * (by - ay)
            d = math.hypot(px - cx, py - cy)
            if best is None or d < best[0]:
                best = (d, (acc + t * ln) / total)
            acc += ln
        return best[1] if best is not None else 0.0

    @staticmethod
    def _simplify_collinear(pts, tol=0.8):
        """去掉落在相邻两点连线上的多余共线折点（合并后只留真正的端点）。"""
        out = []
        for pt in (pts or []):
            try:
                x, y = float(pt[0]), float(pt[1])
            except (TypeError, ValueError, IndexError):
                continue
            if out and abs(out[-1][0] - x) < 0.5 and abs(out[-1][1] - y) < 0.5:
                continue
            out.append([x, y])
        if len(out) <= 2:
            return out
        simp = [out[0]]
        for i in range(1, len(out) - 1):
            ax, ay = simp[-1]
            bx, by = out[i]
            cx, cy = out[i + 1]
            ln = math.hypot(cx - ax, cy - ay)
            if ln < 0.01:
                continue
            d = abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) / ln
            if d > tol:
                simp.append([bx, by])
        simp.append(out[-1])
        return simp

    @staticmethod
    def _collinear_join(left_pts, right_pts):
        """断口两侧是否可连成同向直线（左末段与右首段共线且同向）。"""
        if len(left_pts) < 2 or len(right_pts) < 2:
            return False
        # 分段点由比例投影得到，可能落在顶点旁 0.001~0.5px，产生近零长度的重复边；
        # 取方向时跳过这些退化边，用端点附近第一个有效方向判定，避免把直角误判为共线。
        ax = ay = bx = by = 0.0
        for i in range(len(left_pts) - 1, 0, -1):
            ax = float(left_pts[i][0]) - float(left_pts[i - 1][0])
            ay = float(left_pts[i][1]) - float(left_pts[i - 1][1])
            if math.hypot(ax, ay) >= 0.5:
                break
        for i in range(0, len(right_pts) - 1):
            bx = float(right_pts[i + 1][0]) - float(right_pts[i][0])
            by = float(right_pts[i + 1][1]) - float(right_pts[i][1])
            if math.hypot(bx, by) >= 0.5:
                break
        la, lb = math.hypot(ax, ay), math.hypot(bx, by)
        if la < 0.001 or lb < 0.001:
            return False
        cross = ax * by - ay * bx
        dot = ax * bx + ay * by
        return abs(cross) / (la * lb) < 1e-6 and dot > 0

    @staticmethod
    def _sum_lengths(a, b):
        vals = [v for v in (a, b) if v is not None]
        return sum(vals) if vals else None

    def remove_segment(self, bi, si):
        """按段删除：断口两侧始终拆成两条独立电缆，不再自动合并。

        28：删除不清理任何连接点；两侧共线也不合并（合并只能手动操作）。
        """
        try:
            bi, si = int(bi), int(si)
        except (TypeError, ValueError):
            return False
        if not 0 <= bi < len(self.bundles):
            return False
        b = self.bundles[bi]
        segs = self.bundle_segments(b)
        if not 0 <= si < len(segs):
            return False
        if len(segs) <= 1:
            return self.remove_bundle(bi)
        colors = _segment_colors(b, len(segs))
        lens = list(b.get("seg_lengths") or [])
        if len(lens) != len(segs):
            lens = [None] * len(segs)
        hides = [bool(v) for v in (b.get("seg_len_hide") or [])]
        while len(hides) < len(segs):
            hides.append(False)
        old_breaks = self.break_points(b)
        notes = list(b.get("break_notes") or [])
        # 1：只丢弃与被删段相邻的两个断点；其余断点按新折线重算比例保留
        drop_idx = {k for k in (si - 1, si) if 0 <= k < len(old_breaks)}
        keep_all = [k for k in range(len(old_breaks)) if k not in drop_idx]

        def apply_breaks(nb, keep_ks):
            nb_pts = nb.get("points") or []
            fracs_new, notes_new = [], []
            for k in keep_ks:
                if not 0 <= k < len(old_breaks):
                    continue
                f = round(self._frac_of_point(nb_pts, old_breaks[k]), 6)
                if not (0.02 < f < 0.98):
                    continue
                fracs_new.append(f)
                notes_new.append(notes[k] if k < len(notes)
                                 else {"label": "", "label_off": [0.0, 0.0]})
            nb["break_fracs"] = fracs_new
            nb["break_notes"] = notes_new
            nb["seg_len_off"] = [[0.0, 0.0]
                                for _ in (nb.get("seg_lengths") or [])]

        left_subs = [s[0] for s in segs[:si]]
        right_subs = [s[0] for s in segs[si + 1:]]
        left_pts = self._join_subs(left_subs)
        right_pts = self._join_subs(right_subs)

        if not left_pts:
            # 删除首段：剩下的一截仍存在，但起点不再挂接插头 → 线号清空
            b["points"] = right_pts
            b["seg_lengths"] = lens[si + 1:]
            b["segment_colors"] = colors[si + 1:]
            b["seg_len_hide"] = hides[si + 1:]
            apply_breaks(b, keep_all)
            b["anchor_start"] = None
            b["wire"] = ""
            b["wires"] = []
        elif not right_pts:
            # 删除末段：终点解除挂接，线号清空
            b["points"] = left_pts
            b["seg_lengths"] = lens[:si]
            b["segment_colors"] = colors[:si]
            b["seg_len_hide"] = hides[:si]
            apply_breaks(b, keep_all)
            b["anchor_end"] = None
            b["wire"] = ""
            b["wires"] = []
        else:
            # 28：断成两截，不自动重连（即使共线也保持两条）；原电缆保留左半，新增右半
            orig_end = b.get("anchor_end")
            right = dict(b)
            b["points"] = left_pts
            b["seg_lengths"] = lens[:si]
            b["segment_colors"] = colors[:si]
            b["seg_len_hide"] = hides[:si]
            apply_breaks(b, [k for k in keep_all if k < si - 1])
            b["anchor_end"] = None
            right["uid"] = str(uuid.uuid4())
            right["points"] = right_pts
            right["seg_lengths"] = lens[si + 1:]
            right["segment_colors"] = colors[si + 1:]
            right["seg_len_hide"] = hides[si + 1:]
            apply_breaks(right, [k for k in keep_all if k > si])
            right["anchor_start"] = None
            right["anchor_end"] = orig_end
            right["wires"] = list(b.get("wires") or [])
            self.bundles.insert(bi + 1, right)
        # 27：只补末端连接点，不删除任何既有连接点
        self._refresh_endpoint_joints()
        self._selected_bundle = None
        self.selected_segments = []
        self.update()
        self.bundles_changed.emit()
        return True

    def detach_anchored_end(self, bi, which):
        """只移除锚定插头的那一端段，其余段连同断点 / 段长一起保留重建。

        28：删除端段时不合并任何剩余段（即使共线），也不清理任何连接点。
        """
        try:
            bi = int(bi)
        except (TypeError, ValueError):
            return False
        if not 0 <= bi < len(self.bundles):
            return False
        b = self.bundles[bi]
        segs = self.bundle_segments(b)
        if not segs:
            return False
        if len(segs) <= 1:
            return self.remove_bundle(bi)
        si = 0 if which == "start" else len(segs) - 1
        lens = list(b.get("seg_lengths") or [])
        if len(lens) != len(segs):
            lens = [None] * len(segs)
        offs = [list(v) for v in (b.get("seg_len_off") or [])]
        while len(offs) < len(segs):
            offs.append([0.0, 0.0])
        hides = list(b.get("seg_len_hide") or [])
        while len(hides) < len(segs):
            hides.append(False)
        notes = list(b.get("break_notes") or [])
        old_breaks = self.break_points(b)
        if which == "start":
            subs = [s[0] for s in segs[1:]]
            keep_lens, keep_offs, keep_hides = lens[1:], offs[1:], hides[1:]
            keep_idx = list(range(1, len(segs) - 1))
            anchor_key = "anchor_start"
        else:
            subs = [s[0] for s in segs[:-1]]
            keep_lens, keep_offs, keep_hides = lens[:-1], offs[:-1], hides[:-1]
            keep_idx = list(range(0, len(segs) - 2))
            anchor_key = "anchor_end"
        # 分段点由比例投影得到，可能在折角旁留下 0.2~0.8px 的退化短线；
        # 先清理各段内部的多余折点，避免这些短线影响后续交互。
        subs = [self._simplify_collinear(s) for s in subs]
        keep_breaks = [old_breaks[k] if 0 <= k < len(old_breaks) else None
                       for k in keep_idx]
        keep_notes = [notes[k] if k < len(notes)
                      else {"label": "", "label_off": [0.0, 0.0]} for k in keep_idx]
        pts = self._join_subs(subs)
        b["points"] = pts
        colors = _segment_colors(b, len(segs))
        b["segment_colors"] = colors[1:] if which == "start" else colors[:-1]
        b["seg_lengths"] = keep_lens
        b["break_fracs"] = [round(f, 6) for f in
                            (self._frac_of_point(pts, pt) for pt in keep_breaks
                             if pt is not None) if 0.02 < f < 0.98]
        b["break_notes"] = keep_notes
        b["seg_len_off"] = [list(v) for v in keep_offs]
        b["seg_len_hide"] = [bool(v) for v in keep_hides]
        b[anchor_key] = None
        # 27：只补末端连接点，不删除任何既有连接点
        self._refresh_endpoint_joints()
        self._selected_bundle = None
        self.selected_segments = []
        self.update()
        self.bundles_changed.emit()
        return True

    def delete_connection(self, bi, key):
        """Delete 连接点：break 删除并在共线时合并折点；anchor 仅解挂（不改原理图）。"""
        try:
            bi = int(bi)
        except (TypeError, ValueError):
            return False
        if not 0 <= bi < len(self.bundles):
            return False
        b = self.bundles[bi]
        if not isinstance(key, str):
            return False
        if key in ("anchor_start", "anchor_end"):
            if not b.get(key):
                return False
            b[key] = None
        elif key.startswith("break:"):
            try:
                idx = int(key.split(":", 1)[1])
            except (TypeError, ValueError):
                return False
            fracs = list(b.get("break_fracs") or [])
            notes = list(b.get("break_notes") or [])
            if not 0 <= idx < len(fracs):
                return False
            bps = self.break_points(b)
            remain = [(j, bps[j], notes[j] if j < len(notes) else {})
                      for j in range(len(bps)) if j != idx]
            fracs.pop(idx)
            if 0 <= idx < len(notes):
                notes.pop(idx)
            pts = [[float(p[0]), float(p[1])] for p in (b.get("points") or [])]
            target = bps[idx] if 0 <= idx < len(bps) else None
            vi = None
            if target is not None:
                for i, p in enumerate(pts):
                    if math.hypot(p[0] - target.x(), p[1] - target.y()) < 0.5:
                        vi = i
                        break
            merged_vertex = False
            if vi is not None and 0 < vi < len(pts) - 1:
                ax, ay = pts[vi][0] - pts[vi - 1][0], pts[vi][1] - pts[vi - 1][1]
                bx, by = pts[vi + 1][0] - pts[vi][0], pts[vi + 1][1] - pts[vi][1]
                la, lb = math.hypot(ax, ay), math.hypot(bx, by)
                if la > 0.001 and lb > 0.001:
                    cross = ax * by - ay * bx
                    dot = ax * bx + ay * by
                    if abs(cross) / (la * lb) < 1e-6 and dot > 0:
                        pts.pop(vi)
                        merged_vertex = True
            lens = list(b.get("seg_lengths") or [])
            if len(lens) != len(bps) + 1:
                lens = [None] * (len(bps) + 1)
            new_lens = (lens[:idx] + [self._sum_lengths(lens[idx], lens[idx + 1])]
                        + lens[idx + 2:])
            b["points"] = pts
            colors = _segment_colors(b, len(bps) + 1)
            b["segment_colors"] = (
                colors[:idx] + [colors[idx] or colors[idx + 1]] + colors[idx + 2:])
            b["seg_lengths"] = new_lens
            b["break_fracs"] = [round(self._frac_of_point(pts, pt), 6)
                                for _j, pt, _n in remain]
            b["break_notes"] = [n for _j, _pt, n in remain]
            b["seg_len_off"] = [[0.0, 0.0] for _ in new_lens]
            if not merged_vertex:
                # 折角保留时也要清掉与它对应的旧标注偏移（断点数量已减一）
                b["break_fracs"] = [round(self._frac_of_point(pts, pt), 6)
                                    for _j, pt, _n in remain]
        else:
            return False
        # 28：只删除用户点名的这个连接点，不连带清理其它任何连接点
        self._conn_focus = None
        self._hover_conn = None
        self._apply_selection()
        self.update()
        self.bundles_changed.emit()
        return True

    # ---------- 28：手动分离 / 合并 ----------
    def split_bundle_at(self, pos):
        """在 pos 命中的线段处切一刀：形成两个分段，两段长度清空待填。

        只新增连接点，不删除任何既有连接点。
        """
        found = self._segment_at(pos)
        if found is None:
            return False
        bi, _, pt = found
        b = self.bundles[bi]
        pts = [[float(p[0]), float(p[1])] for p in (b.get("points") or [])]
        if len(pts) < 2:
            return False
        frac = round(self._frac_of_point(pts, pt), 6)
        if not self._insert_bundle_break(b, frac):
            return False
        self._refresh_endpoint_joints()
        self.update()
        self.bundles_changed.emit()
        return True

    def _insert_bundle_break(self, b, frac):
        """Insert a junction and reset only the segment split by it."""
        old = list(self.break_fracs(b))
        if not 0.02 < frac < 0.98:
            return False
        if any(abs(frac - f) <= 0.01 for f in old):
            return False
        idx = sum(f < frac for f in old)
        lens = list(b.get("seg_lengths") or [])
        if len(lens) != len(old) + 1:
            lens = [None] * (len(old) + 1)
        offs = [list(v) for v in (b.get("seg_len_off") or [])]
        while len(offs) < len(lens):
            offs.append([0.0, 0.0])
        hides = [bool(v) for v in (b.get("seg_len_hide") or [])]
        while len(hides) < len(lens):
            hides.append(False)
        notes = list(b.get("break_notes") or [])
        while len(notes) < len(old):
            notes.append({"label": "", "label_off": [0.0, 0.0]})
        new_fracs = old[:idx] + [frac] + old[idx:]
        _remap_segment_colors(b, old, new_fracs)
        b["break_fracs"] = new_fracs
        b["break_notes"] = (notes[:idx]
                            + [{"label": "", "label_off": [0.0, 0.0]}]
                            + notes[idx:])
        b["seg_lengths"] = lens[:idx] + [None, None] + lens[idx + 1:]
        b["seg_len_off"] = offs[:idx] + [[0.0, 0.0], [0.0, 0.0]] + offs[idx + 1:]
        b["seg_len_hide"] = hides[:idx] + [False, False] + hides[idx + 1:]
        return True

    def _point_used_by_others(self, pos, exclude=None, tol=CONNECT_TOL):
        """pos 处是否还有其它电缆的顶点 / 断点 / 锚点（合并后判断分支是否还在）。"""
        for b in self.bundles:
            if b is exclude or not isinstance(b, dict):
                continue
            for p in (b.get("points") or []):
                if math.hypot(float(p[0]) - pos.x(), float(p[1]) - pos.y()) <= tol:
                    return True
            for bp in self.break_points(b):
                if math.hypot(bp.x() - pos.x(), bp.y() - pos.y()) <= tol:
                    return True
            for key in ("anchor_start", "anchor_end"):
                a = b.get(key)
                ep = self.anchor_point(a) if isinstance(a, dict) else None
                if ep is not None and math.hypot(ep.x() - pos.x(),
                                                 ep.y() - pos.y()) <= tol:
                    return True
        return False

    @staticmethod
    def _is_straight_seg(sub, tol=1.5):
        """子折线是否是一条直线段（中间顶点都落在首尾连线上）。"""
        if len(sub) < 2:
            return False
        ax, ay = float(sub[0][0]), float(sub[0][1])
        bx, by = float(sub[-1][0]), float(sub[-1][1])
        ln = math.hypot(bx - ax, by - ay)
        if ln < 0.5:
            return False
        for p in sub[1:-1]:
            d = abs((float(p[0]) - ax) * (by - ay)
                    - (float(p[1]) - ay) * (bx - ax)) / ln
            if d > tol:
                return False
        return True

    @classmethod
    def _merge_geometry(cls, sub1, sub2, tol=CONNECT_TOL):
        """合并的唯一判定：两段「已连接 + 平行」。

        只按几何判断（端点在连接点处相接、方向平行且各自朝接点外侧延伸），
        不依赖 break_fracs 等手动断点标记。返回 (far1, shared, far2)；否则 None。
        平行且共用接点 ⇒ 两段必然共线，因此合并结果就是 far1→far2 的直线。
        """
        if not (cls._is_straight_seg(sub1) and cls._is_straight_seg(sub2)):
            return None
        for i in (0, -1):
            for j in (0, -1):
                a = sub1[i]
                b = sub2[j]
                if math.hypot(float(a[0]) - float(b[0]),
                              float(a[1]) - float(b[1])) > tol:
                    continue
                far1 = sub1[-1] if i == 0 else sub1[0]
                far2 = sub2[-1] if j == 0 else sub2[0]
                v1 = (float(far1[0]) - float(a[0]), float(far1[1]) - float(a[1]))
                v2 = (float(far2[0]) - float(b[0]), float(far2[1]) - float(b[1]))
                l1, l2 = math.hypot(*v1), math.hypot(*v2)
                if l1 < 0.5 or l2 < 0.5:
                    continue
                cross = abs(v1[0] * v2[1] - v1[1] * v2[0]) / (l1 * l2)
                dot = (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
                # 平行（叉积≈0）且各自向接点外侧延伸（点积<0）
                if cross <= 0.02 and dot < 0:
                    return ([float(far1[0]), float(far1[1])],
                            QPointF(float(a[0]), float(a[1])),
                            [float(far2[0]), float(far2[1])])
        return None

    @staticmethod
    def _purge_joint_at(bundle, pos, tol=CONNECT_TOL):
        """合并取消接点后，清掉该位置残留的末端接点标记。"""
        joints = bundle.get("joint_pts")
        if not joints:
            return
        kept = []
        for v in joints:
            try:
                x, y = float(v[0]), float(v[1])
            except (TypeError, ValueError, IndexError):
                continue
            if math.hypot(x - pos.x(), y - pos.y()) <= tol:
                continue
            kept.append([x, y])
        if kept:
            bundle["joint_pts"] = kept
        else:
            bundle.pop("joint_pts", None)

    @staticmethod
    def _bundle_main_wire(bundle):
        """电缆当前线标用的线号：优先 `wire`，缺失时取 `wires` 里第一个。"""
        if not isinstance(bundle, dict):
            return ""
        main = str(bundle.get("wire") or "").strip()
        if main:
            return main
        for w in bundle.get("wires") or []:
            s = str(w or "").strip()
            if s:
                return s
        return ""

    def _ask_merge_designation(self, names):
        """合并前收集各段线号；有多个不同线号时交给主窗口选择。

        返回 (保留的线号, 是否取消)。规则与原理图并线一致：
        - 只有一个线号 / 一段无号 → 直接沿用，不弹窗；
        - 多个不同线号 → 弹窗选择（可取消）；
        - 没有可用的选择回调（纯脚本环境）时沿用第一个，保持旧行为。
        """
        uniq = []
        for n in names:
            s = str(n or "").strip()
            if s and s not in uniq:
                uniq.append(s)
        if len(uniq) <= 1:
            return (uniq[0] if uniq else ""), False
        cb = getattr(self, "merge_designation_cb", None)
        if cb is None:
            return uniq[0], False
        choice = cb(uniq)
        if not choice:
            return "", True
        return str(choice), False

    def merge_pick_at(self, pos):
        """合并模式：按“独立段”点选，两次点选只合并被点中的那两段。

        29：不再按整条电缆选取 —— 连接点（break_fracs）之间的每一段各自独立，
        第一次点选只高亮该段；第二次点选按段合并（同缆相邻段 / 跨缆相接段）。
        """
        found = self._segment_at(pos)
        if found is None:
            return False
        bi, si = found[0], found[1]
        if not 0 <= bi < len(self.bundles):
            return False
        if self._merge_first is None:
            self._merge_first = (bi, si)
            self._selected_cards = []
            self._selected_bundle = None
            self.selected_segments = [(bi, si)]
            self._apply_selection()
            self.update()
            return True
        if self._merge_first == (bi, si):
            return False
        first = self._merge_first
        self._merge_first = None
        self._selected_bundle = None
        self.selected_segments = []
        ok, msg = self.merge_picked_segments(first, (bi, si))
        self._apply_selection()
        self.update()
        if not ok:
            self.show_hud(msg or i18n.tr("这两段没有相接，无法合并"))
        return ok

    def merge_picked_segments(self, sel1, sel2):
        """按段合并：sel = (电缆索引, 段索引)。返回 (是否成功, 失败提示或 None)。

        30：唯一条件是「已连接 + 平行」——几何相接且方向共线即可合并，
        不再要求两段由手动分离产生（不依赖 break_fracs 标记）。
        """
        try:
            bi1, si1 = int(sel1[0]), int(sel1[1])
            bi2, si2 = int(sel2[0]), int(sel2[1])
        except (TypeError, ValueError, IndexError):
            return False, None
        if not (0 <= bi1 < len(self.bundles)) or not (0 <= bi2 < len(self.bundles)):
            return False, None
        if bi1 == bi2:
            if abs(si1 - si2) != 1:
                return False, i18n.tr("只有已连接且平行的两段才能合并")
            return self._merge_adjacent_segments(bi1, min(si1, si2))
        segs1 = self.bundle_segments(self.bundles[bi1])
        segs2 = self.bundle_segments(self.bundles[bi2])
        if not (0 <= si1 < len(segs1)) or not (0 <= si2 < len(segs2)):
            return False, None
        # 先判几何：不能合并就不该弹线号选择窗
        if self._merge_geometry(
                [[float(p[0]), float(p[1])] for p in segs1[si1][0]],
                [[float(p[0]), float(p[1])] for p in segs2[si2][0]]) is None:
            return False, i18n.tr("只有已连接且平行的两段才能合并")
        # 39：合并前收集两段线号；不同则由用户选择保留哪个（与原理图并线一致）
        chosen, cancelled = self._ask_merge_designation([
            self._bundle_main_wire(self.bundles[bi1]),
            self._bundle_main_wire(self.bundles[bi2])])
        if cancelled:
            return False, i18n.tr("已取消合并")
        if len(segs1) == 1 and len(segs2) == 1:
            if self.merge_bundles(bi1, bi2, designation=chosen):
                return True, None
            return False, i18n.tr("只有已连接且平行的两段才能合并")
        return self._merge_segment_pair((bi1, si1), (bi2, si2),
                                        designation=chosen)

    def _merge_adjacent_segments(self, bi, lo):
        """同一条电缆的相邻两段合并：接点取消、合并段长度重置。

        30：判定只看几何（已连接 + 平行）。折点若不是直线（有拐角）自然不合规；
        若连接点两侧共线（T 型线被删掉竖段后剩下的两截），即使该点曾是折点也可合并。
        """
        if not 0 <= bi < len(self.bundles):
            return False, None
        b = self.bundles[bi]
        segs = self.bundle_segments(b)
        if not (0 <= lo < len(segs) - 1):
            return False, None
        sub1 = [[float(p[0]), float(p[1])] for p in segs[lo][0]]
        sub2 = [[float(p[0]), float(p[1])] for p in segs[lo + 1][0]]
        geo = self._merge_geometry(sub1, sub2)
        if geo is None:
            return False, i18n.tr("只有已连接且平行的两段才能合并")
        far1, shared, far2 = geo
        if self._point_used_by_others(shared, exclude=b):
            # 该接点上仍有分支电缆 → 连接点不能消失，拒绝合并
            return False, i18n.tr("该连接点还有分支，无法合并")
        # 合并后的折线：接点作为内部点被共线消去（取消连接点）
        pts = self._join_subs([s[0] for s in segs[:lo]]
                              + [[far1, far2]]
                              + [s[0] for s in segs[lo + 2:]])
        old_breaks = self.break_points(b)
        notes = list(b.get("break_notes") or [])
        fracs, new_notes = [], []
        for k, bp in enumerate(old_breaks):
            if math.hypot(bp.x() - shared.x(), bp.y() - shared.y()) <= CONNECT_TOL:
                continue
            f = round(self._frac_of_point(pts, bp), 6)
            if not (0.02 < f < 0.98):
                continue
            fracs.append(f)
            new_notes.append(notes[k] if k < len(notes)
                             else {"label": "", "label_off": [0.0, 0.0]})
        lens = list(b.get("seg_lengths") or [])
        if len(lens) != len(segs):
            lens = [None] * len(segs)
        offs = [list(v) for v in (b.get("seg_len_off") or [])]
        while len(offs) < len(segs):
            offs.append([0.0, 0.0])
        hides = [bool(v) for v in (b.get("seg_len_hide") or [])]
        while len(hides) < len(segs):
            hides.append(False)
        b["points"] = pts
        b["break_fracs"] = fracs
        b["break_notes"] = new_notes
        colors = _segment_colors(b, len(segs))
        b["segment_colors"] = (
            colors[:lo] + [colors[lo] or colors[lo + 1]] + colors[lo + 2:])
        b["seg_lengths"] = lens[:lo] + [None] + lens[lo + 2:]
        b["seg_len_off"] = offs[:lo] + [[0.0, 0.0]] + offs[lo + 2:]
        b["seg_len_hide"] = hides[:lo] + [False] + hides[lo + 2:]
        self._purge_joint_at(b, shared)
        self._refresh_endpoint_joints()
        self.update()
        self.bundles_changed.emit()
        return True, None

    def merge_bundles(self, i, j, designation=None):
        """合并两条电缆：只允许「已连接 + 平行」的两条合并。

        30：合并后接点取消（两条共线接成一条直线），线束长度全部重置。
        39：designation = 用户在两段线号不同时选择保留的线号；写入合并结果
        并锁定（wire_manual），避免刷新时被 `_sync_auto_wires` 改名。
        """
        if i == j or not (0 <= i < len(self.bundles)) or not (0 <= j < len(self.bundles)):
            return False
        b1, b2 = self.bundles[i], self.bundles[j]
        p1 = [[float(p[0]), float(p[1])] for p in (b1.get("points") or [])]
        p2 = [[float(p[0]), float(p[1])] for p in (b2.get("points") or [])]
        geo = self._merge_geometry(p1, p2)
        if geo is None:
            return False
        far1, shared, far2 = geo

        def _anchor_at(bundle, pts, far):
            if math.hypot(float(pts[0][0]) - far[0],
                          float(pts[0][1]) - far[1]) <= CONNECT_TOL:
                return bundle.get("anchor_start")
            return bundle.get("anchor_end")

        a_anchor = _anchor_at(b1, p1, far1)
        b_anchor = _anchor_at(b2, p2, far2)
        pts = [list(far1), list(far2)]
        # 各自内部的其它连接点保留；共同接点是本次合并唯一允许消失的点
        keep = []
        for src in (b1, b2):
            notes = list(src.get("break_notes") or [])
            for k, bp in enumerate(self.break_points(src)):
                if math.hypot(bp.x() - shared.x(), bp.y() - shared.y()) <= CONNECT_TOL:
                    continue
                keep.append((bp, notes[k] if k < len(notes) else {}))
        remain = []
        for bp, note in keep:
            f = self._frac_of_point(pts, bp)
            if 0.02 < f < 0.98:
                remain.append((round(f, 6), note))
        remain.sort(key=lambda kv: kv[0])
        fracs = [f for f, _n in remain]
        merged = dict(b1)
        if b2.get("continuous_polyline"):
            merged["continuous_polyline"] = True
        merged["uid"] = str(uuid.uuid4())
        merged["points"] = pts
        merged["break_fracs"] = fracs
        merged["break_notes"] = [dict(n or {}) for _f, n in remain]
        merged["seg_lengths"] = [None] * (len(fracs) + 1)
        merged["seg_len_off"] = [[0.0, 0.0] for _ in range(len(fracs) + 1)]
        merged["seg_len_hide"] = [False] * (len(fracs) + 1)
        merged["anchor_start"] = a_anchor
        merged["anchor_end"] = b_anchor
        merged.pop("joint_pts", None)
        wires = []
        for src in (b1, b2):
            for w in (src.get("wires") or []):
                key = json.dumps(w, ensure_ascii=False, sort_keys=True)
                if all(json.dumps(x, ensure_ascii=False, sort_keys=True) != key
                       for x in wires):
                    wires.append(w)
        merged["wires"] = wires
        # 39：用户选择的线号优先；只有一段有号时直接沿用该号。
        # 线标完整依赖这个主号（颜色取标注色、线径取原理图），不能合并后丢号。
        pick = str(designation or "").strip()
        main = (pick or str(b1.get("wire") or "").strip()
                or str(b2.get("wire") or "").strip())
        merged["wire"] = main
        if pick:
            merged["wire_manual"] = pick
        self.bundles[i] = merged
        del self.bundles[j]
        # 共同接点上若仍有其它电缆分支 → 合并后保留该连接点（不允许自然消失）
        if self._point_used_by_others(shared, exclude=merged):
            f = round(self._frac_of_point(pts, shared), 6)
            if (0.02 < f < 0.98
                    and all(abs(f - x) > 0.001 for x in fracs)):
                order = sorted(list(fracs) + [f])
                pos_f = order.index(f)
                merged["break_fracs"] = order
                notes = [dict(n or {}) for n in (merged.get("break_notes") or [])]
                while len(notes) < len(fracs):
                    notes.append({"label": "", "label_off": [0.0, 0.0]})
                notes.insert(pos_f, {"label": "", "label_off": [0.0, 0.0]})
                merged["break_notes"] = notes
                merged["seg_lengths"] = [None] * (len(order) + 1)
                merged["seg_len_off"] = [[0.0, 0.0] for _ in range(len(order) + 1)]
                merged["seg_len_hide"] = [False] * (len(order) + 1)
        self._inherit_merged_colors(merged, (b1, b2))
        self._refresh_endpoint_joints()
        self.update()
        self.bundles_changed.emit()
        return True

    def _detach_segment(self, bi, si):
        """29：把第 si 段从电缆中摘出，原电缆剩余部分各自保留为独立电缆。

        返回被摘出的段信息 {"points", "anchor_start", "anchor_end", "wires", "wire",
        "auto"}；失败返回 None。断点 / 段长按 remove_segment 同口径重算。
        """
        if not 0 <= bi < len(self.bundles):
            return None
        b = self.bundles[bi]
        segs = self.bundle_segments(b)
        if not 0 <= si < len(segs):
            return None
        sub = [[float(p[0]), float(p[1])] for p in segs[si][0]]
        piece = {
            "points": sub,
            "anchor_start": b.get("anchor_start") if si == 0 else None,
            "anchor_end": b.get("anchor_end") if si == len(segs) - 1 else None,
            "wires": list(b.get("wires") or []),
            "wire": str(b.get("wire") or ""),
            "auto": bool(b.get("auto")),
            "draw_color": self.segment_render_color(b, si),
        }
        colors = _segment_colors(b, len(segs))
        lens = list(b.get("seg_lengths") or [])
        if len(lens) != len(segs):
            lens = [None] * len(segs)
        hides = [bool(v) for v in (b.get("seg_len_hide") or [])]
        while len(hides) < len(segs):
            hides.append(False)
        old_breaks = self.break_points(b)
        notes = list(b.get("break_notes") or [])
        keep_all = [k for k in range(len(old_breaks))
                    if k not in {si - 1, si}]

        def apply_breaks(nb, keep_ks):
            nb_pts = nb.get("points") or []
            fracs_new, notes_new = [], []
            for k in keep_ks:
                if not 0 <= k < len(old_breaks):
                    continue
                f = round(self._frac_of_point(nb_pts, old_breaks[k]), 6)
                if not (0.02 < f < 0.98):
                    continue
                fracs_new.append(f)
                notes_new.append(notes[k] if k < len(notes)
                                 else {"label": "", "label_off": [0.0, 0.0]})
            nb["break_fracs"] = fracs_new
            nb["break_notes"] = notes_new
            nb["seg_len_off"] = [[0.0, 0.0]
                                for _ in (nb.get("seg_lengths") or [])]

        left_pts = self._join_subs([s[0] for s in segs[:si]])
        right_pts = self._join_subs([s[0] for s in segs[si + 1:]])
        orig_end = b.get("anchor_end")
        if not left_pts and not right_pts:
            del self.bundles[bi]
        elif not left_pts:
            b["points"] = right_pts
            b["seg_lengths"] = lens[si + 1:]
            b["segment_colors"] = colors[si + 1:]
            b["seg_len_hide"] = hides[si + 1:]
            apply_breaks(b, keep_all)
            b["anchor_start"] = None
        elif not right_pts:
            b["points"] = left_pts
            b["seg_lengths"] = lens[:si]
            b["segment_colors"] = colors[:si]
            b["seg_len_hide"] = hides[:si]
            apply_breaks(b, keep_all)
            b["anchor_end"] = None
        else:
            right = dict(b)
            b["points"] = left_pts
            b["seg_lengths"] = lens[:si]
            b["segment_colors"] = colors[:si]
            b["seg_len_hide"] = hides[:si]
            apply_breaks(b, [k for k in keep_all if k < si - 1])
            b["anchor_end"] = None
            right["uid"] = str(uuid.uuid4())
            right["points"] = right_pts
            right["seg_lengths"] = lens[si + 1:]
            right["segment_colors"] = colors[si + 1:]
            right["seg_len_hide"] = hides[si + 1:]
            apply_breaks(right, [k for k in keep_all if k > si])
            right["anchor_start"] = None
            right["anchor_end"] = orig_end
            right["wires"] = list(b.get("wires") or [])
            self.bundles.insert(bi + 1, right)
        return piece

    def _merge_segment_pair(self, sel1, sel2, designation=None):
        """29/30：跨电缆只合并被点中的两个独立段，其余部分保持原样。

        两段必须已连接且平行（共线）；合并结果是一条新电缆（接点取消），段长重置。
        39：designation = 用户选择的合并后线号（两段线号不同时）；写入并锁定。
        """
        bi1, si1 = sel1
        bi2, si2 = sel2
        if bi1 == bi2 or not (0 <= bi1 < len(self.bundles)) \
                or not (0 <= bi2 < len(self.bundles)):
            return False, None
        segs1 = self.bundle_segments(self.bundles[bi1])
        segs2 = self.bundle_segments(self.bundles[bi2])
        if not (0 <= si1 < len(segs1)) or not (0 <= si2 < len(segs2)):
            return False, None
        sub1 = [[float(p[0]), float(p[1])] for p in segs1[si1][0]]
        sub2 = [[float(p[0]), float(p[1])] for p in segs2[si2][0]]
        geo = self._merge_geometry(sub1, sub2)
        if geo is None:
            return False, i18n.tr("只有已连接且平行的两段才能合并")
        far1, shared, far2 = geo
        uid2 = self.bundles[bi2].get("uid")
        piece1 = self._detach_segment(bi1, si1)
        if piece1 is None:
            return False, None
        bi2 = next((i for i, b in enumerate(self.bundles)
                    if b.get("uid") == uid2), None)
        if bi2 is None:
            return False, None
        piece2 = self._detach_segment(bi2, si2)
        if piece2 is None:
            return False, None

        def _piece_anchor(piece, sub, far):
            if math.hypot(float(sub[0][0]) - far[0],
                          float(sub[0][1]) - far[1]) <= CONNECT_TOL:
                return piece.get("anchor_start")
            return piece.get("anchor_end")

        pick = str(designation or "").strip()
        merged = {
            "uid": str(uuid.uuid4()),
            "points": [list(far1), list(far2)],
            "label": "",
            "wire": (pick
                     or str(piece1.get("wire") or "").strip()
                     or str(piece2.get("wire") or "").strip()),
            "wires": [],
            "auto": bool(piece1.get("auto") or piece2.get("auto")),
            "continuous_polyline": bool(piece1.get("continuous_polyline")
                                        or piece2.get("continuous_polyline")),
            "break_fracs": [],
            "break_notes": [],
            "seg_lengths": [None],
            "seg_len_off": [[0.0, 0.0]],
            "seg_len_hide": [False],
            "anchor_start": _piece_anchor(piece1, sub1, far1),
            "anchor_end": _piece_anchor(piece2, sub2, far2),
        }
        for src in (piece1, piece2):
            for w in (src.get("wires") or []):
                key = json.dumps(w, ensure_ascii=False, sort_keys=True)
                if all(json.dumps(x, ensure_ascii=False, sort_keys=True) != key
                       for x in merged["wires"]):
                    merged["wires"].append(w)
        if pick:
            merged["wire_manual"] = pick
        # 共享点若仍被其它电缆 / 剩余部分使用 → 保留该连接点（不允许自然消失）
        if self._point_used_by_others(shared, exclude=merged):
            f = round(self._frac_of_point(merged["points"], shared), 6)
            if 0.02 < f < 0.98:
                merged["break_fracs"] = [f]
                merged["break_notes"] = [{"label": "", "label_off": [0.0, 0.0]}]
                merged["seg_lengths"] = [None, None]
                merged["seg_len_off"] = [[0.0, 0.0], [0.0, 0.0]]
                merged["seg_len_hide"] = [False, False]
        self._inherit_merged_colors(merged, (piece1, piece2))
        self.bundles.append(merged)
        self._refresh_endpoint_joints()
        self.update()
        self.bundles_changed.emit()
        return True, None

    def _drop_break(self, bundle, idx):
        """删除第 idx 个黑断点：重算折线 / 断点比例 / 分段长度（共线折点自动合并）。"""
        bps = self.break_points(bundle)
        if not 0 <= idx < len(bps):
            return False
        fracs = list(bundle.get("break_fracs") or [])
        notes = list(bundle.get("break_notes") or [])
        pts = [[float(p[0]), float(p[1])] for p in (bundle.get("points") or [])]
        target = bps[idx]
        vi = None
        for i, p in enumerate(pts):
            if math.hypot(p[0] - target.x(), p[1] - target.y()) < 0.5:
                vi = i
                break
        if 0 <= idx < len(fracs):
            fracs.pop(idx)
        if 0 <= idx < len(notes):
            notes.pop(idx)
        if vi is not None and 0 < vi < len(pts) - 1:
            ax, ay = pts[vi][0] - pts[vi - 1][0], pts[vi][1] - pts[vi - 1][1]
            bx, by = pts[vi + 1][0] - pts[vi][0], pts[vi + 1][1] - pts[vi][1]
            la, lb = math.hypot(ax, ay), math.hypot(bx, by)
            if la > 0.001 and lb > 0.001:
                cross = ax * by - ay * bx
                dot = ax * bx + ay * by
                if abs(cross) / (la * lb) < 1e-6 and dot > 0:
                    pts.pop(vi)
        lens = list(bundle.get("seg_lengths") or [])
        if len(lens) != len(bps) + 1:
            lens = [None] * (len(bps) + 1)
        new_lens = (lens[:idx] + [self._sum_lengths(lens[idx], lens[idx + 1])]
                    + lens[idx + 2:])
        hides = list(bundle.get("seg_len_hide") or [])
        if hides:
            new_hide = (hides[:idx]
                        + [bool((hides[idx] if idx < len(hides) else False)
                                or (hides[idx + 1] if idx + 1 < len(hides) else False))]
                        + hides[idx + 2:])
        else:
            new_hide = []
        remain = bps[:idx] + bps[idx + 1:]
        bundle["points"] = pts
        colors = _segment_colors(bundle, len(bps) + 1)
        bundle["segment_colors"] = (
            colors[:idx] + [colors[idx] or colors[idx + 1]] + colors[idx + 2:])
        bundle["seg_lengths"] = new_lens
        bundle["seg_len_off"] = [[0.0, 0.0] for _ in new_lens]
        if hides:
            bundle["seg_len_hide"] = new_hide
        bundle["break_fracs"] = [round(self._frac_of_point(pts, pt), 6)
                                 for pt in remain]
        bundle["break_notes"] = notes
        return True

    def _iter_supports_in(self, bundles, bi, pos, tol=CONNECT_TOL):
        """世界快照中的支撑来源（供拖动候选的纯校验使用，不改动真实几何）。"""
        if not (0 <= bi < len(bundles)):
            return
        bundle = bundles[bi]
        if not isinstance(bundle, dict):
            return
        for j, other in enumerate(bundles):
            if j == bi or not isinstance(other, dict):
                continue
            pts = other.get("points") or []
            for i, p in enumerate(pts):
                try:
                    if math.hypot(float(p[0]) - pos.x(), float(p[1]) - pos.y()) <= tol:
                        kind = "endpoint" if i in (0, len(pts) - 1) else "vertex"
                        yield kind, other, i, (float(p[0]), float(p[1]))
                except (TypeError, ValueError, IndexError):
                    continue
            for i, bp in enumerate(self.break_points(other)):
                if math.hypot(bp.x() - pos.x(), bp.y() - pos.y()) <= tol:
                    yield "break", other, i, (bp.x(), bp.y())
            for key in ("anchor_start", "anchor_end"):
                a = other.get(key)
                ep = self.anchor_point(a) if isinstance(a, dict) else None
                if ep is not None and math.hypot(ep.x() - pos.x(),
                                                  ep.y() - pos.y()) <= tol:
                    yield "anchor", other, key, (ep.x(), ep.y())
        for key in ("anchor_start", "anchor_end"):
            a = bundle.get(key)
            ep = self.anchor_point(a) if isinstance(a, dict) else None
            if ep is not None and math.hypot(ep.x() - pos.x(), ep.y() - pos.y()) <= tol:
                yield "own_anchor", bundle, key, (ep.x(), ep.y())

    def _iter_break_supports(self, bundle, pos, tol=CONNECT_TOL):
        """断点位置的全部支撑来源（第 17 批统一口径，容差 CONNECT_TOL）。

        逐条返回 (kind, other, index, (x, y))：
        - endpoint：其它电缆的首 / 尾顶点（可随断点联动）；
        - vertex：其它电缆的内部折点（不可移动）；
        - break：其它电缆的断点（不可移动）；
        - anchor：其它电缆的设备锚点（不可移动）；
        - own_anchor：本缆锚点（不可移动）。
        `_point_supported()`、绘制 / 命中、孤立点清理与拖动保持连接都走这里。
        """
        bi = None
        for i, b in enumerate(self.bundles):
            if b is bundle:
                bi = i
                break
        if bi is None:
            return
        yield from self._iter_supports_in(self.bundles, bi, pos, tol)

    def _point_supported(self, bundle, pos, tol=CONNECT_TOL):
        """该断点位置是否仍有真实连接：其它电缆经过 / 断点重合 / 任一端锚点。"""
        return next(self._iter_break_supports(bundle, pos, tol), None) is not None

    def _break_candidates_near(self, verts, exclude=()):
        """26：删除几何前采样「其它电缆上与被删部分顶点重合的断点」。

        返回 [(bundle, (x, y)), …]；删除后只复查这些断点是否仍被支撑，
        不再全局重扫，避免连带改写无关电缆的分段与段长。
        """
        pts = []
        for p in verts or []:
            try:
                if hasattr(p, "x"):
                    pts.append((float(p.x()), float(p.y())))
                else:
                    pts.append((float(p[0]), float(p[1])))
            except (TypeError, ValueError, IndexError, AttributeError):
                continue
        if not pts:
            return []
        out = []
        for b in self.bundles:
            if not isinstance(b, dict) or any(b is e for e in exclude):
                continue
            for bp in self.break_points(b):
                if any(math.hypot(bp.x() - x, bp.y() - y) <= CONNECT_TOL
                       for x, y in pts):
                    out.append((b, (bp.x(), bp.y())))
        return out

    @staticmethod
    def _break_has_lengths(bundle, idx):
        """26：断点两侧是否已有录入段长（有则删线时不得合并丢掉已标注值）。"""
        lens = bundle.get("seg_lengths") or []
        for k in (idx, idx + 1):
            if not 0 <= k < len(lens):
                continue
            val = lens[k]
            if val in (None, ""):
                continue
            try:
                if float(val) > 0:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def prune_orphan_connections(self, candidates=None):
        """1：删除段 / 电缆后清掉孤立连接点（不再有其它电缆经过且不是锚点）。

        26：给定 `candidates` 时只复查这些断点（删除前采样），其它电缆的
        break_fracs / 段长不会被连带改写；两侧已有录入段长的断点一律保留，
        保证「已录入的段长标注值不因删线而改变」。
        未给 candidates 时保持原口径全局清理（供显式删除连接点使用）。
        """
        changed = False
        if candidates is not None:
            for b, (x, y) in candidates:
                if not any(b is e for e in self.bundles):
                    continue
                idx = None
                for i, bp in enumerate(self.break_points(b)):
                    if math.hypot(bp.x() - x, bp.y() - y) <= CONNECT_TOL:
                        idx = i
                        break
                if idx is None:
                    continue
                if self._point_supported(b, self.break_points(b)[idx]):
                    continue
                if self._break_has_lengths(b, idx):
                    continue
                if self._drop_break(b, idx):
                    changed = True
        else:
            for _ in range(8):
                round_changed = False
                for b in list(self.bundles):
                    if not isinstance(b, dict):
                        continue
                    idx = 0
                    while idx < len(self.break_points(b)):
                        pos = self.break_points(b)[idx]
                        if (self._point_supported(b, pos)
                                or self._break_has_lengths(b, idx)):
                            idx += 1
                            continue
                        if not self._drop_break(b, idx):
                            idx += 1
                        else:
                            round_changed = True
                changed = changed or round_changed
                if not round_changed:
                    break
        if changed:
            self.update()
            self.bundles_changed.emit()
        return changed

    def _conn_symbol_present(self, pos, tol=CONNECT_TOL):
        """27：pos 处是否已有可画的连接点符号（黑断点 / 红锚点）。

        供 `_refresh_endpoint_joints` 去重：已有符号就不重复补 joint。
        刻意不走 `is_connection_point`——它的“>=2 个端点”分支会在三线交汇时
        返回 True，导致三条线全部被跳过、黑点反而消失。
        """
        for b in self.bundles:
            if not isinstance(b, dict):
                continue
            for bp in self.break_points(b):
                if math.hypot(bp.x() - pos.x(), bp.y() - pos.y()) <= tol:
                    return True
            for key in ("anchor_start", "anchor_end"):
                a = b.get(key)
                ep = self.anchor_point(a) if isinstance(a, dict) else None
                if ep is not None and math.hypot(ep.x() - pos.x(),
                                                 ep.y() - pos.y()) <= tol:
                    return True
        return False

    def _refresh_endpoint_joints(self):
        """补末端连接点（端点↔端点），只增不减。

        28：连接点不会自然消失——删除 / 拖动 / 刷新 / 载入都不得清除既有
        `joint_pts`；这里只补上缺失的相接端点，清理由手动“合并”指令负责。
        删除 T 型三条线中的任意一条后，剩下两条在交点处仍是“端点↔端点”相接；
        `break_fracs` 无法表达端点位置的接点，必须补 `joint_pts` 才能保留黑点。
        """
        for b in self.bundles:
            if not isinstance(b, dict):
                continue
            pts = b.get("points") or []
            if len(pts) < 2:
                continue
            joints = []
            for p in list(b.get("joint_pts") or []):
                try:
                    joints.append([float(p[0]), float(p[1])])
                except (TypeError, ValueError, IndexError):
                    continue
            changed = False
            for p in (pts[0], pts[-1]):
                try:
                    pos = QPointF(float(p[0]), float(p[1]))
                except (TypeError, ValueError, IndexError):
                    continue
                if not self._is_other_endpoint(pos, exclude=b):
                    continue
                if self._conn_symbol_present(pos):
                    continue
                if any(math.hypot(float(q[0]) - pos.x(), float(q[1]) - pos.y())
                       <= CONNECT_TOL for q in joints):
                    continue
                joints.append([float(p[0]), float(p[1])])
                changed = True
            if changed or joints:
                b["joint_pts"] = joints
        self.update()

    def _end_connected(self, bundle, pi, tol=CONNECT_TOL):
        """16：端点 pi 是否“连到东西”（锚点 / 其它电缆的点、断点、锚点）。

        统一口径：3px（CONNECT_TOL），与连接点命中、孤立点清理共用。
        """
        pts = (bundle.get("points") or []) if isinstance(bundle, dict) else []
        if not (0 <= pi < len(pts)) or pi not in (0, len(pts) - 1):
            return False
        key = "anchor_start" if pi == 0 else "anchor_end"
        if isinstance(bundle.get(key), dict) and bundle.get(key):
            return True
        return self._end_touches_other(bundle, pi, tol)

    def _end_touches_other(self, bundle, pi, tol=CONNECT_TOL):
        """18：端点是否与其它电缆共点（顶点 / 断点 / 锚点，≤ tol）。

        只判“别的电缆”，不含本端锚点；供 `_end_connected` 与悬空端判定复用。
        """
        pts = (bundle.get("points") or []) if isinstance(bundle, dict) else []
        if not (0 <= pi < len(pts)) or pi not in (0, len(pts) - 1):
            return False
        try:
            x, y = float(pts[pi][0]), float(pts[pi][1])
        except (TypeError, ValueError, IndexError):
            return False
        for other in self.bundles:
            if other is bundle or not isinstance(other, dict):
                continue
            for p in (other.get("points") or []):
                try:
                    if math.hypot(float(p[0]) - x, float(p[1]) - y) <= tol:
                        return True
                except (TypeError, ValueError, IndexError):
                    continue
            for bp in self.break_points(other):
                if math.hypot(bp.x() - x, bp.y() - y) <= tol:
                    return True
            for k in ("anchor_start", "anchor_end"):
                ep = self.anchor_point(other.get(k)) if isinstance(other.get(k), dict) else None
                if ep is not None and math.hypot(ep.x() - x, ep.y() - y) <= tol:
                    return True
        return False

    def _anchor_drag_released(self, bi, bundle, pi):
        """18：整条拖动中锚定端已离开锚点（> ANCHOR_KEEP_TOL）→ 实时视为悬空。

        与 `_reconcile_whole_drag_anchors()` 同一口径：>3px 松手会解挂，
        因此拖动过程中该端应先显示成未连接（小叉），红点继续隐藏。
        """
        if self._bundle_drag is None or self._bundle_drag[0] != bi:
            return False
        key = "anchor_start" if pi == 0 else "anchor_end"
        anchor = bundle.get(key) if isinstance(bundle, dict) else None
        if not isinstance(anchor, dict) or not anchor:
            return False
        ep = self.anchor_point(anchor)
        if ep is None:
            return False
        pts = bundle.get("points") or []
        try:
            return math.hypot(float(pts[pi][0]) - ep.x(),
                              float(pts[pi][1]) - ep.y()) > ANCHOR_KEEP_TOL
        except (TypeError, ValueError, IndexError):
            return False

    def _end_dangling(self, bundle, bi, pi, tol=CONNECT_TOL):
        """18：端点是否真正悬空（未锚接且不与其它电缆共点）。"""
        pts = (bundle.get("points") or []) if isinstance(bundle, dict) else []
        if not (0 <= pi < len(pts)) or pi not in (0, len(pts) - 1):
            return False
        key = "anchor_start" if pi == 0 else "anchor_end"
        anchor = bundle.get(key)
        anchored = isinstance(anchor, dict) and bool(anchor)
        if anchored and not self._anchor_drag_released(bi, bundle, pi):
            return False
        return not self._end_touches_other(bundle, pi, tol)

    def _dangling_ends(self, bundle, bi):
        """18：返回该电缆悬空端点的索引列表（`[0]` / `[n-1]` 组合）。"""
        pts = (bundle.get("points") or []) if isinstance(bundle, dict) else []
        if len(pts) < 2:
            return []
        return [pi for pi in (0, len(pts) - 1)
                if self._end_dangling(bundle, bi, pi)]

    def bundle_both_ends_connected(self, bundle):
        """16：两端都连到东西（锚点或接点）→ 整条与所有折点都不可拖。"""
        pts = (bundle.get("points") or []) if isinstance(bundle, dict) else []
        if len(pts) < 2:
            return False
        return (self._end_connected(bundle, 0)
                and self._end_connected(bundle, len(pts) - 1))

    def _has_fixed_connection(self, bundle):
        points = bundle.get("points") or []
        return bool(points and (self.break_fracs(bundle) or self.joint_points(bundle)
                                or self._end_connected(bundle, 0)
                                or self._end_connected(bundle, len(points) - 1)))

    def point_locked(self, bi, pi):
        """Connected cables permit only extension from a free endpoint."""
        if not (0 <= bi < len(self.bundles)):
            return True
        bundle = self.bundles[bi]
        pts = bundle.get("points") or []
        if not (0 <= pi < len(pts)):
            return True
        if not self._has_fixed_connection(bundle):
            return False
        return (pi not in (0, len(pts) - 1) or self._end_connected(bundle, pi)
                or self.bundle_both_ends_connected(bundle))

    def _extend_free_end(self, bi, pi, cursor):
        bundle = self.bundles[bi]
        if self._drag_snapshot is None or self._drag_snapshot[0] != bi:
            return False
        original = self._drag_snapshot[1]
        if len(original) < 2:
            return False
        end = QPointF(*original[pi])
        neighbor = QPointF(*original[1 if pi == 0 else -2])
        ray = end - neighbor
        length = math.hypot(ray.x(), ray.y())
        if length <= 1e-6:
            return False
        extra = max(0.0, QPointF.dotProduct(cursor - end, ray) / length)
        target = end + ray * (extra / length)
        candidate = [list(point) for point in original]
        candidate[pi] = [target.x(), target.y()]
        world = self._build_drag_world(bi, candidate, ())
        cuts = [self._frac_of_point(candidate, p) for p in self.break_points(bundle)]
        if any(not 0.02 < f < 0.98 for f in cuts):
            return False
        if self._world_drag_blocked(world, {bi}):
            return False
        bundle["points"] = candidate
        if cuts:
            bundle["break_fracs"] = cuts
        self.update()
        return True

    def _reconcile_whole_drag_anchors(self, bi):
        """15：整条拖动松手后校正锚点。

        单端锚接的电缆现在允许整条拖动：端点仍贴近锚点（≤ANCHOR_KEEP_TOL）
        就吸回锚点继续保持连接；走远了则解挂，避免留下“红点漂在半空”或
        下次卡片同步时把线突然拽弯。
        """
        if not 0 <= bi < len(self.bundles):
            return False
        b = self.bundles[bi]
        pts = b.get("points") or []
        if len(pts) < 2:
            return False
        changed = False
        for key, idx in (("anchor_start", 0), ("anchor_end", -1)):
            anchor = b.get(key)
            if not isinstance(anchor, dict):
                continue
            ep = self.anchor_point(anchor)
            if ep is None:
                continue
            end = pts[idx]
            if math.hypot(end[0] - ep.x(), end[1] - ep.y()) <= ANCHOR_KEEP_TOL:
                if abs(end[0] - ep.x()) > 0.01 or abs(end[1] - ep.y()) > 0.01:
                    pts[idx] = [ep.x(), ep.y()]
                    b["points"] = pts
                    changed = True
            else:
                b.pop(key, None)
                changed = True
        return changed

    def delete_selection(self):
        """Delete 键：一次性删除所有选中对象（标注/连接点/段/电缆/卡片）。

        33：不再“删到第一类就返回”。删除顺序固定为
        标注 → 连接点 → 局部段（同一条电缆从后往前）→ 整条电缆（索引从大到小）
        → 卡片，保证先删某类不会让其余选中对象失效或删错。
        """
        selected_graphics = self.graphics.selectedItems()
        for item in selected_graphics:
            self.graphics.removeItem(item)
        if selected_graphics:
            self.graphics.mark_dirty()
            self.graphics.commit()
        done = bool(selected_graphics)
        if self._label_selected is not None:
            done = self.delete_selected_label() or done
        if self._conn_focus is not None:
            bi, key = self._conn_focus
            done = self.delete_connection(bi, key) or done
        # 把选中的段分成「整条电缆」与「局部段」：整条删除走 remove_bundle，
        # 只有真正的局部段才对同一电缆按段倒序删除，避免索引错位。
        whole, partial = set(), {}
        for bi, si in sorted({tuple(p) for p in self.selected_segments}):
            if not 0 <= bi < len(self.bundles):
                continue
            segs = self.bundle_segments(self.bundles[bi])
            if len(segs) <= 1:
                whole.add(bi)
            else:
                partial.setdefault(bi, set()).add(si)
        for bi in list(partial):
            if bi in whole or not 0 <= bi < len(self.bundles):
                continue
            if len(partial[bi]) >= len(self.bundle_segments(self.bundles[bi])):
                whole.add(bi)
                partial.pop(bi, None)
        if self._selected_bundle is not None \
                and 0 <= self._selected_bundle < len(self.bundles):
            whole.add(self._selected_bundle)
            partial.pop(self._selected_bundle, None)
        for bi in sorted(partial, reverse=True):
            for si in sorted(partial[bi], reverse=True):
                done = self.remove_segment(bi, si) or done
        for bi in sorted(whole, reverse=True):
            done = self.remove_bundle(bi) or done
        cards = list(self._selected_cards)
        if cards:
            # 卡片最后删：删除会触发布局重建，放在所有画布内编辑之后
            self._selected_cards = []
            for card in cards:
                self.card_delete_requested.emit(card)
            self._apply_selection()
            done = True
        return done

    @staticmethod
    def _seg_len_hidden(bundle, si):
        """该段长度标注是否已被用户删除（只隐藏标注，段本身仍在）。"""
        arr = bundle.get("seg_len_hide") or []
        return bool(0 <= si < len(arr) and arr[si])

    def delete_selected_label(self):
        """删除当前选中的标注：只清文字，不删除电缆、分段与连接点本体。"""
        sel = self._label_selected
        if not sel:
            return False
        kind = sel[0]
        bi = sel[1] if len(sel) > 1 else -1
        if not 0 <= bi < len(self.bundles):
            self._label_selected = None
            self.update()
            return False
        b = self.bundles[bi]
        if kind == "bundle":
            if not str(b.get("label") or "").strip():
                return False
            b["label"] = ""
        elif kind == "conn":
            key = sel[2]
            target = self.connection_target(b, key)
            if not isinstance(target, dict):
                return False
            text = str(target.get("label") or "").strip()
            if not (isinstance(key, str) and key.startswith("break:")):
                text = text or str(target.get("note") or "").strip()
            if not text:
                return False
            target["label"] = ""
            if not (isinstance(key, str) and key.startswith("break:")):
                target["note"] = ""
        else:
            return False
        self._label_selected = None
        self.update()
        self.bundles_changed.emit()
        return True

    def _select_label(self, sel):
        """单击标注 → 只选中标注本身（互斥清空电缆/段/连接点/卡片选中）。"""
        self.graphics.clearSelection()
        self._label_selected = sel
        self._selected_cards = []
        self._selected_bundle = None
        self.selected_segments = []
        self._conn_focus = None
        self._apply_selection()
        self.update()
        self.selection_changed.emit()

    def _label_sel_box(self, sel):
        """选中标注的绘制框（蓝虚线，与电缆选中的红色虚线区分）。"""
        if not sel:
            return None
        kind = sel[0]
        if kind == "bundle":
            bi = sel[1]
            if not 0 <= bi < len(self.bundles):
                return None
            b = self.bundles[bi]
            if not str(b.get("label") or "").strip():
                return None
            _f, _c, fm = self._annot_font("bundle")
            return self._bundle_label_rect(b, fm, max_dist=self._label_max_dist())
        if kind == "length":
            return self._length_rect(sel[1], sel[2])
        if kind == "conn":
            bi, key = sel[1], sel[2]
            if not 0 <= bi < len(self.bundles):
                return None
            b = self.bundles[bi]
            _f, _c, fm = self._annot_font("conn")
            target = self.connection_target(b, key)
            if not isinstance(target, dict):
                return None
            if key.startswith(("break:", "joint:", "bend:")):
                ep = self._connection_point(b, key)
                if ep is None:
                    return None
                text = str(target.get("label") or "").strip()
            else:
                ep = self.anchor_point(b.get(key))
                if ep is None:
                    pts = b.get("points") or []
                    if len(pts) < 2:
                        return None
                    ep = (QPointF(pts[0][0], pts[0][1]) if key == "anchor_start"
                          else QPointF(pts[-1][0], pts[-1][1]))
                text = " ".join(v for v in (str(target.get("label") or "").strip(),
                                            str(target.get("note") or "").strip()) if v)
            if not text:
                return None
            return self._conn_note_rect(ep, target.get("label_off"), fm, text,
                                        self._label_max_dist())
        return None

    def _bundle_at(self, pos):
        """命中测试：返回离 pos 最近的电缆段所属索引（屏幕容差约 6px）。"""
        tol = max(4.0, 6.0 / max(0.2, float(self.view_zoom or 1.0)))
        best = None
        for bi, b in enumerate(self.bundles):
            for sub, _mid, _length in self.bundle_segments(b):
                for i in range(len(sub) - 1):
                    p0 = QPointF(sub[i][0], sub[i][1])
                    p1 = QPointF(sub[i + 1][0], sub[i + 1][1])
                    dx, dy = p1.x() - p0.x(), p1.y() - p0.y()
                    ln = math.hypot(dx, dy)
                    if ln < 0.01:
                        continue
                    t = max(0.0, min(1.0, ((pos.x() - p0.x()) * dx
                                           + (pos.y() - p0.y()) * dy) / (ln * ln)))
                    c = QPointF(p0.x() + t * dx, p0.y() + t * dy)
                    d = math.hypot(c.x() - pos.x(), c.y() - pos.y())
                    if d <= tol and (best is None or d < best[0]):
                        best = (d, bi)
        return None if best is None else best[1]

    def _apply_selection(self):
        for card in self._cards:
            sel = card in self._selected_cards
            for block in (card.image, card.table):
                try:
                    block.selected = sel
                    block.update()
                except RuntimeError:
                    continue

    def origins_for_selection(self):
        out = []
        for card in self._selected_cards:
            for block in (card.image, card.table):
                try:
                    out.append((block, block.pos()))
                except RuntimeError:
                    continue
        return out

    # ---------- 多选整体拖动 ----------
    def begin_group_drag(self, block):
        """按下任一块时，若当前是多选则记录所有选中块的起始位置。"""
        if (block.card is not None and (len(self._selected_cards) > 1 or self.selected_segments)
                and block.card in self._selected_cards):
            self._start_group_drag(block)
        else:
            self.end_group_drag()

    def _start_group_drag(self, block=None):
        """整束全选且关联的插头和接点都能随动时，才平移所有顶点。"""
        from copy import deepcopy

        self._group_origins = self.origins_for_selection()
        self._group_anchor = block
        self._group_delta = (0, 0)
        blocks = {widget for widget, _ in self._group_origins}
        picked = set(self.selected_segments)
        attached = set()
        rigid = set()
        for i, bundle in enumerate(self.bundles):
            anchors = [bundle[key] for key in ("anchor_start", "anchor_end") if bundle.get(key)]
            endpoints = [self._anchor_block(anchor) for anchor in anchors]
            if any(end in blocks for end in endpoints):
                attached.add(i)
            segments = self.bundle_segments(bundle)
            if (segments and all(end in blocks for end in endpoints)
                    and (i == self._selected_bundle or all((i, si) in picked for si in range(len(segments))))):
                rigid.add(i)
        if rigid and len(rigid) != len(self.bundles):
            indices = {id(bundle): i for i, bundle in enumerate(self.bundles)}
            linked = [set() for _ in self.bundles]
            for i, bundle in enumerate(self.bundles):
                points = bundle.get("points") or []
                if len(points) < 2:
                    continue
                contacts = [QPointF(*points[0]), QPointF(*points[-1]),
                            *self.break_points(bundle), *self.joint_points(bundle)]
                for point in contacts:
                    for kind, other, _, _ in self._iter_supports_in(self.bundles, i, point):
                        if kind != "own_anchor":
                            j = indices[id(other)]
                            linked[i].add(j)
                            linked[j].add(i)
            pending = [i for i in rigid if linked[i] - rigid]
            for i in pending:
                if i in rigid:
                    rigid.remove(i)
                    pending.extend(linked[i] & rigid)
        self._group_cables = {}
        for i in attached | rigid:
            bundle = self.bundles[i]
            geometry = {field: bundle[field] for field in ("points", "break_fracs", "joint_pts")
                        if field in bundle}
            self._group_cables[i] = i in rigid, deepcopy(geometry)

    def group_drag_active(self, block):
        return self._group_origins is not None and block is self._group_anchor

    def update_group_drag(self, dx, dy):
        if self._group_origins:
            self.move_blocks(self._group_origins, dx, dy, group=True)
            self.update()

    def end_group_drag(self):
        self._group_origins = None
        self._group_anchor = None
        self._group_cables = {}
        self._group_wire_press = None
        self._group_delta = (0, 0)

    def _begin_junction_drag(self, bi, key, point, cursor):
        if not key.startswith(("break:", "joint:", "bend:")):
            return None
        host = self.bundles[bi]
        index = int(key.split(":")[1])
        if key.startswith("break:"):
            vertices, cuts = set(), {index}
        elif key.startswith("bend:"):
            vertices, cuts = {index}, set()
        else:
            vertices = {i for i, xy in enumerate(host["points"])
                        if (QPointF(*xy) - point).manhattanLength() <= CONNECT_TOL}
            if not vertices:
                return None
            cuts = set()
        branches = {id(host): (host, vertices, cuts)}
        pending = [point]
        seen = {(point.x(), point.y())}
        for contact in pending:
            for kind, branch, end, xy in self._iter_break_supports(host, contact):
                if kind in ("anchor", "own_anchor") or (
                        kind == "endpoint" and branch.get("anchor_start" if end == 0 else "anchor_end")):
                    return None
                _, vertices, cuts = branches.setdefault(id(branch), (branch, set(), set()))
                (cuts if kind == "break" else vertices).add(end)
                if xy not in seen:
                    seen.add(xy)
                    pending.append(QPointF(*xy))
        from copy import deepcopy

        records = []
        directions = []
        for bundle, vertices, cuts in branches.values():
            original = deepcopy(bundle)
            path = original["points"]
            break_points = self.break_points(original)
            for cut in cuts:
                cut_point = break_points[cut]
                segment, _, _ = self._nearest_seg(path, cut_point)
                indices = (range(segment, -1, -1), range(segment + 1, len(path)))
                for side in indices:
                    for i in side:
                        vector = QPointF(*path[i]) - point
                        if vector.manhattanLength() > CONNECT_TOL:
                            length = math.hypot(vector.x(), vector.y())
                            for other_index, other in enumerate(break_points):
                                if other_index in cuts:
                                    continue
                                step = other - point
                                along = QPointF.dotProduct(step, vector) / length
                                if 0 < along < length and (step - vector * (along / length)).manhattanLength() < 0.01:
                                    length = along
                                    vector = step
                            directions.append(vector)
                            break
            for vertex in vertices:
                for i in (vertex - 1, vertex + 1):
                    if 0 <= i < len(path):
                        vector = QPointF(*path[i]) - point
                        if vector.manhattanLength() > CONNECT_TOL:
                            directions.append(vector)
            records.append((bundle, original, vertices, cuts))
        horizontal = [ray for ray in directions if abs(ray.y()) <= 0.01]
        vertical = [ray for ray in directions if abs(ray.x()) <= 0.01]
        fixed_axis = None
        if horizontal and vertical:
            horizontal_span = (max(0.0, *(ray.x() for ray in horizontal))
                               - min(0.0, *(ray.x() for ray in horizontal)))
            vertical_span = (max(0.0, *(ray.y() for ray in vertical))
                             - min(0.0, *(ray.y() for ray in vertical)))
            fixed_axis = "h" if horizontal_span >= vertical_span else "v"
        elif horizontal:
            fixed_axis = "h"
        elif vertical:
            fixed_axis = "v"
        if fixed_axis == "h":
            directions = [QPointF(ray.x(), 0) for ray in horizontal]
        elif fixed_axis == "v":
            directions = [QPointF(0, ray.y()) for ray in vertical]
        return records, directions, point, point - cursor, fixed_axis, key.startswith("joint:")

    def _slide_junction(self, drag, cursor):
        records, directions, origin, offset, fixed_axis, endpoint_joint = drag
        delta = cursor + offset - origin
        if not directions:
            return False

        def projection(vector):
            length = math.hypot(vector.x(), vector.y())
            return QPointF.dotProduct(delta, vector) / length

        direction = max(directions, key=projection)
        length = math.hypot(direction.x(), direction.y())
        distance = max(0.0, min(length - CONNECT_TOL, projection(direction)))
        target = origin + direction * (distance / length)
        for _, original, vertices, cuts in records:
            path = original["points"]
            segments = {i for vertex in vertices for i in (vertex - 1, vertex)
                        if 0 <= i < len(path) - 1}
            for cut, point in enumerate(self.break_points(original)):
                if cut not in cuts:
                    continue
                segment, t, _ = self._nearest_seg(path, point)
                segments.add(segment)
                if t <= 1e-6 and segment > 0:
                    segments.add(segment - 1)
                elif t >= 1.0 - 1e-6 and segment + 2 < len(path):
                    segments.add(segment + 1)
            for i in segments:
                a, b = path[i:i + 2]
                if math.hypot(b[0] - a[0], b[1] - a[1]) <= 0.01:
                    continue
                if ((fixed_axis != "v" and abs(a[1] - b[1]) <= 0.01
                     and abs(target.y() - a[1]) > 0.01)
                        or (fixed_axis != "h" and abs(a[0] - b[0]) <= 0.01
                            and abs(target.x() - a[0]) > 0.01)):
                    return False
        for bundle, original, vertices, cuts in records:
            path = original["points"]
            positions = self.break_points(original)
            cut_vertices = {}
            cuts_by_segment = {}
            for cut, point in enumerate(positions):
                segment, t, _ = self._nearest_seg(path, point)
                if t <= 1e-6 or t >= 1.0 - 1e-6:
                    cut_vertices.setdefault(segment + int(t >= 0.5), []).append(cut)
                else:
                    cuts_by_segment.setdefault(segment, []).append(cut)

            new_path = []
            cut_indices = [0] * len(positions)
            xy = [target.x(), target.y()]
            for i, point in enumerate(path):
                vertex_cuts = cut_vertices.get(i, ())
                for cut in vertex_cuts:
                    cut_indices[cut] = len(new_path)
                new_path.append(xy[:] if i in vertices or cuts.intersection(vertex_cuts) else list(point))
                for cut in cuts_by_segment.get(i, ()):
                    cut_indices[cut] = len(new_path)
                    new_path.append(xy[:] if cut in cuts else [positions[cut].x(), positions[cut].y()])

            distances = [0.0]
            for start, end in zip(new_path, new_path[1:]):
                distances.append(distances[-1] + math.hypot(end[0] - start[0], end[1] - start[1]))
            bundle["points"] = new_path
            if positions and distances[-1] > 1e-6:
                bundle["break_fracs"] = [distances[i] / distances[-1] for i in cut_indices]
            if "joint_pts" in original:
                bundle["joint_pts"] = [list(point) for point in original["joint_pts"]]
            for x, y in (tuple(path[i]) for i in vertices):
                self._purge_joint_at(bundle, QPointF(x, y))
            for cut in cuts:
                self._purge_joint_at(bundle, positions[cut])
        if endpoint_joint and not any(cuts for _, _, _, cuts in records):
            host = records[0][0]
            host.setdefault("joint_pts", []).append([target.x(), target.y()])
        self.update()
        return distance > 0.0

    def begin_pair_drag(self, block):
        """Ctrl + 拖动：记录同一卡片的图片块与表格块起点，供联动平移。"""
        card = getattr(block, "card", None)
        if card is None or card.image is None or card.table is None:
            self._pair_origins = None
            self._pair_anchor = None
            return
        try:
            self._pair_origins = [(card.image, QPoint(card.image.pos())),
                                  (card.table, QPoint(card.table.pos()))]
            self._pair_anchor = block
        except RuntimeError:
            self._pair_origins = None
            self._pair_anchor = None

    def pair_drag_active(self, block):
        return self._pair_origins is not None and block is self._pair_anchor

    def update_pair_drag(self, dx, dy):
        """两块一起平移：共用同一位移并按画布边界夹取，不做“图片↔表格最大间距”夹取。"""
        if self._pair_origins:
            self.move_blocks(self._pair_origins, dx, dy)

    def end_pair_drag(self):
        self._pair_origins = None
        self._pair_anchor = None

    def move_blocks(self, origins, dx, dy, *, group=False):
        """按拖动起点整体平移：所有块共用同一位移并限制在画布内，相对位置不变。"""
        if not origins:
            return
        # 插头图和导线随表格一起移动，边界只看各表格中心。
        bounds = self.rect() if group else self._paper_bounds()
        tables = [(block, origin) for block, origin in origins if isinstance(block, _CardTable)]
        centers = [origin + block.rect().center() for block, origin in tables or origins]
        min_dx = bounds.left() - min(point.x() for point in centers)
        max_dx = bounds.right() - max(point.x() for point in centers)
        min_dy = bounds.top() - min(point.y() for point in centers)
        max_dy = bounds.bottom() - max(point.y() for point in centers)
        if min_dx > max_dx:
            min_dx = max_dx = 0
        if min_dy > max_dy:
            min_dy = max_dy = 0
        dx = max(min_dx, min(max_dx, int(dx)))
        dy = max(min_dy, min(max_dy, int(dy)))
        for block, origin in origins:
            try:
                block.move(QPoint(int(origin.x() + dx), int(origin.y() + dy)))
            except RuntimeError:
                continue
        if group:
            self._group_delta = (dx, dy)
            for i, (rigid, original) in self._group_cables.items():
                bundle = self.bundles[i]
                for field, values in original.items():
                    if field in ("points", "joint_pts"):
                        bundle[field] = [[x + dx, y + dy] if rigid else [x, y] for x, y in values]
                    else:
                        bundle[field] = list(values)
            self.sync_card_links(self.bundles[i] for i, (rigid, _) in self._group_cables.items() if not rigid)
        else:
            self.sync_card_links()

    def selected_scale(self):
        return self._selected_cards[0].scale if self._selected_cards else None

    def clamp_pair(self, moved):
        """按两块边缘之间的空隙限距，避免较宽的表格限制贴着它的图示。"""
        card = moved.card
        if card is None:
            return
        other = card.table if moved is card.image else card.image
        if other is None or other.isHidden():
            return
        limit = harness_config.num("pair_limit")
        rect, fixed = QRectF(moved.geometry()), QRectF(other.geometry())
        dx = max(0.0, rect.left() - fixed.right()) - max(0.0, fixed.left() - rect.right())
        dy = max(0.0, rect.top() - fixed.bottom()) - max(0.0, fixed.top() - rect.bottom())
        dist = math.hypot(dx, dy)
        if dist <= limit:
            return
        pos = moved.pos() + QPoint(int(dx * limit / dist) - int(dx), int(dy * limit / dist) - int(dy))
        bounds = self._paper_bounds()
        if not bounds.isNull():
            offset = moved.rect().center()
            center = pos + offset
            pos = QPoint(max(bounds.left(), min(center.x(), bounds.right())),
                         max(bounds.top(), min(center.y(), bounds.bottom()))) - offset
        moved.move(pos)
        card.update_offsets()

    # ---------- 连线端点吸附 ----------
    def _connect_near(self, pos, tol=None):
        """靠近插头图示时，吸附到该插头的引脚表边缘。"""
        for card in self._cards:
            try:
                if not card.table.isVisible():
                    continue
                trect = QRectF(card.table.geometry())
                rect = QRectF(card.image.geometry())
            except RuntimeError:
                continue
            # 点插头卡片任意位置（图示块或引脚表，含边缘外 ~30px）→ 锚定到引脚表
            pad = max(6.0, 36.0 / max(0.2, float(self.view_zoom or 1.0)))
            if (trect.adjusted(-pad, -pad, pad, pad).contains(pos)
                    or rect.adjusted(-pad, -pad, pad, pad).contains(pos)):
                origin = self._points[-1] if self._points else None
                return self._border_point(trect, pos, origin), card
        return None, None

    @staticmethod
    def _anchor_of(card, rx=0.5, ry=0.5, kind="image", conn=False):
        return {"part_id": card.part_id, "connector_id": card.connector_id,
                "rx": float(rx), "ry": float(ry), "kind": kind,
                "conn": bool(conn), "label": "", "note": ""}

    @staticmethod
    def _edge_ratio(pos, rect, tol):
        """把点换算成矩形内的相对位置；贴边时钳到 0 / 1，保证缩放后仍贴边。"""
        rx = max(0.0, min(1.0, (pos.x() - rect.left()) / max(1.0, rect.width())))
        ry = max(0.0, min(1.0, (pos.y() - rect.top()) / max(1.0, rect.height())))
        if pos.x() - rect.left() <= tol:
            rx = 0.0
        elif rect.right() - pos.x() <= tol:
            rx = 1.0
        if pos.y() - rect.top() <= tol:
            ry = 0.0
        elif rect.bottom() - pos.y() <= tol:
            ry = 1.0
        return rx, ry

    def _anchor_at(self, pos, tol=2.5):
        """已落点 → 锚点：表格边框（连接点，红点）优先，其次插头图片。"""
        existing = self._device_junction_at(pos, 1e-6)
        if existing is not None:
            return {key: value for key, value in existing[1].items()
                    if key in ("part_id", "connector_id", "rx", "ry", "kind", "conn")}
        for card in self._cards:
            try:
                if not card.table.isVisible():
                    continue
                rect = QRectF(card.table.geometry())
            except RuntimeError:
                continue
            if rect.adjusted(-tol, -tol, tol, tol).contains(pos):
                rx, ry = self._edge_ratio(pos, rect, tol)
                if rx in (0.0, 1.0) or ry in (0.0, 1.0):
                    return self._anchor_of(card, rx, ry, kind="table", conn=True)
        for card in self._cards:
            try:
                if not card.image.isVisible():
                    continue
                rect = QRectF(card.image.geometry())
            except RuntimeError:
                continue
            if rect.adjusted(-tol, -tol, tol, tol).contains(pos):
                # 27：图片中心不再是连接点——只认图片边缘一圈（中心区域忽略）
                inner = rect.adjusted(tol, tol, -tol, -tol)
                if inner.isValid() and inner.contains(pos):
                    continue
                rx, ry = self._edge_ratio(pos, rect, tol)
                return self._anchor_of(card, rx, ry)
        return None

    def _device_junction_at(self, pos, tolerance):
        closest = None
        for bundle in self.bundles:
            for key in ("anchor_start", "anchor_end"):
                anchor = bundle.get(key)
                if isinstance(anchor, dict) and anchor.get("kind") == "table" and not (
                        anchor.get("rx") in (0.0, 1.0) or anchor.get("ry") in (0.0, 1.0)):
                    continue
                point = self.anchor_point(anchor)
                if point is None:
                    continue
                distance = math.hypot(point.x() - pos.x(), point.y() - pos.y())
                if distance <= tolerance and (closest is None or distance < closest[0]):
                    closest = (distance, point, anchor)
        return closest[1:] if closest is not None else None

    def _migrate_image_center_anchors(self):
        """27：历史“图片中心”锚点迁移为引脚表中心锚点（幂等）。

        图片中心已不再是连接点；旧工程里锚在图片正中的电缆在迁到表格中心后，
        由 `sync_card_links()` 把端点一并搬过去。图片边缘锚点保留（边缘仍可连）。
        """
        changed = False
        for b in self.bundles:
            if not isinstance(b, dict):
                continue
            for key in ("anchor_start", "anchor_end"):
                a = b.get(key)
                if not isinstance(a, dict) or not a:
                    continue
                if str(a.get("kind") or "image") == "table":
                    continue
                try:
                    rx = float(a.get("rx", 0.5))
                    ry = float(a.get("ry", 0.5))
                except (TypeError, ValueError):
                    continue
                if abs(rx - 0.5) <= 0.02 and abs(ry - 0.5) <= 0.02:
                    a["kind"] = "table"
                    a["rx"] = 0.5
                    a["ry"] = 0.5
                    a["conn"] = True
                    changed = True
        return changed

    def _anchor_block(self, anchor):
        if not isinstance(anchor, dict):
            return None
        card = self.card_for(anchor.get("part_id"), anchor.get("connector_id"))
        if card is None:
            return None
        return card.table if anchor.get("kind") == "table" or card.image.isHidden() else card.image

    def anchor_point(self, anchor):
        """锚点 → 当前画布坐标；卡片已删除返回 None。"""
        block = self._anchor_block(anchor)
        if block is None:
            return None
        try:
            if not block.isVisible():
                return None
            rect = QRectF(block.geometry())
            rx = max(0.0, min(1.0, float(anchor.get("rx", 0.5))))
            ry = max(0.0, min(1.0, float(anchor.get("ry", 0.5))))
            return QPointF(rect.left() + rx * rect.width(),
                           rect.top() + ry * rect.height())
        except (RuntimeError, TypeError, ValueError):
            return None

    def sync_card_links(self, bundles=None):
        """卡片移动 / 缩放 / 折叠后更新所有带锚点的线束端点。

        21：以离卡片最近的连接点（断点 / 折点）为基准——只搬被拖的一端，
        其余折点与断点绝对位置保持不动；断点重算 break_fracs 继续与挂在
        它上面的其它电缆共点。没有折点/断点时另一端结尾自然保持不动。
        """
        changed = False
        for bundle in self.bundles if bundles is None else bundles:
            if not isinstance(bundle, dict):
                continue
            pts = bundle.get("points") or []
            if len(pts) < 2:
                continue
            new_pts = [[float(p[0]), float(p[1])] for p in pts]
            moved = False
            for key, idx in (("anchor_start", 0), ("anchor_end", -1)):
                pt = self.anchor_point(bundle.get(key))
                if pt is None:
                    continue
                if abs(pts[idx][0] - pt.x()) > 0.5 or abs(pts[idx][1] - pt.y()) > 0.5:
                    new_pts[idx] = [pt.x(), pt.y()]
                    moved = True
            if not moved:
                continue
            # 改动前记录断点绝对坐标；改完后让断点原位不动（必要时在折线上补顶点）
            self._sync_breaks_keep_abs(bundle, new_pts)
            changed = True
        if changed:
            self.update()

    def begin_table_anchor_drag(self, pos, *, table=None, hit=None):
        if self.interaction != "none":
            return False
        if hit is None:
            hit = self._connection_at(pos, tol=max(CONN_RADIUS, 8.0 / max(0.2, self.view_zoom)))
        if hit is None:
            return False
        index, key, anchor, point = hit
        if not isinstance(anchor, dict) or anchor.get("kind") != "table":
            return False
        block = self._anchor_block(anchor)
        if block is None or (table is not None and block is not table):
            return False
        from copy import deepcopy

        records = []
        for bundle in self.bundles:
            keys = []
            for field in ("anchor_start", "anchor_end"):
                other = bundle.get(field)
                if self._anchor_block(other) is block and other.get("kind") == "table":
                    contact = self.anchor_point(other)
                    if contact is not None and QLineF(contact, point).length() <= 0.01:
                        keys.append(field)
            if keys:
                geometry = deepcopy({field: bundle[field] for field in ("points", "break_fracs", "joint_pts")
                                     if field in bundle})
                records.append((bundle, [(field, dict(bundle[field])) for field in keys], geometry))
        self.clear_selection()
        self._conn_focus = (index, key)
        self._table_anchor_drag = (block, point, point - pos, records, point)
        self.setFocus()
        self.update()
        self.selection_changed.emit()
        return True

    def move_table_anchor(self, pos):
        if self._table_anchor_drag is None:
            return
        block, origin, offset, records, previous = self._table_anchor_drag
        rect = QRectF(block.geometry())
        pos = QPointF(pos) + offset
        point = self._nearest_table_edge(rect, pos)
        if QLineF(point, previous).length() <= 0.01:
            return
        rx, ry = self._edge_ratio(point, rect, 0.01)
        for bundle, anchors, geometry in records:
            bundle.update(geometry)
            for key, original in anchors:
                bundle[key] = {**original, "rx": rx, "ry": ry}
            if "joint_pts" in geometry:
                bundle["joint_pts"] = [[point.x(), point.y()] if QLineF(origin, QPointF(*p)).length() <= 0.01
                                       else list(p) for p in geometry["joint_pts"]]
        self.sync_card_links(bundle for bundle, _, _ in records)
        self._table_anchor_drag = (block, origin, offset, records, point)
        self.update()

    def end_table_anchor_drag(self):
        drag, self._table_anchor_drag = self._table_anchor_drag, None
        if drag is not None and drag[1] != drag[-1]:
            self.bundles_changed.emit()

    # ---------- 线束 ----------
    def set_bundles(self, bundles):
        self._painted_annotations = []
        self.bundles = []
        for b in bundles or []:
            if not isinstance(b, dict):
                continue
            pts = b.get("points") or []
            if isinstance(pts, list) and len(pts) >= 2:
                self.bundles.append(b)
        self._selected_bundle = None
        self.selected_segments = []
        self.update()

    def add_bundle(self, bundle):
        self.bundles.append(bundle)
        self.update()

    def set_selected_wire(self, name):
        self.set_selected_wires([name] if name else [])

    def set_wire_path(self, seg_map, styles=None, branch_edges=None, junctions=None):
        """2：设置选中线号的连通路径（uid → 段索引列表）；空表示不高亮。"""
        clean = {}
        for uid, idxs in (seg_map or {}).items():
            try:
                vals = sorted({int(i) for i in (idxs or [])})
            except (TypeError, ValueError):
                continue
            if vals:
                clean[str(uid)] = vals
        styles = styles or {}
        branch_edges = branch_edges or {}
        junctions = list(junctions or ())
        if (clean == self.wire_path_segments and styles == self.wire_path_styles
                and branch_edges == self.wire_path_branch_edges
                and junctions == self.wire_path_junctions):
            return
        self.wire_path_segments = clean
        self.wire_path_styles = styles
        self.wire_path_branch_edges = branch_edges
        self.wire_path_junctions = junctions
        self.update()

    def set_selected_wires(self, names):
        new = {str(n) for n in (names or []) if str(n or "").strip()}
        changed = new != self.selected_wires
        self.selected_wires = new
        # 排序保证回显/保存稳定（右侧树按线号排序）
        self.selected_wire = (sorted(self.selected_wires, key=natural_text_key)[0]
                              if self.selected_wires else "")
        self.update()
        if changed:
            # 2：画布（空白点击 / Esc）清除选择时，右侧列表同步取消选中
            self.selection_changed.emit()

    @staticmethod
    def bundle_wires(bundle):
        """电缆包含的线号集合（兼容旧的单线号字段）。"""
        out = set()
        for name in bundle.get("wires") or []:
            s = str(name or "").strip()
            if s:
                out.add(s)
        if not out:
            s = str(bundle.get("wire") or "").strip()
            if s:
                out.add(s)
        return out

    def bundle_render_color(self, bundle):
        """Read the cable color from the saved drawing and schematic wire data."""
        explicit = bundle.get("draw_color")
        if explicit:
            return explicit
        order = []
        main = str(bundle.get("wire") or "").strip()
        if main:
            order.append(main)
        order.extend(sorted(self.bundle_wires(bundle)))
        for name in order:
            hexv = str(self.bundle_color_map.get(name) or "").strip()
            if hexv and QColor(hexv).isValid():
                return hexv
        return ""

    def segment_render_color(self, bundle, index, fallback=None):
        colors = bundle.get("segment_colors") or []
        if 0 <= index < len(colors) and colors[index]:
            return colors[index]
        return self.bundle_render_color(bundle) if fallback is None else fallback

    def _inherit_merged_colors(self, merged, sources):
        # Each remaining segment takes the color of its source at its midpoint.
        pieces = [(sub, self.segment_render_color(bundle, index))
                  for bundle in sources
                  for index, (sub, _mid, _length) in enumerate(self.bundle_segments(bundle))]
        merged["segment_colors"] = []
        for _sub, mid, _length in self.bundle_segments(merged):
            matches = [(QLineF(mid, nearest[0]).length(), color) for sub, color in pieces
                       if mid is not None and (nearest := _nearest_on_polyline(sub, mid)) is not None]
            merged["segment_colors"].append(min(matches, key=lambda match: match[0])[1]
                                            if matches else "")

    def first_bundle_with_wires(self, names):
        """返回第一条包含任一名称的电缆中点；无匹配返回 None。"""
        names = {str(n) for n in (names or []) if str(n or "").strip()}
        if not names:
            return None
        for bundle in self.bundles:
            if self.bundle_wires(bundle) & names:
                return self.bundle_midpoint(bundle)
        return None


    def set_interaction(self, mode):
        self.interaction = mode if mode in ("draw", "bundle_note", "conn_note", "split", "merge", "text", *SHAPE_MODES) else "none"
        self._graphic_draft = None
        self.graphics.clearSelection()
        self._points = []
        self._merge_first = None
        self._cursor = None
        self._snap_pt = None
        self._guides = []
        self._drag_vtx = None
        self._snap_pt = None
        self._snap_table = None
        self._start_table = None
        self._branch_target = None
        self._band = None
        self._bundle_drag = None
        self._bundle_moved = False
        self._drag_snapshot = None
        self._drag_backup = None
        self._drag_blocked = False
        self._length_drag = None
        self._label_drag = None
        # 切模式/ESC 时清掉未完成的文字放置与拖动状态
        self._text_drag = None
        # 7：切模式必须清干净选中/高亮残留（黄色光晕、连接点焦点、悬停环）
        had_sel = (bool(self._selected_cards) or self._selected_bundle is not None
                   or bool(self.selected_segments) or self._conn_focus is not None
                   or self._selected_text is not None)
        self._selected_cards = []
        self._selected_bundle = None
        self.selected_segments = []
        self._conn_focus = None
        self._hover_conn = None
        self._selected_text = None
        if had_sel:
            self._apply_selection()
            self.selection_changed.emit()
        self._clear_table_dims()
        # 绘制模式下卡片图片/表格块及其子控件鼠标穿透 → 画布能收到真实点击并吸附中心
        self._set_cards_mouse_transparent(self.interaction in ("draw", "conn_note"))
        if self.interaction in ("bundle_note", "conn_note"):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setCursor(Qt.CursorShape.CrossCursor if self.interaction != "none"
                           else Qt.CursorShape.ArrowCursor)
        if self.interaction != "none":
            self.setFocus()
        self.update()

    def set_ortho(self, flag):
        """正交开关：开启后画线只走 0° / 90°，按住 Shift 也可临时启用。"""
        self.ortho = bool(flag)
        self.update()

    @staticmethod
    def bundle_midpoint(bundle):
        pts = bundle.get("points") or []
        if len(pts) < 2:
            return None
        total = 0.0
        segs = []
        for i in range(len(pts) - 1):
            d = math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
            segs.append(d)
            total += d
        if total <= 0:
            return QPointF(pts[0][0], pts[0][1])
        half = total / 2.0
        acc = 0.0
        for i, d in enumerate(segs):
            if d > 0 and acc + d >= half:
                t = (half - acc) / d
                x = pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t
                y = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t
                return QPointF(x, y)
            acc += d
        return QPointF(pts[-1][0], pts[-1][1])

    # ---------- 交叉检测（电缆不允许相互穿越） ----------
    @staticmethod
    def _orient(p, q, r):
        return ((q[0] - p[0]) * (r[1] - p[1])
                - (q[1] - p[1]) * (r[0] - p[0]))

    @classmethod
    def _seg_cross(cls, a1, a2, b1, b2):
        """两条线段是否“真正相交”（不含共端点 / 共线重叠）。

        共端点视为接续或分支，不算交叉；只有各自跨过对方内部才算。
        """
        # orient() is an area; scale the tolerance by the reference segment length.
        eps_a = 1e-7 * max(1.0, math.hypot(a2[0] - a1[0], a2[1] - a1[1]))
        eps_b = 1e-7 * max(1.0, math.hypot(b2[0] - b1[0], b2[1] - b1[1]))
        d1 = cls._orient(b1, b2, a1)
        d2 = cls._orient(b1, b2, a2)
        d3 = cls._orient(a1, a2, b1)
        d4 = cls._orient(a1, a2, b2)
        return (((d1 > eps_b and d2 < -eps_b) or (d1 < -eps_b and d2 > eps_b))
                and ((d3 > eps_a and d4 < -eps_a) or (d3 < -eps_a and d4 > eps_a)))

    def line_crossings(self, pts, skip_uids=None):
        """给定折线与已有电缆之间的交叉数（用于画线时禁止落点）。"""
        skip = set(skip_uids or [])
        count = 0
        for i in range(len(pts) - 1):
            a1, a2 = pts[i], pts[i + 1]
            for b in self.bundles:
                if b.get("uid") in skip:
                    continue
                bp = b.get("points") or []
                for j in range(len(bp) - 1):
                    if self._seg_cross(a1, a2, bp[j], bp[j + 1]):
                        count += 1
        return count

    def count_crossings(self):
        """当前图中所有电缆之间的交叉总数（正常应为 0）。"""
        total = 0
        for i in range(len(self.bundles)):
            for j in range(i + 1, len(self.bundles)):
                pa = self.bundles[i].get("points") or []
                pb = self.bundles[j].get("points") or []
                for a in range(len(pa) - 1):
                    for b in range(len(pb) - 1):
                        if self._seg_cross(pa[a], pa[a + 1], pb[b], pb[b + 1]):
                            total += 1
        return total

    # ---------- 选中电缆端点手柄 ----------
    def selected_handles(self):
        """当前选中电缆 / 分段的端点（用于绘制可拖动的高亮手柄）。"""
        out = []
        if self.selected_segments:
            bi, si = self.selected_segments[0]
            if 0 <= bi < len(self.bundles):
                segs = self.bundle_segments(self.bundles[bi])
                if 0 <= si < len(segs):
                    sub = segs[si][0]
                    out = [sub[0], sub[-1]]
        elif self._selected_bundle is not None and 0 <= self._selected_bundle < len(self.bundles):
            pts = self.bundles[self._selected_bundle].get("points") or []
            if pts:
                out = [pts[0], pts[-1]]
        return [QPointF(float(p[0]), float(p[1])) for p in out]

    def _finish_line(self):
        pts = []
        for p in self._points:
            if pts and abs(pts[-1][0] - p[0]) < 2 and abs(pts[-1][1] - p[1]) < 2:
                continue
            pts.append([float(p[0]), float(p[1])])
        if len(pts) >= 2:
            if self.line_crossings(pts):
                self.cross_blocked.emit()
                return
            if self.has_overlap(pts):
                self.overlap_blocked.emit()
                return
        self._points = []
        self._cursor = None
        self._snap_pt = None
        self._guides = []
        self._start_table = None
        self._snap_table = None
        self._clear_table_dims()
        # 7：结束绘制同时清掉任何旧高亮，避免黄色光晕残留
        self.clear_selection()
        self.update()
        if len(pts) >= 2:
            anchors = [self._anchor_at(QPointF(pts[0][0], pts[0][1]), tol=4.0),
                       self._anchor_at(QPointF(pts[-1][0], pts[-1][1]), tol=4.0)]
            self.line_done.emit(pts, anchors)

    def has_overlap(self, pts, ignore_bi=None):
        """候选折线是否与已有电缆重叠（容差按缩放换算，首尾相接不算）。"""
        tol = max(2.0, 4.0 / max(0.2, float(self.view_zoom or 1.0)))
        for bi, bundle in enumerate(self.bundles):
            if ignore_bi is not None and bi == ignore_bi:
                continue
            q = bundle.get("points") or []
            for i in range(len(pts) - 1):
                for j in range(len(q) - 1):
                    a, b = pts[i:i + 2]
                    c, d = q[j:j + 2]
                    shared_end = any(math.hypot(p[0] - r[0], p[1] - r[1]) <= 1e-6
                                     for p in (a, b) for r in (c, d))
                    # Branches can leave the same node at a shallow angle.
                    # At a shared endpoint, reject actual collinearity only.
                    if _segments_overlap(a, b, c, d, 1e-6 if shared_end else tol):
                        return True
        return False

    def _reject_overlap(self):
        """拖动中检测到重叠：本次拖动只提示一次，位置保持上一次合法值。"""
        if not self._overlap_notified:
            self._overlap_notified = True
            self.overlap_blocked.emit()

    # ---------- 17：移动电缆必须保持连接点 ----------
    def _bundle_index(self, bundle):
        for i, b in enumerate(self.bundles):
            if b is bundle:
                return i
        return None

    @classmethod
    def _frac_point(cls, pts, frac):
        """折线上按总长比例取点（与 break_points 完全同口径）。"""
        if not pts or len(pts) < 2:
            p = pts[0] if pts else (0.0, 0.0)
            return QPointF(float(p[0]), float(p[1]))
        cum = [0.0]
        for i in range(len(pts) - 1):
            cum.append(cum[-1] + math.hypot(float(pts[i + 1][0]) - float(pts[i][0]),
                                            float(pts[i + 1][1]) - float(pts[i][1])))
        total = cum[-1]
        if total <= 1e-6:
            return QPointF(float(pts[0][0]), float(pts[0][1]))
        return cls._point_at_frac(pts, cum, total, frac)

    @staticmethod
    def _nearest_seg(pts, pos):
        """21：点到折线最近线段的 (段索引, 段内比例 t, 距离)。"""
        px, py = float(pos.x()), float(pos.y())
        best = (0, 0.0, float("inf"))
        for i in range(len(pts) - 1):
            ax, ay = float(pts[i][0]), float(pts[i][1])
            bx, by = float(pts[i + 1][0]), float(pts[i + 1][1])
            dx, dy = bx - ax, by - ay
            l2 = dx * dx + dy * dy
            t = 0.0 if l2 <= 1e-12 else max(
                0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
            d = math.hypot(px - (ax + dx * t), py - (ay + dy * t))
            if d < best[2]:
                best = (i, t, d)
        return best

    @classmethod
    def _sync_breaks_keep_abs(cls, bundle, new_pts):
        """21：端点移动后，让断点在绝对坐标上保持不动（最近连接点即基准点）。

        断点若原本落在被拉动的线段上，会在新折线中补一个顶点，使线束在
        连接点处折弯而不是把连接点带走；挂在断点上的其它电缆因此不动。
        """
        old_breaks = cls.break_points(bundle)
        if not old_breaks or len(new_pts) < 2:
            bundle["points"] = new_pts
            return
        plan = []
        for k, bp in enumerate(old_breaks):
            seg, t, dist = cls._nearest_seg(new_pts, bp)
            plan.append({"k": k, "bp": bp, "seg": seg, "t": t, "dist": dist})
        by_seg = {}
        for item in plan:
            by_seg.setdefault(item["seg"], []).append(item)
        out = []
        vmap = [None] * len(plan)
        vertex_at = {}
        deferred = []
        for i in range(len(new_pts) - 1):
            vertex_at[i] = len(out)
            out.append([float(new_pts[i][0]), float(new_pts[i][1])])
            for item in sorted(by_seg.get(i, ()), key=lambda x: x["t"]):
                if item["dist"] <= 1e-6 and item["t"] >= 1.0 - 1e-6:
                    deferred.append(item)  # 与下一顶点重合
                elif item["dist"] <= 1e-6 and item["t"] <= 1e-6:
                    vmap[item["k"]] = vertex_at[i]
                else:
                    out.append([item["bp"].x(), item["bp"].y()])
                    vmap[item["k"]] = len(out) - 1
        vertex_at[len(new_pts) - 1] = len(out)
        out.append([float(new_pts[-1][0]), float(new_pts[-1][1])])
        for item in deferred:
            vmap[item["k"]] = vertex_at[item["seg"] + 1]
        cum = [0.0]
        for i in range(len(out) - 1):
            cum.append(cum[-1] + math.hypot(out[i + 1][0] - out[i][0],
                                            out[i + 1][1] - out[i][1]))
        total = cum[-1]
        bundle["points"] = out
        if total > 1e-6:
            bundle["break_fracs"] = [
                max(0.02, min(0.98, cum[vmap[k]] / total))
                for k in range(len(plan))]

    def _break_carries(self, bi, candidate):
        """移动后的连接保持守卫。

        返回需要联动的其它电缆端点 [ (缆索引, 端点索引, [x, y]) ]；
        返回 None 表示存在“跟不走”的支撑，本次拖动必须拒绝（几何不动）。

        口径：
        - 情形 A（黑断点有外部支撑）：支撑若是其它电缆的自由端点（该端无锚点、
          该缆自身无断点）→ 端点跟随断点新坐标；其余支撑（设备锚点 / 内部折点 /
          其它断点 / 本缆锚点）不可移动，要求新断点仍在 CONNECT_TOL 内，否则拒绝。
        - 情形 B（自分段断点，无任何支撑）：不涉及连接关系，比例随几何走。
        """
        if not (0 <= bi < len(self.bundles)):
            return None
        bundle = self.bundles[bi]
        fracs = self.break_fracs(bundle)
        if not fracs:
            return []
        old_points = self.break_points(bundle)
        carries = []
        for f, old_pos in zip(fracs, old_points):
            supports = list(self._iter_break_supports(bundle, old_pos))
            if not supports:
                continue
            new_pos = self._frac_point(candidate, f)
            for kind, other, index, pos in supports:
                if kind == "endpoint":
                    oi = self._bundle_index(other)
                    if oi is None or oi == bi:
                        return None
                    end_key = "anchor_start" if index == 0 else "anchor_end"
                    if other.get(end_key) or self.break_fracs(other):
                        return None
                    carries.append((oi, int(index),
                                    [new_pos.x(), new_pos.y()]))
                elif math.hypot(new_pos.x() - pos[0],
                                new_pos.y() - pos[1]) > CONNECT_TOL:
                    return None
        # 同一端点只联动一次
        out, seen = [], set()
        for oi, idx, xy in carries:
            if (oi, idx) in seen:
                continue
            seen.add((oi, idx))
            out.append((oi, idx, xy))
        return out

    def _apply_drag_carries(self, carries):
        """把联动端点搬到断点新坐标（保证几何重合）。"""
        for oi, idx, xy in carries or []:
            if not (0 <= oi < len(self.bundles)):
                continue
            pts = self.bundles[oi].get("points") or []
            if 0 <= idx < len(pts):
                pts[idx] = [float(xy[0]), float(xy[1])]

    def _whole_drag_allowed(self, bi):
        """Keep cables with any connection fixed during ordinary line drags."""
        if not 0 <= bi < len(self.bundles):
            return False
        bundle = self.bundles[bi]
        return (not self._has_fixed_connection(bundle)
                and bundle_can_move_whole(bundle, self.bundles, bi))

    def _drag_candidate_plan(self, bi, candidate):
        """所有拖动路径共用的候选校验 → (carries, reason)。

        顺序：先算“跟随端点”（不修改真实几何），再用世界快照校验：
        - 交叉/重叠按移动后的整体几何判断（否则 T 型分支平移会被旧分支误判交叉）；
        - 原本有支撑的断点（含其它缆的断点）移动后必须仍有支撑。
        reason 为 None 表示可提交；"cross" = 交叉/重叠；"connection" = 会拉断连接点。
        """
        carries = self._break_carries(bi, candidate)
        if carries is None:
            return None, "connection"
        world = self._build_drag_world(bi, candidate, carries)
        changed = {bi} | {oi for oi, _idx, _xy in carries}
        if self._world_drag_blocked(world, changed):
            return None, "cross"
        if not self._breaks_kept_after(world):
            return None, "connection"
        return carries, None

    def _build_drag_world(self, bi, candidate, carries):
        """拖动候选的浅拷贝世界：被拖缆 + 联动端点换成新坐标，其余沿用。"""
        world = []
        for b in self.bundles:
            nb = dict(b) if isinstance(b, dict) else {}
            nb["points"] = ([list(p) for p in (b.get("points") or [])]
                            if isinstance(b, dict) else [])
            world.append(nb)
        if 0 <= bi < len(world):
            world[bi]["points"] = [list(p) for p in candidate]
        for oi, idx, xy in carries or []:
            pts = world[oi].get("points") or []
            if 0 <= idx < len(pts):
                pts[idx] = [float(xy[0]), float(xy[1])]
        return world

    def _world_drag_blocked(self, world, changed):
        """世界快照里，被改动的电缆是否与其它电缆交叉/重叠。"""
        tol = max(2.0, 4.0 / max(0.2, float(self.view_zoom or 1.0)))
        for ci in changed:
            if not (0 <= ci < len(world)):
                continue
            pts = world[ci].get("points") or []
            uid = world[ci].get("uid")
            for j, other in enumerate(world):
                if j == ci or not isinstance(other, dict):
                    continue
                if uid and other.get("uid") == uid:
                    continue
                op = other.get("points") or []
                for i in range(len(pts) - 1):
                    for k in range(len(op) - 1):
                        if self._seg_cross(pts[i], pts[i + 1], op[k], op[k + 1]):
                            return True
                        if _segments_overlap(pts[i], pts[i + 1],
                                             op[k], op[k + 1], tol):
                            return True
        return False

    def _sync_break_carries(self, bi):
        """按最终几何再对齐一次联动端点（锚点吸回可能带来 ≤3px 漂移）。"""
        if not (0 <= bi < len(self.bundles)):
            return
        bundle = self.bundles[bi]
        carries = self._break_carries(bi, bundle.get("points") or [])
        if carries:
            self._apply_drag_carries(carries)

    def _breaks_kept_after(self, world):
        """世界快照中“原本有支撑的断点”必须仍有支撑（含其它缆的断点）。

        覆盖单条缆自身之外的路径：别的电缆的黑断点挂在本缆折点/端点上时，
        本缆移动同样不能把它拉成悬空。
        """
        for i, b in enumerate(self.bundles):
            if not isinstance(b, dict):
                continue
            try:
                pairs = list(zip(self.break_fracs(b), self.break_points(b)))
            except (TypeError, ValueError, IndexError):
                continue
            for f, old_pos in pairs:
                if not self._point_supported(b, old_pos):
                    continue          # 自分段断点：不涉及连接关系
                new_pos = self._frac_point(world[i]["points"], f)
                if next(self._iter_supports_in(world, i, new_pos), None) is None:
                    return False
        return True

    def _snapshot_drag_backup(self):
        self._drag_backup = [
            (b, [list(p) for p in (b.get("points") or [])])
            for b in self.bundles if isinstance(b, dict)
        ]

    def _restore_drag_backup(self):
        if not self._drag_backup:
            return
        for bundle, pts in self._drag_backup:
            bundle["points"] = [list(p) for p in pts]
        self._drag_backup = None

    # ---------- 绘制捕捉 ----------
    def _cable_point_near(self, pos, tol=None):
        """已画电缆的端点 / 折点 / 段内任意点，用于接续与生成分支。

        命中段内点（非端点）时记录 `self._branch_target = (电缆索引, 比例)`，
        落点完成后在该处插入一个分支断点（A1：只有分支才切段）。
        """
        self._branch_target = None
        if tol is None:
            tol = max(8.0, 12.0 / max(0.2, float(self.view_zoom or 1.0)))
        best = None
        for bi, b in enumerate(self.bundles):
            pts = b.get("points") or []
            for pi, pt in enumerate(pts):
                try:
                    d = math.hypot(pt[0] - pos.x(), pt[1] - pos.y())
                except (TypeError, ValueError, IndexError):
                    continue
                if d <= tol and (best is None or d < best[0]):
                    best = (d, QPointF(float(pt[0]), float(pt[1])), bi, pi, pts)
        if best is not None:
            d, pt, bi, pi, pts = best
            if 0 < pi < len(pts) - 1:
                self._branch_target = (bi, self._frac_at_vertex(pts, pi))
            return pt
        # 段内任意点：吸附到最近的电缆线上，供“从中间引出分支”
        best = None
        for bi, b in enumerate(self.bundles):
            pts = b.get("points") or []
            res = _nearest_on_polyline(pts, pos)
            if res is None:
                continue
            pt, idx = res
            d = math.hypot(pt.x() - pos.x(), pt.y() - pos.y())
            if d <= tol and (best is None or d < best[0]):
                best = (d, pt, bi, idx, pts)
        if best is not None:
            d, pt, bi, idx, pts = best
            self._branch_target = (bi, self._frac_on_segment(pts, idx, pt))
            return QPointF(pt)
        return None

    def _junction_snap(self, pos):
        hit = self._cable_junction_at(pos, 28.0 / max(0.2, self.view_zoom))
        return hit[3] if hit is not None else None

    def _cable_junction_at(self, pos, tol):
        cuts, joints = [], []
        for bi, bundle in enumerate(self.bundles):
            for kind, points, hits in (("break", self.break_points(bundle), cuts),
                                       ("joint", self.joint_points(bundle), joints)):
                for index, point in enumerate(points):
                    distance = math.hypot(point.x() - pos.x(), point.y() - pos.y())
                    hits.append((distance, bi, f"{kind}:{index}", None, point))
        closest = min((hit for hit in cuts + joints if hit[0] <= tol),
                      key=lambda hit: hit[0], default=None)
        if closest is None:
            return None
        if closest[2].startswith("joint:"):
            point = closest[4]
            # The marker and the cable cut can represent the same junction.
            closest = min((hit for hit in cuts
                           if math.hypot(hit[4].x() - point.x(), hit[4].y() - point.y()) <= CONNECT_TOL),
                          key=lambda hit: hit[0], default=closest)
        return closest[1:]

    @staticmethod
    def _frac_at_vertex(pts, pi):
        total = 0.0
        acc = 0.0
        for i in range(len(pts) - 1):
            d = math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
            total += d
            if i < pi:
                acc += d
        if total <= 1e-9:
            return 0.5
        return max(0.0, min(1.0, acc / total))

    @staticmethod
    def _frac_on_segment(pts, idx, pt):
        total = 0.0
        acc = 0.0
        seg_len = 0.0
        for i in range(len(pts) - 1):
            d = math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
            total += d
            if i < idx:
                acc += d
            elif i == idx:
                seg_len = d
        if total <= 1e-9:
            return 0.5
        t = 0.0
        if seg_len > 1e-9:
            p0 = QPointF(pts[idx][0], pts[idx][1])
            t = max(0.0, min(1.0, math.hypot(pt.x() - p0.x(), pt.y() - p0.y())
                              / seg_len))
        return max(0.0, min(1.0, (acc + seg_len * t) / total))

    # ---------- 表格落点 / 红色连接点 ----------
    def _table_at(self, pos):
        """绘制模式：光标下的表格块（含少量外扩）→ (card, table_rect)。"""
        pad = max(4.0, 16.0 / max(0.2, float(self.view_zoom or 1.0)))
        for card in self._cards:
            try:
                if not card.table.isVisible():
                    continue
                rect = QRectF(card.table.geometry())
            except RuntimeError:
                continue
            if rect.adjusted(-pad, -pad, pad, pad).contains(pos):
                return card, rect
        return None, None

    @staticmethod
    def _border_point(rect, toward, origin=None):
        """从 origin（默认表格中心）朝 toward 方向，与表格边框的交点。"""
        start = (QPointF(float(origin[0]), float(origin[1])
                         ) if origin is not None else rect.center())
        dx, dy = toward.x() - start.x(), toward.y() - start.y()
        if abs(dx) < 0.01 and abs(dy) < 0.01:
            dx = toward.x() - rect.center().x()
            dy = toward.y() - rect.center().y()
            start = rect.center()
        if abs(dx) < 0.01 and abs(dy) < 0.01:
            return _HarnessCanvas._nearest_table_edge(rect, toward)
        ts = []
        if abs(dx) > 1e-6:
            for x in (rect.left(), rect.right()):
                t = (x - start.x()) / dx
                if t > 0:
                    y = start.y() + t * dy
                    if rect.top() - 0.5 <= y <= rect.bottom() + 0.5:
                        ts.append((t, x, y))
        if abs(dy) > 1e-6:
            for y in (rect.top(), rect.bottom()):
                t = (y - start.y()) / dy
                if t > 0:
                    x = start.x() + t * dx
                    if rect.left() - 0.5 <= x <= rect.right() + 0.5:
                        ts.append((t, x, y))
        if not ts:
            return _HarnessCanvas._nearest_table_edge(rect, toward)
        _, x, y = min(ts, key=lambda v: v[0])
        return QPointF(max(rect.left(), min(rect.right(), x)),
                       max(rect.top(), min(rect.bottom(), y)))

    @staticmethod
    def _nearest_table_edge(rect, pos):
        x = max(rect.left(), min(rect.right(), pos.x()))
        y = max(rect.top(), min(rect.bottom(), pos.y()))
        edges = (QPointF(rect.left(), y), QPointF(rect.right(), y),
                 QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        return min(edges, key=lambda edge: QLineF(edge, pos).length())

    def _dim_table(self, card, value):
        if card is None or card.table is None:
            return
        try:
            card.table.set_dim(value)
        except RuntimeError:
            pass

    def _clear_table_dims(self, keep=None):
        for card in self._cards:
            if card.table is keep or card.table is None:
                continue
            try:
                card.table.set_dim(1.0)
            except RuntimeError:
                pass

    def _refresh_table_dims(self, hover_card=None):
        """绘制中：起笔表格 + 当前悬停表格保持 50% 透明，其余恢复。"""
        keep = {self._start_table, hover_card}
        for card in self._cards:
            if card.table is None:
                continue
            try:
                card.table.set_dim(0.5 if card in keep else 1.0)
            except RuntimeError:
                pass

    @staticmethod
    def _apply_ortho(pos, origin):
        """把点约束到相对 origin 的水平 / 垂直方向（取偏差较大的轴）。"""
        if origin is None:
            return pos
        lx, ly = float(origin[0]), float(origin[1])
        if abs(pos.x() - lx) >= abs(pos.y() - ly):
            return QPointF(pos.x(), ly)
        return QPointF(lx, pos.y())

    def _align_targets(self):
        """对齐参照：已有电缆端点 / 折点 + 插头图片中心。"""
        xs, ys = [], []
        for b in self.bundles:
            for pt in b.get("points") or []:
                try:
                    xs.append(float(pt[0]))
                    ys.append(float(pt[1]))
                except (TypeError, ValueError, IndexError):
                    continue
        for c in self.card_centers():
            xs.append(float(c.x()))
            ys.append(float(c.y()))
        return xs, ys

    def _align_snap(self, pos):
        """水平 / 竖直对齐虚线：光标与已有折点 / 插头中心在某一轴接近时吸附该轴。

        容差按屏幕约 8px 换算到画布坐标；两个轴独立判断，可同时吸附。
        """
        tol = max(3.0, 8.0 / max(0.2, float(self.view_zoom or 1.0)))
        xs, ys = self._align_targets()
        best_x = best_y = None
        for x in xs:
            d = abs(pos.x() - x)
            if d <= tol and (best_x is None or d < best_x[0]):
                best_x = (d, x)
        for y in ys:
            d = abs(pos.y() - y)
            if d <= tol and (best_y is None or d < best_y[0]):
                best_y = (d, y)
        nx, ny = pos.x(), pos.y()
        if best_x is not None:
            nx = best_x[1]
        if best_y is not None:
            ny = best_y[1]
        return QPointF(nx, ny)

    def _snap_draw_point(self, pos, ortho=False):
        """落点捕捉：表格边框（连接点）→ 电缆点/段。

        对齐虚线只在“接近水平 / 竖直 / 已存在的对齐线”的容差内出现（约 5 屏幕像素），
        平常不绘制；不做网格吸附。
        """
        raw = QPointF(pos)
        self._snap_kind = None
        self._snap_ortho = bool(ortho)
        self._snap_table = None
        self._snap_elbow = None
        junction = self._junction_snap(raw)
        device = self._device_junction_at(raw, 28.0 / max(0.2, self.view_zoom))
        if ortho:
            if self._points:
                pos = self._apply_ortho(pos, self._points[-1])
        elif self._points:
            # 5：与上一点在水平/竖直 8px 容差内 → 吸附到同一 x/y（再叠加对齐线吸附）
            pos = self._prev_point_snap(pos)
            pos = self._align_snap(pos)
        card, trect = self._table_at(raw)
        if card is None and junction is None:
            card, trect = self._table_at(pos)
        if device is not None and (junction is None
                                   or QLineF(raw, device[0]).length() <= QLineF(raw, junction).length()):
            self._snap_kind = "junction"
            result, anchor = device
            if anchor.get("kind") == "table":
                self._snap_table = self.card_for(anchor.get("part_id"), anchor.get("connector_id"))
        elif card is not None:
            origin = (self._points[-1] if self._points else None)
            point = self._border_point(trect, pos, origin)
            self._snap_kind = "table"
            self._snap_table = card
            result = QPointF(point)
        elif junction is not None:
            self._snap_kind = "junction"
            result = junction
        else:
            pt, card = self._connect_near(pos)
            if pt is not None:
                self._snap_kind = "table"
                self._snap_table = card
                result = pt
            else:
                pt = self._cable_point_near(raw if ortho else pos)
                if pt is not None:
                    self._snap_kind = "cable"
                    result = pt
                else:
                    result = QPointF(pos)
        if ortho and self._points:
            prev = self._points[-1]
            horizontal = abs(raw.x() - prev[0]) >= abs(raw.y() - prev[1])
            if self._snap_kind and abs(result.x() - prev[0]) > 1e-6 and abs(result.y() - prev[1]) > 1e-6:
                elbows = [[result.x(), prev[1]], [prev[0], result.y()]]
                if not horizontal:
                    elbows.reverse()
                self._snap_elbow = next(
                    (elbow for elbow in elbows
                     if not self.line_crossings([prev, elbow, [result.x(), result.y()]])
                     and not self.has_overlap([prev, elbow, [result.x(), result.y()]])),
                    elbows[0])
            elif not self._snap_kind:
                result = self._apply_ortho(result, prev)
        # 仅当确实吸到了某条水平/竖直对齐线时才显示虚线（且偏差在容差内）
        tol = max(3.0, 8.0 / max(0.2, float(self.view_zoom or 1.0)))
        guides = []
        if self._points:
            if ortho:
                prev = self._points[-1]
                if abs(result.x() - float(prev[0])) < 0.5:
                    guides.append(("v", float(result.x())))
                if abs(result.y() - float(prev[1])) < 0.5:
                    guides.append(("h", float(result.y())))
            else:
                dx = abs(result.x() - raw.x())
                dy = abs(result.y() - raw.y())
                if 0.3 <= dx <= tol:
                    guides.append(("v", float(result.x())))
                if 0.3 <= dy <= tol:
                    guides.append(("h", float(result.y())))
        self._guides = guides
        return result

    def _prev_point_snap(self, pos):
        """下一点与上一点在水平/竖直 8 屏幕像素内 → 对齐到上一点的 x / y。"""
        if not self._points:
            return pos
        tol = max(3.0, 8.0 / max(0.2, float(self.view_zoom or 1.0)))
        prev = self._points[-1]
        nx, ny = pos.x(), pos.y()
        if abs(pos.x() - float(prev[0])) <= tol:
            nx = float(prev[0])
        if abs(pos.y() - float(prev[1])) <= tol:
            ny = float(prev[1])
        return QPointF(nx, ny)

    def _vertex_at(self, pos, tol=None):
        """选择模式下命中电缆折点（端点 / 交点）→ (电缆索引, 点索引)。"""
        if tol is None:
            tol = max(5.0, 8.0 / max(0.2, float(self.view_zoom or 1.0)))
        best = None
        for bi, b in enumerate(self.bundles):
            for pi, pt in enumerate(b.get("points") or []):
                try:
                    d = math.hypot(pt[0] - pos.x(), pt[1] - pos.y())
                except (TypeError, ValueError, IndexError):
                    continue
                if d <= tol and (best is None or d < best[0]):
                    best = (d, bi, pi)
        return None if best is None else (best[1], best[2])

    def merge_continuous_bundles(self):
        """把首尾相接的电缆自动合并成一条连续电缆。"""
        changed = True
        merged = False
        while changed:
            changed = False
            for i in range(len(self.bundles)):
                a = self.bundles[i]
                pa = a.get("points") or []
                if len(pa) < 2:
                    continue
                for j in range(len(self.bundles)):
                    if i == j:
                        continue
                    b = self.bundles[j]
                    pb = b.get("points") or []
                    if len(pb) < 2:
                        continue
                    join = None
                    if math.hypot(pa[-1][0] - pb[0][0], pa[-1][1] - pb[0][1]) < 3.0:
                        join = "append"
                    elif math.hypot(pa[0][0] - pb[-1][0],
                                    pa[0][1] - pb[-1][1]) < 3.0:
                        join = "prepend"
                    if join is None:
                        continue
                    if b.get("break_fracs"):
                        continue    # 带独立分段的电缆不拼接，避免分段长度串段
                    edge_a = len(self.break_fracs(a)) if join == "append" else 0
                    color_a = self.segment_render_color(a, edge_a)
                    color_b = self.segment_render_color(b, 0)
                    if ((color_a or ("#1565c0" if a.get("auto") else BUNDLE_COLOR))
                            != (color_b or ("#1565c0" if b.get("auto") else BUNDLE_COLOR))):
                        continue    # 相接的不同颜色线段保持独立编辑
                    # 连接点处强制分段：任一方标记 split_guard，或接合点本身
                    # 是黑断点 / 红设备连接点，都不拼接（否则新线被母缆吞并）
                    if a.get("split_guard") or b.get("split_guard"):
                        continue
                    jx, jy = ((pa[-1] if join == "append" else pa[0])[:2])
                    if self.is_connection_point(QPointF(float(jx), float(jy)),
                                                 exclude=(a, b)):
                        continue
                    # 母缆自带黑断点时，拼接会改变折线总长 → 断点比例失效（黑点漂移）。
                    # 先记下断点坐标，拼接后再按新折线重算比例。
                    old_breaks = self.break_points(a) if self.break_fracs(a) else []
                    if join == "append":
                        a["points"] = [list(p) for p in pa] + [list(p) for p in pb[1:]]
                        if b.get("anchor_end"):
                            a["anchor_end"] = dict(b["anchor_end"])
                    else:
                        a["points"] = [list(p) for p in pb[:-1]] + [list(p) for p in pa]
                        if b.get("anchor_start"):
                            a["anchor_start"] = dict(b["anchor_start"])
                    if b.get("continuous_polyline"):
                        a["continuous_polyline"] = True
                    # 22：拼接不丢“末端连接点”标记（共线延长原先没有任何黑点）
                    extra_joints = b.get("joint_pts") or []
                    if extra_joints:
                        joints = list(a.get("joint_pts") or [])
                        for v in extra_joints:
                            try:
                                vx, vy = float(v[0]), float(v[1])
                            except (TypeError, ValueError, IndexError):
                                continue
                            if not any(math.hypot(vx - float(u[0]),
                                                   vy - float(u[1])) < 0.5
                                       for u in joints):
                                joints.append([vx, vy])
                        a["joint_pts"] = joints
                    if old_breaks:
                        keep = []
                        for pt in old_breaks:
                            f = self._frac_of_point(a["points"], pt)
                            if 0.02 < f < 0.98:
                                keep.append(round(f, 6))
                        a["break_fracs"] = sorted(keep)
                    # A1：拼接 / 延长只是多了折点，不切段；保留原分段长度
                    del self.bundles[j]
                    changed = merged = True
                    break
                if changed:
                    break
        if merged:
            for b in self.bundles:
                # 23：拼接后产生的折点/末端连接点同样是真实断点
                self.normalize_breaks(b)
                self.ensure_bundle_segments(b)
            self.update()
            self.bundles_changed.emit()
        return merged

    # ---------- 分段（中断点把电缆切成独立段） ----------
    @staticmethod
    def break_fracs(bundle):
        """电缆的中断点位置（沿折线的 0~1 比例，已排序去重）。"""
        out = []
        for f in bundle.get("break_fracs") or []:
            try:
                v = float(f)
            except (TypeError, ValueError):
                continue
            if 0.02 < v < 0.98:
                out.append(v)
        out.sort()
        clean = []
        for v in out:
            if not clean or v - clean[-1] > 0.02:
                clean.append(v)
        return clean

    @staticmethod
    def _point_at_frac(pts, cum, total, frac):
        target = max(0.0, min(1.0, frac)) * total
        for i in range(len(pts) - 1):
            if cum[i + 1] >= target:
                span = cum[i + 1] - cum[i]
                t = 0.0 if span <= 1e-9 else (target - cum[i]) / span
                return QPointF(pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t,
                               pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t)
        return QPointF(pts[-1][0], pts[-1][1])

    @classmethod
    def split_polyline(cls, pts, fracs):
        """按比例把折线切成若干子折线；fracs 为空时返回整条。"""
        if len(pts) < 2:
            return []
        cum = [0.0]
        for i in range(len(pts) - 1):
            cum.append(cum[-1] + math.hypot(pts[i + 1][0] - pts[i][0],
                                            pts[i + 1][1] - pts[i][1]))
        total = cum[-1]
        if total <= 1e-6:
            return [[[float(pts[0][0]), float(pts[0][1])],
                     [float(pts[-1][0]), float(pts[-1][1])]]]
        cuts = {round(f, 6) for f in fracs if 0.0 < f < 1.0}
        # 23：折弯不切段的旧口径已废弃 —— 折点/末端连接点由 normalize_breaks
        # 写入 break_fracs，因此这里只按 break_fracs 切段，每段独立计算长度。
        bounds = [0.0] + sorted(cuts) + [1.0]
        out = []
        for k in range(len(bounds) - 1):
            f0, f1 = bounds[k], bounds[k + 1]
            p0 = cls._point_at_frac(pts, cum, total, f0)
            p1 = cls._point_at_frac(pts, cum, total, f1)
            sub = [[p0.x(), p0.y()]]
            for i in range(len(pts) - 1):
                v = cum[i] / total
                if f0 + 1e-6 < v < f1 - 1e-6:
                    sub.append([float(pts[i][0]), float(pts[i][1])])
            sub.append([p1.x(), p1.y()])
            out.append(sub)
        return out

    @classmethod
    def break_points(cls, bundle):
        """中断点在画布上的坐标（用于画标记）。"""
        pts = bundle.get("points") or []
        if len(pts) < 2:
            return []
        cum = [0.0]
        for i in range(len(pts) - 1):
            cum.append(cum[-1] + math.hypot(pts[i + 1][0] - pts[i][0],
                                            pts[i + 1][1] - pts[i][1]))
        total = cum[-1]
        if total <= 1e-6:
            return []
        return [cls._point_at_frac(pts, cum, total, f)
                for f in cls.break_fracs(bundle)]

    @staticmethod
    def bend_points(bundle):
        """21：电缆的折点（真正改变方向的中间顶点，共线延续不算）。"""
        pts = bundle.get("points") or []
        out = []
        for i in range(1, len(pts) - 1):
            ax, ay = float(pts[i - 1][0]), float(pts[i - 1][1])
            bx, by = float(pts[i][0]), float(pts[i][1])
            cx, cy = float(pts[i + 1][0]), float(pts[i + 1][1])
            v1x, v1y = bx - ax, by - ay
            v2x, v2y = cx - bx, cy - by
            if math.hypot(v1x, v1y) <= 1e-6 or math.hypot(v2x, v2y) <= 1e-6:
                continue
            if abs(v1x * v2y - v1y * v2x) <= 1e-6 and v1x * v2x + v1y * v2y > 0:
                continue
            out.append(QPointF(bx, by))
        return out

    @staticmethod
    def joint_points(bundle):
        """22：末端相接的连接点（与折点同一套视觉语义）。

        只返回仍落在当前折线上的 marker：几何被拖动 / 拼接后不残留幽灵点。
        """
        pts = bundle.get("points") or []
        if len(pts) < 2:
            return []
        out = []
        for v in bundle.get("joint_pts") or []:
            try:
                p = QPointF(float(v[0]), float(v[1]))
            except (TypeError, ValueError, IndexError):
                continue
            hit = _nearest_on_polyline(pts, p)
            if hit is None:
                continue
            if math.hypot(hit[0].x() - p.x(), hit[0].y() - p.y()) <= CONNECT_TOL:
                out.append(p)
        return out

    def is_connection_point(self, pos, exclude=None, tol=CONNECT_TOL):
        """pos 是否落在连接点上（黑断点 / 红设备连接点 / 电缆端点接点）。

        连接点是强制分段边界：从连接点起笔或收笔画线都不得与母缆拼接成同一根电缆。
        「电缆端点接点」= 同一位置已有 >=2 条电缆的端点：先画的线收笔落在母缆端点上
        时 merge 不会生效（end↔end 不是拼接方向），该点若不记作连接点，后续从它起笔
        的线就会被母缆吞并。
        """
        if isinstance(exclude, (list, tuple, set)):
            excludes = {id(e) for e in exclude if e is not None}
        else:
            excludes = set() if exclude is None else {id(exclude)}
        endpoint_count = 0
        for b in self.bundles:
            if id(b) in excludes or not isinstance(b, dict):
                continue
            for bp in self.break_points(b):
                if math.hypot(bp.x() - pos.x(), bp.y() - pos.y()) <= tol:
                    return True
            pts = b.get("points") or []
            if len(pts) < 2:
                continue
            for key, idx in (("anchor_start", 0), ("anchor_end", -1)):
                if not b.get(key):
                    continue
                if (math.hypot(pts[idx][0] - pos.x(),
                               pts[idx][1] - pos.y()) <= tol):
                    return True
            if (math.hypot(pts[0][0] - pos.x(), pts[0][1] - pos.y()) <= tol
                    or math.hypot(pts[-1][0] - pos.x(), pts[-1][1] - pos.y()) <= tol):
                endpoint_count += 1
        return endpoint_count >= 2

    def _is_other_endpoint(self, pos, exclude=None, tol=CONNECT_TOL):
        """22：pos 是否与另一条电缆的「首 / 尾顶点」共点（末端相接判定）。

        只看端点，不看中部：落在中部属于分支断点（已有黑点），落在此处才需要补
        “末端连接点”。与 `_end_touches_other` 共用 CONNECT_TOL 口径。
        """
        if isinstance(exclude, (list, tuple, set)):
            excludes = {id(e) for e in exclude if e is not None}
        else:
            excludes = set() if exclude is None else {id(exclude)}
        for b in self.bundles:
            if not isinstance(b, dict) or id(b) in excludes:
                continue
            pts = b.get("points") or []
            if len(pts) < 2:
                continue
            for p in (pts[0], pts[-1]):
                try:
                    if math.hypot(float(p[0]) - pos.x(),
                                  float(p[1]) - pos.y()) <= tol:
                        return True
                except (TypeError, ValueError, IndexError):
                    continue
        return False

    @classmethod
    def bundle_segments(cls, bundle):
        """[(子折线, 段中点, 该段长度或 None), …]。"""
        pts = bundle.get("points") or []
        fracs = cls.break_fracs(bundle)
        subs = cls.split_polyline(pts, fracs)
        lens = list(bundle.get("seg_lengths") or [])
        out = []
        for i, sub in enumerate(subs):
            mid = None
            if len(sub) >= 2:
                seg = {"points": sub}
                mid = cls.bundle_midpoint(seg)
            value = lens[i] if i < len(lens) else None
            try:
                value = float(value) if value not in (None, "") else None
            except (TypeError, ValueError):
                value = None
            if value is not None and value <= 0:
                value = None
            out.append((sub, mid, value))
        return out

    def ensure_bundle_segments(self, bundle):
        """校正 seg_lengths 数量与分段数一致（保留已有标注，不串段）。"""
        n = len(self.bundle_segments(bundle))
        lens = list(bundle.get("seg_lengths") or [])
        if len(lens) < n:
            lens = lens + [None] * (n - len(lens))
        elif len(lens) > n:
            lens = lens[:n]
        changed = lens != list(bundle.get("seg_lengths") or [])
        bundle["seg_lengths"] = lens
        return changed

    @staticmethod
    def _remap_seg_lengths(old_fracs, new_fracs, lengths):
        """25：断点/几何变化后重映射分段长度 —— **只保留已录入值，不做等比换算**。

        线的实际长度只以标注长度为准，图形只是示意：几何变短/变长不得改写
        已录入的段长。旧段被新断点切细时，整段原值留在其起点所在的新段，
        切出来的其余新段记 None（待补），绝不按几何占比分摊；未被切到的段原值保留。
        """
        old_bounds = [0.0] + list(old_fracs) + [1.0]
        new_bounds = [0.0] + list(new_fracs) + [1.0]
        src = list(lengths or [])
        out = []
        used = set()
        for k in range(len(new_bounds) - 1):
            f0, f1 = new_bounds[k], new_bounds[k + 1]
            mid = (f0 + f1) / 2.0
            idx = None
            for i in range(len(old_bounds) - 1):
                if old_bounds[i] - 1e-9 <= mid <= old_bounds[i + 1] + 1e-9:
                    idx = i
                    break
            value = None
            if idx is not None and idx < len(src) and idx not in used:
                try:
                    value = float(src[idx])
                except (TypeError, ValueError):
                    value = None
                if value is not None and value <= 0:
                    value = None
                if value is not None:
                    used.add(idx)
            out.append(value)
        return out

    @classmethod
    def normalize_breaks(cls, bundle):
        """23：把折点 / 末端连接点并入 break_fracs —— 连接点必须真正断开。

        与 21/22 的视觉黑点共用同一套几何来源（bend_points / joint_points），
        但“是否断开、每段长度”只以 break_fracs 为唯一依据，避免两套判定打架。
        幂等：没有新增断点时不动任何字段。
        """
        pts = bundle.get("points") or []
        if len(pts) < 2:
            return False
        cum = [0.0]
        for i in range(len(pts) - 1):
            cum.append(cum[-1] + math.hypot(
                float(pts[i + 1][0]) - float(pts[i][0]),
                float(pts[i + 1][1]) - float(pts[i][1])))
        total = cum[-1]
        if total <= 1e-6:
            return False
        old = cls.break_fracs(bundle)
        want = list(old)
        for bp in (() if bundle.get("continuous_polyline") else cls.bend_points(bundle)):
            f = cls._frac_of_point(pts, bp)
            if 0.02 < f < 0.98 and not any(abs(f - v) <= 0.02 for v in want):
                want.append(f)
        for jp in cls.joint_points(bundle):
            f = cls._frac_of_point(pts, jp)
            if 0.02 < f < 0.98 and not any(abs(f - v) <= 0.02 for v in want):
                want.append(f)
        want.sort()
        clean = []
        for f in want:
            if not clean or f - clean[-1] > 0.02:
                clean.append(f)
        if (len(clean) == len(old)
                and all(abs(a - b) <= 1e-9 for a, b in zip(clean, old))):
            return False
        # 旧断点上的备注按 frac 就近沿用，新增断点备注为空
        old_notes = list(bundle.get("break_notes") or [])
        noted = []
        for i, f in enumerate(old):
            if i < len(old_notes) and isinstance(old_notes[i], dict):
                noted.append((f, old_notes[i]))
        notes = []
        for f in clean:
            hit = None
            for of, note in noted:
                if abs(of - f) <= 0.02:
                    hit = note
                    break
            notes.append(dict(hit) if hit is not None else
                         {"label": "", "label_off": [0.0, 0.0]})
        _remap_segment_colors(bundle, old, clean)
        bundle["break_fracs"] = clean
        bundle["break_notes"] = notes
        bundle["seg_lengths"] = cls._remap_seg_lengths(
            old, clean, bundle.get("seg_lengths"))
        offs = list(bundle.get("seg_len_off") or [])
        while len(offs) < len(clean) + 1:
            offs.append([0.0, 0.0])
        bundle["seg_len_off"] = offs[:len(clean) + 1]
        hide = list(bundle.get("seg_len_hide") or [])
        while len(hide) < len(clean) + 1:
            hide.append(False)
        bundle["seg_len_hide"] = hide[:len(clean) + 1]
        return True

    def _segment_at(self, pos, tol=14.0):
        """命中最近的电缆分段 → (电缆索引, 分段索引, 最近点)。"""
        best = None
        for bi, b in enumerate(self.bundles):
            for si, (sub, _mid, _length) in enumerate(self.bundle_segments(b)):
                res = _nearest_on_polyline(sub, pos)
                if res is None:
                    continue
                pt, _idx = res
                d = math.hypot(pt.x() - pos.x(), pt.y() - pos.y())
                if d <= tol and (best is None or d < best[0]):
                    best = (d, bi, si, pt)
        if best is None:
            return None
        return best[1], best[2], best[3]

    def _selectable_segment_at(self, pos):
        """按段命中：线段到点距离 ≤ 容差；靠近折点时不取段，让折点优先拖动。"""
        tol = max(4.0, 12.0 / max(0.2, float(self.view_zoom or 1.0)))
        guard = max(3.0, 6.0 / max(0.2, float(self.view_zoom or 1.0)))
        best = None
        for bi, b in enumerate(self.bundles):
            for si, (sub, _mid, _length) in enumerate(self.bundle_segments(b)):
                if len(sub) < 2:
                    continue
                res = _nearest_on_polyline(sub, pos)
                if res is None:
                    continue
                pt, _idx = res
                d = math.hypot(pt.x() - pos.x(), pt.y() - pos.y())
                if d > tol:
                    continue
                ends = (sub[0], sub[-1])
                if min(math.hypot(float(e[0]) - pos.x(), float(e[1]) - pos.y())
                       for e in ends) < guard:
                    continue
                if best is None or d < best[0]:
                    best = (d, bi, si, pt)
        return None if best is None else (best[1], best[2], best[3])


    # ---------- 绘制 ----------
    def _dark_paper(self):
        return not self.export_mode and theme.current() in ("black", "lightgray")

    def _drawing_ink(self, color):
        return theme.monochrome_ink(color, self._dark_paper())

    def _warning_ink(self):
        return QColor(theme.status_red() if self._dark_paper() else HIGHLIGHT_COLOR)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 线束图是独立图纸：外围底色 + 纸张，不渲染任何原理图内容
        if self.export_mode:
            p.fillRect(self.rect(), QColor(PAGE_COLOR))
        else:
            p.fillRect(self.rect(), desk_color())
            # 背景图只作用于纸张之外，纸张本身保持绘图底色。
            canvas_background.paint(p, QRectF(self.rect()), self._bg_cfg)
        paper = self.frame_rect()
        p.fillRect(paper, QColor(PAGE_COLOR) if self.export_mode else page_color())
        self._paint_bundles(p)
        self.graphics.draw(p, self.rect())
        self._paint_texts(p)
        # 图框/标题栏最后画：压住穿越图框的电缆与文字，保证图框文字清晰
        self._paint_frame(p)
        self._paint_title_band(p)
        if not self.export_mode:
            self._paint_guides(p)
            self._paint_preview(p)
            self._paint_band(p)
            self._paint_graphic_draft(p)
        if self._snap_pt is not None and not self.export_mode:
            # 吸附视觉反馈：中心吸附画高亮环 + 实心点，其它吸附画方框
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            if self._snap_kind == "junction":
                p.setPen(QPen(QColor("#1565c0"), 2.0))
                p.setBrush(QColor(21, 101, 192, 60))
                p.drawEllipse(self._snap_pt, 10.0, 10.0)
                p.setBrush(QColor("#0d47a1"))
                p.drawEllipse(self._snap_pt, 4.0, 4.0)
            else:
                p.setPen(QPen(QColor("#1565c0"), 2.0))
                p.setBrush(QColor(33, 150, 243, 70))
                p.drawRect(QRectF(self._snap_pt.x() - 6, self._snap_pt.y() - 6, 12, 12))
        if not self.export_mode:
            self._paint_hud(p)
        p.end()

    def _paint_title_band(self, p):
        """纸张左上角图名标题条：白底 + 细边框 + 加粗图名（卡片不会压住它）。"""
        if not self.show_title:
            return
        band = self.title_band_rect()
        if band.width() < 8:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.fillRect(band, QColor(PAGE_COLOR) if self.export_mode else page_color())
        p.setPen(QPen(self._drawing_ink("#000000"), 1.0))
        p.drawRect(band)
        p.setFont(self._title_font())
        p.setPen(self._drawing_ink(harness_config.text("title_text_color", "#000000")
                                  or "#000000"))
        fm_title = QFontMetricsF(self._title_font())
        title = fm_title.elidedText(self.title_text,
                                    Qt.TextElideMode.ElideRight,
                                    max(10.0, band.width() - 16.0))
        p.drawText(band.adjusted(8, 0, -8, 0),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   title)
        p.restore()

    def _paint_band(self, p):
        """橡皮筋框选的可视化：蓝色虚线框 + 半透明填充。"""
        if not self._band:
            return
        a, b = self._band
        rect = QRectF(a, b).normalized()
        if rect.width() < 2 and rect.height() < 2:
            return
        p.save()
        p.setPen(QPen(QColor("#1565c0"), 1.0, Qt.PenStyle.DashLine))
        p.setBrush(QColor(21, 101, 192, 30))
        p.drawRect(rect)
        p.restore()

    def _paint_frame(self, p):
        rect = self.frame_rect()
        if rect.width() < 8 or rect.height() < 8:
            return
        ink = self._drawing_ink("#212121")
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setPen(QPen(ink, 1.6))
        p.drawRect(rect)
        inner = self._frame_inner()
        p.setPen(QPen(ink, 1.0))
        p.drawRect(inner)
        # 列号 / 行字母：与原理图完全一致的刻度带（20px）
        try:
            cols = max(1, int(self.frame_field("cols") or 8))
            rows = max(1, int(self.frame_field("rows") or 6))
        except (TypeError, ValueError):
            cols, rows = 8, 6
        f = QFont()
        f.setPointSizeF(8)
        p.setFont(f)
        p.setPen(ink)
        col_w = inner.width() / cols
        for i in range(cols):
            cx = inner.left() + (i + 0.5) * col_w
            p.drawText(QRectF(cx - 20, rect.top() + 1, 40, FRAME_INSET - 2),
                       Qt.AlignmentFlag.AlignCenter, str(i + 1))
            p.drawText(QRectF(cx - 20, rect.bottom() - FRAME_INSET + 1,
                              40, FRAME_INSET - 2),
                       Qt.AlignmentFlag.AlignCenter, str(i + 1))
            if i > 0:
                p.drawLine(QPointF(inner.left() + i * col_w, rect.top()),
                           QPointF(inner.left() + i * col_w, inner.top()))
                p.drawLine(QPointF(inner.left() + i * col_w, inner.bottom()),
                           QPointF(inner.left() + i * col_w, rect.bottom()))
        row_h = inner.height() / rows
        for i in range(rows):
            label = chr(ord("A") + i) if i < 26 else str(i + 1)
            cy = inner.top() + (i + 0.5) * row_h
            p.drawText(QRectF(rect.left() + 1, cy - 10, FRAME_INSET - 2, 20),
                       Qt.AlignmentFlag.AlignCenter, label)
            p.drawText(QRectF(rect.right() - FRAME_INSET + 1, cy - 10,
                              FRAME_INSET - 2, 20),
                       Qt.AlignmentFlag.AlignCenter, label)
            if i > 0:
                p.drawLine(QPointF(rect.left(), inner.top() + i * row_h),
                           QPointF(inner.left(), inner.top() + i * row_h))
                p.drawLine(QPointF(inner.right(), inner.top() + i * row_h),
                           QPointF(rect.right(), inner.top() + i * row_h))
        # 右下角标题栏：与原理图共用同一套 split / 行列 / 字号口径
        layout = self.title_block_layout()
        p.fillRect(layout["rect"], page_color() if self._dark_paper() else QColor(PAGE_COLOR))
        p.setPen(QPen(ink, 1.0))
        for x1, y1, x2, y2 in layout["lines"]:
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for t_rect, t_text, t_pt, t_bold, t_align in layout["texts"]:
            if not str(t_text or "").strip():
                continue
            tracking = 1.2 if self.export_mode and t_bold else 0.0
            text, size = _fit_frame_text(t_rect, t_text, t_pt, t_bold, tracking)
            tf = _frame_text_font(size, t_bold, tracking)
            p.setFont(tf)
            p.setPen(ink)
            flags = Qt.AlignmentFlag.AlignVCenter
            flags |= (Qt.AlignmentFlag.AlignHCenter if t_align == "center"
                      else Qt.AlignmentFlag.AlignLeft)
            pad_l, pad_r = (2.0, 2.0) if t_align == "center" else (3.0, 2.0)
            p.drawText(t_rect.adjusted(pad_l, 1.0, -pad_r, -1.0), flags, text)

    def _annot_font(self, kind):
        """按设置返回某一类标注的 (字体, 颜色, 度量)。"""
        st = harness_config.annotation_style(kind)
        f = QFont(st["font"])
        apply_text_format(f, st)
        f.setPointSizeF(float(st["pt"]) * float(getattr(self, "text_scale", 1.0)))
        return f, st["color"], QFontMetricsF(f)

    def _bundle_ink(self):
        return QColor("#000000" if self.export_mode else "#ffffff")

    def _bundle_outline(self):
        return not self.export_mode and not self._dark_paper()

    def _paint_open_end(self, p, pt, color, outline=False):
        """18：悬空端头的小叉（×）。固定像素尺寸，不遮挡线体。"""
        x, y = float(pt[0]), float(pt[1])
        a = OPEN_END_ARM
        strokes = [(color, OPEN_END_PEN)]
        if outline:
            strokes.insert(0, (QColor(BUNDLE_COLOR), OPEN_END_PEN + 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for ink, width in strokes:
            p.setPen(QPen(ink, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(x - a, y - a), QPointF(x + a, y + a))
            p.drawLine(QPointF(x + a, y - a), QPointF(x - a, y + a))

    @staticmethod
    def _paint_segment_path(painter, points):
        for a, b in zip(points, points[1:]):
            painter.drawLine(QPointF(*a), QPointF(*b))

    def _paint_bundles(self, p):
        f_b, col_b, fm_b = self._annot_font("bundle")
        f_c, col_c, fm_c = self._annot_font("conn")
        f_l, col_l, fm_l = self._annot_font("length")
        ink = self._bundle_ink()
        warning = QColor(HIGHLIGHT_COLOR)
        outline = self._bundle_outline()
        p.setFont(f_b)
        # 本轮绘制中已占用的标注框：后画的文字框自动让位，避免叠字
        self._placed_label_rects = []
        self._annotation_arrow_sizes = {kind: harness_config.num(f"{kind}_arrow_size")
                                        for kind in ("bundle", "conn")}
        if not self.export_mode:
            self._painted_annotations = []
        for b_idx, bundle in enumerate(self.bundles):
            pts = bundle.get("points") or []
            if len(pts) < 2:
                continue
            hit = self.bundle_wires(bundle) & self.selected_wires
            # 2：按段判定连通路径；线束里有连接点就是不同线段，不能整条当一条
            uid = str(bundle.get("uid") or "")
            path_segs = set((self.wire_path_segments or {}).get(uid) or ()) if not self.export_mode else set()
            highlighted = bool(path_segs)
            auto = bool(bundle.get("auto"))
            broken = bundle.get("uid") in self.broken_uids
            segments = self.bundle_segments(bundle)
            p.setBrush(Qt.BrushStyle.NoBrush)
            seg_sel = {si for (b_i, si) in self.selected_segments
                       if b_i == b_idx} if not self.export_mode else set()
            whole_selected = (not self.export_mode and b_idx == self._selected_bundle
                              and not self.break_fracs(bundle))
            for si, (sub, _mid, _length) in enumerate(segments):
                if broken:
                    pen = QPen(warning, 2.0, Qt.PenStyle.DashLine)
                    p.setPen(pen)
                    self._paint_segment_path(p, sub)
                elif si in path_segs:
                    raw_style = self.wire_path_styles.get((uid, si))
                    if isinstance(raw_style, list) and raw_style:
                        stripes = raw_style
                    elif isinstance(raw_style, QColor):
                        stripes = [(raw_style, 2.4)]
                    else:
                        stripes = [(wire_find_color(dark=self._dark_paper()), 2.4)]
                    n_st = len(stripes)
                    spacing = 3.2 if n_st > 1 else 0.0
                    for k_st, (st_col, st_w) in enumerate(stripes):
                        off = (k_st - (n_st - 1) * 0.5) * spacing
                        off_sub = _offset_polyline(sub, off)
                        if st_w >= 2.8:
                            halo = QPen(_with_opacity(st_col, 0.24), st_w + 3.6, Qt.PenStyle.SolidLine)
                            halo.setCapStyle(Qt.PenCapStyle.RoundCap)
                            halo.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                            p.setPen(halo)
                            self._paint_segment_path(p, off_sub)
                        p.setPen(QPen(st_col, st_w, Qt.PenStyle.DashDotLine))
                        self._paint_segment_path(p, off_sub)
                else:
                    style = Qt.PenStyle.DashLine if auto else Qt.PenStyle.SolidLine
                    pen = QPen(ink, 1.4 if auto else 1.6, style)
                    if outline:
                        edge = QPen(pen)
                        edge.setColor(QColor(BUNDLE_COLOR))
                        edge.setWidthF(pen.widthF() + 1.5)
                        p.setPen(edge)
                        self._paint_segment_path(p, sub)
                    if (si in seg_sel or whole_selected) and not broken:
                        p.setPen(QPen(QColor("#f57c00"), 4.0))
                        self._paint_segment_path(p, sub)
                    p.setPen(pen)
                    self._paint_segment_path(p, sub)
                if not broken and not self.export_mode:
                    be_list = self.wire_path_branch_edges.get((uid, si), ())
                    if be_list:
                        grouped_be = {}
                        for start, end, color in be_list:
                            ekey = tuple(sorted(((round(start[0], 1), round(start[1], 1)),
                                                 (round(end[0], 1), round(end[1], 1)))))
                            grouped_be.setdefault(ekey, []).append((start, end, color))
                        for e_items in grouped_be.values():
                            n_e = len(e_items)
                            e_sp = 3.2 if n_e > 1 else 0.0
                            for ke, (start, end, color) in enumerate(e_items):
                                off = (ke - (n_e - 1) * 0.5) * e_sp
                                off_pts = _offset_polyline([start, end], off)
                                p.setPen(QPen(color, 2.2 if n_e > 1 else 2.4, Qt.PenStyle.DashDotLine))
                                p.drawLine(QPointF(*off_pts[0]), QPointF(*off_pts[1]))
            for pi in self._dangling_ends(bundle, b_idx):
                self._paint_open_end(p, pts[0] if pi == 0 else pts[-1],
                                     warning if broken else ink, outline and not broken)
            break_pts = self.break_points(bundle)
            # 21：弯折处必须有连接点——普通折点也画实心黑点
            for bp in (() if bundle.get("continuous_polyline") else self.bend_points(bundle)):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self._drawing_ink(CONN_BLACK))
                p.drawEllipse(bp, CONN_RADIUS, CONN_RADIUS)
            # 22：末端连接点（端点 ↔ 端点）与折点同一视觉语义——黑色实心点
            for index, jp in enumerate(self.joint_points(bundle)):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self._drawing_ink(CONN_BLACK))
                p.drawEllipse(jp, CONN_RADIUS, CONN_RADIUS)
                self._paint_extra_connection(p, bundle, b_idx, f"joint:{index}", jp,
                                             fm_c, f_c, col_c)
            if bundle.get("continuous_polyline"):
                bends = {(point.x(), point.y()) for point in self.bend_points(bundle)}
                for index, xy in enumerate(pts):
                    if tuple(xy) in bends:
                        self._paint_extra_connection(p, bundle, b_idx, f"bend:{index}",
                                                     QPointF(*xy), fm_c, f_c, col_c)
            # 5：电缆↔电缆连接点 = 实心黑点（直径 7px），并且几何上把线切成独立两段
            # 29：所有真实断点都画连接点——分离产生的断点没有其它电缆支撑，此前被
            # _point_supported 过滤掉，导致“线已切开却不显示连接点”。
            for idx, bp in enumerate(break_pts):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self._drawing_ink(CONN_BLACK))
                p.drawEllipse(bp, CONN_RADIUS, CONN_RADIUS)
                key = "break:%d" % idx
                if not self.export_mode and self._conn_focus == (b_idx, key):
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(CONN_FOCUS_COLOR), 2.0))
                    p.drawEllipse(bp, 7.0, 7.0)
                elif not self.export_mode and self._hover_conn == (b_idx, key):
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor("#1976d2"), 1.5))
                    p.drawEllipse(bp, 6.5, 6.5)
                note = self._break_note(bundle, idx)
                if note is not None:
                    self._paint_conn_text(p, drawing_languages.display(self, "harness", note.get("label")),
                                          note.get("label_off"), bp, fm_c,
                                          target=("conn", b_idx, key),
                                          font=f_c, color=col_c)
            # 设备连接点用与正常线束一致的颜色，同一表格只保留一个。
            seen_tables = set()
            for key, end in (("anchor_start", pts[0]), ("anchor_end", pts[-1])):
                anchor = bundle.get(key)
                is_table = isinstance(anchor, dict) and anchor.get("kind") == "table"
                if is_table:
                    table_key = (anchor.get("part_id"), anchor.get("connector_id"))
                    if table_key in seen_tables:
                        continue
                    seen_tables.add(table_key)
                ep = self.anchor_point(anchor)
                if ep is None:
                    # 15：只有真正挂接的端才画设备连接点。解挂后（anchor=None）
                    # 或卡片已不存在时不再残留连接点（旧逻辑按“端点在卡片中心”
                    # 兜底补画，导致删掉一端后连接点仍在）。
                    continue
                if (self._bundle_drag is not None and self._bundle_drag[0] == b_idx
                        and math.hypot(end[0] - ep.x(), end[1] - ep.y())
                        > ANCHOR_KEEP_TOL):
                    # 整条拖动中端点已离开锚点 → 先不画，松手时再决定挂回/解挂
                    continue
                p.setPen(QPen(QColor(BUNDLE_COLOR), 1.0) if outline else Qt.PenStyle.NoPen)
                p.setBrush(ink)
                p.drawEllipse(ep, CONN_RADIUS, CONN_RADIUS)
                if not self.export_mode and self._conn_focus == (b_idx, key):
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(CONN_FOCUS_COLOR), 2.0))
                    p.drawEllipse(ep, 7.0, 7.0)
                elif not self.export_mode and self._hover_conn == (b_idx, key):
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor("#1976d2"), 1.5))
                    p.drawEllipse(ep, 6.5, 6.5)
                if isinstance(anchor, dict):
                    text = " ".join(s for s in (str(anchor.get("label") or "").strip(),
                                                drawing_languages.display(self, "harness", str(anchor.get("note") or "").strip())) if s)
                    self._paint_conn_text(p, text, anchor.get("label_off"), ep, fm_c,
                                          target=("conn", b_idx, key),
                                          font=f_c, color=col_c)
            # 线号/线色标注固定跟随 label_frac 锚点（所属段），长度标注逐段绘制
            anchors = [mid for _sub, mid, _l in segments if mid is not None]
            label_mid = self._bundle_label_anchor(bundle)[0]
            self._paint_annotation(p, bundle, fm_b,
                                   label_mid or (anchors[0] if anchors else None),
                                   target=("bundle", b_idx),
                                   font=f_b, color=col_b)
            if broken and anchors:
                mid = anchors[0]
                p.setPen(self._warning_ink())
                p.setFont(f_b)
                p.drawText(QPointF(mid.x() + 7, mid.y() + fm_b.height() + 8),
                           i18n.tr("断开（原理图插头已删除）"))
            for si, (sub, mid, length) in enumerate(segments):
                if mid is None or self._seg_len_hidden(bundle, si):
                    continue
                self._paint_segment_length(p, mid, length, fm_l,
                                           self._seg_length_offset(bundle, si),
                                           font=f_l, color=col_l)
            if highlighted:
                self._paint_selected_note(p, bundle, fm_b, sorted(hit))
        if not self.export_mode and self.wire_path_junctions:
            self._paint_wire_branch_junctions(p, f_c)
        # 选中标注：蓝虚线框（与电缆选中的红色虚线区分），可 Delete 删除
        sel_box = None if self.export_mode else self._label_sel_box(self._label_selected)
        if sel_box is not None:
            p.setBrush(QColor(21, 101, 192, 26))
            p.setPen(QPen(QColor("#1565c0"), 1.6, Qt.PenStyle.DashLine))
            p.drawRect(sel_box.adjusted(-2.0, -2.0, 2.0, 2.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
        # C12：选中电缆 / 分段的端点手柄（白底蓝框小方块，可拖动改方向）
        for hp in (() if self.export_mode else self.selected_handles()):
            p.setPen(QPen(QColor("#1565c0"), 1.4))
            p.setBrush(QColor("#ffffff"))
            p.drawRect(QRectF(hp.x() - 4.0, hp.y() - 4.0, 8.0, 8.0))
        p.setBrush(Qt.BrushStyle.NoBrush)

    def _paint_wire_branch_junctions(self, p, base_font):
        """分支点可视化：选中主线/子线时在识别出的分支连接点绘制双色靶环与分支说明标签。"""
        f = QFont(base_font)
        f.setPointSizeF(max(7.5, f.pointSizeF()))
        f.setBold(True)
        fm = QFontMetricsF(f)
        halo = self._drawing_ink("#ffffff")
        bg_fill = QColor(24, 28, 36, 220) if self._dark_paper() else QColor(255, 255, 255, 232)
        p.save()
        try:
            p.setFont(f)
            for item in self.wire_path_junctions:
                pt, parent_name, children, p_col, c_col, active = item
                center = QPointF(float(pt[0]), float(pt[1]))
                alpha = 1.0 if active else 0.45
                pc = _with_opacity(p_col, alpha)
                cc = _with_opacity(c_col, alpha)
                # 外环（子线色）+ 白/暗底过渡环 + 内实心圆（主线色）
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(halo)
                p.drawEllipse(center, 8.8, 8.8)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(cc, 2.2 if active else 1.6))
                p.drawEllipse(center, 7.2, 7.2)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(pc)
                p.drawEllipse(center, 3.8, 3.8)
                # 分支说明标签（父→子分叉，或同线号 3 路及以上并线分叉）
                if len(children) == 1 and children[0].startswith("("):
                    label = i18n.trf("分支: {p} {c}", p=parent_name, c=children[0])
                elif len(children) <= 2:
                    ch_txt = ", ".join(children)
                    label = i18n.trf("分支: {p} → {c}", p=parent_name, c=ch_txt)
                else:
                    ch_txt = i18n.trf("{head} 等{n}路", head=", ".join(children[:2]), n=len(children))
                    label = i18n.trf("分支: {p} → {c}", p=parent_name, c=ch_txt)
                tw = fm.horizontalAdvance(label) + 12.0
                th = fm.height() + 4.0
                box = QRectF(center.x() + 10.0, center.y() - th - 4.0, tw, th)
                box = self._place_label_box(box)
                p.setBrush(bg_fill)
                p.setPen(QPen(pc, 1.2 if active else 0.9))
                p.drawRoundedRect(box, 3.0, 3.0)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(pc)
                p.drawText(box.adjusted(6.0, 0.0, -6.0, 0.0),
                           int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), label)
        finally:
            p.restore()

    def _place_label_box(self, box, target=None):
        """同一张图纸内的标注框互不重叠：冲突时向上让位，保证文字可读。"""
        placed = getattr(self, "_placed_label_rects", None)
        if placed is None:
            return box
        step = max(13.0, box.height() + 3.0)
        for _ in range(10):
            if not any(box.intersects(r.adjusted(-1.0, -1.0, 1.0, 1.0))
                       for r in placed):
                break
            box = box.translated(0.0, -step)
        placed.append(QRectF(box))
        if target is not None and not self.export_mode:
            self._painted_annotations.append((QRectF(box), target))
        return box

    def _paint_segment_length(self, p, mid, length, fm, off=(0.0, 0.0),
                              font=None, color=None):
        """分段长度：已标注显示数值，未标注显示红色“—”（提示需要输入）。"""
        text = drawing_languages.display(self, "harness", _segment_length_text(length))
        if not text:
            return
        if font is not None:
            p.setFont(font)
        pen_color = self._drawing_ink(color or "#000000") if length is not None else self._warning_ink()
        tw = fm.horizontalAdvance(text) + 8
        th = fm.height() + 2
        box = QRectF(mid.x() + 6.0 + off[0], mid.y() - th - 2.0 + off[1], tw, th)
        box = self._place_label_box(box)
        p.setPen(QPen(pen_color, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(box)
        p.setPen(QPen(pen_color, 1.0))
        p.drawText(box.adjusted(4, 0, -4, 0),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    def _paint_selected_note(self, p, bundle, fm, names):
        """高亮电缆上显示当前选中的线号（固定红色，不跟随用户线色）。"""
        mid = self.bundle_midpoint(bundle)
        if mid is None or not names:
            return
        text = " · ".join(names)
        tw = fm.horizontalAdvance(text) + 10
        th = fm.height() + 2
        box = QRectF(mid.x() + 7.0, mid.y() + 2.0, tw, th)
        box = self._place_label_box(box)
        p.setPen(QPen(self._warning_ink(), 1.0))
        p.setBrush(self._drawing_ink("#ffffff"))
        p.drawRect(box)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawText(box.adjusted(5, 0, -5, 0),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    @staticmethod
    def _annot_lines(text):
        """标注文字按行拆分（回车换行；空文本仍保留一行高度）。"""
        lines = str(text or "").splitlines()
        return lines or [""]

    @classmethod
    def _annot_box_size(cls, fm, text):
        """多行标注框尺寸：宽取最长行，高 = 行数 × 行高。

        过长的单行标注限制最大宽度（绘制时按框宽省略），避免一个标注横穿整张图纸
        压住其它文字/图元。
        """
        lines = cls._annot_lines(text)
        width = max((fm.horizontalAdvance(line) for line in lines), default=0)
        width = min(float(width), 320.0)
        return width + 8.0, fm.height() * len(lines) + 2.0

    @classmethod
    def _fit_note_text(cls, fm, text, width):
        """按标注框宽度省略过长的行（多行逐行省略），保证文字不溢出框外。"""
        maxw = max(8, int(width))
        return "\n".join(
            fm.elidedText(line, Qt.TextElideMode.ElideRight, maxw)
            for line in cls._annot_lines(text))

    def _label_max_dist(self):
        """连接点/线束标注文字框中心到目标点的最大距离（px）。"""
        try:
            return float(harness_config.num("label_max_dist"))
        except (TypeError, ValueError):
            return 160.0

    def _length_max_dist(self):
        """线长标注文字框可拖动的最大距离（px，线束图设置里可调）。"""
        try:
            return float(harness_config.num("len_label_max_dist"))
        except (TypeError, ValueError):
            return 240.0

    @staticmethod
    def _clamp_note_off(base_x, base_y, ox, oy, max_dist):
        """把文字框中心相对目标点的偏移夹到 max_dist，返回新的 (ox, oy)。"""
        if not max_dist:
            return ox, oy
        rx, ry = base_x + ox, base_y + oy
        dist = math.hypot(rx, ry)
        if dist > float(max_dist) > 0:
            k = float(max_dist) / dist
            return rx * k - base_x, ry * k - base_y
        return ox, oy

    @staticmethod
    def _arrow_geometry(box, target, head=7.0):
        """箭头几何：起点=框边与中心→目标射线的交点，终点=目标点。"""
        if box is None or target is None:
            return None, None, []
        cx, cy = box.center().x(), box.center().y()
        dx, dy = target.x() - cx, target.y() - cy
        if math.hypot(dx, dy) < 0.5:
            return box.center(), target, []
        tx = (box.width() / 2.0) / abs(dx) if abs(dx) > 1e-9 else 1e9
        ty = (box.height() / 2.0) / abs(dy) if abs(dy) > 1e-9 else 1e9
        t = min(tx, ty)
        if t <= 0:
            start = box.center()
        else:
            start = QPointF(cx + dx * t, cy + dy * t)
        ang = math.atan2(dy, dx)
        spread = math.radians(25.0)
        barbs = [
            QPointF(target.x() - head * math.cos(ang - spread),
                    target.y() - head * math.sin(ang - spread)),
            QPointF(target.x() - head * math.cos(ang + spread),
                    target.y() - head * math.sin(ang + spread)),
        ]
        return start, target, barbs

    def _draw_annotation_arrow(self, p, box, target, color, kind):
        start, end, barbs = self._arrow_geometry(box, target, self._annotation_arrow_sizes[kind])
        if start is None or end is None:
            return
        pen = QPen(QColor(color or "#000000"), 1.0)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(start, end)
        for barb in barbs:
            p.drawLine(end, barb)

    @staticmethod
    def _label_frac(bundle):
        try:
            return max(0.0, min(1.0, float(bundle.get("label_frac", 0.5))))
        except (TypeError, ValueError):
            return 0.5

    def _note_anchor_fraction(self, bi, si, pos=None):
        """返回所选线段的中间位置。

        pos 仅为兼容旧调用保留。线束备注不再跟随鼠标点击处，统一锚定在
        当前线段的中点，因此无论点击线段哪一端，标注都会落在中间。
        """
        bundle = self.bundles[bi]
        bounds = [0.0, *self.break_fracs(bundle), 1.0]
        return (bounds[si] + bounds[si + 1]) / 2.0

    def _bundle_label_anchor(self, bundle):
        """7：标注锚点 = 沿整条折线的相对位置（label_frac），默认 0.5。

        返回 (QPointF, dx, dy)；折线不足两点返回 (None, 1.0, 0.0)。
        分割/平移只改几何，不改相对位置，因此标注始终跟着所属段走。
        """
        pts = []
        for p in bundle.get("points") or []:
            try:
                pts.append((float(p[0]), float(p[1])))
            except (TypeError, ValueError, IndexError):
                return None, 1.0, 0.0
        if len(pts) < 2:
            return None, 1.0, 0.0
        segs = []
        total = 0.0
        for i in range(len(pts) - 1):
            dx, dy = pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]
            ln = math.hypot(dx, dy)
            if ln <= 0.01:
                continue
            segs.append((pts[i], pts[i + 1], dx, dy, ln))
            total += ln
        if not segs or total <= 0:
            return QPointF(pts[0][0], pts[0][1]), 1.0, 0.0
        # 标注始终放在所属线段的中间。旧图纸保存的 label_frac 可能来自
        # 鼠标点击位置，这里先找出它所属的线段，再归一到该段中点，保证
        # 打开旧工程后也能直接显示在中间。
        fraction = self._label_frac(bundle)
        bounds = [0.0, *self.break_fracs(bundle), 1.0]
        segment_index = len(bounds) - 2
        for index in range(len(bounds) - 1):
            if fraction <= bounds[index + 1]:
                segment_index = index
                break
        fraction = (bounds[segment_index] + bounds[segment_index + 1]) / 2.0
        target = fraction * total
        acc = 0.0
        for p0, p1, dx, dy, ln in segs:
            if acc + ln >= target or (p0, p1, dx, dy, ln) == segs[-1]:
                t = 0.0 if ln <= 0 else max(0.0, min(1.0, (target - acc) / ln))
                return (QPointF(p0[0] + t * dx, p0[1] + t * dy), dx, dy)
            acc += ln
        p0, p1, dx, dy, ln = segs[-1]
        return QPointF(p1[0], p1[1]), dx, dy

    def _bundle_label_rect(self, bundle, fm, mid=None, max_dist=None):
        """9：电缆标注默认位置沿段法向偏移，保证文字框与线不重叠。

        max_dist：文字框中心到线束段中点的最大距离，超出按方向夹住。
        """
        text = drawing_languages.display(self, "harness", bundle.get("label")).strip()
        if not text:
            return None
        # 7：标注位置 = 沿整条折线的相对锚点（label_frac），与绘制、拖动同一口径。
        # 传入的 mid 仅在没有有效锚点时兜底，避免标注“画在一处、量在另一处”。
        anchor, dx, dy = self._bundle_label_anchor(bundle)
        if anchor is None:
            anchor = mid if mid is not None else self.bundle_midpoint(bundle)
        if anchor is None:
            return None
        mid = anchor
        if abs(dx) < 0.01 and abs(dy) < 0.01:
            dx, dy = 1.0, 0.0
        ln = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / ln, dx / ln
        # 默认方位：水平段放上方，竖直段放左侧（与线不重叠且符合阅读习惯）
        if ny > 0 or (abs(ny) < 0.2 and nx > 0):
            nx, ny = -nx, -ny
        tw, th = self._annot_box_size(fm, text)
        if abs(dx) >= abs(dy):
            # 水平段默认在上方：分段长度标注默认也画在该点上方，需留出高度；
            # 若该点同时有连接点标注（同样在右上方），再让开它的高度，避免叠字。
            _f_l, _c_l, fm_l = self._annot_font("length")
            gap = fm_l.height() + 6.0
            for bi, bp in enumerate(self.break_points(bundle)):
                note = self._break_note(bundle, bi)
                if (note and str(note.get("label") or "").strip()
                        and abs(bp.x() - mid.x()) <= 2.0
                        and abs(bp.y() - mid.y()) <= 2.0):
                    _f_c, _c_c, fm_c = self._annot_font("conn")
                    gap = max(gap, fm_c.height() + 14.0)
                    break
            dist = th / 2.0 + max(9.0, gap)
        else:
            dist = max(th / 2.0, tw / 2.0) + 9.0
        off = bundle.get("label_off") or [0, 0]
        ox, oy = self._clamp_note_off(nx * dist, ny * dist,
                                      float(off[0]), float(off[1]), max_dist)
        left = mid.x() + nx * dist + ox - tw / 2.0
        top = mid.y() + ny * dist + oy - th / 2.0
        return QRectF(left, top, tw, th)

    def _paint_annotation(self, p, bundle, fm, mid, *, target, font=None, color=None):
        """电缆标注：只渲染预留的 `label` 字段；为空时不显示任何文字。

        线径 / 颜色属于引脚（原理图数据），不属于电缆；整束信息在右侧匹配表显示。
        """
        text = drawing_languages.display(self, "harness", bundle.get("label")).strip()
        if not text:
            return
        box = self._bundle_label_rect(bundle, fm, mid, self._label_max_dist())
        if box is None:
            return
        box = self._place_label_box(box, target)
        if font is not None:
            p.setFont(font)
        pen_color = self._drawing_ink(color or "#000000")
        p.setPen(QPen(pen_color, 1.0))
        p.setBrush(self._drawing_ink(QColor(255, 255, 255, 220)))
        p.drawRect(box)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(pen_color, 1.0))
        p.drawText(box.adjusted(4, 0, -4, 0),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self._fit_note_text(fm, text, box.width() - 8.0))
        if mid is not None:
            self._draw_annotation_arrow(p, box, mid, pen_color, "bundle")

    # ---------- 连接点标注（5/6/9） ----------
    @staticmethod
    def _break_note(bundle, idx):
        notes = bundle.get("break_notes") or []
        if 0 <= idx < len(notes) and isinstance(notes[idx], dict):
            return notes[idx]
        return None

    @staticmethod
    def _ensure_break_note(bundle, idx):
        notes = bundle.setdefault("break_notes", [])
        while len(notes) <= idx:
            notes.append({"label": "", "label_off": [0.0, 0.0]})
        if not isinstance(notes[idx], dict):
            notes[idx] = {"label": "", "label_off": [0.0, 0.0]}
        notes[idx].setdefault("label", "")
        notes[idx].setdefault("label_off", [0.0, 0.0])
        return notes[idx]

    def connection_target(self, bundle, key):
        """连接点标注的存储目标：设备锚点用 anchor 字典，电缆↔电缆用 break_notes[i]。"""
        if isinstance(key, str) and key.startswith("break:"):
            try:
                idx = int(key.split(":", 1)[1])
            except (TypeError, ValueError):
                return None
            if idx >= len(self.break_fracs(bundle)):
                return None
            return self._ensure_break_note(bundle, idx)
        if isinstance(key, str) and key.startswith(("joint:", "bend:")):
            if self._connection_point(bundle, key) is None:
                return None
            return bundle.setdefault("extra_conn_notes", {}).setdefault(
                key, {"label": "", "label_off": [0.0, 0.0]})
        anchor = bundle.get(key) if isinstance(bundle, dict) else None
        return anchor if isinstance(anchor, dict) else None

    def _connection_point(self, bundle, key):
        kind, _, index = key.partition(":")
        if kind in ("break", "joint", "bend") and index.isdecimal():
            index = int(index)
            if kind == "bend":
                points = bundle.get("points") or []
                return QPointF(*points[index]) if 0 < index < len(points) - 1 else None
            points = self.break_points(bundle) if kind == "break" else self.joint_points(bundle)
            return points[index] if 0 <= index < len(points) else None
        return self.anchor_point(bundle.get(key))

    def _paint_extra_connection(self, painter, bundle, bi, key, point, fm, font, color):
        if not self.export_mode:
            selected = self._conn_focus == (bi, key)
            if selected or self._hover_conn == (bi, key):
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(CONN_FOCUS_COLOR if selected else "#1976d2"), 1.5))
                painter.drawEllipse(point, 7.0, 7.0)
        note = (bundle.get("extra_conn_notes") or {}).get(key)
        if note:
            self._paint_conn_text(painter, drawing_languages.display(self, "harness", note.get("label")),
                                  note.get("label_off"), point, fm,
                                  target=("conn", bi, key), font=font, color=color)

    @classmethod
    def _conn_note_rect(cls, ep, off, fm, text, max_dist=None):
        tw, th = cls._annot_box_size(fm, text)
        ox, oy = float((off or [0, 0])[0]), float((off or [0, 0])[1])
        # 9：默认位置在连接点右上方，留 10px 间距，保证文字框与圆点不相交
        ox, oy = cls._clamp_note_off(10.0 + tw / 2.0, -10.0 - th / 2.0,
                                     ox, oy, max_dist)
        return QRectF(ep.x() + 10.0 + ox, ep.y() - th - 10.0 + oy, tw, th)

    def _paint_conn_text(self, p, text, off, ep, fm, *, target, font=None, color=None):
        """连接点标注文字：为空时只画点；自动避让连接点与线。"""
        text = str(text or "").strip()
        if not text:
            return
        box = self._conn_note_rect(ep, off, fm, text, self._label_max_dist())
        box = self._place_label_box(box, target)
        if font is not None:
            p.setFont(font)
        pen_color = self._drawing_ink(color or "#000000")
        p.setPen(QPen(pen_color, 1.0))
        p.setBrush(self._drawing_ink(QColor(255, 255, 255, 235)))
        p.drawRect(box)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(pen_color, 1.0))
        p.drawText(box.adjusted(4, 0, -4, 0),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self._fit_note_text(fm, text, box.width() - 8.0))
        self._draw_annotation_arrow(p, box, ep, pen_color, "conn")

    def _pick_note_target(self, pos):
        """9：图标先选中后，鼠标再点线/连接点 → 打开对应标注输入。"""
        if self.interaction == "conn_note":
            conn = self._connection_at(pos, tol=max(CONN_RADIUS, 16.0 / max(0.2, self.view_zoom)))
            if conn is None:
                return
            bi, key = conn[0], conn[1]
            self._conn_focus = (bi, key)
            self.update()
            self.connection_label_requested.emit(bi, key)
            self.set_interaction("none")
            self.mode_exited.emit()
            return
        seg = self._selectable_segment_at(pos) or self._segment_at(
            pos, tol=max(4.0, 12.0 / max(0.2, self.view_zoom)))
        fraction = None
        if seg is not None:
            bi, si, point = seg
            self.select_segment(bi, si, anchor_pos=point)
            fraction = self._note_selection_anchor[2]
        else:
            bi = self._bundle_at(pos)
            if bi is None:
                return
        self.bundle_label_requested.emit(bi, fraction)
        self.set_interaction("none")
        self.mode_exited.emit()

    def _paint_guides(self, p):
        """绘制时的水平 / 竖直对齐虚线（从纸张边缘贯穿到另一端）。"""
        if not self._guides:
            return
        paper = self.frame_rect().adjusted(FRAME_INSET, FRAME_INSET,
                                          -FRAME_INSET, -FRAME_INSET)
        for kind, value in self._guides:
            color = "#35b96a" if kind.startswith("wire_") else "#e53935"
            p.setPen(QPen(QColor(color), 1.0, Qt.PenStyle.DashLine))
            if kind.endswith("v"):
                p.drawLine(QPointF(value, paper.top()), QPointF(value, paper.bottom()))
            else:
                p.drawLine(QPointF(paper.left(), value), QPointF(paper.right(), value))

    def _paint_preview(self, p):
        if not self._points:
            if self._snap_pt is None:
                return
        ink = self._drawing_ink(BUNDLE_COLOR)
        if len(self._points) >= 2:
            p.setPen(QPen(ink, 1.2))
            for i in range(len(self._points) - 1):
                p.drawLine(QPointF(self._points[i][0], self._points[i][1]),
                           QPointF(self._points[i + 1][0], self._points[i + 1][1]))
        if self._points and self._cursor is not None:
            p.setPen(QPen(ink, 1.2, Qt.PenStyle.DashLine))
            start = QPointF(*self._points[-1])
            elbow = getattr(self, "_snap_elbow", None)
            if elbow is not None:
                p.drawLine(start, QPointF(*elbow))
                start = QPointF(*elbow)
            p.drawLine(start, self._cursor)
        if self._points:
            p.setPen(QPen(ink, 2.0))
            p.drawEllipse(QPointF(self._points[0][0], self._points[0][1]), 3, 3)

    def _paint_graphic_draft(self, painter):
        if self._graphic_draft is None:
            return
        start, end = self._graphic_draft
        rect = QRectF(start, end).normalized()
        painter.save()
        painter.setPen(QPen(self._drawing_ink(self.graphics.default_shape_color),
                            1, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.interaction == "arrow":
            painter.drawLine(start, end)
        elif self.interaction == "ellipse":
            painter.drawEllipse(rect)
        else:
            painter.drawRect(rect)
        painter.restore()

    def place_graphic_image(self, asset_id, pos):
        if not self.frame_rect().contains(pos):
            return False
        self.set_interaction("none")
        self.mode_exited.emit()
        if self.graphics.create_image_item(asset_id, pos) is None:
            return False
        self.graphics.commit()
        self.setFocus()
        return True

    # ---------- 鼠标 / 键盘 ----------
    def mousePressEvent(self, event):
        # 2/4：右键固定为平移，绘制态也保持草稿不打断，且绝不弹菜单
        if event.button() == Qt.MouseButton.RightButton:
            view = getattr(self, "view", None)
            if view is not None:
                view.begin_right_pan(event.globalPosition().toPoint())
            self._right_pan = True
            self.setFocus()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            pos = QPointF(event.position())
            if self.interaction in SHAPE_MODES:
                if self.frame_rect().contains(pos):
                    start = self.graphics._snap(pos)
                    self._graphic_draft = (start, start)
                    self.setFocus()
                event.accept()
                return
            if self.interaction == "none":
                if self.graphics.object_at(pos) is not None:
                    self.clear_selection(keep_graphics=True)
                    self.graphics.mouse_from_canvas(QEvent.Type.GraphicsSceneMousePress, event)
                    self.setFocus()
                    event.accept()
                    return
                if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    self.graphics.clearSelection()
        if self.interaction in ("bundle_note", "conn_note") \
                and event.button() == Qt.MouseButton.LeftButton:
            self._pick_note_target(QPointF(event.position()))
            event.accept()
            return
        if self.interaction == "draw":
            if event.button() == Qt.MouseButton.LeftButton:
                ortho = self.ortho or bool(
                    event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                pos = self._snap_draw_point(event.position(), ortho=ortho)
                tail = ([self._snap_elbow] if self._snap_elbow is not None else [])
                tail.append([pos.x(), pos.y()])
                if self._points:
                    # C13：新线与已有电缆相交 → 提示并禁止落点（不允许两条线穿过）
                    candidate = [self._points[-1], *tail]
                    if self.line_crossings(candidate):
                        self.cross_blocked.emit()
                        event.accept()
                        return
                    if self._snap_kind and self.has_overlap(candidate):
                        self.overlap_blocked.emit()
                        event.accept()
                        return
                else:
                    # D14：起笔点落在表格上 → 记录为选中表格，整块 50% 透明
                    self._start_table = self._snap_table
                self._points.extend(tail)
                if self._snap_table is not None:
                    self._dim_table(self._snap_table, 0.5)
                # 20：落点接到表格边缘/表格上的连接点 → 立即确认连接并结束本段，
                # 不再继续弯折延伸（起笔落在表格上时仍可继续画）。
                if self._snap_kind and len(self._points) >= 2:
                    self.setFocus()
                    self._finish_line()
                    event.accept()
                    return
                self._cursor = QPointF(event.position())
                self._snap_pt = None
                self._guides = []
                self.setFocus()
                self.update()
                event.accept()
                return
        elif self.interaction == "split":
            # 28：分离——点线即在该处切一刀，两段长度清空待填
            if event.button() == Qt.MouseButton.LeftButton:
                self.split_bundle_at(QPointF(event.position()))
            event.accept()
            return
        elif self.interaction == "merge":
            # 28：合并——依次点两条已连接的电缆
            if event.button() == Qt.MouseButton.LeftButton:
                self.merge_pick_at(QPointF(event.position()))
            event.accept()
            return
        elif self.interaction == "text":
            # 29：文字工具——单击图纸放置文字（弹出内容/字体/字号/颜色编辑）
            if event.button() == Qt.MouseButton.LeftButton:
                self.text_create_requested.emit(float(event.position().x()),
                                                float(event.position().y()))
                event.accept()
                return
        elif event.button() == Qt.MouseButton.LeftButton:
            self._overlap_notified = False
            self._label_selected = None       # 点空白/其它对象时先取消标注选中
            # 29：文字块优先命中——选中并开始拖动
            hit_text = self.text_at(QPointF(event.position()))
            if hit_text is not None:
                self.clear_selection()
                self._selected_text = hit_text.get("uid")
                self._text_drag = {
                    "uid": hit_text.get("uid"),
                    "pos": QPointF(event.position()),
                    "orig": (float(hit_text.get("x") or 0.0),
                             float(hit_text.get("y") or 0.0)),
                    "moved": False,
                }
                self.setFocus()
                self.update()
                event.accept()
                return
            self._selected_text = None
            # 9：连接点优先命中（命中区直径 24px），点击即选中并高亮
            conn_hit = self._connection_at(
                QPointF(event.position()), tol=max(CONN_RADIUS, 16.0 / max(0.2, self.view_zoom)))
            if conn_hit is not None:
                if self.begin_table_anchor_drag(event.position(), hit=conn_hit):
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                    event.accept()
                    return
                bi_c, key_c, _anchor_c, ep_c = conn_hit
                # 1：连接点优先命中且只选点本身——不选段、不选整条电缆
                self._selected_cards = []
                self._selected_bundle = None
                self.selected_segments = []
                self._conn_focus = (bi_c, key_c)
                self._junction_drag = self._begin_junction_drag(
                    bi_c, key_c, ep_c, event.position())
                self._junction_moved = False
                self._apply_selection()
                self.setCursor(Qt.CursorShape.ClosedHandCursor if self._junction_drag
                               else Qt.CursorShape.ArrowCursor)
                self.setFocus()
                self.update()
                self.selection_changed.emit()
                event.accept()
                return
            # 段长度标注可拖动（限距 40px，松手保存），单击即选中（蓝虚线框）
            # 15：标注命中框（下沿 +4px）会盖住电缆本体，导致“拖线”变成“拖标注”。
            # 按下点若同时落在电缆段上，只有落在标注框本体（未外扩）时才拖标注，
            # 否则把这次按下让给电缆拖动。
            press_pos = QPointF(event.position())
            len_hit = self._length_label_at(press_pos)
            if len_hit is not None:
                rect = self._length_rect(*len_hit)
                if (self._selectable_segment_at(event.position()) is not None
                        and not (rect is not None and rect.contains(press_pos))):
                    len_hit = None
            if len_hit is not None:
                bi, si = len_hit
                b = self.bundles[bi]
                self._select_label(("length", bi, si))
                self._length_drag = (bi, si, QPointF(event.position()),
                                     self._seg_length_offset(b, si))
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.setFocus()
                event.accept()
                return
            # 标注文字可拖动：命中文本框时优先进入拖动，单击即选中
            ann = self._annotation_at(QPointF(event.position()))
            if ann is not None:
                kind = ann[0]
                b = self.bundles[ann[1]]
                if kind == "bundle":
                    off = list(b.get("label_off") or [0, 0])
                else:
                    target = self.connection_target(b, ann[2])
                    off = list((target or {}).get("label_off") or [0, 0])
                self._select_label(ann)
                self._label_drag = (ann, QPointF(event.position()), off)
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.setFocus()
                event.accept()
                return
            ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            # 选择模式：命中优先级 段 > 折点 > 整条电缆，空白处开始框选
            seg = self._selectable_segment_at(event.position())
            if seg is not None:
                bi, si = seg[0], seg[1]
                if (not (ctrl or shift) and self._selected_cards
                        and ((bi, si) in self.selected_segments or bi == self._selected_bundle)):
                    self._start_group_drag()
                    self._group_wire_press = QPointF(event.position())
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                    self.setFocus()
                    event.accept()
                    return
                self.select_segment(bi, si, additive=ctrl, extend=shift,
                                    anchor_pos=event.position())
                if not (ctrl or shift):
                    bundle = self.bundles[bi]
                    pts = bundle.get("points") or []
                    # 17：整条平移唯一入口——无断点沿用 15/16 口径；有连接点则要求
                    # 每个黑断点都能由对方自由端点跟随，否则整条拖动会拉断连接。
                    if self._whole_drag_allowed(bi):
                        self._bundle_drag = (bi, QPointF(event.position()),
                                             [[float(p[0]), float(p[1])] for p in pts])
                        self._bundle_moved = False
                        self._drag_snapshot = (bi, [list(p) for p in pts])
                        self._snapshot_drag_backup()
                        self._drag_blocked = False
                if self._bundle_drag is not None or self._drag_vtx is not None:
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                else:
                    # 已连接电缆：点击只选中，不进入整体平移态
                    self.setCursor(Qt.CursorShape.ArrowCursor)
                self.setFocus()
                self.update()
                event.accept()
                return
            hit = self._vertex_at(event.position())
            if hit is not None:
                bi, pi = hit
                bundle = self.bundles[bi]
                pts = bundle.get("points") or []
                # B1：有连接点/断点/与其它电缆相接 → 锁死（整条与端点都不许）；
                # 16：统一到 point_locked —— 两端都连接时任何折点/端点都不可拖；
                # 单端连接只有“已连接的那一端”锁死，自由端/中间折点仍可拖。
                locked = self.point_locked(bi, pi)
                if locked:
                    found = self._segment_at(event.position())
                    n_segs = max(1, len(self.bundle_segments(bundle)))
                    si = found[1] if found is not None else (0 if pi == 0 else n_segs - 1)
                    self.select_segment(bi, si, additive=ctrl, extend=shift,
                                        anchor_pos=event.position())
                    self.setCursor(Qt.CursorShape.ArrowCursor)
                    self.setFocus()
                    self.update()
                    event.accept()
                    return
                # 23：折点写成真实断点后，按在折点上仍优先整条刚性平移（保持
                # 16 批口径）；只有不允许整条拖动时才单独拖这个折点。
                if (0 < pi < len(pts) - 1 and not (ctrl or shift)
                        and self._whole_drag_allowed(bi)):
                    self._bundle_drag = (bi, QPointF(event.position()),
                                         [[float(p[0]), float(p[1])] for p in pts])
                    self._bundle_moved = False
                    self._drag_snapshot = (bi, [list(p) for p in pts])
                    self._snapshot_drag_backup()
                    self._drag_blocked = False
                    self.setFocus()
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                    self.update()
                    event.accept()
                    return
                self._drag_vtx = hit
                self._drag_anchor = None
                self._drag_snapshot = (bi, [list(p) for p in pts])
                self._snapshot_drag_backup()
                self._drag_blocked = False
                self.setFocus()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.update()
                event.accept()
                return
            bi = self._bundle_at(event.position())
            if bi is not None:
                if self.break_fracs(self.bundles[bi]):
                    # 5：断开的电缆只能选段，绝不整条选中
                    found = self._segment_at(event.position())
                    self.select_segment(bi, found[1] if found is not None else 0,
                                        additive=ctrl, extend=shift)
                else:
                    self.select_bundle(bi, additive=ctrl, extend=shift)
                self.setFocus()
                self.update()
                event.accept()
                return
            if not (ctrl or shift):
                self.clear_selection()
            # 空白拖拽 = 橡皮筋框选（绘制模式不会走到这里）
            self._band = (QPointF(event.position()), QPointF(event.position()))
            self._band_additive = ctrl
            self._band_extend = shift
            self.setFocus()
            event.accept()
            return
        super().mousePressEvent(event)

    def handle_double_click(self, pos):
        """处理选择模式下的双击（画布与视图层共用）；返回 True 表示已消费。

        视图层会先调用本方法，因此这里不再依赖 Qt 把双击转发进
        QGraphicsProxyWidget；标题栏 / 图名条 / 图框内的判定也优先于
        “该处是否有图元”，双击图纸名称本身一定能打开图框内容。
        """
        if self.interaction != "none":
            return False
        pos = QPointF(pos)
        # 29：双击文字块 → 编辑内容 / 字体 / 字号 / 颜色
        hit_text = self.text_at(pos)
        if hit_text is not None:
            self._selected_text = hit_text.get("uid")
            self.update()
            self.text_edit_requested.emit(str(hit_text.get("uid")))
            return True
        # 标题栏（含图纸名称 / 图号 / 签署区）与左上角图名条：直接打开图框内容
        if self.title_block_rect().contains(pos) or self.title_band_rect().contains(pos):
            self.frame_edit_requested.emit()
            return True
        graphic = self.graphics.object_at(pos)
        if graphic is not None:
            self.clear_selection()
            graphic.setSelected(True)
            self.graphic_edit_requested.emit(graphic)
            return True
        annotation = self._annotation_at(pos)
        if annotation is not None:
            self._label_drag = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self._select_label(annotation)
            kind, bi, *keys = annotation
            if kind == "bundle":
                self.bundle_label_requested.emit(bi, None)
            else:
                self.connection_label_requested.emit(bi, keys[0])
            return True
        # 段长度：双击标注（或段本身）直接行内改长度，无需菜单
        hit = self._length_label_at(pos)
        if hit is None:
            found = self._selectable_segment_at(pos)
            if found is not None:
                hit = (found[0], found[1])
        if hit is not None:
            self.select_segment(hit[0], hit[1])
            self._begin_length_edit(hit[0], hit[1])
            return True
        # 画布空白 / 图形 / 连线：不弹图框内容，保持正常编辑手感
        return False

    def mouseDoubleClickEvent(self, event):
        if self.interaction == "draw" and event.button() == Qt.MouseButton.LeftButton \
                and self._points:
            self._finish_line()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton \
                and self.handle_double_click(event.position()):
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    # ---------- 行内编辑：图名 / 段长度 ----------
    def _close_inline_edit(self, commit=False):
        editor = self._title_edit
        if editor is None:
            return
        self._title_edit = None
        kind = getattr(editor, "_inline_kind", None)
        target = getattr(editor, "_inline_target", None)
        text = editor.text()
        try:
            editor.blockSignals(True)
            editor.deleteLater()
        except RuntimeError:
            pass
        if not commit:
            return
        if kind == "title":
            self.set_title_text(text, notify=True)
        elif kind == "length" and target:
            bi, si = target
            # 24：长度一律 mm；编辑框里可能带着 "mm" 后缀，解析时容错去掉
            raw = (text.strip().lower().replace("毫米", "")
                   .replace("mm", "").strip())
            try:
                val = float(raw)
            except (TypeError, ValueError):
                val = None
            if val is not None and math.isfinite(val) and val > 0 and 0 <= bi < len(self.bundles):
                b = self.bundles[bi]
                self.ensure_bundle_segments(b)
                lens = list(b.get("seg_lengths") or [])
                if 0 <= si < len(lens):
                    lens[si] = val
                    b["seg_lengths"] = lens
                    hide = list(b.get("seg_len_hide") or [])
                    if si < len(hide):
                        hide[si] = False     # 重新输入长度 → 恢复该段标注
                        b["seg_len_hide"] = hide
                    self.update()
                    self.bundles_changed.emit()

    def _open_inline_editor(self, rect, text, kind, target):
        self._close_inline_edit(commit=False)
        ed = QLineEdit(self)
        ed._inline_kind = kind
        ed._inline_target = target
        ed.setText(text)
        ed.setGeometry(rect.toRect())
        ed.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ed.setStyleSheet(
            "QLineEdit{background:#ffffff;color:#000000;"
            "border:1px solid #1565c0;padding:0 2px;font-size:8pt;}")
        ed.selectAll()
        ed.returnPressed.connect(lambda: self._close_inline_edit(commit=True))
        ed.editingFinished.connect(lambda: self._close_inline_edit(commit=True))
        shortcut = QShortcut(QKeySequence("Escape"), ed)
        shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        shortcut.activated.connect(lambda: self._close_inline_edit(commit=False))
        ed.show()
        ed.setFocus()
        ed.raise_()
        self._title_edit = ed

    def _begin_title_edit(self):
        band = self.title_band_rect()
        self._open_inline_editor(band, self.title_text, "title", None)

    def _begin_length_edit(self, bi, si):
        if not 0 <= bi < len(self.bundles):
            return
        b = self.bundles[bi]
        self.ensure_bundle_segments(b)
        segs = self.bundle_segments(b)
        if not 0 <= si < len(segs):
            return
        lens = list(b.get("seg_lengths") or [])
        val = lens[si] if si < len(lens) else None
        rect = self._length_rect(bi, si)
        if rect is None:
            return
        self._open_inline_editor(rect.adjusted(-2, -2, 2, 2),
                                 "" if val is None else f"{val:g} mm",
                                 "length", (bi, si))

    def _length_rect(self, bi, si):
        """段长度标注的绘制矩形（与 _paint_segment_length 保持一致）。"""
        if not 0 <= bi < len(self.bundles):
            return None
        b = self.bundles[bi]
        if self._seg_len_hidden(b, si):
            return None
        segs = self.bundle_segments(b)
        if not 0 <= si < len(segs):
            return None
        _sub, mid, length = segs[si]
        if mid is None:
            return None
        f, _col, fm = self._annot_font("length")
        text = (f"{length:g} mm" if length is not None else "—")
        tw = fm.horizontalAdvance(text) + 8
        th = fm.height() + 2
        ox, oy = self._seg_length_offset(b, si)
        return QRectF(mid.x() + 6.0 + ox, mid.y() - th - 2.0 + oy, tw, th)

    @staticmethod
    def _seg_length_offset(bundle, si):
        """段长度标注相对默认位置的偏移（拖动后保存，受 label_max_dist 夹持）。"""
        arr = bundle.get("seg_len_off") or []
        if 0 <= si < len(arr):
            try:
                return float(arr[si][0]), float(arr[si][1])
            except (TypeError, ValueError, IndexError):
                pass
        return 0.0, 0.0

    def _set_seg_length_offset(self, bi, si, ox, oy):
        b = self.bundles[bi]
        arr = list(b.get("seg_len_off") or [])
        while len(arr) < si + 1:
            arr.append([0.0, 0.0])
        arr[si] = [float(ox), float(oy)]
        b["seg_len_off"] = arr

    def _length_label_at(self, pos):
        for bi, b in enumerate(self.bundles):
            for si in range(len(self.bundle_segments(b))):
                rect = self._length_rect(bi, si)
                if rect is not None and rect.adjusted(-3, -4, 3, 4).contains(pos):
                    return bi, si
        return None

    def _band_finish(self):
        if not self._band:
            return
        a, b = self._band
        self._band = None
        rect = QRectF(a, b).normalized()
        if rect.width() < 3 or rect.height() < 3:
            self.update()
            return
        area = QPainterPath()
        area.addRect(rect)
        operation = (Qt.ItemSelectionOperation.AddToSelection if self._band_additive
                     else Qt.ItemSelectionOperation.ReplaceSelection)
        self.graphics.setSelectionArea(area, operation, Qt.ItemSelectionMode.IntersectsItemShape)
        cards = []
        for card in self._cards:
            try:
                img = QRectF(card.image.geometry())
                tbl = QRectF(card.table.geometry())
            except RuntimeError:
                continue
            if (not card.image.isHidden() and img.intersects(rect)) or tbl.intersects(rect):
                cards.append(card)
        corners = (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft())
        edges = [QLineF(start, end)
                 for start, end in zip(corners, corners[1:] + corners[:1])]
        segs = []
        for bi, bundle in enumerate(self.bundles):
            for si, (sub, _mid, _l) in enumerate(self.bundle_segments(bundle)):
                hit = False
                for i in range(len(sub) - 1):
                    p0 = QPointF(sub[i][0], sub[i][1])
                    p1 = QPointF(sub[i + 1][0], sub[i + 1][1])
                    line = QLineF(p0, p1)
                    if (rect.contains(p0) or rect.contains(p1)
                            or any(line.intersects(edge)[0] == QLineF.IntersectionType.BoundedIntersection
                                   for edge in edges)):
                        hit = True
                        break
                if hit:
                    segs.append((bi, si))
        if self._band_additive:
            for card in cards:
                if card not in self._selected_cards:
                    self._selected_cards.append(card)
            for key in segs:
                if key not in self.selected_segments:
                    self.selected_segments.append(key)
        elif self._band_extend and (self._selected_cards or self.selected_segments):
            if self._selected_cards and cards:
                try:
                    a0 = self._cards.index(self._selected_cards[-1])
                    b0 = self._cards.index(cards[-1])
                    lo, hi = sorted((a0, b0))
                    self._selected_cards = list(self._cards[lo:hi + 1])
                except ValueError:
                    self._selected_cards = cards
            if segs:
                self.selected_segments = segs
        else:
            self._selected_cards = cards
            self.selected_segments = segs
        # 5：含连接点的电缆只保留段选中，不整条高亮
        self._selected_bundle = None
        if segs and not self.break_fracs(self.bundles[segs[0][0]]):
            self._selected_bundle = segs[0][0]
        self._apply_selection()
        self.update()
        self.selection_changed.emit()

    def mouseMoveEvent(self, event):
        if self._graphic_draft is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._graphic_draft = (self._graphic_draft[0], self.graphics._snap(event.position()))
            self.update()
            event.accept()
            return
        if self.graphics.mouseGrabberItem() is not None:
            self.graphics.mouse_from_canvas(QEvent.Type.GraphicsSceneMouseMove, event)
            event.accept()
            return
        if self._table_anchor_drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move_table_anchor(event.position())
            event.accept()
            return
        if self._group_wire_press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            delta = event.position() - self._group_wire_press
            self.update_group_drag(delta.x(), delta.y())
            event.accept()
            return
        if getattr(self, "_junction_drag", None) and event.buttons() & Qt.MouseButton.LeftButton:
            moved = self._slide_junction(self._junction_drag, event.position())
            self._junction_moved = self._junction_moved or moved
            event.accept()
            return
        if getattr(self, "_right_pan", False) \
                and event.buttons() & Qt.MouseButton.RightButton:
            view = getattr(self, "view", None)
            if view is not None:
                view.right_pan_to(event.globalPosition().toPoint())
            event.accept()
            return
        # 29：图纸文字拖动（选择模式下按住文字块平移，位置即左上角）
        if self._text_drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            uid = self._text_drag.get("uid")
            start = self._text_drag.get("pos")
            ox, oy = self._text_drag.get("orig") or (0.0, 0.0)
            for item in self.texts:
                if item.get("uid") == uid:
                    dx = event.position().x() - start.x()
                    dy = event.position().y() - start.y()
                    if abs(dx) > 1 or abs(dy) > 1:
                        self._text_drag["moved"] = True
                    item["x"] = float(ox) + dx
                    item["y"] = float(oy) + dy
                    self.update()
                    break
            event.accept()
            return
        # 9：悬停连接点高亮（选择模式下）
        if self.interaction in ("none", "conn_note") and self._bundle_drag is None \
                and self._drag_vtx is None and self._label_drag is None \
                and self._length_drag is None and self._text_drag is None:
            conn = self._connection_at(QPointF(event.position()),
                                       tol=max(CONN_RADIUS, 16.0 / max(0.2, self.view_zoom)))
            key = (conn[0], conn[1]) if conn is not None else None
            if key != self._hover_conn:
                self._hover_conn = key
                self.update()
        if self._band is not None:
            self._band = (self._band[0], QPointF(event.position()))
            self.update()
            event.accept()
            return
        if self._length_drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            bi, si, start, orig = self._length_drag
            if 0 <= bi < len(self.bundles):
                dx = event.position().x() - start.x()
                dy = event.position().y() - start.y()
                ox, oy = orig[0] + dx, orig[1] + dy
                # 限距：线长标注用独立的 len_label_max_dist（线束图设置可调），
                # 以「文字框中心相对段中点」的偏移量计算，超出则等比夹在圈上
                rect = self._length_rect(bi, si)
                tw = rect.width() if rect is not None else 30.0
                th = rect.height() if rect is not None else 12.0
                max_d = self._length_max_dist()
                cx = 6.0 + tw / 2.0 + ox
                cy = -(th + 2.0) + th / 2.0 + oy
                dist = math.hypot(cx, cy)
                if dist > max_d > 0:
                    k = max_d / dist
                    ox = cx * k - 6.0 - tw / 2.0
                    oy = cy * k + (th + 2.0) - th / 2.0
                self._set_seg_length_offset(bi, si, ox, oy)
                self.update()
            event.accept()
            return
        if self._label_drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            ann, start, orig = self._label_drag
            dx = event.position().x() - start.x()
            dy = event.position().y() - start.y()
            b = self.bundles[ann[1]]
            target = b if ann[0] == "bundle" else self.connection_target(b, ann[2])
            if isinstance(target, dict):
                max_d = self._label_max_dist()
                ox, oy = float(orig[0]) + dx, float(orig[1]) + dy
                if ann[0] == "bundle":
                    _f, _c, fm = self._annot_font("bundle")
                    # 7：拖动基准 = 标注锚点（label_frac 所属段），与绘制口径一致
                    mid = self._bundle_label_anchor(b)[0] or self.bundle_midpoint(b)
                    raw = self._bundle_label_rect(b, fm, mid, None)
                    # 基准位置 = 默认法向偏移（与当前 label_off 无关）。必须用当前
                    # offset 反算：若用按下时的原偏移，拖动过程中 base 会随当前偏移
                    # 漂移，连续小幅 move 时越拖越“回缩”，限距夹取无法稳定停在圆上。
                    cur = list(b.get("label_off") or [0, 0])
                    base_x = raw.center().x() - mid.x() - float(cur[0])
                    base_y = raw.center().y() - mid.y() - float(cur[1])
                else:
                    _f, _c, fm = self._annot_font("conn")
                    if ann[2] in ("anchor_start", "anchor_end"):
                        text = " ".join(s for s in (
                            str(target.get("label") or "").strip(),
                            str(target.get("note") or "").strip()) if s)
                    else:
                        text = str(target.get("label") or "").strip()
                    tw, th = self._annot_box_size(fm, text)
                    base_x, base_y = 10.0 + tw / 2.0, -10.0 - th / 2.0
                ox, oy = self._clamp_note_off(base_x, base_y, ox, oy, max_d)
                target["label_off"] = [ox, oy]
                self.update()
            event.accept()
            return
        if self._bundle_drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            bi, start, orig = self._bundle_drag
            if 0 <= bi < len(self.bundles):
                dx = event.position().x() - start.x()
                dy = event.position().y() - start.y()
                if abs(dx) > 2 or abs(dy) > 2:
                    b = self.bundles[bi]
                    candidate = [[p[0] + dx, p[1] + dy] for p in orig]
                    # 17：交叉/重叠 + 连接点保持统一校验；被拒保持上一次合法几何
                    carries, reason = self._drag_candidate_plan(bi, candidate)
                    if reason is not None:
                        if not self._drag_blocked:
                            self._drag_blocked = True
                            if reason == "connection":
                                self.connection_blocked.emit()
                            else:
                                self.cross_blocked.emit()
                        event.accept()
                        return
                    self._drag_blocked = False
                    b["points"] = candidate
                    self._apply_drag_carries(carries)
                    self._bundle_moved = True
                    self.update()
                event.accept()
                return
        if self._drag_vtx is not None:
            bi, pi = self._drag_vtx
            if 0 <= bi < len(self.bundles):
                bundle = self.bundles[bi]
                pts = bundle.get("points") or []
                if 0 <= pi < len(pts):
                    pos = QPointF(event.position())
                    if self._has_fixed_connection(bundle):
                        self._extend_free_end(bi, pi, pos)
                        event.accept()
                        return
                    # 端点/线端拖到表格边缘 → 自动吸附到边框并生成连接点
                    self._drag_anchor = None
                    if len(pts) >= 2 and pi in (0, len(pts) - 1):
                        card, trect = self._table_at(pos)
                        if card is not None:
                            other = pts[1] if pi == 0 else pts[-2]
                            pos = self._border_point(trect, pos, other)
                            rx, ry = self._edge_ratio(pos, trect, 1.0)
                            self._drag_anchor = self._anchor_of(
                                card, rx, ry, kind="table", conn=True)
                            self._refresh_table_dims(card)
                        else:
                            self._refresh_table_dims(None)
                    # 17：交叉/重叠 + 连接点保持统一校验，拒绝则不写入
                    candidate = [list(p) for p in pts]
                    candidate[pi] = [float(pos.x()), float(pos.y())]
                    carries, reason = self._drag_candidate_plan(bi, candidate)
                    if reason is not None:
                        if not self._drag_blocked:
                            self._drag_blocked = True
                            if reason == "connection":
                                self.connection_blocked.emit()
                            else:
                                self.cross_blocked.emit()
                        event.accept()
                        return
                    self._drag_blocked = False
                    pts[:] = candidate
                    self._apply_drag_carries(carries)
                    # 端点离开插头 → 解除锚定，避免下一轮同步又把它拉回卡片
                    if pi == 0:
                        bundle.pop("anchor_start", None)
                    if pi == len(pts) - 1:
                        bundle.pop("anchor_end", None)
                    self.update()
                    event.accept()
                    return
        if self.interaction == "draw":
            # 捕捉：插头卡片中心 → 已有电缆端点/折点 → 网格；Shift / 正交开关约束
            ortho = self.ortho or bool(
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            pt = self._snap_draw_point(event.position(), ortho=ortho)
            self._snap_pt = pt
            # D14：光标悬停在表格上时整块 50% 透明，提示可落点
            self._refresh_table_dims(self._snap_table)
            self._cursor = pt
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._graphic_draft is not None:
                start, _ = self._graphic_draft
                end = self.graphics._snap(event.position())
                kind = self.interaction
                self.set_interaction("none")
                self.mode_exited.emit()
                if self.graphics.create_shape(kind, start, end) is not None:
                    self.graphics.commit()
                event.accept()
                return
            if self.graphics.mouseGrabberItem() is not None:
                self.graphics.mouse_from_canvas(QEvent.Type.GraphicsSceneMouseRelease, event)
                self.graphics.commit()
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton:
            if self._table_anchor_drag is not None:
                self.end_table_anchor_drag()
                self.setCursor(Qt.CursorShape.ArrowCursor)
                event.accept()
                return
            if self._group_wire_press is not None:
                moved = self._group_delta != (0, 0)
                self.end_group_drag()
                if moved:
                    self.bundles_changed.emit()
                self.setCursor(Qt.CursorShape.ArrowCursor)
                event.accept()
                return
        if getattr(self, "_junction_drag", None) and event.button() == Qt.MouseButton.LeftButton:
            self._junction_drag = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if self._junction_moved:
                self.bundles_changed.emit()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton and self._right_pan:
            self._right_pan = False
            view = getattr(self, "view", None)
            if view is not None:
                view.end_right_pan()
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        if self._text_drag is not None and event.button() == Qt.MouseButton.LeftButton:
            # 29：文字拖动结束——有位移才写回工程状态（撤销/保存按一次拖动记一次）
            moved = bool(self._text_drag.get("moved"))
            self._text_drag = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if moved and callable(self.texts_changed_cb):
                self.texts_changed_cb()
            self.update()
            event.accept()
            return
        if self._band is not None and event.button() == Qt.MouseButton.LeftButton:
            self._band_finish()
            self.setFocus()
            event.accept()
            return
        if self._length_drag is not None and event.button() == Qt.MouseButton.LeftButton:
            self._length_drag = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
            self.bundles_changed.emit()
            event.accept()
            return
        if self._label_drag is not None and event.button() == Qt.MouseButton.LeftButton:
            self._label_drag = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
            self.bundles_changed.emit()
            event.accept()
            return
        if self._bundle_drag is not None and event.button() == Qt.MouseButton.LeftButton:
            self._bundle_drag = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            blocked = self._drag_blocked
            self._drag_blocked = False
            if blocked:
                # B2：被拒绝的拖动完整回滚（含联动端点，几何/断点/交点集合均不变）
                self._restore_drag_backup()
                if self._drag_snapshot is not None:
                    bi, orig = self._drag_snapshot
                    if 0 <= bi < len(self.bundles):
                        self.bundles[bi]["points"] = [list(p) for p in orig]
                self._bundle_moved = False
                self.update()
            elif self._bundle_moved:
                self._bundle_moved = False
                if self._drag_snapshot is not None:
                    bi = self._drag_snapshot[0]
                    self._reconcile_whole_drag_anchors(bi)
                    # 17：锚点吸回后按最终几何再对齐一次联动端点；
                    # 移动不得删除连接点，故此处不再 prune（只有显式删除才清理）。
                    self._sync_break_carries(bi)
                    # 28：只补缺失的末端接点，不清理任何既有连接点
                    self._refresh_endpoint_joints()
                self.update()
                self.bundles_changed.emit()
            self._drag_backup = None
            self._drag_snapshot = None
            event.accept()
            return
        if self._drag_vtx is not None and event.button() == Qt.MouseButton.LeftButton:
            bi, pi = self._drag_vtx
            self._drag_vtx = None
            if 0 <= bi < len(self.bundles) and self._has_fixed_connection(self.bundles[bi]):
                self._drag_snapshot = None
                self._drag_backup = None
                self.setCursor(Qt.CursorShape.ArrowCursor)
                self.bundles_changed.emit()
                event.accept()
                return
            dragged_anchor = self._drag_anchor
            self._drag_anchor = None
            self._refresh_table_dims(None)
            self.setCursor(Qt.CursorShape.ArrowCursor)
            blocked = self._drag_blocked
            self._drag_blocked = False
            if blocked:
                # 17：回滚包含联动端点，避免“拒绝后分支端点停在半路”
                self._restore_drag_backup()
                if self._drag_snapshot is not None:
                    sb, orig = self._drag_snapshot
                    if 0 <= sb < len(self.bundles):
                        self.bundles[sb]["points"] = [list(p) for p in orig]
                self._drag_snapshot = None
                self.update()
                event.accept()
                return
            self._drag_backup = None
            self._drag_snapshot = None
            if 0 <= bi < len(self.bundles):
                b = self.bundles[bi]
                pts = b.get("points") or []
                self.ensure_bundle_segments(b)
                # C12：拖动端点后重新挂接（落在插头/表格上则更新 anchor，否则解除）
                if pts and pi in (0, len(pts) - 1):
                    pt = QPointF(float(pts[pi][0]), float(pts[pi][1]))
                    anchor = dragged_anchor or self._anchor_at(pt, tol=10.0)
                    key = "anchor_start" if pi == 0 else "anchor_end"
                    if anchor is not None:
                        b[key] = anchor
                    else:
                        b.pop(key, None)
                # 17：按最终几何对齐联动端点；移动不得删除连接点（不 prune）
                self._sync_break_carries(bi)
                # 23：拖动后新产生的折点同样落成真实断点（每段独立长度）
                if self.normalize_breaks(b):
                    self.ensure_bundle_segments(b)
                # 28：拖动后只补缺失的末端接点，绝不清理任何既有连接点
                self._refresh_endpoint_joints()
            self.update()
            self.bundles_changed.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        if self._cursor is not None or self._snap_pt is not None or self._guides or self._hover_conn:
            self._cursor = None
            self._snap_pt = None
            self._guides = []
            self._hover_conn = None
            self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event):
        from .selection import is_select_all
        if is_select_all(event) and self.interaction == "none":
            for item in self.graphics.items():
                item.setSelected(True)
            self._selected_cards = list(self._cards)
            self.selected_segments = [(bi, si) for bi, bundle in enumerate(self.bundles)
                                      for si in range(len(self.bundle_segments(bundle)))]
            self._selected_bundle = None
            self._conn_focus = None
            self._apply_selection()
            self.update()
            self.selection_changed.emit()
            event.accept()
            return
        if self.interaction == "none" and event.key() == Qt.Key.Key_Tab:
            bi = self._selected_bundle
            if bi is None and self.selected_segments:
                bi = self.selected_segments[0][0]
            if bi is not None and self._cycle_connection_focus(bi):
                event.accept()
                return
        if self.interaction == "none" and event.key() in (Qt.Key.Key_Delete,
                                                          Qt.Key.Key_Backspace):
            # 33：选中图纸文字 + 电缆/卡片时一次全部删除
            did = False
            if self._selected_text:
                did = self.delete_selected_text() or did
            if self.delete_selection():
                did = True
            if did:
                event.accept()
                return
        if event.key() == Qt.Key.Key_Escape and self.interaction != "none":
            # Esc：任何时候都立即退出电缆绘制 / 长度选择，清掉草稿与预览
            self._close_inline_edit(commit=False)
            self.set_interaction("none")
            self.mode_exited.emit()
            self.update()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self.has_selection():
            # 2/23：选择模式下 Esc 退出选择（线号 + 按段/整条/连接点焦点一起清）
            self.clear_selection()
            self.update()
            event.accept()
            return
        if self.interaction == "draw" and self._points:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._finish_line()
                event.accept()
                return
        super().keyPressEvent(event)

    def _cycle_connection_focus(self, bi):
        """9：Tab 在本段两端连接点之间循环切换高亮。"""
        if not 0 <= bi < len(self.bundles):
            return False
        b = self.bundles[bi]
        keys = []
        for key in ("anchor_start", "anchor_end"):
            anchor = b.get(key)
            if isinstance(anchor, dict) and self.anchor_point(anchor) is not None:
                keys.append(key)
        for idx in range(len(self.break_fracs(b))):
            keys.append("break:%d" % idx)
        if not keys:
            return False
        cur = self._conn_focus[1] if self._conn_focus \
            and self._conn_focus[0] == bi else None
        idx = keys.index(cur) + 1 if cur in keys else 0
        self._conn_focus = (bi, keys[idx % len(keys)])
        # 5：有连接点的电缆不整条高亮，只保留连接点焦点
        self._selected_bundle = None if self.break_fracs(b) else bi
        self.update()
        self.selection_changed.emit()
        return True

    def _connected_end(self, bi):
        """返回已连接的端：None=两端自由，'start'/'end'=单端已连接，'both'=两端已连接。"""
        if not 0 <= bi < len(self.bundles):
            return None
        b = self.bundles[bi]
        s = b.get("anchor_start")
        e = b.get("anchor_end")
        if s and e:
            return "both"
        if s:
            return "start"
        if e:
            return "end"
        return None

    def _segment_hot(self, pos):
        return self._selectable_segment_at(QPointF(pos)) is not None

    def _annotation_at(self, pos, tol=2.0):
        """Hit the visible box after overlap avoidance and translation."""
        for box, target in reversed(getattr(self, "_painted_annotations", ())):
            if box.adjusted(-tol, -tol, tol, tol).contains(pos):
                return target
        return None

    def _connection_at(self, pos, tol=CONN_HIT_TOL):
        """光标下的连接点 → (电缆索引, 键, 锚点/None, 画布点)。

        5：命中半径 12px；设备锚点与电缆↔电缆连接点（break:i）都参与，连接点优先。
        """
        best = None
        for bi, b in enumerate(self.bundles):
            for key in ("anchor_start", "anchor_end"):
                anchor = b.get(key)
                if not isinstance(anchor, dict):
                    continue
                ep = self.anchor_point(anchor)
                if ep is None:
                    continue
                d = math.hypot(ep.x() - pos.x(), ep.y() - pos.y())
                if d <= tol and (best is None or d < best[0]):
                    best = (d, bi, key, anchor, ep)
        junction = self._cable_junction_at(pos, tol)
        if junction is not None:
            point = junction[3]
            if best is None or math.hypot(point.x() - pos.x(), point.y() - pos.y()) <= best[0]:
                return junction
        for bi, bundle in enumerate(self.bundles):
            if not bundle.get("continuous_polyline"):
                continue
            bends = {(point.x(), point.y()) for point in self.bend_points(bundle)}
            for index, xy in enumerate(bundle.get("points") or []):
                if tuple(xy) not in bends:
                    continue
                point = QPointF(*xy)
                distance = QLineF(pos, point).length()
                if distance <= tol and (best is None or distance < best[0]):
                    best = (distance, bi, f"bend:{index}", None, point)
        return None if best is None else best[1:]

    def contextMenuEvent(self, event):
        # 2/4：线束画布不再有任何右键菜单；右键按住 = 平移视图
        event.accept()

    # ---------- 拖放 ----------
    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(MIME_HARNESS):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(MIME_HARNESS):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        if not event.mimeData().hasFormat(MIME_HARNESS):
            event.ignore()
            return
        try:
            data = json.loads(bytes(event.mimeData().data(MIME_HARNESS)).decode("utf-8"))
            part_id = int(data["part_id"])
            connector_id = int(data["connector_id"])
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            event.ignore()
            return
        self.connector_dropped.emit(part_id, connector_id, event.position().toPoint())
        event.acceptProposedAction()


def harness_list_cells(rows, *, include_drawing=False):
    headers = ["序号", "线号", "线径(mm²)", "插头", "线束颜色", "长度(mm)", "连接点数"]
    keys = ["no", "wires", "width", "plugs", "color", "length", "branch"]
    if include_drawing:
        headers.insert(0, "线束图纸")
        keys.insert(0, "drawing")
    return headers, [[row[key] for key in keys] for row in rows]


def write_harness_list_sheet(sheet, rows, *, include_drawing=False):
    from .schematic_tools import add_table_borders

    headers, values = harness_list_cells(rows, include_drawing=include_drawing)
    sheet.title = "线束清单"
    sheet.append(headers)
    for row in values:
        sheet.append(row)
    add_table_borders(sheet)
    sheet.freeze_panes = "A2"
    widths = (8, 14, 14, 42, 18, 14, 10)
    if include_drawing:
        widths = (24, *widths)
    for column, width in enumerate(widths):
        sheet.column_dimensions[chr(ord("A") + column)].width = width


def write_harness_connection_sheet(sheet, rows):
    from .schematic_tools import add_table_borders

    sheet.title = "插头接线表"
    sheet.append(["线束图纸", "插头", "引脚号", "线号", "线径(mm²)", "颜色"])
    for row in rows:
        sheet.append(row)
    add_table_borders(sheet)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in zip("ABCDEF", (24, 42, 12, 20, 14, 16)):
        sheet.column_dimensions[column].width = width


class HarnessWindow(QMainWindow, ImageAssetLibrary):
    """线束图独立窗口：左树列出柜外零部件与柜子插头，拖到右侧生成卡片。"""

    _asset_import_source = "线束图 · 导入图形"

    def __init__(self, db, parent=None, *, export_only=False):
        super().__init__(parent)
        self.db = db
        self._export_only = export_only
        self.setWindowTitle(i18n.tr("线束图"))
        self.resize(1400, 900)
        # 3：显式非模态，打开线束图时原理图仍可编辑；快捷键不独占
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._wire_map = {}
        self._annot_colors = {}
        self._annot_widths = {}
        self._bundle_color_map = {}
        self._tag_map = {}
        self._cards = []
        self._pending_cards = []
        self._selected_wire = ""
        self._draw_btn = None
        self._loading = True
        self._tree_quiet = False
        self._doc = {"version": DOC_VERSION, "active": "", "harnesses": []}
        self._active_id = ""
        # 撤销 / 重做（≥20 步）：保存整份文档 + 全局表格样式的快照
        self._undo_stack = []
        self._redo_stack = []
        self._undo_current = None
        self._restoring = False
        self._broken_uids = set()
        self._last_conn_keys = None
        self._frame_ui_guard = False

        self._build_ui()
        self._doc = self._load_doc()
        self._active_id = self._doc["active"]
        entry = self._active_harness() or self._doc["harnesses"][0]
        # 打开时不再恢复上次选中的线号：高亮只应在用户主动选择线时出现
        self._selected_wire = ""
        self.canvas.set_selected_wires([])
        self._pending_cards = entry["cards"]
        self.canvas.set_frame_cfg(self._frame_cfg_for_entry(entry))
        self._sync_frame_size_controls()
        self.canvas.set_bundles(entry["bundles"])
        # 打开窗口即恢复该图纸左上角的图名（每张图纸一份）
        self.canvas.set_title_text(entry.get("title") or entry.get("name") or "")
        self.canvas.title_changed_cb = self._on_title_changed
        self.canvas.set_texts(entry.get("texts") or [])
        self.canvas.graphics.load(entry.get("graphics") or [])
        self.canvas.texts_changed_cb = self._on_texts_changed
        self._populate_harness_combo()
        self.refresh_asset_list()
        repaired = self.refresh()
        self._loading = False
        self._save_active_into_doc()
        self._undo_current = self._history_signature()
        if repaired and not self._export_only:
            self._write_harness_state()
        self._update_hint()
        self._setup_shortcuts()
        # 3：线束模式自动刷新工程数据，删除零件后左侧状态 1 秒内同步
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._auto_refresh)
        if not export_only:
            self._timer.start()
        self.view.sync_canvas()

    # ---------- 界面 ----------
    def _build_ui(self):
        central = QWidget(self)
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)

        bar = QHBoxLayout()
        drawing_bar = QHBoxLayout()
        self.btn_select = QToolButton()
        self.btn_select.setCheckable(True)
        self.btn_select.setChecked(True)
        self.btn_select.setIcon(self._tool_icon("select"))
        self.btn_select.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_select.setToolTip(i18n.tr(
            "选择模式：点击或框选电缆、线段和卡片。可拖动连接点；横竖线同时相接时沿较长方向移动。"))
        bar.addWidget(self.btn_select)
        self.btn_draw = QToolButton()
        self.btn_draw.setCheckable(True)
        self.btn_draw.setIcon(self._cable_icon())
        self.btn_draw.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_draw.setToolTip("电缆绘制：左键依次落点，双击 / Enter 完成；端点捕捉插头与表格（右键=平移）")
        bar.addWidget(self.btn_draw)
        self.btn_polyline = QToolButton()
        self.btn_polyline.setCheckable(True)
        self.btn_polyline.setIcon(self._cable_icon(continuous=True))
        self.btn_polyline.setToolTip(i18n.tr(
            "连续折线：依次点击添加拐点，接线或按 Enter 完成，普通拐点不分段"))
        bar.addWidget(self.btn_polyline)
        self.btn_ortho = QToolButton()
        self.btn_ortho.setCheckable(True)
        self.btn_ortho.setIcon(self._tool_icon("ortho"))
        self.btn_ortho.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_ortho.setToolTip("正交模式：画线只走水平 / 垂直（也可按住 Shift 临时启用）")
        bar.addWidget(self.btn_ortho)
        self.btn_note = QToolButton()
        self.btn_note.setIcon(self._tool_icon("note"))
        self.btn_note.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_note.setCheckable(True)
        self.btn_note.setToolTip("标注线束备注：先选中电缆/段再点图标，或先点图标再点电缆（可拖动，随图纸保存）")
        bar.addWidget(self.btn_note)
        self.btn_conn_note = QToolButton()
        self.btn_conn_note.setCheckable(True)
        self.btn_conn_note.setIcon(self._tool_icon("conn_note"))
        self.btn_conn_note.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_conn_note.setToolTip("标注连接点：先选中连接点再点图标，或先点图标再点连接点")
        bar.addWidget(self.btn_conn_note)
        self.btn_split = QToolButton()
        self.btn_split.setCheckable(True)
        self.btn_split.setIcon(self._tool_icon("split"))
        self.btn_split.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_split.setToolTip("分离：点图标后在线上任意位置点击，切成两段，两段长度清空待填")
        bar.addWidget(self.btn_split)
        self.btn_merge = QToolButton()
        self.btn_merge.setCheckable(True)
        self.btn_merge.setIcon(self._tool_icon("merge"))
        self.btn_merge.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_merge.setToolTip("合并：可先选中两段，或点击本按钮后依次选择两段")
        bar.addWidget(self.btn_merge)
        self.btn_text = QToolButton()
        self.btn_text.setCheckable(True)
        self.btn_text.setIcon(self._tool_icon("text"))
        self.btn_text.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_text.setToolTip("图纸文字：点图标后在图纸中单击放置文字，支持多行 / 字体 / 字号 / 颜色；"
                                 "双击可再次编辑，拖动可移动，Delete 删除")
        drawing_bar.addWidget(self.btn_text)
        self._shape_buttons = {}
        self._drawing_asset_buttons = {}
        for kind, title in (("rect", "矩形"), ("ellipse", "椭圆"), ("arrow", "箭头")):
            button = QToolButton()
            button.setIcon(drawing_icons.mode_icon(kind, stroke_width=theme.SECONDARY_TOOL_STROKE))
            button.setToolTip(i18n.tr(title))
            button.setAccessibleName(i18n.tr(title))
            button.setCheckable(True)
            button.toggled.connect(lambda checked, k=kind: self._on_shape_tool(k, checked))
            drawing_bar.addWidget(button)
            self._shape_buttons[kind] = button
        for kind, title, slot in (
                ("image", "导入图形…", lambda: self._import_image_asset()),
                ("gallery", "从图库导入…", self._import_image_asset_from_gallery)):
            button = QToolButton()
            button.setIcon(self._asset_icon(kind))
            button.setToolTip(i18n.tr(title))
            button.setAccessibleName(i18n.tr(title))
            button.clicked.connect(slot)
            drawing_bar.addWidget(button)
            self._drawing_asset_buttons[kind] = button
        self.btn_delete = QToolButton()
        self.btn_delete.setIcon(self._tool_icon("delete"))
        self.btn_delete.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_delete.setToolTip("删除选中对象（电缆 / 段 / 卡片），等同于 Delete 键")
        bar.addWidget(self.btn_delete)
        self.btn_fit = QToolButton()
        self.btn_fit.setIcon(self._tool_icon("fit"))
        self.btn_fit.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_fit.setToolTip("缩放适配：整张图纸刚好落入视口（Ctrl+滚轮/滚轮可缩放）")
        bar.addWidget(self.btn_fit)
        self._table_arrange_buttons = {}
        for kind, tip in (
                ("h", "水平对齐：表格顶边对齐到最后选中的表格"),
                ("v", "垂直对齐：表格左边对齐到最后选中的表格"),
                ("hdist", "水平均分：固定两端表格，按横向位置等距排列"),
                ("vdist", "垂直均分：固定两端表格，按纵向位置等距排列")):
            button = QToolButton()
            button.setIcon(drawing_icons.align_icon(kind, stroke_width=theme.SECONDARY_TOOL_STROKE))
            button.setToolTip(i18n.tr(tip))
            button.setEnabled(False)
            button.clicked.connect(lambda _checked=False, k=kind: self._arrange_tables(k))
            self._table_arrange_buttons[kind] = button
            bar.addWidget(button)
        drawing_bar.addSpacing(8)
        drawing_bar.addWidget(QLabel("图纸尺寸"))
        self.cb_paper_size = QComboBox()
        for name in PAPER_SIZES:
            self.cb_paper_size.addItem(name, name)
        self.cb_paper_size.addItem(i18n.tr("自定义"), CUSTOM_PAPER)
        self.cb_paper_size.setFixedWidth(84)
        drawing_bar.addWidget(self.cb_paper_size)
        self.sp_frame_w = QDoubleSpinBox()
        self.sp_frame_w.setRange(50.0, FRAME_MAX / harness_config.PX_PER_MM)
        self.sp_frame_w.setDecimals(2)
        self.sp_frame_w.setKeyboardTracking(False)
        self.sp_frame_w.setSingleStep(10)
        self.sp_frame_w.setSuffix(" mm")
        self.sp_frame_w.setMinimumWidth(112)
        self.sp_frame_w.setToolTip("当前线束图纸宽度：修改后立即生效，并按每张图纸分别保存")
        self.sp_frame_h = QDoubleSpinBox()
        self.sp_frame_h.setRange(50.0, FRAME_MAX / harness_config.PX_PER_MM)
        self.sp_frame_h.setDecimals(2)
        self.sp_frame_h.setKeyboardTracking(False)
        self.sp_frame_h.setSingleStep(10)
        self.sp_frame_h.setSuffix(" mm")
        self.sp_frame_h.setMinimumWidth(112)
        self.sp_frame_h.setToolTip("当前线束图纸高度：修改后立即生效，并按每张图纸分别保存")
        drawing_bar.addWidget(self.sp_frame_w)
        drawing_bar.addWidget(QLabel("×"))
        drawing_bar.addWidget(self.sp_frame_h)
        drawing_bar.addStretch(1)
        bar.addSpacing(8)
        # 32：线束颜色 —— 顶部操作栏色块（与原理图导线颜色按钮同一风格）。
        # 只决定线束图中线条的画图颜色；选中即生效（已画好的线 / 选中的线一起变）。
        self.btn_bundle_color = QPushButton()
        self.btn_bundle_color.setFixedSize(18, 18)
        self.btn_bundle_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_bundle_color.clicked.connect(self._pick_bundle_color)
        bar.addWidget(self.btn_bundle_color)
        self._sync_bundle_color_button(_default_drawing_color())
        self.btn_settings = QToolButton()
        self.btn_settings.setIcon(self._tool_icon("settings"))
        self.btn_settings.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_settings.setToolTip("打开线束图设置（图框尺寸、图纸内容、绘制快捷键）")
        bar.addWidget(self.btn_settings)
        bar.addStretch(1)
        # 2：提示文字（原顶部红框内容）统一挪到窗口最底部的状态栏
        # 7：导出 PDF / DXF / XLSX 固定最右侧，纯文字按钮；外面加一个分组方框
        self.lbl_undo = QLabel("")
        self.lbl_undo.setProperty("muted", True)
        self.lbl_hint = QLabel("")
        sb = self.statusBar()
        sb.addPermanentWidget(self.lbl_undo)
        sb.addPermanentWidget(self.lbl_hint, 1)
        # 右下角工作计时（与主窗口共用同一进程时钟）
        self.work_timer_label = work_timer.attach_to_statusbar(sb)
        export_box = QFrame()
        export_box.setObjectName("harnessExportGroup")
        export_box.setStyleSheet(
            "QFrame#harnessExportGroup{border:1px solid #b8c0cc;"
            "border-radius:3px;background:transparent;}")
        eb = QHBoxLayout(export_box)
        eb.setContentsMargins(3, 1, 3, 1)
        eb.setSpacing(2)
        self.btn_export_pdf = QToolButton()
        self.btn_export_pdf.setText("PDF")
        self.btn_export_pdf.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_export_pdf.setToolTip("导出 PDF：按当前图框尺寸导出（只有纸张范围）")
        eb.addWidget(self.btn_export_pdf)
        self.btn_export_dxf = QToolButton()
        self.btn_export_dxf.setText("DXF")
        self.btn_export_dxf.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_export_dxf.setToolTip("导出 DXF：可在 CAD 中打开（电缆线/插头/长度标注）")
        eb.addWidget(self.btn_export_dxf)
        self.btn_export_list = QToolButton()
        self.btn_export_list.setText("XLSX")
        self.btn_export_list.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_export_list.setToolTip(i18n.tr("导出线束清单（XLSX）"))
        eb.addWidget(self.btn_export_list)
        bar.addWidget(export_box)
        self._icon_buttons = [
            self.btn_select, self.btn_draw, self.btn_polyline, self.btn_ortho,
            self.btn_note, self.btn_conn_note, self.btn_text,
            self.btn_split, self.btn_merge, self.btn_delete, self.btn_fit, self.btn_settings,
            *self._table_arrange_buttons.values(), *self._shape_buttons.values(),
            *self._drawing_asset_buttons.values()]
        self._export_buttons = [self.btn_export_pdf, self.btn_export_dxf,
                                self.btn_export_list]
        for btn in self._export_buttons:
            f = btn.font()
            f.setBold(True)
            f.setPointSizeF(7.5)
            btn.setFont(f)
            btn.setFixedSize(QSize(46, 28))
            theme.style_export_button(btn)
        for btn in self._icon_buttons:
            theme.style_toolbar_button(btn)
        outer.addWidget(theme.drawing_toolbar(bar, drawing_bar))

        # 三栏常显，左侧结构导航宽度固定为 250px。
        body = QHBoxLayout()
        body.setSpacing(6)
        outer.addLayout(body, 1)

        left = QWidget(central)
        left.setFixedWidth(250)
        left.setMinimumWidth(250)
        left.setMaximumWidth(250)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(4, 4, 6, 4)
        self.harness_left_split = QSplitter(Qt.Orientation.Vertical, left)
        self.harness_left_split.setObjectName("harnessLeftSplitter")
        self.harness_left_split.setChildrenCollapsible(False)
        lv.addWidget(self.harness_left_split)

        drawings = QWidget()
        drawings_layout = QVBoxLayout(drawings)
        drawings_layout.setContentsMargins(0, 0, 0, 0)
        drawings_layout.addWidget(QLabel("线束图纸（图纸）"))
        self.lst_harness = QListWidget(drawings)
        self.lst_harness.setObjectName(DRAWING_LIST_NAME)
        # 31：行距恒定 —— 统一行高 + 三态相同内边距，选中只换颜色
        self.lst_harness.setUniformItemSizes(True)
        self.lst_harness.setSpacing(0)
        self.lst_harness.setStyleSheet(_drawing_list_qss())
        self.lst_harness.setMinimumHeight(50)
        self.lst_harness.setToolTip("本工程的线束图纸；点选即切换，卡片/电缆/图框各自独立保存")
        drawings_layout.addWidget(self.lst_harness, 1)
        # 单击切图会重建列表项，Qt 的系统双击可能因此丢失 → 自己判定“两次按下”
        self._harness_last_click = (0.0, QPoint())
        self._harness_dbl_guard = 0.0
        self.lst_harness.viewport().installEventFilter(self)
        hb = QHBoxLayout()
        hb.setSpacing(2)
        self.btn_new_harness = QToolButton(drawings)
        self.btn_new_harness.setText("新建")
        self.btn_new_harness.setToolTip("新建一份线束图纸并切换到该图")
        hb.addWidget(self.btn_new_harness)
        self.btn_rename_harness = QToolButton(drawings)
        self.btn_rename_harness.setText("重命名")
        self.btn_rename_harness.setToolTip("重命名选中的线束图纸（图名标题条联动）")
        hb.addWidget(self.btn_rename_harness)
        self.btn_del_harness = QToolButton(drawings)
        self.btn_del_harness.setText("删除")
        self.btn_del_harness.setToolTip("删除选中的线束图纸（至少保留一张）")
        hb.addWidget(self.btn_del_harness)
        # 列表下方三个按钮：描边 + 圆角，颜色跟随主题
        self._theme_buttons = [self.btn_new_harness, self.btn_rename_harness,
                               self.btn_del_harness]
        for _btn in self._theme_buttons:
            _btn.setStyleSheet(theme.border_qss())
            _btn.setFixedHeight(26)
            _btn.setMinimumWidth(56)
            _btn.setFont(QFont("Microsoft YaHei", 9))
        hb.addStretch(1)
        drawings_layout.addLayout(hb)
        self.harness_left_split.addWidget(drawings)

        parts = QWidget()
        parts_layout = QVBoxLayout(parts)
        parts_layout.setContentsMargins(0, 0, 0, 0)
        parts_layout.setSpacing(2)
        self.tree = _HarnessTree(parts)
        part_tools = QGridLayout()
        part_tools.setSpacing(2)
        part_tools.setColumnStretch(0, 1)
        self.connector_search = QLineEdit(parts)
        self.connector_search.setProperty("compactSidebar", True)
        self.connector_search.setPlaceholderText(i18n.tr("搜索元件、型号或备注"))
        self.connector_search.setClearButtonEnabled(True)
        self.connector_search.textChanged.connect(self.tree.filter_parts)
        part_tools.addWidget(self.connector_search, 0, 0)
        self._parts_browse_buttons = {}
        for column, (kind, tip, slot) in enumerate((
                ("sidebar_expand", "展开全部元件", self.tree.expandAll),
                ("sidebar_collapse", "折叠元件列表", self.tree.collapseAll)), start=1):
            button = QToolButton(parts)
            button.setAutoRaise(True)
            button.setIconSize(QSize(16, 16))
            button.setFixedSize(23, 23)
            button.setIcon(drawing_icons.tool_icon(kind))
            button.setToolTip(i18n.tr(tip))
            button.setAccessibleName(i18n.tr(tip))
            button.clicked.connect(slot)
            part_tools.addWidget(button, 0, column)
            self._parts_browse_buttons[kind] = button
        parts_layout.addLayout(part_tools)
        self.connector_placement_filter = QComboBox(parts)
        self.connector_placement_filter.setProperty("compactSidebar", True)
        self.connector_placement_filter.addItem(i18n.tr("全部元件"), False)
        self.connector_placement_filter.addItem(i18n.tr("未放置"), True)
        self.connector_placement_filter.currentIndexChanged.connect(
            lambda _: self.tree.set_unplaced_only(bool(self.connector_placement_filter.currentData())))
        part_tools.addWidget(self.connector_placement_filter, 1, 0, 1, 3)
        # 双击左侧插头：定位到它所在的线束图纸并选中高亮（必要时跨图切换）
        self.tree.itemDoubleClicked.connect(self._on_tree_item_double_clicked)
        parts_layout.addWidget(self.tree, 1)
        self._build_image_asset_library()
        self.parts_tabs = QTabWidget()
        self.parts_tabs.setObjectName("harnessPartsTabs")
        self.parts_tabs.tabBar().setDrawBase(False)
        self.parts_tabs.tabBar().setExpanding(True)
        self.parts_tabs.tabBar().setUsesScrollButtons(False)
        self.parts_tabs.tabBar().setElideMode(Qt.TextElideMode.ElideRight)
        self.parts_tabs.addTab(parts, i18n.tr("元件列表"))
        self.parts_tabs.addTab(self.asset_page, i18n.tr("图片素材库"))
        self.harness_left_split.addWidget(self.parts_tabs)
        self.harness_left_split.setStretchFactor(1, 1)
        self.harness_left_split.setSizes([155, 500])
        remember_splitter(self.harness_left_split, "ui/harness_left_split")
        body.addWidget(left)

        middle = QWidget(central)
        mv = QVBoxLayout(middle)
        mv.setContentsMargins(0, 0, 6, 0)
        # 画布顶部不再放图纸页签：统一由左侧“线束图纸”列表切换
        # 画布不能先挂到普通父控件上，否则 QGraphicsScene.addWidget 无法嵌入，
        # 视图里只会看到一片空白（图框/网格/插头都画不出来）
        self.canvas = _HarnessCanvas(db=self.db)
        self.canvas.graphics.default_shape_color = _default_drawing_color()
        self.canvas.graphics.selectionChanged.connect(
            self._refresh_drawing_color_button, Qt.ConnectionType.QueuedConnection)
        self.canvas.graphics.committed.connect(self._on_graphics_changed)
        self.canvas.graphic_edit_requested.connect(self._edit_drawing_graphic)
        self.canvas.graphic_context_requested.connect(self._drawing_graphic_menu)
        self.canvas.drawing_languages = drawing_languages.for_project(self.db)
        # 39：合并两段线号不同时由本窗口弹窗选择保留哪个
        self.canvas.merge_designation_cb = self._choose_merge_designation
        self.view = _HarnessView(self.canvas, middle)
        # 视图底色与画布外围一致，避免纸张右侧出现另一种灰色块
        self.view.setBackgroundBrush(desk_color())
        mv.addWidget(self.view, 1)
        body.addWidget(middle, 1)

        right = QWidget(central)
        right.setFixedWidth(270)
        right.setMinimumWidth(270)
        right.setMaximumWidth(270)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 4, 4, 4)
        rv.addWidget(QLabel("原理图的线（选中即高亮所在电缆）"))
        self.ed_wire_filter = QLineEdit()
        self.ed_wire_filter.setPlaceholderText("搜索线号 / 插头 / 引脚")
        rv.addWidget(self.ed_wire_filter)
        self.wire_color_legend = WireColorLegend(columns=3, dark=self.canvas._dark_paper(), parent=right)
        rv.addWidget(self.wire_color_legend)
        self.lst_wires = QTreeWidget(right)
        self.lst_wires.setHeaderHidden(True)
        self.lst_wires.header().setStretchLastSection(False)
        self.lst_wires.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.lst_wires.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # Let the item delegate measure text width, including nested wire labels.
        self.lst_wires.setWordWrap(False)
        self.lst_wires.setUniformRowHeights(True)
        self.lst_wires.setToolTip(
            "列表的颜色名与文字色 = 原理图标注颜色（线束实物颜色），"
            "与插头表格「颜色」列、导出清单一致；没有标注写 x。\n"
            "顶部线束颜色只是画图颜色，只影响画布上的线，不改变本列表。")
        self.lst_wires.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self._wire_collapsed = set()
        self.lst_wires.itemCollapsed.connect(self._on_wire_group_collapsed)
        self.lst_wires.itemExpanded.connect(self._on_wire_group_expanded)
        rv.addWidget(self.lst_wires, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_wire_refresh = QPushButton("刷新列表")
        self.btn_wire_refresh.setToolTip("重新读取原理图连线（在原理图连线后点此刷新）")
        row.addWidget(self.btn_wire_refresh)
        rv.addLayout(row)
        # 2：红框里的提示文字统一挪到最底部（刷新按钮下方，整行换行）
        self.lbl_wire_info = QLabel("")
        self.lbl_wire_info.setWordWrap(True)
        rv.addWidget(self.lbl_wire_info)
        self.btn_wire_refresh.clicked.connect(self._on_wire_refresh)
        body.addWidget(right)

        self.canvas.connector_dropped.connect(self._add_card)
        self.canvas.line_done.connect(self._on_line_done)
        self.canvas.cross_blocked.connect(self._on_cross_blocked)
        self.canvas.overlap_blocked.connect(self._on_overlap_blocked)
        self.canvas.connection_blocked.connect(self._on_connection_blocked)
        self.canvas.bundle_label_requested.connect(self._edit_cable_label)
        self.canvas.connection_label_requested.connect(self._edit_connection_label)
        self.canvas.bundles_changed.connect(self._on_bundles_changed)
        self.canvas.mode_exited.connect(self._on_mode_exited)
        self.canvas.selection_changed.connect(self._on_canvas_selection_changed)
        self.canvas.card_delete_requested.connect(self._remove_card)
        self.canvas.frame_edit_requested.connect(self._on_edit_frame_content)
        self.canvas.text_create_requested.connect(self._on_text_create)
        self.canvas.text_edit_requested.connect(self._on_text_edit)
        self.canvas.card_scale_requested.connect(self._scale_card)
        self.canvas.card_columns_requested.connect(self._change_card_columns)
        self.canvas.table_style_requested.connect(self._open_table_style)
        self.btn_export_pdf.clicked.connect(self._export_pdf)
        self.btn_export_dxf.clicked.connect(self._export_dxf)
        self.btn_export_list.clicked.connect(self._export_harness_list)
        self.btn_settings.clicked.connect(self._open_settings)
        self.btn_draw.toggled.connect(self._on_draw_toggled)
        self.btn_polyline.toggled.connect(
            lambda checked: self._on_draw_toggled(checked, continuous=True))
        self.btn_select.toggled.connect(self._on_select_toggled)
        self.btn_ortho.setChecked(QSettings().value("ui/harness_ortho", False, type=bool))
        self.canvas.set_ortho(self.btn_ortho.isChecked())
        self.btn_ortho.toggled.connect(self._on_ortho_toggled)
        self.btn_note.clicked.connect(self._on_note_tool)
        self.btn_conn_note.clicked.connect(self._on_conn_note_tool)
        self.btn_split.toggled.connect(self._on_split_tool)
        self.btn_merge.toggled.connect(self._on_merge_tool)
        self.btn_text.toggled.connect(self._on_text_tool)
        self.btn_delete.clicked.connect(self._on_delete_tool)
        self.btn_fit.clicked.connect(self._on_fit_tool)
        self.cb_paper_size.currentIndexChanged.connect(self._on_paper_size_changed)
        self.sp_frame_w.valueChanged.connect(self._on_frame_size_changed)
        self.sp_frame_h.valueChanged.connect(self._on_frame_size_changed)
        self.lst_wires.itemSelectionChanged.connect(self._on_wire_selection)
        self.ed_wire_filter.textChanged.connect(self._filter_wire_tree)
        self.lst_harness.currentRowChanged.connect(self._on_harness_changed)
        self.lst_harness.itemDoubleClicked.connect(self._on_harness_double_clicked)
        self.btn_new_harness.clicked.connect(self._on_new_harness)
        self.btn_rename_harness.clicked.connect(self._on_rename_harness)
        self.btn_del_harness.clicked.connect(self._on_delete_harness)

    # ---------- 数据 ----------
    def _schematic_net_components(self, pages=None):
        try:
            pages = pages if pages is not None else self.db.list_pages()
        except Exception:
            return []
        return self._net_components_for_pages(pages)

    @staticmethod
    def _net_components_for_pages(pages):
        """19：原理图导线按实际电气连通性分组（并查集）。

        连通口径（只读原理图数据）：
          1) 同页两根导线 `canvas.wires_joined`（端点对接 / end_conn 接入 /
             共线重叠，断口不连）；
          2) 同页任意一根导线端点搭在另一根路径上（追加分支的 T 接；
             与原理图线束识别 `wire_bundles` 的几何口径一致）；
          3) 同页同一元件点位 `(el_uid, pin)` 被多根导线引用；
          4) `aux_base.uid` / `end_conn` 指向另一根导线的 uid；
          5) 同名跨接点、同名跨接块的对应可见点位。

        返回 [{"wires": [(page_index, wire_dict), ...],
                 "designations": {线号...}, "endpoints": [(pid, cid, pin), ...],
                 "pin_sources": {(pid, cid, pin): [(distance, annotation), ...]},
                 "colors": [hex...], "widths": [...]}]
        """
        el_maps = []
        entries = []
        for pi, page in enumerate(pages):
            el_maps.append({el.get("uid"): el for el in (page.get("elements") or [])
                            if el.get("uid")})
            for w in page.get("wires") or []:
                if not isinstance(w, dict):
                    continue
                raw = w.get("points")
                if not raw:
                    raw = w.get("_geom") or []
                pts = []
                for p in raw:
                    try:
                        pts.append(QPointF(float(p[0]), float(p[1])))
                    except (TypeError, ValueError, IndexError):
                        continue
                entries.append({"page": pi, "wire": w, "pts": pts,
                                "bbox": _bbox_of(pts)})
        n = len(entries)
        if not n:
            return []
        parent = list(range(n))
        links = [set() for _ in entries]

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(i, j):
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri

        def link(i, j):
            union(i, j)
            links[i].add(j)
            links[j].add(i)

        # 1) 同页几何连通（包围盒先初筛，避免全量两两比较）
        by_page = {}
        for i, e in enumerate(entries):
            by_page.setdefault(e["page"], []).append(i)
        for idxs in by_page.values():
            for x in range(len(idxs)):
                i = idxs[x]
                ai = entries[i]
                if not ai["pts"]:
                    continue
                for y in range(x + 1, len(idxs)):
                    j = idxs[y]
                    bj = entries[j]
                    if not bj["pts"]:
                        continue
                    if not _bbox_near(ai["bbox"], bj["bbox"], CONNECT_TOL):
                        continue
                    if wires_joined(ai["wire"], ai["pts"],
                                    bj["wire"], bj["pts"]) or _wires_touch(
                                        ai["wire"], ai["pts"],
                                        bj["wire"], bj["pts"]):
                        link(i, j)
        # 3/4/5) 同一元件点位 / aux_base / end_conn / cross_ref
        by_uid = {}
        for i, e in enumerate(entries):
            uid = str(e["wire"].get("uid") or "")
            if uid:
                by_uid.setdefault((e["page"], uid), i)
        blocks = cross_blocks_by_uid(pages)
        pin_owner, cross_members, des_owner = {}, {}, {}
        endpoint_entries = {}
        for i, e in enumerate(entries):
            w = e["wire"]
            e["endpoints"] = []
            # 同一线号本身就是同一电气网络（同名导线天然同网）
            des = str(w.get("wire_designation") or "").strip()
            if des:
                if des in des_owner:
                    union(i, des_owner[des])
                else:
                    des_owner[des] = i
            for side in ("a", "b"):
                ref = w.get(side) or {}
                if not isinstance(ref, dict):
                    continue
                el, pin = ref.get("el"), ref.get("pin")
                if el is None or pin is None:
                    continue
                element = el_maps[e["page"]].get(el)
                if element is not None and element.get("part_id") is not None:
                    endpoint = (element["part_id"], element.get("connector_id"), pin)
                    if endpoint not in e["endpoints"]:
                        e["endpoints"].append(endpoint)
                        endpoint_entries.setdefault(endpoint, set()).add(i)
                slot = (e["page"], str(el), str(pin))
                if slot in pin_owner:
                    link(i, pin_owner[slot])
                else:
                    pin_owner[slot] = i
            base = w.get("aux_base")
            if isinstance(base, dict):
                host = by_uid.get((e["page"], str(base.get("uid") or "")))
                if host is not None:
                    link(i, host)
            conn = w.get("end_conn")
            if isinstance(conn, dict):
                for v in conn.values():
                    if isinstance(v, str):
                        host = by_uid.get((e["page"], v))
                        if host is not None:
                            link(i, host)
            cross_ref = str(w.get("cross_ref") or "").strip()
            cross_names = cross_block_wire_names(w, blocks)
            if cross_ref:
                cross_names += (cross_ref,)
            for name in dict.fromkeys(cross_names):
                members = cross_members.setdefault(name, [])
                # 同名的多个跨页落点直接相通，取最近线号时各算一次跨页。
                for other in members:
                    link(i, other)
                members.append(i)

        def annotation_at(index):
            seen = set()
            while index is not None and index not in seen:
                seen.add(index)
                entry = entries[index]
                wire = entry["wire"]
                name = str(wire.get("wire_designation") or "").strip()
                if name:
                    color = str(wire.get("annot_color") or "").strip()
                    return {"designation": name, "width": wire.get("annot_width"),
                            "color": wire_color_hex(color) if color else "",
                            "color_name": _annot_color_label(color)}
                base = wire.get("aux_base")
                index = (by_uid.get((entry["page"], str(base.get("uid") or "")))
                         if isinstance(base, dict) else None)
            return None

        annotations = [annotation_at(i) for i in range(n)]

        def nearest_annotations(index, endpoint):
            # 各引线独立找线号，搜索时不能经本端子绕进另一根引线。
            visited = set(endpoint_entries[endpoint])
            frontier = {index}
            distance = 0
            while frontier:
                found = [annotations[i] for i in sorted(frontier) if annotations[i] is not None]
                if found:
                    return [(distance, info) for info in found]
                frontier = set().union(*(links[i] for i in frontier)) - visited
                visited = visited | frontier
                distance += 1
            return []
        groups = {}
        for i in range(n):
            groups.setdefault(find(i), []).append(i)
        out = []
        for idxs in groups.values():
            designations = set()
            endpoints = []
            pin_sources = {}
            colors, widths, color_names = [], [], []
            line_colors, line_color_names = [], []
            for i in idxs:
                e = entries[i]
                w = e["wire"]
                des = str(w.get("wire_designation") or "").strip()
                if des:
                    designations.add(des)
                for ep in e["endpoints"]:
                    if ep not in endpoints:
                        endpoints.append(ep)
                    sources = nearest_annotations(i, ep)
                    if len({info["designation"] for _, info in sources}) == 1:
                        pin_sources.setdefault(ep, []).extend(sources)
                # 用户规则：网络「颜色」= 原理图标注颜色（实物色）；
                # line_colors 另存画图颜色，供需要区分画图色/实物色的场景使用。
                ac = str(w.get("annot_color") or "").strip()
                if ac:
                    ah = wire_color_hex(ac)
                    if ah and ah not in colors:
                        colors.append(ah)
                    an = _annot_color_label(ac)
                    if an and an not in color_names:
                        color_names.append(an)
                lh = wire_bundle_color(w)
                if lh:
                    if lh not in line_colors:
                        line_colors.append(lh)
                    lc = _wire_color_label(lh)
                    if lc not in line_color_names:
                        line_color_names.append(lc)
                if w.get("annot_width") not in (None, ""):
                    widths.append(w["annot_width"])
            out.append({"wires": [(entries[i]["page"], entries[i]["wire"])
                                  for i in idxs],
                        "designations": designations,
                        "endpoints": endpoints,
                        "pin_sources": pin_sources,
                        "colors": colors,
                        "color_names": color_names,
                        "line_colors": line_colors,
                        "line_color_names": line_color_names,
                        "widths": widths})
        return out

    def _build_annot_color_map(self, components=None):
        """线号 → 原理图标注颜色（线束实物颜色）：{designation: {hex, name}}。

        用户规则：右侧「原理图的线」列表的颜色名/文字色、插头表格「颜色」列、
        导出清单三处必须是同一口径 —— 只取导线的 annot_color，
        绝不回落到画图颜色；没有标注就没有颜色（列表写 x）。

        同一线号在原理图里出现多个标注时，取承载导线最多的那个
        （与 `_build_wire_map` 选择线号的口径一致），并列按标注文本排序。
        """
        comps = (components if components is not None
                 else self._schematic_net_components())
        votes = {}
        for comp in comps:
            for _page, w in comp.get("wires") or []:
                des = str(w.get("wire_designation") or "").strip()
                ac = str(w.get("annot_color") or "").strip()
                if not des or not ac:
                    continue
                bucket = votes.setdefault(des, {})
                bucket[ac] = bucket.get(ac, 0) + 1
        out = {}
        for des, bucket in votes.items():
            ac = sorted(bucket.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            out[des] = {"hex": wire_color_hex(ac),
                        "name": _annot_color_label(ac)}
        return out

    def _build_wire_map(self, components=None):
        if components is None:
            components = self._schematic_net_components()
        return self._wire_map_for_components(components)

    @staticmethod
    def _wire_map_for_components(components):
        """保留同一引脚分别接入的线号，并独立解析每根导线的规格。"""
        sources_by_pin = {}
        specifications = {}
        for component in components:
            for pin, sources in component["pin_sources"].items():
                sources_by_pin.setdefault(pin, []).extend(sources)
            for _, wire in component["wires"]:
                name = str(wire.get("wire_designation") or "").strip()
                if not name:
                    continue
                color = str(wire.get("annot_color") or "").strip()
                values = specifications.setdefault(name, {"width": set(), "color": set(),
                                                          "color_name": set()})
                for field, value in (("width", wire.get("annot_width")),
                                     ("color", wire_color_hex(color) if color else ""),
                                     ("color_name", _annot_color_label(color))):
                    if value not in (None, ""):
                        values[field].add(value)

        out = {}
        for pin, sources in sources_by_pin.items():
            if not sources:
                continue
            by_name = {}
            for distance, info in sources:
                by_name.setdefault(info["designation"], []).append((distance, info))
            results = []
            for name, candidates in sorted(by_name.items()):
                distance = min(steps for steps, _ in candidates)
                nearest = [info for steps, info in candidates if steps == distance]
                result = {"designation": name}
                for field in ("width", "color", "color_name"):
                    local = {info[field] for info in nearest if info[field] not in (None, "")}
                    values = local or specifications.get(name, {}).get(field, set())
                    result[field] = next(iter(values)) if len(values) == 1 else None
                results.append(result)
            out[pin] = results
        return out

    def _build_wire_color_map(self, pages=None):
        """线号 → 线束颜色（wire_bundle_color，只读，不回写原理图）。"""
        out = {}
        try:
            pages = self.db.list_pages() if pages is None else pages
        except Exception:
            return out
        for page in pages:
            for w in page.get("wires") or []:
                des = str(w.get("wire_designation") or "").strip()
                hexv = wire_bundle_color(w)
                if des and hexv:
                    out.setdefault(des, hexv)
        return out

    def _bundle_render_color(self, bundle):
        """一条电缆的绘制颜色（hex）；无可用颜色返回空串走默认色。"""
        return self.canvas.bundle_render_color(bundle)

    def _connector_entries(self):
        """返回 [(part_id, part_name, connector_id, part, connector, conns)]。"""
        parts = self.db.list_project_parts()
        none_id = self.db.get_none_cabinet_id()
        mode = self.db.get_project_mode()
        out = []
        for p in parts:
            if p.get("kind") == "cabinet":
                continue
            if mode == "cabinet" and p.get("mounting") != "field":
                continue
            part, dev = self.db.get_part_context(p["id"])
            if not part or not dev:
                continue
            name = part.get("name") or dev.get("name") or ""
            conns = list(dev.get("connectors") or [])
            for conn in self._connectors_of_part(p, dev):
                out.append((part["id"], name, conn.get("id"), part, conn, conns))
        if mode != "none":
            for cab in self.db.list_cabinets():
                if none_id is not None and cab["id"] == none_id:
                    continue
                body = next((p for p in parts
                             if p.get("kind") == "cabinet"
                             and p.get("cabinet_id") == cab["id"]
                             and p.get("link_cabinet_id") == cab["id"]), None)
                if body is None:
                    continue
                part, dev = self.db.get_part_context(body["id"])
                if not part or not dev:
                    continue
                name = cab.get("name") or part.get("name") or ""
                conns = list(dev.get("connectors") or [])
                for conn in self._connectors_of_part(body, dev):
                    out.append((body["id"], name, conn.get("id"), part, conn, conns))
        return out

    @staticmethod
    def _connectors_of_part(part, dev):
        """该零部件实例实际包含的插头：绑定了 connector_id 就只取那一个。

        B柜1 / B柜2 这类同一设备的多个实例各自绑定一个插头，
        不应该把设备下的所有插头都挂到每个实例上（否则树里出现重复插头节点）。
        """
        conns = list(dev.get("connectors") or [])
        bound = part.get("connector_id")
        if bound is not None:
            picked = [c for c in conns if c.get("id") == bound]
            if picked:
                return picked
        return conns

    def _build_tag_map(self):
        """(part_id, connector_id) → 原理图里该零部件实例的标识（tag）。"""
        out = {}
        try:
            pages = self.db.list_pages()
        except Exception:
            return out
        for page in pages:
            for el in page.get("elements") or []:
                tag = str(el.get("tag") or "").strip()
                if not tag:
                    continue
                key = (el.get("part_id"), el.get("connector_id"))
                out.setdefault(key, tag)
                out.setdefault((el.get("part_id"), None), tag)
        return out

    # ---------- 原理图连线 → 自动电缆 / 自动线号 ----------
    def _schematic_connections(self):
        """原理图里两端都落在当前卡片上的线。

        返回 [{"a": (part_id, connector_id), "b": ..., "pin_a", "pin_b",
                "designation", "breaks"}]；只读取数据，与原理图画面无关。
        """
        cards = {(c.part_id, c.connector_id) for c in self._cards}
        if not cards:
            return []
        by_part = {}
        for pid, cid in cards:
            by_part.setdefault(pid, []).append(cid)

        def key_of(el):
            pid, cid = el.get("part_id"), el.get("connector_id")
            if cid is not None and (pid, cid) in cards:
                return (pid, cid)
            if cid is None:
                ids = by_part.get(pid) or []
                if len(ids) == 1:
                    return (pid, ids[0])
            return None

        out = []
        try:
            pages = self.db.list_pages()
        except Exception:
            return out
        for page in pages:
            el_by_uid = {el.get("uid"): el for el in page.get("elements") or []
                         if el.get("uid")}
            for w in page.get("wires") or []:
                a = w.get("a") or {}
                b = w.get("b") or {}
                ea = el_by_uid.get(a.get("el"))
                eb = el_by_uid.get(b.get("el"))
                if ea is None or eb is None:
                    continue
                ka, kb = key_of(ea), key_of(eb)
                if ka is None or kb is None or ka == kb:
                    continue
                des = str(w.get("wire_designation") or "").strip()
                if not des:
                    continue
                out.append({"a": ka, "b": kb,
                            "pin_a": a.get("pin"), "pin_b": b.get("pin"),
                            "designation": des,
                            "breaks": list(w.get("break_fracs") or [])})
        return out

    def _sync_auto_wires(self):
        """电缆内部线号 = 两端引脚线号的匹配集合（用户不手输线号）。

        matched 两边都有；only_a / only_b 只有单侧。`wires` 存并集供右侧高亮，
        匹配明细在 `_cable_match()` 里实时计算。
        29：追加连接 / 重算时只做增量同步 —— 原主号仍在新集合里就沿用，
        手工锁定（wire_manual）优先，不会被重排成 W1/W2 之类的新名字。
        """
        changed = False
        for b in self.canvas.bundles:
            info = self._cable_match(b)
            wires = ([w for w, _pa, _pb in info["matched"]]
                     + [w for w, _pa in info["only_a"]]
                     + [w for w, _pb in info["only_b"]])
            old_wires = list(b.get("wires") or [])
            old_wire = str(b.get("wire") or "")
            if b.get("wire_manual"):
                main = str(b["wire_manual"])
            elif old_wire and old_wire in wires:
                main = old_wire       # 重算不改名：旧主号仍有效就沿用
            elif info["matched"]:
                main = info["matched"][0][0]
            else:
                main = wires[0] if wires else ""
            if wires != old_wires or main != old_wire:
                b["wires"] = wires
                b["wire"] = main
                changed = True
        if changed:
            self.canvas.update()

    @staticmethod
    def _wire_lineage(name, parents):
        lineage = [name]
        seen = {name}
        while name in parents and parents[name] not in seen:
            name = parents[name]
            lineage.append(name)
            seen.add(name)
        return lineage

    def _compute_wire_path(self):
        names = self.canvas.selected_wires
        cache = {}
        parents = self._branch_parents(cache) if names else {}
        roots = {self._wire_lineage(name, parents)[-1] for name in names}
        try:
            dim = 1.0 - int(QSettings().value("ui/find_dim_pct", 70)) / 100.0
        except (TypeError, ValueError):
            dim = 0.3
        # 同家族未选中的关联线束保持适中透明度（不低于非连接线），主要靠线宽与外光晕突出选中线
        dim_other = max(0.32, min(0.45, dim + 0.06))
        out, seg_depths, branch_edges = {}, {}, {}
        junction_markers = []
        seen_juncs = set()
        dark = self.canvas._dark_paper()
        bundles_key = tuple(id(bundle) for bundle in self.canvas.bundles)

        def _is_active(member, root_name):
            if root_name in names or member in names:
                return True
            lin = self._wire_lineage(member, parents)
            return any(sel in lin for sel in names)

        for root in sorted(roots):
            routes, edges, _ = self._family_routes(root, self.canvas.bundles, cache)
            seg_members = cache.get(("family_seg_members", root, bundles_key)) or {}
            junc_details = cache.get(("family_junction_details", root, bundles_key)) or {}
            for (pt, parent_name), children in sorted(junc_details.items(), key=lambda kv: (kv[0][1], kv[0][0])):
                jkey = (round(pt[0], 1), round(pt[1], 1), parent_name)
                if jkey in seen_juncs or not children:
                    continue
                seen_juncs.add(jkey)
                p_depth = len(self._wire_lineage(parent_name, parents)) - 1
                if children[0].startswith("("):
                    c_depth = p_depth
                else:
                    c_depth = len(self._wire_lineage(children[0], parents)) - 1
                p_col = wire_find_color(p_depth, dark=dark)
                c_col = wire_find_color(c_depth, dark=dark)
                j_act = (parent_name in names) or bool(set(children) & names) or (root in names)
                junction_markers.append((pt, parent_name, children, p_col, c_col, j_act))
            for name in sorted(routes, key=lambda n: (n in names, n)):
                depth = len(self._wire_lineage(name, parents)) - 1
                active = _is_active(name, root)
                color = _with_opacity(wire_find_color(depth, dark=dark), 1.0 if active else dim_other)
                for uid, segments in routes[name].items():
                    for si, portion in segments.items():
                        if portion >= 1 - 1e-8:
                            out.setdefault(uid, set()).add(si)
                            dm = seg_depths.setdefault((uid, si), {})
                            dm[depth] = dm.get(depth, False) or active
                            for co in seg_members.get((uid, si), ()):
                                cd = len(self._wire_lineage(co, parents)) - 1
                                dm[cd] = dm.get(cd, False) or _is_active(co, root)
                        else:
                            branch_edges.setdefault((uid, si), []).extend(
                                (start, end, color) for start, end in edges[name, uid, si])
        styles = {}
        for key, dm in seg_depths.items():
            stripes = []
            for d in sorted(dm):
                act = dm[d]
                col = _with_opacity(wire_find_color(d, dark=dark), 1.0 if act else dim_other)
                stripes.append((col, 3.2 if act else 1.6))
            styles[key] = stripes
        self.canvas.set_wire_path(out, styles, branch_edges, junction_markers)
        return out

    def _family_routes(self, root, bundles, cache):
        key = ("family_routes", root, tuple(id(bundle) for bundle in bundles))
        if key not in cache:
            cache[key] = self._trace_wire_family(root, bundles, cache)
        return cache[key]

    def _trace_wire_family(self, root, bundles, cache):
        """Trace plug terminals back to the main wire and assign shared edges to their parent."""
        parents = self._branch_parents(cache)
        lineages = {name: self._wire_lineage(name, parents) for name in (*parents, root)}
        family = {name for name, lineage in lineages.items() if lineage[-1] == root}
        graph_key = ("harness_graph", tuple(id(bundle) for bundle in bundles))
        if graph_key not in cache:
            cache[graph_key] = self._wire_path_graph(bundles)
        nodes, graph, terms, segment_distances = cache[graph_key]
        # 仅按用户实际输入的段长度作为路径权重，未填写长度的段按 0 处理（不按像素距离估算）
        seg_phys = {}
        for bi, b in enumerate(bundles):
            for si, (_sub, _mid, seg_len) in enumerate(self.canvas.bundle_segments(b)):
                seg_phys[bi, si] = float(seg_len) if (seg_len is not None and seg_len > 0) else 0.0
        terminal_names, blocked = {}, set()
        for bi, bundle in enumerate(bundles):
            for side, anchor_key in enumerate(("anchor_start", "anchor_end")):
                node = terms[bi][side]
                anchor = bundle.get(anchor_key)
                if node is None or not anchor:
                    continue
                matches = {name for name, _ in self._endpoint_wire_rows(anchor, cache)[0]} & family
                if matches:
                    terminal_names.setdefault(node, set()).update(matches)
                else:
                    blocked.add((bi, node))

        routes, edges, junctions = {}, {}, {}
        seg_members = {}
        junction_details = {}
        source_groups = {}

        # 基本原则：
        # 1) 每根在当前线束图插头上真实出现的线号 src 作为其直接下级子线的源头独立追踪；
        #    若子线与主线压根不在同一段线束上重叠（如进柜子后再分出），它们互不产生假连接点。
        # 2) 从源头 src 到其各子线插头的路径上：2 条及以上子线重叠的部分归属 src（主线）；
        #    各子线只在“自己插头 ↔ 汇入主线的第一个连接点”这段独享路径上归属该子线，绝不串到主线上。
        present_wires = {w for ns in terminal_names.values() for w in ns}
        direct_children = {}
        for w in present_wires:
            anc = next((a for a in lineages[w][1:] if a in present_wires), None)
            if anc is not None:
                direct_children.setdefault(anc, set()).add(w)

        ordered_sources = sorted(
            present_wires,
            key=lambda w: (len(lineages[w]), natural_text_key(w)),
        )
        for src in ordered_sources:
            src_nodes = sorted(n for n, ns in terminal_names.items() if src in ns)
            if not src_nodes:
                continue
            children = {
                ch for ch in direct_children.get(src, set())
                if not any(ch in terminal_names.get(sn, set()) for sn in src_nodes)
            }
            targets = {src} | children
            if len(src_nodes) < 2 and not children:
                continue

            visited_src = set()
            for start in src_nodes:
                if start in visited_src:
                    continue
                distance = {start: 0.0}
                previous = {}
                order = []
                queue = [(0.0, start)]
                while queue:
                    cost, node = heapq.heappop(queue)
                    if cost != distance[node]:
                        continue
                    order.append(node)
                    for target, bi, si in graph.get(node, ()):
                        if (bi, node) in blocked or (bi, target) in blocked:
                            continue
                        phys = seg_phys.get((bi, si), 0.0)
                        if phys > 0.0:
                            seg_d = segment_distances.get((bi, si), 0.0)
                            frac = (math.dist(nodes[node], nodes[target]) / seg_d) if seg_d > 1e-6 else 1.0
                            edge_cost = phys * min(1.0, frac) + 1e-6
                        else:
                            edge_cost = 1e-6
                        next_cost = cost + edge_cost
                        if next_cost < distance.get(target, math.inf):
                            distance[target] = next_cost
                            previous[target] = (node, bi, si)
                            heapq.heappush(queue, (next_cost, target))
                visited_src.update(order)

                downstream = {}
                local_owners = {}
                local_owner_edges = {}
                for node in reversed(order):
                    names = downstream.pop(node, set()) | (terminal_names.get(node, set()) & targets)
                    if not names or node == start:
                        continue
                    upstream, bi, si = previous[node]
                    downstream.setdefault(upstream, set()).update(names)
                    # 重叠部分（>=2 条线汇合，或包含源头 src 自身）归属 src；单条子线独享段归属该子线
                    if src in names or len(names) >= 2:
                        owner = src
                    else:
                        owner = next(iter(names))
                    uid = str(bundles[bi].get("uid") or "")
                    if not uid:
                        continue
                    edge_frac = math.dist(nodes[node], nodes[upstream]) / segment_distances[bi, si]
                    segment = routes.setdefault(owner, {}).setdefault(uid, {})
                    segment[si] = segment.get(si, 0.0) + edge_frac
                    edges.setdefault((owner, uid, si), []).append((nodes[node], nodes[upstream]))
                    seg_members.setdefault((uid, si), set()).add(owner)
                    local_owners.setdefault(node, set()).add(owner)
                    local_owners.setdefault(upstream, set()).add(owner)
                    ek = (min(node, upstream), max(node, upstream), bi, si)
                    local_owner_edges.setdefault((node, owner), set()).add(ek)
                    local_owner_edges.setdefault((upstream, owner), set()).add(ek)

                # 记录本次 src 实际在柜外连通到的真实成员集合
                reached = {w for lnames in local_owners.values() for w in lnames}
                if reached:
                    source_groups.setdefault(src, set()).update(reached)
                # 1) 父→子真实分叉点（子线独享段与 src 重叠段相交）
                for node, lnames in local_owners.items():
                    if src not in lnames:
                        continue
                    t_at_node = terminal_names.get(node, set())
                    for ch in lnames:
                        if ch != src and ch in children and ch not in t_at_node:
                            pt = nodes[node]
                            junctions.setdefault(src, set()).add(pt)
                            junction_details.setdefault((pt, src), set()).add(ch)
                # 2) 同线号三通/多通并线连接点（同一线号在非插头节点处有 >=3 条分支路径汇合，如 GND/2/2 一分二）
                for (node, owner), e_set in local_owner_edges.items():
                    if len(e_set) >= 3 and owner not in terminal_names.get(node, set()):
                        pt = nodes[node]
                        junctions.setdefault(owner, set()).add(pt)
                        if (pt, owner) not in junction_details:
                            junction_details[(pt, owner)] = {f"({len(e_set)}路)"}

        cache[("family_seg_members", root, tuple(id(b) for b in bundles))] = seg_members
        cache[("family_groups", root, tuple(id(b) for b in bundles))] = source_groups
        cache[("family_junction_details", root, tuple(id(b) for b in bundles))] = {
            k: sorted(v, key=natural_text_key) for k, v in junction_details.items()
        }
        return routes, edges, junctions

    def _owned_wire_junctions(self, names, bundles, cache):
        parents = self._branch_parents(cache)
        roots = {self._wire_lineage(name, parents)[-1] for name in names}
        out = {}
        for root in roots:
            _, _, junctions = self._family_routes(root, bundles, cache)
            out.update(junctions)
        return out

    def _wire_path_graph(self, bundles):
        # 几何图：节点按 CONNECT_TOL 合并
        nodes = []

        def node_id(x, y):
            for i, (nx, ny) in enumerate(nodes):
                if math.hypot(x - nx, y - ny) <= CONNECT_TOL:
                    return i
            nodes.append((float(x), float(y)))
            return len(nodes) - 1

        adj = {}
        terms = []
        segment_distances = {}
        terminals = [tuple(p[:2]) for b in bundles if b.get("points")
                     for p in (b["points"][0], b["points"][-1])]
        for bi, b in enumerate(bundles):
            pts = b.get("points") or []
            segs = self.canvas.bundle_segments(b)
            if len(pts) < 2 or not segs:
                terms.append((None, None))
                continue
            t0 = node_id(pts[0][0], pts[0][1])
            t1 = node_id(pts[-1][0], pts[-1][1])
            terms.append((t0, t1))
            for si, (sub, _mid, _length) in enumerate(segs):
                for k in range(len(sub) - 1):
                    x, y = sub[k][:2]
                    nx, ny = sub[k + 1][:2]
                    dx, dy = nx - x, ny - y
                    squared = dx * dx + dy * dy
                    if not squared:
                        continue
                    cuts = {0.0: (x, y), 1.0: (nx, ny)}
                    for px, py in terminals:
                        t = ((px-x)*dx + (py-y)*dy) / squared
                        if 0 < t < 1 and math.hypot(px-x-t*dx, py-y-t*dy) <= CONNECT_TOL:
                            cuts[t] = (px, py)
                    ids = [node_id(*cuts[t]) for t in sorted(cuts)]
                    for u, v in zip(ids, ids[1:]):
                        if u == v:
                            continue
                        adj.setdefault(u, []).append((v, bi, si))
                        adj.setdefault(v, []).append((u, bi, si))
                        segment_distances[bi, si] = (segment_distances.get((bi, si), 0.0)
                                                     + math.dist(nodes[u], nodes[v]))
        return nodes, adj, terms, segment_distances

    def _auto_cables_from_schematic(self):
        """拖入两个插头后，若原理图里两者有走线关系 → 自动建“一条物理电缆”。

        模型：一条连接 = 一条电缆；不再按线号逐条生成。电缆内部线号由两端引脚
        匹配得到（见 `_sync_auto_wires`）。
        """
        conns = self._schematic_connections()
        if not conns:
            return 0
        groups = {}
        for c in conns:
            pair = frozenset((tuple(c["a"]), tuple(c["b"])))
            groups.setdefault(pair, []).append(c)
        existing_pairs = set()
        for b in self.canvas.bundles:
            keys = []
            for k in ("anchor_start", "anchor_end"):
                a = b.get(k) or {}
                if a.get("part_id") is None or a.get("connector_id") is None:
                    keys = []
                    break
                keys.append((a.get("part_id"), a.get("connector_id")))
            if len(keys) == 2:
                existing_pairs.add(frozenset(keys))
        added = 0
        for pair, items in groups.items():
            if frozenset(pair) in existing_pairs:
                continue        # 这一对插头已经有一条电缆（不按线号重复生成）
            cards = {k: self.canvas.card_for(*k) for k in pair}
            if any(c is None for c in cards.values()):
                continue
            ca, cb = cards[tuple(items[0]["a"])], cards[tuple(items[0]["b"])]
            ra, rb = QRectF(ca.table.geometry()), QRectF(cb.table.geometry())
            pa = self.canvas._border_point(ra, rb.center())
            pb = self.canvas._border_point(rb, ra.center())
            arx, ary = self.canvas._edge_ratio(pa, ra, 0.01)
            brx, bry = self.canvas._edge_ratio(pb, rb, 0.01)
            # A1：原理图单根线的“中断点”不是物理分支，自动电缆不据此切段
            fracs = []
            bundle = {
                "uid": uuid.uuid4().hex,
                "points": [[pa.x(), pa.y()], [pb.x(), pb.y()]],
                "label": "",
                "wire": "",
                "wires": [],
                "auto": True,
                "break_fracs": fracs,
                "seg_lengths": [None] * (len(fracs) + 1),
                "anchor_start": self.canvas._anchor_of(
                    ca, arx, ary, kind="table", conn=True),
                "anchor_end": self.canvas._anchor_of(
                    cb, brx, bry, kind="table", conn=True),
            }
            self.canvas.ensure_bundle_segments(bundle)
            self.canvas.add_bundle(bundle)
            existing_pairs.add(frozenset(pair))
            added += 1
        if added:
            self._sync_auto_wires()
            self.canvas.sync_card_links()
            self.canvas.update()
            self._update_content_extent()
            if not self._loading:
                self._save_state()
            self.statusBar().showMessage(
                i18n.trf("已按原理图自动生成 {n} 条电缆", n=added), 4000)
        return added

    def _connector_info(self, part_id, connector_id, *, include_image=True):
        """读取卡片数据：标题（元件·零件·型号）、图示、四字段引脚行。"""
        key = (part_id, connector_id)
        cache = getattr(self, "_refresh_connector_rows", None)
        if cache is not None and key in cache:
            data = cache[key]
        else:
            connector = _harness_connector(self.db, part_id, connector_id)
            data = None
            if connector is not None:
                title, pins = connector
                data = title, _connector_rows(part_id, connector_id, pins, self._wire_map)
            if cache is not None:
                cache[key] = data
        if data is None:
            return None
        title, rows = data
        image = None
        if include_image:
            try:
                image = self.db.get_connector_image(connector_id)
            except Exception:
                pass
        return title, image, rows

    def _sync_bundle_segments(self):
        """校正分段数量；A1 起不再用原理图中断点覆盖电缆分段。

        原理图里的“接头 / 中断点”属于单根导线的走线信息，不是线束的物理分支。
        线束分段只由绘制时插入的分支点决定（见 `_on_line_done`），因此这里只
        保证 seg_lengths 与当前段数一致，保留用户已输入的分段长度。
        """
        changed = False
        for bundle in self.canvas.bundles:
            if self.canvas.normalize_breaks(bundle):
                changed = True
            if self.canvas.ensure_bundle_segments(bundle):
                changed = True
        if changed:
            self.canvas.update()

    def _normalize_connection_splits(self):
        """23：把折点 / 末端连接点统一落成真实断点（连接点必须断开）。"""
        changed = False
        for bundle in self.canvas.bundles:
            if self.canvas.normalize_breaks(bundle):
                changed = True
            if self.canvas.ensure_bundle_segments(bundle):
                changed = True
        if changed:
            self.canvas.update()
        return changed


    # ---------- 持久化 ----------
    def _clean_cards(self, raw_cards, legacy=False):
        """清洗卡片规格：位置/尺寸/图示缩放平移，字段与旧版一致。

        legacy=True（旧文档 version<3）：旧表格高度是把行拉满设定高度留下的，
        载入时丢弃该高度，改为“按内容”紧凑排版，避免表内大片空白。
        """
        cards = []
        for c in raw_cards or []:
            if not isinstance(c, dict):
                continue
            pid = _safe_int(c.get("part_id"))
            cid = _safe_int(c.get("connector_id"))
            if pid is None or cid is None:
                continue
            ipos = c.get("image_pos")
            tpos = c.get("table_pos")
            if not (isinstance(ipos, list) and len(ipos) >= 2):
                ipos = [80, 80]
            if not (isinstance(tpos, list) and len(tpos) >= 2):
                tpos = [ipos[0], ipos[1] + 180]
            spec = {"part_id": pid, "connector_id": cid,
                    "image_pos": [ipos[0], ipos[1]],
                    "table_pos": [tpos[0], tpos[1]]}
            for key in ("image_w", "image_h", "table_w", "table_h", "table_cols",
                        "image_base_w", "image_base_h", "table_base_w", "table_base_h"):
                if key == "table_h" and legacy and not _safe_int(c.get("row_h")):
                    continue        # 旧文档丢弃“拉伸行高”的设定高度
                val = _safe_int(c.get(key))
                if val:
                    spec[key] = val
            if legacy and not _safe_int(c.get("row_h")):
                spec["table_h"] = 0     # 明确覆盖旧全局 260 的拉伸高度
            try:
                spec["image_zoom"] = float(c.get("image_zoom") or 1.0)
            except (TypeError, ValueError):
                spec["image_zoom"] = 1.0
            pan = c.get("image_pan")
            if isinstance(pan, list) and len(pan) >= 2:
                try:
                    spec["image_pan"] = [float(pan[0]), float(pan[1])]
                except (TypeError, ValueError):
                    pass
            try:
                scale = float(c.get("scale") or 1.0)
            except (TypeError, ValueError):
                scale = 1.0
            spec["scale"] = max(SCALE_MIN, min(SCALE_MAX, scale))
            widths = c.get("col_widths")
            # 多组表格会保存逐列像素（长度 = 组数 × 4），不能只认 4 列
            if isinstance(widths, list) and 4 <= len(widths) <= 400:
                try:
                    spec["col_widths"] = [max(6, int(v)) for v in widths]
                except (TypeError, ValueError):
                    pass
            row_h = _safe_int(c.get("row_h"))
            if row_h:
                spec["row_h"] = max(6, row_h)
            spec["table_folded"] = bool(c.get("table_folded"))
            cards.append(spec)
        return cards

    @staticmethod
    def _clean_offset(raw):
        """标注拖拽偏移：[dx, dy]；非法值归零。"""
        try:
            return [float(raw[0]), float(raw[1])]
        except (TypeError, ValueError, IndexError, KeyError):
            return [0.0, 0.0]

    def _clean_anchor(self, raw):
        """清洗锚点：图片中心 / 边缘，或表格边框连接点（kind=table）。"""
        if not isinstance(raw, dict):
            return None
        pid = _safe_int(raw.get("part_id"))
        cid = _safe_int(raw.get("connector_id"))
        if pid is None or cid is None:
            return None
        try:
            rx = max(0.0, min(1.0, float(raw.get("rx", 0.5))))
            ry = max(0.0, min(1.0, float(raw.get("ry", 0.5))))
        except (TypeError, ValueError):
            rx, ry = 0.5, 0.5
        kind = "table" if str(raw.get("kind") or "") == "table" else "image"
        return {"part_id": pid, "connector_id": cid, "rx": rx, "ry": ry,
                "kind": kind, "conn": bool(raw.get("conn")),
                "label": str(raw.get("label") or ""),
                "note": str(raw.get("note") or ""),
                "label_off": self._clean_offset(raw.get("label_off"))}

    def _clean_bundles(self, raw_bundles):
        """清洗线束折线与标注，丢弃不足两个点的无效线束。"""
        bundles = []
        for b in raw_bundles or []:
            if not isinstance(b, dict):
                continue
            raw_pts = b.get("points") or []
            pts = []
            try:
                for pt in raw_pts:
                    pts.append([float(pt[0]), float(pt[1])])
            except (TypeError, ValueError, IndexError):
                pts = []
            if len(pts) < 2:
                continue
            try:
                length = max(0.0, float(b.get("length") or 0))
            except (TypeError, ValueError):
                length = 0.0
            fracs = []
            for v in b.get("break_fracs") or []:
                try:
                    f = float(v)
                except (TypeError, ValueError):
                    continue
                if 0.02 < f < 0.98:
                    fracs.append(f)
            fracs.sort()
            clean = []
            for f in fracs:
                if not clean or f - clean[-1] > 0.02:
                    clean.append(f)
            lens = []
            for v in b.get("seg_lengths") or []:
                try:
                    v = float(v)
                    lens.append(v if v > 0 else None)
                except (TypeError, ValueError):
                    lens.append(None)
            n_seg = len(_HarnessCanvas.split_polyline(pts, clean))
            if len(lens) != n_seg:
                if not lens and length > 0:
                    # 旧数据整束长度 → 第一段长度
                    lens = [length] + [None] * max(0, n_seg - 1)
                else:
                    lens = [None] * n_seg
            offs = [self._clean_offset(v) for v in (b.get("seg_len_off") or [])]
            while len(offs) < n_seg:
                offs.append([0.0, 0.0])
            offs = offs[:n_seg]
            notes = []
            for v in b.get("break_notes") or []:
                if isinstance(v, dict):
                    notes.append({"label": str(v.get("label") or ""),
                                  "label_off": self._clean_offset(v.get("label_off"))})
                else:
                    notes.append({"label": str(v or ""), "label_off": [0.0, 0.0]})
            while len(notes) < len(clean):
                notes.append({"label": "", "label_off": [0.0, 0.0]})
            notes = notes[:len(clean)]
            # 旧工程中隐藏的长度仍保留原数值，重新显示该标注。
            hide = [False] * n_seg
            # 22：末端连接点（视觉黑点）——只保留合法坐标并去重
            joints = []
            for v in b.get("joint_pts") or []:
                try:
                    pv = [float(v[0]), float(v[1])]
                except (TypeError, ValueError, IndexError):
                    continue
                if not any(math.hypot(pv[0] - q[0], pv[1] - q[1]) < 0.5
                           for q in joints):
                    joints.append(pv)
            item = {"uid": str(b.get("uid") or uuid.uuid4().hex),
                    "points": pts,
                    "label": str(b.get("label") or ""),
                    "label_off": self._clean_offset(b.get("label_off")),
                    "label_frac": _HarnessCanvas._label_frac(b),
                    "seg_len_off": offs,
                    "wire": str(b.get("wire") or ""),
                    "wires": [str(n).strip() for n in (b.get("wires") or [])
                              if str(n or "").strip()],
                    "auto": bool(b.get("auto")),
                    "continuous_polyline": bool(b.get("continuous_polyline")),
                    "break_fracs": clean,
                    "break_notes": notes,
                    "seg_lengths": lens,
                    "seg_len_hide": hide,
                    "joint_pts": joints,
                    "draw_color": wire_color_hex(b.get("draw_color")),
                    "segment_colors": [wire_color_hex(value) for value in
                                       _segment_colors(b, n_seg)] if b.get("segment_colors") else [],
                    "extra_conn_notes": {
                        key: {"label": str(note.get("label") or ""),
                              "label_off": self._clean_offset(note.get("label_off"))}
                        for key, note in (b.get("extra_conn_notes") or {}).items()
                        if key.startswith(("joint:", "bend:")) and isinstance(note, dict)},
                    "split_guard": bool(b.get("split_guard"))}
            for key in ("anchor_start", "anchor_end"):
                anchor = self._clean_anchor(b.get(key))
                if anchor is not None:
                    item[key] = anchor
            # 23：旧工程里的折点 / 末端连接点升级为真实断点（每段独立长度）
            _HarnessCanvas.normalize_breaks(item)
            bundles.append(item)
        return self._migrate_bundles(bundles)

    @staticmethod
    def _migrate_bundles(bundles):
        """旧数据迁移：同一对插头的多条“按线号生成”的自动电缆合并成一条。

        合并后保留第一条的折线 / 分段长度，线号并入 `wires`（后续由两端引脚
        匹配重新计算）。手动绘制的电缆不受影响。
        """
        out, seen = [], {}
        for b in bundles:
            keys = []
            for k in ("anchor_start", "anchor_end"):
                a = b.get(k) or {}
                if a.get("part_id") is None or a.get("connector_id") is None:
                    keys = []
                    break
                keys.append((a.get("part_id"), a.get("connector_id"),
                             a.get("kind") or "image"))
            if b.get("auto") and len(keys) == 2:
                # 忽略 kind：同一对插头（图片或表格）都只保留一条物理电缆
                pair_key = frozenset((keys[0][:2], keys[1][:2]))
            else:
                pair_key = ("uid", b.get("uid"))
            if pair_key in seen:
                base = seen[pair_key]
                for w in b.get("wires") or []:
                    if w not in base["wires"]:
                        base["wires"].append(w)
                if not base.get("wire") and b.get("wire"):
                    base["wire"] = b["wire"]
                continue
            seen[pair_key] = b
            out.append(b)
        return out

    @staticmethod
    def _clean_frame(raw):
        """单张线束图纸的图框内容：只保留共用内容字段。"""
        if not isinstance(raw, dict):
            return {}
        return {key: str(raw.get(key) or "") for key in FRAME_CONTENT_KEYS}

    def _frame_cfg_for_entry(self, entry):
        """单张纸的尺寸与全局标题栏尺寸分别读取。"""
        entry = entry or {}
        cfg = dict(FRAME_DEFAULTS)
        cfg.update(size="自定义",
                   custom_w=entry.get("frame_w") or harness_config.num("frame_w"),
                   custom_h=entry.get("frame_h") or harness_config.num("frame_h"),
                   tb_w=harness_config.num("title_block_w"),
                   tb_h=harness_config.num("title_block_h"))
        frame = entry.get("frame") or {}
        if frame:
            for key in FRAME_CONTENT_KEYS:
                cfg[key] = str(frame.get(key) or "")
        else:
            try:
                legacy = self.db.get_frame_settings() or {}
            except Exception:
                legacy = {}
            for key in FRAME_CONTENT_KEYS:
                cfg[key] = str(legacy.get(key, FRAME_CONTENT_DEFAULTS[key]) or "")
        numbers = harness_page_numbers(self._doc.get("harnesses") or [])
        cfg.update(numbers.get(str(entry.get("id") or ""), {}))
        return cfg

    def _clean_harness(self, raw, index, legacy=False):
        """清洗单条线束条目；缺字段时回退到默认值。"""
        raw = raw if isinstance(raw, dict) else {}
        item = {"id": str(raw.get("id") or uuid.uuid4().hex),
                "name": str(raw.get("name") or f"线束 {index + 1}"),
                "title": str(raw.get("title") or ""),
                "frame_w": max(0, _safe_int(raw.get("frame_w")) or 0),
                "frame_h": max(0, _safe_int(raw.get("frame_h")) or 0),
                "cards": [], "bundles": [], "selected_wire": "",
                "selected_wires": []}
        item["title"] = item["title"].strip() or item["name"]
        item["cards"] = self._clean_cards(raw.get("cards"), legacy)
        item["bundles"] = self._clean_bundles(raw.get("bundles"))
        if raw.get("paper_size") == CUSTOM_PAPER:
            item["paper_size"] = CUSTOM_PAPER
        # 标题栏内容按图纸独立保存
        item["frame"] = self._clean_frame(raw.get("frame"))
        item["texts"] = _clean_texts(raw.get("texts"))
        item["graphics"] = [dict(element) for element in (raw.get("graphics") or [])
                            if isinstance(element, dict) and (
                                element.get("type") == "image"
                                or (element.get("type") == "shape"
                                    and element.get("kind") in SHAPE_MODES))]
        item["selected_wire"] = str(raw.get("selected_wire") or "")
        sel = [str(n).strip() for n in (raw.get("selected_wires") or [])
               if str(n or "").strip()]
        if not sel and item["selected_wire"]:
            sel = [item["selected_wire"]]
        item["selected_wires"] = sel
        return item

    def _load_doc(self):
        """读取多线束文档；旧版单份格式包装成“线束 1”，无数据则生成默认条目。"""
        data = {}
        if self.db is not None:
            try:
                data = json.loads(self.db.get_setting(STATE_KEY) or "{}")
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        raw_items = None
        if isinstance(data.get("harnesses"), list) and data["harnesses"]:
            # 多线束格式（version 2/3 结构相同，仅卡片高度清洗策略不同）
            raw_items = data["harnesses"]
        elif any(k in data for k in ("frame_w", "cards", "bundles", "selected_wire")):
            raw_items = [data]      # 旧格式：顶层就是单份线束状态
        doc = {"version": DOC_VERSION, "active": "", "harnesses": []}
        legacy = data.get("version") != DOC_VERSION
        for i, raw in enumerate(raw_items or []):
            if isinstance(raw, dict):
                doc["harnesses"].append(self._clean_harness(raw, i, legacy))
        if not doc["harnesses"]:
            doc["harnesses"].append(self._clean_harness({}, 0))
        active = str(data.get("active") or "")
        ids = {h["id"] for h in doc["harnesses"]}
        doc["active"] = active if active in ids else doc["harnesses"][0]["id"]
        return doc

    def _active_harness(self):
        for h in self._doc.get("harnesses") or []:
            if h.get("id") == self._active_id:
                return h
        return None

    def _on_title_changed(self, text):
        """图名标题条改完：立即写回当前线束并落盘（每张图纸一份）。"""
        self._save_active_into_doc()
        self._populate_harness_combo()
        if not self._loading:
            self._save_state()

    def _save_active_into_doc(self):
        """把运行时卡片/线束/图框/选中线号写回当前线束条目。"""
        entry = self._active_harness()
        if entry is None:
            return
        entry["title"] = str(self.canvas.title_text or entry.get("title") or "")
        entry["frame_w"] = int(self.canvas.frame_w)
        entry["frame_h"] = int(self.canvas.frame_h)
        entry["cards"] = [{
            "part_id": c.part_id,
            "connector_id": c.connector_id,
            "image_pos": [c.image.x(), c.image.y()],
            "table_pos": [c.table.x(), c.table.y()],
            "image_w": c.image.width(),
            "image_h": c.image.height(),
            "table_w": c.table.width(),
            "table_h": c.table.height(),
            "image_base_w": int(round(c.base_iw)),
            "image_base_h": int(round(c.base_ih)),
            "table_base_w": int(round(c.base_tw)),
            "table_base_h": int(round(c.base_th)),
            "table_cols": c.table._cols,
            "col_widths": c.table.layout_state()[0],
            "row_h": c.table.layout_state()[1],
            "image_zoom": c.image.view_state()[0],
            "image_pan": c.image.view_state()[1],
            "scale": c.scale,
            "table_folded": c.table.is_folded(),
        } for c in self._cards]
        entry["bundles"] = [dict(b) for b in self.canvas.bundles]
        entry["texts"] = [dict(t) for t in self.canvas.texts]
        entry["graphics"] = self.canvas.graphics.elements()
        entry["selected_wires"] = sorted(self.canvas.selected_wires)
        entry["selected_wire"] = entry["selected_wires"][0] \
            if entry["selected_wires"] else ""

    def _history_signature(self):
        """当前可撤销状态的签名：整份多线束文档 + 全局表格样式。"""
        snap = {"doc": self._doc, "style": harness_config.table_style(),
                "active": self._active_id}
        return json.dumps(snap, ensure_ascii=False, sort_keys=True, default=str)

    def _update_undo_label(self):
        if not hasattr(self, "lbl_undo"):
            return
        if self._undo_stack:
            self.lbl_undo.setText(i18n.trf("可撤销：{n}",
                                          n=self._undo_stack[-1][0]))
        elif self._redo_stack:
            self.lbl_undo.setText(i18n.trf("可重做：{n}",
                                          n=self._redo_stack[-1][0]))
        else:
            self.lbl_undo.setText("")

    def _undo(self):
        if not self._undo_stack:
            return
        name, sig = self._undo_stack.pop()
        self._redo_stack.append((name, self._undo_current))
        self._restore_history(sig)
        self.statusBar().showMessage(i18n.trf("已撤销：{n}", n=name), 3000)

    def _redo(self):
        if not self._redo_stack:
            return
        name, sig = self._redo_stack.pop()
        self._undo_stack.append((name, self._undo_current))
        self._restore_history(sig)
        self.statusBar().showMessage(i18n.trf("已重做：{n}", n=name), 3000)

    def _restore_history(self, sig):
        try:
            snap = json.loads(sig)
        except Exception:
            return
        self._restoring = True
        try:
            doc = snap.get("doc") or self._doc
            active = snap.get("active") or doc.get("active") or ""
            style = snap.get("style") or harness_config.table_style()
            if not self._restore_harness_positions(doc, active, style):
                self._doc = doc
                self._active_id = active
                harness_config.set_table_style(
                    ratio=style.get("ratio"), head_pt=style.get("head_pt"),
                    body_pt=style.get("body_pt"), row_factor=style.get("row_factor"),
                    col_widths=style.get("col_widths"))
                self._activate_harness(active)
            self.canvas.update()
        finally:
            self._restoring = False
        # 恢复后只落盘，不再走 _save_state 的历史比较：卡片/表格重建会把
        # 几何归一化，签名与恢复目标略有差异，若继续比较会反复压栈，
        # 导致撤销停留在同一步。
        self._save_active_into_doc()
        self._doc["version"] = DOC_VERSION
        self._doc["active"] = self._active_id
        self._write_harness_state()
        self._undo_current = self._history_signature()
        self._update_undo_label()

    def _restore_harness_positions(self, doc, active, style):
        """仅复原坐标和连线几何，复用已显示的插头图示、表格及其数据。"""
        if active != self._active_id or style != harness_config.table_style():
            return False
        current = self._active_harness()
        target = next((drawing for drawing in doc["harnesses"] if drawing["id"] == active), None)
        if current is None or target is None:
            return False
        if ([d for d in self._doc["harnesses"] if d is not current]
                != [d for d in doc["harnesses"] if d is not target]):
            return False

        def excluding(data, fields):
            return {key: value for key, value in data.items() if key not in fields}

        if excluding(current, {"cards", "bundles"}) != excluding(target, {"cards", "bundles"}):
            return False
        cards = target["cards"]
        if len(cards) != len(current["cards"]) or len(cards) != len(self._cards):
            return False
        card_fields = {"table_pos", "image_pos"}
        for card, before, after in zip(self._cards, current["cards"], cards):
            if (excluding(before, card_fields) != excluding(after, card_fields)
                    or (card.part_id, card.connector_id) != (after["part_id"], after["connector_id"])):
                return False
        wires = target["bundles"]
        fields = {"points", "break_fracs", "joint_pts"}
        if (len(wires) != len(current["bundles"])
                or any(excluding(a, fields) != excluding(b, fields)
                       for a, b in zip(current["bundles"], wires))):
            return False
        self._doc = doc
        for card, specs in zip(self._cards, cards):
            card.table.move(_safe_pos(specs["table_pos"], card.table.pos()))
            card.image.move(_safe_pos(specs["image_pos"], card.image.pos()))
            card.update_offsets()
        self.canvas.set_bundles(wires)
        self._compute_wire_path()
        self._update_content_extent()
        self._update_hint()
        return True

    def _write_harness_state(self):
        revision = self._harness_db_revision()
        try:
            self.db.set_setting(STATE_KEY, json.dumps(self._doc, ensure_ascii=False))
        except Exception:
            return
        # 只写线束布局不会改变原理图或库；已经待处理的其他改动仍留给刷新定时器。
        if revision is not None and revision == self._last_refresh_revision:
            after = self._harness_db_revision()
            if after is not None and revision[1:] == after[1:]:
                self._last_refresh_revision = after

    def _save_state(self, action=None):
        if self._export_only or getattr(self, "_loading", False) or self.db is None:
            return
        self._save_active_into_doc()
        self._doc["version"] = DOC_VERSION
        self._doc["active"] = self._active_id
        if not self._restoring:
            sig = self._history_signature()
            if self._undo_current is None:
                self._undo_current = sig
            elif sig != self._undo_current:
                self._undo_stack.append((action or i18n.tr("编辑"), self._undo_current))
                if len(self._undo_stack) > 40:
                    self._undo_stack.pop(0)
                self._redo_stack.clear()
                self._undo_current = sig
            self._update_undo_label()
        self._write_harness_state()

    # ---------- 多线束导航（左侧“线束图纸”列表） ----------
    def _drawing_row_height(self):
        """图纸列表统一行高（字体度量 + 固定内边距），与选中态无关。"""
        fm = QFontMetricsF(self.lst_harness.font())
        return int(math.ceil(fm.height())) + DRAWING_ROW_PAD * 2 + DRAWING_ROW_EXTRA

    def _populate_harness_combo(self):
        self.lst_harness.blockSignals(True)
        self.lst_harness.clear()
        row_h = self._drawing_row_height()
        row = -1
        for i, h in enumerate(self._doc.get("harnesses") or []):
            name = str(h.get("name") or "线束")
            title = str(h.get("title") or "").strip()
            text = name if (not title or title == name) else f"{name}｜{title}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, h.get("id"))
            item.setToolTip(text)
            # 31：显式固定行高，选中只改配色，不会把行撑高
            item.setSizeHint(QSize(0, row_h))
            self.lst_harness.addItem(item)
            if h.get("id") == self._active_id:
                row = i
        if row >= 0:
            self.lst_harness.setCurrentRow(row)
        self.lst_harness.blockSignals(False)

    def _on_harness_changed(self, row):
        if row < 0:
            return
        item = self.lst_harness.item(row)
        hid = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if hid and str(hid) != self._active_id:
            self._activate_harness(str(hid))

    def eventFilter(self, obj, event):
        """线束图纸列表：两次左键按下视为双击（单击切图会重建项，系统双击可能丢）。"""
        try:
            is_list_vp = obj is self.lst_harness.viewport()
        except RuntimeError:
            return super().eventFilter(obj, event)
        if is_list_vp and event.type() == QEvent.Type.MouseButtonDblClick \
                and event.button() == Qt.MouseButton.LeftButton:
            # 单击切图会重建列表项，QListWidget 内部的双击信号会因按下索引失效
            # 而丢掉，这里直接按坐标取项处理。
            item = self.lst_harness.itemAt(event.position().toPoint())
            if item is not None:
                self._on_harness_double_clicked(item)
                event.accept()
                return True
        if is_list_vp and event.type() == QEvent.Type.MouseButtonPress \
                and event.button() == Qt.MouseButton.LeftButton:
            # 用事件自身的时间戳判定：单击切图期间的耗时不会算进双击间隔
            now = event.timestamp()
            pt = event.position().toPoint()
            t0, p0 = self._harness_last_click
            self._harness_last_click = (now, pt)
            if now - t0 <= 600 and (pt - p0).manhattanLength() <= 12:
                item = self.lst_harness.itemAt(pt)
                if item is not None:
                    self._on_harness_double_clicked(item)
                    event.accept()
                    return True
        return super().eventFilter(obj, event)

    def _on_harness_double_clicked(self, item):
        """双击左侧「线束图纸」列表名称 → 编辑这张图纸的图框内容。"""
        if item is None:
            return
        if time.monotonic() - self._harness_dbl_guard < 0.6:
            return
        self._harness_dbl_guard = time.monotonic()
        hid = item.data(Qt.ItemDataRole.UserRole)
        if hid and str(hid) != self._active_id:
            self._activate_harness(str(hid))
        self._on_edit_frame_content()

    def _next_harness_name(self):
        return f"线束 {len(self._doc.get('harnesses') or []) + 1}"

    def _new_harness(self, name=None):
        entry = self._clean_harness(
            {"name": str(name or "").strip() or self._next_harness_name()},
            len(self._doc.get("harnesses") or []))
        # 新图纸默认沿用当前图纸的图框内容（与原理图“沿用上一页”一致）
        prev = self._active_harness()
        if prev and not entry.get("frame"):
            entry["frame"] = dict(prev.get("frame") or {})
        if prev:
            entry["frame_w"] = int(prev.get("frame_w") or self.canvas.frame_w)
            entry["frame_h"] = int(prev.get("frame_h") or self.canvas.frame_h)
            if prev.get("paper_size") == CUSTOM_PAPER:
                entry["paper_size"] = CUSTOM_PAPER
        self._doc.setdefault("harnesses", []).append(entry)
        self._activate_harness(entry["id"])
        return entry

    def _on_new_harness(self):
        name, ok = QInputDialog.getText(self, i18n.tr("新建线束"), i18n.tr("线束名称："),
                                        text=self._next_harness_name())
        if not ok:
            return
        self._new_harness(str(name).strip() or self._next_harness_name())

    def _on_rename_harness(self):
        entry = self._active_harness()
        if entry is None:
            return
        old = str(entry.get("name") or "")
        name, ok = QInputDialog.getText(self, i18n.tr("重命名线束图"),
                                        i18n.tr("新的图纸名称："), text=old)
        name = str(name).strip()
        if not ok or not name or name == old:
            return
        self._rename_harness(name)

    def _rename_harness(self, name):
        """重命名当前图纸；图名标题条仍等于旧名（或空）时联动更新。"""
        entry = self._active_harness()
        if entry is None:
            return
        old = str(entry.get("name") or "")
        name = str(name).strip()
        if not name:
            return
        entry["name"] = name
        title = str(entry.get("title") or "").strip()
        if not title or title == old:
            entry["title"] = name
            self.canvas.set_title_text(name)
        self._populate_harness_combo()
        self._save_state()

    def _on_delete_harness(self):
        harnesses = self._doc.get("harnesses") or []
        if len(harnesses) <= 1:
            self.statusBar().showMessage(i18n.tr("至少保留一张线束图纸"), 3000)
            return
        entry = self._active_harness()
        if entry is None:
            return
        name = str(entry.get("name") or "")
        if QMessageBox.question(
                self, i18n.tr("删除线束图"),
                i18n.tr("确定删除“%s”？该图纸的卡片与电缆将一并删除。") % name,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._delete_active_harness()

    def _delete_active_harness(self):
        """删除当前图纸（跳过确认对话框，供按钮回调与自动化验证共用）。"""
        harnesses = self._doc.get("harnesses") or []
        entry = self._active_harness()
        if entry is None or len(harnesses) <= 1:
            return False
        hid = entry["id"]
        self._doc["harnesses"] = [h for h in harnesses if h.get("id") != hid]
        # 被删条目已移除，_activate_harness 不会再保存它；不要预先改 _active_id，
        # 否则会把当前画布内容写进下一张图纸（图名被覆盖）
        self._doc["active"] = ""
        nxt = self._doc["harnesses"][0]
        self._activate_harness(nxt["id"])
        self._save_state()
        return True

    def _clear_cards(self):
        # 切图紧接着装入另一份线束快照，不需要逐个断线和刷新列表。
        self.canvas.clear_selection()
        for card in self._cards:
            self._dispose_card(card)
        self._cards.clear()
        self._pending_cards = []

    def _activate_harness(self, hid):
        entry = next((h for h in self._doc.get("harnesses") or []
                      if h.get("id") == hid), None)
        if entry is None:
            return
        # 撤销/重做恢复时，画布仍是恢复前的状态；此时回写会把刚恢复的
        # bundles 覆盖掉，因此恢复期间跳过“保存当前线束”。
        if not getattr(self, "_restoring", False) and self._active_harness() is not None:
            self._save_active_into_doc()
        self._active_id = entry["id"]
        self._doc["active"] = self._active_id
        # 切换期间禁止落盘，避免 _clear_cards 触发的保存把目标条目清空
        was_loading = self._loading
        self._loading = True
        try:
            self._clear_cards()
            self.canvas.set_frame_cfg(self._frame_cfg_for_entry(entry))
            self._sync_frame_size_controls()
            self.canvas.set_bundles(entry["bundles"])
            self.canvas.set_title_text(entry.get("title") or entry.get("name") or "")
            self.canvas.title_changed_cb = self._on_title_changed
            self.canvas.set_texts(entry.get("texts") or [])
            self.canvas.graphics.load(entry.get("graphics") or [])
            self.canvas.texts_changed_cb = self._on_texts_changed
            # 切图后不恢复线号选中：否则点插头/切图会带出上一张图纸的线号高亮
            self._selected_wire = ""
            self.canvas.set_selected_wires([])
            self._pending_cards = entry["cards"]
            self.refresh()
        finally:
            self._loading = was_loading
        self.view.sync_canvas()
        self._populate_harness_combo()
        self._save_state()

    # ---------- 刷新 / 左侧树 ----------
    def _auto_refresh(self):
        if not self.isVisible():
            return
        if self.canvas.interaction == "draw" and self.canvas._points:
            return
        revision = self._harness_db_revision()
        if revision is None or revision != getattr(self, "_last_refresh_revision", None):
            self.refresh()

    def _harness_db_revision(self):
        try:
            conn = self.db.conn
            return (conn.total_changes,
                    conn.execute("PRAGMA main.data_version").fetchone()[0],
                    conn.execute("PRAGMA glib.data_version").fetchone()[0])
        except (AttributeError, sqlite3.Error, TypeError):
            return None

    def refresh(self, force=False):
        """刷新工程数据（线号映射、树、线号列表）；原理图已删除的卡片同步移除。

        force=True：打开线束窗口时强制全量重建（线号/插头/型号都直接读 DB，
        不复用任何启动时缓存），保证原理图是唯一数据源。
        """
        self._refresh_connector_rows = {}
        revision = self._harness_db_revision()
        try:
            repaired = self._refresh_project_data()
            self._last_refresh_revision = revision
        finally:
            self._refresh_connector_rows = None
        if repaired and not self._loading:
            self._save_state()
        return repaired

    def _refresh_project_data(self):
        pages = self.db.list_pages()
        comps = self._schematic_net_components(pages)
        self._wire_map = self._build_wire_map(comps)
        # 列表/表格/导出共用的「实物颜色」：只认原理图标注色 annot_color
        self._annot_colors = self._build_annot_color_map(comps)
        widths = {}
        for component in comps:
            for _, wire in component["wires"]:
                name = str(wire.get("wire_designation") or "").strip()
                try:
                    width = float(wire.get("annot_width"))
                except (TypeError, ValueError):
                    continue
                if name and math.isfinite(width) and width > 0:
                    widths.setdefault(name, set()).add(width)
        self._annot_widths = widths
        self._bundle_color_map = self._build_wire_color_map(pages)
        self.canvas.bundle_color_map = self._bundle_color_map
        self._tag_map = self._build_tag_map()
        entries = self._connector_entries()
        existing_keys = {(e[0], e[2]) for e in entries}
        changed = False
        self._tree_quiet = True
        try:
            repaired, relocated = self._repair_replaced_connector_refs(existing_keys)
            existing_cards = list(self._cards)
            self._restore_pending_cards()
            for key, (anchor, point) in relocated.items():
                if self.canvas.card_for(*key) is None:
                    self._recover_anchored_card(key, anchor, point)
            # 27：旧工程的“图片中心”锚点就地迁到引脚表中心（幂等）
            if self.canvas._migrate_image_center_anchors():
                self.canvas.update()
            for card in existing_cards:
                info = self._connector_info(card.part_id, card.connector_id)
                # 原理图已删除插头 → 卡片保留（几何与长度不丢），标记“已断开”
                changed = card.apply_info(info) or changed
        finally:
            self._tree_quiet = False
        # 计算断开的电缆：任一端插头在原理图里已不存在 → 红色虚线提示，
        # 不删除几何。注意不能用“已放置卡片”判断：卡片会保留，插头却已删除。
        broken = set()
        for b in self.canvas.bundles:
            for key in ("anchor_start", "anchor_end"):
                a = b.get(key)
                if isinstance(a, dict):
                    connector = a.get("part_id"), a.get("connector_id")
                    if (connector not in existing_keys
                            and self._connector_info(*connector, include_image=False) is None):
                        broken.add(b.get("uid"))
        self.canvas.broken_uids = broken
        # 原理图新增插头提示（不自动放到线束图）
        keys_now = existing_keys
        added = 0
        if self._last_conn_keys is not None:
            added = len(keys_now - self._last_conn_keys)
        self._last_conn_keys = keys_now
        # 卡片尺寸/位置可能因重排变化，连线端点跟着重新锚定
        self.canvas.sync_card_links()
        self._sync_bundle_segments()
        self._sync_auto_wires()
        self._populate_tree(entries)
        self._populate_wire_list()
        self.canvas.update()
        self._update_content_extent()
        self._update_hint()
        if added > 0 and not self._loading:
            self.lbl_hint.setText(i18n.trf(
                "原理图新增 {n} 个插头，可拖入线束图", n=added))
        if changed and not self._loading:
            self.statusBar().showMessage(
                i18n.tr("线束图已同步原理图修改（插头 / 引脚 / 线号）"), 4000)
        return repaired

    def _used_connector_keys(self):
        """当前卡片 + 所有线束条目中出现过的 (part_id, connector_id)。"""
        used = set()
        for card in self._cards:
            used.add((card.part_id, card.connector_id))
        for h in self._doc.get("harnesses") or []:
            if h.get("id") == self._active_id:
                continue
            for c in h.get("cards") or []:
                pid = _safe_int(c.get("part_id"))
                cid = _safe_int(c.get("connector_id"))
                if pid is not None and cid is not None:
                    used.add((pid, cid))
        return used

    @staticmethod
    def _tint_tree_item(item, used_ok, text):
        """按“已放入线束图”绿 / “未放入”红着色并追加提示。"""
        color = QColor(USED_COLOR if used_ok else theme.status_red())
        for col in range(max(1, item.columnCount())):
            item.setForeground(col, color)
        item.setToolTip(0, f"{text}\n" + (i18n.tr("已放入线束图") if used_ok
                                          else i18n.tr("未放入线束图")))

    def _populate_tree(self, entries=None):
        self.tree.ensurePolished()
        state = self.tree.browse_state()
        self.tree.clear()
        entries = self._connector_entries() if entries is None else entries
        used = self._used_connector_keys()
        no_cabinet = self.db.get_project_mode() == "none"
        ungrouped = QTreeWidgetItem([i18n.tr("全部零部件" if no_cabinet else "（未分配柜子）")])
        ungrouped.setData(0, self.tree.KEY_ROLE, "ungrouped")
        cabinet_groups = {}
        if not no_cabinet:
            for cab in self.db.list_cabinets():
                root = QTreeWidgetItem(self.tree, [cab["name"]])
                root.setFont(0, theme.cabinet_name_font())
                root.setData(0, self.tree.KEY_ROLE, f"cabinet:{cab['id']}")
                category_icons.set_item_icon(root, folder="cabinet")
                plugs = QTreeWidgetItem(root, [i18n.tr("柜子插头")])
                plugs.setData(0, self.tree.KEY_ROLE, f"plugs:{cab['id']}")
                category_icons.set_item_icon(plugs, folder="cabinet_connectors")
                outside = QTreeWidgetItem(root, [i18n.tr("柜外零部件")])
                outside.setData(0, self.tree.KEY_ROLE, f"outside:{cab['id']}")
                category_icons.set_item_icon(outside, folder="outside")
                cabinet_groups[cab["id"]] = (plugs, outside)
        groups = {}
        part_keys = {}
        for part_id, part_name, connector_id, part, conn, conns in entries:
            title = _connector_title_text(part_name, conn, conns)
            sections = cabinet_groups.get(part.get("cabinet_id"))
            part_details = [str(part.get(field) or "") for field in ("device_name", "part_number", "remark")]
            plug_details = [str(conn.get(field) or "") for field in ("model", "model_wire")]
            if sections and part.get("kind") == "cabinet":
                item = QTreeWidgetItem(sections[0], [_plug_seq(conn, conns) or i18n.tr("插头")])
                plug_details.extend(part_details)
            else:
                target = sections[1] if sections else ungrouped
                node = groups.get(part_id)
                if node is None:
                    node = QTreeWidgetItem(target, [part_name or i18n.tr("未命名")])
                    node.setData(0, self.tree.KEY_ROLE, f"part:{part_id}")
                    node.setData(0, self.tree.SEARCH_ROLE, " ".join(part_details))
                    groups[part_id] = node
                    part_keys[part_id] = []
                part_keys[part_id].append((part_id, connector_id))
                item = QTreeWidgetItem(node, [title])
            item.setData(0, self.tree.KEY_ROLE, f"connector:{part_id}:{connector_id}")
            item.setData(0, self.tree.SEARCH_ROLE, " ".join(plug_details))
            item.setData(0, self.tree.PLACED_ROLE, (part_id, connector_id) in used)
            item.setData(0, Qt.ItemDataRole.UserRole, {
                "type": "connector",
                "part_id": part_id,
                "connector_id": connector_id,
                "label": title,
            })
            self._tint_tree_item(item, (part_id, connector_id) in used, title)
            # 树里只保留插头层级，不再挂引脚子项
        # 零部件行：所有插头都已放入线束图才显示绿色
        if no_cabinet or not cabinet_groups or ungrouped.childCount():
            self.tree.addTopLevelItem(ungrouped)
            if not ungrouped.childCount():
                QTreeWidgetItem(ungrouped, [i18n.tr("（无零部件）")]).setDisabled(True)
        for part_id, node in groups.items():
            keys = part_keys[part_id]
            self._tint_tree_item(node, all(k in used for k in keys), node.text(0))
            # 只有一个插头的零部件，拖零部件行等同于拖该插头
            if len(keys) == 1 and node.data(0, Qt.ItemDataRole.UserRole) is None:
                pid, cid = keys[0]
                node.setData(0, Qt.ItemDataRole.UserRole, {
                    "type": "connector",
                    "part_id": pid,
                    "connector_id": cid,
                    "label": node.text(0),
                })
        for plugs, outside in cabinet_groups.values():
            for section, empty_label in ((plugs, "（无柜子插头）"),
                                         (outside, "（无柜外零部件）")):
                if not section.childCount():
                    QTreeWidgetItem(section, [i18n.tr(empty_label)]).setDisabled(True)
        self.tree.apply_filter()
        self.tree.restore_browse_state(state)

    def _selected_cable(self):
        """当前选中的电缆 → (索引, bundle)；优先取按段选中的那一条。"""
        canvas = self.canvas
        if canvas.selected_segments:
            bi = canvas.selected_segments[0][0]
            if 0 <= bi < len(canvas.bundles):
                return bi, canvas.bundles[bi]
        bi = getattr(canvas, "_selected_bundle", None)
        if bi is not None and 0 <= bi < len(canvas.bundles):
            return bi, canvas.bundles[bi]
        return None, None

    def _endpoint_wire_rows(self, anchor, _cache=None):
        """某端元件（插头卡片）的引脚线号 → [(线号, 引脚号)]（空线号忽略）。

        _cache：同一次批量计算内复用 (part_id, connector_id) 的表格数据，
        避免逐条电缆重复读库。
        """
        if not isinstance(anchor, dict):
            return [], ""
        pid = anchor.get("part_id")
        cid = anchor.get("connector_id")
        key = (pid, cid)
        if _cache is not None and key in _cache:
            info = _cache[key]
        else:
            info = self._connector_info(pid, cid, include_image=False)
            if _cache is not None:
                _cache[key] = info
        if not info:
            return [], ""
        rows = []
        for row in (info[2] or []):
            try:
                pin, wire = str(row[0] or ""), str(row[1] or "").strip()
            except (IndexError, TypeError):
                continue
            if wire and wire != "—":
                rows.append((wire, pin))
        name = str(info[0] or "").split(" · ")[0].strip() or f"插头 {cid}"
        return rows, name

    def _cable_match(self, bundle, _cache=None):
        """按两端引脚线号计算电缆内部的连通关系。

        matched = 两端线号相同（真正穿过这条电缆）；only_a / only_b = 只有一侧存在
        （接在该插头上、实际走别的电缆）。右侧列表/导出按“matched + 开放端单端线”
        取线，避免把只接一端的幻影线号算进来。
        """
        rows_a, name_a = self._endpoint_wire_rows(
            bundle.get("anchor_start"), _cache)
        rows_b, name_b = self._endpoint_wire_rows(
            bundle.get("anchor_end"), _cache)
        map_a, map_b = {}, {}
        for wire, pin in rows_a:
            map_a.setdefault(wire, pin)
        for wire, pin in rows_b:
            map_b.setdefault(wire, pin)
        matched = [(w, map_a[w], map_b[w]) for w in map_a if w in map_b]
        only_a = [(w, p) for w, p in map_a.items() if w not in map_b]
        only_b = [(w, p) for w, p in map_b.items() if w not in map_a]
        matched.sort(key=lambda r: (len(r[0]), r[0]))
        only_a.sort(key=lambda r: (len(r[0]), r[0]))
        only_b.sort(key=lambda r: (len(r[0]), r[0]))
        return {"a": name_a, "b": name_b, "matched": matched,
                "only_a": only_a, "only_b": only_b,
                # 某端完全没有线号（未接插头/插头未录入）：另一端的线可以
                # 物理上继续走到该开放端；两端都有线号时，单端线号不算穿过。
                "a_open": not map_a, "b_open": not map_b,
                "total": self._cable_total_length(bundle)}

    def _branch_parents(self, cache):
        key = ("branch_parents",)
        if key not in cache:
            cache[key] = {w["wire_designation"]: w["branch_parent"]
                          for page in self.db.list_pages() for w in page.get("wires") or []
                          if w.get("wire_designation") and w.get("branch_parent")}
        return cache[key]

    def _wire_length(self, des, complete=False, bundles=None, _cache=None):
        """线号长度 = 该线号连通路径上的各段长度之和（与高亮同一口径）。

        只计算归属该线号的路径，每段按实际占用比例累加；未填长度的段跳过。
        complete=True 时，只要路径上有段没填长度就返回 None（导出用“待补”）。
        bundles：指定电缆集合（跨图纸统计长度时逐张图纸传入）。
        """
        cache = {} if _cache is None else _cache
        parents = self._branch_parents(cache)
        bundles = self.canvas.bundles if bundles is None else bundles
        root = self._wire_lineage(des, parents)[-1]
        routes, _, _ = self._family_routes(root, bundles, cache)
        path = routes.get(des, {})
        by_uid = {str(b.get("uid") or ""): b for b in bundles
                  if isinstance(b, dict)}
        total = None
        for uid, idxs in path.items():
            cb = by_uid.get(uid)
            if cb is None:
                continue
            segs = _HarnessCanvas.bundle_segments(cb)
            for si, portion in idxs.items():
                if portion <= 1e-8 or not (0 <= si < len(segs)):
                    continue
                v = segs[si][2]
                if v is None:
                    if complete:
                        return None
                    continue
                total = (total or 0.0) + float(v) * min(1.0, portion)
        return total

    @staticmethod
    def _cable_total_length(bundle):
        """线束总长 = 各段长度之和（按界面实际分段取值，段数天然对齐）。

        24：改用 `bundle_segments()` 的真实分段值，不再直接累加 seg_lengths。
        拼接 / 重分段后 seg_lengths 可能残留旧尾部值，整表累加会把已不存在的段
        重复计入（长度虚高）；任一当前段没填长度 → 返回 None（待补）。
        """
        vals = [seg[2] for seg in _HarnessCanvas.bundle_segments(bundle)]
        if not vals:
            return None
        total = 0.0
        for v in vals:
            if v is None:
                return None
            total += float(v)
        return total

    def _plug_model(self, part_id, connector_id):
        """插头型号（导出清单用，非卡片标题）；找不到返回「—」。"""
        try:
            part, dev = self.db.get_part_context(part_id)
        except Exception:
            part, dev = None, None
        if not part or not dev:
            return "—"
        for conn in dev.get("connectors") or []:
            if conn.get("id") != connector_id:
                continue
            model = str(conn.get("model_wire") or "").strip()
            if not model:
                raw = str(conn.get("model") or "").strip()
                if raw and not raw.startswith(i18n.tr("插头")):
                    model = raw
            if not model:
                model = str(dev.get("part_number") or "").strip()
            if model.isdigit():
                model = ""
            return model or plug_display_name(conn.get("model"),
                                              conn.get("plug_no")) or "—"
        return "—"

    def _plug_seq(self, part_id, connector_id):
        """插头序号（导出清单用）：与卡片标题同一口径 plug_no / 1 基序号。"""
        try:
            _part, dev = self.db.get_part_context(part_id)
        except Exception:
            dev = None
        if not dev:
            return "—"
        conns = dev.get("connectors") or []
        for conn in conns:
            if conn.get("id") == connector_id:
                return _plug_seq(conn, conns) or "—"
        return "—"

    def _plug_place(self, part_id, connector_id):
        """插头所在元件 / 柜体名称（便于核对）。"""
        try:
            part, dev = self.db.get_part_context(part_id)
        except Exception:
            return "—"
        if not part:
            return "—"
        name = part.get("name") or (dev or {}).get("name") or ""
        if part.get("kind") == "cabinet" and part.get("link_cabinet_id"):
            cab = self.db.get_cabinet(part["link_cabinet_id"])
            if cab:
                name = cab.get("name") or name
        return str(name or "—")

    def _anchor_plug_title(self, anchor):
        """锚定的插头标题（与左侧树同口径，不带 23 的型号括号）。"""
        if not isinstance(anchor, dict) or not anchor:
            return ""
        pid, cid = anchor.get("part_id"), anchor.get("connector_id")
        if pid is None or cid is None:
            return ""
        try:
            part, dev = self.db.get_part_context(pid)
        except Exception:
            return ""
        if not part or not dev:
            return ""
        part_name = part.get("name") or dev.get("name") or ""
        if part.get("kind") == "cabinet" and part.get("link_cabinet_id"):
            cab = self.db.get_cabinet(part["link_cabinet_id"])
            if cab:
                part_name = cab.get("name") or part_name
        for conn in dev.get("connectors") or []:
            if conn.get("id") == cid:
                return _connector_title_text(part_name, conn,
                                             dev.get("connectors"))
        return ""

    def _plug_title(self, part_id, connector_id):
        """元件-插头序号（按 part_id/connector_id 取，与锚点标题同一口径）。"""
        return self._anchor_plug_title({"part_id": part_id,
                                        "connector_id": connector_id})

    def harness_list_data(self):
        """按原理图线号聚合导出的线束清单。"""

        # 6/23：线束清单以线号为单位聚合（一根线号可能连接很多插头）
        # 33：与右侧列表同一入束口径（见 _wire_rows），单端残留的线不导出。
        groups = {}
        for bundle in self.canvas.bundles:
            info = self._cable_match(bundle)
            # 33：与右侧列表同一入束口径：两端都有该线号才算穿过；
            # 另一端完全没有线号（开放端）时，单端线号也属于这条电缆。
            raw_wires = [w for w, _pa, _pb in info["matched"]]
            if info.get("b_open"):
                raw_wires += [w for w, _pa in info["only_a"]]
            if info.get("a_open"):
                raw_wires += [w for w, _pb in info["only_b"]]
            wires = sorted(set(raw_wires), key=lambda x: (len(x), x))
            if not wires:
                continue
            plug_names = []
            for key in ("anchor_start", "anchor_end"):
                name = self._anchor_plug_title(bundle.get(key))
                if name and name not in plug_names:
                    plug_names.append(name)
            # 用户规则：清单颜色列只取原理图标注颜色（实物色），
            # 不再用画布线色兜底（画布线色只存在于线束画布上）。
            for des in wires:
                g = groups.setdefault(des, {
                    "plugs": [], "colors": [], "length": 0.0, "ok": True})
                for name in plug_names:
                    if name not in g["plugs"]:
                        g["plugs"].append(name)
        # 24：长度与右侧线号列表同一口径（该线号连通路径上各段之和），
        # 不再把“只是接在含该线号插头上”的别的线分支累加进来。
        # 插头列按原理图线号归属填写。
        pages = self.db.list_pages()
        prefixes = {w["wire_designation"]: w["annot_prefix"] for page in pages
                    for w in (page.get("wires") or [])
                    if isinstance(w, dict) and w.get("wire_designation") and w.get("annot_prefix")}
        net_plugs = {}
        net_colors = {}
        try:
            for des, net in self._collect_wire_networks(pages).items():
                names = []
                for pid, cid, _pin in net.get("endpoints") or []:
                    name = self._plug_title(pid, cid)
                    if name and name not in names:
                        names.append(name)
                net_plugs[des] = names
                # 26：线束清单颜色同样取原理图线标里设定的颜色名
                cnames = [c for c in (net.get("color_names") or []) if c]
                if cnames:
                    net_colors[des] = cnames[0]
        except Exception:
            net_plugs, net_colors = {}, {}
        cache = {}
        parents = self._branch_parents(cache)
        parent_names = set(parents.values())
        junctions = self._owned_wire_junctions(set(groups), self.canvas.bundles, cache)
        for des, g in groups.items():
            total = self._wire_length(des, complete=True, _cache=cache)
            g["ok"] = total is not None
            g["length"] = total or 0.0
            if net_plugs.get(des):
                g["plugs"] = list(net_plugs[des])
            if net_colors.get(des):
                g["colors"] = [net_colors[des]]
        cable_rows = []
        def wire_order(name):
            lineage = self._wire_lineage(name, parents)
            root = lineage[-1]
            return (natural_text_key(prefixes.get(root) or self._wire_prefix(root)),
                    tuple(natural_text_key(n) for n in reversed(lineage)),
                    natural_text_key(name))

        for des in sorted(groups, key=wire_order):
            g = groups[des]
            cval = g["colors"][0] if g["colors"] else ""
            # 用户规则：原样写原理图标注颜色（“白色”就是“白色”），
            # 无标注留空；不做画图颜色回落、也不改写标注写法。
            cname = str(cval).strip()
            widths = sorted(self._annot_widths.get(des, ()))
            cable_rows.append({
                "no": len(cable_rows) + 1,
                "wires": des,
                "width": widths[0] if len(widths) == 1 else ", ".join(f"{w:g}" for w in widths),
                "plugs": "/".join(g["plugs"]) if g["plugs"] else "—",
                "color": cname,
                "length": (f"{g['length']:.1f}" if g["ok"]
                           else i18n.tr("待补")),
                "branch": len(junctions.get(des, ())) if des in parent_names else None,
            })
        return {"cables": cable_rows}

    def _harness_connection_rows(self, drawing):
        keys = dict.fromkeys((card.part_id, card.connector_id) for card in self._cards)
        for part_id, connector_id in keys:
            info = self._connector_info(part_id, connector_id, include_image=False)
            if info is None:
                continue
            title, _, rows = info
            for pin, name, width, color, _, _ in rows:
                if name != "—":
                    try:
                        diameter = float(width)
                    except (ValueError, TypeError):
                        diameter = None if width == "—" else width
                    yield [drawing, title, pin, name, diameter, color if color != "—" else ""]

    def export_harness_list_to(self, path, *, progress=None):
        """导出线束清单。"""
        rows = self.harness_list_data()["cables"]
        entry = self._active_harness() or {}
        connections = list(self._harness_connection_rows(entry.get("name") or entry.get("title") or ""))
        if progress:
            progress.stage(45, "正在写入线束清单与插头接线表…")
            return progress.write(lambda: self._write_harness_tables(path, rows, connections))
        return self._write_harness_tables(path, rows, connections)

    @staticmethod
    def _write_harness_tables(path, rows, connections):
        cable_head, values = harness_list_cells(rows)
        try:
            from openpyxl import Workbook
        except ImportError:      # pragma: no cover - 环境缺库时退回 CSV
            import csv
            with open(str(path).replace(".xlsx", ".csv"), "w",
                      encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(cable_head)
                w.writerows(values)
            with open(str(path).replace(".xlsx", "_插头接线表.csv"), "w",
                      encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["线束图纸", "插头", "引脚号", "线号", "线径(mm²)", "颜色"])
                w.writerows(connections)
            return len(rows)
        wb = Workbook()
        write_harness_list_sheet(wb.active, rows)
        write_harness_connection_sheet(wb.create_sheet(), connections)
        wb.save(str(path))
        return len(rows)

    def export_project_harnesses(self, pdf_path, *, on_page=None, connection_rows=None):
        """Export all saved harness drawings and return their individual wire rows."""
        rows = []
        pages_collected = 0

        def collect(entry):
            nonlocal pages_collected
            name = str(entry.get("name") or entry.get("title") or "")
            rows.extend(dict(row, drawing=name) for row in self.harness_list_data()["cables"])
            if connection_rows is not None:
                connection_rows.extend(self._harness_connection_rows(name))
            pages_collected += 1
            if on_page is not None:
                on_page(pages_collected, len(ids))

        ids = [entry["id"] for entry in self._doc["harnesses"]]
        pages = self._export_pdf_to(str(pdf_path), ids, on_page=collect)
        return pages, rows

    def _project_name(self):
        """当前工程名（数据库文件名去扩展名），用于所有导出文件默认名。"""
        return project_name(self.db)

    def _export_harness_list(self):
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("导出线束清单"),
            f"{self._project_name()}_线束清单.xlsx",
            i18n.tr("Excel 工作簿 (*.xlsx);;所有文件 (*.*)"))
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            check_export_target(path)
            with ExportProgress(self, "导出线束清单") as progress:
                progress.stage(10, "正在统计线束…")
                count = self.export_harness_list_to(path, progress=progress)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出线束清单"), export_error_message(exc, path))
            return
        self.statusBar().showMessage(i18n.trf(
            "已导出线束清单（{n} 个线号）：{p}", n=count, p=path), 6000)

    # ---------- 线号列表 ----------
    def _collect_wire_networks(self, pages=None):
        """按线号聚合连通网络（并线 / 分支 / 跨接块 / 多张图纸均归为同一线束）。

        19：按「实际电气连通网络」汇总；同一网络里没标线号的导线，其端点、
        颜色、线径也归入该网络已标出的线号（不再只统计单段标号导线）。

        返回 {线号: {"endpoints": [(part_id, connector_id, pin), ...],
                     "colors": [hex...], "color_names": [颜色名...],
                     "widths": [...], "segments": n}}
        """
        out = {}
        for comp in self._schematic_net_components(pages):
            for des in comp["designations"]:
                net = out.setdefault(des, {"endpoints": [], "colors": [],
                                           "color_names": [], "widths": [],
                                           "line_colors": [], "line_color_names": [],
                                           "segments": 0})
                net["segments"] += len(comp["wires"])
                for ep in comp["endpoints"]:
                    if ep not in net["endpoints"]:
                        net["endpoints"].append(ep)
                for hexv in comp["colors"]:
                    if hexv not in net["colors"]:
                        net["colors"].append(hexv)
                for cname in comp.get("color_names") or []:
                    if cname and cname not in net["color_names"]:
                        net["color_names"].append(cname)
                for lh in comp.get("line_colors") or []:
                    if lh and lh not in net["line_colors"]:
                        net["line_colors"].append(lh)
                for lc in comp.get("line_color_names") or []:
                    if lc and lc not in net["line_color_names"]:
                        net["line_color_names"].append(lc)
                net["widths"].extend(comp["widths"])
        return out

    def _wire_network_endpoints(self):
        """线号 → 端点列表（供断言/清单使用，按线号聚合而非按单段导线）。"""
        return {des: list(net["endpoints"])
                for des, net in self._collect_wire_networks().items()}

    def _wire_prefix(self, name):
        """3：线号前缀 = 去掉数字/序号部分（W1/W2/W3 → W）。"""
        base = re.sub(r"\d.*$", "", str(name or "")).strip()
        return base or str(name or "—").strip() or "—"

    def _wire_text_color(self, hexv):
        """右侧线列表的文字色 = 该线在原理图里的标注颜色（线束实物色）。

        入参是 `annot_color` 解析出的 hex；没有标注时传空串 → 用主题前景色。
        深色主题下只提高亮度、浅色主题下只降低亮度，不改色相：
        保证白线/黄线等浅色在深色底上、白线在浅色底上都能看清。
        """
        c = QColor(str(hexv or "").strip())
        if not c.isValid():
            return QColor(theme.palette(theme.current())["fg"])
        h, s, lum, a = c.getHslF()
        h = max(h, 0.0)
        if theme.is_dark(theme.current()):
            if s >= 0.45 and (h <= 0.025 or h >= 0.975):
                return QColor(theme.status_red())
            lum = max(lum, 0.62)          # 深色底：太暗的线色提亮
        else:
            lum = min(lum, 0.42)          # 浅色底：太白/太亮的线色压暗
        return QColor.fromHslF(h, s, lum, a)

    def _wire_rows(self):
        """右侧线列表：只列线束图里真实存在（已绘制且真正入束）的线。

        33：不再把电缆上持久化的 `wires` 字段直接当结果——该字段包含
        `only_a/only_b`（只接在一端插头、实际走别的电缆的线），是幻影线号
        （用户没画却出现 W1）的根因。这里对每条电缆重新做两端匹配：
        两端都有该线号才算穿过；只有当另一端完全没有线号（开放端）时，
        单端线号才继续属于这条电缆。长度仍按高亮路径口径逐张图纸计算。
        连接点按直接子线在图纸上的实际接入位置计数。
        """
        rows = []
        per = {}
        cache = {}
        parents = self._branch_parents(cache)
        parent_names = set(parents.values())
        junctions_by_parent = {}
        entries = self._doc.get("harnesses") or []
        for entry in entries:
            hid = str(entry.get("id") or "")
            if hid == str(self._active_id or ""):
                bundles = [b for b in self.canvas.bundles if isinstance(b, dict)]
            else:
                bundles = [b for b in (entry.get("bundles") or [])
                           if isinstance(b, dict)]
            drawing_names = set()
            for b in bundles:
                info = self._cable_match(b, cache)
                # 真正穿过这条电缆的线：两端都有该线号。
                # 另一端完全没有线号（开放端）时，单端线号也属于这条电缆；
                # 两端都有线号但该线号只在一端 → 它走的是别的电缆（幻影来源）。
                wires = [w for w, _pa, _pb in info["matched"]]
                if info.get("b_open"):
                    wires += [w for w, _pa in info["only_a"]]
                if info.get("a_open"):
                    wires += [w for w, _pb in info["only_b"]]
                wires = list(dict.fromkeys(wires))
                if not wires:
                    continue
                drawing_names.update(wires)
                for w in wires:
                    d = per.get(w)
                    if d is None:
                        d = per[w] = {
                            "length": 0.0, "has_len": False,
                            "drawing": hid,
                            "drawing_name": str(entry.get("name") or ""),
                            "bundles": 0,
                        }
                    d["bundles"] += 1
            for parent, junctions in self._owned_wire_junctions(drawing_names, bundles, cache).items():
                junctions_by_parent.setdefault(parent, set()).update(
                    (hid, point) for point in junctions)
            # 33：长度仍按“高亮路径”口径（与画布同一份结果），逐张图纸计算，
            # 这样跨图纸查看时长度不随当前打开的是哪张而变化。
            if any(any(b.get("seg_lengths") or ()) for b in bundles):
                for w in drawing_names:
                    val = self._wire_length(w, bundles=bundles, _cache=cache)
                    if val:
                        per[w]["length"] += float(val)
                        per[w]["has_len"] = True
        for w in sorted(per):
            d = per[w]
            # 用户规则：列表的颜色名/文字色 = 原理图标注颜色（线束实物色），
            # 只认 annot_color；没有标注写 x，绝不回落到顶部画图颜色。
            annot = (getattr(self, "_annot_colors", {}) or {}).get(w) or {}
            color = str(annot.get("name") or "")
            hexv = str(annot.get("hex") or "") if color else ""
            length = d["length"] if d["has_len"] else 0.0
            len_short = _fmt_len_short(length) if length else "x"
            forks = len(junctions_by_parent.get(w, ()))
            width_values = self._annot_widths.get(w, ())
            width = ", ".join(f"{value:g}" for value in sorted(width_values))
            width_text = f"{width} mm²" if width else "—"
            root_name = w
            seen = {w}
            while root_name in parents and parents[root_name] not in seen:
                root_name = parents[root_name]
                seen.add(root_name)
            parent = parents.get(w) if root_name not in parents else None
            seen_p = {w}
            while parent and parent not in per and parent not in seen_p:
                seen_p.add(parent)
                parent = parents.get(parent)
            if parent not in per:
                parent = None
            line_text = f"{w} | {width_text} | {color or 'x'} | {len_short}"
            if w in parent_names or forks > 0:
                line_text += " | " + i18n.trf("连接点{n}", n=forks)
            tip = i18n.trf(
                "{name}\n图纸：{drawing}\n线径：{width}\n实物颜色（原理图标注）：{color}\n长度：{length}",
                name=w, drawing=d["drawing_name"] or "—", width=width_text,
                color=color or "x", length=len_short)
            if w in parent_names or forks > 0:
                tip += "\n" + i18n.trf("连接点：{n}", n=forks)
            rows.append({
                "name": w,
                "group": self._wire_prefix(root_name),
                "parent": parent,
                # 标注色 hex：列表文字色用它按主题调亮度；空 = 未标注
                "color_hex": hexv,
                "length": length,
                "length_text": (f"{length:.0f} mm" if length else "—"),
                "text": f"{w}   {len_short}",
                "list_text": f"{w}   {len_short}",
                "line_text": line_text,
                "drawing": d["drawing"],
                "drawing_name": d["drawing_name"],
                "tip": tip,
            })
        rows.sort(key=lambda r: (natural_text_key(r["group"]),
                                 natural_text_key(r["name"])))
        return rows

    def _populate_wire_list(self):
        self.lst_wires.blockSignals(True)
        self.lst_wires.clear()
        rows = self._wire_rows()
        # 3：以前缀作为折叠节点（如 W1/W2/W3 → W）
        counts = {}
        for row in rows:
            counts[row["group"]] = counts.get(row["group"], 0) + 1
        groups = {}
        items = {row["name"]: QTreeWidgetItem([row["line_text"]]) for row in rows}
        for row in rows:
            root = groups.get(row["group"])
            if root is None:
                root = QTreeWidgetItem(self.lst_wires, [
                    f"{row['group']}（{counts.get(row['group'], 0)}）"])
                root.setData(0, int(Qt.ItemDataRole.UserRole) + 1, row["group"])
                root.setExpanded(row["group"] not in getattr(
                    self, "_wire_collapsed", set()))
                groups[row["group"]] = root
            item = items[row["name"]]
            items.get(row["parent"], root).addChild(item)
            item.setData(0, Qt.ItemDataRole.UserRole, row["name"])
            # 所在线束图纸 id：点击时跨图纸跳转
            item.setData(0, int(Qt.ItemDataRole.UserRole) + 2,
                         row.get("drawing") or "")
            # 31/39：文字本身用原理图标注颜色（线束实物色）按主题调亮度；
            # 顶部线束画图色只作用于画布，不再影响本列表。
            item.setForeground(0, QBrush(self._wire_text_color(row.get("color_hex"))))
            item.setToolTip(0, row["tip"])
        for item in items.values():
            if item.childCount():
                item.setExpanded(self._wire_tree_fold_key(item) not in self._wire_collapsed)
        self.lst_wires.blockSignals(False)
        empty_hint = i18n.tr(
            "还没有可用的线：请先在原理图里把两根导线连起来，"
            "再点右侧“刷新列表”；选中线号即可在线束图里高亮对应电缆。")
        if not rows:
            ph = QTreeWidgetItem(self.lst_wires, [i18n.tr("（原理图中暂无已连接的线）")])
            ph.setFlags(Qt.ItemFlag.NoItemFlags)
            self.lbl_wire_info.setText(empty_hint)
            self.lbl_wire_info.setStyleSheet(f"color:{theme.status_red()};")
        else:
            self.lbl_wire_info.setStyleSheet("")
            # 有数据后撤掉首帧留下的空列表提示，避免“有 W1 却提示没有线”
            if self.lbl_wire_info.text() == empty_hint:
                self.lbl_wire_info.setText("")
        self._filter_wire_tree(self.ed_wire_filter.text())
        self._refresh_wire_selection()

    def _on_wire_group_collapsed(self, item):
        key = self._wire_tree_fold_key(item)
        if key:
            self._wire_collapsed.add(key)

    def _on_wire_group_expanded(self, item):
        key = self._wire_tree_fold_key(item)
        if key:
            self._wire_collapsed.discard(key)

    @staticmethod
    def _wire_tree_fold_key(item):
        if item is None:
            return None
        name = item.data(0, Qt.ItemDataRole.UserRole)
        return ("wire", name) if name else item.data(0, int(Qt.ItemDataRole.UserRole) + 1)

    def _on_wire_refresh(self):
        """重新读取原理图连线与中断点，并刷新右侧列表 / 电缆分段。"""
        self.refresh()
        self.statusBar().showMessage(i18n.tr("已刷新原理图连线与电缆分段"), 4000)

    def _filter_wire_tree(self, text):
        text = str(text or "").strip().lower()

        def filter_item(item, ancestor_hit=False):
            hit = ancestor_hit or not text or text in item.text(0).lower()
            child_hits = [filter_item(item.child(j), hit) for j in range(item.childCount())]
            visible = hit or any(child_hits)
            item.setHidden(not visible)
            if child_hits:
                if text and any(child_hits):
                    item.setExpanded(True)
                elif not text:
                    item.setExpanded(self._wire_tree_fold_key(item) not in self._wire_collapsed)
            return visible

        blocked = self.lst_wires.blockSignals(True)
        try:
            for i in range(self.lst_wires.topLevelItemCount()):
                filter_item(self.lst_wires.topLevelItem(i))
        finally:
            self.lst_wires.blockSignals(blocked)

    def _wire_items(self):
        def descendants(item):
            for j in range(item.childCount()):
                child = item.child(j)
                yield child
                yield from descendants(child)

        for i in range(self.lst_wires.topLevelItemCount()):
            yield from descendants(self.lst_wires.topLevelItem(i))

    def _on_canvas_selection_changed(self):
        """2：画布内清除线号选择（空白点击 / Esc）→ 列表同步取消选中。"""
        self._refresh_drawing_color_button()
        count = len(self.canvas._selected_cards)
        for kind, button in self._table_arrange_buttons.items():
            button.setEnabled(count >= (3 if kind.endswith("dist") else 2))
        self._compute_wire_path()
        self._refresh_wire_selection()
        if not self.canvas.selected_wires:
            self.lbl_wire_info.setText("")

    def _refresh_wire_selection(self):
        self.lst_wires.blockSignals(True)
        selected = self.canvas.selected_wires
        for item in self._wire_items():
            name = item.data(0, Qt.ItemDataRole.UserRole)
            item.setSelected(bool(name) and name in selected)
        self.lst_wires.blockSignals(False)
        self._selected_wire = self.canvas.selected_wire

    def _on_wire_selection(self):
        names = []
        items = list(self.lst_wires.selectedItems())
        for item in items:
            name = item.data(0, Qt.ItemDataRole.UserRole)
            if name:
                names.append(str(name))
        # 33：点击列表里的线 → 切到该线实际所在的线束图纸（与当前打开哪张无关），
        # 再在目标图纸里选中它；线的高亮状态只属于目标图纸。
        target = ""
        for item in items:
            hid = str(item.data(0, int(Qt.ItemDataRole.UserRole) + 2) or "")
            if hid and hid != str(self._active_id or ""):
                target = hid
                break
        if not target:
            self._apply_wire_selection(names)
            return
        # 33：跨图纸跳转会重建左侧列表。必须等本次选中信号处理完再重建，
        # 否则在 Qt 的选中模型回调里清空条目会用到已删除的 item（卡死/崩溃）。
        self._pending_wire_jump = (target, names)
        QTimer.singleShot(0, self, self._apply_pending_wire_jump)

    def _apply_pending_wire_jump(self):
        target, names = getattr(self, "_pending_wire_jump", ("", []))
        self._pending_wire_jump = ("", [])
        if target:
            self._activate_harness(target)
            self._populate_wire_list()
        self._apply_wire_selection(names)

    def _apply_wire_selection(self, names):
        """按线号选中画布上的线，并在列表/视图中同步定位。"""
        # 1/8：先按当前网络重算每条电缆的线号归属，保证并线/分支全部命中
        self._sync_auto_wires()
        self.canvas.set_selected_wires(names)
        self._compute_wire_path()
        self._selected_wire = self.canvas.selected_wire
        # 跨图纸跳转后列表已重建：按画布选中态恢复列表高亮
        self._refresh_wire_selection()
        self._save_state()
        if not names:
            self.lbl_wire_info.setText("")
            return
        mid = self._wire_focus_point(names)
        if mid is None:
            mid = self.canvas.first_bundle_with_wires(names)
        if mid is not None:
            highlighted = set(self.canvas.wire_path_segments)
            highlighted.update(uid for uid, _ in self.canvas.wire_path_branch_edges)
            cables = len(highlighted)
            self.lbl_wire_info.setText(
                i18n.trf("已定位 {n} 根线，命中 {c} 条电缆", n=len(names), c=cables))
            self.view.centerOn(mid)
        else:
            self.lbl_wire_info.clear()

    def _wire_focus_point(self, names):
        """返回选中线号自身高亮路径的中心点（优先命中子线自身所在段，避免误跳到整条主干或无关电缆）。"""
        names = [str(n).strip() for n in (names or ()) if str(n or "").strip()]
        if not names:
            return None
        cache = {}
        parents = self._branch_parents(cache)
        by_uid = {str(b.get("uid") or ""): b for b in self.canvas.bundles if isinstance(b, dict)}
        pts = []
        for name in names:
            root = self._wire_lineage(name, parents)[-1]
            routes, edges, _ = self._family_routes(root, self.canvas.bundles, cache)
            # 优先取该线号自己的路径段；若主线无独立段则退到其子孙路径
            target_names = [name] if routes.get(name) else [
                m for m in routes if name in self._wire_lineage(m, parents)
            ]
            for m in target_names:
                for uid, seg_map in (routes.get(m) or {}).items():
                    cb = by_uid.get(uid)
                    if cb is None:
                        continue
                    bsegs = self.canvas.bundle_segments(cb)
                    for si, portion in seg_map.items():
                        if portion >= 1 - 1e-8 and 0 <= si < len(bsegs):
                            sub, seg_mid, _ = bsegs[si]
                            if seg_mid is not None:
                                pts.append(seg_mid)
                            elif sub:
                                pts.append(QPointF(sub[0][0], sub[0][1]))
                        else:
                            for p1, p2 in edges.get((m, uid, si), ()):
                                pts.append(QPointF((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5))
            if pts:
                break
        if not pts:
            return None
        xs = [p.x() for p in pts]
        ys = [p.y() for p in pts]
        return QPointF((min(xs) + max(xs)) * 0.5, (min(ys) + max(ys)) * 0.5)

    # ---------- 插头定位 ----------
    def _on_tree_item_double_clicked(self, item, _column=0):
        """双击左侧插头 → 定位到它所在的线束图纸并选中高亮。

        与点线跳转同一套逻辑：先按插头 id 找图纸，再切图、选中卡片、居中。
        当前图纸没有该插头时给出可读提示，不静默无反应。
        """
        data = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(data, dict) or data.get("type") != "connector":
            return
        part_id = data.get("part_id")
        connector_id = data.get("connector_id")
        label = str(data.get("label") or "").strip() or i18n.tr("该插头")
        target = self._drawing_with_connector(part_id, connector_id)
        if not target:
            self._notify_connector_missing(label)
            return
        if str(target) == str(self._active_id or ""):
            self._select_connector_card(part_id, connector_id, label)
            return
        # 跨图纸切图会重建左侧插头树，必须等本次双击信号处理完再重建，
        # 否则会在 Qt 的信号回调里访问已被清空的 item（与点线跳转同一问题）。
        self._pending_connector_jump = (target, part_id, connector_id, label)
        QTimer.singleShot(0, self, self._apply_pending_connector_jump)

    def _connector_missing_text(self, label):
        """插头未落图时的提示文案（单独成方法，便于测试与统一措辞）。"""
        return i18n.trf(
            "插头“{name}”还没有放入任何线束图纸。\n"
            "请先把它拖到右侧图纸中，再双击定位。", name=label)

    def _notify_connector_missing(self, label):
        """插头不在任何线束图纸时的可读提示。"""
        QMessageBox.information(self, i18n.tr("定位插头"),
                                self._connector_missing_text(label))

    def _drawing_with_connector(self, part_id, connector_id):
        """按插头 id 查它所在的线束图纸 id；不在任何图纸上返回空串。

        活动图纸读运行时卡片（最新状态），其它图纸读 harness_state 里保存的
        cards 列表；这样切换图纸后也能按同一口径定位。
        """
        def _same(a, b):
            return str(a) == str(b)

        active = str(self._active_id or "")
        for card in self._cards:
            if _same(card.part_id, part_id) and _same(card.connector_id, connector_id):
                return active
        for entry in self._doc.get("harnesses") or []:
            hid = str(entry.get("id") or "")
            if hid == active:
                continue
            for card in entry.get("cards") or []:
                if not isinstance(card, dict):
                    continue
                if _same(card.get("part_id"), part_id) \
                        and _same(card.get("connector_id"), connector_id):
                    return hid
        return ""

    def _apply_pending_connector_jump(self):
        target, part_id, connector_id, label = getattr(
            self, "_pending_connector_jump", ("", None, None, ""))
        self._pending_connector_jump = ("", None, None, "")
        if not target:
            return
        if str(target) != str(self._active_id or ""):
            self._activate_harness(target)
        self._select_connector_card(part_id, connector_id, label)

    def _select_connector_card(self, part_id, connector_id, label=""):
        """在已激活的图纸里选中插头卡片并把视图居中到它。"""
        card = self.canvas.card_for(part_id, connector_id)
        if card is None:
            self._notify_connector_missing(label or i18n.tr("该插头"))
            return
        self.canvas.select_card(card)
        try:
            center = card.image.geometry().center()
            self.view.centerOn(self.view.proxy.mapToScene(center))
        except (AttributeError, RuntimeError):
            pass
        # 用状态栏给结果反馈：不占用右侧线号提示（那条会被列表刷新覆盖）
        self.statusBar().showMessage(
            i18n.trf("已定位插头“{name}”", name=label or i18n.tr("该插头")), 4000)
        self._save_state()

    # ---------- 卡片 ----------
    def _make_card(self, part_id, connector_id, info, image_pos, table_pos,
                   spec=None):
        spec = spec or {}
        # 新拖入的卡片默认沿用上次缩放比例；恢复已有卡片时读自身 scale
        scale = spec.get("scale") if spec else harness_config.last_card_scale()
        try:
            scale = max(SCALE_MIN, min(SCALE_MAX, float(scale or 1.0)))
        except (TypeError, ValueError):
            scale = 1.0
        iw = spec.get("image_w") or int(round(harness_config.num("image_w") * scale))
        ih = spec.get("image_h") or int(round(harness_config.num("image_h") * scale))
        tw = spec.get("table_w") or int(round(harness_config.num("table_w") * scale))
        if "table_h" in spec:
            th = spec["table_h"]
        else:
            base_th = harness_config.num("table_h")
            th = int(round(base_th * scale)) if base_th > 0 else 0
        # 新卡片始终单组。旧工程仍按卡片保存的列组数恢复。
        cols = spec.get("table_cols") or 1
        try:
            cols = max(1, int(cols))
        except (TypeError, ValueError):
            cols = 1
        image = _CardImage(iw, ih, self.canvas)
        image.hide()
        table = _CardTable(tw, cols, th, self.canvas,
                           col_widths=spec.get("col_widths"),
                           row_h=spec.get("row_h"))
        card = _HarnessCard(part_id, connector_id, image, table, self.canvas, scale)
        # 恢复卡片时沿用保存的设计基准；旧数据没有基准字段则按当前尺寸反推
        try:
            if spec.get("image_base_w"):
                card.base_iw = max(1.0, float(spec["image_base_w"]))
            if spec.get("image_base_h"):
                card.base_ih = max(1.0, float(spec["image_base_h"]))
            if spec.get("table_base_w"):
                card.base_tw = max(1.0, float(spec["table_base_w"]))
            if spec.get("table_base_h"):
                card.base_th = max(1.0, float(spec["table_base_h"]))
        except (TypeError, ValueError):
            pass
        table.set_base_size(card.base_tw, card.base_th)
        table.on_layout_changed = lambda _t, c=card: self._on_table_layout_changed(c)
        image.on_moved = self._on_card_moved
        table.on_moved = self._on_card_moved
        image.on_resized = lambda _b, c=card: self._on_image_resized(c)
        table.on_resized = lambda _b, c=card: self._on_table_resized(c)
        image.move(image_pos)
        table.move(table_pos)
        card.apply_info(info, fit_image=not spec)
        image.apply_view(spec.get("image_zoom", 1.0), spec.get("image_pan", [0, 0]))
        image.pan.view_edited.connect(self._save_state)
        table.show()
        card.update_offsets()
        self.canvas.register_image_block(image)
        self.canvas.register_card(card)
        self._cards.append(card)
        return card

    def _on_image_resized(self, card):
        """拖动图片块角手柄 → 只改图片尺寸，表格尺寸保持独立。"""
        card.adopt_image_size()
        # 手柄改尺寸按“实际尺寸 / 设计基准”换算等效比例，与滚轮/右键共用同一份设置
        harness_config.set_last_card_scale(card.image_effective_scale())
        # 画布内最后一次调节的值成为新拖入卡片的默认值
        harness_config.set_num("image_w", card.image.width())
        harness_config.set_num("image_h", card.image.height())
        self._on_card_moved(card.image)

    def _on_table_resized(self, card):
        """拖动表格手柄 → 只改当前卡片（默认宽高仍以“表格样式…”为准）。"""
        card.table.adopt_size()
        # 用户拖过的尺寸成为该卡片的基准，后续滚轮缩放/重开对话框都以此为准
        scale = max(0.1, float(card.scale or 1.0))
        card.base_tw = max(1, int(round(card.table.width() / scale)))
        card.base_th = max(1, int(round(card.table.height() / scale)))
        harness_config.set_last_card_scale(card.table.effective_scale())
        card.update_offsets()
        self._on_card_moved(card.table)

    def _on_table_layout_changed(self, card):
        """列宽 / 行高拖动后立即写回卡片 spec（随卡片保存/还原）。"""
        if getattr(self, "_loading", False):
            return
        self._save_active_into_doc()
        self._save_state()

    # ---------- 导出 ----------
    def _build_harness_select_dialog(self, title, ok_text="导出"):
        """导出前的「选择图纸」对话框：默认全选，支持全选 / 全不选。"""
        from .selection import ExportCheckList

        entries = list(self._doc.get("harnesses") or [])
        dlg = QDialog(self)
        dlg.setWindowTitle(i18n.tr(title))
        dlg.resize(380, min(560, 170 + 30 * len(entries)))
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(i18n.tr("勾选要导出的线束图：")))
        row = QHBoxLayout()
        btn_all = QPushButton(i18n.tr("全选"), dlg)
        btn_none = QPushButton(i18n.tr("全不选"), dlg)
        row.addWidget(btn_all)
        row.addWidget(btn_none)
        row.addStretch(1)
        lay.addLayout(row)
        lst = ExportCheckList(dlg)
        for entry in entries:
            item = QListWidgetItem(str(entry.get("name") or entry.get("title") or "线束图"))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setData(Qt.ItemDataRole.UserRole, entry.get("id"))
            lst.addItem(item)
        lay.addWidget(lst, 1)

        btn_all.clicked.connect(lambda: lst.check_all(Qt.CheckState.Checked))
        btn_none.clicked.connect(lambda: lst.check_all(Qt.CheckState.Unchecked))
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                               | QDialogButtonBox.StandardButton.Cancel, dlg)
        box.button(QDialogButtonBox.StandardButton.Ok).setText(i18n.tr(ok_text))
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        lay.addWidget(box)
        return dlg, lst, btn_all, btn_none

    def _select_harnesses_dialog(self, title, ok_text="导出"):
        entries = list(self._doc.get("harnesses") or [])
        if not entries:
            QMessageBox.warning(self, i18n.tr(title), "当前工程没有线束图")
            return []
        dlg, lst, _a, _n = self._build_harness_select_dialog(title, ok_text)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return []
        ids = [lst.item(i).data(Qt.ItemDataRole.UserRole)
               for i in range(lst.count())
               if lst.item(i).checkState() == Qt.CheckState.Checked]
        if not ids:
            QMessageBox.information(self, i18n.tr(title), "没有勾选任何线束图")
        return ids

    def _export_pdf_to(self, path, harness_ids, *, on_page=None, report=None, run_bg=None):
        """把选中的线束图逐页写入同一个 PDF；返回页数（离屏测试直接调用）。"""
        entries = {h.get("id"): h for h in (self._doc.get("harnesses") or [])}
        ids = [hid for hid in (harness_ids or []) if hid in entries]
        if not ids:
            return 0
        check_export_target(path)
        prev_active = self._active_id
        writer = QPdfWriter(path)
        writer.setTitle(str(entries[ids[0]].get("name") or "线束图"))
        writer.setResolution(round(harness_config.PX_PER_MM * 25.4))
        pages = 0
        painter = None
        nav_pages = []
        nav_cards = []
        nav_wires = []
        nav_toc, nav_links, nav_boxes = [], [], {}
        wire_meta = {}
        try:
            for wr in (self._wire_rows() or ()):
                wname = str(wr.get("name") or "").strip()
                if wname:
                    wire_meta[wname] = {
                        "group": str(wr.get("group") or "").strip(),
                        "parent": str(wr.get("parent") or "").strip(),
                        "line_text": str(wr.get("line_text") or "").strip(),
                        "color_hex": str(wr.get("color_hex") or "").strip(),
                    }
        except Exception:
            wire_meta = {}
        try:
            self._activate_harness(ids[0])
            self.view.sync_canvas()
            # 文档元数据标题取当前图纸的标题条文字（与画面一致）
            title = str(getattr(self.canvas, "title_text", "") or "").strip()
            if title:
                writer.setTitle(title)
            def set_pdf_size():
                writer.setPageSize(QPageSize(
                    QSizeF(harness_config.px_to_mm(self.canvas.frame_w),
                           harness_config.px_to_mm(self.canvas.frame_h)),
                    QPageSize.Unit.Millimeter))

            set_pdf_size()
            writer.setPageMargins(QMarginsF(0, 0, 0, 0))
            painter = QPainter(writer)
            if not painter.isActive():
                check_export_target(path)
                raise OSError(f"无法写入 PDF：{path}")
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            for i, hid in enumerate(ids):
                if report is not None:
                    pct = 5 + int(50 * i / max(1, len(ids)))
                    report(pct, i18n.trf("正在渲染线束图（{index}/{total}）…", index=i + 1, total=len(ids)))
                self._activate_harness(hid)
                self.view.sync_canvas()
                rect = self.canvas.frame_rect().toAlignedRect()
                if rect.width() < 2 or rect.height() < 2:
                    continue
                if pages:
                    set_pdf_size()
                    writer.newPage()
                page_idx = pages
                pages += 1
                hname = str(entries[hid].get("name") or f"线束图{pages}")
                nav_pages.append((page_idx, hname))
                for card in self.canvas._cards:
                    g = card.table.geometry()
                    if not card.image.isHidden():
                        g = g.united(card.image.geometry())
                    ctitle = str(getattr(card.table, "_title", "") or "").strip() or i18n.tr("插头")
                    meta = self._harness_pdf_card_meta(card.part_id, card.connector_id, ctitle)
                    meta.update({
                        "page": page_idx,
                        "page_name": hname,
                        "title": ctitle,
                        "rect": (
                            max(0.0, (g.left() - rect.left()) / rect.width()),
                            max(0.0, (g.top() - rect.top()) / rect.height()),
                            min(1.0, (g.right() - rect.left()) / rect.width()),
                            min(1.0, (g.bottom() - rect.top()) / rect.height()),
                        ),
                        "dest": (
                            max(0.0, (g.left() - rect.left() - 30.0) / rect.width()),
                            max(0.0, (g.top() - rect.top() - 30.0) / rect.height()),
                        ),
                    })
                    nav_cards.append(meta)
                nav_wires.extend(self._collect_harness_pdf_wires(page_idx, rect, wire_meta))
                self._render_export_page(painter, writer)
                if on_page is not None:
                    on_page(entries[hid])
            if nav_pages:
                if report is not None:
                    report(58, i18n.tr("正在生成插头列表与线束导航页…"))
                nav_toc, nav_links, nav_boxes = self._build_harness_pdf_navigation(
                    painter, writer, nav_pages, nav_cards, pages, nav_wires=nav_wires)
        finally:
            if painter is not None:
                painter.end()
            if prev_active and prev_active in entries:
                self._activate_harness(prev_active)
        if nav_toc or nav_links or nav_boxes:
            from .drawing_export import add_pdf_navigation
            if run_bg is not None:
                def _post_process(emit):
                    add_pdf_navigation(
                        path, toc=nav_toc, links=nav_links, focus_boxes=nav_boxes,
                        on_progress=lambda frac, msg: emit(65 + int(35 * frac), i18n.tr(msg)),
                    )
                run_bg(_post_process, report=True)
            else:
                add_pdf_navigation(path, toc=nav_toc, links=nav_links, focus_boxes=nav_boxes)
        return pages

    def _harness_pdf_card_meta(self, part_id, connector_id, fallback_title):
        """从数据库读取线束卡片所属的柜子、柜内外、文件夹、零部件名与插头序号（与原理图同层级）。"""
        from .db import MOUNT_NAMES
        if not hasattr(self, "_pdf_cab_cache"):
            self._pdf_cab_cache = {c["id"]: c["name"] for c in self.db.list_cabinets()}
        if not hasattr(self, "_pdf_folder_cache"):
            frows = self.db.conn.execute(
                "SELECT id, name, parent_id FROM folders WHERE kind='part'"
            ).fetchall()
            self._pdf_folder_cache = {int(r["id"]): (str(r["name"] or "").strip(), r["parent_id"]) for r in frows}
        part = self.db.conn.execute(
            "SELECT id, name, kind, cabinet_id, mounting, part_folder_id FROM project_parts WHERE id=?",
            (part_id,),
        ).fetchone()
        conn = self.db.conn.execute(
            "SELECT plug_no FROM connectors WHERE id=?", (connector_id,)
        ).fetchone()
        part_name = str(part["name"] or "").strip() if part else fallback_title
        plug_no = str(conn["plug_no"] or "").strip() if conn else ""
        plug_lbl = plug_no or part_name
        if self.db.get_project_mode() == "none":
            cab, mount, mount_ord = "无柜子项目", "", 0
        else:
            cab = self._pdf_cab_cache.get(part["cabinet_id"], "") if part else ""
            cab = cab or "未分组"
            mkey = (part["mounting"] if part else None) or "cabinet"
            mount = MOUNT_NAMES.get(mkey, "")
            mount_ord = 0 if mkey == "cabinet" else 1
        folder = ""
        fid = part["part_folder_id"] if part else None
        if fid:
            segs, seen = [], set()
            cur = int(fid)
            while cur in self._pdf_folder_cache and cur not in seen:
                seen.add(cur)
                nm, parent_id = self._pdf_folder_cache[cur]
                if nm:
                    segs.append(nm)
                if not parent_id:
                    break
                cur = int(parent_id)
            folder = " / ".join(reversed(segs))
        group = f"{cab} · {mount}" if mount else cab
        return {
            "cab": cab, "mount": mount, "mount_ord": mount_ord,
            "folder": folder, "group": group, "part": part_name, "plug": plug_lbl,
        }

    def _collect_harness_pdf_wires(self, page_idx, rect, wire_meta):
        """提取当前线束页上每根线号对应的归一化折线段，按软件原本主线/子线颜色方案着高亮色。"""
        out = []
        bundles = [b for b in (getattr(self.canvas, "bundles", None) or ()) if isinstance(b, dict)]
        if not bundles or rect.width() < 2 or rect.height() < 2:
            return out
        cache = {}
        parents = self._branch_parents(cache)
        drawing_names = set()
        for b in bundles:
            info = self._cable_match(b, cache)
            wires = [w for w, _pa, _pb in info["matched"]]
            if info.get("b_open"):
                wires += [w for w, _pa in info["only_a"]]
            if info.get("a_open"):
                wires += [w for w, _pb in info["only_b"]]
            for w in list(wires):
                drawing_names.add(w)
        if not drawing_names:
            return out
        bundle_by_uid = {b.get("uid"): b for b in bundles if b.get("uid")}
        seg_cache = {uid: self.canvas.bundle_segments(b) for uid, b in bundle_by_uid.items()}

        def _norm(pt):
            if hasattr(pt, "x"):
                px, py = float(pt.x()), float(pt.y())
            else:
                px, py = float(pt[0]), float(pt[1])
            return ((px - rect.left()) / rect.width(), (py - rect.top()) / rect.height())

        # 提取每根线号自身归属的折线段（PDF 中选中哪根线就只高亮该线号自己的那一段，不带出其它家族成员）
        family_member_polys = {}
        roots = sorted({self._wire_lineage(n, parents)[-1] for n in drawing_names})
        for root in roots:
            try:
                routes, edges, _ = self._family_routes(root, bundles, cache)
            except Exception:
                continue
            mem_polys = {}
            for member, uid_map in routes.items():
                if not member:
                    continue
                for uid, seg_map in uid_map.items():
                    bsegs = seg_cache.get(uid) or ()
                    for si, portion in seg_map.items():
                        if portion >= 1 - 1e-8:
                            if 0 <= si < len(bsegs):
                                sub = bsegs[si][0]
                                if len(sub) >= 2:
                                    mem_polys.setdefault(member, []).append([_norm(p) for p in sub])
                        else:
                            for p1, p2 in edges.get((member, uid, si), ()):
                                mem_polys.setdefault(member, []).append([_norm(p1), _norm(p2)])
            if mem_polys:
                family_member_polys[root] = mem_polys

        for name in sorted(drawing_names):
            lineage = self._wire_lineage(name, parents)
            root = lineage[-1]
            depth = len(lineage) - 1
            mem_polys = family_member_polys.get(root) or {}
            own_polys = mem_polys.get(name) or []
            if not own_polys:
                continue
            qc = wire_find_color(depth, dark=False)
            rgb = (qc.redF(), qc.greenF(), qc.blueF())
            colored_segs = [(page_idx, poly, rgb, 0.85) for poly in own_polys]
            wm = wire_meta.get(name) or {}
            out.append({
                "des": name,
                "group": wm.get("group") or self._wire_prefix(root),
                "parent": wm.get("parent") or parents.get(name) or "",
                "depth": depth,
                "line_text": wm.get("line_text") or name,
                "color_hex": wm.get("color_hex") or "",
                "page": page_idx,
                "colored_segs": colored_segs,
                "anchor_poly": own_polys[0],
            })
        return out

    def _build_harness_pdf_navigation(self, painter, writer, nav_pages, nav_cards, first_list, nav_wires=None):
        """在线束图 PDF 末尾绘制按柜子/文件夹/插头分组的「插头列表」与「线束导航」页，建立左侧书签与双向高亮。"""
        import re

        for attr in ("_pdf_cab_cache", "_pdf_folder_cache"):
            if hasattr(self, attr):
                delattr(self, attr)
        toc = [(1, i18n.tr("线束图纸"), 0, None, None)]
        for page_idx, hname in nav_pages:
            toc.append((2, hname, page_idx, None, None))
        if not nav_cards and not nav_wires:
            return toc, [], {}

        def _nat(s):
            return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(s or ""))]

        links, focus_boxes = [], {}
        next_list_page = first_list

        if nav_cards:
            ordered = sorted(nav_cards, key=lambda c: (
                _nat(c["cab"]), c["mount_ord"],
                0 if c["folder"] else 1, _nat(c["folder"]),
                _nat(c["part"]), _nat(c["plug"]), c["page"], c["dest"][1], c["dest"][0],
            ))
            plug_list_start = next_list_page
            rows, plug_pages = self._draw_harness_plug_index(painter, writer, ordered, plug_list_start)
            next_list_page += plug_pages
            for idx, c in enumerate(ordered):
                dkey = f"d{idx}"
                focus_boxes[dkey] = (c["page"], c["rect"], "blue_box")
                row = rows.get(idx)
                if row is not None:
                    list_page, lrect = row
                    lkey = f"l{idx}"
                    focus_boxes[lkey] = (list_page, lrect, "purple_fill")
                    links.append((list_page, lrect, c["page"], c["dest"], dkey, 2.2))
                    links.append((
                        c["page"], c["rect"], list_page,
                        (max(0.0, lrect[0] - 0.02), max(0.0, lrect[1] - 0.04)), lkey, 1.6,
                    ))
                else:
                    links.append((c["page"], c["rect"], c["page"], c["dest"], dkey, 2.2))

            # 左侧书签与原理图完全一致：插头列表 → 柜子 → 柜内/柜外 → 文件夹（如有）→ 零部件 → 插头序号
            toc.append((1, i18n.tr("插头列表"), plug_list_start, None, None))
            last_cab = last_mount = last_folder = last_part = None
            for idx, c in enumerate(ordered):
                dkey = f"d{idx}"
                if c["cab"] != last_cab:
                    toc.append((2, c["cab"], c["page"], c["dest"], None))
                    last_cab = c["cab"]
                    last_mount = last_folder = last_part = None
                base_lvl = 2
                if c["mount"]:
                    base_lvl = 3
                    if c["mount"] != last_mount:
                        toc.append((3, c["mount"], c["page"], c["dest"], None))
                        last_mount = c["mount"]
                        last_folder = last_part = None
                if c["folder"]:
                    folder_lvl = base_lvl + 1
                    if c["folder"] != last_folder:
                        toc.append((folder_lvl, c["folder"], c["page"], c["dest"], None))
                        last_folder = c["folder"]
                        last_part = None
                    part_lvl = folder_lvl + 1
                else:
                    if last_folder is not None:
                        last_folder = None
                        last_part = None
                    part_lvl = base_lvl + 1
                if c["part"] != last_part:
                    toc.append((part_lvl, c["part"], c["page"], c["dest"], dkey))
                    last_part = c["part"]
                toc.append((part_lvl + 1, c["plug"], c["page"], c["dest"], dkey))

        # 线束导航：与右侧线列表完全一致——按名称前缀分组 → 主线 → 子线层级，并按主/子线原本配色高亮
        if nav_wires:
            by_des = {}
            for nw in nav_wires:
                des = nw["des"]
                g = by_des.setdefault(des, {
                    "des": des,
                    "group": nw.get("group") or self._wire_prefix(des),
                    "parent": nw.get("parent") or "",
                    "depth": int(nw.get("depth") or 0),
                    "line_text": nw.get("line_text") or des,
                    "color_hex": nw.get("color_hex") or "",
                    "segs": [],
                    "anchor": None,
                })
                if not g["parent"] and nw.get("parent"):
                    g["parent"] = nw["parent"]
                g["segs"].extend(nw.get("colored_segs") or ())
                if g["anchor"] is None and nw.get("anchor_poly"):
                    g["anchor"] = (nw["page"], nw["anchor_poly"])
            for des, g in by_des.items():
                if not g["parent"] and "/" in des:
                    cand = des.rsplit("/", 1)[0]
                    if cand in by_des and cand != des:
                        g["parent"] = cand
                elif g["parent"] not in by_des or g["parent"] == des:
                    g["parent"] = ""
                if g["anchor"] is not None:
                    first_pg, first_pts = g["anchor"]
                else:
                    first_pg, first_pts = g["segs"][0][0], g["segs"][0][1]
                xs = [p[0] for p in first_pts]
                ys = [p[1] for p in first_pts]
                g["page"] = first_pg
                g["dest"] = (max(0.0, min(xs) - 0.05), max(0.0, min(ys) - 0.05))

            # 计算准确树深度并按 名称前缀组 → 树前序（主线紧跟其子线）排序
            children_map = {}
            roots_in_group = {}
            for des, g in by_des.items():
                p = g["parent"]
                if p and p in by_des:
                    children_map.setdefault(p, []).append(des)
                else:
                    roots_in_group.setdefault(g["group"], []).append(des)
            wire_groups = []

            def _walk_wire(des, depth, grp):
                g = by_des[des]
                g["depth"] = depth
                g["group"] = grp
                wire_groups.append(g)
                for ch in sorted(children_map.get(des, ()), key=_nat):
                    _walk_wire(ch, depth + 1, grp)

            for grp in sorted(roots_in_group, key=_nat):
                for rdes in sorted(roots_in_group[grp], key=_nat):
                    _walk_wire(rdes, 0, grp)

            wire_list_start = next_list_page
            wrows, _wpages = self._draw_harness_wire_index(painter, writer, wire_groups, wire_list_start)
            toc.append((1, i18n.tr("线束导航"), wire_list_start, None, None))
            wcounts = {}
            for wg in wire_groups:
                wcounts[wg["group"]] = wcounts.get(wg["group"], 0) + 1
            last_wgroup = None
            for widx, wg in enumerate(wire_groups):
                wkey = f"w{widx}"
                focus_boxes[wkey] = ("wire_lines", wg["segs"])
                wrow = wrows.get(widx)
                if wrow is not None:
                    w_list_page, wlrect = wrow
                    links.append((w_list_page, wlrect, wg["page"], wg["dest"], wkey, 2.0))
                if wg["group"] != last_wgroup:
                    toc.append((2, f"{wg['group']}（{wcounts.get(wg['group'], 0)}）", wg["page"], wg["dest"], None))
                    last_wgroup = wg["group"]
                toc.append((3 + wg["depth"], wg.get("line_text") or wg["des"], wg["page"], wg["dest"], wkey))
        return toc, links, focus_boxes

    def _draw_harness_plug_index(self, painter, writer, cards, first_page):
        """按 柜子·柜内外 → 文件夹 → 零部件 → 插头序号 分栏绘制「插头列表」索引页。"""
        W, H = float(writer.width()), float(writer.height())
        margin = W * 0.03
        row_h = max(36.0, H / 56.0)
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(max(14, int(row_h * 0.56)))
        bold = QFont(font)
        bold.setBold(True)
        title_font = QFont(bold)
        title_font.setPixelSize(int(row_h * 0.92))
        ncols = 3 if W >= H else 2
        gap = margin * 0.6
        col_w = (W - 2 * margin - gap * (ncols - 1)) / ncols
        top = margin + row_h * 2.4
        rows_per_col = max(4, int((H - margin - top) // row_h))
        per_page = rows_per_col * ncols

        lines, last_group, last_folder, last_part = [], None, None, None
        for idx, c in enumerate(cards):
            if c["group"] != last_group:
                lines.append(("group", c["group"], None))
                last_group = c["group"]
                last_folder = last_part = None
            if c["folder"] != last_folder:
                if c["folder"]:
                    lines.append(("folder", f"[{c['folder']}]", None))
                last_folder = c["folder"]
                last_part = None
            if c["part"] != last_part:
                lines.append(("part", c["part"], None))
                last_part = c["part"]
            lines.append(("item", c["plug"], idx))

        rows = {}
        link_color = QColor("#1a56b8")
        painter.save()
        try:
            page_no = 0
            for start in range(0, len(lines), per_page):
                writer.newPage()
                painter.fillRect(QRectF(0, 0, W, H), QColor("#ffffff"))
                painter.setPen(QColor("#000000"))
                painter.setFont(title_font)
                painter.drawText(QRectF(margin, margin, W - 2 * margin, row_h * 1.4),
                                 int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                 i18n.tr("插头列表") + f"  ({page_no + 1})")
                painter.setFont(font)
                painter.setPen(QColor("#666666"))
                painter.drawText(QRectF(margin, margin + row_h * 1.3, W - 2 * margin, row_h),
                                 int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                 i18n.tr("点击插头定位到线束图（蓝框），点击图中插头可返回本列表（紫底高亮）"))
                for k, (kind, text, idx) in enumerate(lines[start:start + per_page]):
                    col, r = divmod(k, rows_per_col)
                    x = margin + col * (col_w + gap)
                    y = top + r * row_h
                    rect = QRectF(x, y, col_w, row_h)
                    if kind == "group":
                        painter.fillRect(rect, QColor("#dce5f2"))
                        painter.setFont(bold)
                        painter.setPen(QColor("#111111"))
                    elif kind == "folder":
                        painter.fillRect(rect, QColor("#f2f5fa"))
                        painter.setFont(bold)
                        painter.setPen(QColor("#334155"))
                    elif kind == "part":
                        painter.setFont(bold)
                        painter.setPen(QColor("#222222"))
                    else:
                        painter.setFont(font)
                        painter.setPen(link_color)
                    indent = {"group": 0.0, "folder": row_h * 0.4, "part": row_h * 0.8, "item": row_h * 1.5}[kind]
                    fm = painter.fontMetrics()
                    avail = max(10.0, col_w - indent - row_h * 0.3)
                    painter.drawText(QRectF(x + indent, y, avail, row_h),
                                     int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                     fm.elidedText(text, Qt.TextElideMode.ElideRight, int(avail)))
                    if idx is not None:
                        painter.setPen(QPen(QColor("#d5dbe5"), 1))
                        painter.drawLine(QPointF(x + indent, y + row_h), QPointF(x + col_w, y + row_h))
                        rows[idx] = (first_page + page_no,
                                     (x / W, y / H, (x + col_w) / W, (y + row_h) / H))
                page_no += 1
        finally:
            painter.restore()
        return rows, page_no

    def _draw_harness_wire_index(self, painter, writer, wire_groups, first_page):
        """把线束图上的线号按右侧列表规则（名称前缀分组 → 主线 → 子线）分栏绘制为「线束导航」索引页。"""
        W, H = float(writer.width()), float(writer.height())
        margin = W * 0.03
        row_h = max(36.0, H / 56.0)
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(max(14, int(row_h * 0.56)))
        bold = QFont(font)
        bold.setBold(True)
        title_font = QFont(bold)
        title_font.setPixelSize(int(row_h * 0.92))
        ncols = 3 if W >= H else 2
        gap = margin * 0.6
        col_w = (W - 2 * margin - gap * (ncols - 1)) / ncols
        top = margin + row_h * 2.4
        rows_per_col = max(4, int((H - margin - top) // row_h))
        per_page = rows_per_col * ncols

        counts = {}
        for wg in wire_groups:
            counts[wg["group"]] = counts.get(wg["group"], 0) + 1
        lines, last_grp = [], None
        for widx, wg in enumerate(wire_groups):
            if wg["group"] != last_grp:
                lines.append(("group", f"{wg['group']}（{counts.get(wg['group'], 0)}）", 0, None, None))
                last_grp = wg["group"]
            lines.append(("item", wg.get("line_text") or wg["des"], int(wg.get("depth") or 0), widx, wg))

        rows = {}
        painter.save()
        try:
            page_no = 0
            for start in range(0, len(lines), per_page):
                writer.newPage()
                painter.fillRect(QRectF(0, 0, W, H), QColor("#ffffff"))
                painter.setPen(QColor("#000000"))
                painter.setFont(title_font)
                painter.drawText(QRectF(margin, margin, W - 2 * margin, row_h * 1.4),
                                 int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                 i18n.tr("线束导航") + f"  ({page_no + 1})")
                painter.setFont(font)
                painter.setPen(QColor("#666666"))
                painter.drawText(QRectF(margin, margin + row_h * 1.3, W - 2 * margin, row_h),
                                 int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                 i18n.tr("点击线号高亮线束图中的对应路径（主线/子线颜色与软件一致）"))
                for k, (kind, text, depth, widx, wg) in enumerate(lines[start:start + per_page]):
                    col, r = divmod(k, rows_per_col)
                    x = margin + col * (col_w + gap)
                    y = top + r * row_h
                    rect = QRectF(x, y, col_w, row_h)
                    if kind == "group":
                        painter.fillRect(rect, QColor("#dce5f2"))
                        painter.setFont(bold)
                        painter.setPen(QColor("#111111"))
                        fm = painter.fontMetrics()
                        painter.drawText(
                            QRectF(x + row_h * 0.25, y, max(10.0, col_w - row_h * 0.5), row_h),
                            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                            fm.elidedText(text, Qt.TextElideMode.ElideRight, int(max(10.0, col_w - row_h * 0.5))),
                        )
                    else:
                        indent = row_h * (0.45 + min(depth, 4) * 0.75)
                        swatch_col = wire_find_color(depth, dark=False)
                        bar_h = row_h * 0.55
                        painter.fillRect(
                            QRectF(x + indent - row_h * 0.3, y + (row_h - bar_h) * 0.5, max(3.0, row_h * 0.14), bar_h),
                            swatch_col,
                        )
                        painter.setFont(bold if depth == 0 else font)
                        fm = painter.fontMetrics()
                        avail = max(10.0, col_w - indent - row_h * 0.3)
                        painter.setPen(swatch_col)
                        painter.drawText(
                            QRectF(x + indent, y, avail, row_h),
                            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                            fm.elidedText(text, Qt.TextElideMode.ElideRight, int(avail)),
                        )
                        painter.setPen(QPen(QColor("#d5dbe5"), 1))
                        painter.drawLine(QPointF(x + indent, y + row_h), QPointF(x + col_w, y + row_h))
                        rows[widx] = (first_page + page_no,
                                      (x / W, y / H, (x + col_w) / W, (y + row_h) / H))
                page_no += 1
        finally:
            painter.restore()
        return rows, page_no

    def _render_export_page(self, painter, writer):
        rect = self.canvas.frame_rect().toAlignedRect()
        self.canvas.export_mode = True
        painter.save()
        grips = [block.resize_grip for card in self.canvas._cards for block in (card.table, card.image)
                 if not block.resize_grip.isHidden()]
        try:
            for grip in grips:
                grip.hide()
            for card in self.canvas._cards:
                card.table.refresh_theme()
            # 直接矢量渲染到 QPdfWriter，保证大幅面线束图放大任意倍数都清晰锐利
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.scale(writer.width() / rect.width(), writer.height() / rect.height())
            self.canvas.render(painter, QPoint(), QRegion(rect), QWidget.RenderFlag.DrawChildren)
            self._draw_pdf_wire_color_legend(painter, rect)
        finally:
            painter.restore()
            self.canvas.export_mode = False
            for grip in grips:
                grip.show()
            for card in self.canvas._cards:
                card.table.refresh_theme()
            self.canvas.update()

    def _draw_pdf_wire_color_legend(self, painter, rect):
        """在右下角图框上方绘制线束识别颜色说明（主线/各级子线配色），方便 PDF 查阅。"""
        tb = self.canvas.title_block_rect()
        if tb.isNull() or tb.width() < 60:
            return
        items = []
        n_cols = len(WIRE_FIND_COLORS)
        for depth in range(n_cols):
            if depth == 0:
                lbl = i18n.tr("主线")
            elif depth == n_cols - 1:
                lbl = i18n.trf("{n}级及以上子线", n=depth)
            else:
                lbl = i18n.trf("{n}级子线", n=depth)
            items.append((wire_find_color(depth, dark=False), lbl))

        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            font = QFont("Microsoft YaHei UI")
            font.setPointSizeF(7.5)
            title_font = QFont(font)
            title_font.setBold(True)
            painter.setFont(font)
            fm = painter.fontMetrics()
            title_text = i18n.tr("线束识别颜色说明")
            pad_x, pad_y = 8.0, 5.0
            swatch_w, swatch_h = 16.0, 3.5
            item_gap, row_gap = 10.0, 4.0
            row_h = max(13.0, float(fm.height()) + 2.0)

            max_box_w = max(200.0, float(tb.width()))
            # 按图框宽度自动排为 1~2 行
            rows_layout = []
            cur_row, cur_w = [], 0.0
            for col, lbl in items:
                iw = swatch_w + 4.0 + float(fm.horizontalAdvance(lbl))
                need = iw if not cur_row else (cur_w + item_gap + iw)
                if cur_row and need > max_box_w - 2 * pad_x:
                    rows_layout.append((cur_row, cur_w))
                    cur_row, cur_w = [(col, lbl, iw)], iw
                else:
                    cur_row.append((col, lbl, iw))
                    cur_w = need
            if cur_row:
                rows_layout.append((cur_row, cur_w))

            title_w = float(QFontMetricsF(title_font).horizontalAdvance(title_text))
            content_w = max([title_w] + [rw for _, rw in rows_layout])
            box_w = min(max_box_w, content_w + 2 * pad_x)
            box_h = pad_y * 2 + row_h + len(rows_layout) * (row_h + row_gap) - row_gap * 0.5
            # 右下角与标题栏右对齐，位于标题栏上方留 6px 间距（转换为 rect 局部坐标）
            bx = float(tb.right() - rect.left()) - box_w
            by = float(tb.top() - rect.top()) - box_h - 6.0
            if bx < 12.0 or by < 12.0:
                return
            box = QRectF(bx, by, box_w, box_h)
            painter.fillRect(box, QColor(255, 255, 255, 240))
            painter.setPen(QPen(QColor("#666666"), 0.8))
            painter.drawRect(box)

            painter.setFont(title_font)
            painter.setPen(QColor("#222222"))
            painter.drawText(
                QRectF(bx + pad_x, by + pad_y, box_w - 2 * pad_x, row_h),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                title_text,
            )
            painter.setFont(font)
            y = by + pad_y + row_h + row_gap * 0.5
            for r_items, _rw in rows_layout:
                x = bx + pad_x
                for col, lbl, iw in r_items:
                    sy = y + (row_h - swatch_h) * 0.5
                    painter.fillRect(QRectF(x, sy, swatch_w, swatch_h), col)
                    painter.setPen(QColor("#222222"))
                    painter.drawText(
                        QRectF(x + swatch_w + 4.0, y, iw - swatch_w - 4.0 + 4.0, row_h),
                        int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                        lbl,
                    )
                    x += iw + item_gap
                y += row_h + row_gap
        finally:
            painter.restore()

    def _export_pdf(self):
        ids = self._select_harnesses_dialog("导出 PDF")
        if not ids:
            return
        path, _f = QFileDialog.getSaveFileName(
            self, i18n.tr("导出 PDF"),
            f"{self._project_name()}_线束图.pdf", "PDF (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        from .import_progress import ImportProgress
        try:
            with ImportProgress(self, "导出 PDF") as progress:
                progress.show()
                progress.report_gui_stage(0, i18n.tr("正在准备导出线束图…"))
                pages = self._export_pdf_to(
                    path, ids,
                    report=progress.report_gui_stage,
                    run_bg=progress.run_stage,
                )
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出 PDF"),
                                export_error_message(exc, path))
            return
        self.statusBar().showMessage(i18n.trf(
            "已导出 PDF（{n} 张图 / {p} 页）：{f}", n=len(ids), p=pages, f=path), 6000)

    # ---------- 导出 DXF ----------
    @staticmethod
    def _safe_dxf_name(name, fallback):
        raw = str(name or "").strip() or str(fallback)
        for ch in ('\\', '/', ':', '*', '?', '"', '<', '>', '|'):
            raw = raw.replace(ch, "_")
        return raw.strip() or str(fallback)

    def _export_dxf(self):
        """导出 DXF：先勾选图纸；多选时每图一个文件（同目录，文件名带图名）。"""
        ids = self._select_harnesses_dialog("导出 DXF")
        if not ids:
            return
        path, _f = QFileDialog.getSaveFileName(
            self, i18n.tr("导出 DXF"),
            f"{self._project_name()}_线束图.dxf", "DXF (*.dxf)")
        if not path:
            return
        if not path.lower().endswith(".dxf"):
            path += ".dxf"
        entries = {h.get("id"): h for h in (self._doc.get("harnesses") or [])}
        if len(ids) == 1:
            paths = [path]
        else:
            base, ext = os.path.splitext(path)
            paths, used = [], set()
            for i, hid in enumerate(ids):
                name = self._safe_dxf_name(
                    entries.get(hid, {}).get("name"), i + 1)
                candidate = f"{base}_{name}{ext or '.dxf'}"
                k = 2
                while candidate.lower() in used:
                    candidate = f"{base}_{name}_{k}{ext or '.dxf'}"
                    k += 1
                used.add(candidate.lower())
                paths.append(candidate)
        try:
            with ExportProgress(self, "导出线束 DXF") as progress:
                written = self._export_dxf_to(paths, ids, progress=progress)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出 DXF"),
                                export_error_message(exc, path))
            return
        self.statusBar().showMessage(i18n.trf(
            "已导出 DXF（{n} 个文件）：{p}", n=len(written), p=", ".join(written)), 6000)

    def _export_dxf_to(self, paths, harness_ids, *, progress=None):
        """按 ids 逐个激活并写出 DXF；paths 与 ids 一一对应。返回已写文件列表。"""
        entries = {h.get("id"): h for h in (self._doc.get("harnesses") or [])}
        ids = [hid for hid in (harness_ids or []) if hid in entries]
        for path in paths or []:
            check_export_target(path)
        prev_active = self._active_id
        written = []
        try:
            for index, (hid, path) in enumerate(zip(ids, paths or [])):
                if progress:
                    progress.stage(100 * index // len(ids), f"正在绘制线束图 {index + 1}/{len(ids)}…")
                self._activate_harness(hid)
                self.view.sync_canvas()
                if progress:
                    progress.stage((100 * index + 40) // len(ids), f"正在写入 DXF {index + 1}/{len(ids)}…")
                self._dxf_export_current(path, run_bg=progress.write if progress else None)
                written.append(path)
        finally:
            if prev_active and prev_active in entries:
                self._activate_harness(prev_active)
        return written

    def _dxf_export_current(self, path, *, run_bg=None):
        """Export the same drawn table, annotation and junction geometry as PDF."""
        from .drawing_export import write_drawing_dxf

        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QBuffer.OpenModeFlag.WriteOnly)
        writer = QPdfWriter(buffer)
        writer.setResolution(round(harness_config.PX_PER_MM * 25.4))
        writer.setPageMargins(QMarginsF(0, 0, 0, 0))
        writer.setPageSize(QPageSize(
            QSizeF(harness_config.px_to_mm(self.canvas.frame_w),
                   harness_config.px_to_mm(self.canvas.frame_h)), QPageSize.Unit.Millimeter))
        painter = QPainter(writer)
        try:
            self._render_export_page(painter, writer)
        finally:
            painter.end()
            buffer.close()
        frame = self.canvas.frame_rect().toAlignedRect()
        px_per_mm = harness_config.PX_PER_MM
        outlines = [(((x1 - frame.left()) / px_per_mm, (frame.bottom() + 1 - y1) / px_per_mm),
                     ((x2 - frame.left()) / px_per_mm, (frame.bottom() + 1 - y2) / px_per_mm))
                    for card in self._cards if not card.image.isHidden()
                    for x1, y1, x2, y2 in card.image.outline_segments()]
        pdf = bytes(data)

        def write():
            return write_drawing_dxf(path, pdf, monochrome=True, outlines=outlines)

        return run_bg(write) if run_bg else write()

    # ---------- 设置 ----------
    def _open_table_style(self, card):
        """列组数只用于当前表格，通用样式仍应用于当前图纸。"""
        previous_style = harness_config.table_style()
        previous_columns = card.table._cols
        dlg = _TableStyleDialog(self, columns=previous_columns,
                                column_widths=card.table.layout_state()[0])
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        style = dlg.style()
        columns = dlg.table_cols()
        for placed in self._cards:
            target = placed is card
            if not target and style == previous_style:
                continue
            placed.table.apply_table_style(style, columns=columns if target else None,
                                           apply_widths=dlg.widths_changed,
                                           fit_widths=target and dlg.widths_changed)
        if dlg.widths_changed or columns != previous_columns:
            card.update_table_base_size()
        self.canvas.sync_card_links()
        self.canvas.update()
        self._update_content_extent()
        if not self._loading:
            self._save_state()

    def _open_settings(self):
        win = self.parentWidget()
        while win is not None and not hasattr(win, "open_harness_settings"):
            win = win.parentWidget()
        if win is None:
            QMessageBox.information(self, i18n.tr("线束图设置"),
                                    i18n.tr("请在主窗口的“设置”里调整线束图参数"))
            return
        win.open_harness_settings()

    def apply_harness_settings(self):
        """设置变更后立即反映到已打开的线束图。"""
        # C12：线束图不绘制背景网格，也不按网格吸附（旧 grid_on 配置不再生效）
        self.canvas.set_grid_visible(False)
        # 2/6：标注样式与所有快捷键即时生效
        self._setup_shortcuts()
        self.canvas.sync_card_links()
        self._apply_frame_cfg()
        if not self._loading:
            self._save_state()

    def _reload_background(self):
        self.canvas._bg_cfg = canvas_background.load("harness")
        self.canvas.update()

    def _sync_bundle_color_button(self, hexv):
        """顶部线束颜色色块显示当前颜色（未设置时显示默认黑）。"""
        show = str(hexv or BUNDLE_COLOR)
        self.btn_bundle_color.setStyleSheet(
            "background-color: %s; border: 1px solid #888; border-radius: 3px;"
            % show)
        self.btn_bundle_color.setText("")
        self.btn_bundle_color.setToolTip(i18n.trf("线束颜色（{color}）", color=show))

    def _drawing_color_selection(self):
        segments = self.canvas.selected_segments
        bundle_index = self.canvas._selected_bundle
        if not segments and bundle_index is not None:
            segments = [(bundle_index, 0)]
        shapes = [item for item in self.canvas.graphics.selectedItems()
                  if isinstance(item, ShapeItem)]
        return segments, shapes

    def _current_drawing_color(self, segments, shapes):
        if shapes:
            return shapes[-1].element["line_color"]
        if segments:
            bi, si = segments[-1]
            bundle = self.canvas.bundles[bi]
            return (self.canvas.segment_render_color(bundle, si)
                    or ("#1565c0" if bundle.get("auto") else BUNDLE_COLOR))
        return _default_drawing_color()

    def _refresh_drawing_color_button(self):
        self._sync_bundle_color_button(self._current_drawing_color(*self._drawing_color_selection()))

    def _pick_bundle_color(self):
        segments, shapes = self._drawing_color_selection()
        current = self._current_drawing_color(segments, shapes)
        color = choose_color(QColor(current), self, i18n.tr("线束颜色"))
        if not color.isValid():
            return
        hex_color = color.name()
        for bi, si in segments:
            bundle = self.canvas.bundles[bi]
            colors = _segment_colors(bundle, len(self.canvas.bundle_segments(bundle)))
            colors[si] = hex_color
            bundle["segment_colors"] = colors
        for shape in shapes:
            shape.set_line_color(hex_color)
        if segments or shapes:
            self.canvas.graphics.dirty = False
            self._save_state(i18n.tr("修改绘图颜色"))
        else:
            harness_config.set_text("drawing_color", hex_color)
            self.canvas.graphics.default_shape_color = hex_color
        self._refresh_drawing_color_button()
        self.canvas.update()

    def refresh_drawing_language(self):
        for card in self._cards:
            card.table._elide_title()
            card.table._rebuild()
        self.canvas.update()

    def apply_ui_theme(self):
        """主题切换：刷新视图底色、局部按钮样式并重绘画布。"""
        self.view.setBackgroundBrush(desk_color())
        self.wire_color_legend.refresh_colors(self.canvas._dark_paper())
        for btn in getattr(self, "_theme_buttons", []):
            btn.setStyleSheet(theme.border_qss())
        for kind, btn in (
                ("select", self.btn_select), ("ortho", self.btn_ortho),
                ("note", self.btn_note),
                ("conn_note", self.btn_conn_note), ("split", self.btn_split),
                ("merge", self.btn_merge), ("text", self.btn_text),
                ("delete", self.btn_delete), ("fit", self.btn_fit),
                ("settings", self.btn_settings)):
            btn.setIcon(self._tool_icon(kind))
        self.btn_draw.setIcon(self._cable_icon())
        self.btn_polyline.setIcon(self._cable_icon(continuous=True))
        for kind, button in self._table_arrange_buttons.items():
            button.setIcon(drawing_icons.align_icon(kind, stroke_width=theme.SECONDARY_TOOL_STROKE))
        for kind, button in self._shape_buttons.items():
            button.setIcon(drawing_icons.mode_icon(kind, stroke_width=theme.SECONDARY_TOOL_STROKE))
        for button, kind in self._asset_icon_buttons:
            button.setIcon(self._asset_icon(kind))
        for kind, button in self._drawing_asset_buttons.items():
            button.setIcon(self._asset_icon(kind))
        for btn in self._icon_buttons:
            theme.style_toolbar_button(btn)
        for btn in self._export_buttons:
            theme.style_export_button(btn)
        if getattr(self, "work_timer_label", None) is not None:
            self.work_timer_label.refresh()
        # 31/39：线号列表文字色按主题重新计算亮度（颜色取原理图标注色）
        for kind, button in self._parts_browse_buttons.items():
            button.setIcon(drawing_icons.tool_icon(kind))
        category_icons.refresh_tree(self.tree)
        refresh_status_red(self.tree)
        if hasattr(self, "lst_wires"):
            self._populate_wire_list()
        if self.canvas.selected_wires:
            self._compute_wire_path()
        for card in self.canvas._cards:
            card.table.refresh_theme()
        self.canvas.update()
        self.view.viewport().update()

    def _asset_icon(self, kind):
        return drawing_icons.tool_icon(kind, stroke_width=theme.SECONDARY_TOOL_STROKE)

    def _tool_icon(self, kind):
        return drawing_icons.harness_icon(kind)

    def _cable_icon(self, *, continuous=False):
        return drawing_icons.harness_icon("polyline" if continuous else "cable")

    def _harness_using_connector(self, part_id, connector_id):
        """同一插头只允许出现在一张线束图里：返回已使用它的图名（无则 None）。"""
        for entry in (self._doc.get("harnesses") or []):
            if entry.get("id") == self._active_id:
                continue        # 当前图由内存 _cards 判断
            for spec in (entry.get("cards") or []):
                try:
                    if (int(spec.get("part_id")) == int(part_id)
                            and int(spec.get("connector_id")) == int(connector_id)):
                        return str(entry.get("name") or "另一张线束图")
                except (TypeError, ValueError):
                    continue
        return None

    def _add_card(self, part_id, connector_id, pos):
        for card in self._cards:
            if card.part_id == part_id and card.connector_id == connector_id:
                card.image.raise_()
                card.table.raise_()
                return
        used = self._harness_using_connector(part_id, connector_id)
        if used is not None:
            QMessageBox.information(
                self, "插头唯一",
                f"该插头已在「{used}」线束图中使用。\n"
                "同一插头只能出现在一张线束图里；如需移动，请先在原图中删除该卡片。")
            return
        info = self._connector_info(part_id, connector_id)
        scale = harness_config.last_card_scale()
        iw = max(1, int(round(harness_config.num("image_w") * scale)))
        ih = max(1, int(round(harness_config.num("image_h") * scale)))
        gap = max(0, int(round(harness_config.num("pair_gap") * scale)))
        x = max(0, pos.x() - iw // 2)
        y = max(0, pos.y() - ih // 2)
        table_y = y + ih + gap if info[1] else y
        card = self._make_card(part_id, connector_id, info,
                               QPoint(x, y), QPoint(x, table_y))
        if card is not None:
            # 落点越界时夹进纸张内，避免“已放置但看不见”
            self.canvas.clamp_card_into_frame(card)
            # 拖入插头只生成卡片（图片块 + 表格块），不再自动创建电缆；
            # 所有电缆由用户手动绘制。
        self._update_content_extent()
        self._update_hint()
        if not self._tree_quiet:
            self._populate_tree()      # 拖入后插头行立即变绿
        if not self._loading:
            self._save_state()

    def _repair_replaced_connector_refs(self, existing_keys):
        """Keep card specs and cable anchors when an equivalent plug got a new ID."""
        ids = {}
        repaired = False

        def replacement(part_id, connector_id):
            key = part_id, connector_id
            if key in existing_keys:
                return None
            if key not in ids:
                new = self.db.equivalent_connector_for_part(*key)
                ids[key] = new if (part_id, new) in existing_keys else None
            return ids[key]

        for spec in self._pending_cards:
            if (new := replacement(spec["part_id"], spec["connector_id"])) is not None:
                spec["connector_id"] = new
                repaired = True
        for card in list(self._cards):
            if (new := replacement(card.part_id, card.connector_id)) is None:
                continue
            repaired = True
            if self.canvas.card_for(card.part_id, new):
                self._cards.remove(card)
                self._dispose_card(card)
            else:
                card.connector_id = new
        relocated = {}
        for bundle in self.canvas.bundles:
            for field, index in (("anchor_start", 0), ("anchor_end", -1)):
                anchor = bundle.get(field)
                if not isinstance(anchor, dict):
                    continue
                part_id = anchor["part_id"]
                if (new := replacement(part_id, anchor["connector_id"])) is not None:
                    anchor["connector_id"] = new
                    relocated.setdefault((part_id, new), (anchor, bundle["points"][index]))
        return repaired or bool(relocated), relocated

    def _recover_anchored_card(self, key, anchor, point):
        info = self._connector_info(*key)
        if info is None:
            return
        end = QPointF(*point)
        near = min(self._cards, key=lambda card: (QPointF(card.table.geometry().center()) - end).manhattanLength(),
                   default=None)
        spec = ({"scale": near.scale, "image_w": near.image.width(),
                 "image_h": near.image.height(), "table_w": near.table.width()} if near else None)
        card = self._make_card(*key, info, QPoint(), QPoint(), spec)
        block = self.canvas._anchor_block(anchor)
        pos = QPoint(round(end.x() - anchor["rx"] * block.width()),
                     round(end.y() - anchor["ry"] * block.height()))
        gap = round(harness_config.num("pair_gap") * card.scale)
        if block is card.table:
            card.table.move(pos)
            card.image.move(pos - QPoint(0, card.image.height() + gap))
        else:
            card.image.move(pos)
            card.table.move(pos + QPoint(0, card.image.height() + gap))
        card.update_offsets()

    def _restore_pending_cards(self):
        specs, self._pending_cards = self._pending_cards, []
        for spec in specs:
            part_id = spec.get("part_id")
            connector_id = spec.get("connector_id")
            if not isinstance(part_id, int) or not isinstance(connector_id, int):
                continue
            if any(c.part_id == part_id and c.connector_id == connector_id
                   for c in self._cards):
                continue
            info = self._connector_info(part_id, connector_id)
            if info is None:
                continue        # 原理图已删除的规格直接丢弃
            ipos = _safe_pos(spec.get("image_pos"), QPoint(80, 80))
            tpos = _safe_pos(spec.get("table_pos"),
                             QPoint(ipos.x(), ipos.y() + 180))
            self._make_card(part_id, connector_id, info, ipos, tpos, spec)

    def _remove_card(self, card):
        """删除已放置的插头卡片：只断开锚定在该插头上的那一段，其余段保留。"""
        if card not in self._cards:
            return False
        card_key = (card.part_id, card.connector_id)
        detached = 0
        for bundle in list(self.canvas.bundles):
            for which, name in (("start", "anchor_start"), ("end", "anchor_end")):
                anchor = bundle.get(name)
                if not isinstance(anchor, dict):
                    continue
                if (anchor.get("part_id"), anchor.get("connector_id")) != card_key:
                    continue
                idx = next((i for i, x in enumerate(self.canvas.bundles) if x is bundle),
                           None)
                if idx is None:
                    break       # 该电缆只有这一段 → 已随插头一起移除
                if self.canvas.detach_anchored_end(idx, which):
                    detached += 1
        self._cards.remove(card)
        self._dispose_card(card)
        self.canvas._apply_selection()
        self.canvas.update()
        self._update_content_extent()
        self._update_hint()
        if detached:
            self._populate_wire_list()
        if not self._tree_quiet:
            self._populate_tree()      # 删除后插头行立即变红
        if not self._loading:
            self._save_state()
        self.statusBar().showMessage(
            i18n.trf("已删除插头 · 断开 {n} 段电缆", n=detached), 4000)
        return True

    def _dispose_card(self, card):
        self.canvas.unregister_card(card)
        self.canvas.unregister_image_block(card.image)
        for block in (card.image, card.table):
            block.setParent(None)
            block.deleteLater()

    def _scale_card(self, card, scale):
        """整卡等比缩放（图片 / 表格 / 字号 / 行高 / 列宽同一比例），并记忆比例。"""
        if card is None or card not in self._cards:
            return
        card.set_scale(scale)
        self.canvas.sync_card_links()
        self.canvas.update()
        self._update_content_extent()
        harness_config.set_last_card_scale(card.scale)
        self._update_hint()
        if not self._loading:
            self._save_state()
        self.statusBar().showMessage(
            i18n.trf("插头整体缩放：{p}%", p=round(card.scale * 100)), 4000)

    def _change_card_columns(self, card):
        """Ctrl+双击表格（原右键菜单）“表格列数…”：只调整这一张卡片，并随卡片保存。"""
        if card is None or card not in self._cards:
            return
        value, ok = QInputDialog.getInt(
            self, i18n.tr("表格列数"), i18n.tr("每组 4 列（序号|线号|线径|颜色）"),
            int(card.table._cols), 1, 12)
        if not ok or int(value) == int(card.table._cols):
            return
        card.table.set_columns(int(value))
        card.update_table_base_size()
        self.canvas.sync_card_links()
        self.canvas.update()
        self._update_content_extent()
        if not self._loading:
            self._save_state()
        self.statusBar().showMessage(
            i18n.trf("表格列数已改为 {n} 组（总 {c} 列）",
                     n=card.table._cols,
                     c=card.table._field_columns()), 4000)

    def _on_card_moved(self, block):
        card = getattr(block, "card", None)
        if card is not None:
            card.update_offsets()
        # 插头位置变化 → 连线端点跟着重新锚定
        self.canvas.sync_card_links()
        self.canvas.update()
        self._update_content_extent()
        if not self._loading:
            self._save_state()

    def _arrange_tables(self, kind):
        cards = list(self.canvas._selected_cards)
        distribute = kind.endswith("dist")
        if len(cards) < (3 if distribute else 2):
            return
        x_axis = kind in ("v", "hdist")

        def coordinate(card):
            return card.table.x() if x_axis else card.table.y()

        if distribute:
            cards.sort(key=coordinate)
            first, last = coordinate(cards[0]), coordinate(cards[-1])
            step = (last - first) / (len(cards) - 1)
        else:
            first, step = coordinate(cards[-1]), 0

        moved = False
        for index, card in enumerate(cards):
            shift = round(first + index * step) - coordinate(card)
            if shift:
                delta = QPoint(shift, 0) if x_axis else QPoint(0, shift)
                card.table.move(card.table.pos() + delta)
                card.image.move(card.image.pos() + delta)
                card.update_offsets()
                moved = True
        if moved:
            self._on_card_moved(cards[-1].table)

    def _update_content_extent(self):
        w, h = int(self.canvas.frame_w) + 2 * FRAME_MARGIN, \
            int(self.canvas.frame_h) + 2 * FRAME_MARGIN
        for card in self._cards:
            for block in (card.image, card.table):
                if not block.isHidden():
                    w = max(w, block.x() + block.width())
                    h = max(h, block.y() + block.height())
        for b in self.canvas.bundles:
            for pt in b.get("points") or []:
                try:
                    w = max(w, int(pt[0]))
                    h = max(h, int(pt[1]))
                except (TypeError, ValueError, IndexError):
                    continue
        if self.canvas.graphics.items():
            bounds = self.canvas.graphics.itemsBoundingRect()
            w = max(w, math.ceil(bounds.right()))
            h = max(h, math.ceil(bounds.bottom()))
        self.canvas.set_content_size(min(w + 60, FRAME_MAX),
                                      min(h + 60, FRAME_MAX))
        self.view.sync_canvas()

    # ---------- 线束 ----------
    def _uncheck_tools(self, keep=None):
        for btn in (self.btn_select, self.btn_draw, self.btn_polyline,
                    self.btn_note, self.btn_conn_note,
                    self.btn_split, self.btn_merge, self.btn_text, *self._shape_buttons.values()):
            if btn is not keep:
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.blockSignals(False)

    def _current_bundle_index(self):
        bi = self.canvas._selected_bundle
        if bi is None and self.canvas.selected_segments:
            bi = self.canvas.selected_segments[0][0]
        if bi is None or not (0 <= bi < len(self.canvas.bundles)):
            return None
        return bi

    def _on_select_toggled(self, checked):
        if checked:
            self._uncheck_tools(self.btn_select)
            # 7：进入选择模式先清掉旧的黄色光晕 / 连接点高亮残留
            self.canvas.clear_selection()
            self.canvas.set_interaction("none")
        self._update_hint()

    def _on_note_tool(self):
        """8/9：标注线束备注，支持“先选线后点图标”和“先点图标再点线”两种顺序。"""
        if not self.btn_note.isChecked():
            if self.canvas.interaction == "bundle_note":
                self.canvas.set_interaction("none")
            return
        self._uncheck_tools(self.btn_note)
        bi = self._current_bundle_index()
        if bi is not None:
            fraction = None
            if self.canvas.selected_segments:
                bi, si = self.canvas.selected_segments[-1]
                anchor = getattr(self.canvas, "_note_selection_anchor", None)
                fraction = (anchor[2] if anchor is not None and anchor[:2] == (bi, si)
                            else self.canvas._note_anchor_fraction(bi, si))
            self.canvas.bundle_label_requested.emit(bi, fraction)
            self.btn_note.setChecked(False)
            self._restore_select_button()
            return
        self.canvas.set_interaction("bundle_note")
        self.statusBar().showMessage(
            i18n.tr("已进入备注模式：点击要标注的电缆 / 段"), 4000)

    def _on_conn_note_tool(self):
        """6/9：连接点标注（独立于线束备注图标），同样支持两种操作顺序。"""
        if not self.btn_conn_note.isChecked():
            if self.canvas.interaction == "conn_note":
                self.canvas.set_interaction("none")
            return
        self._uncheck_tools(self.btn_conn_note)
        focus = self.canvas._conn_focus
        if focus is not None and 0 <= focus[0] < len(self.canvas.bundles):
            self.canvas.connection_label_requested.emit(focus[0], focus[1])
            self.btn_conn_note.setChecked(False)
            self._restore_select_button()
            return
        self.canvas.set_interaction("conn_note")
        self.statusBar().showMessage(
            i18n.tr("已进入连接点标注模式：点击任意连接点"), 4000)

    def _on_delete_tool(self):
        done = False
        if self.canvas._selected_text:
            done = self.canvas.delete_selected_text() or done
        if self.canvas.delete_selection():
            done = True
        if not done:
            self.statusBar().showMessage(i18n.tr("没有可删除的选中对象"), 3000)

    def _on_shape_tool(self, kind, checked):
        if checked:
            self._uncheck_tools(self._shape_buttons[kind])
            self.canvas.set_interaction(kind)
        elif self.canvas.interaction == kind:
            self.canvas.set_interaction("none")
        self._update_hint()

    def _on_graphics_changed(self):
        self._save_state(i18n.tr("编辑图形"))
        self._update_content_extent()

    def _show_asset_library(self):
        self.parts_tabs.setCurrentWidget(self.asset_page)

    def _asset_library_changed(self, asset_id=None):
        self._refresh_shared_image_assets(asset_id)
        parent = self.parentWidget()
        if parent is not None and hasattr(parent, "_asset_library_changed"):
            parent._asset_library_changed(asset_id, notify_harness=False)

    def _refresh_shared_image_assets(self, asset_id=None):
        self.refresh_asset_list()
        if asset_id is None:
            return
        pixmap = self.canvas.graphics._pixmap_for_asset(asset_id)
        if pixmap is None:
            for entry in self._doc["harnesses"]:
                entry["graphics"] = [element for element in entry.get("graphics", [])
                                     if element.get("asset_id") != asset_id]
        for item in self.canvas.graphics.items():
            if not isinstance(item, ImageItem) or item.element.get("asset_id") != asset_id:
                continue
            if pixmap is None:
                self.canvas.graphics.removeItem(item)
            else:
                item.reload_pixmap(pixmap)

    def _edit_drawing_graphic(self, item):
        from .main_window import edit_arrow_properties, pick_color_grid

        if isinstance(item, ImageItem):
            self._open_asset_editor(item.element.get("asset_id"))
            return
        if item.kind == "arrow":
            if not edit_arrow_properties(self, item):
                return
        else:
            default = "#00ffffff"
            color = pick_color_grid(self, item.element.get("fill_color") or default,
                                    i18n.tr("填充颜色"), default_color=default)
            if not color:
                return
            item.set_fill_color(color if QColor(color).alpha() else "")
        self.canvas.graphics.mark_dirty()
        self.canvas.graphics.commit()

    def _drawing_graphic_menu(self, item, pos):
        self.canvas.clear_selection()
        item.setSelected(True)
        menu = QMenu(self)
        is_image = isinstance(item, ImageItem)
        reset = menu.addAction(i18n.tr("恢复默认尺寸")) if is_image else None
        edit = menu.addAction(i18n.tr("编辑图片…" if is_image else "属性…"))
        remove = menu.addAction(i18n.tr("删除"))
        chosen = menu.exec(pos)
        if chosen is None:
            return
        if chosen is edit:
            self._edit_drawing_graphic(item)
        elif chosen is reset:
            item.reset_default_size()
            self.canvas.graphics.commit()
        elif chosen is remove:
            self._on_delete_tool()

    def _on_text_tool(self, checked):
        """29：文字工具——进入后在图纸中单击放置文字（双击可再次编辑）。"""
        if checked:
            self._uncheck_tools(self.btn_text)
            self.canvas.clear_selection()
            self.canvas.set_interaction("text")
            self.statusBar().showMessage(
                i18n.tr("已进入文字模式：在图纸中单击放置文字"), 4000)
        elif self.canvas.interaction == "text":
            self.canvas.set_interaction("none")
        self._update_hint()

    def _on_edit_frame_content(self):
        """双击图纸名称 → 只编辑当前这张线束图纸的图框内容。"""
        entry = self._active_harness()
        if entry is None:
            return
        from .main_window import FrameContentDialog
        dlg = FrameContentDialog(self._frame_cfg_for_entry(entry), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        entry["frame"] = self._clean_frame(dlg.result_cfg())
        self._apply_frame_cfg()
        self._save_state(i18n.tr("编辑图框内容"))
        self.statusBar().showMessage(i18n.tr("当前图纸图框内容已更新"), 3000)

    def _on_text_create(self, x, y):
        """文字工具落点 → 弹窗输入内容/字体/字号/颜色后放置。"""
        dlg = _TextDialog(parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        val = dlg.values()
        if not val["text"].strip():
            return
        # 放置成功后回到选择模式（新文字已选中，可立即拖动或双击编辑）
        self.canvas.set_interaction("none")
        self.canvas.add_text(x, y, val["text"], font=val["font"],
                             size=val["size"], color=val["color"], formatting=val)
        self._uncheck_tools()
        self._restore_select_button()
        self._update_hint()

    def _on_text_edit(self, uid):
        """双击已有文字 → 修改内容/字体/字号/颜色；清空内容即删除。"""
        item = next((t for t in self.canvas.texts
                     if t.get("uid") == uid), None)
        if item is None:
            return
        dlg = _TextDialog(str(item.get("text") or ""), item.get("font"),
                          item.get("size"), item.get("color"), self, formatting=item)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        val = dlg.values()
        if not val["text"].strip():
            self.canvas._selected_text = uid
            self.canvas.delete_selected_text()
            return
        self.canvas.update_text(uid, val["text"], font=val["font"],
                                size=val["size"], color=val["color"], formatting=val)
        self._update_hint()

    def _on_texts_changed(self):
        """文字增删改/拖动结束：写回当前图纸并落盘（参与撤销）。"""
        self._save_state(i18n.tr("编辑图纸文字"))

    def _on_fit_tool(self):
        self.view.fit_view()

    def _sync_frame_size_controls(self):
        """同步当前纸型与宽高。"""
        self._frame_ui_guard = True
        try:
            w = harness_config.px_to_mm(self.canvas.frame_w)
            h = harness_config.px_to_mm(self.canvas.frame_h)
            entry = self._active_harness() or {}
            preset = next((key for key, size in PAPER_SIZES.items() if size == (w, h)),
                          CUSTOM_PAPER)
            if entry.get("paper_size") == CUSTOM_PAPER:
                preset = CUSTOM_PAPER
            self.cb_paper_size.setCurrentIndex(self.cb_paper_size.findData(preset))
            self.sp_frame_w.setValue(w)
            self.sp_frame_h.setValue(h)
            self.sp_frame_w.setEnabled(preset == CUSTOM_PAPER)
            self.sp_frame_h.setEnabled(preset == CUSTOM_PAPER)
        finally:
            self._frame_ui_guard = False

    def _on_paper_size_changed(self, *_):
        if self._frame_ui_guard or self._loading:
            return
        entry = self._active_harness()
        if entry is None:
            return
        paper = self.cb_paper_size.currentData()
        if paper == CUSTOM_PAPER:
            entry["paper_size"] = CUSTOM_PAPER
            w, h = self.sp_frame_w.value(), self.sp_frame_h.value()
        else:
            entry.pop("paper_size", None)
            w, h = PAPER_SIZES[paper]
        self._resize_paper(entry, w, h)

    def _on_frame_size_changed(self, *_):
        if self._frame_ui_guard or self._loading:
            return
        entry = self._active_harness()
        if entry is not None and self.cb_paper_size.currentData() == CUSTOM_PAPER:
            self._resize_paper(entry, self.sp_frame_w.value(), self.sp_frame_h.value())

    def _resize_paper(self, entry, w, h):
        self.canvas.set_frame_size(harness_config.mm_to_px(w),
                                   harness_config.mm_to_px(h))
        entry["frame_w"] = int(self.canvas.frame_w)
        entry["frame_h"] = int(self.canvas.frame_h)
        self._sync_frame_size_controls()
        self._update_content_extent()
        self.view.sync_canvas()
        self._save_state(i18n.tr("调整图纸尺寸"))

    def _on_draw_toggled(self, checked, *, continuous=False):
        if checked:
            self._uncheck_tools(self.btn_polyline if continuous else self.btn_draw)
            self.canvas.set_interaction("draw")
        elif self.canvas.interaction == "draw":
            self.canvas.set_interaction("none")
        self._update_hint()

    def _shortcut_button_map(self):
        return {
            "select": self.btn_select,
            "draw": self.btn_draw,
            "ortho": self.btn_ortho,
            "note": self.btn_note,
            "conn_note": self.btn_conn_note,
            "delete": self.btn_delete,
            "fit": self.btn_fit,
            "settings": self.btn_settings,
            "export_pdf": self.btn_export_pdf,
            "export_dxf": self.btn_export_dxf,
            "export_list": self.btn_export_list,
        }

    def _setup_shortcuts(self):
        """线束专有快捷键：窗口激活即生效（parent=线束窗口，WindowShortcut）。"""
        for sc in getattr(self, "_local_shortcuts", []):
            sc.deleteLater()
        self._local_shortcuts = []
        self._action_shortcuts = {}
        buttons = self._shortcut_button_map()
        seen_keys = set()
        for action, _label, _default in harness_config.HARNESS_ACTIONS:
            seq = harness_config.harness_shortcut(action)
            btn = buttons.get(action)
            if not seq or btn is None:
                continue
            key = QKeySequence(seq).toString()
            if key in seen_keys:
                continue
            seen_keys.add(key)
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(btn.click)
            self._action_shortcuts[action] = sc
            self._local_shortcuts.append(sc)
        self._draw_shortcut = self._action_shortcuts.get("draw")
        self._esc_shortcut = QShortcut(QKeySequence("Escape"), self)
        self._esc_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._esc_shortcut.activated.connect(self._escape_modes)
        self._local_shortcuts.append(self._esc_shortcut)
        for seq, slot in (("Ctrl+Z", self._undo), ("Ctrl+Y", self._redo),
                          ("Ctrl+Shift+Z", self._redo)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(slot)
            self._local_shortcuts.append(sc)
        self._update_shortcut_tips()

    def showEvent(self, event):
        super().showEvent(event)
        # 快捷键改为 WindowShortcut 后不再依赖画布焦点；这里仍把焦点交给画布，
        # 保证首次打开即可直接键盘操作。
        if getattr(self, "canvas", None) is not None:
            QTimer.singleShot(0, self.canvas, self.canvas.setFocus)

    def _update_shortcut_tips(self):
        for action, _label, _default in harness_config.HARNESS_ACTIONS:
            btn = self._shortcut_button_map().get(action)
            if btn is None:
                continue
            key = harness_config.harness_shortcut(action)
            tip = btn.toolTip().split("（快捷键")[0].rstrip()
            btn.setToolTip(tip + (f"（快捷键 {key}）" if key else ""))

    def _update_draw_shortcut_tip(self):
        self._update_shortcut_tips()

    def _escape_modes(self):
        """Esc：任何时候立即退出电缆绘制 / 长度选择，清掉草稿与预览。"""
        if self.canvas._title_edit is not None:
            self.canvas._close_inline_edit(commit=False)
            return
        if self.canvas.interaction != "none":
            self.canvas.set_interaction("none")
            self.canvas.mode_exited.emit()
            self._uncheck_tools(None)
            self._restore_select_button()
            self._update_hint()

    def _on_split_tool(self, checked):
        if checked:
            self._uncheck_tools(self.btn_split)
            self.canvas.set_interaction("split")
        elif self.canvas.interaction == "split":
            self.canvas.set_interaction("none")
        self._update_hint()

    def _on_merge_tool(self, checked):
        if checked:
            selected = list(self.canvas.selected_segments)
            if len(selected) == 2:
                self._uncheck_tools(self.btn_select)
                self._restore_select_button()
                ok, message = self.canvas.merge_picked_segments(*selected)
                if ok:
                    self.canvas.set_interaction("none")
                else:
                    self.canvas.show_hud(message or i18n.tr("这两段没有相接，无法合并"))
                self._update_hint()
                return
            self._uncheck_tools(self.btn_merge)
            self.canvas.set_interaction("merge")
        elif self.canvas.interaction == "merge":
            self.canvas.set_interaction("none")
        self._update_hint()

    def _on_ortho_toggled(self, checked):
        self.canvas.set_ortho(bool(checked))
        QSettings().setValue("ui/harness_ortho", bool(checked))
        self._update_hint()

    def _on_mode_exited(self):
        """画布 Esc 退出绘制：工具按钮同步复位（不再触发 toggled 回调）。"""
        self._uncheck_tools()
        self._restore_select_button()
        self._update_hint()

    def _restore_select_button(self):
        self.btn_select.blockSignals(True)
        self.btn_select.setChecked(True)
        self.btn_select.blockSignals(False)

    def _on_line_done(self, points, anchors=None):
        """一条连接 = 一条物理电缆；线号由两端引脚匹配得到，不在这里拆分。"""
        anchors = list(anchors or [None, None])
        while len(anchors) < 2:
            anchors.append(None)
        pts = [[float(x), float(y)] for x, y in points]
        if len(pts) < 2:
            return
        if self.canvas.line_crossings(pts):
            self._on_cross_blocked()
            return
        uid = uuid.uuid4().hex
        bundle = {"uid": uid, "points": [list(p) for p in pts],
                  "label": "", "wire": "", "wires": [], "auto": False,
                  "draw_color": _default_drawing_color(),
                  "break_fracs": [], "seg_lengths": [None],
                  "split_guard": False}
        if self.btn_polyline.isChecked():
            bundle["continuous_polyline"] = True
        if isinstance(anchors[0], dict):
            bundle["anchor_start"] = dict(anchors[0])
        if isinstance(anchors[-1], dict):
            bundle["anchor_end"] = dict(anchors[-1])
        self.canvas.add_bundle(bundle)
        # 连接点处强制分段：起笔/收笔落在已有连接点（黑断点或红设备连接点）时
        # 标记 split_guard，merge_continuous_bundles 不再把它并进母缆。
        if any(self.canvas.is_connection_point(QPointF(float(x), float(y)),
                                                exclude=bundle)
               for x, y in (pts[0], pts[-1])):
            bundle["split_guard"] = True
        # A1：端点落在已有电缆中部 → 在母缆该处插入分支断点（其余情况不切段）
        self._insert_branch_points(uid, anchors)
        # 22：端点落在已有电缆末端 → 记“末端连接点”（与折点黑点同一视觉语义）
        self._mark_endpoint_joints(bundle)
        # A1：直线拼接 / 延长 → 合并成一条连续电缆
        self.canvas.merge_continuous_bundles()
        # 23：折点 / 末端连接点 → 真实断点，保证每段独立计算长度
        self._normalize_connection_splits()
        self._sync_auto_wires()
        self.canvas.sync_card_links()
        self._update_content_extent()
        self._populate_wire_list()
        self._update_hint()
        if not self._loading:
            self._save_state()
        info = self._cable_match(bundle)
        self.statusBar().showMessage(i18n.trf(
            "已生成 1 条电缆：连通 {m} 根，未连通 {u} 根",
            m=len(info["matched"]),
            u=len(info["only_a"]) + len(info["only_b"])), 4000)

    def _insert_branch_points(self, uid, anchors):
        """新电缆端点落在已有电缆中部 → 母缆插入分支断点（A1 的分段依据）。"""
        bundle = next((b for b in self.canvas.bundles if b.get("uid") == uid), None)
        if bundle is None:
            return
        pts = bundle.get("points") or []
        for idx, anchor in zip((0, len(pts) - 1), anchors):
            if isinstance(anchor, dict) and anchor:
                continue        # 已挂到插头 / 表格的连接点，不是电缆分支
            ep = QPointF(float(pts[idx][0]), float(pts[idx][1]))
            if self.canvas._conn_symbol_present(ep, tol=0.01):
                continue
            best = None
            for ob in self.canvas.bundles:
                if ob is bundle:
                    continue
                res = _nearest_on_polyline(ob.get("points") or [], ep)
                if res is None:
                    continue
                p, seg = res
                d = math.hypot(p.x() - ep.x(), p.y() - ep.y())
                # Drawing already snaps the endpoint before the crossing and
                # overlap checks. Do not move it onto another cable afterward.
                if d <= 1e-7 and (best is None or d < best[0]):
                    best = (d, p, seg, ob)
            if best is None:
                continue
            _d, p, seg, ob = best
            # 端点精确落到母缆上，保证分支点重合
            pts[idx] = [p.x(), p.y()]
            ob_pts = ob.get("points") or []
            frac = self.canvas._frac_on_segment(ob_pts, seg, p)
            if not (0.02 < frac < 0.98):
                continue        # 正好在母缆端点：属于拼接，交给 merge 合并
            old = self.canvas.break_fracs(ob)
            if any(abs(frac - f) < 0.02 for f in old):
                continue
            bf = sorted(old + [frac])
            new_idx = bf.index(frac)
            lens = list(ob.get("seg_lengths") or [])
            lens = lens[:new_idx] + [None] + lens[new_idx:]
            _remap_segment_colors(ob, old, bf)
            ob["break_fracs"] = bf
            ob["seg_lengths"] = lens
            self.canvas.ensure_bundle_segments(ob)
        bundle["points"] = pts

    def _mark_endpoint_joints(self, bundle):
        """22：线束端点与另一条电缆端点相接时，补一个视觉连接点。

        判定与折点黑点同口径（CONNECT_TOL）；只做视觉标记，不写 break_fracs，
        不影响分段 / 长度标注 / 旧工程回读。已有断点或设备红点的位置不重复标。

        28：只增不减——画新线不得覆盖/清掉该电缆上已有的连接点。
        """
        pts = bundle.get("points") or []
        if len(pts) < 2:
            return
        joints = []
        for v in (bundle.get("joint_pts") or []):
            try:
                joints.append([float(v[0]), float(v[1])])
            except (TypeError, ValueError, IndexError):
                continue
        added = False
        for p in (pts[0], pts[-1]):
            pos = QPointF(float(p[0]), float(p[1]))
            if not self.canvas._is_other_endpoint(pos, exclude=bundle):
                continue
            if self.canvas.is_connection_point(pos, exclude=bundle):
                continue
            if any(math.hypot(float(q[0]) - pos.x(), float(q[1]) - pos.y())
                   <= CONNECT_TOL for q in joints):
                continue
            joints.append([float(p[0]), float(p[1])])
            added = True
        if added or joints:
            bundle["joint_pts"] = joints

    def _on_cross_blocked(self):
        self.statusBar().showMessage(
            i18n.tr("新电缆与已有电缆交叉：已禁止落点（线束内不允许两条线穿过）"),
            4000)
        # 22：状态栏不够明显 → 画布顶部 HUD 明确反馈“落点已取消”
        self.canvas.show_hud(i18n.tr("线束不允许交叉：本次落点已取消"), 2200)

    def _on_overlap_blocked(self):
        self.statusBar().showMessage(
            i18n.tr("新电缆与已有电缆重叠（共线相交）：已拒绝落点，请换一条路径"),
            4000)

    def _on_connection_blocked(self):
        self.statusBar().showMessage(
            i18n.tr("该连接点无法跟随移动：已阻止（请先删除连接点或对应线束）"),
            4000)


    def _ask_multiline_text(self, title, prompt, value):
        """多行标注输入框（回车换行）；单行时与普通输入框手感一致。"""
        dlg = QDialog(self)
        dlg.setWindowTitle(i18n.tr(title))
        dlg.resize(380, 180)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(i18n.tr(prompt)))
        edit = QPlainTextEdit(dlg)
        edit.setPlainText(str(value or ""))
        edit.setTabChangesFocus(True)
        edit.setMinimumHeight(90)
        lay.addWidget(edit, 1)
        hint = QLabel(i18n.tr("可多行：回车换行；留空即隐藏"))
        hint.setProperty("muted", True)
        lay.addWidget(hint)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                               | QDialogButtonBox.StandardButton.Cancel, dlg)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        lay.addWidget(box)
        edit.setFocus()
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None, False
        return edit.toPlainText(), True

    def _edit_cable_label(self, bi, fraction=None):
        """工具栏“线束备注”图标（原右键“电缆标注…”）：只改 label 文字，长度标注走分段长度入口。"""
        if not (0 <= bi < len(self.canvas.bundles)):
            return
        bundle = self.canvas.bundles[bi]
        text, ok = self._ask_multiline_text(
            "电缆标注", "标注文字（留空即隐藏）:", str(bundle.get("label") or ""))
        if not ok:
            return
        bundle["label"] = str(text or "").strip()
        if fraction is not None:
            bundle["label_frac"] = fraction
        self.canvas.update()
        self._save_state(i18n.tr("改标注文字"))

    def _edit_connection_label(self, bi, key):
        """连接点标注：文字显示在点旁，可拖动位置；设备点与电缆↔电缆点共用入口。"""
        if not (0 <= bi < len(self.canvas.bundles)):
            return
        target = self.canvas.connection_target(self.canvas.bundles[bi], key)
        if not isinstance(target, dict):
            return
        text, ok = self._ask_multiline_text(
            "连接点标注", "标注文字（留空即隐藏）:", str(target.get("label") or ""))
        if not ok:
            return
        target["label"] = str(text or "").strip()
        self.canvas.update()
        self._save_state(i18n.tr("改连接点标注"))

    def _choose_merge_designation(self, names):
        """合并两段线号不同：弹窗让用户选择保留哪个（与原理图并线一致）。

        返回用户选中的线号；点“取消”返回 None（调用方放弃本次合并）。
        """
        names = [str(n or "").strip() for n in (names or [])]
        names = [n for n in names if n]
        if not names:
            return ""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(i18n.tr("合并电缆：线号不同"))
        box.setText(i18n.trf(
            "参与合并的电缆线号不同，合并后只能保留一个。\n\n"
            "可选线号：{names}\n\n请选择合并后保留的线号：",
            names=" / ".join(names)))
        buttons = {}
        first = None
        for n in names:
            btn = box.addButton(i18n.trf("保留 {des}", des=n),
                                QMessageBox.ButtonRole.AcceptRole)
            buttons[btn] = n
            if first is None:
                first = btn
        box.addButton(i18n.tr("取消"), QMessageBox.ButtonRole.RejectRole)
        if first is not None:
            box.setDefaultButton(first)
        box.exec()
        return buttons.get(box.clickedButton())

    def _on_bundles_changed(self):
        self._update_content_extent()
        self._compute_wire_path()
        self._populate_wire_list()
        self._update_hint()
        self._save_state()

    # ---------- 图框 / 提示 ----------
    def reload_frame_contents(self):
        """外部（图框设置）改了各页图框内容后：只同步 frame 字段并重绘当前页。"""
        frames = {}
        try:
            data = json.loads(self.db.get_setting(STATE_KEY) or "{}")
        except (TypeError, ValueError):
            data = {}
        for h in (data.get("harnesses") if isinstance(data, dict) else None) or []:
            if isinstance(h, dict):
                frames[str(h.get("id") or "")] = h.get("frame") or {}
        for entry in self._doc.get("harnesses") or []:
            hid = str(entry.get("id") or "")
            if hid in frames:
                entry["frame"] = self._clean_frame(frames[hid])
        self._apply_frame_cfg()

    def _apply_frame_cfg(self):
        """刷新当前线束图的尺寸和内容。"""
        entry = self._active_harness() or {}
        cfg = self._frame_cfg_for_entry(entry)
        self.canvas.set_frame_cfg(cfg)
        self._sync_frame_size_controls()
        self._update_content_extent()
        self.view.sync_canvas()
        self._update_hint()

    def _update_hint(self):
        if self.canvas.interaction == "draw" and self.btn_polyline.isChecked():
            self.lbl_hint.setText(i18n.tr(
                "连续折线：点击添加拐点，接到插头或导线时完成"))
        elif self.canvas.interaction == "draw":
            self.lbl_hint.setText(i18n.tr(
                "电缆绘制：左键落点（点插头卡片任意位置即连到该插头中心），"
                "双击完成，按住右键拖动可平移"))
        elif self.canvas.interaction == "text":
            self.lbl_hint.setText(i18n.tr(
                "文字模式：在图纸中单击放置文字（双击文字可编辑，拖动可移动）"))
        else:
            segs = [self.canvas.bundle_segments(b) for b in self.canvas.bundles]
            unset = sum(1 for rows in segs for _sub, _mid, length in rows
                        if length is None)
            text = i18n.trf("已放置 {n} 个插头 · {m} 条电缆 · {s} 段",
                            n=len(self._cards), m=len(self.canvas.bundles),
                            s=sum(len(rows) for rows in segs))
            if unset:
                text += i18n.trf(" · {k} 段未标长度", k=unset)
            _bi, bundle = self._selected_cable()
            if bundle is not None:
                total = self._cable_total_length(bundle)
                text += i18n.trf(" · 当前电缆总长 {t}",
                                 t=(i18n.tr("待补") if total is None
                                    else f"{total:g} mm"))
            if self.canvas.interaction == "none":
                text = i18n.tr("选择模式：可拖动连接点") + " · " + text
            self.lbl_hint.setText(text)

    def keyPressEvent(self, event):
        """窗口级 Delete / Esc：即使焦点不在画布也能删除或退出选择。"""
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            # 33：文字与其余选中对象一次删完，不再删了文字就跳过电缆/卡片
            did = False
            if self.canvas._selected_text:
                did = self.canvas.delete_selected_text() or did
            if self.canvas.delete_selection():
                did = True
            if did:
                event.accept()
                return
        # 23：焦点在列表/面板时，Esc 也要能退出画布选择（绘制中仍交给画布）
        if event.key() == Qt.Key.Key_Escape \
                and self.canvas.interaction == "text":
            # 29：文字模式在任何焦点下按 ESC 都退回选择，并清掉未完成状态
            self.canvas.set_interaction("none")
            self._on_mode_exited()
            event.accept()
            return
        if (event.key() == Qt.Key.Key_Escape
                and self.canvas.interaction == "none"
                and self.canvas.has_selection()):
            self.canvas.clear_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self._save_state()
        super().closeEvent(event)
