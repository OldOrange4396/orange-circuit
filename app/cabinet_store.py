"""柜内布局 / 柜位孔图的数据层与几何工具（独立模块，不改 harness_window）。

坐标约定
--------
每块板面的原点都是**板左下角**，X 向右、Y 向上，单位统一为 mm。
Qt 场景的 Y 轴向下，界面层负责 `scene_y = 板高 - y - 高度` 的换算，
数据层只保存以左下角为原点的 mm 坐标。
"""
import json
import math
import time

from .cad_tools import circumcircle

PENDING_AUX_FACE = "aux_pending"
DEFAULT_PANEL_T = 5.0

# 六个面；布局图与孔位图使用同一套键
FACES = [
    ("front", "主（正面）"),
    ("back", "背"),
    ("left", "左"),
    ("right", "右"),
    ("top", "俯"),
    ("bottom", "仰"),
]
FACE_NAMES = dict(FACES)

HOLE_KINDS = [
    ("rect", "矩形孔"),
    ("circle", "圆孔"),
    ("slot", "腰形孔"),
    ("line", "刻线"),
    ("cross", "中心十字"),
    ("custom", "自定义孔"),
    ("imported", "导入孔"),
]
HOLE_KIND_NAMES = dict(HOLE_KINDS)

# 非切除类图元：只做示意标记，不参与“孔重叠 / 边距 / 超出”校验
MARKER_KINDS = ("line", "cross", "text")

# 柜壳开门方式（示意级）
DOOR_MODES = [
    ("none", "无门 / 敞开"),
    ("double", "双开门（对开）"),
    ("double_same", "双开门（同侧开）"),
    ("cover", "正面盖板（四角螺丝）"),
    ("left", "左开门"),
    ("right", "右开门"),
]
DOOR_MODE_NAMES = dict(DOOR_MODES)

# 可选边框（可打孔的载体）：四边任选
FRAME_FACES = [
    ("frame_left", "左边框"),
    ("frame_right", "右边框"),
    ("frame_top", "上边框"),
    ("frame_bottom", "下边框"),
]
FRAME_FACE_NAMES = dict(FRAME_FACES)

# 双开门（对开）时，正面拆成「主左 / 主右」两个独立孔面
DOOR_FACES = [
    ("front_left", "主左（正面左门）"),
    ("front_right", "主右（正面右门）"),
]
DOOR_FACE_NAMES = dict(DOOR_FACES)

ALL_FACE_NAMES = dict(FACES)
ALL_FACE_NAMES.update(FRAME_FACE_NAMES)
ALL_FACE_NAMES.update(DOOR_FACE_NAMES)

# 展开图视角约定：朝上的面按俯视画，朝下的面按仰视画（仰视图相对俯视图上下翻转）
FACE_VIEW_NOTES = {
    "front": "正视（从前往后看）",
    "back": "后视（从后往前看）",
    "left": "左视（从左侧看）",
    "right": "右视（从右侧看）",
    "top": "俯视（从上往下看）",
    "bottom": "仰视（从下往上看，上下翻转）",
    "frame_left": "左边框（正视）",
    "frame_right": "右边框（正视）",
    "frame_top": "上边框（正视）",
    "frame_bottom": "下边框（正视）",
    "front_left": "主左视图（正面左门）",
    "front_right": "主右视图（正面右门）",
}


def face_view_note(face):
    return FACE_VIEW_NOTES.get(face, "")


# 预留扩展点（不暴露界面按钮）：未来可由设备/零部件提供“孔模板”，
# 在放置时调用 expand() 生成初始孔参数。当前版本不实现设备自带开孔模板。
class HoleTemplateExtension:
    """孔模板扩展点；expand 返回 [] 表示暂无模板。"""

    @staticmethod
    def expand(device, face, board_w, board_h):
        return []


_TABLES = """
CREATE TABLE IF NOT EXISTS cabinet_faces(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cabinet_id INTEGER NOT NULL,
    face TEXT NOT NULL,
    has_panel INTEGER NOT NULL DEFAULT 0,
    panel_w REAL NOT NULL DEFAULT 0,
    panel_h REAL NOT NULL DEFAULT 0,
    panel_t REAL NOT NULL DEFAULT 5.0,
    door_w REAL NOT NULL DEFAULT 0,
    door_h REAL NOT NULL DEFAULT 0,
    door_t REAL NOT NULL DEFAULT 0,
    UNIQUE(cabinet_id, face)
);
CREATE TABLE IF NOT EXISTS cabinet_layout_items(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cabinet_id INTEGER NOT NULL,
    face TEXT NOT NULL,
    device_id INTEGER NOT NULL,
    x REAL NOT NULL DEFAULT 0,
    y REAL NOT NULL DEFAULT 0,
    rotation REAL NOT NULL DEFAULT 0,
    z INTEGER NOT NULL DEFAULT 0,
    scale REAL NOT NULL DEFAULT 1,
    quantity INTEGER NOT NULL DEFAULT 1,
    single_w REAL NOT NULL DEFAULT 0,
    single_h REAL NOT NULL DEFAULT 0,
    label TEXT NOT NULL DEFAULT '',
    name_style TEXT NOT NULL DEFAULT '',
    mirror_x INTEGER NOT NULL DEFAULT 0,
    mirror_y INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS cabinet_layout_dims(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cabinet_id INTEGER NOT NULL,
    face TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'linear',
    axis TEXT NOT NULL DEFAULT '',
    a TEXT NOT NULL DEFAULT '',
    b TEXT NOT NULL DEFAULT '',
    offset TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cabinet_meta(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cabinet_holes(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cabinet_id INTEGER NOT NULL,
    face TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'rect',
    x REAL NOT NULL DEFAULT 0,
    y REAL NOT NULL DEFAULT 0,
    w REAL NOT NULL DEFAULT 0,
    h REAL NOT NULL DEFAULT 0,
    r REAL NOT NULL DEFAULT 0,
    d REAL NOT NULL DEFAULT 0,
    rotation REAL NOT NULL DEFAULT 0,
    scale REAL NOT NULL DEFAULT 1,
    points TEXT NOT NULL DEFAULT '',
    dims TEXT NOT NULL DEFAULT '',
    locked INTEGER NOT NULL DEFAULT 0,
    label TEXT NOT NULL DEFAULT '',
    dimension_label TEXT,
    name_style TEXT NOT NULL DEFAULT '',
    part_item_id INTEGER NOT NULL DEFAULT 0,
    part_id INTEGER NOT NULL DEFAULT 0,
    list_order INTEGER
);
CREATE TABLE IF NOT EXISTS cabinet_shell(
    cabinet_id INTEGER PRIMARY KEY,
    door_mode TEXT NOT NULL DEFAULT 'none',
    door_thickness REAL NOT NULL DEFAULT 2,
    door_gap REAL NOT NULL DEFAULT 3,
    door_open REAL NOT NULL DEFAULT 0,
    base_on INTEGER NOT NULL DEFAULT 0,
    base_w REAL NOT NULL DEFAULT 0,
    base_h REAL NOT NULL DEFAULT 0,
    base_d REAL NOT NULL DEFAULT 0,
    frame_on INTEGER NOT NULL DEFAULT 0,
    frame_w REAL NOT NULL DEFAULT 40,
    frame_r REAL NOT NULL DEFAULT 0,
    frame_sides TEXT NOT NULL DEFAULT 'left,right',
    door_frame REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS cabinet_labels(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cabinet_id INTEGER NOT NULL,
    face TEXT NOT NULL DEFAULT 'front',
    x REAL NOT NULL DEFAULT 0,
    y REAL NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    bubble_dx REAL NOT NULL DEFAULT 40,
    bubble_dy REAL NOT NULL DEFAULT 40
);
CREATE TABLE IF NOT EXISTS cabinet_custom_shapes(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    w REAL NOT NULL DEFAULT 0,
    h REAL NOT NULL DEFAULT 0,
    points TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'custom',
    dims TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cabinet_dims(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cabinet_id INTEGER NOT NULL,
    face TEXT NOT NULL,
    hole_id INTEGER NOT NULL,
    hole_anchor TEXT NOT NULL DEFAULT 'center_x',
    ref_type TEXT NOT NULL DEFAULT 'face',
    ref_hole_id INTEGER,
    ref_anchor TEXT NOT NULL DEFAULT 'face_left',
    axis TEXT NOT NULL DEFAULT 'x',
    direction INTEGER NOT NULL DEFAULT 1,
    value REAL NOT NULL DEFAULT 0,
    offset TEXT NOT NULL DEFAULT '',
    style TEXT NOT NULL DEFAULT '',
    pt_a TEXT NOT NULL DEFAULT '',
    pt_b TEXT NOT NULL DEFAULT ''
);
"""

SHELL_DEFAULTS = {
    "door_mode": "none",
    "door_thickness": 2.0,
    "door_gap": 3.0,
    "door_open": 30.0,
    "base_on": 0,
    "base_w": 0.0,
    "base_h": 0.0,
    "base_d": 0.0,
    "frame_on": 0,
    "frame_w": 40.0,
    "frame_r": 0.0,
    "frame_sides": "left,right",
    "door_frame": 0.0,
}


# ---------- 纯几何计算（便于离屏测试） ----------
def cabinet_dims(cabinet):
    """返回 (W, H, D)；旧工程未填尺寸时按 0 返回，由界面提示用户填写。"""
    cab = cabinet or {}
    return (float(cab.get("w") or 0), float(cab.get("h") or 0),
            float(cab.get("d") or 0))


def door_frame_width(shell):
    """柜门边框宽度（mm）；无门时边框不生效，返回 0。"""
    sh = shell or {}
    if (sh.get("door_mode") or "none") in ("none", ""):
        return 0.0
    return max(0.0, float(sh.get("door_frame") or 0))


def face_hole_size(cabinet, face, conf=None, shell=None):
    """孔位图板面尺寸：正面=门板（默认柜体 W×H），背=W×H，左右=深×高，上下=宽×深。

    边框面（frame_left / frame_right / frame_top / frame_bottom）需要传入柜壳配置，
    按边框宽度 frame_w 推导：左右边框 = frame_w × H，上下边框 = W × frame_w。
    门板面（front / front_left / front_right）始终按整扇门尺寸绘制；柜门边框是
    独立的固定框，只在画布/导出里用斜线填充表示不放孔，不缩小板面尺寸。
    """
    w, h, d = cabinet_dims(cabinet)
    conf = conf or {}
    if face in FRAME_FACE_NAMES:
        sh = shell or {}
        fw = float(sh.get("frame_w") or 0)
        if face in ("frame_left", "frame_right"):
            return (fw, h)
        return (w, fw)
    if face in DOOR_FACE_NAMES:
        # 双开门单个门扇：宽 = (W - 门缝) / 2（两扇 + 门缝仍等于 W），
        # 高保持整扇门高 H —— 门缝只表示两扇之间那条缝，不缩门扇本身。
        gap = float((shell or {}).get("door_gap") or 0)
        return (max(1.0, (w - gap) / 2.0), max(1.0, h))
    if face == "front":
        return (max(1.0, float(conf.get("door_w") or w)),
                max(1.0, float(conf.get("door_h") or h)))
    if face == "back":
        return (w, h)
    if face in ("left", "right"):
        return (d, h)
    if face in ("top", "bottom"):
        return (w, d)
    return (w, h)


def panel_thickness(conf):
    """安装板厚度（mm）；旧记录中的 0 按默认 5 mm 解释。"""
    try:
        value = float((conf or {}).get("panel_t") or DEFAULT_PANEL_T)
    except (TypeError, ValueError):
        value = DEFAULT_PANEL_T
    return value if value > 0 else DEFAULT_PANEL_T


def face_layout_size(cabinet, face, conf):
    """柜内布局板面尺寸；该面未勾选安装板或尺寸未填时返回 None。"""
    conf = conf or {}
    if not conf.get("has_panel"):
        return None
    pw, ph = float(conf.get("panel_w") or 0), float(conf.get("panel_h") or 0)
    if pw <= 0 or ph <= 0:
        return None
    return (pw, ph)


def render_size(pix_w, pix_h, box_w, box_h):
    """把源图按宽高盒等比缩放（KeepAspectRatio，不拉伸）后的实际渲染尺寸。"""
    pix_w, pix_h = float(pix_w or 0), float(pix_h or 0)
    box_w, box_h = float(box_w or 0), float(box_h or 0)
    if pix_w <= 0 or pix_h <= 0 or box_w <= 0 or box_h <= 0:
        return (0.0, 0.0)
    scale = min(box_w / pix_w, box_h / pix_h)
    return (pix_w * scale, pix_h * scale)


def terminal_total_width(quantity, single_w):
    """端子排总长 = 数量 × 单节宽度（mm）。"""
    return max(0, int(quantity or 0)) * float(single_w or 0)


# 图库「固定端子.stp」沿导轨宽、跨导轨高及总深（mm）。
FIXTERM_W = 10.0
FIXTERM_H = 45.4
FIXTERM_D = 34.986


def rotated_size(w, h, rotation):
    """旋转后的轴对齐包围盒尺寸（支持任意角度）。"""
    rot = float(rotation or 0) % 360.0
    w, h = float(w), float(h)
    if abs(rot) < 1e-9 or abs(rot - 180.0) < 1e-9:
        return (w, h)
    if abs(rot - 90.0) < 1e-9 or abs(rot - 270.0) < 1e-9:
        return (h, w)
    rad = math.radians(rot)
    c, s = abs(math.cos(rad)), abs(math.sin(rad))
    return (w * c + h * s, w * s + h * c)


def hole_bbox(hole):
    """孔的轴对齐包围盒 (x, y, w, h)，以板左下角为原点、mm 为单位。"""
    kind = hole.get("kind") or "rect"
    x, y = float(hole.get("x") or 0), float(hole.get("y") or 0)
    if kind == "line":
        # 刻线：x,y 为包围盒左下角，w/h 为包围盒宽高（由两端点推导）
        return (x, y, float(hole.get("w") or 0), float(hole.get("h") or 0))
    if kind == "cross":
        size = float(hole.get("d") or 0)
        return (x, y, size, size)
    if kind == "circle":
        dia = float(hole.get("d") or 0)
        w = h = dia
    elif kind == "slot":
        w, h = float(hole.get("w") or 0), float(hole.get("h") or 0)
    elif kind in ("custom", "imported"):
        w = float(hole.get("w") or 0) * float(hole.get("scale") or 1)
        h = float(hole.get("h") or 0) * float(hole.get("scale") or 1)
        if kind == "imported" and float(hole.get("rotation") or 0) % 90:
            xs, ys = zip(*(p for ring in placed_hole_contours(hole) for p in ring))
            left, bottom = min(xs), min(ys)
            return left, bottom, max(xs) - left, max(ys) - bottom
    else:
        w, h = float(hole.get("w") or 0), float(hole.get("h") or 0)
    bw, bh = rotated_size(w, h, hole.get("rotation"))
    # 旋转以包围盒中心为基准
    cx, cy = x + w / 2.0, y + h / 2.0
    return (cx - bw / 2.0, cy - bh / 2.0, bw, bh)


def hole_dimension_text(hole):
    """孔径 / 尺寸标注文本；随孔参数变化。"""
    kind = hole.get("kind") or "rect"
    if kind == "line":
        pts = hole.get("points") or []
        try:
            if isinstance(pts, str):
                pts = json.loads(pts)
        except (json.JSONDecodeError, TypeError):
            pts = []
        if len(pts) >= 2:
            length = ((float(pts[1][0]) - float(pts[0][0])) ** 2 +
                      (float(pts[1][1]) - float(pts[0][1])) ** 2) ** 0.5
        else:
            length = (float(hole.get("w") or 0) ** 2 +
                      float(hole.get("h") or 0) ** 2) ** 0.5
        return "刻线 L=%.1f" % length
    if kind == "cross":
        return "十字 %.1f" % float(hole.get("d") or 0)
    if kind == "circle":
        return "φ%.1f" % float(hole.get("d") or 0)
    if kind == "slot":
        return "%.1f×%.1f" % (float(hole.get("w") or 0), float(hole.get("h") or 0))
    if kind == "imported":
        scale = float(hole.get("scale") or 1)
        sizes = [f"{float(hole.get(key) or 0) * scale:.6f}".rstrip("0").rstrip(".")
                 for key in ("w", "h")]
        return "DXF " + "×".join(sizes)
    if kind == "custom":
        return "DXF %.1f×%.1f" % (float(hole.get("w") or 0), float(hole.get("h") or 0))
    r = float(hole.get("r") or 0)
    base = "%.1f×%.1f" % (float(hole.get("w") or 0), float(hole.get("h") or 0))
    return base + (" R%.1f" % r if r > 0 else "")


def hole_contours(points):
    """读取旧版单轮廓点列或同一个孔内的多个闭合轮廓。"""
    if isinstance(points, str):
        try:
            points = json.loads(points)
        except (ValueError, TypeError):
            return []
    rings = (points.get("contours") or []) if isinstance(points, dict) else [points]
    return [ring for ring in rings if isinstance(ring, (list, tuple)) and len(ring) >= 3]


def normalize_hole_contours(rings):
    """返回所有轮廓共用的左下角、宽高和局部坐标。"""
    if not rings:
        return 0.0, 0.0, 0.0, 0.0, []
    xs, ys = zip(*(point for ring in rings for point in ring))
    x, y = min(xs), min(ys)
    normalized = [[[px - x, py - y] for px, py in ring] for ring in rings]
    return (x, y, max(xs) - x, max(ys) - y,
            normalized[0] if len(normalized) == 1 else {"contours": normalized})


def hole_local_to_board(hole):
    """返回从孔的原始局部坐标到板面坐标的变换。"""
    w, h = float(hole.get("w") or 0), float(hole.get("h") or 0)
    scale = float(hole.get("scale") or 1)
    cx = float(hole.get("x") or 0) + w * scale / 2
    cy = float(hole.get("y") or 0) + h * scale / 2
    angle = math.radians(float(hole.get("rotation") or 0))
    c, s = math.cos(angle), math.sin(angle)
    def point(px, py):
        dx, dy = (float(px) - w / 2) * scale, (float(py) - h / 2) * scale
        return (cx + dx * c - dy * s, cy + dx * s + dy * c)
    return point


def placed_hole_contours(hole):
    """按一个孔的共同原点及旋转中心，把闭合轮廓转到板面坐标。"""
    w, h = float(hole.get("w") or 0), float(hole.get("h") or 0)
    rings = hole_contours(hole.get("points")) or [[(0, 0), (w, 0), (w, h), (0, h)]]
    point = hole_local_to_board(hole)
    return [[point(px, py) for px, py in ring] for ring in rings]


def _contour_arcs(vertices):
    """识别闭合轮廓内的连续同圆采样段，返回圆心和弧内的采样点下标。"""
    centers = []
    interior = set()
    count = len(vertices)
    loop = vertices + vertices[:3]
    for i in range(count if count >= 4 else 0):
        a, b, c, d = loop[i:i + 4]
        fit = circumcircle(a, b, d)
        if fit is None:
            continue
        cx, cy, radius = fit
        if abs(math.hypot(c[0] - cx, c[1] - cy) - radius) > max(radius * 1e-9, 1e-7):
            continue
        angles = [math.atan2(y - cy, x - cx) for x, y in (a, b, c, d)]
        steps = [(end - start + math.pi) % math.tau - math.pi
                 for start, end in zip(angles, angles[1:])]
        if not (all(1e-7 < step <= math.pi / 12 for step in steps)
                or all(-math.pi / 12 <= step < -1e-7 for step in steps)):
            continue
        # 两段圆弧间的长直边也可能碰巧与附近采样点共圆。
        if max(map(abs, steps)) > abs(sum(steps)) * 0.75:
            continue
        interior.update(((i + 1) % count, (i + 2) % count))
        center = cx, cy
        if not any(math.dist(center, other) <= max(radius * 1e-7, 1e-6)
                   for other in centers):
            centers.append(center)
    return centers, interior


def contour_dimension_points(points):
    """从已保存的闭合轮廓恢复圆、圆弧的圆心和转角，兼容旧 DXF 孔模板。"""
    for ring in hole_contours(points):
        vertices = []
        for x, y in ring:
            point = float(x), float(y)
            if not vertices or math.dist(point, vertices[-1]) > 1e-7:
                vertices.append(point)
        if len(vertices) > 1 and math.dist(vertices[0], vertices[-1]) <= 1e-7:
            vertices.pop()
        if len(vertices) < 3:
            continue

        if len(vertices) >= 24:
            xs, ys = zip(*vertices)
            cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
            radius = (max(xs) - min(xs)) / 2
            if radius > 1e-7 and all(
                    abs(math.hypot(x - cx, y - cy) - radius) <= max(radius * 1e-5, 1e-6)
                    for x, y in vertices):
                angles = sorted(math.atan2(y - cy, x - cx) for x, y in vertices)
                gaps = (b - a for a, b in zip(angles, angles[1:] + [angles[0] + math.tau]))
                if max(gaps) < math.pi / 4:
                    yield "center", (cx, cy)
                    continue

        centers, arc_interior = _contour_arcs(vertices)
        for center in centers:
            yield "center", center
        turns = []
        for prev, point, nxt in zip(vertices[-1:] + vertices[:-1], vertices,
                                    vertices[1:] + vertices[:1]):
            ux, uy = point[0] - prev[0], point[1] - prev[1]
            vx, vy = nxt[0] - point[0], nxt[1] - point[1]
            turns.append(abs(math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)))
        bend = math.radians(5)
        for i, angle in enumerate(turns):
            if angle < 1e-6 or i in arc_interior:
                continue
            # DXF 弧线的采样点通常是一串小转角；独立的小转角仍可作为直边交点。
            if angle < bend and any(1e-6 <= near < bend for near in
                                    (turns[i - 1], turns[(i + 1) % len(turns)])):
                continue
            yield "edge", vertices[i]


def hole_edge_margin(hole, board_w, board_h):
    """孔到板边的最小距离（mm）。"""
    x, y, w, h = hole_bbox(hole)
    return min(x, y, board_w - (x + w), board_h - (y + h))


def hole_spacing(h1, h2):
    """两孔之间的净间距（mm）；不共轴（无重叠投影）时返回 None。"""
    a = hole_bbox(h1)
    b = hole_bbox(h2)
    # x 方向：Y 投影重叠时取水平净距
    if a[1] < b[1] + b[3] and b[1] < a[1] + a[3]:
        if b[0] >= a[0] + a[2]:
            return b[0] - (a[0] + a[2])
        if a[0] >= b[0] + b[2]:
            return a[0] - (b[0] + b[2])
    # y 方向：X 投影重叠时取竖向净距
    if a[0] < b[0] + b[2] and b[0] < a[0] + a[2]:
        if b[1] >= a[1] + a[3]:
            return b[1] - (a[1] + a[3])
        if a[1] >= b[1] + b[3]:
            return a[1] - (b[1] + b[3])
    return None


def slot_arc_centers(hole):
    """腰孔两段圆弧的圆心坐标（考虑旋转）；非腰孔返回 []。"""
    if (hole.get("kind") or "rect") != "slot":
        return []
    w = float(hole.get("w") or 0)
    h = float(hole.get("h") or 0)
    if w <= 0 or h <= 0:
        return []
    x, y = float(hole.get("x") or 0), float(hole.get("y") or 0)
    cx, cy = x + w / 2.0, y + h / 2.0
    r = min(w, h) / 2.0
    if w >= h:
        local = [(-(w / 2.0 - r), 0.0), (w / 2.0 - r, 0.0)]
    else:
        local = [(0.0, -(h / 2.0 - r)), (0.0, h / 2.0 - r)]
    rad = math.radians(float(hole.get("rotation") or 0))
    co, si = math.cos(rad), math.sin(rad)
    out = []
    for dx, dy in local:
        out.append((cx + dx * co - dy * si, cy + dx * si + dy * co))
    return out


def hole_anchor_coord(hole, axis, anchor):
    """孔在指定轴上的锚点坐标。

    x → left/center_x/right/c1/c2；y → bottom/center_y/top/c1/c2。
    其中 c1/c2 是腰孔两段圆弧的圆心。
    """
    if isinstance(anchor, str) and "|" in anchor:
        x_anchor, y_anchor = anchor.split("|", 1)
        anchor = x_anchor if axis == "x" else y_anchor
    if isinstance(anchor, str) and anchor.startswith("point:"):
        try:
            px, py = map(float, anchor[6:].split(","))
            point = hole_local_to_board(hole)(px, py)
            return point[0 if axis == "x" else 1]
        except ValueError:
            pass
    x, y, w, h = hole_bbox(hole)
    centers = slot_arc_centers(hole)
    if axis == "x":
        table = {"left": x, "center_x": x + w / 2.0, "right": x + w}
        if centers:
            table["c1"], table["c2"] = centers[0][0], centers[1][0]
        return table.get(anchor, x + w / 2.0)
    table = {"bottom": y, "center_y": y + h / 2.0, "top": y + h}
    if centers:
        table["c1"], table["c2"] = centers[0][1], centers[1][1]
    return table.get(anchor, y + h / 2.0)


def face_anchor_coord(axis, anchor, board_w, board_h):
    """柜面边缘在指定轴上的坐标。"""
    if axis == "x":
        return 0.0 if anchor == "face_left" else float(board_w)
    return 0.0 if anchor == "face_bottom" else float(board_h)


def hole_anchor_point(hole, x_anchor, y_anchor):
    """孔上某个边中点 / 中心 / 腰孔圆弧圆心的坐标（画标注线用）。"""
    centers = slot_arc_centers(hole)
    for name in (x_anchor, y_anchor):
        if name in ("c1", "c2") and centers:
            return centers[0 if name == "c1" else 1]
    x, y, w, h = hole_bbox(hole)
    px = {"left": x, "center_x": x + w / 2.0, "right": x + w}[x_anchor]
    py = {"bottom": y, "center_y": y + h / 2.0, "top": y + h}[y_anchor]
    return (px, py)


def nearest_hole_anchor(hole, px, py):
    """离给定点最近的孔锚点（X/Y 各取一档）。"""
    x, y, w, h = hole_bbox(hole)
    ax = min((("left", x), ("center_x", x + w / 2.0), ("right", x + w)),
             key=lambda kv: abs(kv[1] - px))[0]
    ay = min((("bottom", y), ("center_y", y + h / 2.0), ("top", y + h)),
             key=lambda kv: abs(kv[1] - py))[0]
    return ax, ay


def validate_holes(holes, board_w, board_h, min_margin=10.0):
    """返回 (messages, bad_ids)；重叠 / 边距过小 / 超出板面 均只提示不阻断。"""
    messages, bad = [], set()
    bounds = [(i, hole_bbox(h)) for i, h in enumerate(holes)
              if (h.get("kind") or "rect") not in MARKER_KINDS]
    for i, (x, y, w, bh) in bounds:
        if w <= 0 or bh <= 0:
            continue
        if x < -1e-6 or y < -1e-6 or x + w > board_w + 1e-6 or y + bh > board_h + 1e-6:
            messages.append("孔 %d 超出板面" % (i + 1))
            bad.add(holes[i].get("id"))
        elif min(x, y, board_w - x - w, board_h - y - bh) < min_margin:
            messages.append("孔 %d 到板边距离小于 %.0fmm" % (i + 1, min_margin))
            bad.add(holes[i].get("id"))
    for index, (i, a) in enumerate(bounds):
        for j, b in bounds[index + 1:]:
            ox = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
            oy = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
            if ox > 1e-6 and oy > 1e-6:
                messages.append("孔 %d 与孔 %d 重叠" % (i + 1, j + 1))
                bad.add(holes[i].get("id"))
                bad.add(holes[j].get("id"))
    return messages, bad


class CabinetStore:
    """柜体六面配置、柜内布局项、孔位图的读写（全部随工程 SQLite 保存）。"""

    def __init__(self, db):
        self.db = db
        self.db.conn.executescript(_TABLES)
        self.db.conn.commit()
        self._ensure_columns()
        # 自定义孔模板改为程序级（跨项目共享）：建在通用库 glib 中，
        # 并把项目里已有的旧模板迁移过去（只增不删，避免丢数据）。
        try:
            self.db.conn.executescript("""
            CREATE TABLE IF NOT EXISTS glib.cabinet_custom_shapes(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                w REAL NOT NULL DEFAULT 0,
                h REAL NOT NULL DEFAULT 0,
                points TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'custom',
                dims TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT ''
            );
            INSERT OR IGNORE INTO glib.cabinet_custom_shapes(
                name, w, h, points, kind, dims, created_at)
            SELECT name, w, h, points, 'custom', '', created_at
            FROM main.cabinet_custom_shapes;
            """)
            self.db.conn.commit()
        except Exception:
            self.db.conn.rollback()
        self._ensure_columns()
        self._purge_legacy_door_panels()
        with self.db.conn:
            self.db._purge_cabinet_part_refs()

    def _ensure_columns(self):
        """旧库升级：孔位增加标注列，自定义孔模板增加分类 / 标注列。"""
        specs = {
            "cabinet_holes": [
                ("list_order", "INTEGER"),
                ("dimension_label", "TEXT"),
                ("name_style", "TEXT NOT NULL DEFAULT ''"),
                ("dims", "TEXT NOT NULL DEFAULT ''"),
                ("locked", "INTEGER NOT NULL DEFAULT 0"),
                ("part_item_id", "INTEGER NOT NULL DEFAULT 0"),
                # 孔与「柜内零件」的关联：part_id = project_parts.id。
                # 新规则只允许关联未放置零件（红色），这类零件没有布局项，
                # 因此不能再以 cabinet_layout_items.id 作为关联键。
                ("part_id", "INTEGER NOT NULL DEFAULT 0")],
            "cabinet_custom_shapes": [
                ("kind", "TEXT NOT NULL DEFAULT 'custom'"),
                ("dims", "TEXT NOT NULL DEFAULT ''")],
            "cabinet_dims": [("offset", "TEXT NOT NULL DEFAULT ''"),
                             ("style", "TEXT NOT NULL DEFAULT ''"),
                             ("pt_a", "TEXT NOT NULL DEFAULT ''"),
                             ("pt_b", "TEXT NOT NULL DEFAULT ''")],
            "cabinet_shell": [("frame_r", "REAL NOT NULL DEFAULT 0"),
                              ("door_frame", "REAL NOT NULL DEFAULT 0")],
            "cabinet_layout_items": [
                ("name_style", "TEXT NOT NULL DEFAULT ''"),
                ("kind", "TEXT NOT NULL DEFAULT 'device'"),
                ("z", "INTEGER NOT NULL DEFAULT 0"),
                ("length", "REAL NOT NULL DEFAULT 0"),
                ("width", "REAL NOT NULL DEFAULT 0"),
                ("points", "TEXT NOT NULL DEFAULT ''"),
                ("dims", "TEXT NOT NULL DEFAULT ''"),
                ("part_id", "INTEGER NOT NULL DEFAULT 0"),
                ("locked", "INTEGER NOT NULL DEFAULT 0"),
                ("mirror_x", "INTEGER NOT NULL DEFAULT 0"),
                ("mirror_y", "INTEGER NOT NULL DEFAULT 0")],
        }
        for table, cols in specs.items():
            try:
                have = [r["name"] for r in self.db.conn.execute(
                    "PRAGMA table_info(%s)" % table)]
            except Exception:
                continue
            for name, decl in cols:
                if name not in have:
                    self.db.conn.execute(
                        "ALTER TABLE %s ADD COLUMN %s %s" % (table, name, decl))
        try:
            have = [r["name"] for r in self.db.conn.execute(
                "PRAGMA glib.table_info(cabinet_custom_shapes)")]
            for name, decl in specs["cabinet_custom_shapes"]:
                if name not in have:
                    self.db.conn.execute(
                        "ALTER TABLE glib.cabinet_custom_shapes "
                        "ADD COLUMN %s %s" % (name, decl))
        except Exception:
            pass
        # 旧的 part_item_id（布局项 id）迁移成 part_id（项目零件 id）。
        # 只补空值，已有 part_id 的记录不动，重复打开工程也不会覆盖新关联。
        try:
            self.db.conn.execute(
                "UPDATE cabinet_holes SET part_id = ("
                "  SELECT i.part_id FROM cabinet_layout_items i"
                "  WHERE i.id = cabinet_holes.part_item_id) "
                "WHERE part_id = 0 AND part_item_id > 0")
        except Exception:
            pass
        self.db.conn.commit()

    def _purge_legacy_door_panels(self):
        """一次性清掉门面上的旧占位安装板（100×100）。

        旧版本曾在「主（正面）」留下 panel 100×100 的默认记录，三维预览里表现为
        门板上多出的一个方块（用户从未设置过）。门面安装板现在对应柜内布局的
        「门后 / 左门 / 右门」，只有用户真正填写宽高后才应出现，这里按标记只跑一次。
        """
        try:
            row = self.db.conn.execute(
                "SELECT value FROM cabinet_meta WHERE key='door_panel_purge_v1'"
            ).fetchone()
            if row is not None:
                return
            self.db.conn.execute(
                "UPDATE cabinet_faces SET has_panel=0, panel_w=0, panel_h=0 "
                "WHERE face IN ('front','front_left','front_right') "
                "AND has_panel=1 AND panel_w=100 AND panel_h=100")
            self.db.conn.execute(
                "INSERT OR REPLACE INTO cabinet_meta(key, value) "
                "VALUES('door_panel_purge_v1', '1')")
            self.db.conn.commit()
        except Exception:
            self.db.conn.rollback()

    # ----- 柜体尺寸 -----
    def cabinet(self, cabinet_id):
        return self.db.get_cabinet(cabinet_id)

    def set_cabinet_size(self, cabinet_id, w, h, d):
        self.db.update_cabinet_size(cabinet_id, w=w, h=h, d=d)

    # ----- 六面配置 -----
    def face_config(self, cabinet_id, face):
        row = self.db.conn.execute(
            "SELECT * FROM cabinet_faces WHERE cabinet_id=? AND face=?",
            (cabinet_id, face)).fetchone()
        base = {"cabinet_id": cabinet_id, "face": face, "has_panel": 0,
                "panel_w": 0, "panel_h": 0, "panel_t": DEFAULT_PANEL_T,
                "door_w": 0, "door_h": 0, "door_t": 0}
        if row is not None:
            base.update(dict(row))
        base["has_panel"] = bool(base.get("has_panel"))
        return base

    def save_face_config(self, cabinet_id, face, **fields):
        cur = self.face_config(cabinet_id, face)
        vals = {
            "has_panel": 1 if fields.get("has_panel", cur["has_panel"]) else 0,
            "panel_w": float(fields.get("panel_w", cur["panel_w"]) or 0),
            "panel_h": float(fields.get("panel_h", cur["panel_h"]) or 0),
            "panel_t": float(fields.get("panel_t", cur["panel_t"]) or 0),
            "door_w": float(fields.get("door_w", cur["door_w"]) or 0),
            "door_h": float(fields.get("door_h", cur["door_h"]) or 0),
            "door_t": float(fields.get("door_t", cur["door_t"]) or 0),
        }
        self.db.conn.execute(
            "INSERT INTO cabinet_faces(cabinet_id, face, has_panel, panel_w, panel_h, "
            "panel_t, door_w, door_h, door_t) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(cabinet_id, face) DO UPDATE SET "
            "has_panel=excluded.has_panel, panel_w=excluded.panel_w, "
            "panel_h=excluded.panel_h, panel_t=excluded.panel_t, "
            "door_w=excluded.door_w, door_h=excluded.door_h, door_t=excluded.door_t",
            (cabinet_id, face, vals["has_panel"], vals["panel_w"], vals["panel_h"],
             vals["panel_t"], vals["door_w"], vals["door_h"], vals["door_t"]))
        self.db.conn.commit()
        return self.face_config(cabinet_id, face)

    # ----- 柜内布局项 -----
    def layout_items(self, cabinet_id, face):
        rows = self.db.conn.execute(
            "SELECT * FROM cabinet_layout_items WHERE cabinet_id=? AND face=? "
            "ORDER BY id", (cabinet_id, face)).fetchall()
        return [dict(r) for r in rows]

    def layout_items_all(self, cabinet_id):
        """A3：整个柜子的全部布局项（含各面）。

        一个柜子的零部件只放一次；切换版面时其它面的项也要显示出来，
        所以画布 / 导出都需要按柜子维度取项，而不是只取当前面。
        """
        rows = self.db.conn.execute(
            "SELECT * FROM cabinet_layout_items WHERE cabinet_id=? AND face<>? ORDER BY id",
            (cabinet_id, PENDING_AUX_FACE)).fetchall()
        return [dict(r) for r in rows]

    def layout_item(self, cabinet_id, item_id):
        row = self.db.conn.execute(
            "SELECT * FROM cabinet_layout_items WHERE cabinet_id=? AND id=?",
            (cabinet_id, item_id)).fetchone()
        return dict(row) if row is not None else None

    def add_layout_item(self, cabinet_id, face, device_id, x, y, rotation=0,
                        quantity=1, single_w=0, single_h=0, label="", scale=1,
                        kind="device", length=0, width=0, points="",
                        dims="", part_id=0, locked=0, mirror_x=0, mirror_y=0,
                        z=0, name_style="", model=None):
        pts = points if isinstance(points, str) else json.dumps(
            points or [], ensure_ascii=False)
        ds = dims if isinstance(dims, str) else json.dumps(
            dims or [], ensure_ascii=False)
        with self.db.conn:
            part_id = int(part_id or 0)
            ref = self.db.project_device_reference(
                device_id=device_id, connector_id=-part_id if part_id < 0 else None)
            if part_id < 0:
                part_id = -ref["connector_id"]
            if model:
                self.db.save_layout_model(ref["device_id"], *model)
            cur = self.db.conn.execute(
                "INSERT INTO cabinet_layout_items(cabinet_id, face, device_id, x, y, "
                "rotation, z, scale, quantity, single_w, single_h, label, kind, "
                "length, width, points, dims, part_id, locked, mirror_x, mirror_y, name_style) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cabinet_id, face, ref["device_id"], x, y, rotation, int(z or 0), scale,
                 quantity, single_w, single_h, label, kind, length, width, pts,
                 ds, part_id, int(locked or 0), int(mirror_x or 0),
                 int(mirror_y or 0), name_style))
        return cur.lastrowid

    def update_layout_item(self, item_id, **fields):
        keys = [k for k in fields if k in (
            "face", "x", "y", "rotation", "z", "scale", "quantity", "single_w",
            "single_h", "label", "device_id", "kind", "length", "width",
            "points", "dims", "part_id", "locked", "mirror_x", "mirror_y", "name_style")]
        if not keys:
            return
        sql = ("UPDATE cabinet_layout_items SET " +
               ", ".join(f"{k}=?" for k in keys) + " WHERE id=?")
        with self.db.conn:
            fields = self.db.project_device_reference(**fields)
            self.db.conn.execute(sql, [fields[k] for k in keys] + [item_id])

    def delete_layout_item(self, item_id):
        """删除布局项；孔位图里指向该零件的关联一并解除（两边保持一致）。"""
        row = self.db.conn.execute(
            "SELECT cabinet_id, part_id FROM cabinet_layout_items WHERE id=?", (item_id,)
        ).fetchone()
        part_id = int((row["part_id"] if row else 0) or 0)
        self.db.conn.execute("DELETE FROM cabinet_layout_items WHERE id=?", (item_id,))
        self.db.conn.execute(
            "UPDATE cabinet_holes SET part_item_id=0 WHERE part_item_id=?",
            (item_id,))
        if part_id:
            # 旧关联按布局项 id 保存；新关联按 project_parts.id 保存，
            # 删除布局项时两种记录都要清掉（行为与上一轮一致）。
            self.db.conn.execute(
                "UPDATE cabinet_holes SET part_id=0 WHERE cabinet_id=? AND part_id=?",
                (row["cabinet_id"], part_id))
        self.db.conn.commit()

    # ----- 柜内布局标注（与自定义孔位绘制的标注同一套几何数据） -----
    def layout_dims(self, cabinet_id, face):
        rows = self.db.conn.execute(
            "SELECT * FROM cabinet_layout_dims WHERE cabinet_id=? AND face=? "
            "ORDER BY id", (cabinet_id, face)).fetchall()
        return [dict(r) for r in rows]

    def add_layout_dim(self, cabinet_id, face, kind, axis, a, b, offset, text):
        def _p(pt):
            try:
                return json.dumps([float(pt[0]), float(pt[1])])
            except (TypeError, ValueError, IndexError):
                return ""
        cur = self.db.conn.execute(
            "INSERT INTO cabinet_layout_dims(cabinet_id, face, kind, axis, a, b, "
            "offset, text) VALUES(?,?,?,?,?,?,?,?)",
            (cabinet_id, face, kind or "linear", axis or "",
             _p(a), _p(b), _p(offset or (0.0, 0.0)), text or ""))
        self.db.conn.commit()
        return cur.lastrowid

    def update_layout_dim(self, dim_id, **fields):
        keys = [k for k in fields if k in ("kind", "axis", "a", "b", "offset", "text")]
        if not keys or dim_id is None:
            return
        vals = []
        for k in keys:
            v = fields[k]
            if k in ("a", "b", "offset") and not isinstance(v, str):
                v = json.dumps([float(v[0]), float(v[1])])
            vals.append(v)
        self.db.conn.execute(
            "UPDATE cabinet_layout_dims SET " +
            ", ".join(f"{k}=?" for k in keys) + " WHERE id=?",
            (*vals, dim_id))
        self.db.conn.commit()

    def delete_layout_dim(self, dim_id):
        self.db.conn.execute(
            "DELETE FROM cabinet_layout_dims WHERE id=?", (dim_id,))
        self.db.conn.commit()

    # ----- 孔位图 -----
    def holes(self, cabinet_id, face):
        rows = self.db.conn.execute(
            "SELECT * FROM cabinet_holes WHERE cabinet_id=? AND face=? "
            "ORDER BY COALESCE(list_order, id), id",
            (cabinet_id, face)).fetchall()
        return [dict(r) for r in rows]

    def swap_hole_order(self, first, second):
        first_order = first.get("list_order")
        second_order = second.get("list_order")
        first_order = first["id"] if first_order is None else first_order
        second_order = second["id"] if second_order is None else second_order
        self.db.conn.executemany(
            "UPDATE cabinet_holes SET list_order=? WHERE id=?",
            [(second_order, first["id"]), (first_order, second["id"])])
        self.db.conn.commit()
        first["list_order"], second["list_order"] = second_order, first_order

    def all_holes(self, cabinet_id):
        """整柜所有面的孔（关联唯一性判断要跨面，不能只看当前面）。"""
        rows = self.db.conn.execute(
            "SELECT * FROM cabinet_holes WHERE cabinet_id=? ORDER BY id",
            (cabinet_id,)).fetchall()
        return [dict(r) for r in rows]

    def hole_part_ids(self, cabinet_id):
        """整柜已关联到孔位的项目零部件 id 集合（布局图同步状态用）。"""
        rows = self.db.conn.execute(
            "SELECT DISTINCT part_id FROM cabinet_holes "
            "WHERE cabinet_id=? AND part_id<>0",
            (cabinet_id,)).fetchall()
        return {int(row["part_id"] or 0) for row in rows
                if int(row["part_id"] or 0)}

    def dedupe_hole_parts(self, cabinet_id):
        """一个零部件只能关联一个孔：保留最早（id 最小）的关联，其余清空。

        旧数据 / 旧版本可能把同一 part_id 写到多个孔；在打开、刷新时
        统一收敛，保证列表与标注不会出现“两个孔显示同一个零件”。
        """
        rows = self.db.conn.execute(
            "SELECT id, part_id FROM cabinet_holes "
            "WHERE cabinet_id=? AND part_id<>0 ORDER BY id",
            (cabinet_id,)).fetchall()
        seen, dup = set(), []
        for row in rows:
            pid = int(row["part_id"] or 0)
            if pid in seen:
                dup.append(int(row["id"]))
            else:
                seen.add(pid)
        if dup:
            self.db.conn.execute(
                "UPDATE cabinet_holes SET part_id=0, part_item_id=0 "
                "WHERE id IN (%s)" % ",".join("?" * len(dup)), dup)
            self.db.conn.commit()
        return len(dup)

    def add_hole(self, cabinet_id, face, kind, x, y, w=0, h=0, r=0, d=0,
                 rotation=0, scale=1, points=None, label="", dims=None,
                 locked=0, name_style="", *, dimension_label=None):
        pts = points if isinstance(points, str) else (
            json.dumps(points, ensure_ascii=False) if points is not None else "")
        ds = dims if isinstance(dims, str) else (
            json.dumps(dims, ensure_ascii=False) if dims is not None else "")
        cur = self.db.conn.execute(
            "INSERT INTO cabinet_holes(cabinet_id, face, kind, x, y, w, h, r, d, "
            "rotation, scale, points, dims, locked, label, name_style, dimension_label) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cabinet_id, face, kind, x, y, w, h, r, d, rotation, scale,
             pts, ds, int(locked or 0), label, name_style, dimension_label))
        self.db.conn.commit()
        return cur.lastrowid

    def update_hole(self, hole_id, **fields):
        keys = [k for k in fields if k in ("x", "y", "w", "h", "r", "d", "rotation",
                                           "scale", "points", "dims", "label",
                                           "kind", "locked", "part_item_id",
                                           "part_id", "name_style", "dimension_label")]
        if not keys:
            return
        vals = []
        for k in keys:
            v = fields[k]
            if k in ("points", "dims") and v is not None:
                v = json.dumps(v, ensure_ascii=False)
            vals.append(v)
        sql = ("UPDATE cabinet_holes SET " + ", ".join(f"{k}=?" for k in keys) +
               " WHERE id=?")
        self.db.conn.execute(sql, vals + [hole_id])
        self.db.conn.commit()

    def delete_hole(self, hole_id):
        self.db.conn.execute("DELETE FROM cabinet_holes WHERE id=?", (hole_id,))
        self.db.conn.commit()

    def clear_holes(self, cabinet_id, face):
        self.db.conn.execute(
            "DELETE FROM cabinet_holes WHERE cabinet_id=? AND face=?",
            (cabinet_id, face))
        self.db.conn.execute(
            "DELETE FROM cabinet_dims WHERE cabinet_id=? AND face=?",
            (cabinet_id, face))
        self.db.conn.commit()

    # ----- 自定义孔形状（命名模板，可跨柜体 / 页面复用） -----
    def _shape_table(self):
        """自定义孔模板表：优先程序级通用库，退回项目库（兼容旧库）。"""
        try:
            self.db.conn.execute(
                "SELECT 1 FROM glib.cabinet_custom_shapes LIMIT 1").fetchone()
            return "glib.cabinet_custom_shapes"
        except Exception:
            return "cabinet_custom_shapes"

    def custom_shapes(self):
        """全部自定义孔模板（程序级，跨项目共享；旧项目模板已迁移）。"""
        rows = self.db.conn.execute(
            "SELECT * FROM %s ORDER BY name" % self._shape_table()).fetchall()
        return [dict(r) for r in rows]

    def custom_shape(self, shape_id):
        row = self.db.conn.execute(
            "SELECT * FROM %s WHERE id=?" % self._shape_table(),
            (shape_id,)).fetchone()
        return dict(row) if row is not None else None

    def save_custom_shape(self, name, w, h, points, kind="custom", dims=None,
                          shape_id=None):
        """保存 / 覆盖自定义孔模板（程序级，跨项目可用）；返回 id。

        shape_id 不为空时按 id 更新（支持改名）；否则按名称覆盖。
        导入孔与自定义孔都走这里整体保存（含标注）。
        """
        name = (name or "").strip()
        if not name:
            return None
        table = self._shape_table()
        pts = json.dumps(points, ensure_ascii=False)
        ds = json.dumps(dims or [], ensure_ascii=False)
        if shape_id is None:
            row = self.db.conn.execute(
                "SELECT id FROM %s WHERE name=?" % table, (name,)).fetchone()
            shape_id = row["id"] if row is not None else None
        else:
            row = self.db.conn.execute(
                "SELECT id FROM %s WHERE name=?" % table, (name,)).fetchone()
            if row is not None and row["id"] != shape_id:
                # 改成了已存在的名称：覆盖目标模板，移除旧模板
                self.db.conn.execute(
                    "DELETE FROM %s WHERE id=?" % table, (shape_id,))
                shape_id = row["id"]
        if shape_id is not None:
            self.db.conn.execute(
                "UPDATE %s SET name=?, w=?, h=?, points=?, kind=?, dims=? "
                "WHERE id=?" % table,
                (name, float(w), float(h), pts, kind or "custom", ds, shape_id))
        else:
            cur = self.db.conn.execute(
                "INSERT INTO %s(name, w, h, points, kind, dims, created_at) "
                "VALUES(?,?,?,?,?,?,?)" % table,
                (name, float(w), float(h), pts, kind or "custom", ds,
                 time.strftime("%Y-%m-%d %H:%M:%S")))
            shape_id = cur.lastrowid
        self.db.conn.commit()
        return shape_id

    def update_custom_shape_dims(self, shape_id, dims):
        self.db.conn.execute(
            "UPDATE %s SET dims=? WHERE id=?" % self._shape_table(),
            (json.dumps(dims, ensure_ascii=False), shape_id))
        self.db.conn.commit()

    def delete_custom_shape(self, shape_id):
        table = self._shape_table()
        row = self.db.conn.execute(
            "SELECT name FROM %s WHERE id=?" % table, (shape_id,)).fetchone()
        name = row["name"] if row is not None else None
        self.db.conn.execute(
            "DELETE FROM %s WHERE id=?" % table, (shape_id,))
        # 旧项目库里的同名模板也一起删，防止下次启动又被迁移回来
        if name and table != "cabinet_custom_shapes":
            try:
                self.db.conn.execute(
                    "DELETE FROM cabinet_custom_shapes WHERE name=?", (name,))
            except Exception:
                pass
        self.db.conn.commit()

    # ----- 尺寸标注（驱动孔位） -----
    def dims(self, cabinet_id, face):
        rows = self.db.conn.execute(
            "SELECT * FROM cabinet_dims WHERE cabinet_id=? AND face=? ORDER BY id",
            (cabinet_id, face)).fetchall()
        return [dict(r) for r in rows]

    def add_dim(self, cabinet_id, face, hole_id, hole_anchor, ref_type,
                ref_anchor, axis, direction, value, ref_hole_id=None,
                offset=None, style=None, pt_a=None, pt_b=None):
        off = ""
        if offset is not None:
            try:
                off = json.dumps([float(offset[0]), float(offset[1])])
            except (TypeError, ValueError, IndexError):
                off = ""
        sty = ""
        if style is not None:
            try:
                sty = json.dumps(style, ensure_ascii=False)
            except (TypeError, ValueError):
                sty = ""
        def _pt(p):
            if p is None:
                return ""
            try:
                return json.dumps([float(p[0]), float(p[1])])
            except (TypeError, ValueError, IndexError):
                return ""
        cur = self.db.conn.execute(
            "INSERT INTO cabinet_dims(cabinet_id, face, hole_id, hole_anchor, "
            "ref_type, ref_hole_id, ref_anchor, axis, direction, value, offset, "
            "style, pt_a, pt_b) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cabinet_id, face, hole_id, hole_anchor, ref_type, ref_hole_id,
             ref_anchor, axis, int(direction), float(value), off, sty,
             _pt(pt_a), _pt(pt_b)))
        self.db.conn.commit()
        return cur.lastrowid

    def update_dim(self, dim_id, **fields):
        keys = [k for k in fields
                if k in ("hole_anchor", "ref_anchor", "axis", "direction",
                         "value", "offset", "style", "pt_a", "pt_b")]
        if not keys:
            return
        vals = []
        for k in keys:
            v = fields[k]
            if k in ("offset", "pt_a", "pt_b") and v is not None and not isinstance(v, str):
                v = json.dumps([float(v[0]), float(v[1])])
            if k == "style" and v is not None and not isinstance(v, str):
                v = json.dumps(v, ensure_ascii=False)
            vals.append(v)
        sql = ("UPDATE cabinet_dims SET " + ", ".join(f"{k}=?" for k in keys) +
               " WHERE id=?")
        self.db.conn.execute(sql, vals + [dim_id])
        self.db.conn.commit()

    def delete_dim(self, dim_id):
        self.db.conn.execute("DELETE FROM cabinet_dims WHERE id=?", (dim_id,))
        self.db.conn.commit()

    def delete_dims_for_hole(self, hole_id):
        """孔被删除时，一并清掉以它为被标孔或参考孔的标注。"""
        self.db.conn.execute(
            "DELETE FROM cabinet_dims WHERE hole_id=? OR ref_hole_id=?",
            (hole_id, hole_id))
        self.db.conn.commit()

    # ----- 柜壳（示意级 3D 用） -----
    def shell_config(self, cabinet_id):
        """返回柜壳配置；未保存过时返回默认值。"""
        base = dict(SHELL_DEFAULTS)
        base["cabinet_id"] = cabinet_id
        if cabinet_id is None:
            return base
        row = self.db.conn.execute(
            "SELECT * FROM cabinet_shell WHERE cabinet_id=?", (cabinet_id,)).fetchone()
        if row is not None:
            base.update(dict(row))
        base["base_on"] = bool(base.get("base_on"))
        base["frame_on"] = bool(base.get("frame_on"))
        base["frame_sides"] = frame_sides(base.get("frame_sides"))
        return base

    def save_shell(self, cabinet_id, **fields):
        cur = self.shell_config(cabinet_id)
        vals = {
            "door_mode": str(fields.get("door_mode", cur.get("door_mode")) or "none"),
            "door_thickness": float(fields.get("door_thickness",
                                               cur.get("door_thickness")) or 0),
            "door_gap": float(fields.get("door_gap", cur.get("door_gap")) or 0),
            "door_open": float(fields.get("door_open", cur.get("door_open")) or 0),
            "base_on": 1 if fields.get("base_on", cur.get("base_on")) else 0,
            "base_w": float(fields.get("base_w", cur.get("base_w")) or 0),
            "base_h": float(fields.get("base_h", cur.get("base_h")) or 0),
            "base_d": float(fields.get("base_d", cur.get("base_d")) or 0),
            "frame_on": 1 if fields.get("frame_on", cur.get("frame_on")) else 0,
            "frame_w": float(fields.get("frame_w", cur.get("frame_w")) or 0),
            "frame_r": float(fields.get("frame_r", cur.get("frame_r")) or 0),
            "frame_sides": ",".join(frame_sides(fields.get("frame_sides",
                                                           cur.get("frame_sides")))),
            "door_frame": float(fields.get("door_frame",
                                           cur.get("door_frame")) or 0),
        }
        self.db.conn.execute(
            "INSERT INTO cabinet_shell(cabinet_id, door_mode, door_thickness, door_gap, "
            "door_open, base_on, base_w, base_h, base_d, frame_on, frame_w, "
            "frame_r, frame_sides, door_frame) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(cabinet_id) DO UPDATE SET "
            "door_mode=excluded.door_mode, door_thickness=excluded.door_thickness, "
            "door_gap=excluded.door_gap, door_open=excluded.door_open, "
            "base_on=excluded.base_on, base_w=excluded.base_w, "
            "base_h=excluded.base_h, base_d=excluded.base_d, "
            "frame_on=excluded.frame_on, frame_w=excluded.frame_w, "
            "frame_r=excluded.frame_r, "
            "frame_sides=excluded.frame_sides, door_frame=excluded.door_frame",
            (cabinet_id, vals["door_mode"], vals["door_thickness"], vals["door_gap"],
             vals["door_open"], vals["base_on"], vals["base_w"], vals["base_h"],
             vals["base_d"], vals["frame_on"], vals["frame_w"], vals["frame_r"],
             vals["frame_sides"], vals["door_frame"]))
        self.db.conn.commit()
        return self.shell_config(cabinet_id)

    # ----- 3D 引线标注 -----
    def labels(self, cabinet_id):
        rows = self.db.conn.execute(
            "SELECT * FROM cabinet_labels WHERE cabinet_id=? ORDER BY id",
            (cabinet_id,)).fetchall()
        return [dict(r) for r in rows]

    def add_label(self, cabinet_id, face, x, y, text, bubble_dx=40, bubble_dy=40):
        cur = self.db.conn.execute(
            "INSERT INTO cabinet_labels(cabinet_id, face, x, y, text, bubble_dx, "
            "bubble_dy) VALUES(?,?,?,?,?,?,?)",
            (cabinet_id, face, float(x), float(y), str(text or ""),
             float(bubble_dx), float(bubble_dy)))
        self.db.conn.commit()
        return cur.lastrowid

    def update_label(self, label_id, **fields):
        keys = [k for k in fields if k in ("face", "x", "y", "text",
                                           "bubble_dx", "bubble_dy")]
        if not keys:
            return
        sql = ("UPDATE cabinet_labels SET " + ", ".join(f"{k}=?" for k in keys) +
               " WHERE id=?")
        self.db.conn.execute(sql, [fields[k] for k in keys] + [label_id])
        self.db.conn.commit()

    def delete_label(self, label_id):
        self.db.conn.execute("DELETE FROM cabinet_labels WHERE id=?", (label_id,))
        self.db.conn.commit()


def frame_sides(value):
    """把 'left,right' / list / tuple 规整成合法的边列表（去重、固定顺序）。"""
    if isinstance(value, str):
        raw = [p.strip() for p in value.split(",") if p.strip()]
    else:
        raw = [str(p) for p in (value or [])]
    order = ["left", "right", "top", "bottom"]
    return [s for s in order if s in raw]


def shell_frame_faces(shell):
    """根据柜壳配置返回当前启用的边框面 key 列表（按外观顺序）。"""
    if not (shell or {}).get("frame_on"):
        return []
    return ["frame_%s" % s for s in shell.get("frame_sides") or []]


def front_faces(shell):
    """正面孔面：双开门（对开）时返回 [front_left, front_right]，否则 [front]。"""
    if (shell or {}).get("door_mode") == "double":
        return [key for key, _name in DOOR_FACES]
    return ["front"]
