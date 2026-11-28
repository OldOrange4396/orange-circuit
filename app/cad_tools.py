"""CAD 风格精确输入的公共工具：坐标指令解析、正交约束、端点/中点/交点捕捉。

坐标约定与 cabinet_store 保持一致：板左下角为原点，X 向右、Y 向上，单位 mm。
本模块只做纯计算，不依赖具体窗口，便于离屏测试。
"""
import math

# 捕捉类型优先级：数字越小越优先（端点 > 交点 > 中点 > 圆心 > 象限点 > 板角）
SNAP_RANK = {
    "端点": 0,
    "交点": 1,
    "中点": 2,
    "圆心": 3,
    "象限点": 4,
    "板角": 5,
    "板中点": 6,
}

# 交点计算上限：避免孔数量很多时组合爆炸
MAX_SEGMENTS = 400


def circumcircle(first, second, third):
    """Return the center and radius through three non-collinear points."""
    ax, ay = first
    bx, by = second[0] - ax, second[1] - ay
    cx, cy = third[0] - ax, third[1] - ay
    b2, c2 = bx * bx + by * by, cx * cx + cy * cy
    det = 2 * (bx * cy - by * cx)
    if abs(det) <= 1e-12 * max(b2, c2):
        return None
    x = (b2 * cy - c2 * by) / det
    y = (bx * c2 - cx * b2) / det
    return ax + x, ay + y, math.hypot(x, y)


def annotation_extension_segments(points):
    """读取标注延长线，兼容早期 DXF 导入的平铺坐标。"""
    points = points or ()
    if points and isinstance(points[0], (int, float)):
        points = tuple(zip(points[::2], points[1::2]))
    return list(zip(points[::2], points[1::2]))


def _split(text):
    """把 "x,y" / "x y" / "x，y" 拆成两个字符串；失败返回 None。"""
    raw = str(text or "").strip().replace("，", ",").replace("；", ";")
    if not raw:
        return None
    if "," in raw:
        parts = [p for p in raw.split(",") if p.strip() != ""]
    else:
        parts = raw.split()
    if len(parts) != 2:
        return None
    return parts[0].strip(), parts[1].strip()


def parse_point(text, base=None):
    """解析坐标指令。

    支持三种写法：
    - `100,200`：绝对坐标（板左下角为原点）
    - `@10,20`：相对上一点的偏移
    - `@50<30`：极坐标，长度 50、角度 30°（相对上一点）

    返回 (x, y)；无法解析或缺少相对基准时返回 None。
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    relative = raw.startswith("@")
    body = raw[1:].strip() if relative else raw
    if relative and base is None:
        return None
    if relative and "<" in body:
        pair = body.split("<", 1)
        try:
            length = float(pair[0])
            angle = math.radians(float(pair[1]))
        except ValueError:
            return None
        return (float(base[0]) + length * math.cos(angle),
                float(base[1]) + length * math.sin(angle))
    parts = _split(body)
    if parts is None:
        return None
    try:
        x, y = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if relative:
        return (float(base[0]) + x, float(base[1]) + y)
    return (x, y)


def ortho_point(base, point):
    """正交约束：把点限制在相对 base 的水平或竖直方向上（取位移较大的轴）。"""
    if base is None or point is None:
        return point
    dx = float(point[0]) - float(base[0])
    dy = float(point[1]) - float(base[1])
    if abs(dx) >= abs(dy):
        return (float(point[0]), float(base[1]))
    return (float(base[0]), float(point[1]))


def _segment_intersection(s1, s2):
    """两条线段的交点；平行/端点相接/不相交返回 None。"""
    (x1, y1), (x2, y2) = s1
    (x3, y3), (x4, y4) = s2
    den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(den) < 1e-12:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
    u = ((x1 - x3) * (y1 - y2) - (y1 - y3) * (x1 - x2)) / den
    if 1e-9 < t < 1.0 - 1e-9 and 1e-9 < u < 1.0 - 1e-9:
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
    return None


class SnapEngine:
    """收集板面图元的特征点并做容差捕捉。

    `snap()` 的容差单位是 mm，由界面按当前缩放换算（屏幕像素 → mm）。
    """

    def __init__(self):
        self.points = []       # [(x, y, 类型)]
        self.segments = []     # [((x1,y1),(x2,y2))]
        self._intersections = None

    # ----- 构建 -----
    def clear(self):
        self.points = []
        self.segments = []
        self._intersections = None

    def add_point(self, x, y, kind="端点"):
        try:
            self.points.append((float(x), float(y), str(kind)))
        except (TypeError, ValueError):
            return

    def add_segment(self, p1, p2):
        if len(self.segments) < MAX_SEGMENTS:
            self.segments.append(((float(p1[0]), float(p1[1])),
                                  (float(p2[0]), float(p2[1]))))
            self._intersections = None

    def add_polygon(self, points, closed=True):
        """加入多边形：顶点=端点、边中点=中点、边=线段。"""
        pts = [(float(p[0]), float(p[1])) for p in (points or []) if len(p) >= 2]
        if not pts:
            return
        for x, y in pts:
            self.add_point(x, y, "端点")
        pairs = list(zip(pts, pts[1:]))
        if closed and len(pts) > 2:
            pairs.append((pts[-1], pts[0]))
        for (x1, y1), (x2, y2) in pairs:
            self.add_point((x1 + x2) / 2.0, (y1 + y2) / 2.0, "中点")
            self.add_segment((x1, y1), (x2, y2))

    def add_circle(self, cx, cy, r):
        cx, cy, r = float(cx), float(cy), float(r)
        self.add_point(cx, cy, "圆心")
        for ang in (0.0, 90.0, 180.0, 270.0):
            rad = math.radians(ang)
            self.add_point(cx + r * math.cos(rad), cy + r * math.sin(rad), "象限点")

    def add_rect(self, x, y, w, h):
        x, y, w, h = float(x), float(y), float(w), float(h)
        self.add_polygon([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])

    # ----- 交点 -----
    def _ensure_intersections(self):
        if self._intersections is not None:
            return
        found = []
        n = len(self.segments)
        for i in range(n):
            for j in range(i + 1, n):
                pt = _segment_intersection(self.segments[i], self.segments[j])
                if pt is not None:
                    found.append((pt[0], pt[1], "交点"))
        self._intersections = found

    # ----- 捕捉 -----
    def snap(self, x, y, tol=1.0):
        """返回 (x, y, 捕捉类型)；容差内无命中时原样返回且类型为空串。"""
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            return (x, y, "")
        tol = max(1e-6, float(tol or 0))
        self._ensure_intersections()
        best = None
        for px, py, kind in self.points + self._intersections:
            d = math.hypot(px - x, py - y)
            if d > tol:
                continue
            rank = SNAP_RANK.get(kind, 99)
            score = (rank, d)
            if best is None or score < best[0]:
                best = (score, px, py, kind)
        if best is None:
            return (x, y, "")
        return (best[1], best[2], best[3])

    def snap_many(self, x, y, tol=1.0):
        """返回容差内所有候选，供界面画提示（按优先级排序）。"""
        self._ensure_intersections()
        out = []
        for px, py, kind in self.points + self._intersections:
            d = math.hypot(px - x, py - y)
            if d <= float(tol or 0):
                out.append((SNAP_RANK.get(kind, 99), d, px, py, kind))
        out.sort()
        return [(px, py, kind) for _r, _d, px, py, kind in out]


def format_point(x, y):
    """坐标显示：整数不带小数，其它保留 1 位。"""
    def one(v):
        v = float(v)
        return "%d" % round(v) if abs(v - round(v)) < 1e-6 else "%.1f" % v
    return "%s, %s" % (one(x), one(y))
