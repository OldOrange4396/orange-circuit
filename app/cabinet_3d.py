"""电控柜示意级三维预览（独立模块，不改 harness_window）。

轻量实现：纯 QPainter 软件投影 + 画家算法，不引入 OpenGL / VTK / WebEngine，
低配电脑也能流畅显示“几十到一两百个零件”级别的示意模型。

世界坐标（单位 mm）
-------------------
x 向右（柜宽 W，0..W）
y 向柜内（柜深 D，0=正面，D=背面）
z 向上（柜高 H，0=底面，H=顶面）
"""
import heapq
import json
import math
import os
import sys
import time
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QImage, QPainter,
                           QPainterPath, QPen, QPolygonF)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QSlider,
                               QSpinBox, QVBoxLayout, QWidget)

from .cabinet_store import (ALL_FACE_NAMES, CabinetStore, DEFAULT_PANEL_T,
                            DOOR_FACE_NAMES, DOOR_MODE_NAMES, FACE_NAMES,
                            FIXTERM_D, FIXTERM_H, FIXTERM_W, FRAME_FACE_NAMES,
                            cabinet_dims, door_frame_width, face_hole_size,
                            front_faces, hole_anchor_coord, hole_contours,
                            panel_thickness, placed_hole_contours,
                            rotated_size, shell_frame_faces,
                            terminal_total_width)
from . import theme
from .step_io import (_cluster_tris, _rdp_closed, loads_mesh, mesh_from_faces,
                      parse_step)
from .text_format import apply_text_format, text_format
from .project_filenames import project_filename
from .export_target import check_export_target, export_error_message

STP_MESH_PREFIX = "__stp_mesh__"
_STP_CACHE = {}
_MESH_PREVIEW_CACHE = {}
PREVIEW_MESH_FACES = 1200             # 大窗口保留真实外形，仅限制每件三角面数
FIXTERM_STP = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "assets", "fixterm.stp")


@lru_cache(maxsize=1)
def fixterm_mesh():
    """图库固定端子：Z 沿导轨，X 横跨导轨，Y 为深度，Y=0 是导轨贴合面。"""
    try:
        path = FIXTERM_STP
        if getattr(sys, "frozen", False) and not os.path.isfile(path):
            path = os.path.join(os.path.dirname(sys.executable), "app", "assets", "fixterm.stp")
        faces = parse_step(path, exterior_only=True)
        return mesh_from_faces(
            faces,
            basis=((0., 0., 1.), (1., 0., 0.), (0., 1., 0.)),
            w_install=0., exterior_faces=True, max_faces=3500)
    except (OSError, ValueError, TypeError):
        return None


@lru_cache(maxsize=1)
def fixterm_layout_lines():
    from .visible_edges import mesh_visible_edges
    mesh = fixterm_mesh()
    return mesh_visible_edges(mesh, resolution=400) if mesh else []


# ---------- 调色板 ----------
COL_SHELL = (0xcf, 0xd8, 0xdc)
COL_DOOR = (0xb0, 0xbe, 0xc5)
COL_COVER = (0xc5, 0xca, 0xe9)
COL_BASE = (0x8d, 0x6e, 0x63)
COL_FRAME = (0xff, 0xcc, 0x80)
COL_DOOR_FRAME = (0x8d, 0x9e, 0xa8)
COL_PANEL = (0xc8, 0xcb, 0xce)      # 安装板：银灰（略提亮、去黄，与柜体可区分）
COL_PART = (0xb8, 0xc1, 0xc6)       # 柜内元件：比安装板略深，旋转后仍可辨识
# 柜内元件描边最终取值：中性灰，比亮灰填充 / 银灰安装板深、比黑浅。
# 在银灰安装板 #c8cbce 上对比度约 3.5:1（详见第 51 轮自检）。
COL_PART_EDGE = (0x5c, 0x68, 0x70)
COL_RAIL = (0xc0, 0xca, 0xd0)       # DN35 导轨：略深的蓝灰
COL_DUCT = (0xca, 0xd3, 0xd9)       # 线槽：接近固定端子的浅蓝灰
COL_HOLE = (0x37, 0x47, 0x4f)
COL_MARK = (0xd3, 0x2f, 0x2f)
COL_LABEL = (0x15, 0x65, 0xc0)
COL_DIM = (0x00, 0x69, 0x5c)
COL_HILITE = (0xff, 0xa7, 0x26)     # 当前面高亮
DOOR_OPEN_DEFAULT = 30.0            # 柜门默认开启角度
COVER_OPEN_TRAVEL = 100.0           # 四角螺丝盖板：滑块到头时向外平移的距离
SHELL_T = 2.0                       # 柜壳板厚示意
PANEL_T = DEFAULT_PANEL_T           # 安装板厚度默认值（可由每面配置覆盖）
RAIL_HOLE_GAP = 8.0                 # DN35 导轨腰孔净间距（孔边到孔边）
RAIL_HOLE_LONG = 12.0               # 腰孔长边（沿导轨长度方向）
RAIL_HOLE_SHORT = 4.8               # 腰孔短边（沿 35mm 截面方向）
RAIL_HOLE_PITCH = RAIL_HOLE_LONG + RAIL_HOLE_GAP   # 腰孔中心距
PART_GAP = 0.4                      # 柜内元件与安装板之间的浮起间隙


def _face_parts_base(face, has_panel, zoff=0.0, panel_t=PANEL_T):
    """柜内零件的起始深度：贴在安装板朝柜内一侧的表面（略浮起，避免共面）。"""
    n = face_normal(face)
    if face in ("front", "front_left", "front_right"):
        depth = panel_t if has_panel else 0.0
    else:
        depth = SHELL_T + (panel_t if has_panel else 0.0)
    return _add(_mul(n, -(depth + PART_GAP)), (0.0, 0.0, zoff))


def _json_point(text):
    """把数据库里的 "x,y"（JSON）还原成二维点；失败返回 None。"""
    try:
        vals = json.loads(text or "")
        if isinstance(vals, (list, tuple)) and len(vals) == 2:
            return (float(vals[0]), float(vals[1]))
    except (ValueError, TypeError):
        pass
    return None


def _anchor_pair(text):
    """解析 "x锚点|y锚点"；缺省回退到孔中心。"""
    s = str(text or "")
    if "|" in s:
        px, _, py = s.partition("|")
        return (px or "center_x", py or "center_y")
    return ("center_x", "center_y")


def _free_dim_points(dim, pw, ph, margin=0.0):
    """边缘 ↔ 边缘标注 → (a, b, value)；柜体边按当前板面尺寸动态解析。

    margin 为柜门边框宽度：可开孔区域从边框内沿算起（与二维画布一致）。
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


def _hole_size_text(hole):
    """孔的尺寸文字（三维中显示尺寸，不显示孔名）。"""
    kind = hole.get("kind") or "rect"
    if kind == "circle":
        return "φ%.1f" % float(hole.get("d") or 0)
    if kind == "cross":
        return "+%.1f" % float(hole.get("d") or 0)
    if kind == "line":
        pts = hole.get("points") or []
        try:
            if isinstance(pts, str):
                pts = json.loads(pts)
        except (json.JSONDecodeError, TypeError):
            pts = []
        if len(pts) >= 2:
            length = math.hypot(float(pts[1][0]) - float(pts[0][0]),
                                float(pts[1][1]) - float(pts[0][1]))
            return "L%.1f" % length
        return ""
    if kind in ("custom", "imported"):
        return "%.1f×%.1f" % (float(hole.get("w") or 0),
                              float(hole.get("h") or 0))
    return "%.1f×%.1f" % (float(hole.get("w") or 0), float(hole.get("h") or 0))


# ========================================================================
# 向量 / 几何
# ========================================================================
def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _mul(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _norm(a):
    length = math.sqrt(_dot(a, a))
    if length < 1e-9:
        return (0.0, 0.0, 0.0)
    return (a[0] / length, a[1] / length, a[2] / length)


def _quad_normal(pts):
    return _norm(_cross(_sub(pts[1], pts[0]), _sub(pts[2], pts[0])))


def _triangulate_polygon(pts):
    """B1/A3：把任意（可能凹的）三维多边形按耳切法三角化，返回索引三元组。

    之前用“首点扇形”三角化，凹多边形 / 顶点顺序不一致的面会被切成
    相互重叠的长三角形，看起来就是一堆乱飞的尖刺。
    """
    n = len(pts)
    if n < 3:
        return []
    if n == 3:
        return [(0, 1, 2)]
    # Newell 法线 → 选投影轴（丢弃 |法线| 最大的那一维）
    nx = ny = nz = 0.0
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        nx += (a[1] - b[1]) * (a[2] + b[2])
        ny += (a[2] - b[2]) * (a[0] + b[0])
        nz += (a[0] - b[0]) * (a[1] + b[1])
    if abs(nx) >= abs(ny) and abs(nx) >= abs(nz):
        uv = [(p[1], p[2]) for p in pts]
    elif abs(ny) >= abs(nz):
        uv = [(p[2], p[0]) for p in pts]
    else:
        uv = [(p[0], p[1]) for p in pts]
    area = 0.0
    for i in range(n):
        x1, y1 = uv[i]
        x2, y2 = uv[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    idx = list(range(n)) if area >= 0 else list(range(n - 1, -1, -1))

    def cross(o, a, b):
        return ((a[0] - o[0]) * (b[1] - o[1])
                - (a[1] - o[1]) * (b[0] - o[0]))

    out = []
    guard = 0
    while len(idx) > 3 and guard < 4 * n:
        guard += 1
        found = False
        m = len(idx)
        for k in range(m):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % m]
            a, b, c = uv[i0], uv[i1], uv[i2]
            if cross(a, b, c) <= 1e-9:
                continue        # 凹角 / 退化
            inside = False
            for j in idx:
                if j in (i0, i1, i2):
                    continue
                p = uv[j]
                if (cross(a, b, p) >= 0 and cross(b, c, p) >= 0
                        and cross(c, a, p) >= 0):
                    inside = True
                    break
            if inside:
                continue
            out.append((i0, i1, i2))
            idx.pop(k)
            found = True
            break
        if not found:
            break
    if len(idx) == 3:
        out.append(tuple(idx))
    elif len(idx) > 3:
        # 退化多边形：退回扇形，至少不漏面
        out.extend((idx[0], idx[k], idx[k + 1])
                   for k in range(1, len(idx) - 1))
    return out


def box_quads(x0, y0, z0, x1, y1, z1):
    """轴对齐盒子的 6 个四边形（法线朝外，供背面剔除）。"""
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    if z1 < z0:
        z0, z1 = z1, z0
    p = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    return [
        [p[0], p[3], p[2], p[1]],   # 底 -z
        [p[4], p[5], p[6], p[7]],   # 顶 +z
        [p[0], p[1], p[5], p[4]],   # 前 -y
        [p[3], p[7], p[6], p[2]],   # 后 +y
        [p[0], p[4], p[7], p[3]],   # 左 -x
        [p[1], p[2], p[6], p[5]],   # 右 +x
    ]


def prism_quads(corners, extrude):
    """由基准多边形角点 + 挤出向量生成棱柱的侧面 / 端面。

    角点数允许任意（圆 / 圆角轮廓会有几十个点），侧面必须逐边生成，
    否则圆形元件只会连出 4 个侧面，看起来就是“扭曲的破碎棱柱”。
    """
    base = list(corners)
    top = [_add(p, extrude) for p in base]
    n0 = _quad_normal(base)
    n1 = _quad_normal(list(reversed(top)))
    quads = [list(reversed(base)), top]
    count = len(base)
    for i in range(count):
        j = (i + 1) % count
        quads.append([base[i], base[j], top[j], top[i]])
    return quads, n0, n1


def rotate_z(point, hinge, deg):
    """绕竖直轴（过 hinge 的 z 轴）旋转。"""
    ang = math.radians(deg)
    ca, sa = math.cos(ang), math.sin(ang)
    dx, dy = point[0] - hinge[0], point[1] - hinge[1]
    return (hinge[0] + dx * ca - dy * sa, hinge[1] + dx * sa + dy * ca, point[2])


def clip_polygon(pts, plane_p, plane_n):
    """Sutherland–Hodgman：保留 dot(p-plane_p, plane_n) >= 0 的部分。"""
    if not pts:
        return []
    out = []
    n = len(pts)
    for i in range(n):
        cur, prv = pts[i], pts[i - 1]
        dc = _dot(_sub(cur, plane_p), plane_n)
        dp = _dot(_sub(prv, plane_p), plane_n)
        if dc >= 0:
            if dp < 0:
                out.append(_seg_plane(prv, cur, dp, dc))
            out.append(cur)
        elif dp >= 0:
            out.append(_seg_plane(prv, cur, dp, dc))
    return out


def _seg_plane(a, b, da, db):
    t = da / (da - db) if abs(da - db) > 1e-12 else 0.0
    return (a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t)


def clip_segment(p1, p2, plane_p, plane_n):
    """线段与平面裁剪；完全在外返回 None。"""
    d1 = _dot(_sub(p1, plane_p), plane_n)
    d2 = _dot(_sub(p2, plane_p), plane_n)
    if d1 >= 0 and d2 >= 0:
        return (p1, p2)
    if d1 < 0 and d2 < 0:
        return None
    pt = _seg_plane(p1, p2, d1, d2)
    return (pt, p2) if d1 < 0 else (p1, pt)


# ---------- 面 → 世界坐标 ----------
FACE_NORMALS = {
    "front": (0, -1, 0),
    "front_left": (0, -1, 0),
    "front_right": (0, -1, 0),
    "back": (0, 1, 0),
    "left": (-1, 0, 0),
    "right": (1, 0, 0),
    "top": (0, 0, 1),
    "bottom": (0, 0, -1),
    "frame_left": (0, 1, 0),
    "frame_right": (0, 1, 0),
    "frame_top": (0, 1, 0),
    "frame_bottom": (0, 1, 0),
}


def face_normal(face):
    return FACE_NORMALS.get(face, (0, -1, 0))


def face_world(face, lx, ly, W, H, D, shell=None):
    """面内局部坐标（左下角原点、Y 向上）→ 世界坐标。

    视角约定（展开图）：朝上的面按俯视画（Y 向上 = 由前向后），
    朝下的面按仰视画（从下往上看，Y 向上 = 由后向前），即上下翻转。
    边缘边框固定在柜体背面（y=D 平面），属于柜体骨架，不随柜门开合旋转；
    局部坐标从柜体边缘向外延伸。
    """
    if face == "front":
        return (lx, 0.0, ly)
    if face in ("front_left", "front_right"):
        # 双开门扇：各占半宽，右门扇整体右移半宽 + 门缝
        gap = max(0.0, float((shell or {}).get("door_gap") or 0))
        half = max(1.0, (W - gap) / 2.0)
        off = 0.0 if face == "front_left" else (half + gap)
        return (off + lx, 0.0, ly)
    if face == "back":
        return (lx, D, ly)
    if face == "left":
        return (0.0, lx, ly)
    if face == "right":
        return (W, lx, ly)
    if face == "top":
        return (lx, ly, H)
    if face == "bottom":
        return (lx, D - ly, 0.0)        # 仰视：上下翻转
    fw = float((shell or {}).get("frame_w") or 0)
    if face == "frame_right":
        return (W + lx, D, ly)          # 右边框：柜体背面外沿，向柜体外侧延伸
    if face == "frame_top":
        return (lx, D, H + ly)          # 上边框：向柜体外侧延伸
    if face == "frame_bottom":
        return (lx, D, -fw + ly)        # 下边框：向柜体外侧延伸
    return (-fw + lx, D, ly)            # 左边框：向柜体外侧延伸


# ---------- 孔轮廓 ----------
def part_preview_point(u, v, depth):
    """零件预览沿用开孔图背板坐标：面内向右、向上，深度朝柜内。"""
    point = face_world("back", u, v, 1.0, 1.0, 0.0)
    return _add(point, _mul(face_normal("back"), -depth))


def _rounded_rect_pts(x0, y0, x1, y1, r, seg=5):
    """平面内圆角矩形点列（逆时针，四个角都倒圆）；r 自动收敛到短边一半。"""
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


def _rounded_pts(w, h, r, seg=4):
    w, h = float(w), float(h)
    r = max(0.0, min(float(r or 0), min(w, h) / 2.0))
    if r <= 0:
        return [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)]
    pts = []
    centers = [(r, r, 180, 270), (w - r, r, 270, 360),
               (w - r, h - r, 0, 90), (r, h - r, 90, 180)]
    for cx, cy, a0, a1 in centers:
        for i in range(seg + 1):
            ang = math.radians(a0 + (a1 - a0) * i / seg)
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def hole_outline_local(hole):
    """孔轮廓（面内局部坐标）；刻线返回 None（单独画线）。"""
    kind = hole.get("kind") or "rect"
    x = float(hole.get("x") or 0)
    y = float(hole.get("y") or 0)
    rot = int(round(float(hole.get("rotation") or 0))) % 360
    if kind == "circle":
        d = float(hole.get("d") or 0)
        cx, cy = x + d / 2.0, y + d / 2.0
        pts = [(cx + d / 2.0 * math.cos(math.radians(a)),
                cy + d / 2.0 * math.sin(math.radians(a)))
               for a in range(0, 360, 15)]
        return pts
    if kind == "cross":
        d = float(hole.get("d") or 0)
        cx, cy = x + d / 2.0, y + d / 2.0
        return [(cx - d / 2.0, cy), (cx + d / 2.0, cy)]
    if kind == "slot":
        pts = _rounded_pts(hole.get("w") or 0, hole.get("h") or 0,
                           min(float(hole.get("h") or 0) / 2,
                               float(hole.get("w") or 0) / 2))
    else:
        pts = _rounded_pts(hole.get("w") or 0, hole.get("h") or 0,
                           hole.get("r") or 0)
    # 轮廓移到板面坐标（左下角原点），再绕包围盒中心旋转
    pts = [(x + px, y + py) for px, py in pts]
    cx, cy = x + float(hole.get("w") or 0) / 2.0, y + float(hole.get("h") or 0) / 2.0
    ang = math.radians(rot)
    out = []
    for px, py in pts:
        dx, dy = px - cx, py - cy
        out.append((cx + dx * math.cos(ang) - dy * math.sin(ang),
                    cy + dx * math.sin(ang) + dy * math.cos(ang)))
    return out


def _hole_contours_local(hole):
    if hole.get("kind") in ("custom", "imported"):
        return placed_hole_contours(hole)
    return [hole_outline_local(hole)]


# ========================================================================
# 场景构建
# ========================================================================
class Scene:
    def __init__(self):
        # [{"pts": [4 点], "color": (r,g,b), "normal": (x,y,z), "face": 面 key}]
        self.quads = []
        self.patches = []  # 带孔的曲面片：{"outline": [...], "holes": [[...]], ...}
        self.cad_instances = []
        self.lines = []    # [{"p1":..,"p2":..,"color":(r,g,b),"width":float}]
        self.labels = []   # [{"anchor": (x,y,z), "text": str, "dx": int, "dy": int}]
        # 文字标注（印在面上）：[{"anchor": (x,y,z), "lines": [...], "color": (r,g,b), "size": mm}]
        self.texts = []
        self.bounds = (0.0, 0.0, 0.0, 100.0, 100.0, 100.0)

    def add_box(self, x0, y0, z0, x1, y1, z1, color, face=None):
        body = object()
        for quad in box_quads(x0, y0, z0, x1, y1, z1):
            self.add_quad(quad, color, face=face, body=body)

    def add_quad(self, pts, color, normal=None, face=None, mesh=None, *, body=None):
        self.quads.append({"pts": list(pts), "color": color,
                           "normal": normal or _quad_normal(pts), "face": face,
                           "mesh": mesh, "body": body})

    def add_patch(self, outline, holes, color, normal=None, face=None, mesh=None, *, body=None):
        """带孔面片：轮廓 + 若干孔洞轮廓，绘制时用奇偶填充真正挖空。"""
        self.patches.append({
            "outline": list(outline),
            "holes": [list(h) for h in (holes or []) if len(h) >= 3],
            "color": color,
            "normal": normal or _quad_normal(outline),
            "face": face, "mesh": mesh, "body": body})

    def add_prism(self, corners, extrude, color, face=None):
        body = object()
        quads, n0, _n1 = prism_quads(corners, extrude)
        self.add_quad(quads[0], color, n0, face, body=body)
        self.add_quad(quads[1], color, face=face, body=body)
        for q in quads[2:]:
            self.add_quad(q, color, face=face, body=body)

    def add_poly_prism(self, points, extrude, color, face=None):
        """任意多边形轮廓沿 extrude 挤出的棱柱（用于圆角边框）。"""
        pts = list(points)
        if len(pts) < 3:
            return
        top = [_add(p, extrude) for p in pts]
        body = object()
        self.add_quad(pts, color, face=face, body=body)
        self.add_quad(list(reversed(top)), color, face=face, body=body)
        n = len(pts)
        for i in range(n):
            j = (i + 1) % n
            q = [pts[i], pts[j], top[j], top[i]]
            self.add_quad(q, color, face=face, body=body)


def _mark_offset(face, shell, panel=False):
    """孔标记相对所在面的外偏距离：必须落在最外层可见表面上。"""
    if face in FRAME_FACE_NAMES:
        return 0.4 + 4.0            # 边框示意厚度 4mm
    if face == "front":
        t = float((shell or {}).get("door_thickness") or 2)
        mode = (shell or {}).get("door_mode") or "none"
        gap = float((shell or {}).get("door_gap") or 0) if mode != "none" else 0.0
        # 门 / 盖板整体外移 gap 后，孔要画在门板外表面之外才不会被挡住
        return gap + t + 1.0
    # 侧 / 背 / 顶 / 底面的孔属于柜壳外表面。标记必须略向外偏，
    # 否则会落在柜壳内侧，整柜外观视图里会被柜壳面完整挡住。
    return 0.4


def _cut_hole(hole):
    """真正需要挖穿的孔型（刻线 / 中心十字 / 文字只是标记，不挖孔）。"""
    return (hole.get("kind") or "rect") not in ("line", "cross", "text")


def _panel_hole_outlines(face, holes, W, H, D, shell, panel_w, panel_h, bw, bh,
                         panel_t=PANEL_T):
    """安装板朝柜内表面上的孔轮廓（世界坐标），并剔除超出安装板范围的孔。"""
    if face in ("front", "front_left", "front_right"):
        depth = panel_t + 0.02
    else:
        depth = SHELL_T + panel_t + 0.02
    x0 = (bw - panel_w) / 2.0
    y0 = (bh - panel_h) / 2.0
    x1, y1 = x0 + panel_w, y0 + panel_h
    n = face_normal(face)
    out = []
    for hole in holes or []:
        if not _cut_hole(hole):
            continue
        rings = _hole_contours_local(hole)
        xs, ys = zip(*(pt for ring in rings for pt in ring))
        if (min(xs) < x0 - 0.5 or max(xs) > x1 + 0.5
                or min(ys) < y0 - 0.5 or max(ys) > y1 + 0.5):
            continue
        out.extend([_add(face_world(face, px, py, W, H, D, shell), _mul(n, -depth))
                    for px, py in ring] for ring in rings)
    return out


def _add_plate_with_holes(scene, surface, corners, inward, color, hole_outlines):
    """板材正反两面都留孔，并用孔壁连接。"""
    if _dot(_quad_normal(corners), inward) > 0:
        corners = list(reversed(corners))
    back = [_add(p, inward) for p in corners]
    back_holes = [[_add(p, inward) for p in outline] for outline in hole_outlines]
    body = object()
    scene.add_patch(corners, hole_outlines, color,
                    face=surface, body=body)
    scene.add_patch(list(reversed(back)),
                    [list(reversed(h)) for h in back_holes], color,
                    face=surface, body=body)
    for i in range(4):
        j = (i + 1) % 4
        q = [corners[j], corners[i], back[i], back[j]]
        scene.add_quad(q, color, face=surface, body=body)
    wall_col = tuple(max(0, int(c * 0.55)) for c in color)
    for outline, outer in zip(hole_outlines, back_holes):
        count = len(outline)
        for i in range(count):
            j = (i + 1) % count
            q = [outline[i], outline[j], outer[j], outer[i]]
            scene.add_quad(q, wall_col, face=surface, body=body)


def _shell_hole_outlines(face, holes, cab, shell, W, H, D, zoff):
    bw, bh = face_hole_size(cab, face, shell=shell)
    outlines = []
    for hole in holes:
        if not _cut_hole(hole):
            continue
        rings = [ring for ring in _hole_contours_local(hole) if len(ring) >= 3]
        if any(not (-1e-6 <= x <= bw + 1e-6 and -1e-6 <= y <= bh + 1e-6)
               for ring in rings for x, y in ring):
            continue
        outlines.extend([_add(face_world(face, x, y, W, H, D, shell), (0, 0, zoff))
                         for x, y in ring] for ring in rings)
    return outlines


def _door_inner_coord(val, size, df, out_lo, out_span):
    """板面一维坐标（0..size，含柜门边框）→ 门板内区（out_lo..out_lo+out_span）。

    有柜门边框时门板实体只占边框内区，板面上落在边框内的坐标按内区等比换算；
    df=0 时退化为原来的整扇门等比映射。
    """
    inner = float(size) - 2.0 * float(df)
    if inner <= 1e-6:
        return out_lo + 0.5 * out_span
    return out_lo + (float(val) - df) / inner * out_span


def _door_frame_inset(W, H, shell, half):
    """柜门边框在三维门板上的内缩量（不会超过门洞一半）。"""
    df = door_frame_width(shell)
    return max(0.0, min(df, W / 2.0 - 1.0, H / 2.0 - 1.0, half / 2.0 - 1.0))


def _cover_open_distance(shell):
    """四角螺丝盖板的向外位移：0° 贴柜，110° 平移完整行程。"""
    angle = max(0.0, min(110.0, float((shell or {}).get("door_open") or 0)))
    return COVER_OPEN_TRAVEL * angle / 110.0


def _front_hole_point(lx, ly, W, H, shell, bw, bh):
    """正面孔：跟随门板（左 / 右开、双开）一起旋转，贴在门板外表面。

    局部坐标来自「正面」板面；有柜门边框时门板实体只占边框内区，
    孔位按内区换算，铰链轴也移到边框内沿，与三维门板保持一致。
    """
    shell = shell or {}
    mode = shell.get("door_mode") or "none"
    gap = max(0.0, float(shell.get("door_gap") or 0))
    t = max(1.0, float(shell.get("door_thickness") or 2))
    angle = max(0.0, min(115.0, float(shell.get("door_open") or 0)))
    u = (lx / bw) if bw > 0 else 0.0
    v = (ly / bh) if bh > 0 else 0.0
    if mode in ("none", "cover"):
        y = (-gap - t - 0.4 - _cover_open_distance(shell)
             if mode == "cover" else -0.4)
        return (u * W, y, v * H)
    half = max(1.0, (W - gap) / 2.0)
    df = _door_frame_inset(W, H, shell, half)
    # 门板在 z 方向让出门缝，再按柜门边框内缩
    z = _door_inner_coord(ly, bh, df, gap + df,
                          max(0.0, H - 2.0 * gap - 2.0 * df))
    if mode in ("double", "double_same"):
        leaf_bw = max(1.0, (bw - gap) / 2.0)
        if u <= 0.5:
            x = _door_inner_coord(lx, leaf_bw, df, df, max(0.0, half - 2.0 * df))
            hinge, deg = df, -angle
        else:
            x = (W - half) + _door_inner_coord(
                lx - leaf_bw, leaf_bw, df, df, max(0.0, half - 2.0 * df))
            if mode == "double":
                hinge, deg = W - df, angle      # 对开：右扇铰链在右边框
            else:
                hinge, deg = (W - half) + df, -angle   # 同向开：右扇铰链在其左边框
    elif mode == "right":
        x = _door_inner_coord(lx, bw, df, df, max(0.0, W - 2.0 * df))
        hinge, deg = W - df, angle
    else:                               # left 左开门
        x = _door_inner_coord(lx, bw, df, df, max(0.0, W - 2.0 * df))
        hinge, deg = df, -angle
    return rotate_z((x, -gap - t - 0.4, z), (hinge, 0.0, 0.0), deg)


def _front_leaf_point(face, lx, ly, W, H, shell, bw, bh):
    """主左 / 主右门扇：门扇局部坐标 → 门板外表面世界坐标（含开启旋转）。

    两个门扇各占半宽，孔位坐标只在自己那块门板内换算；门缝在四周让开。
    有柜门边框时门扇实体按边框内缩，铰链轴落在各自门扇的边框内沿。
    """
    shell = shell or {}
    gap = max(0.0, float(shell.get("door_gap") or 0))
    t = max(1.0, float(shell.get("door_thickness") or 2))
    angle = max(0.0, min(115.0, float(shell.get("door_open") or 0)))
    half = max(1.0, (W - gap) / 2.0)
    leaf_h = max(1.0, H - 2.0 * gap)
    df = _door_frame_inset(W, H, shell, half)
    span = max(0.0, half - 2.0 * df)
    x = df + _door_inner_coord(lx, bw, df, 0.0, span)
    hinge, deg = df, -angle
    if face == "front_right":
        x = (W - half + df) + _door_inner_coord(lx, bw, df, 0.0, span)
        hinge, deg = W - df, angle
    z = _door_inner_coord(ly, bh, df, gap + df,
                          max(0.0, leaf_h - 2.0 * df))
    return rotate_z((x, -gap - t - 0.4, z), (hinge, 0.0, 0.0), deg)


def _text_meta_3d(hole):
    """文字样式（与二维图一致）：points 存 {"font","size","color"}。"""
    style = hole.get("points")
    if isinstance(style, str):
        try:
            style = json.loads(style)
        except (json.JSONDecodeError, TypeError):
            style = {}
    if not isinstance(style, dict):
        style = {}
    try:
        size = float(style.get("size") or 10.0)
    except (TypeError, ValueError):
        size = 10.0
    return {"font": style.get("font") or "Microsoft YaHei",
            "size": size,
            "color": style.get("color") or "#37474f"}


def _add_text_markup(scene, to_world, hole, normal=None):
    """把文字标注印到三维面上（多行，字号按毫米换算）。"""
    text = hole.get("label") or ""
    if not str(text).strip():
        return
    meta = _text_meta_3d(hole)
    x = float(hole.get("x") or 0)
    y = float(hole.get("y") or 0)
    w = float(hole.get("w") or 0)
    h = float(hole.get("h") or 0)
    anchor = to_world(x + w / 2.0, y + h / 2.0)
    color = QColor(meta["color"])
    scene.texts.append({
        "anchor": anchor,
        "lines": str(text).splitlines() or [""],
        "color": (color.red(), color.green(), color.blue()),
        "size": meta["size"],
        "normal": normal})


def _add_face_markup(scene, face, holes, W, H, D, shell, bw=None, bh=None,
                     dims=None, panel=False, show_dims=True,
                     show_hole_text=True, skip_cut_holes=False):
    """把一个面上的孔 / 刻线 / 中心十字 / 尺寸映射到 3D。

    show_dims / show_hole_text：三维预览中可关闭尺寸与孔尺寸文字；
    skip_cut_holes：板材已有贯穿孔时，省略叠加在表面的孔轮廓。
    """
    normal = face_normal(face)
    off = _mul(normal, _mark_offset(face, shell, panel))
    follow_door = face in ("front", "front_left", "front_right")
    bw = float(bw or W)
    bh = float(bh or H)

    def to_world(px, py):
        if follow_door:
            if face == "front":
                return _front_hole_point(px, py, W, H, shell, bw, bh)
            return _front_leaf_point(face, px, py, W, H, shell, bw, bh)
        return _add(face_world(face, px, py, W, H, D, shell), off)

    door_mode = (shell or {}).get("door_mode") or "none"

    # 所在面的外法线：标注线改为“面之上”单独绘制，用它对背向观察者的面做剔除
    base_pt = to_world(0.0, 0.0)
    line_normal = _norm(_cross(_sub(to_world(1.0, 0.0), base_pt),
                               _sub(to_world(0.0, 1.0), base_pt)))
    if abs(_dot(line_normal, line_normal)) < 1e-9:
        line_normal = normal
    elif _dot(line_normal, normal) < 0:
        # 面内 u/v 手性不同（左 / 后面）：统一成该面的外法线
        line_normal = _mul(line_normal, -1.0)
    # 文字 / 尺寸线画在“能看到的那一侧”：柜内面（负数偏移）朝柜内，
    # 柜门面（正数偏移）朝柜外——遮挡剔除必须用这一侧的法线。
    if _dot(off, normal) >= 0:
        view_normal = line_normal
    else:
        view_normal = _mul(line_normal, -1.0)
    # 柜门边框宽度：可开孔 / 可标注区域从边框内沿算起
    face_margin = door_frame_width(shell) if follow_door else 0.0

    def add_dim_line(a2, b2, value):
        """尺寸线 + 两端垂直短延长线（三维中始终画在面之上，不被门板盖住）。"""
        wpa, wpb = to_world(*a2), to_world(*b2)
        # 同一尺寸的主线 / 端线 / 数字共用一个锚点，遮挡时整组一起隐藏，
        # 避免只有边角处的小短线从柜体缝隙里露出来。
        mid = _mul(_add(wpa, wpb), 0.5)
        scene.lines.append({"p1": wpa, "p2": wpb, "color": COL_DIM,
                            "width": 1.6, "dash": True,
                            "normal": view_normal, "group": mid})
        d = _sub(wpb, wpa)
        seg_len = math.sqrt(_dot(d, d))
        if seg_len > 1e-6:
            perp = _norm(_cross(line_normal, d))
            tick = max(2.0, min(6.0, seg_len * 0.08))
            for p in (wpa, wpb):
                scene.lines.append({
                    "p1": _sub(p, _mul(perp, tick)),
                    "p2": _add(p, _mul(perp, tick)),
                    "color": COL_DIM, "width": 1.6,
                    "normal": view_normal, "group": mid})
        scene.texts.append({"anchor": mid,
                            "lines": ["%.1f" % value],
                            "color": COL_DIM, "size": 12.0,
                            "normal": view_normal})

    def add_size_text(hole):
        """孔自身尺寸（如 φ20），贴在孔中心；孔名不显示。"""
        text = _hole_size_text(hole)
        if not text:
            return
        x = float(hole.get("x") or 0)
        y = float(hole.get("y") or 0)
        w = float(hole.get("w") or 0)
        h = float(hole.get("h") or 0)
        if (hole.get("kind") or "") == "circle":
            d = float(hole.get("d") or 0)
            x, y, w, h = x, y, d, d
        anchor = to_world(x + w / 2.0, y + h / 2.0)
        scene.texts.append({"anchor": anchor, "lines": [text],
                            "color": COL_HOLE,
                            "size": max(6.0, min(w, h) * 0.6),
                            "normal": view_normal})

    def anchor_pt(hole, axis, anchor):
        return hole_anchor_coord(hole, axis, anchor)

    # 尺寸标注（线性 / 对齐）：画虚线 + 数值，孔移动后自动跟随
    by_id = {}
    for hole in holes:
        if hole.get("id") is not None:
            by_id[hole["id"]] = hole
    for dim in (dims or []) if show_dims else []:
        axis = dim.get("axis") or ""
        if axis == "r":
            continue
        hole = by_id.get(dim.get("hole_id"))
        if (dim.get("ref_type") or "") == "free" or hole is None:
            # 边缘 ↔ 边缘（柜体边 / 孔边 / 刻线边 / 同一孔的两边）：仅测量
            resolved = _free_dim_points(dim, bw, bh, face_margin)
            if resolved is None:
                continue
            a2, b2, value = resolved
            add_dim_line(a2, b2, value)
            continue
        if (dim.get("ref_type") or "") == "self":
            # 同一孔两条边：锚点随孔位实时重算
            ha = dim.get("hole_anchor") or ""
            ra = dim.get("ref_anchor") or ""
            ax = _anchor_pair(ha)
            bx = _anchor_pair(ra)
            p1 = (anchor_pt(hole, "x", ax[0]), anchor_pt(hole, "y", ax[1]))
            p2 = (anchor_pt(hole, "x", bx[0]), anchor_pt(hole, "y", bx[1]))
            if axis == "aligned":
                a2, b2 = p1, p2
                value = math.hypot(p1[0] - p2[0], p1[1] - p2[1])
            elif axis == "y":
                a2, b2 = p1, (p1[0], p2[1])
                value = abs(p1[1] - p2[1])
            else:
                a2, b2 = p1, (p2[0], p1[1])
                value = abs(p1[0] - p2[0])
            add_dim_line(a2, b2, value)
            continue
        if axis == "aligned":
            ref = by_id.get(dim.get("ref_hole_id"))
            if ref is None:
                continue
            pa = anchor_pt(hole, "x", "center_x"), anchor_pt(hole, "y", "center_y")
            pb = anchor_pt(ref, "x", "center_x"), anchor_pt(ref, "y", "center_y")
        else:
            ha = dim.get("hole_anchor") or ("center_x" if axis == "x"
                                            else "center_y")
            t = anchor_pt(hole, axis, ha)
            if (dim.get("ref_type") or "face") == "hole":
                ref = by_id.get(dim.get("ref_hole_id"))
                if ref is None:
                    continue
                ra = dim.get("ref_anchor") or ("center_x" if axis == "x"
                                               else "center_y")
                o = anchor_pt(ref, axis, ra)
            else:
                ra = dim.get("ref_anchor") or ""
                hi = max(face_margin, bw - face_margin)
                vi = max(face_margin, bh - face_margin)
                if axis == "x":
                    o = hi if "right" in ra else face_margin
                else:
                    o = vi if "top" in ra else face_margin
            if axis == "x":
                y = anchor_pt(hole, "y", "center_y")
                pa, pb = (t, y), (o, y)
            else:
                x = anchor_pt(hole, "x", "center_x")
                pa, pb = (x, t), (x, o)
        add_dim_line(pa, pb, float(dim.get("value") or 0))

    for hole in holes:
        kind = hole.get("kind") or "rect"
        if kind == "text":
            if follow_door and door_mode not in ("none", ""):
                continue        # 正面文字随门板一起绘制，避免重复
            _add_text_markup(scene, to_world, hole, view_normal)
            continue
        if show_hole_text:
            add_size_text(hole)
        if kind == "line":
            pts = hole.get("points") or []
            try:
                if isinstance(pts, str):
                    pts = json.loads(pts)
            except (json.JSONDecodeError, TypeError):
                pts = []
            if len(pts) >= 2:
                hx = float(hole.get("x") or 0)
                hy = float(hole.get("y") or 0)
                p1 = to_world(hx + float(pts[0][0]), hy + float(pts[0][1]))
                p2 = to_world(hx + float(pts[1][0]), hy + float(pts[1][1]))
                scene.lines.append({"p1": p1, "p2": p2, "color": COL_MARK,
                                    "width": 1.6})
            continue
        if kind == "cross":
            pts = hole_outline_local(hole)
            if len(pts) == 2:
                (x1, y1), (x2, y2) = pts
                cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
                hd = float(hole.get("d") or 0) / 2.0
                for a, b in (((cx - hd, cy), (cx + hd, cy)),
                             ((cx, cy - hd), (cx, cy + hd))):
                    scene.lines.append({
                        "p1": to_world(a[0], a[1]),
                        "p2": to_world(b[0], b[1]),
                        "color": COL_MARK, "width": 1.4})
            continue
        if (follow_door and door_mode not in ("none", "")) or skip_cut_holes:
            continue
        rings = _hole_contours_local(hole)
        for ring in rings:
            world = [to_world(px, py) for px, py in ring]
            if len(rings) == 1:
                scene.add_quad(world, COL_HOLE, _quad_normal(world), face)
            else:
                for index, p1 in enumerate(world):
                    scene.lines.append({"p1": p1, "p2": world[(index + 1) % len(world)],
                                        "color": COL_HOLE, "width": 1.2})


def _add_door(scene, mode, W, H, D, shell, holes=None, bw=None, bh=None,
              leaf_holes=None):
    """按开门方式渲染门 / 盖板；door_open 为开启角度。

    门的可见外表面用「带孔面片」绘制：孔洞在面片上真正挖空并画暗色内壁，
    孔位置随门板旋转一起变换，不会跑到门板之外或被门板遮住。
    leaf_holes 为双开门「主左 / 主右」两个门扇各自的孔（按 face key 分组）。
    """
    if mode in ("none", "", None):
        return
    t = max(1.0, float(shell.get("door_thickness") or 2))
    gap = max(0.0, float(shell.get("door_gap") or 0))
    angle = max(0.0, min(115.0, float(shell.get("door_open") or 0)))
    color = COL_COVER if mode == "cover" else COL_DOOR
    bw = float(bw or W)
    bh = float(bh or H)
    leaf_holes = leaf_holes or {}
    leaf_w = max(1.0, (W - gap) / 2.0)
    leaf_h = max(1.0, H - 2.0 * gap)
    # 板面坐标（含柜门边框）用于孔位映射
    leaf_bw = leaf_w
    leaf_bh = leaf_h
    # 有柜门边框时门板实体只占边框内区，铰链轴移到边框内沿
    df = _door_frame_inset(W, H, shell, leaf_w)

    def inner_rect(x0, x1, z0, z1):
        """门扇外框 → 扣掉柜门边框后的门板实体范围。"""
        if df <= 0:
            return x0, x1, z0, z1
        ix0, ix1 = x0 + df, x1 - df
        iz0, iz1 = z0 + df, z1 - df
        if ix1 - ix0 <= 1.0 or iz1 - iz0 <= 1.0:
            return x0, x1, z0, z1
        return ix0, ix1, iz0, iz1

    def text_to_world(px, py):
        return _front_hole_point(px, py, W, H, shell, bw, bh)

    # 文字标注与孔位一样印在门板外表面，并随门板一起旋转
    for hole in holes or []:
        if (hole.get("kind") or "") == "text":
            _add_text_markup(scene, text_to_world, hole, (0.0, -1.0, 0.0))
    for face, hlist in leaf_holes.items():
        def leaf_text(px, py, _face=face):
            return _front_leaf_point(_face, px, py, W, H, shell,
                                     leaf_bw, leaf_bh)
        for hole in hlist or []:
            if (hole.get("kind") or "") == "text":
                _add_text_markup(scene, leaf_text, hole, (0.0, -1.0, 0.0))

    def holes_world(which=None):
        out = []
        for hole in holes or []:
            if (hole.get("kind") or "rect") in ("line", "cross", "text"):
                continue
            u = ((float(hole.get("x") or 0) + float(hole.get("w") or 0) / 2.0)
                 / bw) if bw > 0 else 0.0
            if which == "left" and u > 0.5:
                continue
            if which == "right" and u <= 0.5:
                continue
            out.extend([_front_hole_point(px, py, W, H, shell, bw, bh)
                        for px, py in ring] for ring in _hole_contours_local(hole))
        for face, hlist in leaf_holes.items():
            side = "left" if face == "front_left" else "right"
            if which not in (None, side):
                continue
            for hole in hlist or []:
                if (hole.get("kind") or "rect") in ("line", "cross", "text"):
                    continue
                out.extend([_front_leaf_point(face, px, py, W, H, shell, leaf_bw, leaf_bh)
                            for px, py in ring] for ring in _hole_contours_local(hole))
        return out

    def panel(x0, x1, z0, z1, y0, y1, hinge_x, deg, col, outer_holes=None, face="front"):
        body = object()
        corners = [(x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)]
        bottom = [(x, y1, z) for (x, _y, z) in corners]
        allc = [rotate_z(p, (hinge_x, 0.0, 0.0), deg) for p in corners]
        allb = [rotate_z(p, (hinge_x, 0.0, 0.0), deg) for p in bottom]
        outer = list(reversed(allc))
        if outer_holes:
            scene.add_patch(outer, outer_holes, col, face=face, body=body)
            # A2：门板背面同样挖孔并补孔壁，孔才是真正的通孔（不再是一块黑面）。
            # 背面孔的偏移必须沿「旋转后的门板法线」，否则门开到一定角度后
            # 背面孔会偏到门板之外，通孔被门板自身堵住（某些角度看不见孔）。
            dy = y1 - y0
            ang = math.radians(deg)
            off = (-math.sin(ang) * dy, math.cos(ang) * dy, 0.0)
            back_holes = [[_add(p, off) for p in h] for h in outer_holes]
            backp = list(reversed(allb))
            scene.add_patch(backp, [list(reversed(h)) for h in back_holes], col,
                            face=face, body=body)
            wall_col = tuple(max(0, int(c * 0.75)) for c in col)
            for h, hb in zip(outer_holes, back_holes):
                count = len(h)
                for i in range(count):
                    j = (i + 1) % count
                    q = [h[i], h[j], hb[j], hb[i]]
                    scene.add_quad(q, wall_col, face=face, body=body)
        else:
            scene.add_quad(outer, col, face=face, body=body)
            scene.add_quad(allb, col, face=face, body=body)
        for i in range(4):
            j = (i + 1) % 4
            q = [allc[i], allc[j], allb[j], allb[i]]
            scene.add_quad(q, col, face=face, body=body)

    if mode == "cover":
        # 四角螺丝盖板没有铰链：整块盖板沿柜前方向平移，孔位和螺丝一起移动。
        travel = _cover_open_distance(shell)
        panel(0, W, 0, H, -gap - t - travel, -gap - travel,
              0.0, 0.0, color, holes_world())
        for sx, sz in ((18, 18), (W - 18, 18), (18, H - 18), (W - 18, H - 18)):
            cx, cy = sx, sz
            r = 5.0
            pts = [(cx + r * math.cos(math.radians(a)),
                    cy + r * math.sin(math.radians(a))) for a in range(0, 360, 45)]
            scene.add_quad([(px, -gap - t - 0.6 - travel, py) for px, py in pts],
                           (0x45, 0x4a, 0x50), (0, -1, 0), "front")
        return

    if mode == "double":
        half = max(1.0, (W - gap) / 2.0)
        lx0, lx1, lz0, lz1 = inner_rect(0.0, half, gap, H - gap)
        rx0, rx1, _rz0, _rz1 = inner_rect(W - half, W, gap, H - gap)
        panel(lx0, lx1, lz0, lz1, -gap - t, -gap, df, -angle, color,
              holes_world("left"), face="front_left")
        panel(rx0, rx1, lz0, lz1, -gap - t, -gap, W - df, angle, color,
              holes_world("right"), face="front_right")
        return

    if mode == "double_same":
        # 同侧开：两扇各占半宽，铰链都靠同一侧（右扇铰在其左边框），
        # 两扇按同一角度朝同一方向旋转。
        half = max(1.0, (W - gap) / 2.0)
        lx0, lx1, lz0, lz1 = inner_rect(0.0, half, gap, H - gap)
        rx0, rx1, _rz0, _rz1 = inner_rect(W - half, W, gap, H - gap)
        panel(lx0, lx1, lz0, lz1, -gap - t, -gap, df, -angle, color,
              holes_world("left"), face="front_left")
        panel(rx0, rx1, lz0, lz1, -gap - t, -gap, (W - half) + df, -angle,
              color, holes_world("right"), face="front_right")
        return

    if mode in ("left", "right"):
        x0, x1, z0, z1 = inner_rect(0.0, W, gap, H - gap)
        hinge = df if mode == "left" else W - df
        deg = -angle if mode == "left" else angle
        panel(x0, x1, z0, z1, -gap - t, -gap, hinge, deg, color,
              holes_world())


def _preview_mesh(mesh, max_faces=PREVIEW_MESH_FACES):
    """按目标三角面数聚类减面，保留 STP 的真实外形与深度台阶。"""
    if not mesh:
        return None
    faces = mesh.get("faces") or []
    verts = mesh.get("verts") or []
    if len(faces) <= max_faces:
        return mesh
    cache_key = (id(mesh), int(max_faces))
    cached = _MESH_PREVIEW_CACHE.get(cache_key)
    if cached is not None:
        return cached
    raw = []
    for ids in faces:
        try:
            tri = [verts[int(index)] for index in ids[:3]]
        except (TypeError, ValueError, IndexError):
            continue
        if len(tri) == 3:
            raw.append(tri)
    if not raw:
        return mesh
    size = mesh.get("size") or [1.0, 1.0, 1.0]
    try:
        diagonal = math.sqrt(sum(float(value or 0) ** 2 for value in size))
    except (TypeError, ValueError):
        diagonal = 1.0
    cell = max(0.01, diagonal * 0.0005)
    limit = max(cell, diagonal * 0.12)
    preview_verts, preview_faces = verts, faces
    while True:
        preview_verts, preview_faces = _cluster_tris(raw, cell)
        if len(preview_faces) <= max_faces or cell >= limit:
            break
        cell = min(limit, cell * 1.45)
    out = {
        "verts": preview_verts,
        "faces": preview_faces,
        "size": list(size),
        "w_install": mesh.get("w_install", 0.0),
    }
    _MESH_PREVIEW_CACHE[cache_key] = out
    return out


def _stp_mesh(db, device_id, max_faces=None):
    """取设备导入 STP 时保存的网格（按附件 id 缓存）。"""
    if not device_id:
        return None
    try:
        aid = db.device_attachment_id(device_id, STP_MESH_PREFIX)
        if not aid:
            return None
        mesh = _STP_CACHE.get(aid)
        if mesh is None:
            _fn, blob = db.get_attachment(aid)
            mesh = loads_mesh(blob)
            _STP_CACHE[aid] = mesh
        return _preview_mesh(mesh, max_faces) if max_faces and mesh and not mesh.get("exterior_faces") else mesh
    except (AttributeError, TypeError, ValueError):
        return None


def _mesh_outline(mesh, iw, ih, cells=120):
    """STP 网格 → 二维外轮廓（归一化到 iw×ih，Y 向上）。

    把投影后的所有面片栅格化成一张遮罩，再沿遮罩边界描出最外圈轮廓，
    这样无论原模型有多少面 / 是否有内孔，挤出来的都是同一个闭合体。
    """
    verts = mesh.get("verts") or []
    faces = mesh.get("faces") or []
    size = mesh.get("size") or [0.0, 0.0, 0.0]
    try:
        vw, vh = float(size[0] or 0), float(size[1] or 0)
    except (TypeError, ValueError, IndexError):
        return None
    if not verts or not faces or vw <= 1e-6 or vh <= 1e-6 or iw <= 0 or ih <= 0:
        return None
    gw = max(24, int(cells))
    gh = max(12, int(round(gw * ih / float(iw))))
    img = QImage(gw, gh, QImage.Format.Format_ARGB32)
    img.fill(0)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(0, 0, 0, 255)))
    for ids in faces:
        poly = []
        for idx in ids:
            try:
                vert = verts[int(idx)]
                u, v = float(vert[0]), float(vert[1])
            except (TypeError, ValueError, IndexError):
                continue
            poly.append(QPointF(u / vw * gw, (1.0 - v / vh) * gh))
        if len(poly) >= 3:
            painter.drawPolygon(QPolygonF(poly))
    painter.end()
    return _image_outline(img, iw, ih)


def _add_stp_part(scene, mesh, face, ix, iy, iw, ih, W, H, D, shell, n, zoff,
                  base=(0.0, 0.0, 0.0), rot=0.0, mesh_key=None,
                  detail_color=None, detail_from=0.55, depth_iw=None,
                  preserve_depth=False, step_filename=""):
    """A3：直接渲染 STP 的真实网格（不再只取外轮廓挤出成方块）。

    - 网格 (u, v, w) 分别映射为面内 X / 面内 Y / 离安装面深度；
    - 按二维占位尺寸缩放（sx = iw/vw、sy = ih/vh、深度按两者均值）；
    - depth_iw：深度缩放用的名义宽度（默认同 iw）。固定端子按节渲染时
      节间留缝会收窄 iw，但深度必须仍按名义节宽换算，否则同一排端子的
      每节深度会不一致；
    - D1：叠加二维旋转角（绕二维包围盒中心），与布局图姿态一致；
    - 只有网格缺失或无效时才退回“外轮廓挤出”。
    """
    verts = mesh.get("verts") or []
    faces = mesh.get("faces") or []

    # E3/E10：不再信任 size 字段（旧网格只有 2 个值、或与顶点范围不一致，
    # 会让深度恒为 10、模型被压扁贴板）。一律按顶点实际范围归一化。
    umin = vmin = wmin = 0.0
    vw = vh = vd = 0.0
    good_verts = []
    for vert in verts:
        try:
            u, v, w = float(vert[0]), float(vert[1]), float(vert[2])
        except (TypeError, ValueError, IndexError):
            good_verts.append(None)
            continue
        good_verts.append((u, v, w))
    pts = [p for p in good_verts if p is not None]
    if pts:
        umin = min(p[0] for p in pts)
        vmin = min(p[1] for p in pts)
        wmin = min(p[2] for p in pts)
        vw = max(p[0] for p in pts) - umin
        vh = max(p[1] for p in pts) - vmin
        vd = max(p[2] for p in pts) - wmin
    sx = iw / vw if vw > 1e-6 else 1.0
    sy = ih / vh if vh > 1e-6 else 1.0
    dsx = (iw if depth_iw is None else float(depth_iw)) / vw \
        if vw > 1e-6 else 1.0
    # 安装面固定贴板。STEP 面法线可能反向，深度取模型本体所在的一侧。
    # 深度按整段真实深度 vd 统一缩放：旧算法用“安装面到最前点”的距离
    # （front）单独定深度，当安装面恰好是最前侧大面时 front≈0，整件零件
    # 会被压成 1mm 厚的薄片，同样是畸形。
    winst = float(mesh.get("w_install") or 0.0)
    winst = max(0.0, min(vd, winst)) if vd > 1e-6 else 0.0
    from .visible_edges import installation_view_sign
    direction = installation_view_sign(mesh, pts)
    depth = 10.0
    if vd > 1e-6:
        depth = vd if preserve_depth else max(1.0, vd * (dsx + sy) / 2.0)

    if not verts or not faces or iw <= 0 or ih <= 0:
        # 网格不可用：退回外轮廓挤出，至少保证有体
        outline = _mesh_outline(mesh, iw, ih)
        if not outline or len(outline) < 3:
            outline = [(0.0, 0.0), (iw, 0.0), (iw, ih), (0.0, ih)]
        corners = [face_world(face, ix + px, iy + py, W, H, D, shell)
                   for px, py in outline]
        corners = [_add(_add(p, base), (0.0, 0.0, zoff)) for p in corners]
        scene.add_poly_prism(corners, _mul(n, -depth), COL_PART, face)
        return depth

    # D1：旋转中心取二维旋转后的包围盒中心（与 LayoutItem 的定位一致）
    bw, bh = rotated_size(iw, ih, rot)
    cx, cy = ix + bw / 2.0, iy + bh / 2.0
    ang = math.radians(rot)
    ca, sa = math.cos(ang), math.sin(ang)

    if mesh_key is None:
        mesh_key = "%s|%.2f|%.2f" % (face or "", ix, iy)

    def place(vert, clamp=True):
        u = (vert[0] - umin) * sx
        v = (vert[1] - vmin) * sy
        frac = direction * (vert[2] - wmin - winst) / vd if vd > 1e-6 else 0.0
        if clamp:
            frac = max(-1.0, min(1.0, frac))
        w = frac * depth
        # 深度翻转时同时翻面内横轴，相当于绕竖轴转 180°，与二维投影的左右一致。
        px, py = direction * (u - iw / 2.0), v - ih / 2.0
        if abs(rot) > 1e-9:
            px, py = px * ca - py * sa, px * sa + py * ca
        p = face_world(face, cx + px, cy + py, W, H, D, shell)
        p = _add(_add(p, base), (0.0, 0.0, zoff))
        return _add(p, _mul(n, -w)), frac

    body = object()
    if vd > 1e-6:
        origin, _ = place((0., 0., 0.), clamp=False)
        axes = tuple(_sub(place(point, clamp=False)[0], origin)
                     for point in ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.)))
        scene.cad_instances.append((body, mesh, origin, axes, step_filename))

    exterior = mesh.get("exterior_faces") or ()
    if exterior:
        from .step_io import _newell

        for record in exterior:
            outer = record.get("outer") or ()
            if len(outer) < 3:
                continue
            converted = [place(v) for v in outer]
            outline, fractions = zip(*converted)
            holes = [[place(v)[0] for v in loop] for loop in record.get("holes", ())]
            color = (detail_color if detail_color is not None
                     and sum(fractions) / len(fractions) >= detail_from else COL_PART)
            scene.add_patch(outline, holes, color, normal=_newell(outline),
                            face=face, mesh=mesh_key, body=body)
            scene.patches[-1]["curved"] = not record.get("plane", True)
        return depth

    world, wfracs = zip(*(place(v) if v is not None else (None, 0.0) for v in good_verts))

    # A3/B1：按面做耳切三角化（凹多边形用首点扇形会切出互相重叠的长三角，
    # 渲染就是一堆乱飞的尖刺）；面数过多时优先保留面积大的，避免拖慢投影。
    tris = []
    for ids in faces:
        try:
            idx = [int(i) for i in ids]
        except (TypeError, ValueError):
            continue
        poly = []
        frac = []
        for i in idx:
            if 0 <= i < len(world) and world[i] is not None:
                poly.append(world[i])
                frac.append(wfracs[i])
        if len(poly) < 3:
            continue
        for i0, i1, i2 in _triangulate_polygon(poly):
            p0, pa, pb = poly[i0], poly[i1], poly[i2]
            area = math.sqrt(_dot(_cross(_sub(pa, p0), _sub(pb, p0)),
                                  _cross(_sub(pa, p0), _sub(pb, p0))))
            if area <= 1e-6:
                continue        # 退化三角形不画，避免出现细长尖刺
            f = (frac[i0] + frac[i1] + frac[i2]) / 3.0
            color = COL_PART
            if detail_color is not None and f >= detail_from:
                color = detail_color
            tris.append((area, p0, pa, pb, color))
    if len(tris) > 4000:
        tris.sort(key=lambda t: -t[0])
        tris = tris[:4000]
    for _area, p0, pa, pb, color in tris:
        pts = [p0, pa, pb]
        scene.add_quad(pts, color, _quad_normal(pts), face, mesh=mesh_key, body=body)

    return depth


def _layout_image(db, device_id):
    """取设备「柜内布局图」像素图（支持位图与 SVG）；失败返回 None。"""
    if not device_id:
        return None
    try:
        dev = db.get_device_full(device_id) or {}
    except (AttributeError, TypeError):
        return None
    from .device_dialog import LAYOUT_ATT_PREFIX, _load_image_data
    for att in dev.get("attachments") or []:
        if str(att.get("filename") or "").startswith(LAYOUT_ATT_PREFIX):
            _fn, blob = db.get_attachment(att.get("id"))
            if blob:
                pm = _load_image_data(blob)
                return pm.toImage() if not pm.isNull() else None
            break
    return None


def _image_outline(img, iw, ih, cells=120):
    """从布局图透明通道提取外轮廓，归一化到 iw×ih（Y 向上）。

    白底或不透明图片无法区分轮廓时返回 None，调用方退回矩形。
    """
    if img is None or img.isNull() or iw <= 0 or ih <= 0:
        return None
    try:
        small = img.convertToFormat(img.Format.Format_ARGB32)
    except AttributeError:
        from PySide6.QtGui import QImage
        small = img.convertToFormat(QImage.Format.Format_ARGB32)
    gw = max(8, min(int(cells), max(8, small.width())))
    gh = max(8, min(int(cells), max(8, small.height())))
    small = small.scaled(gw, gh, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    gw, gh = small.width(), small.height()
    if gw < 8 or gh < 8:
        return None
    filled = [[False] * gw for _ in range(gh)]
    count = 0
    for y in range(gh):
        for x in range(gw):
            if (small.pixel(x, y) >> 24) & 0xFF > 32:
                filled[y][x] = True
                count += 1
    if count < gw * gh * 0.02:
        return None
    if count > gw * gh * 0.985:
        # 整张不透明（常见白底照片）：用四角背景色分离前景后再描边
        cs = [small.pixelColor(0, 0), small.pixelColor(gw - 1, 0),
              small.pixelColor(0, gh - 1), small.pixelColor(gw - 1, gh - 1)]
        br = sum(c.red() for c in cs) / 4.0
        bg = sum(c.green() for c in cs) / 4.0
        bb = sum(c.blue() for c in cs) / 4.0
        filled = [[False] * gw for _ in range(gh)]
        count = 0
        for y in range(gh):
            for x in range(gw):
                c = small.pixelColor(x, y)
                if (abs(c.red() - br) + abs(c.green() - bg)
                        + abs(c.blue() - bb)) > 90:
                    filled[y][x] = True
                    count += 1
        if count < gw * gh * 0.02 or count > gw * gh * 0.985:
            return None              # 无法区分前景：当作矩形

    # 用“按行合并成矩形 → 取并集轮廓”的方式描边。
    # 以前用顶点边走边 pop 的写法，遇到斜边（圆 / 斜角）一个顶点会有两条出边，
    # dict 覆盖后轮廓会在半路断开，圆形元件就成了半个残缺多边形。
    path = QPainterPath()
    for y in range(gh):
        x = 0
        while x < gw:
            if not filled[y][x]:
                x += 1
                continue
            x0 = x
            while x < gw and filled[y][x]:
                x += 1
            path.addRect(QRectF(x0, y, x - x0, 1))
    path = path.simplified()
    loops = []
    for sub in path.toSubpathPolygons():
        if len(sub) >= 3:
            loops.append([(p.x(), p.y()) for p in sub])
    if not loops:
        return None
    loops.sort(key=lambda loop: abs(_polygon_area(loop)), reverse=True)
    loop = loops[0]
    pts = [(x * iw / float(gw), (gh - y) * ih / float(gh)) for x, y in loop]
    if pts and pts[0] == pts[-1]:
        pts = pts[:-1]
    return pts if len(pts) >= 3 else None


def _polygon_area(points):
    area = 0.0
    n = len(points)
    for i in range(n):
        x0, y0 = points[i]
        x1, y1 = points[(i + 1) % n]
        area += x0 * y1 - x1 * y0
    return area / 2.0


def _circle_outline(points, segments=36):
    """轮廓接近圆时换成正多边形（三维里就是圆柱），否则返回 None。

    三个条件：外接框近似正方、填充率≈π/4、各方向半径基本一致。
    只看 4πA/P² 不可靠——栅格描边的周长比真实圆长，圆度会掉到 0.6 左右。
    """
    if len(points) < 8:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    w = max(xs) - min(xs)
    h = max(ys) - min(ys)
    if w <= 1e-6 or h <= 1e-6:
        return None
    if not 0.78 <= w / h <= 1.28:
        return None
    area = abs(_polygon_area(points))
    if not 0.62 <= area / (w * h) <= 0.90:
        return None
    cx = (max(xs) + min(xs)) / 2.0
    cy = (max(ys) + min(ys)) / 2.0
    radii = [math.hypot(p[0] - cx, p[1] - cy) for p in points]
    mean = sum(radii) / len(radii)
    if mean <= 1e-6 or (max(radii) - min(radii)) / mean > 0.18:
        return None
    r = math.sqrt(area / math.pi)
    return [(cx + r * math.cos(2.0 * math.pi * i / segments),
             cy + r * math.sin(2.0 * math.pi * i / segments))
            for i in range(segments)]


def _rot_points(points, cx, cy, rot):
    if abs(rot) < 1e-9:
        return list(points)
    ang = math.radians(rot)
    ca, sa = math.cos(ang), math.sin(ang)
    return [(cx + (px - cx) * ca - (py - cy) * sa,
             cy + (px - cx) * sa + (py - cy) * ca) for px, py in points]


_OUTLINE_CACHE = {}


def _device_outline(db, device_id, iw, ih):
    """优先取手动绘制轮廓（__layout_geom__），否则从布局图透明通道描边。

    B2：结果按 (轮廓附件, 图片附件, 显示尺寸) 缓存——每次重建场景都重新
    解码布局图并做 120 格栅格描边，是“放元件特别卡”的主要来源之一。
    """
    if not device_id:
        return None
    from .device_dialog import (LAYOUT_ATT_PREFIX, LAYOUT_GEOM_PREFIX,
                                _attachment_bytes)
    try:
        gid = db.device_attachment_id(device_id, LAYOUT_GEOM_PREFIX)
        iid = db.device_attachment_id(device_id, LAYOUT_ATT_PREFIX)
    except (AttributeError, TypeError):
        return None
    key = (gid, iid, round(float(iw), 2), round(float(ih), 2))
    if key in _OUTLINE_CACHE:
        return _OUTLINE_CACHE[key]

    out = None
    if gid:
        try:
            _fn, blob = db.get_attachment(gid)
            data = json.loads(_attachment_bytes(blob).decode("utf-8", "ignore")
                              or "{}")
        except (ValueError, TypeError):
            data = {}
        polys = data.get("polys") or []
        best = None
        for poly in polys:
            pts = []
            for p in poly or []:
                if isinstance(p, (list, tuple)) and len(p) >= 2:
                    pts.append((float(p[0]), float(p[1])))
            if len(pts) < 3:
                continue
            if best is None or abs(_polygon_area(pts)) > abs(_polygon_area(best)):
                best = pts
        if best:
            xs = [p[0] for p in best]
            ys = [p[1] for p in best]
            w = max(1e-6, max(xs) - min(xs))
            h = max(1e-6, max(ys) - min(ys))
            out = [((p[0] - min(xs)) / w * iw, (p[1] - min(ys)) / h * ih)
                   for p in best]
    if out is None and iid:
        from .device_dialog import _load_image_data
        try:
            _fn, blob = db.get_attachment(iid)
        except (AttributeError, TypeError):
            blob = None
        if blob:
            pm = _load_image_data(blob)
            if not pm.isNull():
                out = _image_outline(pm.toImage(), iw, ih)
    _OUTLINE_CACHE[key] = out
    return out


def _item_footprint(db, item):
    """柜内布局项的二维占位尺寸（与 LayoutItem.unrotated_box 完全一致）。"""
    kind = item.get("kind") or "device"
    length = float(item.get("length") or 0)
    width = float(item.get("width") or 0)
    sw = float(item.get("single_w") or 0)
    sh = float(item.get("single_h") or 0)
    qty = max(1, int(item.get("quantity") or 1))
    dev = {}
    if kind == "rail35":
        return max(1.0, length), 35.0, dev
    if kind == "duct":
        return max(1.0, length), max(1.0, width), dev
    if kind == "draw":
        return max(1.0, sw), max(1.0, sh), dev
    if kind == "fixterm":
        # A8：固定端子按 9×35 单节并排（与 LayoutItem.unrotated_box 一致），
        # 否则这里会落到 device_id 分支取到 0×0，三维里整块零件直接消失。
        return FIXTERM_W * qty, FIXTERM_H, dev
    did = item.get("device_id")
    if did:
        dev = db.get_device_full(did) or {}
    if (dev.get("category") == "terminal") or (not dev and sw > 0):
        single_w = sw or float(dev.get("layout_w") or 0) or 12.0
        single_h = sh or float(dev.get("layout_h") or 0) or 43.137
        return terminal_total_width(qty, single_w), single_h, dev
    w = float(dev.get("layout_w") or 0) or sw
    h = float(dev.get("layout_h") or 0) or sh
    return w, h, dev


def _rot_rect(ix, iy, iw, ih, rot):
    """二维放置框（包围盒左下角 ix,iy）→ 未旋转矩形绕包围盒中心旋转后的四角。"""
    bw, bh = rotated_size(iw, ih, rot)
    cx, cy = ix + bw / 2.0, iy + bh / 2.0
    ang = math.radians(rot)
    ca, sa = math.cos(ang), math.sin(ang)
    out = []
    for dx, dy in ((-iw / 2.0, -ih / 2.0), (iw / 2.0, -ih / 2.0),
                   (iw / 2.0, ih / 2.0), (-iw / 2.0, ih / 2.0)):
        out.append((cx + dx * ca - dy * sa, cy + dx * sa + dy * ca))
    return out


def _face_prism(scene, face, points, depth, color, W, H, D, shell, n, zoff,
                base=(0.0, 0.0, 0.0)):
    """把面内多边形沿柜内方向挤出 depth 的实体（base 为贴板面偏移）。"""
    corners = [face_world(face, px, py, W, H, D, shell) for px, py in points]
    corners = [_add(_add(p, base), (0.0, 0.0, zoff)) for p in corners]
    scene.add_prism(corners, _mul(n, -max(0.1, depth)), color, face)


RAIL35_DEPTH = 7.8        # 标准 35mm 顶帽导轨总高
COL_FIXTERM_DETAIL = (0xb2, 0xb7, 0xbb)   # A4：固定端子压块 / 卡脚深色区分


RAIL35_TOP_T = 1.3        # 顶面料厚
RAIL35_FOOT_T = 1.4       # 底部翻边料厚
RAIL35_WALL_T = 2.0       # 立壁料厚
RAIL35_INNER_W = 25.0     # 两侧立壁内侧净宽（标准 25mm）


def _extrude_profile(scene, face, ix, iy, length, profile, color,
                     W, H, D, shell, n, zoff, base, x0=0.0,
                     rot=0.0, cx=None, cy=None):
    """把截面轮廓 (横宽 y, 离安装面深度 d) 沿导轨长度方向挤出成闭合实体。

    轮廓直接描述标准型材的截面（顶面 / 斜肩 / 立壁 / 底翻边），
    比用若干轴对齐盒子拼出来的“C 形”更接近实物，也不会缺面。
    rot / cx / cy：E2，导轨线槽在版面内的旋转（绕旋转后包围盒中心）。
    """
    def to_world(x, y, d):
        lx, ly = ix + x0 + x, iy + y
        if abs(rot) > 1e-9 and cx is not None:
            lx, ly = _rot_points([(lx, ly)], cx, cy, rot)[0]
        p = face_world(face, lx, ly, W, H, D, shell)
        p = _add(_add(p, base), (0.0, 0.0, zoff))
        return _add(p, _mul(n, -d))

    start = [to_world(0.0, y, d) for y, d in profile]
    extrude = _sub(to_world(length, 0.0, 0.0), to_world(0.0, 0.0, 0.0))
    scene.add_poly_prism(start, extrude, color, face)


def _add_rail35(scene, face, ix, iy, length, W, H, D, shell, n, zoff,
                base=(0.0, 0.0, 0.0), rot=0.0):
    """DN35 标准顶帽式导轨（标准截面：顶帽朝外、两侧翻边、中间下凹槽）。

    截面坐标：y = 35mm 横宽方向，d = 从安装板表面向柜内的深度。
    A5：按标准安装姿态 180° 旋转（d' = 7.8 - d）——
    - 平整的 35 宽底板贴安装板（d = 0..1.3），腰孔在底板内侧；
    - 两侧斜肩向柜内收进到 25 净宽的立壁；
    - 两侧翻边位于最外侧（d = 6.4..7.8），中间形成下凹槽；
    这样从柜内看到的是带凹槽的开口面，而不是反装的平板。
    """
    length = max(1.0, length)
    half = RAIL35_INNER_W / 2.0                 # 12.5
    wall_out = half + RAIL35_WALL_T             # 14.5（立壁外沿距中线）
    y0 = 17.5 - wall_out                        # 3.0
    y1 = 17.5 + wall_out                        # 32.0
    footer = 17.5 - half                        # 5.0
    footer_r = 17.5 + half                      # 30.0
    top_bottom = RAIL35_DEPTH - RAIL35_TOP_T    # 6.5
    wall_top = top_bottom - 1.5                 # 斜肩与立壁交线（5.0）
    chamfer = RAIL35_FOOT_T                     # 1×45° 倒角

    solids = [
        # 顶面（旋转后贴安装板）
        [(0.0, top_bottom), (35.0, top_bottom),
         (35.0, RAIL35_DEPTH), (0.0, RAIL35_DEPTH)],
        # 左斜肩
        [(0.0, top_bottom), (y0, wall_top), (y0, top_bottom)],
        # 右斜肩
        [(y1, wall_top), (y1, top_bottom), (35.0, top_bottom)],
        # 左立壁
        [(y0, RAIL35_FOOT_T), (footer, RAIL35_FOOT_T),
         (footer, wall_top), (y0, wall_top)],
        # 右立壁
        [(footer_r, RAIL35_FOOT_T), (y1, RAIL35_FOOT_T),
         (y1, wall_top), (footer_r, wall_top)],
        # 左底翻边（外侧下角倒角）
        [(chamfer, 0.0), (footer, 0.0), (footer, RAIL35_FOOT_T),
         (0.0, RAIL35_FOOT_T)],
        # 右底翻边（外侧下角倒角）
        [(footer_r, 0.0), (35.0 - chamfer, 0.0),
         (35.0, RAIL35_FOOT_T), (footer_r, RAIL35_FOOT_T)],
    ]

    def flip(profile):
        # A5：整体绕长度轴旋转 180°，翻边朝柜内、底板贴安装板
        return [(y, RAIL35_DEPTH - d) for y, d in profile]

    # E2：导轨旋转（含 90°/270° 时包围盒宽高互换）
    bw, bh = rotated_size(length, 35.0, rot)
    rcx, rcy = ix + bw / 2.0, iy + bh / 2.0
    local_ix, local_iy = rcx - length / 2.0, rcy - 35.0 / 2.0
    for profile in solids:
        _extrude_profile(scene, face, local_ix, local_iy, length,
                         flip(profile), COL_RAIL,
                         W, H, D, shell, n, zoff, base,
                         rot=rot, cx=rcx, cy=rcy)

    # 腰孔：长边 12 沿导轨长度方向（X），短边 4.8 沿 35mm 截面方向；
    # 旋转后腰孔位于贴板底板的内表面（d = 1.3 + 0.15），从凹槽内可见。
    margin = RAIL_HOLE_LONG / 2.0 + 4.0
    centers = []
    cx = local_ix + margin
    while cx <= local_ix + length - margin + 1e-6:
        centers.append(cx)
        cx += RAIL_HOLE_PITCH
    if not centers and length >= 2.0 * RAIL_HOLE_LONG:
        centers = [local_ix + length / 2.0]
    for cx in centers:
        cy = local_iy + 17.5
        outline = _rounded_rect_pts(cx - RAIL_HOLE_LONG / 2.0,
                                    cy - RAIL_HOLE_SHORT / 2.0,
                                    cx + RAIL_HOLE_LONG / 2.0,
                                    cy + RAIL_HOLE_SHORT / 2.0,
                                    RAIL_HOLE_SHORT / 2.0)
        pts = [face_world(face, px, py, W, H, D, shell)
               for px, py in _rot_points(outline, rcx, rcy, rot)]
        pts = [_add(_add(_add(p, base), (0.0, 0.0, zoff)),
                    _mul(n, -(RAIL35_TOP_T + 0.15))) for p in pts]
        scene.add_quad(pts, COL_HOLE, _mul(n, -1.0), face)


def _add_duct(scene, face, ix, iy, length, width, W, H, D, shell, n, zoff,
              base=(0.0, 0.0, 0.0), rot=0.0):
    """线槽三维实体：U 形截面，开口朝安装板一侧（相对旧实现旋转 180°）。

    截面 (y=宽度方向, d=离安装面深度)：
    - 侧壁料厚 wall，底板位于最外侧 d = width - wall..width；
    - 开口一侧在 d = 0（贴安装板），因此从柜内看到的是线槽的封闭背面；
    - 两端各加一块整截面封板，端面不再露出薄片“钩子”。
    """
    length = max(1.0, length)
    width = max(1.0, width)
    depth = width
    wall = max(0.8, min(2.0, width * 0.08))
    if wall * 2.5 >= width:
        wall = width * 0.2

    # U 形截面：从贴板侧（d=0）开口，底板在最外侧（d=depth）
    profile = [
        (0.0, 0.0), (0.0, depth), (width, depth), (width, 0.0),
        (width - wall, 0.0), (width - wall, depth - wall),
        (wall, depth - wall), (wall, 0.0),
    ]
    # E2：线槽旋转（含 90°/270° 时包围盒宽高互换）
    bw, bh = rotated_size(length, width, rot)
    rcx, rcy = ix + bw / 2.0, iy + bh / 2.0
    local_ix, local_iy = rcx - length / 2.0, rcy - width / 2.0
    _extrude_profile(scene, face, local_ix, local_iy, length, profile, COL_DUCT,
                     W, H, D, shell, n, zoff, base,
                     rot=rot, cx=rcx, cy=rcy)

    # 两端整截面封板（与开口方向无关，端面完整闭合）
    cap = [(0.0, 0.0), (width, 0.0), (width, depth), (0.0, depth)]
    _extrude_profile(scene, face, local_ix, local_iy, wall, cap, COL_DUCT,
                     W, H, D, shell, n, zoff, base,
                     rot=rot, cx=rcx, cy=rcy)
    _extrude_profile(scene, face, local_ix, local_iy, wall, cap, COL_DUCT,
                     W, H, D, shell, n, zoff, base,
                     x0=max(0.0, length - wall),
                     rot=rot, cx=rcx, cy=rcy)


def _rot_rect_about(x0, y0, x1, y1, cx, cy, rot):
    """把面内矩形绕任意中心 (cx, cy) 旋转（端子排分节标记共用整体中心）。"""
    ang = math.radians(rot)
    ca, sa = math.cos(ang), math.sin(ang)
    out = []
    for px, py in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        dx, dy = px - cx, py - cy
        out.append((cx + dx * ca - dy * sa, cy + dx * sa + dy * ca))
    return out


def _note_style(item):
    """文字备注样式：points 存 {"text","size","color","font"}。"""
    style = item.get("points")
    if isinstance(style, str):
        try:
            style = json.loads(style or "{}")
        except (json.JSONDecodeError, TypeError):
            style = {}
    if not isinstance(style, dict):
        style = {}
    text = style.get("text")
    if text is None:
        text = item.get("label") or ""
    try:
        size = float(style.get("size") or 12.0)
    except (TypeError, ValueError):
        size = 12.0
    return {"text": str(text), "size": max(1.0, size),
            "color": style.get("color") or "#212121",
            "font": style.get("font") or "Microsoft YaHei", **text_format(style)}


def _hex_rgb(text, fallback=(0x21, 0x21, 0x21)):
    try:
        col = QColor(str(text or ""))
        if col.isValid():
            return (col.red(), col.green(), col.blue())
    except (TypeError, ValueError):
        pass
    return fallback


def _add_layout_items(scene, db, store, cabinet_id, face, W, H, D, shell, zoff,
                      base=(0.0, 0.0, 0.0), ox=0.0, oy=0.0, *, preview=False,
                      mesh_decimation=0):
    """把某个面的柜内零部件加入三维场景。

    二维布局坐标以「安装板左下角」为原点；三维里面板在板面内居中，
    因此必须加上面板偏移 (ox, oy)，元件才会真正落在安装板表面上。
    """
    n = face_normal(face)
    for item in store.layout_items(cabinet_id, face):
        iw, ih, dev = _item_footprint(db, item)
        ix = float(item.get("x") or 0) + ox
        iy = float(item.get("y") or 0) + oy
        kind = item.get("kind") or "device"
        if kind == "note":
            style = _note_style(item)
            lines = [ln for ln in style["text"].splitlines()] or [""]
            anchor = face_world(face, ix + iw / 2.0, iy + ih / 2.0,
                                W, H, D, shell)
            anchor = _add(_add(anchor, base), (0.0, 0.0, zoff))
            anchor = _add(anchor, _mul(n, -0.6))
            scene.texts.append({
                "anchor": anchor,
                "lines": lines,
                "color": _hex_rgb(style["color"]),
                "size": style["size"],
                "normal": _mul(n, -1.0),
                "font": style["font"], **text_format(style)})
            continue
        # E4：二维 QPainter 正角是顺时针，三维面内坐标 Y 向上，
        # 因此这里取反，二维与三维同角度同方向。
        rot = -(float(item.get("rotation") or 0)
                + float((dev or {}).get("layout_rot") or 0))
        if kind == "rail35" and iw > 0:
            _add_rail35(scene, face, ix, iy, iw, W, H, D, shell, n, zoff, base,
                        rot=rot)
            continue
        if kind == "duct" and iw > 0 and ih > 0:
            _add_duct(scene, face, ix, iy, iw, ih, W, H, D, shell, n, zoff, base,
                      rot=rot)
            continue
        if kind == "fixterm" and iw > 0 and ih > 0:
            mesh = None if preview else fixterm_mesh()
            if not mesh:
                corners = _rot_rect(ix, iy, iw, ih, rot)
                _face_prism(scene, face, corners, FIXTERM_D, COL_PART,
                            W, H, D, shell, n, zoff, base)
                continue
            qty = max(1, int(item.get("quantity") or 1))
            sw = iw / float(qty)
            bw, bh = rotated_size(iw, ih, rot)
            section_w, section_h = rotated_size(sw, ih, rot)
            cx, cy = ix + bw / 2, iy + bh / 2
            ca, sa = math.cos(math.radians(rot)), math.sin(math.radians(rot))
            mount = _add(base, _mul(n, -RAIL35_DEPTH))
            for index in range(qty):
                offset = (index + 0.5) * sw - iw / 2
                x = cx + offset * ca - section_w / 2
                y = cy + offset * sa - section_h / 2
                _add_stp_part(scene, mesh, face, x, y, sw, ih, W, H, D, shell, n, zoff,
                              mount, rot, detail_color=COL_FIXTERM_DETAIL, preserve_depth=True,
                              step_filename=os.path.basename(FIXTERM_STP))
            continue
        if iw <= 0 or ih <= 0:
            continue
        # D1：二维里 x/y 记录的是“旋转后包围盒”的左下角，
        # 三维必须用同一个包围盒中心来旋转，否则二维一转三维就偏。
        bw, bh = rotated_size(iw, ih, rot)
        cx, cy = ix + bw / 2.0, iy + bh / 2.0
        x0, y0 = cx - iw / 2.0, cy - ih / 2.0
        label_depth = 12.2
        is_term = dev.get("category") == "terminal"
        qty = max(1, int(item.get("quantity") or 1)) if is_term else 1
        section_w = iw / qty
        ca, sa = math.cos(math.radians(rot)), math.sin(math.radians(rot))
        mesh = (None if preview else
                _stp_mesh(db, item.get("device_id"),
                          max_faces=mesh_decimation or None))
        if mesh:
            from .device_dialog import LAYOUT_ATT_PREFIX, LAYOUT_SRC_STP
            prefix = LAYOUT_ATT_PREFIX + LAYOUT_SRC_STP
            filename = next((att["filename"][len(prefix):]
                             for att in dev.get("attachments", ())
                             if (att.get("filename") or "").startswith(prefix)), "")
            section_bw, section_bh = rotated_size(section_w, ih, rot)
            for index in range(qty):
                delta = (index + 0.5) * section_w - iw / 2
                sx, sy = cx + delta * ca, cy + delta * sa
                label_depth = _add_stp_part(
                    scene, mesh, face, sx - section_bw / 2, sy - section_bh / 2,
                    section_w, ih, W, H, D, shell, n, zoff, base, rot,
                    preserve_depth=True, step_filename=filename) + 0.4
        else:
            depth = 0.0
            try:
                depth = float(db.device_layout_depth(item.get("device_id")) or 0)
            except (AttributeError, TypeError, ValueError):
                depth = 0.0
            if depth <= 0:
                depth = max(10.0, min(60.0, ih * 0.8)) if is_term else 10.0
            if kind == "draw" and int(item.get("part_id") or 0) < 0:
                depth = max(0.0, float(item.get("length") or 0))
            label_depth = depth + 0.2
            # B12：按布局图实际轮廓（圆形元件 → 圆柱近似）生成，
            # 无法取轮廓时退回矩形；端子排用标准长条盒体，不取照片轮廓。
            outline = None if is_term else _device_outline(
                db, item.get("device_id"), iw, ih)
            if outline:
                outline = _circle_outline(outline) or outline
                if preview and len(outline) > 32:
                    reduced = _rdp_closed([(x, y, 0.0) for x, y in outline],
                                          min(0.2, min(iw, ih) / 80))
                    if len(reduced) >= 3:
                        outline = [(x, y) for x, y, _ in reduced]
                corners = [(x0 + px, y0 + py) for px, py in outline]
                corners = _rot_points(corners, cx, cy, rot)
            elif abs(rot) > 1e-6:
                corners = _rot_rect_about(x0, y0, x0 + iw, y0 + ih,
                                          cx, cy, rot)
            else:
                corners = [(x0, y0), (x0 + iw, y0),
                           (x0 + iw, y0 + ih), (x0, y0 + ih)]
            _face_prism(scene, face, corners, depth, COL_PART, W, H, D, shell,
                        n, zoff, base)
        name = str(item.get("label") or item.get("device_name")
                   or (dev or {}).get("name") or "").strip()
        # 端子排：每一节单独标注序号（1..qty），便于对照二维图
        if is_term and qty > 1 and not (mesh or preview):
            # A7：三维里每节之间画出可见分界（深色细条，贴在元件外表面）
            sw = iw / float(qty)
            for idx in range(1, qty):
                sx = ix + idx * sw
                quad = [(sx - 0.3, iy + 0.6), (sx + 0.3, iy + 0.6),
                        (sx + 0.3, iy + ih - 0.6), (sx - 0.3, iy + ih - 0.6)]
                if abs(rot) > 1e-6:
                    quad = _rot_points(quad, cx, cy, rot)
                _face_prism(scene, face, quad, depth + 0.35, (0x60, 0x60, 0x60),
                            W, H, D, shell, n, zoff, base)
        if is_term and qty > 0:
            sw = iw / float(qty)
            for idx in range(qty):
                delta = (idx + 0.5) * sw - iw / 2
                anchor = face_world(face, cx + delta * ca, cy + delta * sa, W, H, D, shell)
                anchor = _add(_add(anchor, base), (0.0, 0.0, zoff))
                anchor = _add(anchor, _mul(n, -(label_depth + 0.4)))
                scene.texts.append({
                    "anchor": anchor, "lines": [str(idx + 1)],
                    "color": (55, 71, 79),
                    "size": max(2.4, min(5.0, min(sw, ih) * 0.4)),
                    "normal": _mul(n, -1.0),
                    "role": "pin_number"})
            if name:
                anchor = face_world(face, cx, iy + ih * 0.9, W, H, D, shell)
                anchor = _add(_add(anchor, base), (0.0, 0.0, zoff))
                anchor = _add(anchor, _mul(n, -(label_depth + 0.8)))
                scene.texts.append({
                    "anchor": anchor, "lines": [name],
                    "color": (55, 71, 79),
                    "size": max(2.4, min(4.6, ih * 0.28)),
                    "normal": _mul(n, -1.0),
                    "role": "part_name"})
        elif name:
            anchor = face_world(face, cx, iy + ih / 2.0, W, H, D, shell)
            # 文字贴在元件朝柜内的外表面（略再外移），保证不被自身遮挡
            anchor = _add(anchor, _mul(n, -label_depth))
            anchor = _add(_add(anchor, base), (0.0, 0.0, zoff))
            scene.texts.append({
                "anchor": anchor, "lines": [name],
                "color": (55, 71, 79),
                "size": max(3.0, min(6.0, min(iw, ih) * 0.22)),
                "normal": _mul(n, -1.0),
                "role": "part_name"})


def _scene_bounds(scene, W, D, H):
    points = [p for q in scene.quads for p in q["pts"]]
    points.extend(p for patch in scene.patches for p in patch["outline"])
    if points:
        axes = (0, 1, 2)
        scene.bounds = (tuple(min(p[i] for p in points) for i in axes)
                        + tuple(max(p[i] for p in points) for i in axes))
    else:
        scene.bounds = (0.0, 0.0, 0.0, W, D, H)
    return scene


def build_face_scene(db, store, cabinet_id, face, cut_holes=True,
                     show_dims=False, show_hole_text=False, *,
                     layout_preview=False, hole_preview_tolerance=0.0,
                     mesh_decimation=0):
    """B7：只生成当前版面（安装板 + 零部件 + 孔/标注）的三维，不含柜壳。

    cut_holes：安装板是否真正挖孔（默认开）；版面预览不画尺寸/孔尺寸文字。
    """
    scene = Scene()
    if cabinet_id is None or not face:
        return scene
    cab = db.get_cabinet(cabinet_id) or {}
    W, H, D = cabinet_dims(cab)
    if W <= 0 or H <= 0 or D <= 0:
        return scene
    shell = store.shell_config(cabinet_id)
    conf = store.face_config(cabinet_id, face) or {}
    bw, bh = face_hole_size(cab, face, conf, shell)
    if bw <= 0 or bh <= 0:
        return _scene_bounds(scene, W, D, H)
    n = face_normal(face)
    has_panel = bool(conf.get("has_panel")) and face not in FRAME_FACE_NAMES
    panel_t = panel_thickness(conf)
    holes = store.holes(cabinet_id, face)
    if hole_preview_tolerance > 0:
        holes = [_preview_hole(hole, hole_preview_tolerance)
                 for hole in holes]
    ox = oy = 0.0
    if has_panel:
        pw = float(conf.get("panel_w") or 0)
        ph = float(conf.get("panel_h") or 0)
        if pw > 0 and ph > 0:
            if face in ("front", "front_left", "front_right"):
                base = (0.0, 0.0, 0.0)
            else:
                base = _mul(n, -SHELL_T)
            corners = [face_world(face, (bw - pw) / 2.0, (bh - ph) / 2.0,
                                  W, H, D, shell),
                       face_world(face, (bw + pw) / 2.0, (bh - ph) / 2.0,
                                  W, H, D, shell),
                       face_world(face, (bw + pw) / 2.0, (bh + ph) / 2.0,
                                  W, H, D, shell),
                       face_world(face, (bw - pw) / 2.0, (bh + ph) / 2.0,
                                  W, H, D, shell)]
            corners = [_add(p, base) for p in corners]
            if cut_holes:
                outlines = _panel_hole_outlines(face, holes, W, H, D, shell,
                                                pw, ph, bw, bh, panel_t)
                _add_plate_with_holes(scene, "panel:" + face, corners,
                                      _mul(n, -panel_t), COL_PANEL, outlines)
            else:
                scene.add_prism(corners, _mul(n, -panel_t), COL_PANEL,
                                "panel:" + face)
            ox, oy = (bw - pw) / 2.0, (bh - ph) / 2.0
    parts_base = _face_parts_base(face, has_panel, panel_t=panel_t)
    _add_layout_items(scene, db, store, cabinet_id, face, W, H, D, shell, 0.0,
                      parts_base, ox, oy, preview=layout_preview,
                      mesh_decimation=mesh_decimation)
    dims = store.dims(cabinet_id, face)
    if holes or dims:
        _add_face_markup(scene, face, holes, W, H, D, shell, bw, bh, dims,
                         has_panel, show_dims=show_dims,
                         show_hole_text=show_hole_text,
                         skip_cut_holes=cut_holes and has_panel)
    return _scene_bounds(scene, W, D, H)


def _preview_hole(hole, tolerance):
    """仅抽稀预览副本里的密集轮廓，项目与导出继续使用原始顶点。"""
    if hole.get("kind") not in ("imported", "custom"):
        return hole
    points = hole.get("points") or []
    if isinstance(points, str):
        try:
            points = json.loads(points)
        except (ValueError, TypeError):
            return hole
    # 公用的轮廓抽稀以三维点为输入；这里在孔自身的平面内计算。
    scale = abs(float(hole.get("scale") or 1))
    # 小孔的误差再按尺寸收紧，避免窄槽在预览里被抹平。
    size = min(float(hole.get("w") or 0), float(hole.get("h") or 0))
    rings = hole_contours(points)
    if not any(len(ring) > 32 for ring in rings):
        return hole
    result = []
    for ring in rings:
        if len(ring) > 32:
            reduced = _rdp_closed([(x, y, 0.0) for x, y in ring], min(tolerance / scale, size / 80))
            if len(reduced) >= 3:
                ring = [(x, y) for x, y, _ in reduced]
        result.append(ring)
    return {**hole, "points": {"contours": result} if isinstance(points, dict) else result[0]}


def build_scene(db, store, cabinet_id, door_open=None, show_dims=True,
                show_hole_text=True, show_labels=True, include_parts=True,
                cut_holes=True, *, hole_preview_tolerance=0.0,
                layout_preview=False, mesh_decimation=0):
    """把柜体 / 柜壳 / 各面孔与柜内零件组装成可投影的 Scene。"""
    scene = Scene()
    if cabinet_id is None:
        return scene
    cab = db.get_cabinet(cabinet_id) or {}
    W, H, D = cabinet_dims(cab)
    if W <= 0 or H <= 0 or D <= 0:
        return scene
    holes_by_face = {}

    def face_holes(face):
        if face not in holes_by_face:
            records = store.holes(cabinet_id, face)
            holes_by_face[face] = (
                [_preview_hole(hole, hole_preview_tolerance) for hole in records]
                if hole_preview_tolerance > 0 else records)
        return holes_by_face[face]

    shell = store.shell_config(cabinet_id)
    if door_open is not None:
        shell = dict(shell)
        shell["door_open"] = float(door_open)
    elif not shell.get("door_open"):
        # 旧数据里 door_open=0 是历史默认值，按“默认开启 30°”处理
        shell = dict(shell)
        shell["door_open"] = DOOR_OPEN_DEFAULT

    t = SHELL_T
    zoff = 0.0
    if shell.get("base_on"):
        bh = max(0.0, float(shell.get("base_h") or 0))
        # 底座与地面平齐：宽 / 深跟随柜体，仅高度可调
        scene.add_box(0.0, 0.0, 0.0, W, D, bh, COL_BASE)
        zoff = bh

    # 柜壳板面和孔一起随底座抬高，保留柜壳的独立面标识。
    shell_boxes = {
        "back": (0, D - t, zoff, W, D, zoff + H),
        "left": (0, 0, zoff, t, D, zoff + H),
        "right": (W - t, 0, zoff, W, D, zoff + H),
        "top": (0, 0, zoff + H - t, W, D, zoff + H),
        "bottom": (0, 0, zoff, W, D, zoff + t),
    }
    cut_shell_faces = set()
    for face, bounds in shell_boxes.items():
        surface = "shell:" + face
        outlines = (_shell_hole_outlines(face, face_holes(face), cab, shell, W, H, D, zoff)
                    if cut_holes else [])
        if not outlines:
            scene.add_box(*bounds, COL_SHELL, surface)
            continue
        normal = face_normal(face)
        corners = next(quad for quad in box_quads(*bounds) if _quad_normal(quad) == normal)
        _add_plate_with_holes(scene, surface, corners, _mul(normal, -t), COL_SHELL, outlines)
        cut_shell_faces.add(face)

    # 门 / 盖板（正面孔直接在门板上挖孔，随门板旋转）
    f_faces = front_faces(shell)
    front_conf = store.face_config(cabinet_id, "front")
    front_bw, front_bh = face_hole_size(cab, "front", front_conf, shell)
    # 只有「正面」仍是当前门板面时才把正面孔画到门上。
    # 切到双开门后正面已拆成主左 / 主右，旧正面孔不能再投影到新门扇上。
    front_holes = face_holes("front") if "front" in f_faces else []
    # 双开门：主左 / 主右两个门扇各自的孔
    leaf_holes = {key: face_holes(key)
                  for key in f_faces if key != "front"}
    if zoff:
        _add_door_offset(scene, shell, W, H, D, zoff, front_holes,
                         front_bw, front_bh, leaf_holes)
    else:
        _add_door(scene, shell.get("door_mode") or "none", W, H, D, shell,
                  front_holes, front_bw, front_bh, leaf_holes)
    # 边框（可打孔载体）：固定在柜体背面，属于柜体骨架，不随门开合旋转
    if shell.get("frame_on"):
        fw = max(0.0, float(shell.get("frame_w") or 0))
        fr = max(0.0, float(shell.get("frame_r") or 0))
        ft = 4.0
        for side in shell.get("frame_sides") or []:
            if fw <= 0:
                continue
            face = "frame_%s" % side
            if side == "left":
                x0, z0, x1, z1 = -fw, zoff, 0.0, zoff + H
            elif side == "right":
                x0, z0, x1, z1 = W, zoff, W + fw, zoff + H
            elif side == "top":
                x0, z0, x1, z1 = 0.0, zoff + H, W, zoff + H + fw
            else:
                x0, z0, x1, z1 = 0.0, zoff - fw, W, zoff
            if fr > 0 and min(x1 - x0, z1 - z0) > 2.0:
                pts = _rounded_rect_pts(x0, z0, x1, z1, fr)
                scene.add_poly_prism([(px, D, pz) for px, pz in pts],
                                     (0.0, ft, 0.0), COL_FRAME, face)
            else:
                scene.add_box(x0, D, z0, x1, D + ft, z1, COL_FRAME, face)

    # 柜门边框：独立固定框，固定在柜体正面，不随柜门开合旋转
    df = door_frame_width(shell)
    if df > 0:
        gap = max(0.0, float(shell.get("door_gap") or 0))
        mode = shell.get("door_mode") or "none"
        if mode in ("double", "double_same"):
            half = max(1.0, (W - gap) / 2.0)
            leaf_boxes = [(0.0, half, gap, H - gap),
                          (W - half, W, gap, H - gap)]
        elif mode in ("left", "right"):
            leaf_boxes = [(0.0, W, gap, H - gap)]
        else:
            leaf_boxes = [(0.0, W, 0.0, H)]
        for x0, x1, z0, z1 in leaf_boxes:
            if (x1 - x0) <= 2.0 * df or (z1 - z0) <= 2.0 * df:
                continue
            for bx0, bx1, bz0, bz1 in (
                    (x0, x1, z0, z0 + df), (x0, x1, z1 - df, z1),
                    (x0, x0 + df, z0 + df, z1 - df),
                    (x1 - df, x1, z0 + df, z1 - df)):
                scene.add_box(bx0, -2.0, zoff + bz0, bx1, 0.0, zoff + bz1,
                              COL_DOOR_FRAME, "front")

    # 各面安装板 + 柜内零件 + 孔
    faces = [f for f, _n in FACE_NAMES.items() if f != "front"]
    faces += f_faces
    faces += shell_frame_faces(shell)
    for face in faces:
        conf = store.face_config(cabinet_id, face)
        bw, bh = face_hole_size(cab, face, conf, shell)
        if bw <= 0 or bh <= 0:
            continue
        has_panel = bool(conf.get("has_panel"))
        panel_t = panel_thickness(conf)
        panel_drawn = (include_parts and has_panel
                       and face not in FRAME_FACE_NAMES)
        # 安装板：贴着柜壳内表面朝柜内突出，厚度取该面配置（默认 5mm）；
        # 门面没有柜壳，直接从门板平面朝内突出。
        # A1：安装板属于柜内布局，孔位图三维（include_parts=False）必须完全排除。
        if panel_drawn:
            pw = float(conf.get("panel_w") or 0)
            ph = float(conf.get("panel_h") or 0)
            if pw > 0 and ph > 0:
                n = face_normal(face)
                inward = _mul(n, -panel_t)
                # 门面没有柜壳（正面是开口），直接从门板平面朝内；
                # 其余面先退到柜壳内表面，再按配置厚度朝柜内突出。
                if face in ("front", "front_left", "front_right"):
                    base = (0.0, 0.0, 0.0)
                else:
                    base = _mul(n, -t)
                corners = [face_world(face, (bw - pw) / 2.0, (bh - ph) / 2.0, W, H, D, shell),
                           face_world(face, (bw + pw) / 2.0, (bh - ph) / 2.0, W, H, D, shell),
                           face_world(face, (bw + pw) / 2.0, (bh + ph) / 2.0, W, H, D, shell),
                           face_world(face, (bw - pw) / 2.0, (bh + ph) / 2.0, W, H, D, shell)]
                corners = [_add(_add(p, base), (0, 0, zoff)) for p in corners]
                holes_f = face_holes(face)
                if cut_holes:
                    outlines = _panel_hole_outlines(face, holes_f, W, H, D,
                                                    shell, pw, ph, bw, bh,
                                                    panel_t)
                    _add_plate_with_holes(scene, "panel:" + face, corners, inward,
                                          COL_PANEL, outlines)
                else:
                    scene.add_prism(corners, inward, COL_PANEL, "panel:" + face)
                ix, iy = (bw - pw) / 2.0, (bh - ph) / 2.0
            else:
                ix = iy = 0.0
        else:
            ix = iy = 0.0
        # 柜内零部件：有 STP 模型时生成实体，否则用与二维同尺寸的轮廓占位
        parts_base = _face_parts_base(face, bool(conf.get("has_panel")),
                                      panel_t=panel_t)
        if include_parts:
            _add_layout_items(scene, db, store, cabinet_id, face, W, H, D, shell,
                              zoff, parts_base, ix, iy,
                              preview=layout_preview,
                              mesh_decimation=mesh_decimation)
        # 孔 / 刻线 / 尺寸标注
        holes = face_holes(face)
        dims = store.dims(cabinet_id, face)
        if holes or dims:
            skip_cut_holes = face in cut_shell_faces or (cut_holes and panel_drawn and face in f_faces)
            if zoff:
                _add_face_markup_shift(scene, face, holes, W, H, D, shell, zoff,
                                       bw, bh, dims, panel_drawn,
                                       show_dims=show_dims,
                                       show_hole_text=show_hole_text,
                                       skip_cut_holes=skip_cut_holes)
            else:
                _add_face_markup(scene, face, holes, W, H, D, shell, bw, bh,
                                 dims, panel_drawn,
                                 show_dims=show_dims,
                                 show_hole_text=show_hole_text,
                                 skip_cut_holes=skip_cut_holes)

    # 3D 引线标注：锚点必须落在柜内可见表面上（贴在安装板朝柜内一侧），
    # 否则从柜外看会透过柜壳显示在柜体外面。
    for lab in (store.labels(cabinet_id) if show_labels else []):
        face = lab.get("face") or "front"
        n = face_normal(face)
        anchor = face_world(face, float(lab.get("x") or 0),
                            float(lab.get("y") or 0), W, H, D, shell)
        if face in ("front", "front_left", "front_right"):
            anchor = _add(anchor, _mul(n, 1.0))
        else:
            conf = store.face_config(cabinet_id, face) or {}
            depth = (SHELL_T + (panel_thickness(conf)
                                if conf.get("has_panel") else 0.0) + 1.0)
            anchor = _add(anchor, _mul(n, -depth))
        anchor = _add(anchor, (0.0, 0.0, zoff))
        scene.labels.append({
            "anchor": anchor,
            "text": lab.get("text") or "",
            "dx": float(lab.get("bubble_dx") or 40),
            "dy": float(lab.get("bubble_dy") or 40),
            "normal": _mul(n, -1.0),
        })

    return _scene_bounds(scene, W, D, zoff + H)


def _add_door_offset(scene, shell, W, H, D, zoff, holes=None, bw=None, bh=None,
                     leaf_holes=None):
    """有底座时：门的坐标整体抬高。"""
    tmp = Scene()
    _add_door(tmp, shell.get("door_mode") or "none", W, H, D, shell,
              holes, bw, bh, leaf_holes)
    for q in tmp.quads:
        scene.add_quad([_add(p, (0, 0, zoff)) for p in q["pts"]],
                       q["color"], q["normal"], q.get("face"), body=q.get("body"))
    for pt in tmp.patches:
        scene.add_patch([_add(p, (0, 0, zoff)) for p in pt["outline"]],
                        [[_add(p, (0, 0, zoff)) for p in h]
                         for h in pt["holes"]],
                        pt["color"], pt["normal"], pt.get("face"), body=pt.get("body"))
    for ln in tmp.lines:
        out = {"p1": _add(ln["p1"], (0, 0, zoff)),
               "p2": _add(ln["p2"], (0, 0, zoff)),
               "color": ln["color"], "width": ln["width"],
               "normal": ln.get("normal")}
        if ln.get("dash"):
            out["dash"] = True
        scene.lines.append(out)
    for tx in tmp.texts:
        out = {"anchor": _add(tx["anchor"], (0, 0, zoff)),
               "lines": list(tx["lines"]),
               "color": tx["color"], "size": tx["size"],
               "normal": tx.get("normal")}
        for key in ("font", "role"):
            if tx.get(key):
                out[key] = tx[key]
        scene.texts.append(out)


def _add_face_markup_shift(scene, face, holes, W, H, D, shell, zoff,
                           bw=None, bh=None, dims=None, panel=False,
                           show_dims=True, show_hole_text=True,
                           skip_cut_holes=False):
    tmp = Scene()
    _add_face_markup(tmp, face, holes, W, H, D, shell, bw, bh, dims, panel,
                     show_dims=show_dims, show_hole_text=show_hole_text,
                     skip_cut_holes=skip_cut_holes)
    for q in tmp.quads:
        scene.add_quad([_add(p, (0, 0, zoff)) for p in q["pts"]],
                       q["color"], q["normal"], q.get("face"))
    for ln in tmp.lines:
        out = {"p1": _add(ln["p1"], (0, 0, zoff)),
               "p2": _add(ln["p2"], (0, 0, zoff)),
               "color": ln["color"], "width": ln["width"],
               "normal": ln.get("normal")}
        if ln.get("dash"):
            out["dash"] = True
        scene.lines.append(out)
    for tx in tmp.texts:
        out = {"anchor": _add(tx["anchor"], (0, 0, zoff)),
               "lines": list(tx["lines"]),
               "color": tx["color"], "size": tx["size"],
               "normal": tx.get("normal")}
        if tx.get("font"):
            out["font"] = tx["font"]
        if tx.get("role"):
            out["role"] = tx["role"]
        scene.texts.append(out)


# ========================================================================
# 相机与绘制
# ========================================================================
# 三维鼠标手势的唯一权威参数：孔位图 / 柜内布局 / 零部件布局图等所有
# Cabinet3DView 都通过这些函数换算，禁止在各窗口里另写方向或灵敏度。
VIEW_ROTATE_SENSITIVITY = 0.012   # 左键拖动：每像素旋转弧度
VIEW_PAN_SPEED = 0.9              # 中键拖动：每像素平移的世界单位（除以缩放）
GESTURE_SETTINGS_ORG = "laojuzhitu"
GESTURE_SETTINGS_APP = "hole_panel"


def migrate_view_gesture_settings():
    """将旧的共同反向设置迁移成独立的旋转、平移方向。"""
    settings = QSettings(GESTURE_SETTINGS_ORG, GESTURE_SETTINGS_APP)
    if not settings.contains("gesture_axes_v2"):
        overall = settings.value("invert_all", False, type=bool)
        for axis in ("x", "y"):
            old = settings.value("invert_pan_" + axis, False, type=bool) ^ overall
            settings.setValue("invert_rotate_" + axis, old)
            settings.setValue("invert_pan_" + axis, old)
        settings.setValue("gesture_axes_v2", True)
    settings.remove("invert_all")
    return settings


def view_gesture_settings(kind="rotate"):
    """全局三维手势方向：旋转和平移各自设置水平、竖直反向。"""
    settings = migrate_view_gesture_settings()
    prefix = "invert_pan_" if kind == "pan" else "invert_rotate_"
    return tuple(settings.value(prefix + axis, False, type=bool) for axis in ("x", "y"))


def pan_camera(cam, dx, dy, zoom=1.0, invert_x=False, invert_y=False):
    """中键拖动平移：内容跟随鼠标方向（与孔位图三维基准一致）。

    方向按相机的屏幕右方和上方换算，切换前后左右视图后仍跟随鼠标；
    各三维预览不再自行取反。
    """
    if invert_x:
        dx = -dx
    if invert_y:
        dy = -dy
    k = VIEW_PAN_SPEED / max(0.2, float(zoom or 1.0))
    fwd, up = getattr(cam, "fwd", None), getattr(cam, "up", None)
    if fwd is None or up is None:
        fwd, up = _camera_from_yaw_pitch(cam.yaw, cam.pitch)
    right = _norm(_cross(fwd, up))
    up = _norm(_cross(right, fwd))
    movement = _add(_mul(right, -dx*k), _mul(up, dy*k))
    cam.px += movement[0]
    cam.py += movement[1]
    cam.pz += movement[2]
    return cam


def rotate_camera(cam, dx, dy, sensitivity=VIEW_ROTATE_SENSITIVITY,
                  invert_x=False, invert_y=False):
    """自由旋转：以屏幕上方和右方为轴，翻转后拖动方向仍与屏幕一致。

    旋转结果直接保存在相机基（fwd / up）里，可一直翻转到上下颠倒；
    yaw / pitch 同步更新，方便其它按角度计算的逻辑继续工作。
    invert_x / invert_y 供全局「三维预览」设置反向使用，默认不反向。
    """
    fwd, up = getattr(cam, "fwd", None), getattr(cam, "up", None)
    if fwd is None or up is None:
        fwd, up = _camera_from_yaw_pitch(cam.yaw, cam.pitch)
    fwd = _norm(fwd)
    up = _norm(up)
    ang = (-dx if invert_x else dx) * sensitivity
    if abs(ang) > 1e-12:
        fwd = _rot_axis(fwd, up, ang)
    right = _norm(_cross(fwd, up))
    if _dot(right, right) < 1e-9:
        right = _norm(_cross(fwd, (0.0, 0.0, 1.0)))
    ang2 = (-dy if invert_y else dy) * sensitivity
    if abs(ang2) > 1e-12:
        fwd = _rot_axis(fwd, right, ang2)
        up = _rot_axis(up, right, ang2)
    cam.fwd = _norm(fwd)
    cam.up = _norm(up)
    cam.yaw = math.atan2(-cam.fwd[1], -cam.fwd[0])
    cam.pitch = math.asin(max(-1.0, min(1.0, -cam.fwd[2])))
    return cam


class Camera:
    def __init__(self):
        self.yaw = math.radians(-58.0)
        self.pitch = math.radians(22.0)
        self.zoom = 1.0
        # 中键拖动产生的平移（世界坐标偏移）
        self.px = 0.0
        self.py = 0.0
        self.pz = 0.0
        # B1：自由旋转后的相机基（None 时由 yaw / pitch 推导）
        self.fwd = None
        self.up = None


def _camera_from_yaw_pitch(yaw, pitch):
    """由 yaw / pitch 推导相机前向与上方向（不夹限幅）。"""
    cp = math.cos(pitch)
    edge = (math.cos(yaw) * cp, math.sin(yaw) * cp, math.sin(pitch))
    fwd = _norm(_mul(edge, -1.0))
    right = _norm(_cross(fwd, (0.0, 0.0, 1.0)))
    if _dot(right, right) < 1e-9:
        # 正俯视 / 正仰视：水平参考换一个轴，避免基退化
        right = _norm(_cross(fwd, (0.0, 1.0, 0.0)))
    if _dot(right, right) < 1e-9:
        right = (1.0, 0.0, 0.0)
    up = _cross(right, fwd)
    return fwd, up


def _rot_axis(v, axis, ang):
    """把向量 v 绕单位轴 axis 旋转 ang（罗德里格斯公式）。"""
    ca, sa = math.cos(ang), math.sin(ang)
    return _add(_add(_mul(v, ca), _mul(_cross(axis, v), sa)),
                _mul(axis, _dot(axis, v) * (1.0 - ca)))


def _basis(cam, target, radius):
    target = (target[0] + getattr(cam, "px", 0.0),
              target[1] + getattr(cam, "py", 0.0),
              target[2] + getattr(cam, "pz", 0.0))
    dist = max(1.0, radius * 2.9 / max(0.15, cam.zoom))
    # B1：不再夹俯仰角；有显式相机基时直接使用，保证可任意翻转
    fwd, up = getattr(cam, "fwd", None), getattr(cam, "up", None)
    if fwd is None or up is None:
        fwd, up = _camera_from_yaw_pitch(cam.yaw, cam.pitch)
    fwd = _norm(fwd)
    right = _norm(_cross(fwd, up))
    if _dot(right, right) < 1e-9:
        # 基退化（前向与上方向共线）：换一个参考轴重建
        right = _norm(_cross(fwd, (0.0, 0.0, 1.0)))
        if _dot(right, right) < 1e-9:
            right = _norm(_cross(fwd, (0.0, 1.0, 0.0)))
        if _dot(right, right) < 1e-9:
            right = (1.0, 0.0, 0.0)
    up = _cross(right, fwd)
    eye = _sub(target, _mul(fwd, dist))
    return eye, fwd, right, up, dist


def _project(p, eye, right, up, fwd, scale, cx, cy):
    """正交投影，深度只用于遮挡排序，缩放时不按相机距离裁切模型。"""
    rel = _sub(p, eye)
    depth = _dot(rel, fwd)
    return (cx + _dot(rel, right) * scale,
            cy - _dot(rel, up) * scale, depth)


def _shade(color, normal):
    light = _norm((-0.35, -0.55, 0.75))
    k = 0.56 + 0.44 * abs(_dot(normal, light))
    if color in (COL_RAIL, COL_DUCT):
        k = 0.75 + 0.25 * k
    return QColor(min(255, int(color[0] * k)),
                  min(255, int(color[1] * k)),
                  min(255, int(color[2] * k)))


def _order_drawables_mixed(drawables):
    """A1-1：结构面精确排序 + STP 网格三角面逐片嵌入（不再整组近似）。

    第 48 轮根因：旧实现把同一零件的上千个三角面当成一个整体，用“整组
    平均深度 + 包围盒中心”插到结构面之间。平均深度把零件的远端与近端
    抹平，遇到长条件（线槽 / 导轨）横跨很大深度、或从柜内仰视时，整组
    会被插到错误位置——本应在安装板前面的线槽被下面的东西盖住。

    现在：
    - 结构面（柜壳 / 安装板 / 门 / 导轨 / 线槽，数量很少）之间仍是精确
      拓扑排序，保持原有能力；
    - 每个网格三角面按自身重心处的深度，与结构面的深度平面逐片比较，
      单独决定插入位置（正交投影下三角面的平均深度 == 重心处深度）；
    - 三角面之间按深度从远到近绘制。

    复杂度 O(结构面² + 三角面数 × 结构面数)，2000 个三角面约做 6 万次
    数值比较，不会有 QPainterPath 构造，绘制不卡顿。
    """
    struct = []
    meshes = []
    for d in drawables:
        if d.get("mesh"):
            meshes.append(d)
        else:
            struct.append(d)
    _order_drawables(struct)
    if not meshes:
        return struct

    faces = []
    for d in struct:
        pts = d["data"] if d["kind"] == "q" else d["data"][0]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        faces.append((d.get("plane"), d["depth"],
                      min(xs), min(ys), max(xs), max(ys)))

    buckets = [[] for _ in range(len(struct) + 1)]
    meshes.sort(key=lambda d: -d["depth"])
    n = len(struct)
    for d in meshes:
        pts = d["data"] if d["kind"] == "q" else d["data"][0]
        gx = sum(p[0] for p in pts) / len(pts)
        gy = sum(p[1] for p in pts) / len(pts)
        idx = n
        for i, (plane, fdepth, x0, y0, x1, y1) in enumerate(faces):
            if gx < x0 or gx > x1 or gy < y0 or gy > y1:
                continue        # 该结构面不覆盖此点，不做外推比较
            z = _plane_z(plane, gx, gy)
            if z is None:
                z = fdepth
            if z < d["depth"] - 1e-6:
                idx = i         # 该结构面在此点更近 → 三角面先画
                break
        buckets[idx].append(d)

    out = []
    for i in range(n):
        out.extend(buckets[i])
        out.append(struct[i])
    out.extend(buckets[n])
    return out


def _edge_pen(color, hi=False):
    """E6：柜内元件用浅灰细线描边（棱角不生硬）；其它件仍用细蓝灰边。"""
    if hi:
        return QPen(QColor("#e65100"), 1.8)
    if tuple(color) == COL_PART:
        # 零件面片受光照后会压暗到约 0x72，描边必须比它更深才看得清；
        # 取“比安装板 / 零件面深、比原来的黑色浅”的深中性灰（统一常量）。
        return QPen(QColor(*COL_PART_EDGE), 0.6)
    return QPen(QColor("#78909c"), 0.7)


def _group_key(face):
    """面片所属的面（安装板去掉 panel: 前缀），供旧用例 / 标记使用。"""
    face = face or ""
    return face[6:] if face.startswith("panel:") else face


def _fit_depth_plane(pts):
    """A4：拟合屏幕深度平面 z = a·x + b·y + c（正交投影下严格成立）。

    pts 为 [(x, y, z), ...]（屏幕坐标 + 深度）。少于 3 点或退化成一条线时
    返回 None，调用方会跳过精确比较。
    """
    n = len(pts)
    if n < 3:
        return None
    sx = sy = sz = sxx = sxy = syy = sxz = syz = 0.0
    for x, y, z in pts:
        sx += x
        sy += y
        sz += z
        sxx += x * x
        sxy += x * y
        syy += y * y
        sxz += x * z
        syz += y * z
    m = [[sxx, sxy, sx], [sxy, syy, sy], [sx, sy, float(n)]]
    rhs = [sxz, syz, sz]

    def det3(mat):
        return (mat[0][0] * (mat[1][1] * mat[2][2] - mat[1][2] * mat[2][1])
                - mat[0][1] * (mat[1][0] * mat[2][2] - mat[1][2] * mat[2][0])
                + mat[0][2] * (mat[1][0] * mat[2][1] - mat[1][1] * mat[2][0]))

    d = det3(m)
    if abs(d) < 1e-9:
        return None

    def det_rep(col):
        mm = [row[:] for row in m]
        for r in range(3):
            mm[r][col] = rhs[r]
        return det3(mm)

    return (det_rep(0) / d, det_rep(1) / d, det_rep(2) / d)


def _plane_z(plane, x, y):
    if not plane:
        return None
    return plane[0] * x + plane[1] * y + plane[2]


def _drawable_path(d):
    """drawable 的屏幕轮廓（带孔面片用奇偶填充，孔不参与“点在内”判断）。"""
    path = QPainterPath()
    if d["kind"] == "q":
        pts = d["data"]
        poly = QPolygonF([QPointF(p[0], p[1]) for p in pts])
        path.addPolygon(poly)
        path.closeSubpath()
        return path
    pts = d["data"][0]
    poly = QPolygonF([QPointF(p[0], p[1]) for p in pts])
    path.addPolygon(poly)
    path.closeSubpath()
    for hs in d["data"][1]:
        hole = QPainterPath()
        hp = QPolygonF([QPointF(p[0], p[1]) for p in hs])
        hole.addPolygon(hp)
        hole.closeSubpath()
        path = path.subtracted(hole)
    return path


def _shared_probe(a, b, path_a=None, path_b=None):
    """A4：找两个面片屏幕重叠区域里的一个采样点，用于精确深度比较。"""
    pa = path_a if path_a is not None else _drawable_path(a)
    pb = path_b if path_b is not None else _drawable_path(b)
    for src in (b, a):
        src_pts = src["data"] if src["kind"] == "q" else src["data"][0]
        for p in src_pts:
            pt = QPointF(p[0], p[1])
            if pa.contains(pt) and pb.contains(pt):
                return p[0], p[1]
    inter = a["bbox"].intersected(b["bbox"])
    if inter.isEmpty():
        return None
    pt = QPointF(inter.center())
    if pa.contains(pt) and pb.contains(pt):
        return pt.x(), pt.y()
    return None


def _order_drawables(drawables):
    """A4：整片面片的精确前后排序（不再用平均深度 / 面分组这种近似）。

    对每一对屏幕包围盒相交的面片，用各自的深度平面 z = a·x + b·y + c
    在同一个屏幕点上做精确比较，得到“谁必须画在前面”的偏序关系，
    再拓扑排序。平面片互不穿插时结果就是正确的前后次序：
    - 安装板 / 柜壳 / 门板这种整片大面不会再错序盖住前面的导轨、线槽、元件；
    - 从背面看时柜壳排到最后绘制，内部元件不会“透”出来。
    出现环（面片相交 / 共面）时退回按最远点深度排序。
    """
    n = len(drawables)
    if n < 2:
        return
    # 初始次序：远 → 近（只用于环 / 无法采样时的兜底与稳定排序）
    drawables.sort(key=lambda d: -d["zmax"])
    edges = [[] for _ in range(n)]
    indeg = [0] * n
    paths = [None] * n

    def path(i):
        if paths[i] is None:
            paths[i] = _drawable_path(drawables[i])
        return paths[i]

    # 沿屏幕 X 轴筛掉不可能相交的组合。密集孔壁往往是很多窄面片，
    # 没必要跟投影在另一边的每个孔壁做深度比较。
    intervals = sorted((d["bbox"].left(), d["bbox"].right(), i)
                       for i, d in enumerate(drawables) if d["plane"] is not None)
    for pos, (_, right, first) in enumerate(intervals):
        for next_pos in range(pos + 1, len(intervals)):
            left_edge, _, second = intervals[next_pos]
            if left_edge >= right:
                break
            i, j = (first, second) if first < second else (second, first)
            a = drawables[i]
            b = drawables[j]
            if not a["bbox"].intersects(b["bbox"]):
                continue
            probe = _shared_probe(a, b, path(i), path(j))
            if probe is None:
                continue
            za = _plane_z(a["plane"], probe[0], probe[1])
            zb = _plane_z(b["plane"], probe[0], probe[1])
            if za is None or zb is None or abs(za - zb) < 1e-3:
                continue
            if za > zb:          # a 更远 → a 先画
                edges[i].append(j)
                indeg[j] += 1
            else:                # b 更远 → b 先画
                edges[j].append(i)
                indeg[i] += 1

    order = []
    left = set(range(n))
    ready = [i for i in range(n) if indeg[i] == 0]
    next_remaining = 0
    while left:
        if ready:
            i = heapq.heappop(ready)
        else:                    # 有环：按初始深度次序取最远的一个破环
            while next_remaining not in left:
                next_remaining += 1
            i = next_remaining
        order.append(i)
        left.remove(i)
        for j in edges[i]:
            indeg[j] -= 1
            if indeg[j] == 0 and j in left:
                heapq.heappush(ready, j)
    drawables[:] = [drawables[i] for i in order]


def _subdivide_quad(pts, max_len=32.0):
    """把大面片切成小格（已停用：A4 改为整片面片，保留供旧用例调用）。"""
    if len(pts) != 4:
        return [pts]

    def dist(a, b):
        return math.sqrt(_dot(_sub(a, b), _sub(a, b)))

    e1 = max(dist(pts[0], pts[1]), dist(pts[3], pts[2]))
    e2 = max(dist(pts[0], pts[3]), dist(pts[1], pts[2]))
    nu = max(1, min(24, int(math.ceil(e1 / max_len - 1e-9))))
    nv = max(1, min(24, int(math.ceil(e2 / max_len - 1e-9))))
    if nu <= 1 and nv <= 1:
        return [pts]

    def lerp(u, v):
        a = _add(_mul(pts[0], 1.0 - u), _mul(pts[1], u))
        b = _add(_mul(pts[3], 1.0 - u), _mul(pts[2], u))
        return _add(_mul(a, 1.0 - v), _mul(b, v))

    out = []
    for i in range(nu):
        u0, u1 = i / float(nu), (i + 1) / float(nu)
        for j in range(nv):
            v0, v1 = j / float(nv), (j + 1) / float(nv)
            out.append([lerp(u0, v0), lerp(u1, v0), lerp(u1, v1), lerp(u0, v1)])
    return out


def _det3(m):
    return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))


def _inv_depth_plane(scr):
    """拟合 depth = a·(x-x0) + b·(y-y0) + c（正交投影下平面面片在屏幕上成立）。

    返回 (a, b, c, x0, y0)；点太少时返回 None。先把屏幕坐标平移到面片
    重心再拟合，避免几百像素量级的坐标相减造成精度损失。
    用于把遮挡深度精确插值到标注投影点，而不是拿整片面片的平均深度做比较。
    """
    n = len(scr)
    if n < 3:
        return None
    x0 = sum(p[0] for p in scr) / n
    y0 = sum(p[1] for p in scr) / n
    sx = sy = sxx = syy = sxy = sw = sxw = syw = 0.0
    for x, y, z in scr:
        x -= x0
        y -= y0
        sx += x
        sy += y
        sxx += x * x
        syy += y * y
        sxy += x * y
        sw += z
        sxw += x * z
        syw += y * z
    m = [[sxx, sxy, sx],
         [sxy, syy, sy],
         [sx, sy, float(n)]]
    v = [sxw, syw, sw]
    det = _det3(m)
    if abs(det) < 1e-9:
        return (0.0, 0.0, sw / n, x0, y0)
    out = []
    for i in range(3):
        mi = [row[:] for row in m]
        for r in range(3):
            mi[r][i] = v[r]
        out.append(_det3(mi) / det)
    return (out[0], out[1], out[2], x0, y0)


def _clip_poly_2d(pts, bounds):
    """二维多边形按轴对齐矩形 [u0,u1]×[v0,v1] 裁剪（Sutherland–Hodgman）。"""
    u0, v0, u1, v1 = bounds
    out = list(pts)
    for axis, limit, keep_more in ((0, u0, True), (0, u1, False),
                                   (1, v0, True), (1, v1, False)):
        if not out:
            return []
        src, out = out, []
        n = len(src)
        for i in range(n):
            cur, prv = src[i], src[i - 1]
            dc = (cur[axis] - limit) if keep_more else (limit - cur[axis])
            dp = (prv[axis] - limit) if keep_more else (limit - prv[axis])
            if dc >= -1e-9:
                if dp < -1e-9:
                    t = dp / (dp - dc) if abs(dp - dc) > 1e-12 else 0.0
                    out.append((prv[0] + (cur[0] - prv[0]) * t,
                                prv[1] + (cur[1] - prv[1]) * t))
                out.append(cur)
            elif dp >= -1e-9:
                t = dp / (dp - dc) if abs(dp - dc) > 1e-12 else 0.0
                out.append((prv[0] + (cur[0] - prv[0]) * t,
                            prv[1] + (cur[1] - prv[1]) * t))
    return out


def _split_patch(outline, holes, max_len=60.0):
    """把带孔大面片切成小格（已停用：A4 改为整片面片 + 按面分组排序，保留供旧用例调用）。

    A3/A4 根因：安装板是整片大面片，按“平均深度”参与画家排序时，
    整片会压在它前面的小零件上（背面能透视、线槽看起来缺面）。
    切成小格后每格局部深度更准，任何角度都不会跳层。
    """
    if len(outline) != 4 or max_len <= 0:
        return [(outline, holes)]
    p0, p1, p2, p3 = outline
    e1 = _sub(p1, p0)
    e2 = _sub(p3, p0)
    l1 = math.sqrt(_dot(e1, e1))
    l2 = math.sqrt(_dot(e2, e2))
    if l1 < 1e-6 or l2 < 1e-6:
        return [(outline, holes)]
    # 只处理矩形面片（面板 / 门板）；平行四边形以外跳过
    if abs(_dot(_norm(e1), _norm(e2))) > 0.02:
        return [(outline, holes)]
    nu = max(1, min(40, int(math.ceil(l1 / max_len - 1e-9))))
    nv = max(1, min(40, int(math.ceil(l2 / max_len - 1e-9))))
    if nu <= 1 and nv <= 1:
        return [(outline, holes)]

    def to_uv(p):
        d = _sub(p, p0)
        return (_dot(d, e1) / (l1 * l1), _dot(d, e2) / (l2 * l2))

    def to_world(u, v):
        return _add(p0, _add(_mul(e1, u), _mul(e2, v)))

    holes_uv = [[to_uv(p) for p in h] for h in holes or [] if len(h) >= 3]
    out = []
    for i in range(nu):
        u0, u1 = i / float(nu), (i + 1) / float(nu)
        for j in range(nv):
            v0, v1 = j / float(nv), (j + 1) / float(nv)
            cell = [to_world(u0, v0), to_world(u1, v0),
                    to_world(u1, v1), to_world(u0, v1)]
            cell_holes = []
            for h in holes_uv:
                part = _clip_poly_2d(h, (u0, v0, u1, v1))
                if len(part) >= 3:
                    cell_holes.append([to_world(u, v) for u, v in part])
            out.append((cell, cell_holes))
    return out


def _draw_depth_scene(painter, drawables, width, height, background, fwd, scale):
    from .cabinet_depth import CabinetDepthBuffer

    buffer = CabinetDepthBuffer(width, height, QColor(background).getRgb()[:3])
    edges = []
    for item in drawables:
        outline, holes = (item["data"], []) if item["kind"] == "q" else item["data"]
        color, normal = item["color"], item["normal"]
        mesh_patch = item.get("mesh") and item["kind"] == "p"
        fill = _shade(color, normal)
        if mesh_patch and color == COL_PART:
            fill = QColor("#cfd8dc" if _dot(normal, fwd) < 0 else "#eceff1")
        rgb = fill.getRgb()[:3]
        loops = [outline, *holes]
        surfaces = item.get("depth_triangles")
        if surfaces:
            for triangle in surfaces:
                buffer.fill([triangle], _fit_depth_plane(triangle), rgb)
        else:
            buffer.fill(loops, _fit_depth_plane(outline), rgb)
        if mesh_patch:
            edges.append((item["depth"], loops, (84, 110, 122)))
        elif not item.get("mesh"):
            edge = _edge_pen(color, item["hi"]).color().getRgb()[:3]
            edges.append((item["depth"], loops, edge))
    for _, loops, color in sorted(edges, key=lambda entry: -entry[0]):
        for loop in loops:
            buffer.stroke(loop, color, 0.8 / scale)
    image = QImage(buffer.pixels.tobytes(), buffer.width, buffer.height,
                   buffer.width * 3, QImage.Format.Format_RGB888)
    painter.drawImage(QPointF(0, 0), image)
    return buffer


def draw_scene(painter, scene, cam, width, height, cut=None, labels=True,
               highlight=None, hl_color=COL_HILITE, *, background="#f2f5f8"):
    """把场景画到 painter 的 (0,0,width,height) 区域；cut=(point, normal) 可剖切。

    highlight 为面 key 时，该面的面片用高亮色绘制（开孔图右上角小预览用）。
    """
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.fillRect(QRectF(0, 0, width, height), QColor(background))

    x0, y0, z0, x1, y1, z1 = scene.bounds
    target = ((x0 + x1) / 2.0, (y0 + y1) / 2.0, (z0 + z1) / 2.0)
    radius = max(1.0, ((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2) ** 0.5 / 2.0)
    eye, fwd, right, up, dist = _basis(cam, target, radius)
    focal = max(120.0, min(width, height) * 1.25)
    # C1：正交投影的比例尺与距离无关，远近尺寸一致
    scale = focal / max(1.0, dist)
    cx, cy = width / 2.0, height / 2.0
    use_depth_buffer = any(patch.get("mesh") for patch in scene.patches) or any(
        quad.get("mesh") for quad in scene.quads)

    @lru_cache(maxsize=None)
    def project(point):
        return _project(point, eye, right, up, fwd, scale, cx, cy)

    drawables = []
    for quad in scene.quads:
        pts = quad["pts"]
        if cut is not None:
            pts = clip_polygon(pts, cut[0], cut[1])
            if len(pts) < 3:
                continue
        scr = []
        ok = True
        for p in pts:
            q = project(tuple(p))
            if q is None:
                ok = False
                break
            scr.append(q)
        if not ok or len(scr) < 3:
            continue
        hi = bool(highlight) and quad.get("face") == highlight
        depth = sum(q[2] for q in scr) / len(scr)
        drawables.append({
            "depth": depth, "kind": "q", "data": scr,
            "color": hl_color if hi else quad["color"],
            "normal": quad["normal"], "hi": hi, "full": None,
            "face": quad.get("face") or "", "holes": None,
            "mesh": quad.get("mesh")})

    for patch in scene.patches:
        outline = patch["outline"]
        holes = patch["holes"]
        if cut is not None:
            outline = clip_polygon(outline, cut[0], cut[1])
            if len(outline) < 3:
                continue
        scr = []
        ok = True
        for p in outline:
            q = project(tuple(p))
            if q is None:
                ok = False
                break
            scr.append(q)
        if not ok or len(scr) < 3:
            continue
        holes_scr = []
        for hole in holes:
            hp = hole
            if cut is not None:
                hp = clip_polygon(hole, cut[0], cut[1])
                if len(hp) < 3:
                    continue
            hs, good = [], True
            for p in hp:
                q = project(tuple(p))
                if q is None:
                    good = False
                    break
                hs.append(q)
            if good and len(hs) >= 3:
                holes_scr.append(hs)
        depth = sum(q[2] for q in scr) / len(scr)
        hi = bool(highlight) and patch.get("face") == highlight
        face = patch.get("face") or ""
        # A4：整片面片与四边形一起参与逐片精确深度排序（不再按“面分组”平均）。
        drawables.append({
            "depth": depth, "kind": "p", "data": (scr, holes_scr),
            "color": hl_color if hi else patch["color"],
            "normal": patch["normal"], "hi": hi, "full": None,
            "face": face, "holes": holes_scr, "mesh": patch.get("mesh")})
        if use_depth_buffer and patch.get("curved") and not holes:
            triangles = patch.get("depth_triangles")
            if triangles is None:
                from .step_io import _face_tris

                triangles = _face_tris(patch["outline"], patch["normal"], detail=True)
                patch["depth_triangles"] = triangles
            projected = []
            for triangle in triangles:
                vertices = clip_polygon(triangle, cut[0], cut[1]) if cut is not None else triangle
                if len(vertices) >= 3:
                    projected.append([project(tuple(p)) for p in vertices])
            drawables[-1]["depth_triangles"] = projected

    dim_lines = []
    for ln in scene.lines:
        p1, p2 = ln["p1"], ln["p2"]
        if cut is not None:
            seg = clip_segment(p1, p2, cut[0], cut[1])
            if seg is None:
                continue
            p1, p2 = seg
        a = _project(p1, eye, right, up, fwd, scale, cx, cy)
        b = _project(p2, eye, right, up, fwd, scale, cx, cy)
        if a is None or b is None:
            continue
        dim_lines.append((a, b, ln, _mul(_add(p1, p2), 0.5)))

    depth_buffer = None
    if use_depth_buffer:
        depth_buffer = _draw_depth_scene(painter, drawables, width, height, background, fwd, scale)
        drawables = []

    # A4：整片面片 + 精确深度判定。
    # 正交投影下，任何一个平面片的屏幕深度 z 都是 (x, y) 的仿射函数
    # z = a·x + b·y + c；据此对相交面片两两做精确比较并拓扑排序。
    for d in drawables:
        pts = d["data"] if d["kind"] == "q" else d["data"][0]
        d["zmax"] = max(p[2] for p in pts)
        if d.get("mesh"):
            # B2：网格三角面不参与逐片精确排序 / 遮挡计算，省掉成对的
            # QPainterPath 构造与最小二乘拟合，这是大网格卡顿的主因。
            d["plane"] = None
            d["bbox"] = None
            continue
        d["plane"] = _fit_depth_plane(pts)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        d["bbox"] = QRectF(min(xs), min(ys), max(xs) - min(xs),
                           max(ys) - min(ys))
    drawables = _order_drawables_mixed(drawables)

    # 文字 / 标注 / 尺寸线的遮挡剔除：投影点被更近的面片盖住时不画，
    # 这样从柜外看不会透过柜门 / 柜壳看到柜内的尺寸与标签。
    # 正交投影下直接在屏幕坐标插值深度，标注也遵守模型的遮挡。
    occluders = []
    for item in drawables:
        if item.get("mesh"):
            continue        # B2：网格三角面不做遮挡体，避免上千次形状判断
        if item["kind"] == "q":
            scr = item["data"]
            shape = QPainterPath()
            shape.addPolygon(QPolygonF([QPointF(p[0], p[1]) for p in scr]))
        elif item["kind"] == "p":
            scr, holes = item["data"]
            shape = QPainterPath()
            shape.setFillRule(Qt.FillRule.OddEvenFill)
            shape.addPolygon(QPolygonF([QPointF(p[0], p[1]) for p in scr]))
            for hole in holes:
                shape.addPolygon(QPolygonF([QPointF(p[0], p[1]) for p in hole]))
        else:
            continue
        plane = _inv_depth_plane(scr)
        if plane is None:
            continue
        occluders.append((shape, plane, shape.boundingRect()))

    def _occluded(pt, depth):
        if depth_buffer is not None:
            return depth_buffer.occluded(pt.x(), pt.y(), depth)
        for shape, plane, bbox in occluders:
            if not bbox.contains(pt):
                continue
            if not shape.contains(pt):
                continue
            a, b, c, x0, y0 = plane
            w = a * (pt.x() - x0) + b * (pt.y() - y0) + c
            if w < depth - 0.5:
                return True
        return False

    # B2：三角面成千上万，每片都新建 QColor/QBrush 很费；光照系数量化成
    # 1/32 档后缓存画刷，同一零件里大量同向面可复用。
    light_dir = _norm((-0.35, -0.55, 0.75))
    brush_cache = {}
    pen_cache = {}

    def mesh_brush(color, normal):
        k = int(round((0.56 + 0.44 * abs(_dot(normal, light_dir))) * 32.0))
        key = (color, k)
        brush = brush_cache.get(key)
        if brush is None:
            f = k / 32.0
            brush = QBrush(QColor(min(255, int(color[0] * f)),
                                  min(255, int(color[1] * f)),
                                  min(255, int(color[2] * f))))
            brush_cache[key] = brush
        return brush

    def mesh_pen(color, normal):
        """A1-2：网格三角面用与填充同色的细描边封住抗锯齿缝。

        根因：上千个三角面逐个填充时，相邻三角形的抗锯齿边缘各占
        ~50% 覆盖，交界处留下亚像素级半透明细缝，上千条缝叠加后整个
        零件看起来像“透明实体”，能透到后面的安装板。描边宽度 1px
        覆盖住这些缝，同色叠加不会改变颜色，实体恢复完全不透明。
        """
        brush = mesh_brush(color, normal)
        key = brush.color().rgb()
        pen = pen_cache.get(key)
        if pen is None:
            pen = QPen(brush.color(), 1.0)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen_cache[key] = pen
        return pen

    for item in drawables:
        kind = item["kind"]
        data = item["data"]
        color = item["color"]
        extra = item["normal"]
        hi = item["hi"]
        if kind == "q":
            poly = QPolygonF([QPointF(p[0], p[1]) for p in data])
            if item.get("mesh"):
                # A1-2：网格三角面必须是不透明实体（画刷 + 同色描边，无 alpha）
                painter.setBrush(mesh_brush(color, extra))
                painter.setPen(mesh_pen(color, extra))
            else:
                painter.setBrush(QBrush(_shade(color, extra)))
                painter.setPen(_edge_pen(color, hi))
            painter.drawPolygon(poly)
        elif kind == "p":
            outline, holes = data
            path = QPainterPath()
            path.setFillRule(Qt.FillRule.OddEvenFill)
            path.addPolygon(QPolygonF([QPointF(p[0], p[1]) for p in outline]))
            for hole in holes:
                path.addPolygon(QPolygonF([QPointF(p[0], p[1]) for p in hole]))
            if item.get("mesh"):
                fill = (QColor("#cfd8dc") if _dot(extra, fwd) < 0 else QColor("#eceff1")) \
                    if color == COL_PART else _shade(color, extra)
                painter.setBrush(fill)
                painter.setPen(QPen(QColor("#546e7a"), 0.65))
            else:
                painter.setBrush(QBrush(_shade(color, extra)))
                painter.setPen(QPen(QColor("#78909c"), 0.7))
            # A2：孔是真实空洞，不再用深色块填充（透过去能看到后面的结构）
            painter.drawPath(path)

    # 尺寸线单独一遍：画在所有面之上，避免被大块门板四边形按平均深度覆盖；
    # 用所在面法线剔除背向观察者的面，背面标注不会透过柜体显示。
    # 一条尺寸的主线 / 端线 / 数字共用 group 锚点，锚点被遮挡时整组隐藏；
    # 未被整体隐藏的线再沿线采样，只画实际露出来的连续段（柜门挡住的部分不画）。
    hidden_groups = {}
    for a, b, ln, mid in dim_lines:
        anchor = ln.get("group") or mid
        hidden = hidden_groups.get(anchor)
        if hidden is None:
            n = ln.get("normal")
            hidden = bool(n is not None and _dot(n, _sub(eye, anchor)) <= 0.0)
            if not hidden:
                m0 = _project(anchor, eye, right, up, fwd, scale, cx, cy)
                hidden = (m0 is None) or _occluded(QPointF(m0[0], m0[1]), m0[2])
            hidden_groups[anchor] = hidden
        if hidden:
            continue
        p1, p2 = ln["p1"], ln["p2"]
        n = ln.get("normal")
        if n is not None and _dot(n, _sub(eye, _mul(_add(p1, p2), 0.5))) <= 0.0:
            continue
        span = math.hypot(b[0] - a[0], b[1] - a[1])
        steps = max(4, min(24, int(span / 12.0) + 1))
        samples = []
        for i in range(steps + 1):
            t = i / float(steps)
            p = (p1[0] + (p2[0] - p1[0]) * t,
                 p1[1] + (p2[1] - p1[1]) * t,
                 p1[2] + (p2[2] - p1[2]) * t)
            q = _project(p, eye, right, up, fwd, scale, cx, cy)
            vis = q is not None and not _occluded(QPointF(q[0], q[1]), q[2])
            samples.append((q, vis))
        width = max(1.6, float(ln.get("width") or 1.0))
        pen = QPen(QColor(ln["color"][0], ln["color"][1], ln["color"][2]),
                   width)
        if ln.get("dash"):
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        run = []
        for q, vis in samples:
            if vis:
                run.append(QPointF(q[0], q[1]))
                continue
            if len(run) >= 2:
                painter.drawPolyline(run)
            run = []
        if len(run) >= 2:
            painter.drawPolyline(run)

    # 文字 / 标注的遮挡剔除：投影点被更近的面片盖住时不画，
    # 这样从柜外看不会透过柜壳看到柜内的尺寸与标签。
    if labels:
        font = QFont("Microsoft YaHei", 9)
        painter.setFont(font)
        fm = QFontMetrics(font)
        for lab in scene.labels:
            anchor = lab["anchor"]
            if cut is not None and _dot(_sub(anchor, cut[0]), cut[1]) < 0:
                continue
            nrm = lab.get("normal")
            if nrm is not None and _dot(nrm, _sub(eye, anchor)) <= 0.0:
                continue
            a = _project(anchor, eye, right, up, fwd, scale, cx, cy)
            if a is None:
                continue
            if _occluded(QPointF(a[0], a[1]), a[2]):
                continue
            bx, by = a[0] + lab["dx"], a[1] - lab["dy"]
            painter.setPen(QPen(QColor("#1565c0"), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(a[0], a[1]), QPointF(bx, by))
            painter.setBrush(QBrush(QColor("#1565c0")))
            painter.drawEllipse(QPointF(a[0], a[1]), 3.0, 3.0)
            text = lab["text"] or ""
            tw = fm.horizontalAdvance(text) + 12
            th = fm.height() + 6
            rect = QRectF(bx - tw / 2.0, by - th / 2.0, tw, th)
            painter.setBrush(QBrush(QColor(255, 255, 255, 235)))
            painter.setPen(QPen(QColor("#1565c0"), 1.0))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(QPen(QColor("#0d47a1"), 1.0))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    # 文字标注：像孔位一样印在面上（多行、按透视缩放）
    visible_texts = []
    for item in getattr(scene, "texts", []):
        anchor = item["anchor"]
        if cut is not None and _dot(_sub(anchor, cut[0]), cut[1]) < 0:
            continue
        nrm = item.get("normal")
        if nrm is not None and _dot(nrm, _sub(eye, anchor)) <= 0.0:
            continue
        a = _project(anchor, eye, right, up, fwd, scale, cx, cy)
        if a is None:
            continue
        if _occluded(QPointF(a[0], a[1]), a[2]):
            continue
        # 正交投影：文字像素大小只与模型尺寸有关，不随远近缩放
        size_px = float(item.get("size") or 10.0) * scale
        size_px = max(10.0, min(160.0, size_px))
        font = apply_text_format(QFont(item.get("font") or "Microsoft YaHei"), item)
        font.setPixelSize(max(1, int(round(size_px))))
        fm = QFontMetrics(font)
        lines = item.get("lines") or [""]
        line_h = fm.lineSpacing()
        text_width = max([fm.horizontalAdvance(line) for line in lines] + [1])
        box = QRectF(a[0] - text_width / 2.0,
                     a[1] - line_h * len(lines) / 2.0,
                     text_width, line_h * len(lines))
        role = item.get("role") or ""
        priority = 0 if role == "pin_number" else 1 if role == "part_name" else 2
        visible_texts.append((priority, box, a, lines, font, fm, item))

    occupied = []
    for priority, base_box, anchor_pt, lines, font, fm, item in sorted(
            visible_texts, key=lambda value: (value[0], value[1].top())):
        line_h = fm.lineSpacing()
        box = QRectF(base_box)
        for step in (0, -1, 1, -2, 2, -3, 3, -4, 4):
            candidate = QRectF(base_box)
            candidate.translate(0.0, step * (line_h + 4.0))
            if not any(candidate.adjusted(-2, -2, 2, 2).intersects(other)
                       for other in occupied):
                box = candidate
                break
        box.moveLeft(max(4.0, min(width - box.width() - 4.0, box.left())))
        box.moveTop(max(4.0, min(height - box.height() - 4.0, box.top())))
        if box.center() != base_box.center():
            painter.setPen(QPen(QColor(55, 71, 79, 150), 0.8,
                                Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(anchor_pt[0], anchor_pt[1]),
                             QPointF(box.center().x(), box.top()))
        occupied.append(box.adjusted(-3, -3, 3, 3))
        r, g, b = item.get("color") or (55, 71, 79)
        halo = QColor(255, 255, 255, 220)
        painter.setFont(font)
        for i, line in enumerate(lines):
            tw = fm.horizontalAdvance(line)
            pt = QPointF(box.center().x() - tw / 2.0,
                         box.top() + i * line_h + fm.ascent())
            # 白色描边：浅灰板面上也能看清标注数值
            painter.setPen(QPen(halo))
            for ox, oy in ((-1.0, 0.0), (1.0, 0.0), (0.0, -1.0), (0.0, 1.0)):
                painter.drawText(QPointF(pt.x() + ox, pt.y() + oy), line)
            painter.setPen(QPen(QColor(r, g, b)))
            painter.drawText(pt, line)

    painter.restore()


# ========================================================================
# STEP 导出
# ========================================================================
def export_step(path, scene, name=None):
    """Export exact device solids and cabinet geometry in their layout positions."""
    from collections import defaultdict
    from pathlib import Path

    surfaces = [(item["pts"], (), item["color"], False, item.get("body"))
                for item in scene.quads if item["color"] != COL_HOLE]
    surfaces.extend((item["outline"], item["holes"], item["color"], item.get("curved", False),
                     item.get("body")) for item in scene.patches)
    try:
        from .cabinet_native_step import export_solids
    except ImportError as exc:
        raise ValueError("缺少 STEP 实体导出组件（cadquery-ocp-novtk）。") from exc
    sources = defaultdict(list)
    if any(not mesh.get("cad_solid") and filename for _, mesh, _, _, filename
           in scene.cad_instances):
        from .gallery import TYPE_DIRS, gallery_root

        root = Path(gallery_root()) / TYPE_DIRS["stp"]
        for candidate in root.rglob("*"):
            if candidate.suffix.casefold() in (".stp", ".step") and candidate.is_file():
                sources[candidate.stem.casefold()].append(candidate)
        fixed_terminal = Path(FIXTERM_STP)
        if fixed_terminal.is_file():
            sources[fixed_terminal.stem.casefold()].insert(0, fixed_terminal)
    faces, approximated, has_surfaces = export_solids(
        path, surfaces, scene.cad_instances, sources, name)
    return faces, len(scene.lines), approximated, has_surfaces


# ========================================================================
# 交互视图
# ========================================================================
class Cabinet3DView(QWidget):
    """轨道相机视图：左键拖动旋转、中键拖动平移、滚轮缩放。

    所有三维预览共用这一套手势（方向与灵敏度见 module 级 pan_camera /
    rotate_camera）；需要反向时由全局「设置 → 三维预览」统一切换。
    """

    def __init__(self, parent=None, *, cache_frame=False):
        super().__init__(parent)
        self.scene = Scene()
        self.cam = Camera()
        self.cut = None
        self.show_labels = True
        self.highlight = None
        self.hl_color = COL_HILITE
        self._cache_frame = cache_frame
        self._frame_key = None
        self._frame = None
        self._last = None
        self._drag_mode = None       # "rotate" / "pan"
        self._gesture_inv = (False, False)   # 本次拖动的 (水平反向, 垂直反向)
        self.setMinimumSize(180, 120)
        self.setMouseTracking(True)

    def set_scene(self, scene):
        self.scene = scene
        self.update()

    def set_cut(self, cut):
        self.cut = cut
        self.update()

    def set_labels(self, on):
        self.show_labels = bool(on)
        self.update()

    def set_highlight(self, face, color=None):
        """高亮某个面（None 取消）；color 可指定高亮色（布局图用红色）。"""
        if color is not None:
            self.hl_color = color
        if self.highlight != face or color is not None:
            self.highlight = face
            self.update()

    def reset_view(self):
        """复位到正面视角（同时清除缩放 / 平移 / 剖切外的临时状态）。"""
        self.set_axial_view("front")

    def add_axial_controls(self):
        from . import i18n
        panel = QWidget(self)
        panel.setObjectName("cabinetAxialControls")
        controls = QGridLayout(panel)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(2)
        for index, (title, key) in enumerate((("前", "front"), ("后", "back"),
                                              ("左", "left"), ("右", "right"),
                                              ("俯", "top"), ("仰", "bottom"))):
            button = QPushButton(i18n.tr(title), panel)
            button.setAutoDefault(False)
            button.setFixedSize(26, 23)
            button.setToolTip(i18n.tr(title + "视图"))
            button.clicked.connect(lambda _checked=False, axis=key: self.set_axial_view(axis))
            controls.addWidget(button, index // 3, index % 3)
        panel.adjustSize()
        panel.move(8, 8)
        return panel

    def set_axial_view(self, key):
        """切换六个精确轴向视图或默认轴测视图。"""
        views = {
            "front": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
            "back": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
            "left": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
            "right": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
            "top": ((0.0, 0.0, -1.0), (0.0, 1.0, 0.0)),
            "bottom": ((0.0, 0.0, 1.0), (0.0, -1.0, 0.0)),
        }
        fwd, up = views.get(key, _camera_from_yaw_pitch(math.radians(-58), math.radians(22)))
        self.cam.fwd, self.cam.up = fwd, up
        self.cam.yaw = math.atan2(-fwd[1], -fwd[0])
        self.cam.pitch = math.asin(-fwd[2])
        self.cam.zoom = 1.0
        self.cam.px = self.cam.py = self.cam.pz = 0.0
        self.update()

    def paintEvent(self, event):
        theme_key = theme.current()
        if not self._cache_frame:
            painter = QPainter(self)
            self._paint_scene(painter, theme_key)
            painter.end()
            return
        ratio = self.devicePixelRatioF()
        key = (self.scene, vars(self.cam).copy(), self.width(), self.height(),
               ratio, self.cut, self.show_labels, self.highlight, self.hl_color,
               theme_key, self._drag_mode)
        if key != self._frame_key:
            frame = QImage(math.ceil(self.width() * ratio),
                           math.ceil(self.height() * ratio),
                           QImage.Format.Format_RGB32)
            frame.setDevicePixelRatio(ratio)
            painter = QPainter(frame)
            self._paint_scene(painter, theme_key)
            painter.end()
            self._frame = frame
            self._frame_key = key
        painter = QPainter(self)
        painter.drawImage(0, 0, self._frame)
        painter.end()

    def _paint_scene(self, painter, theme_key):
        background = theme.palette(theme_key)["input"] if theme.is_dark(theme_key) else "#f2f5f8"
        width, height = self.width(), self.height()
        if self._drag_mode == "rotate" and min(width, height) >= 320:
            render_w, render_h = round(width * 0.7), round(height * 0.7)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.scale(width / render_w, height / render_h)
        else:
            render_w, render_h = width, height
        try:
            draw_scene(painter, self.scene, self.cam, render_w, render_h,
                       cut=self.cut, labels=self.show_labels,
                       highlight=self.highlight, hl_color=self.hl_color, background=background)
        finally:
            if (render_w, render_h) != (width, height):
                painter.restore()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._last = event.position()
            self._drag_mode = "rotate"
            self._gesture_inv = view_gesture_settings()
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton or \
                event.button() == Qt.MouseButton.RightButton:
            # 中键 / 右键拖动：平移视角
            self._last = event.position()
            self._drag_mode = "pan"
            self._gesture_inv = view_gesture_settings("pan")
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._last is None:
            return
        pos = event.position()
        dx = pos.x() - self._last.x()
        dy = pos.y() - self._last.y()
        self._last = pos
        # 方向 / 灵敏度统一走 cabinet_3d 的 pan_camera / rotate_camera，
        # 各三维预览（孔位图、柜内布局、零部件布局图）不各自取反。
        inv_x, inv_y = self._gesture_inv
        if self._drag_mode == "pan":
            pan_camera(self.cam, dx, dy, self.cam.zoom, inv_x, inv_y)
        else:
            # B1：无死角自由旋转（含上下翻转），不再夹 ±89.5°
            rotate_camera(self.cam, dx, dy,
                          invert_x=inv_x, invert_y=inv_y)
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self._last = None
        self._drag_mode = None
        self.update()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        factor = 1.12 if event.angleDelta().y() > 0 else 1 / 1.12
        self.cam.zoom = max(0.25, min(6.0, self.cam.zoom * factor))
        self.update()
        event.accept()

    def render_png(self, path, width=1600, height=1200):
        from PySide6.QtGui import QImage
        img = QImage(int(width), int(height), QImage.Format.Format_ARGB32)
        img.fill(QColor("#ffffff"))
        painter = QPainter(img)
        draw_scene(painter, self.scene, self.cam, int(width), int(height),
                   cut=self.cut, labels=self.show_labels,
                   highlight=self.highlight, hl_color=self.hl_color)
        painter.end()
        return img.save(path)


# ========================================================================
# 标注编辑对话框
# ========================================================================
class LabelDialog(QDialog):
    def __init__(self, store, cabinet_id, label=None, parent=None):
        super().__init__(parent)
        self.store = store
        self.cabinet_id = cabinet_id
        self.label = label or {}
        self.setWindowTitle("3D 标注")
        self.setMinimumWidth(320)
        form = QFormLayout()
        self.cb_face = QComboBox()
        for key, name in ALL_FACE_NAMES.items():
            self.cb_face.addItem(name, key)
        idx = self.cb_face.findData(self.label.get("face") or "front")
        self.cb_face.setCurrentIndex(max(0, idx))
        self.sp_x = QDoubleSpinBox(); self.sp_x.setRange(-10000, 10000)
        self.sp_y = QDoubleSpinBox(); self.sp_y.setRange(-10000, 10000)
        self.sp_x.setSuffix(" mm"); self.sp_y.setSuffix(" mm")
        self.sp_x.setValue(float(self.label.get("x") or 0))
        self.sp_y.setValue(float(self.label.get("y") or 0))
        self.ed_text = QLineEdit(self.label.get("text") or "")
        self.sp_dx = QSpinBox(); self.sp_dx.setRange(-400, 400)
        self.sp_dy = QSpinBox(); self.sp_dy.setRange(-400, 400)
        self.sp_dx.setValue(int(self.label.get("bubble_dx") or 40))
        self.sp_dy.setValue(int(self.label.get("bubble_dy") or 40))
        form.addRow("所在面:", self.cb_face)
        form.addRow("锚点 X:", self.sp_x)
        form.addRow("锚点 Y:", self.sp_y)
        form.addRow("文字:", self.ed_text)
        form.addRow("气泡偏移 X:", self.sp_dx)
        form.addRow("气泡偏移 Y:", self.sp_dy)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(btns)

    def values(self):
        return {
            "face": self.cb_face.currentData() or "front",
            "x": self.sp_x.value(),
            "y": self.sp_y.value(),
            "text": self.ed_text.text().strip(),
            "bubble_dx": float(self.sp_dx.value()),
            "bubble_dy": float(self.sp_dy.value()),
        }


# ========================================================================
# 独立三维预览窗口
# ========================================================================
class Cabinet3DWindow(QWidget):
    def __init__(self, db, cabinet_id=None, parent=None,
                 only_face=None, annotations=True, include_parts=True,
                 fast_preview=False):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.Window)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.only_face = only_face
        self.annotations = bool(annotations)
        self.include_parts = bool(include_parts)
        self.fast_preview = bool(fast_preview)
        self.setWindowTitle(
            "%s三维预览（示意）" % (FACE_NAMES.get(only_face, only_face) + "版面"
                                   if only_face else "电控柜"))
        self.resize(1080, 760)
        self.db = db
        self.store = CabinetStore(db)
        self.cabinet_id = cabinet_id

        bar = QHBoxLayout()
        bar.addWidget(QLabel("柜体:"))
        self.cb_cab = QComboBox()
        self.cb_cab.setMinimumWidth(180)
        bar.addWidget(self.cb_cab)
        bar.addWidget(QLabel("门开启:"))
        self.sl_door = QSlider(Qt.Orientation.Horizontal)
        self.sl_door.setRange(0, 110)
        # A1/A3：孔位图三维（include_parts=False）默认关门——开启的门扇会甩到
        # 柜体上方/前方，看起来就像柜内布局的板子“冒出来”了。
        self.sl_door.setValue(30 if self.include_parts else 0)
        self.sl_door.setFixedWidth(130)
        bar.addWidget(self.sl_door)
        self.lbl_door = QLabel("%d°" % self.sl_door.value())
        self.lbl_door.setMinimumWidth(34)
        bar.addWidget(self.lbl_door)
        bar.addWidget(QLabel("剖切:"))
        self.cb_cut = QComboBox()
        for key, name in (("none", "不剖切"), ("front", "去前侧"), ("back", "去后侧"),
                          ("left", "去左侧"), ("right", "去右侧"),
                          ("top", "去上侧"), ("bottom", "去下侧")):
            self.cb_cut.addItem(name, key)
        bar.addWidget(self.cb_cut)
        self.sl_cut = QSlider(Qt.Orientation.Horizontal)
        self.sl_cut.setRange(10, 90)
        self.sl_cut.setValue(50)
        self.sl_cut.setFixedWidth(110)
        bar.addWidget(self.sl_cut)
        self.chk_labels = QCheckBox("显示标注")
        self.chk_labels.setChecked(
            QSettings().value("ui/cabinet_3d_labels_visible", True, type=bool))
        self.chk_labels.setVisible(self.annotations)
        bar.addWidget(self.chk_labels)
        bar.addStretch(1)

        bar2 = QHBoxLayout()
        self.b_add_label = QPushButton("添加标注…")
        self.b_manage_label = QPushButton("标注管理…")
        self.b_step = QPushButton("导出 STP…")
        self.b_step.setToolTip("导出 STEP，供 CAD 查看和量测")
        self.b_close = QPushButton("关闭")
        if self.annotations:
            bar2.addWidget(self.b_add_label)
            bar2.addWidget(self.b_manage_label)
        for wgt in (self.b_step, self.b_close):
            bar2.addWidget(wgt)
        bar2.addStretch(1)

        # 大三维与右上角小预览共用同一套软件投影。大窗口也需要帧缓存，
        # 否则静止窗口每次重绘都会重新做投影、深度排序和文字遮挡计算。
        self.view = Cabinet3DView(self, cache_frame=True)
        self.view_controls = self.view.add_axial_controls()
        self.status = QLabel("左键拖动旋转 · 滚轮缩放 · 剖切可看内部 · 门开启角度可查干涉")
        self.status.setStyleSheet("padding:4px;color:palette(mid);")

        root = QVBoxLayout(self)
        root.addLayout(bar)
        root.addLayout(bar2)
        root.addWidget(self.view, 1)
        root.addWidget(self.status)

        self.cb_cab.currentIndexChanged.connect(self._on_cabinet_changed)
        self.sl_door.valueChanged.connect(self._on_door)
        self.cb_cut.currentIndexChanged.connect(self._on_cut)
        self.sl_cut.valueChanged.connect(self._on_cut)
        self.view.set_labels(self.chk_labels.isChecked())
        self.chk_labels.toggled.connect(self._on_labels_toggled)
        self.b_add_label.clicked.connect(self.add_label)
        self.b_manage_label.clicked.connect(self.manage_labels)
        self.b_step.clicked.connect(self.export_step_file)
        self.b_close.clicked.connect(self.close)

        self.refresh_cabinets()

    def _on_labels_toggled(self, shown):
        QSettings().setValue("ui/cabinet_3d_labels_visible", shown)
        self.view.set_labels(shown)

    # ----- 数据 -----
    def refresh_cabinets(self):
        cabs = self.db.list_cabinets()
        none_id = self.db.get_none_cabinet_id()
        if none_id is not None:
            cabs = [c for c in cabs if int(c["id"]) != int(none_id)]
        cur = self.cabinet_id
        self.cb_cab.blockSignals(True)
        self.cb_cab.clear()
        for cab in cabs:
            self.cb_cab.addItem(cab["name"], cab["id"])
        self.cb_cab.blockSignals(False)
        if cabs:
            idx = self.cb_cab.findData(cur) if cur is not None else 0
            self.cb_cab.setCurrentIndex(max(0, idx))
            self.cabinet_id = self.cb_cab.currentData()
        else:
            self.cabinet_id = None
        self.reload()

    def set_cabinet(self, cabinet_id):
        if cabinet_id is None:
            return
        if cabinet_id != self.cabinet_id:
            self.cabinet_id = cabinet_id
            self.refresh_cabinets()
        else:
            self.reload()

    def _on_cabinet_changed(self, *_):
        self.cabinet_id = self.cb_cab.currentData()
        self.reload()

    def reload(self):
        if self.cabinet_id is None:
            self.view.set_scene(Scene())
            self.status.setText("当前工程没有柜体。")
            return
        if self.only_face:
            scene = build_face_scene(self.db, self.store, self.cabinet_id,
                                     self.only_face, cut_holes=True,
                                     show_dims=self.annotations,
                                     show_hole_text=self.annotations,
                                     hole_preview_tolerance=(
                                         0.15 if self.fast_preview else 0.0),
                                     mesh_decimation=(
                                         PREVIEW_MESH_FACES
                                         if self.fast_preview else 0))
        else:
            scene = build_scene(self.db, self.store, self.cabinet_id,
                                door_open=self.sl_door.value(),
                                show_dims=self.annotations,
                                show_hole_text=self.annotations,
                                show_labels=self.annotations,
                                include_parts=self.include_parts,
                                cut_holes=True,
                                hole_preview_tolerance=(
                                    0.15 if (self.fast_preview
                                             or not self.include_parts)
                                    else 0.0),
                                mesh_decimation=(
                                    PREVIEW_MESH_FACES
                                    if self.fast_preview else 0))
        self.view.set_scene(scene)
        self._apply_cut()
        cab = self.db.get_cabinet(self.cabinet_id) or {}
        shell = self.store.shell_config(self.cabinet_id)
        if self.only_face:
            self.status.setText(
                "版面：%s · 只显示该版面的安装板 / 零部件 / 孔位（不含柜壳） · 面片 %d"
                % (FACE_NAMES.get(self.only_face, self.only_face),
                   len(scene.quads) + len(scene.patches)))
            return
        self.status.setText(
            "柜体 %s · %.0f×%.0f×%.0f mm · 开门方式：%s · 模型面片 %d"
            % (cab.get("name") or "", float(cab.get("w") or 0),
               float(cab.get("h") or 0), float(cab.get("d") or 0),
               DOOR_MODE_NAMES.get(shell.get("door_mode"), "无门"),
               len(scene.quads) + len(scene.patches)))

    def _on_door(self, value):
        self.lbl_door.setText("%d°" % int(value))
        if self.cabinet_id is None or self.only_face:
            return
        scene = build_scene(self.db, self.store, self.cabinet_id,
                            door_open=value,
                            show_dims=self.annotations,
                            show_hole_text=self.annotations,
                            show_labels=self.annotations,
                            include_parts=self.include_parts,
                            cut_holes=True,
                            hole_preview_tolerance=(
                                0.15 if (self.fast_preview
                                         or not self.include_parts)
                                else 0.0),
                            mesh_decimation=(
                                PREVIEW_MESH_FACES
                                if self.fast_preview else 0))
        self.view.set_scene(scene)
        self._apply_cut()

    def _on_cut(self, *_):
        self._apply_cut()

    def _apply_cut(self):
        mode = self.cb_cut.currentData() or "none"
        if mode == "none" or self.cabinet_id is None:
            self.view.set_cut(None)
            return
        ratio = self.sl_cut.value() / 100.0
        axis, sign = {"front": (1, 1), "back": (1, -1),
                      "left": (0, 1), "right": (0, -1),
                      "top": (2, -1), "bottom": (2, 1)}[mode]
        bounds = self.view.scene.bounds
        low, high = bounds[axis], bounds[axis + 3]
        point = [0.0, 0.0, 0.0]
        normal = [0.0, 0.0, 0.0]
        point[axis] = low + (high - low) * (ratio if sign > 0 else 1 - ratio)
        normal[axis] = float(sign)
        self.view.set_cut((tuple(point), tuple(normal)))

    # ----- 标注 -----
    def add_label(self):
        if self.cabinet_id is None:
            return
        dlg = LabelDialog(self.store, self.cabinet_id, None, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            vals = dlg.values()
            if not vals["text"]:
                QMessageBox.information(self, "3D 标注", "标注文字不能为空。")
                return
            self.store.add_label(self.cabinet_id, **vals)
            self.reload()

    def manage_labels(self):
        if self.cabinet_id is None:
            return
        labels = self.store.labels(self.cabinet_id)
        dlg = QDialog(self)
        dlg.setWindowTitle("标注管理")
        dlg.resize(420, 280)
        lst = QListWidget(dlg)
        for lab in labels:
            lst.addItem("%s  %s" % (ALL_FACE_NAMES.get(lab.get("face"), ""),
                                    lab.get("text") or ""))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dlg)
        bar = QHBoxLayout()
        b_add = QPushButton("新增…")
        b_edit = QPushButton("编辑…")
        b_del = QPushButton("删除")
        for b in (b_add, b_edit, b_del):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(btns)
        root = QVBoxLayout(dlg)
        root.addWidget(lst, 1)
        root.addLayout(bar)

        def selected():
            row = lst.currentRow()
            return labels[row] if 0 <= row < len(labels) else None

        def do_add():
            dlg2 = LabelDialog(self.store, self.cabinet_id, None, dlg)
            if dlg2.exec() == QDialog.DialogCode.Accepted:
                vals = dlg2.values()
                if vals["text"]:
                    self.store.add_label(self.cabinet_id, **vals)
            dlg.reload = True
            dlg.accept()

        def do_edit():
            lab = selected()
            if lab is None:
                return
            dlg2 = LabelDialog(self.store, self.cabinet_id, lab, dlg)
            if dlg2.exec() == QDialog.DialogCode.Accepted:
                self.store.update_label(lab["id"], **dlg2.values())
            dlg.accept()

        def do_del():
            lab = selected()
            if lab is None:
                return
            self.store.delete_label(lab["id"])
            dlg.accept()

        b_add.clicked.connect(do_add)
        b_edit.clicked.connect(do_edit)
        b_del.clicked.connect(do_del)
        btns.rejected.connect(dlg.reject)
        dlg.exec()
        self.reload()

    # ----- 导出 -----
    def export_step_file(self):
        from . import i18n

        if self.cabinet_id is None:
            return False
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("导出 STEP"), project_filename(self.db, "柜体三维.stp"),
            "STEP (*.stp *.step)")
        if not path:
            return False
        if not path.lower().endswith((".stp", ".step")):
            path += ".stp"
        try:
            from .import_progress import run_import

            check_export_target(path, replace=True)
            scene = self.view.scene
            faces, lines, approximated, has_surfaces = run_import(
                self, i18n.tr("导出 STEP"), i18n.tr("正在生成柜内布局 STEP…"),
                lambda: export_step(path, scene))
        except (OSError, ValueError) as exc:
            self.status.setText(export_error_message(exc, path))
            return False
        if lines:
            note = i18n.trf("（{faces} 个面片；{lines} 条刻线/十字未导出，STEP 只表达面）",
                            faces=faces, lines=lines)
        else:
            note = i18n.trf("（{faces} 个面片）", faces=faces)
        if approximated:
            note += i18n.trf(" {n} 个零件使用近似几何。重新导入原始 STEP 可恢复实体。",
                             n=approximated)
        elif has_surfaces:
            note += i18n.tr(" 文件包含开放曲面。")
        self.status.setText(i18n.trf("已导出 STEP：{path}{note}", path=path, note=note))
        return True
