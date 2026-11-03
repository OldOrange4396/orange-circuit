"""原理图画布：QGraphicsScene/View、柜内/柜外中线、元件图元。"""
import json
import math
import re
import uuid

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QCursor, QFont, QFontMetricsF, QImage,
                           QPainter, QPainterPath, QPainterPathStroker, QPixmap, QPen,
                           QTransform)
from PySide6.QtWidgets import (QColorDialog, QGraphicsItem, QGraphicsScene,
                               QGraphicsSimpleTextItem, QGraphicsTextItem, QGraphicsView,
                               QMenu, QMessageBox)

from . import i18n
from .db import (CATEGORY_NAMES, MOUNT_NAMES, TAG_PREFIX, WIRE_DEFAULTS, normalize_wire,
                 resolve_variant, PIN_LEVEL_CATEGORIES, plug_display_name)


def _dir_xy(d):
    """出线方向兼容：元组 (dx, dy) 直接使用；旧标量 ±1 视为水平方向。"""
    if isinstance(d, (tuple, list)) and len(d) >= 2:
        return float(d[0]), float(d[1])
    return float(d), 0.0


def symbol_origin(sym):
    """符号坐标原点（= 图形化编辑器虚线框中心）。

    编辑器里的虚线框以 (frame_x, frame_y) 为中心、w×h 大小；
    shapes/pins/labels 存的是编辑器场景绝对坐标。图纸图元以自身原点为中心，
    因此需先减去该中心，两者才能完全一致。
    """
    sym = sym or {}
    fx = sym.get("frame_x")
    fy = sym.get("frame_y")
    return ((0.0 if fx is None else float(fx)),
            (0.0 if fy is None else float(fy)))


def normalize_symbol_origin(sym):
    """把符号坐标平移为“图元原点 = 虚线框中心”，返回新 dict（幂等）。

    纯点位符号（无 shapes）不做平移：这类点位符号本身就是一个连接点，
    点位坐标就是图纸上的落点；若按历史遗留的虚线框偏移平移，
    会让点位在图纸上偏离编辑器/放置位置（柜子点位“跑到上方”的根因）。
    """
    if not isinstance(sym, dict):
        return sym
    import copy as _copy
    obj = _copy.deepcopy(sym)
    ox, oy = symbol_origin(obj)
    if abs(ox) < 0.01 and abs(oy) < 0.01:
        return obj
    if not obj.get("shapes"):
        obj["frame_x"] = 0.0
        obj["frame_y"] = 0.0
        return obj
    for s in obj.get("shapes") or []:
        if not isinstance(s, dict):
            continue
        for k in ("x", "cx", "x1", "x2", "px"):
            if s.get(k) is not None:
                s[k] = float(s[k]) - ox
        for k in ("y", "cy", "y1", "y2", "py"):
            if s.get(k) is not None:
                s[k] = float(s[k]) - oy
    for p in obj.get("pins") or []:
        if isinstance(p, dict):
            p["x"] = float(p.get("x", 0) or 0) - ox
            p["y"] = float(p.get("y", 0) or 0) - oy
    for l in obj.get("labels") or []:
        if isinstance(l, dict):
            if l.get("x") is not None:
                l["x"] = float(l["x"]) - ox
            if l.get("y") is not None:
                l["y"] = float(l["y"]) - oy
    obj["frame_x"] = 0.0
    obj["frame_y"] = 0.0
    return obj


def unified_pin_cell(pin_symbols, pin_ids, default_w=44.0, default_h=36.0):
    """同一插头（插头分组）共用的“图形单元”：(w, h, shapes, pin)。

    柜子/控制器的插头是一个整体，各针脚只是同一插头里的不同点位，
    因此整组只保留一套外形与点位位置（与端子排“每片端子一个小单元”同理）。
    图形化编辑器与图纸渲染共用本规则，保证“编辑器所见 = 图纸所得”。

    取组内最常见的框尺寸；并列时取最接近默认尺寸的那个（避免把某次误拖
    手柄产生的异常框当成标准）；图形与点位属性取自该成员。
    返回 None 表示组内没有可用符号。
    """
    frames = {}
    for pid in pin_ids or []:
        sym = (pin_symbols or {}).get(str(pid), (pin_symbols or {}).get(pid))
        if not isinstance(sym, dict):
            continue
        try:
            key = (round(float(sym.get("w")), 2), round(float(sym.get("h")), 2))
        except (TypeError, ValueError):
            continue
        frames.setdefault(key, []).append((pid, sym))
    if not frames:
        return None

    def _rank(kv):
        count = len(kv[1])
        dist = abs(kv[0][0] - default_w) + abs(kv[0][1] - default_h)
        return (count, -dist)

    (w, h), members = max(frames.items(), key=_rank)
    rep_pid, rep = members[0]
    shapes = next((d.get("shapes") for _p, d in members
                   if isinstance(d.get("shapes"), list) and d.get("shapes")), None)
    if shapes is None:
        groups = sorted(frames.values(), key=len, reverse=True)
        shapes = next((d.get("shapes") for grp in groups for _p, d in grp
                       if d.get("shapes")), [])
    pin = {}
    for p in rep.get("pins") or []:
        if isinstance(p, dict) and p.get("pin_id") == rep_pid:
            pin = p
            break
    if not pin:
        pin = (rep.get("pins") or [{}])[0] if rep.get("pins") else {}
    return (float(w), float(h), [dict(s) for s in (shapes or [])], dict(pin))


def normalize_label_template(text):
    """把旧版默认标题模板升级为“名称-插头-针脚号”格式。

    旧版图形化编辑器自动生成的标题固定为 "{name}·{plug}"，
    升级后统一成 "{name}-{plug}-{pin}"（单引脚实例显示针脚号，
    整插头实例自动省略针脚号），用户自定义的其它文字原样保留。
    注意：只升级带“·”的旧默认值；"{name}-{plug}" 与用户手改后删掉 {pin}
    的结果无法区分，继续改写会导致用户删掉的 {pin} 又被加回来。
    """
    raw = str(text or "")
    legacy = {
        "{name}·{plug}": "{name}-{plug}-{pin}",
        "{name} · {plug}": "{name}-{plug}-{pin}",
        "{name}·{plug}·{pin}": "{name}-{plug}-{pin}",
        "{name} · {plug} · {pin}": "{name}-{plug}-{pin}",
    }
    return legacy.get(raw.strip(), raw)


def fill_label_placeholders(text, pin_label="", part_name="", plug="", wire_plug="",
                            term="", part="", count=None, tag="", model="", plug_no="",
                            element="", pin_def="", pin_desc=""):
    """模板说明文字占位符替换（编辑器预览与图纸渲染共用，保证所见即所得）。

    {pin}=引脚序号  {name}=零部件名称  {plug}=零件端插头型号  {wire_plug}=线束端插头型号
    {plug_no}=插头序号  {term}=端子排自动序号
    {pin_def}=引脚定义（设备库“插头与引脚”页）  {pin_desc}=引脚说明（设备库）
    {element}=元件名称（元件列表中新建的元件名称，即项目零部件名称）
    {part}=旧版柜内零部件名称（兼容旧模板）  {count}/{tag}/{model} 为旧版保留。
    占位符为空时（如整插头实例没有单个针脚号）连带去掉相邻的 "-" "·" "/" 分隔符，
    避免标题末尾或中间留下悬空分隔符（"A柜-插头1-{pin}" → "A柜-插头1"）。
    """
    t = str(text or "")
    # 插头显示名去“插头”前缀，直接用序号（{plug_no} 保持原样）
    if plug:
        plug = plug_display_name(plug, plug_no)
    for key, val in (("pin", pin_label), ("name", part_name),
                     ("plug", plug), ("wire_plug", wire_plug), ("plug_no", plug_no),
                     ("term", term), ("element", element),
                     ("pin_def", pin_def), ("pin_desc", pin_desc),
                     ("part", part), ("count", count), ("tag", tag), ("model", model)):
        ph = "{" + key + "}"
        s = "" if val is None else str(val)
        if s:
            t = t.replace(ph, s)
            continue
        # 空占位符：连同相邻分隔符一起删除
        t = re.sub(r"[-·/ ]\s*" + re.escape(ph), "", t)
        t = re.sub(re.escape(ph) + r"\s*[-·/ ]", "", t)
        t = t.replace(ph, "")
    # 收敛空占位符留下的重复分隔符
    t = re.sub(r"([-·/])(?:\s*[-·/])+", r"\1", t)
    return t.strip(" -·/")

# Qt 线型映射
_LINE_TYPE_MAP = {
    "solid": Qt.PenStyle.SolidLine,
    "dash": Qt.PenStyle.DashLine,
    "dot": Qt.PenStyle.DotLine,
    "dashdot": Qt.PenStyle.DashDotLine,
}

# 图纸底色：False=白纸黑线（默认），True=黑纸白线（由主窗口按程序底色切换）
DARK_CANVAS = False

# 常见线色 → 中文颜色名（与主窗口 BASIC_COLORS 保持一致）
_WIRE_COLOR_NAMES = {
    "#000000": "黑", "#ffffff": "白", "#c62828": "红", "#f9a825": "橙",
    "#ffff00": "黄", "#2e7d32": "绿", "#0097a7": "青", "#1565c0": "蓝",
    "#6a1b9a": "紫", "#ec407a": "粉",
}


def wire_color_name(value):
    """线色转中文名称；未识别的颜色返回 #RRGGBB。"""
    c = QColor(value or "")
    if not c.isValid():
        return str(value or "").upper()
    return _WIRE_COLOR_NAMES.get(c.name().lower(), c.name().upper())


def INK(color):
    """按图纸底色自适应墨迹/填充色。

    白纸：原样返回；黑纸：灰阶亮度反转（黑↔白、浅底变深），
    彩色保留色相并提亮/压暗，保证在深色纸面上仍然可分。
    """
    if not DARK_CANVAS:
        return QColor(color)
    c = QColor(color)
    if not c.isValid():
        return c
    h, s, l, a = c.getHsl()
    if s < 18:                      # 灰阶：白底→深灰、黑线→白
        l = 255 - l
    elif l < 110:                   # 深色彩：提亮
        l = min(235, l + 110)
    elif l > 190:                   # 浅色彩：压暗
        l = max(40, l - 110)
    else:
        l = min(245, l + 60)
    return QColor.fromHsl(max(h, 0), s, l, a)


class _UprightTextPainter:
    """镜像图元专用画笔代理：图形随图元镜像翻转，文字保持正常方向。

    只重写 drawText：以文字矩形中心/文字基点为轴做一次反向缩放，
    抵消图元 transform 的镜像，使文字位置跟着镜像移动但字形不翻转。
    """

    def __init__(self, painter, sx, sy):
        self._p = painter
        self._sx = float(sx)
        self._sy = float(sy)

    def __getattr__(self, name):
        return getattr(self._p, name)

    def drawText(self, *args):
        if not args:
            return
        a = args[0]
        if isinstance(a, QRectF):
            ax, ay = a.center().x(), a.center().y()
        elif isinstance(a, QPointF):
            ax, ay = a.x(), a.y()
        elif isinstance(a, QRect):
            ax, ay = a.center().x(), a.center().y()
        else:
            ax, ay = 0.0, 0.0
        p = self._p
        p.save()
        p.translate(ax, ay)
        p.scale(self._sx, self._sy)
        p.translate(-ax, -ay)
        p.drawText(*args)
        p.restore()


GRID = 10          # 捕捉网格
ALIGN_TOL = 8.0    # 同高对齐吸附阈值（只比较引脚点位中心 y）
AXIS_TOL = 18.0    # 画线轴向容错：轻微偏移也自动锁定为水平/垂直（约 2 格）
FRAME_MARGIN = 20  # 图框内边框留白
ARC_R = 6.0        # 交叉跳线圆弧半径
ARC_KEEPOUT = 8.0  # 交叉点距线段端点小于该值时不挖圆弧（避免整段线段被挖空消失）


def color_to_str(color):
    """颜色存储字符串：不透明 → #RRGGBB；带透明度 → #AARRGGBB（Qt 可解析）。"""
    c = color if isinstance(color, QColor) else QColor(color)
    if not c.isValid():
        return ""
    if c.alpha() >= 255:
        return c.name(QColor.NameFormat.HexRgb)
    return c.name(QColor.NameFormat.HexArgb)


def pick_color_alpha(parent, current="#212121", title="选择颜色"):
    """带透明度通道的颜色选择框；返回 QColor（取消时为无效色）。"""
    c = QColor(current or "#212121")
    if not c.isValid():
        c = QColor("#212121")
    dlg = QColorDialog(c, parent)
    dlg.setWindowTitle(i18n.tr(title))
    dlg.setOption(QColorDialog.ColorDialogOption.ShowAlphaChannel, True)
    if dlg.exec() == QColorDialog.DialogCode.Accepted:
        return dlg.currentColor()
    return QColor()


def css_background(color):
    """把颜色转成 QSS 可用的背景值（带透明度时用 rgba）。"""
    c = color if isinstance(color, QColor) else QColor(color)
    if not c.isValid():
        return "transparent"
    if c.alpha() >= 255:
        return c.name()
    return "rgba(%d,%d,%d,%d)" % (c.red(), c.green(), c.blue(), c.alpha())


def _cross_ref_cursor():
    """跨页连接模式光标：空心圆 + 斜杠（Ø 形），18px 小尺寸。"""
    pm = QPixmap(18, 18)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(INK("#212121"), 1.5)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(4, 4, 10, 10)          # 空心圆 r=5 圆心(9,9)
    d = 7.0 * 0.7071                     # 斜杠伸出圆外
    p.drawLine(QPointF(9 - d, 9 + d), QPointF(9 + d, 9 - d))
    p.end()
    return QCursor(pm)


def _line_cursor():
    """画线模式光标：绿色细十字（区别于放置 / 跨页光标）。"""
    pm = QPixmap(17, 17)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(INK("#2e7d32"), 1.4))
    p.drawLine(8, 1, 8, 15)
    p.drawLine(1, 8, 15, 8)
    p.end()
    return QCursor(pm, 8, 8)


def _find_cursor():
    """查找模式光标：蓝色放大镜。"""
    pm = QPixmap(20, 20)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(INK("#1565c0"), 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(3, 3, 9, 9)
    p.drawLine(QPointF(11, 11), QPointF(17, 17))
    p.end()
    return QCursor(pm, 9, 9)


def _place_cursor():
    """放置模式光标：蓝色小方框加号（区别于画线 / 跨页光标）。"""
    pm = QPixmap(17, 17)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(INK("#1565c0"), 1.5))
    p.drawRect(4, 4, 9, 9)
    p.drawLine(8, 1, 8, 16)
    p.drawLine(1, 8, 16, 8)
    p.end()
    return QCursor(pm, 8, 8)


def _terminal_cursor():
    """端子排放置光标：12px 实心红圆 + 细白边，热点居中。"""
    pm = QPixmap(16, 16)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(QColor("#ffffff"), 1.0))
    p.setBrush(QBrush(INK("#e53935")))
    p.drawEllipse(QRectF(2.5, 2.5, 11.0, 11.0))
    p.end()
    return QCursor(pm, 8, 8)


def _annot_cursor():
    """线号标注模式光标：橙棕色笔形，18px 小尺寸。"""
    pm = QPixmap(18, 18)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    col = INK("#e65100")
    pen = QPen(col, 3.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.drawLine(QPointF(4.5, 13.5), QPointF(12.0, 6.0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(col))
    nib = QPainterPath()
    nib.moveTo(1.5, 16.5)
    nib.lineTo(6.2, 15.4)
    nib.lineTo(2.6, 11.8)
    nib.closeSubpath()
    p.drawPath(nib)
    p.end()
    return QCursor(pm, 3, 15)

CAT_COLORS = {
    "relay": "#1565c0", "contactor": "#00695c", "controller": "#4527a0",
    "sensor": "#ef6c00", "switch": "#6d4c41", "breaker": "#c62828",
    "power": "#2e7d32", "terminal": "#546e7a", "other": "#37474f",
}


def next_tag(items, category):
    """按类别前缀分配下一个位号，如 K1、KM2。"""
    prefix = TAG_PREFIX.get(category, "P")
    nums = []
    for it in items:
        t = it.element.get("tag", "")
        if t.startswith(prefix):
            tail = t[len(prefix):]
            if tail.isdigit():
                nums.append(int(tail))
    return f"{prefix}{max(nums, default=0) + 1}"


def compute_pin_layout(device, variant=None, connector_id=None):
    """按设备连接器引脚计算符号尺寸与引脚局部坐标。

    优先使用设备库中手动保存的点位（symbol），否则按 variant 选择自动布局策略。
    connector_id 非 None → 只用该 connector 的 pins（用于独立调用插头级零部件）。
    返回 (宽, 高, [(针脚标签, 插头型号, 局部坐标 QPointF, pin_id), ...])。
    """
    # 展平全部引脚（可选：只保留某 connector）
    flat = []
    connectors = device.get("connectors", [])
    if connector_id is not None:
        connectors = [c for c in connectors if c.get("id") == connector_id]
    for conn in connectors:
        for p in conn.get("pins", []):
            label = p.get("number") or p.get("name") or ""
            flat.append((label, conn.get("model") or "", p.get("id")))
    if not flat:
        flat = [("1", "", None), ("2", "", None)]

    sym = device.get("symbol") or {}
    if isinstance(sym, str):
        try:
            sym = json.loads(sym)
        except Exception:
            sym = {}
    overrides = {}
    if isinstance(sym, dict):
        for sp in sym.get("pins", []):
            if sp.get("pin_id") is not None:
                overrides[sp["pin_id"]] = (sp.get("x", 0.0), sp.get("y", 0.0))

    # 解析 variant
    if variant is None:
        variant = resolve_variant(device.get("category", "other"),
                                  device.get("symbol_variant", "auto"))

    # 端子排模板：图形化只编辑一个模板端子的样子，其余端子按模板横向复制
    tmpl = sym.get("terminal_template") if isinstance(sym, dict) else None
    if variant == "terminal" and isinstance(tmpl, dict) and tmpl.get("pins"):
        tw, th, auto = _layout_terminal_template(flat, tmpl)
        return tw, th, [(label, model, pt, pid)
                        for (label, model, pid), (_l, _m, pt) in zip(flat, auto)]

    # 端子排逐引脚图形（新版图形化编辑器）：按各自图形宽度一字排开，避免重叠
    psyms = sym.get("pin_symbols") if isinstance(sym, dict) else None
    if isinstance(psyms, dict) and psyms \
            and device.get("category") == "terminal" and not tmpl:

        widths, heights, auto = [], [], []
        x = 0.0
        for _label, _model, pid in flat:
            s = psyms.get(str(pid), psyms.get(pid)) or {}
            wd = max(18.0, float(s.get("w", 44) or 44) + 4.0)
            widths.append(wd)
            heights.append(float(s.get("h", 36) or 36))
            auto.append(QPointF(x + wd / 2.0, 0.0))
            x += wd
        total = sum(widths)
        shift = -total / 2.0
        pts = [(label, model, QPointF(pt.x() + shift, pt.y()), pid)
               for (label, model, pid), pt in zip(flat, auto)]
        return (max(60.0, total + 24.0), max(heights, default=36.0) + 20.0, pts)

    if overrides:
        w = float(sym.get("w", 150.0))
        h = float(sym.get("h", 64.0))
        pts = []
        auto = _auto_layout_by_variant(flat, variant)[2]
        for (label, model, pid), (_l, _m, auto_pt) in zip(flat, auto):
            if pid in overrides:
                pts.append((label, model, QPointF(*overrides[pid]), pid))
            else:
                pts.append((label, model, auto_pt, pid))
        return w, h, pts

    w, h, auto = _auto_layout_by_variant(flat, variant)
    return w, h, [(label, model, pt, pid) for (label, model, pid), (_, _, pt)
                  in zip(flat, auto)]


def _auto_layout(flat):
    """默认左右均分布局（simple variant）。返回 (宽, 高, [(label, model, QPointF), ...])。"""
    return _auto_layout_by_variant(flat, "simple")


def _auto_layout_by_variant(flat, variant):
    """根据 variant 选择自动布局策略。"""
    if variant == "split":
        return _layout_split(flat)
    if variant == "terminal":
        return _layout_terminal(flat)
    if variant == "multipage":
        return _layout_multipage(flat)
    # simple / default
    return _layout_simple(flat)


def _layout_simple(flat):
    """simple：左右均分。"""
    left = flat[:(len(flat) + 1) // 2]
    right = flat[(len(flat) + 1) // 2:]
    spacing = 18.0
    rows = max(len(left), len(right))
    w = 150.0 if rows > 4 else 130.0
    h = max(64.0, rows * spacing + 30.0)
    pts = []
    for side, group in (("L", left), ("R", right)):
        n = len(group)
        for i, item in enumerate(group):
            y = (i - (n - 1) / 2.0) * spacing if n > 1 else 0.0
            x = -w / 2 if side == "L" else w / 2
            pts.append((item[0], item[1], QPointF(x, y)))
    ordered = []
    li = ri = 0
    left_n = len(left)
    for idx in range(len(flat)):
        if idx < left_n:
            ordered.append(pts[li])
            li += 1
        else:
            ordered.append(pts[left_n + ri])
            ri += 1
    return w, h, ordered


def _layout_split(flat):
    """split：按连接器（功能组）分左右两列；不分组时退化为 simple，但间距加大。"""
    # 把 flat 按 model 分组
    groups = []   # [(model, [item_idx_list])]
    idx_map = {}  # flat_idx -> group_index
    for i, (_, model, _) in enumerate(flat):
        if groups and groups[-1][0] == model:
            groups[-1][1].append(i)
            idx_map[i] = len(groups) - 1
        else:
            groups.append((model, [i]))
            idx_map[i] = len(groups) - 1
    spacing = 20.0
    col_gap = 140.0    # 两个功能方块中心距
    n_groups = len(groups)
    if n_groups < 2:
        # 没分组：退化为 simple，整体拉开 w/h
        w, h, ordered = _layout_simple(flat)
        return w + 40, h, ordered
    # 两个功能组：左列方块 + 右列方块
    col_left = groups[0][1]
    col_right = groups[1][1]
    rows = max(len(col_left), len(col_right))
    w = col_gap + 40.0   # 两侧各留 20px
    h = max(80.0, rows * spacing + 40.0)
    pts_by_idx = {}
    for side, indices in (("L", col_left), ("R", col_right)):
        n = len(indices)
        for local_i, flat_i in enumerate(indices):
            y = (local_i - (n - 1) / 2.0) * spacing if n > 1 else 0.0
            x = -col_gap / 2 if side == "L" else col_gap / 2
            pts_by_idx[flat_i] = QPointF(x, y)
    ordered = [(flat[i][0], flat[i][1], pts_by_idx.get(i, QPointF(0, 0)))
               for i in range(len(flat))]
    return w, h, ordered


def _layout_terminal(flat):
    """terminal：所有点位独立一字排开（横向单排），每位一个端子格，
    线束向上出线；顶/底层由用户用不同插头分开放置区分，不再自动分上下两排。"""
    n = max(1, len(flat))
    spacing = 18.0
    w = max(60.0, n * spacing + 24.0)
    h = 30.0
    x0 = -(n - 1) * spacing / 2.0
    pts = [(label, model, QPointF(x0 + i * spacing, -9.0))
           for i, (label, model, pid) in enumerate(flat)]
    return w, h, pts


def _layout_terminal_template(flat, tmpl):
    """按端子模板排布：所有端子位按模板列距一字排开（与柜子点位做法一致）。"""
    tpins = tmpl.get("pins", [])
    if not tpins:
        return _layout_terminal(flat)
    pitch = max(8.0, float(tmpl.get("w", 16.0)) + 4.0)
    n = max(1, len(flat))
    w = max(60.0, n * pitch + 24.0)
    h = float(tmpl.get("h", 38.0)) + 20.0
    x0 = -(n - 1) * pitch / 2.0
    pts = [(label, model, QPointF(x0 + i * pitch, 0.0))
           for i, (label, model, pid) in enumerate(flat)]
    return w, h, pts


def _layout_multipage(flat):
    """multipage：自动布局但间距加大、整体拉开，方便点位多页拆分。"""
    left = flat[:(len(flat) + 1) // 2]
    right = flat[(len(flat) + 1) // 2:]
    spacing = 22.0
    rows = max(len(left), len(right))
    w = 180.0 if rows > 5 else 160.0
    h = max(80.0, rows * spacing + 40.0)
    pts = []
    for side, group in (("L", left), ("R", right)):
        n = len(group)
        for i, item in enumerate(group):
            y = (i - (n - 1) / 2.0) * spacing if n > 1 else 0.0
            x = -w / 2 if side == "L" else w / 2
            pts.append((item[0], item[1], QPointF(x, y)))
    ordered = []
    li = ri = 0
    left_n = len(left)
    for idx in range(len(flat)):
        if idx < left_n:
            ordered.append(pts[li])
            li += 1
        else:
            ordered.append(pts[left_n + ri])
            ri += 1
    return w, h, ordered


# 保留对 _auto_layout 旧名称的兼容（外部可能 import）
_auto_layout = _layout_simple


class DeviceItem(QGraphicsItem):
    """画布上的零部件实例：模块化符号 + 标题栏 + 引脚热点。

    part 为项目零部件（应用实例，名称由用户定义），device 为设备库关联件。
    """

    def __init__(self, part, device, element, scene_ref=None):
        super().__init__()
        self.part = part or {}
        self.device = device or {}
        self.element = element
        self.scene_ref = scene_ref
        self.part_id = self.part.get("id")          # 便于外部直接访问
        # 镜像状态：水平/垂直镜像只翻转符号本体与引脚位置，随页面保存
        self._mirror_x = bool(element.get("mirror_x"))
        self._mirror_y = bool(element.get("mirror_y"))
        self._press_pos = None       # 拖动起点（判断鼠标释放时是否真的移动过）
        # connector_id 非 None 表示该零部件只渲染某个插头的引脚（作为独立零部件模板）
        # 页面重载时 db 里真实 part 无 connector_id，需从持久化的 element 回退
        self._connector_id = self.part.get("connector_id") or self.element.get("connector_id")
        # 柜子本体单独放置其某个插头时，应按插头点位渲染，而不是画整个柜子图标
        self.is_cabinet = (self.part.get("kind") == "cabinet") and not self._connector_id
        self._connector_model = ""   # 插头型号，用于标题标记与 coil/contact 判定
        self._connector_model_wire = ""   # 线束端插头型号（占位符 {wire_plug}）
        self._connector_plug_no = ""      # 插头序号（占位符 {plug_no}）
        if self._connector_id:
            for c in self.device.get("connectors", []):
                if c.get("id") == self._connector_id:
                    self._connector_model = c.get("model") or ""
                    self._connector_model_wire = c.get("model_wire") or ""
                    self._connector_plug_no = c.get("plug_no") or ""
                    break
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        # 拖动残影修复：禁用缓存，且 boundingRect 覆盖全部绘制内容（含针脚号文字）
        self.setCacheMode(QGraphicsItem.CacheMode.NoCache)
        mount = i18n.tr(MOUNT_NAMES.get(self.mounting, ""))
        if self.is_cabinet:
            tip = i18n.trf("柜子：{name}\n可作为柜内/柜外元件被其他柜子引用",
                           name=self.display_name)
        else:
            tip = i18n.trf("{name}\n型号: {pn}\n{mount}", name=self.display_name,
                           pn=self.device.get('part_number', ''), mount=mount)
            if self.device.get("name") and self.device.get("name") != self.display_name:
                tip += i18n.trf("\n设备库: {name}", name=self.device.get('name'))
            if self._connector_model:
                tip += i18n.trf("\n仅渲染插头: {model}", model=self._connector_model)
        self.setToolTip(tip)
        self._variant = (None if self.is_cabinet else
                         resolve_variant(self.device.get("category", "other"),
                                         self.device.get("symbol_variant", "auto")))
        # 插头级变体：根据 connector model 名推断 coil/contact 专用渲染
        self._conn_variant = self._resolve_conn_variant()
        # connector-specific symbol：part 指定了 connector_id 且 connector 上挂载了专用 symbol → 优先使用
        self._connector_symbol = None
        if self._connector_id:
            scene_obj = self.scene_ref
            if scene_obj is not None and getattr(scene_obj, "db", None) is not None:
                try:
                    self._connector_symbol = scene_obj.db.get_connector_symbol(self._connector_id)
                except Exception:
                    self._connector_symbol = None
            if isinstance(self._connector_symbol, dict):
                # 插头专用符号：与设备级符号统一到“图元原点=虚线框中心”
                self._connector_symbol = normalize_symbol_origin(self._connector_symbol)
        self._custom_symbol = self._parse_custom_symbol()
        if self._connector_symbol and isinstance(self._connector_symbol, dict):
            # connector symbol 优先于 device 级 symbol
            self._custom_symbol = self._connector_symbol
        # 端子排模板：device.symbol.terminal_template（图形化只编辑一个模板端子，其余按模板复制）
        self._terminal_template = None
        _raw = self.device.get("symbol")
        if isinstance(_raw, str):
            try:
                _raw = json.loads(_raw)
            except Exception:
                _raw = None
        if isinstance(_raw, dict) and isinstance(_raw.get("terminal_template"), dict) \
                and isinstance(_raw["terminal_template"].get("shapes"), list):
            self._terminal_template = normalize_symbol_origin(_raw["terminal_template"])
        # 引脚模板（控制器/电控柜）：图形化只编辑一个基准点位，其余点位复用同一图形，
        # 引脚说明文字按各自序号适配
        self._pin_template = None
        self._pin_symbols_map = {}
        if isinstance(_raw, dict) and isinstance(_raw.get("pin_symbols"), dict):
            # 端子排：每个引脚一套独立图形（图形化编辑器逐个引脚编辑）
            self._pin_symbols_map = {
                k: normalize_symbol_origin(v) for k, v in _raw["pin_symbols"].items()
                if isinstance(v, dict)}
        _raw_pin_template = None
        if isinstance(_raw, dict) and isinstance(_raw.get("pin_template"), dict) \
                and isinstance(_raw["pin_template"].get("shapes"), list):
            _raw_pin_template = _raw["pin_template"]
            self._pin_template = normalize_symbol_origin(_raw_pin_template)
        # 单引脚实例的点位来源：
        #   端子排 → 每个引脚一套独立图形（pin_symbols[pin_id]）
        #   柜子/控制器 → 图形共用，点位/说明按插头区分（pin_template_plugs[conn_id]）
        # 没有上述数据时才回退到旧版“单点位独立图形”
        self._pin_symbol = None
        _subset = element.get("pins_shown")
        if isinstance(_subset, str):
            try:
                _subset = json.loads(_subset)
            except Exception:
                _subset = None
        _single_pid = (_subset[0] if isinstance(_subset, (list, tuple))
                       and len(_subset) == 1 else None)
        if _single_pid is not None and isinstance(_raw, dict):
            _pin_syms = _raw.get("pin_symbols")
            # 旧版端子排用 pin_symbols（每引脚一套图形）；新版统一存 pin_template。
            # 已有 pin_template 时以它为准，否则会把编辑器刚保存的说明文字覆盖回旧数据。
            _legacy_ok = (self.category == "controller") or self._pin_template is None
            if self.category in ("terminal", "controller") and _legacy_ok \
                    and isinstance(_pin_syms, dict):
                _ps = normalize_symbol_origin(
                    _pin_syms.get(str(_single_pid), _pin_syms.get(_single_pid)))
                if isinstance(_ps, dict) and isinstance(_ps.get("shapes"), list):
                    # 端子排/控制器：该引脚自己的图形即模板（点位、说明一并独立）
                    self._pin_template = _ps
                    self._pin_symbol = _ps
            if self._pin_template and self._connector_id is not None \
                    and not (self.category == "controller" and self._pin_symbol is not None):
                _plugs = _raw.get("pin_template_plugs")
                if isinstance(_plugs, dict):
                    # 端子排的端子序号是虚拟负 id（-(插头id*1000+序号)），
                    # 覆盖数据按库内插头 id 保存，这里还原成基础插头 id 再查
                    _plug_key = self._connector_id
                    if _plug_key < 0:
                        _plug_key = (-_plug_key) // 1000
                    _ov = _plugs.get(str(_plug_key), _plugs.get(_plug_key))
                    if isinstance(_ov, dict):
                        # 柜子/控制器：图形共用，只覆盖该插头的点位与说明。
                        # 覆盖数据存的是编辑器绝对坐标，需按模板原点平移后再合并。
                        _tox, _toy = symbol_origin(_raw_pin_template)
                        merged = dict(self._pin_template)
                        if isinstance(_ov.get("pins"), list) and _ov["pins"]:
                            merged["pins"] = [
                                dict(p, x=float(p.get("x", 0) or 0) - _tox,
                                     y=float(p.get("y", 0) or 0) - _toy)
                                if isinstance(p, dict) else p
                                for p in _ov["pins"]]
                        if "labels" in _ov:
                            merged["labels"] = [
                                dict(l, x=float(l.get("x", 0) or 0) - _tox,
                                     y=float(l.get("y", 0) or 0) - _toy)
                                if isinstance(l, dict) else l
                                for l in (_ov.get("labels") or [])]
                        self._pin_template = merged
        if not self._pin_template and _single_pid is not None \
                and self.category in PIN_LEVEL_CATEGORIES and isinstance(_raw, dict) \
                and isinstance(_raw.get("pin_symbols"), dict):
            _ps = self._pin_symbols_map.get(str(_single_pid),
                                             self._pin_symbols_map.get(_single_pid))
            if isinstance(_ps, dict) and isinstance(_ps.get("shapes"), list):
                self._pin_symbol = _ps
                self._custom_symbol = _ps
                if self.category != "terminal" and self._variant != "terminal":
                    # 同一插头整组共用一套图形与点位位置（与图形化编辑器同一规则），
                    # 这样图纸上放该插头的任意一个针脚，外形都与编辑器里完全一致
                    _ids = None
                    for c in self.device.get("connectors", []):
                        if _single_pid in {p.get("id") for p in c.get("pins", [])}:
                            _ids = [p.get("id") for p in c.get("pins", [])]
                            break
                    _cell = unified_pin_cell(self._pin_symbols_map,
                                             _ids or [_single_pid])
                    if _cell:
                        _cw, _ch, _cs, _cp = _cell
                        _sym = dict(self._custom_symbol)
                        _sym["w"], _sym["h"] = _cw, _ch
                        _sym["shapes"] = _cs
                        _pins = []
                        for _p in _sym.get("pins") or []:
                            if isinstance(_p, dict) and _p.get("pin_id") == _single_pid:
                                _p = dict(_p, x=float(_cp.get("x", _p.get("x", 0) or 0)),
                                          y=float(_cp.get("y", _p.get("y", 0) or 0)))
                            _pins.append(_p)
                        _sym["pins"] = _pins
                        self._pin_symbol = _sym
                        self._custom_symbol = _sym
        if _single_pid is not None and self._pin_template is not None \
                and self.category in PIN_LEVEL_CATEGORIES:
            # 单引脚实例：图纸必须与图形化编辑器里该引脚画布完全一致，
            # 因此以该引脚自己的图形为准，不再叠加设备级旧 symbol
            self._custom_symbol = None
        if self.is_cabinet:
            # 柜子：优先使用 part 里附带的 cabinet_symbol（来自 cabinets.symbol）；
            # 未单独定义时使用所调用柜体设备（设备库 → 柜子分类）的图形化符号，
            # 保证新建柜子在图纸上的图形与设备库/点位编辑器里的完全一致。
            cab_sym = part.get("cabinet_symbol") if part else None
            if not cab_sym and isinstance(_raw, dict) and isinstance(_raw.get("shapes"), list):
                cab_sym = _raw
            if cab_sym:
                self._custom_symbol = self._parse_custom_symbol_text(cab_sym)
                sym = self._custom_symbol or {}
                self._w = float(sym.get("w", 260))
                self._h = float(sym.get("h", 150))
                self._pins = self._custom_symbol_pins(self._custom_symbol) if self._custom_symbol else []
            else:
                self._w, self._h, self._pins = 260.0, 150.0, []
            self._pins_all = self._pins
            self._build_pin_colors()
            self._apply_pin_subset(element.get("pins_shown"))
            self._apply_live_pin_labels()
            self.setRotation(float(element.get("rotation", 0) or 0))   # 恢复已保存的旋转
            self.setPos(element.get("x", 0), element.get("y", 0))
            self._apply_mirror_transform()
            return
        elif self._custom_symbol:
            self._w = float(self._custom_symbol.get("w", 140))
            self._h = float(self._custom_symbol.get("h", 90))
            self._pins = self._custom_symbol_pins(self._custom_symbol)
            if self._connector_id is not None:
                # 插头级放置：自定义符号也必须只保留该插头的引脚，
                # 否则拖入插头时会把整个设备的引脚都画出来（点位布局失效的表现之一）
                allowed = set()
                for c in self.device.get("connectors", []):
                    if c.get("id") == self._connector_id:
                        allowed = {p.get("id") for p in c.get("pins", [])}
                        break
                if allowed:
                    self._pins = [t for t in self._pins if t[3] in allowed]
        else:
            self._w, self._h, self._pins = compute_pin_layout(
                self.device, connector_id=self._connector_id)
        self._pins_all = self._pins          # 全部引脚（不随页面过滤）
        self._apply_pin_subset(element.get("pins_shown"))
        # 设备库“插头与引脚”里改过引脚序号后，符号快照里的旧标签不能再用：
        # 说明文字必须实时跟随库内当前序号（端子排随后再叠加端子序号前缀）
        self._apply_live_pin_labels()
        # 端子排：引脚序号 = 自动生成的端子序号 + 引脚名（与元件列表 1A/1B 一致），
        # 图纸与图形化编辑器显示同一串标号
        if self.category == "terminal" and self._connector_id is not None:
            seq = self._terminal_seq()
            if seq:
                self._pins_all = [(f"{seq}{lb}", md, pt, pid)
                                  for lb, md, pt, pid in self._pins_all]
                self._pins = [(f"{seq}{lb}", md, pt, pid)
                              for lb, md, pt, pid in self._pins]
        # 电控柜插头布置与端子排类似；控制器/电控柜单点位实例输出端子格图形；
        # 配置了引脚模板时（控制器/电控柜）所有点位按模板一字排开独立渲染
        self._force_terminal_style = False
        if (not self._custom_symbol and self._connector_id is not None
                and self.category in ("cabinet", "controller", "terminal")):
            # 柜子/端子排整插头：点位独立一字排开；配置了引脚模板时按模板渲染
            if (self._pin_template or self.category in ("cabinet", "terminal")
                    or len(self._pins) == 1):
                self._force_terminal_style = True
                if len(self._pins) > 1:
                    flat = [(lb, md, pid) for lb, md, _pt, pid in self._pins]
                    if self._pin_template:
                        # 引脚模板：按模板宽度作列距一字排开，避免相邻模板图形重叠
                        pitch = max(18.0, float(self._pin_template.get("w", 44)) + 4.0)
                        n = len(flat)
                        x0 = -(n - 1) * pitch / 2.0
                        auto = [QPointF(x0 + i * pitch, 0.0) for i in range(n)]
                        self._w = max(60.0, n * pitch + 24.0)
                        self._h = float(self._pin_template.get("h", 36)) + 20.0
                    elif self._pin_symbols_map:
                        # 端子排逐引脚图形：按各自图形宽度排布，避免相邻图形重叠
                        syms = [self._pin_symbol_for(pid) for _lb, _md, pid in flat]
                        widths = [max(18.0, float((s or {}).get("w", 44) or 44) + 4.0)
                                  for s in syms]
                        total_w = sum(widths)
                        heights = [float((s or {}).get("h", 36) or 36) for s in syms]
                        x = -total_w / 2.0
                        auto = []
                        for wd in widths:
                            auto.append(QPointF(x + wd / 2.0, 0.0))
                            x += wd
                        self._w = max(60.0, total_w + 24.0)
                        self._h = max(heights, default=36.0) + 20.0
                    else:
                        tw, th, auto = _layout_terminal(flat)
                        self._w, self._h = tw, th
                    if self._pin_template or self._pin_symbols_map:
                        self._pins = [(lb, md, pt, pid)
                                      for (lb, md, pid), pt in zip(flat, auto)]
                    else:
                        self._pins = [(lb, md, pt, pid)
                                      for (lb, md, pid), (_l, _m, pt) in zip(flat, auto)]
                elif len(self._pins) == 1:
                    # 单引脚实例：尺寸与点位直接取模板（图形化编辑器里的虚线框），
                    # 避免图上被强制成 40×30、与编辑器尺寸不一致
                    label, model, pt, pid = self._pins[0]
                    tmpl = self._pin_template or self._terminal_template \
                        or self._pin_symbol_for(pid)
                    if isinstance(tmpl, dict):
                        _bp = (tmpl.get("pins") or [{}])[0]
                        self._pins = [(label, model,
                                       QPointF(float(_bp.get("x", 0) or 0),
                                               float(_bp.get("y", 0) or 0)), pid)]
                        self._w = float(tmpl.get("w", 40) or 40)
                        self._h = float(tmpl.get("h", 30) or 30)
                    else:
                        self._pins = [(label, model, QPointF(0, -9), pid)]
                        self._w, self._h = 40.0, 30.0
        # 出线方向：端子排/端子格样式上下出线，其余左右出线
        self._vertical_pins = (self._variant == "terminal") or self._force_terminal_style
        self._build_pin_colors()
        self.setRotation(float(element.get("rotation", 0) or 0))   # 恢复已保存的旋转
        self.setPos(element.get("x", 0), element.get("y", 0))
        self._apply_mirror_transform()

    def _apply_mirror_transform(self):
        """按 mirror_x / mirror_y 应用翻转（绕图元原点，即符号中心）。"""
        sx = -1.0 if self._mirror_x else 1.0
        sy = -1.0 if self._mirror_y else 1.0
        self.setTransform(QTransform().scale(sx, sy))

    def apply_mirror(self, horizontal):
        """切换水平/垂直镜像并写回 element；水平镜像左右翻转，垂直镜像上下翻转。"""
        if horizontal:
            self._mirror_x = not self._mirror_x
            self.element["mirror_x"] = bool(self._mirror_x)
        else:
            self._mirror_y = not self._mirror_y
            self.element["mirror_y"] = bool(self._mirror_y)
        self._apply_mirror_transform()
        self.update()

    def _build_pin_colors(self):
        """点位颜色表 {pin_id: color}：来自设备符号 / 插头级符号 JSON 的 pins[].color，
        与图形化编辑器中的点位颜色一致；后解析的符号优先。

        柜子/端子排/控制器等模板点位：图形化编辑器只编辑一个基准点位（pin_id=BASE），
        该颜色对所有复用模板的点位统一生效，因此单独记到 _template_pin_color。
        """
        self._pin_colors = {}
        self._template_pin_color = ""
        # 序号偏移 {pin_id: (lr_x, lr_y)}：图形化编辑器里拖动序号文字保存的位置，
        # lr_x=文字中心相对点位横向偏移，lr_y=文字底边相对点位纵向偏移
        self._pin_label_offsets = {}
        # 引脚序号显隐 {pin_id: bool}：图形化编辑器里删除序号即隐藏（不是删掉引脚）
        self._pin_show_labels = {}
        self._template_show_label = True
        sources = [self.device.get("symbol"), self._custom_symbol,
                   self._pin_symbol, self._pin_template, self._terminal_template]
        sources.extend(self._pin_symbols_map.values())
        for src in sources:
            obj = src
            if isinstance(obj, str):
                try:
                    obj = json.loads(obj)
                except Exception:
                    obj = None
            if isinstance(obj, dict):
                for p in obj.get("pins", []):
                    pid = p.get("pin_id")
                    color = p.get("color")
                    if pid is not None and color:
                        self._pin_colors[pid] = str(color)
                    if pid is not None and ("lr_x" in p or "lr_y" in p):
                        self._pin_label_offsets[pid] = (
                            float(p.get("lr_x") or 0),
                            float(p.get("lr_y") if p.get("lr_y") is not None else -4))
                    if pid is not None and "show_label" in p:
                        self._pin_show_labels[pid] = bool(p.get("show_label"))
        # 引脚模板 / 端子模板的基准点位颜色与序号显隐：统一应用到所有模板渲染的点位
        for tmpl in (self._pin_template, self._terminal_template):
            if not isinstance(tmpl, dict):
                continue
            for p in tmpl.get("pins", []):
                color = p.get("color")
                if color:
                    self._template_pin_color = str(color)
                if "show_label" in p:
                    self._template_show_label = bool(p.get("show_label"))

    def _show_label(self, pid):
        """该引脚是否绘制序号：单引脚配置优先，模板基准点位配置兜底。"""
        if pid in self._pin_show_labels:
            return self._pin_show_labels[pid]
        return self._template_show_label

    def _live_pin_labels(self):
        """设备库当前引脚序号 {pin_id: 序号原文}。

        插头与引脚里修改引脚序号后，符号快照（symbol.pins[].label）仍是旧值，
        图纸说明必须实时跟随库内数据，因此统一用库内序号覆盖快照标签。
        """
        out = {}
        for c in self.device.get("connectors", []):
            for p in c.get("pins", []):
                pid = p.get("id")
                if pid is None:
                    continue
                num = p.get("number")
                if num is None or str(num) == "":
                    num = p.get("name") or ""
                if str(num) != "":
                    out[pid] = str(num)
        return out

    def _apply_live_pin_labels(self):
        """把 _pins/_pins_all 的标签替换为设备库当前引脚序号（保留原空格，不改顺序）。"""
        live = self._live_pin_labels()
        if not live:
            return
        def _relabel(seq):
            return [(live.get(pid, lb), md, pt, pid) for lb, md, pt, pid in seq]
        self._pins_all = _relabel(self._pins_all)
        self._pins = _relabel(self._pins)

    def _terminal_seq(self):
        """端子排自动生成的端子序号（如 3、3-2）；非端子或非数字序号返回空串。

        序号允许包含空格（用户可能写成 "3 - 2"），原样返回、不做任何重排/去空格。
        """
        if self.category != "terminal":
            return ""
        model = str(self._connector_model or "")
        if re.fullmatch(r"\s*\d+(?:\s*-\s*\d+)?\s*", model):
            return model
        # 单片端子的库内型号可能是“端子”等文字：此时用 plug_no 兜底
        pn = str(self._connector_plug_no or "")
        return pn if re.fullmatch(r"\s*\d+(?:\s*-\s*\d+)?\s*", pn) else ""

    def _pin_symbol_for(self, pid):
        """端子排：取该引脚自己的图形（pin_symbols[pin_id]）；没有则返回 None。"""
        if not self._pin_symbols_map:
            return None
        sym = self._pin_symbols_map.get(str(pid), self._pin_symbols_map.get(pid))
        if isinstance(sym, dict) and isinstance(sym.get("shapes"), list):
            return sym
        return None

    def _resolve_conn_variant(self):
        """插头级变体：根据 connector model 名推断 coil / contact / None。"""
        if not self._connector_model:
            return None
        name = self._connector_model
        # 含"线圈" / 含 "A1/A2" 类 → coil
        if ("线圈" in name) or ("A1" in name and "A2" in name) \
                or name.lower().startswith("coil"):
            return "coil"
        # 含 "触点" / "辅助" / "主回路" / "触点" → contact
        if ("触点" in name) or ("辅助" in name) or ("主回路" in name) \
                or "contact" in name.lower():
            return "contact"
        return None

    def _apply_pin_subset(self, pin_ids):
        """过滤本实例只保留部分引脚。pin_ids: JSON list of pin_id (int/str) 或 None。"""
        import json as _json
        if pin_ids is None or pin_ids == []:
            self._pins = list(self._pins_all)
            return
        try:
            wanted = set(int(p) if str(p).isdigit() else str(p)
                         for p in (pin_ids if isinstance(pin_ids, list) else _json.loads(pin_ids)))
        except (TypeError, ValueError, _json.JSONDecodeError):
            self._pins = list(self._pins_all)
            return
        filtered = []
        for label, model, pt, pid in self._pins_all:
            if pid is None or pid in wanted:
                filtered.append((label, model, pt, pid))
        self._pins = filtered

    def pin_subset_options(self):
        """返回全部引脚的 [(pin_id, label), ...] 列表，供主窗口弹对话框勾选。"""
        return [(pid, label) for label, _, _, pid in self._pins_all if pid is not None]

    def _parse_custom_symbol(self):
        """尝试把 device.symbol 解析成新格式 {shapes, pins, w, h}；旧格式只含 pins 则仍走自动布局。"""
        sym = self.device.get("symbol")
        return self._parse_custom_symbol_text(sym)

    def _parse_custom_symbol_text(self, sym):
        if not sym:
            return None
        try:
            obj = json.loads(sym) if isinstance(sym, str) else sym
        except Exception:
            return None
        if isinstance(obj, dict) and "shapes" in obj and isinstance(obj["shapes"], list):
            return normalize_symbol_origin(obj)
        return None

    def _custom_symbol_pins(self, sym):
        """把 symbol.pins 转成 [(label, "", local_pt, pin_id), ...]"""
        import json as _json
        out = []
        for p in sym.get("pins", []):
            pid = p.get("pin_id")
            if pid is None:
                continue
            out.append((p.get("label") or str(pid), "",
                        QPointF(float(p.get("x", 0)), float(p.get("y", 0))), pid))
        return out

    @property
    def base_name(self):
        """零部件名（不含插头名）：插头名由 {plug} 占位符单独提供。"""
        return self.part.get("name") or self.device.get("name") or i18n.tr("未命名")

    def _device_name(self):
        """设备库里的零部件名称（{name} 占位符）。"""
        return self.device.get("name") or self.base_name

    def _part_name(self):
        """柜内起的零部件名称（{part} 占位符；未命名时为空）。"""
        return self.part.get("name") or ""

    @property
    def display_name(self):
        # 图纸上的名称与图形化点位编辑器保持一致：只显示零部件名，不追加插头信息
        return self.base_name

    @property
    def mounting(self):
        return self.part.get("mounting") or "cabinet"

    @property
    def category(self):
        if self.is_cabinet:
            return "cabinet"
        return self.device.get("category", "other")

    @property
    def is_point(self):
        """是否单引脚“点位”：pins_shown 解析后恰有 1 个引脚（解析失败按非点位处理）。"""
        shown = (self.element or {}).get("pins_shown")
        if isinstance(shown, str):
            try:
                shown = json.loads(shown)
            except (ValueError, TypeError):
                return False
        return isinstance(shown, (list, tuple)) and len(shown) == 1


    def boundingRect(self):
        # 外扩覆盖全部绘制内容：左右针脚号文字 ±60，上方说明文字/标题（最低到 -42），
        # 下方引脚说明文字；不足会导致拖动/滚动时局部不重绘（残影）或文字被裁
        return QRectF(-self._w / 2 - 60, -self._h / 2 - 42,
                      self._w + 120, self._h + 84)

    def shape(self):
        # 命中/选择范围以符号占位框（虚线框）内部为准，而不是外扩的 boundingRect
        path = QPainterPath()
        path.addRect(QRectF(-self._w / 2, -self._h / 2, self._w, self._h))
        return path

    # ---------- 引脚定位（连线用） ----------
    def _pin_dir(self, pt):
        """出线方向 (dx, dy)：端子排/端子格样式上下出线，其余左右出线。"""
        if getattr(self, "_vertical_pins", False):
            return (0.0, -1.0) if pt.y() <= 0 else (0.0, 1.0)
        return (-1.0, 0.0) if pt.x() < 0 else (1.0, 0.0)

    def pin_points(self):
        """返回 [(key, 场景坐标, 出线方向(dx,dy))]；key 为 pin_id，无 id 时用 idx 序号。"""
        out = []
        for i, (_, _, pt, pid) in enumerate(self._pins):
            key = pid if pid is not None else f"idx:{i}"
            dx, dy = self._pin_dir(pt)
            if self._mirror_x:
                dx = -dx
            if self._mirror_y:
                dy = -dy
            out.append((key, self.mapToScene(pt), (dx, dy)))
        return out

    def _default_pin_color(self):
        scene = self.scene_ref
        return getattr(scene, "pin_color_default", "#d32f2f") or "#d32f2f"

    def _pin_radius(self):
        """端子点半径：取符号 JSON 里的 pin_radius（图形化编辑器可调），默认 7。"""
        for src in (self._custom_symbol, self._pin_template,
                    getattr(self, "_terminal_template", None), self._pin_symbol):
            if isinstance(src, dict) and src.get("pin_radius"):
                try:
                    return max(2.0, min(20.0, float(src.get("pin_radius"))))
                except (TypeError, ValueError):
                    continue
        return 7.0

    def _pin_is_connected(self, pid):
        """该引脚是否已接入导线（含直连与辅助接线）。"""
        scene = self.scene_ref
        if scene is None or not hasattr(scene, "connected_pin_refs"):
            return False
        uid = (self.element or {}).get("uid")
        try:
            return (uid, pid) in scene.connected_pin_refs()
        except Exception:                  # noqa: BLE001
            return False

    def _pin_color_for(self, pid, base):
        """点位显示色：已连接用“已连接色”，未连接用“默认色”（符号里单独指定的颜色优先）。"""
        scene = self.scene_ref
        if scene is not None and hasattr(scene, "connected_pin_refs"):
            uid = (self.element or {}).get("uid")
            if (uid, pid) in scene.connected_pin_refs():
                return INK(getattr(scene, "pin_color_connected", "#2e7d32") or "#2e7d32")
        return INK(base or self._default_pin_color())

    def _paint_pin_markers(self, painter, rect, show_labels=True, radius=3.0,
                           outline=False):
        """画引脚热点圆点 + 针脚号文字（端子排样式由格子内显序号，不需文字标签）。

        点位颜色取自符号 JSON 中每个引脚的 color（图形化编辑器里可改），
        与编辑器显示保持一致；未设置时用默认红色。
        radius / outline 用于自定义符号：与图形化编辑器点位样式完全一致。
        """
        f3 = QFont()
        f3.setPointSizeF(7.5)
        painter.setFont(f3)
        painter.setPen(QPen(INK("#212121") if outline else INK("#b71c1c"),
                            1.2 if outline else 1))
        # 未单独指定颜色的点位：模板基准点位颜色（图形化编辑器里改的颜色）优先于设置里的默认色
        fallback = getattr(self, "_template_pin_color", "") or self._default_pin_color()
        for i, (_, _, pt, pid) in enumerate(self._pins):
            key = pid if pid is not None else f"idx:{i}"
            painter.setBrush(QBrush(self._pin_color_for(key, fallback)))
            painter.drawEllipse(pt, radius, radius)
            if self.is_point and self._pin_is_connected(key):
                # 单点位直连导线（例如导入的点位）没有辅助短线，接入处不会由导线画点，
                # 这里在点位圆心补一个连接点，保证与手动放到线上的点位外观一致。
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(INK("#212121")))
                painter.drawEllipse(pt, 3.0, 3.0)
        if not show_labels:
            return
        for label, _, pt, pid in self._pins:
            if not self._show_label(pid):
                continue   # 序号在图形化编辑器里被删除（隐藏），图纸同步不显示
            text = str(label or pid or "")
            if not text:
                continue   # 标签为空时用引脚号兜底，避免序号空白
            painter.setPen(QPen(INK("#37474f")))
            off = self._pin_label_offsets.get(pid)
            if off is None and outline:
                # 与图形化编辑器默认一致：序号在圆点正上方（底边距圆心 9px）
                off = (0.0, -9.0)
            if off is not None:
                # 序号位置可在图形化编辑器中拖动调整：按保存的中心/底边偏移绘制
                lx, ly = off
                painter.drawText(QRectF(pt.x() + lx - 40, pt.y() + ly - 18, 80, 18),
                                 Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                                 text)
            elif pt.x() < 0:
                painter.drawText(QRectF(pt.x() - 48, pt.y() - 9, 42, 18),
                                 Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
            else:
                painter.drawText(QRectF(pt.x() + 6, pt.y() - 9, 42, 18),
                                 Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    def pin_scene_pos(self, key):
        for k, sp, d in self.pin_points():
            if k == key:
                return sp, d
        return None

    def pin_at(self, scene_pos, tol=12.0):
        """命中测试：返回 {'item','key','pos','dir'} 或 None。"""
        best = None
        for key, sp, d in self.pin_points():
            dist = math.hypot(sp.x() - scene_pos.x(), sp.y() - scene_pos.y())
            if dist <= tol and (best is None or dist < best[0]):
                best = (dist, key, sp, d)
        if best:
            return {"item": self, "key": best[1], "pos": best[2], "dir": best[3]}
        return None

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = self._clamp_to_frame(value)
            value = self._snap_to_wire(value)
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.element["x"] = self.pos().x()
            self.element["y"] = self.pos().y()
            if self.scene_ref is not None:
                self.scene_ref.mark_dirty()
                self.scene_ref._device_moved(self.element.get("uid"))
        return super().itemChange(change, value)

    def mousePressEvent(self, event):
        self._press_pos = QPointF(self.pos())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.scene_ref is not None:
            # 只有真正拖动过的元件才在落点处自动接入导线，
            # 避免单击选中元件时误把附近导线连上
            moved = (self._press_pos is not None
                     and (self.pos() - self._press_pos).manhattanLength() > 0.5)
            self._press_pos = None
            self.scene_ref.finalize_device_move(connect_new=moved, device=self)

    def _snap_to_wire(self, value):
        """手动拖动元件时：某个引脚靠近导线 → 精确吸附到导线上并画方框定位。

        只在本元件自身被鼠标拖动时生效；已经连在本元件引脚上的导线不参与吸附，
        避免“吸附到自己身上”导致元件拖不动。
        """
        scene = self.scene_ref
        if scene is None or getattr(scene, "mode", "") != "select":
            return value
        if scene.mouseGrabberItem() is not self:
            return value
        uid = (self.element or {}).get("uid")
        delta = QPointF(value.x() - self.pos().x(), value.y() - self.pos().y())
        wire_best = None     # (距离, 候选引脚点, 导线上的点)
        align_best = None    # (高度差, 候选引脚点, 对齐目标引脚点)
        align_best_x = None  # (水平差, 候选引脚点, 对齐目标引脚点)
        for _key, sp, _dir in self.pin_points():
            cand = QPointF(sp.x() + delta.x(), sp.y() + delta.y())
            found = scene._nearest_wire_point(cand, 12.0, exclude_el=uid)
            if found is not None:
                wp = found[0]
                d = math.hypot(wp.x() - cand.x(), wp.y() - cand.y())
                if wire_best is None or d < wire_best[0]:
                    wire_best = (d, cand, wp)
            other = scene._nearest_pin_of_other(cand, ALIGN_TOL, exclude=self)
            if other is not None:
                op = other[0]
                dy = abs(cand.y() - op.y())
                if align_best is None or dy < align_best[0]:
                    align_best = (dy, cand, op)
            other_x = scene._nearest_pin_of_other_x(cand, ALIGN_TOL, exclude=self)
            if other_x is not None:
                opx = other_x[0]
                dx = abs(cand.x() - opx.x())
                if align_best_x is None or dx < align_best_x[0]:
                    align_best_x = (dx, cand, opx)
        # 导线吸附优先：靠近导线时精确贴线
        if wire_best is not None:
            scene._drag_snap = QPointF(wire_best[2])
            scene._align_guide = None
            scene._align_guide_v = None
            scene.update()
            return QPointF(value.x() + wire_best[2].x() - wire_best[1].x(),
                           value.y() + wire_best[2].y() - wire_best[1].y())
        # 否则尝试同高 / 同列对齐：同时命中时 y 与 x 都对齐
        if align_best is not None or align_best_x is not None:
            scene._drag_snap = None
            dy = dx = 0.0
            if align_best is not None:
                cand, op = align_best[1], align_best[2]
                dy = op.y() - cand.y()
                scene._align_guide = (op.y(), min(cand.x(), op.x()), max(cand.x(), op.x()))
            else:
                scene._align_guide = None
            if align_best_x is not None:
                cand_x, op_x = align_best_x[1], align_best_x[2]
                dx = op_x.x() - cand_x.x()
                scene._align_guide_v = (op_x.x(), min(cand_x.y(), op_x.y()),
                                        max(cand_x.y(), op_x.y()))
            else:
                scene._align_guide_v = None
            scene.update()
            return QPointF(value.x() + dx, value.y() + dy)
        if (scene._drag_snap is not None or scene._align_guide is not None
                or scene._align_guide_v is not None):
            scene._drag_snap = None
            scene._align_guide = None
            scene._align_guide_v = None
            scene.update()
        return value

    def _clamp_to_frame(self, value):
        """网格捕捉 + 限制在图框内。柜内/柜外不做硬约束，允许跨区拖动。"""
        p = value
        if getattr(self, "_no_grid", False):
            x, y = p.x(), p.y()
        else:
            x = round(p.x() / GRID) * GRID
            y = round(p.y() / GRID) * GRID
        half_w, half_h = self._w / 2, self._h / 2
        scene = self.scene_ref
        inner = scene.frame_inner if scene else None
        if inner is not None:
            x = max(inner.left() + half_w + 4, min(x, inner.right() - half_w - 4))
            y = max(inner.top() + half_h + 4, min(y, inner.bottom() - half_h - 4))
        return QPointF(x, y)

    def paint(self, painter, option, widget=None):
        if self._mirror_x or self._mirror_y:
            # 镜像只翻图形与文字位置：文字用代理画笔反向抵消，字形保持正常
            painter = _UprightTextPainter(painter,
                                          -1.0 if self._mirror_x else 1.0,
                                          -1.0 if self._mirror_y else 1.0)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self._w, self._h
        rect = QRectF(-w / 2, -h / 2, w, h)
        cat = self.category

        if self.is_cabinet:
            if self._custom_symbol:
                # 柜子与设备库/点位编辑器同一套图形化符号：形状、说明、点位完全一致
                painter.save()
                self._paint_symbol_shapes(painter, self._custom_symbol)
                painter.restore()
                self._paint_part_labels(painter, self._custom_symbol)
                self._paint_template_pin_labels(painter, self._custom_symbol)
                self._paint_pin_markers(painter, rect, radius=self._pin_radius(), outline=True)
            else:
                self._paint_cabinet(painter, rect)
            if self.isSelected():
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(INK("#1565c0"), 1.8, Qt.PenStyle.DashLine))
                painter.drawRect(rect.adjusted(-5, -5, 5, 5))
            return

        # ---------- 自定义图形化符号（插头级/设备级优先于 coil/contact 自动渲染） ----------
        if self._custom_symbol:
            painter.save()
            # 画自定义 shapes（含图片等全部图形类型）
            self._paint_symbol_shapes(painter, self._custom_symbol)
            painter.restore()
            # 与图形化点位编辑器一致：说明文字（引用了 {pin} 的按引脚逐个显示）
            self._paint_part_labels(painter, self._custom_symbol)
            self._paint_template_pin_labels(painter, self._custom_symbol)
            # 点位圆点与编辑器一致（半径、描边、序号位置）
            self._paint_pin_markers(painter, rect, radius=self._pin_radius(), outline=True)
            if self.isSelected():
                painter.setPen(QPen(INK("#1565c0"), 1.6, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(rect.adjusted(-3, -3, 3, 3))
            return

        # ---------- connector 级 coil / contact 专用渲染 ----------
        if self._connector_id and self._conn_variant:
            if self._conn_variant == "coil":
                self._paint_conn_coil(painter, rect)
            elif self._conn_variant == "contact":
                self._paint_conn_contact(painter, rect)
            else:
                # 其他 connector 级：走默认但加插头标记
                self._paint_default_with_tag(painter, rect)
            if self.isSelected():
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(INK("#1565c0"), 1.8, Qt.PenStyle.DashLine))
                painter.drawRect(rect.adjusted(-5, -5, 5, 5))
            return

        # ---------- split variant：两个独立子方块（按连接器分组） ----------
        if self._variant == "split":
            self._paint_split(painter, rect)
            self._paint_pin_markers(painter, rect)
            if self.isSelected():
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(INK("#1565c0"), 1.8, Qt.PenStyle.DashLine))
                painter.drawRect(rect.adjusted(-5, -5, 5, 5))
            return

        # ---------- terminal variant / 端子格样式（端子排、电控柜插头、单点位） ----------
        if self._variant == "terminal" or getattr(self, "_force_terminal_style", False):
            if self._pin_template:
                # 控制器/电控柜引脚模板：每个点位按模板图形渲染（无多余外框）
                self._paint_pin_template(painter)
            else:
                self._paint_terminal(painter, rect)
            self._paint_pin_markers(painter, rect, show_labels=False,
                                    radius=self._pin_radius(), outline=True)
            if self.isSelected():
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(INK("#1565c0"), 1.8, Qt.PenStyle.DashLine))
                painter.drawRect(rect.adjusted(-5, -5, 5, 5))
            return

        # ---------- 默认矩形符号 + 标题栏 ----------
        self._paint_default(painter, rect)

    def _paint_default(self, painter, rect):
        """默认矩形符号：白色底 + 顶部彩色标题栏 + 名称/型号 + 引脚。"""
        w = rect.width()
        h = rect.height()
        cat = self.category
        head_h = 18.0
        # 主体外框
        painter.setPen(QPen(INK("#212121"), 1.4))
        painter.setBrush(QBrush(INK("#ffffff")))
        painter.drawRect(rect)

        # 标题栏：位号 + 类别
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(CAT_COLORS.get(cat, "#37474f"))))
        painter.drawRect(QRectF(-w / 2, -h / 2, w, head_h))
        painter.setPen(QPen(QColor("#ffffff")))
        f = QFont()
        f.setPointSizeF(8.5)
        f.setBold(True)
        painter.setFont(f)
        painter.drawText(QRectF(-w / 2, -h / 2, w, head_h), Qt.AlignmentFlag.AlignCenter,
                         self.display_name)

        # 名称（项目零部件名称）/ 物料型号
        body = QRectF(-w / 2, -h / 2 + head_h, w, h - head_h)
        f2 = QFont()
        f2.setPointSizeF(8.5)
        painter.setFont(f2)
        painter.setPen(QPen(INK("#212121")))
        painter.drawText(QRectF(body.left() + 4, body.top(), body.width() - 8, body.height() * 0.48),
                         Qt.AlignmentFlag.AlignCenter, self.display_name)
        f3 = QFont()
        f3.setPointSizeF(7.5)
        painter.setFont(f3)
        painter.setPen(QPen(INK("#757575")))
        painter.drawText(QRectF(body.left() + 4, body.top() + body.height() * 0.48,
                                body.width() - 8, body.height() * 0.52),
                         Qt.AlignmentFlag.AlignCenter, self.device.get("part_number", ""))

        # 引脚热点与针脚号
        self._paint_pin_markers(painter, rect)

        # 选中框
        if self.isSelected():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(INK("#1565c0"), 1.8, Qt.PenStyle.DashLine))
            painter.drawRect(rect.adjusted(-5, -5, 5, 5))

    def _paint_default_with_tag(self, painter, rect):
        """connector 级但未识别到 coil/contact → 复用默认矩形，外加插头标记。"""
        self._paint_default(painter, rect)

    def _paint_cabinet(self, painter, rect):
        """柜子零部件：双线框 + 柜名，表示一个可被引用的柜体。"""
        painter.setPen(QPen(INK("#37474f"), 1.8))
        painter.setBrush(QBrush(INK("#fafafa")))
        painter.drawRect(rect)
        painter.setPen(QPen(INK("#37474f"), 0.9, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect.adjusted(7, 7, -7, -7))
        painter.setPen(QPen(INK("#37474f")))
        f = QFont()
        f.setPointSizeF(11)
        f.setBold(True)
        painter.setFont(f)
        painter.drawText(rect.adjusted(14, 10, -14, -30), Qt.AlignmentFlag.AlignCenter,
                         self.display_name)
        f2 = QFont()
        f2.setPointSizeF(8)
        painter.setFont(f2)
        painter.setPen(QPen(QColor("#78909c")))
        painter.drawText(rect.adjusted(14, 0, -14, -10), Qt.AlignmentFlag.AlignCenter,
                         self.display_name)

    def _paint_split(self, painter, rect):
        """split variant：两个独立子方块（线圈组 + 触点组），中间留空。"""
        cat = self.category
        painter.setPen(QPen(INK("#212121"), 1.4))
        painter.setBrush(QBrush(INK("#ffffff")))
        # 整体外框虚线
        painter.setPen(QPen(QColor("#9e9e9e"), 1.0, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        painter.setBrush(QBrush(INK("#ffffff")))
        # 画两个子方块：中心左右各一个，按 pin 的 x 坐标归类
        left_box = []
        right_box = []
        for _, _, pt, _ in self._pins:
            if pt.x() < 0:
                left_box.append(pt.y())
            else:
                right_box.append(pt.y())
        # 计算 box 高度
        box_margin = 14.0
        def _group_rect(x_center, ys):
            if not ys:
                return None
            h = max(40.0, max(ys) - min(ys) + box_margin * 2)
            y_center = (max(ys) + min(ys)) / 2 if len(ys) > 1 else 0
            # x 方向：子方块中心在 pin 的 x 方向内侧一点
            box_w = 60.0
            box_x = x_center - box_w / 2
            box_y = y_center - h / 2
            return QRectF(box_x, box_y, box_w, h)

        painter.setPen(QPen(INK("#212121"), 1.4))
        left_r = _group_rect(min((pt.x() for _, _, pt, _ in self._pins), default=-40),
                             left_box)
        right_r = _group_rect(max((pt.x() for _, _, pt, _ in self._pins), default=40),
                              right_box)
        group_colors = [QColor(CAT_COLORS.get(cat, "#37474f")),
                        QColor("#00695c")]
        for i, r in enumerate((left_r, right_r)):
            if r is None:
                continue
            painter.setPen(QPen(INK("#212121"), 1.4))
            painter.setBrush(QBrush(INK("#ffffff")))
            painter.drawRect(r)
            # 小标题（组标签）
            head_h = 14.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(group_colors[i % len(group_colors)]))
            painter.drawRect(QRectF(r.left(), r.top(), r.width(), head_h))
            painter.setPen(QPen(QColor("#ffffff")))
            f = QFont()
            f.setPointSizeF(7)
            painter.setFont(f)
            painter.drawText(r.adjusted(2, 1, -2, -r.height() + head_h + 1),
                             Qt.AlignmentFlag.AlignCenter,
                             i18n.tr("线圈") if i == 0 else i18n.tr("触点"))
        # 总标题（元件位号 + 名称）画在最上方
        painter.setPen(QPen(INK("#37474f")))
        f = QFont()
        f.setPointSizeF(7.5)
        f.setBold(True)
        painter.setFont(f)
        painter.drawText(QRectF(rect.left(), rect.top() - 14, rect.width(), 14),
                         Qt.AlignmentFlag.AlignCenter,
                         self.display_name)

    def _paint_terminal(self, painter, rect):
        """terminal/端子格样式：每个点位独立一个端子格一字排开（格内显示引脚序号），
        线束向上出线；配置了端子/引脚图形时按各自模板逐位复制。"""
        if not self._pins:
            return
        has_part_labels = False
        if self._terminal_template:
            # 模板端子：只画一个模板的样子，其余端子位按列距复制
            pitch = max(8.0, float(self._terminal_template.get("w", 16.0)) + 4.0)
            n_cols = len({round(pt.x(), 2) for _, _, pt, _ in self._pins})
            for i in range(n_cols):
                painter.save()
                painter.translate((i - (n_cols - 1) / 2.0) * pitch, 0)
                self._paint_symbol_shapes(painter, self._terminal_template)
                painter.restore()
            # 引脚说明（模板中可编辑位置/字号/旋转/内容）：按各自引脚适配所有端子位
            self._paint_part_labels(painter, self._terminal_template)
            covered = self._paint_template_pin_labels(painter, self._terminal_template)
            self._paint_default_pin_numbers(painter, self._terminal_template, covered)
            has_part_labels = any(
                isinstance(l, dict) and l.get("scope") == "part"
                for l in (self._terminal_template.get("labels") or []))
        elif self._pin_symbols_map:
            # 端子排：每个引脚按自己的图形绘制（图形化编辑器逐引脚编辑）
            first_sym = None
            for i, (label, _m, pt, pid) in enumerate(self._pins):
                key = pid if pid is not None else f"idx:{i}"
                sym = self._pin_symbol_for(pid)
                if not isinstance(sym, dict):
                    # 该引脚还没有图形：退回默认端子格
                    f_cell = QFont()
                    f_cell.setPointSizeF(7.0)
                    painter.setFont(f_cell)
                    painter.setPen(QPen(INK("#212121"), 1.2))
                    painter.setBrush(QBrush(INK("#ffffff")))
                    painter.drawRect(QRectF(pt.x() - 8, pt.y(), 16, 18))
                    painter.setPen(QPen(INK("#212121")))
                    painter.drawText(QRectF(pt.x() - 8, pt.y(), 16, 18),
                                     Qt.AlignmentFlag.AlignCenter,
                                     str(label or pid or ""))
                    continue
                if first_sym is None:
                    first_sym = sym
                _bp = (sym.get("pins") or [{}])[0]
                base = QPointF(float(_bp.get("x", 0) or 0), float(_bp.get("y", 0) or 0))
                painter.save()
                painter.translate(pt.x() - base.x(), pt.y() - base.y())
                self._paint_symbol_shapes(painter, sym)
                painter.restore()
                covered = self._paint_template_pin_labels(painter, sym, only_key=key)
                self._paint_default_pin_numbers(painter, sym, covered, only_key=key)
            # 零部件级说明：用一个引脚图形的坐标画一次，避免每个引脚重复
            if first_sym is not None:
                self._paint_part_labels(painter, first_sym)
                has_part_labels = any(
                    isinstance(l, dict) and l.get("scope") == "part"
                    for l in (first_sym.get("labels") or []))
        else:
            # 默认端子格：16×18 方格一字排开，格内显示引脚序号
            f_cell = QFont()
            f_cell.setPointSizeF(7.0)
            painter.setFont(f_cell)
            for label, _m, pt, pid in self._pins:
                painter.setPen(QPen(INK("#212121"), 1.2))
                painter.setBrush(QBrush(INK("#ffffff")))
                painter.drawRect(QRectF(pt.x() - 8, pt.y(), 16, 18))
                painter.setPen(QPen(INK("#212121")))
                painter.drawText(QRectF(pt.x() - 8, pt.y(), 16, 18),
                                 Qt.AlignmentFlag.AlignCenter,
                                 str(label or pid or ""))
        # 外框：有模板/逐引脚图形时不再额外生成框线（图形范围以自定义图形为准）
        if not self._terminal_template and not self._pin_symbols_map:
            painter.setPen(QPen(QColor(CAT_COLORS.get(self.category, "#546e7a")), 1.6))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect)

    def _plug_counts(self):
        """按插头 model 统计点位数：{model: n}（用于 {count} 占位符）。"""
        counts = {}
        for _lb, md, _pt, _pid in self._pins_all:
            counts[md] = counts.get(md, 0) + 1
        return counts

    def _pin_meta(self, pid):
        """引脚定义 / 引脚说明（设备库“插头与引脚”页），未知引脚返回空。"""
        if pid is None:
            return "", ""
        for c in self.device.get("connectors", []) or []:
            for p in c.get("pins", []) or []:
                if isinstance(p, dict) and p.get("id") == pid:
                    return (str(p.get("definition") or ""),
                            str(p.get("description") or ""))
        return "", ""

    def _paint_template_pin_labels(self, painter, tmpl, only_key=None):
        """绘制模板里的引脚级说明文字（scope=pin）：每个引脚显示各自占位符替换结果。

        标签存的是模板坐标（绝对位置）；渲染时按"最近的模板引脚"锚定，
        偏移量平移到每个实例引脚上，使所有引脚的说明排布一致；
        位置/字号/颜色/旋转/文字内容均在图形化编辑器中可编辑。
        only_key 非 None 时只画该引脚（端子排逐引脚图形各画各的，避免重复叠加）。
        返回已被说明文字覆盖的引脚键集合（这些引脚不再重复画默认序号）。
        """
        covered = set()
        labels = [l for l in (tmpl.get("labels") or [])
                  if isinstance(l, dict) and l.get("scope", "pin") != "part"]
        if not labels:
            return covered
        tmpl_pins = [(float(p.get("x", 0)), float(p.get("y", 0)))
                     for p in (tmpl.get("pins") or [])]
        if not tmpl_pins:
            return covered
        counts = self._plug_counts()
        wire_by_model = {}
        plug_no_by_model = {}
        for c in self.device.get("connectors", []):
            m = c.get("model") or ""
            if m and c.get("model_wire"):
                wire_by_model.setdefault(m, c.get("model_wire"))
            if m and c.get("plug_no"):
                plug_no_by_model.setdefault(m, c.get("plug_no"))
        for i, (label, md, pt, pid) in enumerate(self._pins):
            key = pid if pid is not None else f"idx:{i}"
            if only_key is not None and key != only_key:
                continue
            plug_name = md or self._connector_model or ""
            wire_name = wire_by_model.get(md, "") if md else self._connector_model_wire
            plug_no = plug_no_by_model.get(md, "") if md else self._connector_plug_no
            if self.category == "terminal":
                # 端子排：说明里的插头序号就是该片端子的端子序号
                plug_no = self._terminal_seq() or plug_no
            n = counts.get(md, len(self._pins))
            pin_def, pin_desc = self._pin_meta(pid)
            for l in labels:
                lx, ly = float(l.get("x", 0)), float(l.get("y", 0))
                tx, ty = min(tmpl_pins, key=lambda t: math.hypot(t[0] - lx, t[1] - ly))
                text = fill_label_placeholders(
                    normalize_label_template(l.get("text", "{pin}")),
                    pin_label=label, part_name=self._device_name(),
                    plug=plug_name, wire_plug=wire_name or "", term=self._terminal_seq(),
                    part=self._part_name(), plug_no=plug_no or "",
                    element=self._part_name(), pin_def=pin_def, pin_desc=pin_desc,
                    count=n, tag=self.element.get("tag", ""),
                    model=self.device.get("part_number", ""))
                if not text.strip():
                    continue     # 替换后为空：交给默认序号，避免出现空白
                self._draw_label_text(painter, l,
                                      QPointF(pt.x() + lx - tx, pt.y() + ly - ty), text)
                covered.add(key)
        return covered

    def _paint_default_pin_numbers(self, painter, tmpl, covered=None, only_key=None):
        """默认在每个点位上方绘制针脚号。

        需求：所有点位均需显示针脚号；模板里配置的引脚级说明若替换后有内容则由其接管，
        否则（没有说明 / 说明替换后为空）补画默认序号，保证序号不丢失。
        only_key 非 None 时只画该引脚（端子排逐引脚图形各画各的）。
        """
        covered = covered or set()
        f = QFont()
        f.setPointSizeF(7.5)
        painter.setFont(f)
        painter.setPen(QPen(INK("#37474f")))
        base = (tmpl.get("pins") or [{}])[0]
        lr_x = float(base.get("lr_x") or 0)
        lr_y = float(base.get("lr_y") if base.get("lr_y") is not None else -9)
        for i, (label, _m, pt, pid) in enumerate(self._pins):
            key = pid if pid is not None else f"idx:{i}"
            if only_key is not None and key != only_key:
                continue
            if key in covered:
                continue
            if not self._show_label(pid):
                continue     # 序号被删除（隐藏）
            text = str(label or pid or "")
            if not text:
                continue
            painter.drawText(QRectF(pt.x() + lr_x - 30, pt.y() + lr_y - 14, 60, 14),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                             text)

    def _paint_part_labels(self, painter, tmpl):
        """绘制模板里的零部件级说明文字（scope=part）：每个实例只画一次。

        用于插头名+点位数、零部件名等整体说明；支持 {name}/{plug}/{count} 占位符。
        """
        labels = [l for l in (tmpl.get("labels") or [])
                  if isinstance(l, dict) and l.get("scope") == "part"]
        if not labels:
            return
        counts = self._plug_counts()
        md = self._pins_all[0][1] if self._pins_all else ""
        plug_name = md or self._connector_model or ""
        wire_name = self._connector_model_wire or ""
        plug_no = self._connector_plug_no or ""
        if self.category == "terminal":
            plug_no = self._terminal_seq() or plug_no
        for c in self.device.get("connectors", []):
            if md and c.get("model") == md:
                wire_name = c.get("model_wire") or wire_name
                plug_no = c.get("plug_no") or plug_no
                break
        n = counts.get(md, len(self._pins_all))
        # 单引脚实例（从设备中调用单个引脚）：部件说明同样支持 {pin} 显示引脚序号
        pin_label = self._pins[0][0] if len(self._pins) == 1 else ""
        pin_def, pin_desc = self._pin_meta(
            self._pins[0][3] if len(self._pins) == 1 else None)
        for l in labels:
            text = fill_label_placeholders(
                normalize_label_template(l.get("text", "{name}")),
                pin_label=pin_label,
                part_name=self._device_name(),
                plug=plug_name, wire_plug=wire_name, term=self._terminal_seq(),
                part=self._part_name(), plug_no=plug_no,
                element=self._part_name(), pin_def=pin_def, pin_desc=pin_desc,
                count=n, tag=self.element.get("tag", ""),
                model=self.device.get("part_number", ""))
            if not text.strip():
                continue
            self._draw_label_text(painter, l,
                                  QPointF(float(l.get("x", 0)), float(l.get("y", 0))), text)

    @staticmethod
    def _draw_label_text(painter, l, pos, text):
        """按标签配置绘制一段文字：字号/颜色/旋转；顶部对齐锚点与编辑器一致。"""
        f = QFont()
        f.setPointSizeF(float(l.get("size", 7.5)))
        painter.setFont(f)
        painter.setPen(QPen(QColor(l.get("stroke", "#37474f"))))
        rot = float(l.get("rotation", 0) or 0)
        asc = painter.fontMetrics().ascent()
        if rot:
            painter.save()
            painter.translate(pos)
            painter.rotate(rot)
            painter.drawText(QPointF(0, asc), text)
            painter.restore()
        else:
            painter.drawText(QPointF(pos.x(), pos.y() + asc), text)

    def _paint_pin_template(self, painter):
        """控制器/电控柜/端子排引脚模板：每个点位按模板图形渲染，点位说明各自适配。"""
        tmpl = self._pin_template
        pins = tmpl.get("pins") or [{"pin_id": "BASE", "x": 0, "y": 0}]
        base = QPointF(float(pins[0].get("x", 0)), float(pins[0].get("y", 0)))
        rect = QRectF(-self._w / 2, -self._h / 2, self._w, self._h)
        for _label, _m, pt, _pid in self._pins:
            painter.save()
            painter.translate(pt.x() - base.x(), pt.y() - base.y())
            self._paint_symbol_shapes(painter, tmpl)
            painter.restore()
        # 零部件级说明（插头名+点位数等）
        self._paint_part_labels(painter, tmpl)
        covered = self._paint_template_pin_labels(painter, tmpl)
        self._paint_default_pin_numbers(painter, tmpl, covered)

    def _paint_symbol_shapes(self, painter, sym):
        """按符号 dict 绘制 shapes（自定义符号与端子排模板共用），支持图片图形。

        每个图形支持 rotation（绕自身参考点 px,py 旋转，与编辑器 item 旋转一致）。
        """
        for s in (sym or {}).get("shapes", []):
            t = s.get("type")
            rot = float(s.get("rotation", 0) or 0)
            painter.save()
            if rot:
                px, py = float(s.get("px", 0)), float(s.get("py", 0))
                painter.translate(px, py)
                painter.rotate(rot)
                painter.translate(-px, -py)
            stroke = QPen(INK(s.get("stroke", "#212121")), 1.4)
            fill_hex = str(s.get("fill") or "")
            if fill_hex:
                # 允许带透明度（#AARRGGBB）：0% 即镂空
                fill = QBrush(INK(fill_hex))
            else:
                # 未设置填充色：完全透明（与图形化编辑器的镂空预览一致）
                fill = QBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(stroke)
            painter.setBrush(fill)
            if t == "rect":
                painter.drawRect(QRectF(s["x"], s["y"], s["w"], s["h"]))
            elif t == "ellipse":
                painter.drawEllipse(QPointF(s["cx"], s["cy"]), s["rx"], s["ry"])
            elif t == "line":
                painter.setPen(QPen(INK(s.get("stroke", "#212121")), 1.6))
                painter.drawLine(QPointF(s["x1"], s["y1"]),
                                 QPointF(s["x2"], s["y2"]))
            elif t == "text":
                f = QFont()
                f.setPointSizeF(s.get("size", 9))
                painter.setFont(f)
                painter.setPen(QPen(INK(s.get("stroke", "#212121"))))
                # 编辑器里文字以左上角定位；这里按基线绘制，保持与编辑器一致
                asc = painter.fontMetrics().ascent()
                painter.drawText(QPointF(s["x"], s["y"] + asc), s.get("text", ""))
            elif t == "image":
                # 先经 QImage(ARGB32) 解码，确保透明底图片的 alpha 通道被保留
                img = QImage(s.get("path", ""))
                pm = (QPixmap.fromImage(img.convertToFormat(QImage.Format.Format_ARGB32))
                      if not img.isNull() else QPixmap())
                if not pm.isNull():
                    if s.get("w") and s.get("h"):
                        pm = pm.scaled(int(s["w"]), int(s["h"]),
                                       Qt.AspectRatioMode.IgnoreAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
                    painter.drawPixmap(QPointF(s.get("x", 0), s.get("y", 0)), pm)
            painter.restore()

    # ---------- connector 级独立渲染：coil / contact ----------
    def _paint_conn_coil(self, painter, rect):
        """EPLAN 标准线圈符号：空心矩形 + 右侧双线 + 上方短横杆。"""
        painter.setPen(QPen(INK("#212121"), 1.6))
        painter.setBrush(QBrush(INK("#ffffff")))
        # 线圈本体：居中的空心矩形
        coil_w = min(rect.width() * 0.55, 80)
        coil_h = min(rect.height() * 0.7, 52)
        coil_rect = QRectF(-coil_w / 2, -coil_h / 2, coil_w, coil_h)
        painter.drawRect(coil_rect)
        # 标题（位号 + 名称 + 型号）在矩形上方
        painter.setPen(QPen(INK("#37474f")))
        f = QFont()
        f.setPointSizeF(7.5)
        painter.setFont(f)
        painter.drawText(QRectF(rect.left(), rect.top() - 14, rect.width(), 14),
                         Qt.AlignmentFlag.AlignCenter,
                         self.display_name)
        # 物料型号在下方
        painter.setPen(QPen(INK("#757575")))
        painter.drawText(QRectF(rect.left(), rect.bottom(), rect.width(), 14),
                         Qt.AlignmentFlag.AlignCenter,
                         self.device.get('part_number', ''))
        # 引脚热点/标签按原有 pin 位置画（线圈默认左/右各一）
        self._paint_pin_markers(painter, rect)

    def _paint_conn_contact(self, painter, rect):
        """EPLAN 标准常开触点符号：两条短竖线（触点端子）+ 中间斜实线。"""
        # 画两条短竖线（触点端子）
        tip_y1 = rect.center().y() - 14
        tip_y2 = rect.center().y() + 14
        painter.setPen(QPen(INK("#212121"), 1.6))
        # 左端子
        painter.drawLine(QPointF(rect.left() + 8, tip_y1 - 4),
                         QPointF(rect.left() + 8, tip_y1 + 10))
        # 右端子
        painter.drawLine(QPointF(rect.right() - 8, tip_y2 - 10),
                         QPointF(rect.right() - 8, tip_y2 + 4))
        # 中间斜实线（常开）
        mid_x = rect.center().x()
        painter.setPen(QPen(INK("#212121"), 1.5))
        painter.drawLine(QPointF(rect.left() + 8, tip_y1),
                         QPointF(rect.right() - 8, tip_y2))
        # 标题
        painter.setPen(QPen(INK("#37474f")))
        f = QFont()
        f.setPointSizeF(7.5)
        painter.setFont(f)
        painter.drawText(QRectF(rect.left(), rect.top() - 14, rect.width(), 14),
                         Qt.AlignmentFlag.AlignCenter,
                         self.display_name)
        painter.setPen(QPen(INK("#757575")))
        painter.drawText(QRectF(rect.left(), rect.bottom(), rect.width(), 14),
                         Qt.AlignmentFlag.AlignCenter,
                         self.device.get('part_number', ''))
        self._paint_pin_markers(painter, rect)


def ortho_route(p0, d0, p1, d1, stub=36.0):
    """两点正交走线（兼容旧数据）：两端先沿引脚方向出线，再经垂直干线连接。"""
    s0 = QPointF(p0.x() + stub * d0, p0.y())
    s1 = QPointF(p1.x() + stub * d1, p1.y())
    mid_x = (s0.x() + s1.x()) / 2.0
    seq = [p0, s0, QPointF(mid_x, s0.y()), QPointF(mid_x, s1.y()), s1, p1]
    return ortho_path(seq)


def ortho_points(seq):
    """把折线点列补成直角点列（插入拐点），确保任意相邻两点水平或垂直对齐。"""
    pts = []
    for p in seq:
        if not pts or abs(p.x() - pts[-1].x()) > 0.01 or abs(p.y() - pts[-1].y()) > 0.01:
            pts.append(p)
    if len(pts) < 2:
        return pts
    out = [pts[0]]
    last_dir = None
    last = pts[0]
    for p in pts[1:]:
        dx, dy = p.x() - last.x(), p.y() - last.y()
        if abs(dx) > 0.01 and abs(dy) > 0.01:
            elbow = QPointF(last.x(), p.y()) if last_dir != "v" else QPointF(p.x(), last.y())
            out.append(elbow)
            last_dir = "v" if abs(elbow.x() - last.x()) < 0.01 else "h"
            last = elbow
        out.append(p)
        last_dir = "h" if abs(p.y() - last.y()) < 0.01 else "v"
        last = p
    return out


def ortho_path(seq):
    """把折线点列补成直角路径。"""
    path = QPainterPath()
    pts = ortho_points(seq)
    if len(pts) < 2:
        return path
    path.moveTo(pts[0])
    for p in pts[1:]:
        path.lineTo(p)
    return path


def _segments_overlap(a1, a2, b1, b2, tol=0.6):
    """两条轴对齐线段是否有“长度大于 0”的重叠（仅端点相接不算）。

    只用于判定“有重复部分 → 同一根线”：单纯的十字相交不算重叠，
    交叉处仍按未连接处理（画跨接半圆弧）。
    """
    ah = abs(a1.y() - a2.y()) <= tol
    av = abs(a1.x() - a2.x()) <= tol
    bh = abs(b1.y() - b2.y()) <= tol
    bv = abs(b1.x() - b2.x()) <= tol
    if ah and bh:
        if abs(a1.y() - b1.y()) > tol:
            return False
        lo1, hi1 = sorted((a1.x(), a2.x()))
        lo2, hi2 = sorted((b1.x(), b2.x()))
    elif av and bv:
        if abs(a1.x() - b1.x()) > tol:
            return False
        lo1, hi1 = sorted((a1.y(), a2.y()))
        lo2, hi2 = sorted((b1.y(), b2.y()))
    else:
        return False
    return min(hi1, hi2) - max(lo1, lo2) > tol


def _segments_intersect(a1, a2, b1, b2, tol=1.5):
    """两条轴对齐线段是否相交（端点相接 / T 型 / 十字交叉 / 共线重叠都算）。

    用户规则：只要导线有相交点，就认为是同一根线（同一线束 / 同一网络）。
    tol 放宽到 1.5px，避免手绘/吸附后差一两个像素的线被判定为不相连。
    """
    ax1, ax2 = sorted((a1.x(), a2.x()))
    ay1, ay2 = sorted((a1.y(), a2.y()))
    bx1, bx2 = sorted((b1.x(), b2.x()))
    by1, by2 = sorted((b1.y(), b2.y()))
    return not (ax2 < bx1 - tol or bx2 < ax1 - tol
                or ay2 < by1 - tol or by2 < ay1 - tol)


def _polyline_intersect(pa, pb, tol=1.5):
    """两条折线是否有任意相交/相接/重叠。"""
    for i in range(len(pa) - 1):
        for j in range(len(pb) - 1):
            if _segments_intersect(pa[i], pa[i + 1], pb[j], pb[j + 1], tol):
                return True
    return False


def _polyline_overlaps(pa, pb, tol=0.6, min_len=4.0):
    """两条折线共线重叠的区间，返回 [(QPointF, QPointF)]（用于移动前的红色警告）。"""
    out = []
    for i in range(len(pa) - 1):
        a1, a2 = pa[i], pa[i + 1]
        ah = abs(a1.y() - a2.y()) <= tol
        av = abs(a1.x() - a2.x()) <= tol
        if not (ah or av):
            continue
        for j in range(len(pb) - 1):
            b1, b2 = pb[j], pb[j + 1]
            bh = abs(b1.y() - b2.y()) <= tol
            bv = abs(b1.x() - b2.x()) <= tol
            if ah and bh:
                if abs(a1.y() - b1.y()) > tol:
                    continue
                lo1, hi1 = sorted((a1.x(), a2.x()))
                lo2, hi2 = sorted((b1.x(), b2.x()))
                lo, hi = max(lo1, lo2), min(hi1, hi2)
                if hi - lo > min_len:
                    y = a1.y()
                    out.append((QPointF(lo, y), QPointF(hi, y)))
            elif av and bv:
                if abs(a1.x() - b1.x()) > tol:
                    continue
                lo1, hi1 = sorted((a1.y(), a2.y()))
                lo2, hi2 = sorted((b1.y(), b2.y()))
                lo, hi = max(lo1, lo2), min(hi1, hi2)
                if hi - lo > min_len:
                    x = a1.x()
                    out.append((QPointF(x, lo), QPointF(x, hi)))
    return out


def _polyline_covered_by(pts, ref, tol=1.2):
    """pts 的所有顶点是否都落在 ref 折线上（即整段被 ref 覆盖/重合）。"""
    if len(pts) < 2 or len(ref) < 2:
        return False
    for p in pts:
        if _dist_to_polyline(ref, p) > tol:
            return False
    return True


def _dist_to_polyline(pts, pos):
    """点到折线的最短距离，用于在已有连线上做 T 型并线。"""
    best = None
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        dx, dy = b.x() - a.x(), b.y() - a.y()
        seg2 = dx * dx + dy * dy
        if seg2 < 0.01:
            d = math.hypot(pos.x() - a.x(), pos.y() - a.y())
        else:
            t = ((pos.x() - a.x()) * dx + (pos.y() - a.y()) * dy) / seg2
            t = max(0.0, min(1.0, t))
            d = math.hypot(pos.x() - (a.x() + t * dx), pos.y() - (a.y() + t * dy))
        best = d if best is None else min(best, d)
    return best if best is not None else 1e9


class _WireBundleProxy:
    """给 wire dict 套上 WireItem 的几何接口，供 _wires_joined 复用。"""

    __slots__ = ("wire", "_points")

    def __init__(self, wire, points):
        self.wire = wire
        self._points = points


def wire_bundles(wire_dicts):
    """把导线 dict 按线束分组（跨页自动标注用）。

    连接规则与 WireItem._wires_joined 完全一致：同一 cross_ref 名称 /
    任一端点落在对方折线上（<=3）/ 共线重叠。输入 dict 可能只有 points
    或 _geom（渲染折线）；没有任何几何的导线各自成组。
    """
    proxies = []
    for wd in wire_dicts or []:
        if not isinstance(wd, dict):
            continue
        raw = wd.get("_geom") if len(wd.get("_geom") or []) >= 2 else wd.get("points")
        pts = [QPointF(p[0], p[1]) for p in (raw or [])
               if isinstance(p, (list, tuple)) and len(p) >= 2]
        proxies.append(_WireBundleProxy(wd, pts))
    n = len(proxies)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        if len(proxies[i]._points) < 2:
            continue
        for j in range(i + 1, n):
            if len(proxies[j]._points) < 2:
                continue
            if WireItem._wires_joined(proxies[i], proxies[j]):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(proxies[i].wire)
    return list(groups.values())


def _same_pt(a, b, tol=1.2):
    """两点是否（容差内）重合。"""
    return (a is not None and b is not None
            and abs(a.x() - b.x()) <= tol and abs(a.y() - b.y()) <= tol)


def _pt_on_segment(a, b, p, tol=1.2):
    """p 是否落在线段 a-b 内部（不含两端点），只处理水平/垂直线段。"""
    if _same_pt(a, p, tol) or _same_pt(b, p, tol):
        return False
    if abs(a.y() - b.y()) <= 0.6:      # 水平段
        return (abs(p.y() - a.y()) <= tol
                and min(a.x(), b.x()) - tol <= p.x() <= max(a.x(), b.x()) + tol)
    if abs(a.x() - b.x()) <= 0.6:      # 垂直段
        return (abs(p.x() - a.x()) <= tol
                and min(a.y(), b.y()) - tol <= p.y() <= max(a.y(), b.y()) + tol)
    return False


def _path_self_overlaps(pts, tol=1.5):
    """折线自身是否有不重复的段互相共线重叠（合并后可能出现的折返压线）。"""
    n = len(pts) - 1
    if n < 3:
        return False
    for i in range(n):
        for j in range(i + 2, n):
            if _polyline_overlaps([pts[i], pts[i + 1]], [pts[j], pts[j + 1]], tol=tol):
                return True
    return False


def _wire_ref_pin(wire, hit):
    """判断连线端点是否就是该引脚命中。"""
    ref = wire.get("a") or {}
    if ref.get("el") == hit["item"].element.get("uid") and ref.get("pin") == hit["key"]:
        return True
    ref = wire.get("b") or {}
    return ref.get("el") == hit["item"].element.get("uid") and ref.get("pin") == hit["key"]


class WireAnnotItem(QGraphicsItem):
    """导线线号标注（独立可选中子图元）：45° 斜杠 + 线号/颜色/线径三行文字。

    位置完全由宿主 WireItem 在 refresh() 时调用 update_geometry() 重算，不实现拖动；
    双击可修改线号，选中后 Delete 删除（由 SchematicScene 处理）。
    """

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self._mid = QPointF()
        self.mark_pos = QPointF()   # 该线标在图纸上的位置（网格化后的点击点）
        self.mark_index = None      # 在 wire["annot_marks"] 中的序号
        self._lines = []
        self._font = QFont()
        self._font.setPointSizeF(6.6)
        self._text_rect = QRectF()
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptHoverEvents(False)
        self.setZValue(owner.zValue() + 0.4)

    def update_geometry(self, mid, lines, font):
        """更新标注几何：mid 为斜杠位置，lines 为三行文字，font 为文字字体。"""
        self.prepareGeometryChange()
        self._mid = QPointF(mid)
        self.mark_pos = QPointF(mid)
        self._lines = [str(t) for t in (lines or [])]
        self._font = QFont(font)
        fm = QFontMetricsF(self._font)
        th = fm.height()
        tw = max((fm.horizontalAdvance(t) for t in self._lines), default=0.0)
        # 斜杠右侧：线号 / 颜色 / 线径 上下排列，垂直居中
        left = self._mid.x() + 7.0
        top = self._mid.y() - th * len(self._lines) / 2.0
        self._text_rect = QRectF(left, top, tw + 4.0, th * len(self._lines))
        self.update()

    def _slash_path(self):
        """45° 斜杠路径（穿过导线中点）。"""
        path = QPainterPath()
        path.moveTo(self._mid.x() - 4.0, self._mid.y() + 4.0)
        path.lineTo(self._mid.x() + 4.0, self._mid.y() - 4.0)
        return path

    def boundingRect(self):
        r = QRectF(self._text_rect)
        if r.height() <= 0:
            r = self._slash_path().boundingRect()
        return r.adjusted(-3, -3, 3, 3)

    def shape(self):
        """斜杠描边 + 文字矩形，保证线标能点中。"""
        stroker = QPainterPathStroker()
        stroker.setWidth(3.0)
        path = stroker.createStroke(self._slash_path())
        if self._text_rect.height() > 0:
            path.addRect(self._text_rect.adjusted(-1, -1, 1, 1))
        return path

    def paint(self, painter, option, widget=None):
        if not self._lines:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 选中：文字区淡蓝底 + 蓝色虚线框
        if self.isSelected():
            box = self._text_rect.adjusted(-1.5, -1, 1.5, 1)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor(33, 150, 243, 40)))
            painter.drawRect(box)
            painter.setPen(QPen(INK("#1565c0"), 1.0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(box)
        # 45° 斜杠（穿过导线）
        painter.setPen(QPen(INK("#212121"), 1.3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(self._mid.x() - 4.0, self._mid.y() + 4.0),
                         QPointF(self._mid.x() + 4.0, self._mid.y() - 4.0))
        # 三行文字
        painter.setFont(self._font)
        fm = QFontMetricsF(self._font)
        th = fm.height()
        top = self._mid.y() - th * len(self._lines) / 2.0
        painter.setPen(QPen(INK("#212121")))
        for i, t in enumerate(self._lines):
            painter.drawText(QRectF(self._text_rect.left(), top + th * i,
                                    self._text_rect.width(), th),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, t)
        painter.restore()


class WireItem(QGraphicsItem):
    """一段连线：可两点直连，也可由多个折点组成（EPLAN 连续画线）。

    交叉与拖动扩展：
      - paint 中检测本 scene 所有 WireItem 的水平段 vs 垂直段交叉；
        同 net_id 画实心小圆点（电气连通），不同 net_id 画跨接弧线 ⌒（空间交叉不连通）。
      - 鼠标事件：按下命中最近折点（阈值 8px）进入折点拖动；否则整体平移（grid 10px）。
        仅 wire["points"] 中间折点允许拖动，首尾端点（含 pin 端点）锁定。
    """

    def __init__(self, wire, scene_ref=None):
        super().__init__()
        normalize_wire(wire)
        self.wire = wire
        self.scene_ref = scene_ref
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setZValue(1.0)
        self._path = QPainterPath()
        self._points = []
        self._pin_positions = []
        self._crossings = []          # [{"pt","same_net","role","arc","key","other"}]，懒计算
        self._crossings_dirty = True
        self._sel_crossing = None     # 当前选中的交叉点 key（可右键改变圆弧方向）
        self._drag_idx = None         # 折点拖动：wire["points"] 的 index
        self._drag_offset = QPointF() # 按下位置到折点的偏移
        self._pan_press_pos = None    # 整体平移：scene 坐标起始点
        self._pan_saved_points = None # 整体平移：按下时的 wire["points"] 快照
        self._seg_drag = None         # 分段中点拖动：{"k": 段索引, "vertical": 是否垂直段}
        self._end_drag = None         # 自由端点拖动：{"k": polyline 索引, "x", "y"}
        self._marker = None           # 跨接点标记（独立可选子图元，随导线移动）
        self._annot_items = []        # 线号标注（独立可选子图元，一根线可有多个）
        self._pan_group = None        # 整体平移时联动的同网络线束（含自身）
        self._pan_saved_group = None  # 线束平移前的快照 {id(w): (points, cross_ref_pos)}
        self._cross_refs = []         # 跨页引用 [{page_name, ...}]
        self.refresh()

    def _pin_end(self, ref):
        if not ref or self.scene_ref is None:
            return None
        item = self.scene_ref.find_device_item(ref.get("el"))
        if item is None:
            item = self.scene_ref.find_block_item(ref.get("el"))
        if item is None:
            return None
        return item.pin_scene_pos(ref.get("pin"))

    def refresh(self):
        self.prepareGeometryChange()
        a = self._pin_end(self.wire.get("a"))
        b = self._pin_end(self.wire.get("b"))
        pts = [QPointF(p[0], p[1]) for p in (self.wire.get("points") or [])
               if isinstance(p, (list, tuple)) and len(p) >= 2]
        # 辅助接线（端子/单引脚落在导线上自动生成）：远端始终贴回宿主导线。
        # 宿主导线被移动/裁短后，辅助线跟着变化，但基础点（初次放置的落点）不变。
        base = self.wire.get("aux_base")
        if (isinstance(base, dict) and not b and self.scene_ref is not None
                and base.get("uid") and base.get("pos")):
            host = self.scene_ref.find_wire_item(base.get("uid"))
            if host is not None and host is not self and len(host._points) >= 2:
                try:
                    q = QPointF(float(base["pos"][0]), float(base["pos"][1]))
                except (TypeError, ValueError, IndexError):
                    q = None
                anchor = host.nearest_on_path(q) if q is not None else None
                if anchor is not None:
                    # 端子重新落回宿主导线上 → 辅助线收缩为 0（基础点即端子当前位置），
                    # 避免辅助线与原导线共线重叠而出现多个相交点。
                    if a:
                        pinp = a[0]
                        hp = host.nearest_on_path(pinp)
                        if hp is not None and math.hypot(
                                hp.x() - pinp.x(), hp.y() - pinp.y()) < 1.0:
                            anchor = QPointF(pinp)
                    if pts:
                        pts[-1] = QPointF(anchor)
                    else:
                        pts = [QPointF(anchor)]
        seq = []
        self._pin_positions = []
        if a:
            # 不再强制从引脚朝固定方向引出短线：按用户绘制方向直接出线，
            # 避免“从点位向下画却先向上折”以及由此产生的重叠线段
            seq += [a[0]]
            self._pin_positions.append(a[0])
        seq += pts
        if b:
            seq += [b[0]]
            self._pin_positions.append(b[0])
        self._points = ortho_points(seq)
        self._path = ortho_path(seq)
        self._crossings_dirty = True
        # 跨接点标记：始终吸附在当前导线上，导线移动/改折点后自动跟随
        self._sync_cross_marker()
        # 线号标注：独立可选子图元，位置随导线几何重算
        self._sync_annot_mark()
        # 几何变化后，scene 内所有导线的交叉缓存都要失效（否则拖动时缺口位置错乱、线看起来消失）
        inv = getattr(self.scene_ref, "invalidate_wire_crossings", None)
        if inv is not None:
            inv()
        # 跨页引用：需要 scene_ref 提供 page_id 和 callback
        net_id = self.wire.get("net_id")
        scene = self.scene_ref
        cb = getattr(scene, "net_cross_refs_callback", None) if scene else None
        page_id = getattr(scene, "page_id", None) if scene else None
        if net_id is not None and cb is not None and page_id is not None:
            try:
                self._cross_refs = list(cb(net_id) or [])
            except Exception:
                self._cross_refs = []
        else:
            self._cross_refs = []
        # tooltip：展示全部跨页引用
        if self._cross_refs:
            tip_lines = [f"{r.get('page_name', '')}" for r in self._cross_refs]
            self.setToolTip(i18n.tr("跨接 → ") + "  |  ".join(tip_lines))
        else:
            self.setToolTip("")
        self.update()

    def has_geometry(self):
        return self._path.elementCount() >= 2

    def set_line_type(self, line_type):
        """切换导线线型（选中导线时由工具栏线型下拉调用）。"""
        if not line_type or self.wire.get("line_type") == line_type:
            return
        self.wire["line_type"] = line_type
        if self.scene_ref is not None:
            self.scene_ref.mark_dirty()
        self.update()

    def boundingRect(self):
        return self._path.boundingRect().adjusted(-6, -6, 6, 6)

    def shape(self):
        """用描边路径作为命中区域，避免大 boundingRect 导致选择范围过大。"""
        stroker = QPainterPathStroker()
        stroker.setWidth(7.0)   # 点击容差：3.5px 内可选中
        stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
        stroker.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        return stroker.createStroke(self._path)

    # ---------- 交叉检测 ----------
    @staticmethod
    def _segment_crossing(h, v):
        """水平段 h=(y, x1, x2) vs 垂直段 v=(x, y1, y2) → (cx, cy) 或 None。"""
        hy, hx1, hx2 = h
        vx, vy1, vy2 = v
        if abs(hx1 - hx2) < 0.5 or abs(vy1 - vy2) < 0.5:
            return None
        hxmin, hxmax = min(hx1, hx2), max(hx1, hx2)
        vymin, vymax = min(vy1, vy2), max(vy1, vy2)
        tol = 1.0
        if not (vymin - tol <= hy <= vymax + tol):
            return None
        if not (hxmin - tol <= vx <= hxmax + tol):
            return None
        return (vx, hy)

    def _collect_segments(self, pts):
        """把折线点列拆成水平/垂直段。"""
        hsegs = []
        vsegs = []
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            if abs(a.y() - b.y()) < 0.01 and abs(a.x() - b.x()) > 0.01:
                hsegs.append((a.y(), a.x(), b.x()))
            elif abs(a.x() - b.x()) < 0.01 and abs(a.y() - b.y()) > 0.01:
                vsegs.append((a.x(), a.y(), b.y()))
        return hsegs, vsegs

    def _compute_crossings(self):
        """遍历 scene 所有 WireItem，计算 self 与其他线的交叉点。

        self._crossings 每项：
            {"pt": (cx, cy), "same_net": bool,
             "role": "h"|"v",   # 本线在该交叉处参与的是水平段还是垂直段
             "arc": bool,       # 本线是否是画圆弧（跳线）的一方
             "key": "x,y",      # 交叉点唯一键（用于单独保存方向）
             "other": WireItem} # 与之交叉的另一根线
        规则（按“是否真的接上”绘制，而不是看 net_id）：
            - 交叉处有任一根线的端点落在另一根线上（T 型 / 从线引出 / 引到线上）
              → 实心连通点，不画圆弧（电气连通）；
            - 单纯十字交叉（两段都在中间穿过）→ 画跨接圆弧 ⌒ 表示未连接；
              圆弧只有两个方向（画在水平线侧 / 画在竖线侧），每处交叉只由
              uid 较小的一根线绘制一个半圆弧，避免两根线各画半弧拼成整圆。
            - 用户可单独选中某个交叉点并改变方向：wire["cross_dirs"]["x,y"]
              记录该点的圆弧画在哪一侧（"h" 水平侧 / "v" 垂直侧），
              两根线都读取同一记录，保证每处交叉仍只有一方画弧。
        """
        scene = self.scene()
        my_h, my_v = self._collect_segments(self._points)
        self._crossings = []
        self._crossings_dirty = False
        if scene is None or (not my_h and not my_v):
            return
        my_dir = self.wire.get("arc_dir") or "v"
        out = []
        seen = set()
        for it in scene.items():
            if it is self or not isinstance(it, WireItem) or not it._points:
                continue
            other_dir = it.wire.get("arc_dir") or "v"
            other_h, other_v = it._collect_segments(it._points)
            # 本线水平段 × 对方垂直段
            for h in my_h:
                for v in other_v:
                    self._add_crossing(out, seen, h, v, "h", it, my_dir == "h")
            # 本线垂直段 × 对方水平段
            for v in my_v:
                for h in other_h:
                    self._add_crossing(out, seen, h, v, "v", it, other_dir == "h")
        self._crossings = out

    def _is_junction_at(self, other, cx, cy):
        """交叉处是否有任一根线的端点（含折点）落在该点 → 真接上（画实心点）。"""
        for pts in (self._points, other._points):
            for pt in pts:
                if abs(pt.x() - cx) < 0.8 and abs(pt.y() - cy) < 0.8:
                    return True
        return False

    def _add_crossing(self, out, seen, h, v, role, other, draw_on_h):
        """登记一个交叉点；靠近线段端点的交叉不打断（避免整段被吃掉）。

        draw_on_h：该处圆弧默认是否画在水平段一侧；若用户单独改过方向
        （wire["cross_dirs"][key]），以用户设置为准。
        """
        pt = self._segment_crossing(h, v)
        if pt is None:
            return
        cx, cy = pt
        key = f"{round(cx, 1)},{round(cy, 1)}"
        if key in seen:
            return
        if role == "h":
            hy, hx1, hx2 = h
            if min(abs(cx - hx1), abs(cx - hx2)) < ARC_KEEPOUT:
                return
        else:
            vx, vy1, vy2 = v
            if min(abs(cy - vy1), abs(cy - vy2)) < ARC_KEEPOUT:
                return
        seen.add(key)
        # 交叉处有任一根线的端点（含折点）落在该点 → T 型真连接，画实心点；
        # 单纯十字交叉（两侧都从中间穿过）→ 画跨接圆弧，表示两根线相互独立、不连通
        junction = self._is_junction_at(other, cx, cy)
        force = ((self.wire.get("cross_dirs") or {}).get(key)
                 or (other.wire.get("cross_dirs") or {}).get(key))
        if force in ("h", "v"):
            draw_on_h = (force == "h")
        # 圆弧方向只有两种：画在水平线侧（"h"）或画在竖线侧（"v"）
        side = "h" if draw_on_h else "v"
        # 每处交叉只由 uid 较小的一根线画一个半圆弧：两根线各自计算交叉时
        # 都会认为“自己这一侧该画弧”，双方各画半弧就会拼成一个整圆。
        arc = (not junction) and self._is_arc_owner(other)
        out.append({"pt": (cx, cy), "same_net": junction, "role": role, "side": side,
                    "arc": arc, "key": key, "other": other})

    def _is_arc_owner(self, other):
        """交叉点圆弧归属：uid 较小的一方画，保证每处交叉只有一个半圆弧。"""
        mu = str(self.wire.get("uid") or "")
        ou = str(other.wire.get("uid") or "")
        if mu and ou:
            return mu <= ou
        if mu or ou:
            return bool(mu)
        return id(self) <= id(other)

    def crossing_at(self, scene_pos, tol=8.0):
        """命中某个交叉点（含圆弧标记）→ 返回 crossing dict；否则 None。"""
        if self._crossings_dirty:
            self._compute_crossings()
        for c in self._crossings:
            if math.hypot(scene_pos.x() - c["pt"][0],
                          scene_pos.y() - c["pt"][1]) <= tol:
                return c
        return None

    def set_crossing_dir(self, key, direction):
        """单独设置某个交叉点的圆弧方向："h" 画在水平线侧 / "v" 画在垂直线侧。"""
        d = self.wire.get("cross_dirs")
        if not isinstance(d, dict):
            d = {}
            self.wire["cross_dirs"] = d
        d[str(key)] = "h" if direction == "h" else "v"
        self._crossings_dirty = True
        self.refresh()

    def toggle_crossing_dir(self, key):
        """切换某个交叉点圆弧方向（圆弧只有两个方向 → 旋转指令等于换向）。"""
        if self._crossings_dirty:
            self._compute_crossings()
        c = next((x for x in self._crossings if x["key"] == key), None)
        if c is None or c.get("same_net"):
            return False
        on_h = (c.get("side") == "h")
        self.set_crossing_dir(key, "v" if on_h else "h")
        return True

    def itemChange(self, change, value):
        if (change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged
                and not value and getattr(self, "_sel_crossing", None)):
            self._sel_crossing = None
            self.update()
        return super().itemChange(change, value)

    @staticmethod
    def _cut_interval(a1, a2, cuts, radius):
        """把区间 [a1,a2] 在 cuts 每处 ±radius 处打断，返回保留的若干子区间。

        与旧实现不同：不会因为交叉点落在已挖空的 gap 内而吞掉整段线段。
        """
        lo, hi = (a1, a2) if a1 <= a2 else (a2, a1)
        segs = []
        cur = lo
        for c in sorted(cuts):
            if c - radius > cur:
                segs.append((cur, c - radius))
            cur = max(cur, c + radius)
        if cur < hi:
            segs.append((cur, hi))
        return segs

    def _style_key(self):
        """绘制样式指纹：颜色/线宽/线型/是否选中，用于判定“重复段是否可共用一次绘制”。"""
        try:
            width = round(float(self.wire.get("line_width", 1.6)), 2)
        except (TypeError, ValueError):
            width = 1.6
        return (str(self.wire.get("color") or "#212121").lower(), width,
                str(self.wire.get("line_type") or "solid"), self.isSelected())

    def _visible_intervals(self, vertical, coord, lo, hi):
        """本段需要绘制的子区间：完全重复（同一条线段画了两遍）时只由一根负责画。

        规则（只处理“完全相同”的段，绝不隐藏一根不同的线）：
          - 与另一根线的某段共线、起止点都相同（±0.6）才算重复；
          - 且颜色/线宽/线型也必须一致，否则两根线各画各的（避免上层的线被隐藏）；
          - 重复时 uid 较小者负责画，另一根跳过。
        """
        lo, hi = (lo, hi) if lo <= hi else (hi, lo)
        scene = self.scene()
        if scene is None or hi - lo < 0.01:
            return [(lo, hi)]
        my_uid = str(self.wire.get("uid", ""))
        my_style = self._style_key()
        cuts = []
        for it in scene.items():
            if it is self or not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            hsegs, vsegs = it._collect_segments(it._points)
            for c, l, h in (vsegs if vertical else hsegs):
                if abs(c - coord) > 0.6:
                    continue
                o_lo, o_hi = (l, h) if l <= h else (h, l)
                if abs(o_lo - lo) > 0.6 or abs(o_hi - hi) > 0.6:
                    continue      # 只是部分重叠：两根都完整绘制
                if it._style_key() != my_style:
                    continue
                if str(it.wire.get("uid", "")) < my_uid:
                    cuts.append((lo, hi))
        if not cuts:
            return [(lo, hi)]
        out = []
        cur = lo
        for c1, c2 in sorted(cuts):
            if c1 - cur > 0.01:
                out.append((cur, c1))
            cur = max(cur, c2)
        if hi - cur > 0.01:
            out.append((cur, hi))
        return out

    def _paint_lock_badge(self, painter):
        """位置固定标识：最长线段中点画一个小锁（白底 + 灰锁），线仍可正常点选。"""
        pts = self._points
        if len(pts) < 2:
            return
        mid = pts[0]
        blen = -1.0
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            ln = abs(a.x() - b.x()) + abs(a.y() - b.y())
            if ln > blen:
                blen = ln
                mid = QPointF((a.x() + b.x()) / 2.0, (a.y() + b.y()) / 2.0)
        cx, cy = mid.x(), mid.y()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(INK("#546e7a"), 1.0))
        painter.setBrush(QBrush(INK("#ffffff")))
        painter.drawEllipse(QPointF(cx, cy), 4.6, 4.6)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(INK("#546e7a"), 1.1))
        painter.drawArc(QRectF(cx - 2.2, cy - 3.0, 4.4, 4.4), 0, 180 * 16)
        painter.setPen(QPen(INK("#546e7a"), 0.8))
        painter.setBrush(QBrush(INK("#546e7a")))
        painter.drawRoundedRect(QRectF(cx - 2.8, cy - 0.6, 5.6, 4.2), 0.9, 0.9)
        painter.restore()

    def _annotation_mid(self):
        """线标基准点：最长线段中点（45° 斜杠画在这里）；无可画线段时返回 None。"""
        pts = self._points
        if len(pts) < 2:
            return None
        mid = pts[0]
        best_len = -1.0
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            ln = math.hypot(b.x() - a.x(), b.y() - a.y())
            if ln > best_len:
                best_len = ln
                mid = QPointF((a.x() + b.x()) / 2.0, (a.y() + b.y()) / 2.0)
        return mid

    def _annotation_lines(self):
        """线标三行文字：[线号, 颜色中文文字, 线径文字]。"""
        des = str(self.wire.get("wire_designation") or "").strip()
        # 颜色名称优先取标注字段（标注只改文字，不改导线真实颜色）
        color_text = str(self.wire.get("annot_color") or "").strip() \
            or wire_color_name(self.wire.get("color"))
        width_val = self.wire.get("annot_width")
        if width_val in (None, ""):
            width_val = self.wire.get("line_width", 1.6)
        try:
            width_text = f"{float(width_val):g}"
        except (TypeError, ValueError):
            width_text = str(width_val)
        return [des, color_text, width_text]

    def _drop_annot_mark(self):
        """删除全部线号标注子图元（辅助线 / 无线号 / 无可画线段时使用）。"""
        items = list(getattr(self, "_annot_items", []) or [])
        self._annot_items = []
        for item in items:
            if item.scene() is not None:
                item.scene().removeItem(item)
            # 解绑父子关系，避免“已删除但仍是子图元”的标注继续跟随导线绘制
            try:
                item.setParentItem(None)
            except RuntimeError:
                pass

    def _annot_positions(self):
        """线标位置：显式 annot_marks 优先；旧数据回退到最长段中点。"""
        marks = self.wire.get("annot_marks")
        if isinstance(marks, list):
            out = []
            for m in marks:
                try:
                    out.append(QPointF(float(m[0]), float(m[1])))
                except (TypeError, ValueError, IndexError):
                    continue
            return out
        mid = self._annotation_mid()
        return [mid] if mid is not None else []

    def _sync_annot_mark(self):
        """同步线号标注子图元：一根线可有多个线标，位置来自 wire["annot_marks"]。"""
        des = str(self.wire.get("wire_designation") or "").strip()
        if self.wire.get("aux_base") or not des:
            self._drop_annot_mark()
            return
        positions = self._annot_positions()
        if not positions:
            self._drop_annot_mark()
            return
        items = getattr(self, "_annot_items", None)
        if items is None:
            items = self._annot_items = []
        font = QFont()
        font.setPointSizeF(6.6)
        lines = self._annotation_lines()
        # 多余线标（位置被删除）先移除
        while len(items) > len(positions):
            item = items.pop()
            if item.scene() is not None:
                item.scene().removeItem(item)
            try:
                item.setParentItem(None)
            except RuntimeError:
                pass
        for i, pos in enumerate(positions):
            if i < len(items):
                item = items[i]
            else:
                # 以导线为父图元：导线已在场景中时子图元自动加入场景
                item = WireAnnotItem(self)
                items.append(item)
            item.mark_index = i
            item.update_geometry(pos, lines, font)

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # ------ 颜色 / 线宽 / 线型 ------
        color = INK(self.wire.get("color") or "#212121").name()
        try:
            width = float(self.wire.get("line_width", 1.6))
        except (TypeError, ValueError):
            width = 1.6
        line_type = self.wire.get("line_type") or "solid"
        # 查找模式命中的导线：整根画成绿色点画线（含相连支路），便于与普通导线区分
        found = (self.wire.get("uid") in getattr(self.scene_ref, "_find_wire_uids", set()))
        if found:
            color = INK("#2e7d32").name()
            pen = QPen(QColor(color), max(width, 2.0), Qt.PenStyle.DashDotLine)
        elif self.isSelected():
            # 选中时仍用蓝 dash 覆盖层——保留原行为
            pen = QPen(INK("#1565c0"), max(width, 2.6), Qt.PenStyle.DashLine)
        else:
            pen = QPen(QColor(color), width)
            pen.setStyle(_LINE_TYPE_MAP.get(line_type, Qt.PenStyle.SolidLine))
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # ------ 交叉点 ------
        if self._crossings_dirty:
            self._compute_crossings()
        # 需要挖缺口的交叉：圆弧画在哪一侧，就由那一侧的线段断开
        # （圆弧可能由另一根线绘制，所以这里只按 side 判断，不看 arc 归属）
        cut_h = [c for c in self._crossings if c.get("side") == "h" and not c["same_net"]]
        cut_v = [c for c in self._crossings if c.get("side") == "v" and not c["same_net"]]
        # 实际绘制半圆弧的交叉（每处交叉只有 uid 较小的一方画一个弧）
        arc_h = [c for c in self._crossings if c["arc"] and c.get("side") == "h"]
        arc_v = [c for c in self._crossings if c["arc"] and c.get("side") == "v"]
        join_pts = [c["pt"] for c in self._crossings if c["same_net"]]

        # ------ 绘制线段（重复重叠部分只画一次；只打断本线负责画弧的那一侧） ------
        hsegs, vsegs = self._collect_segments(self._points)
        for vx, vy1, vy2 in vsegs:
            cuts = [c["pt"][1] for c in cut_v if abs(c["pt"][0] - vx) < 0.6]
            for a1, a2 in self._visible_intervals(True, vx, vy1, vy2):
                if cuts:
                    for b1, b2 in self._cut_interval(a1, a2, cuts, ARC_R):
                        painter.drawLine(QPointF(vx, b1), QPointF(vx, b2))
                else:
                    painter.drawLine(QPointF(vx, a1), QPointF(vx, a2))
        for hy, hx1, hx2 in hsegs:
            cuts = [c["pt"][0] for c in cut_h if abs(c["pt"][1] - hy) < 0.6]
            for a1, a2 in self._visible_intervals(False, hy, hx1, hx2):
                if cuts:
                    for b1, b2 in self._cut_interval(a1, a2, cuts, ARC_R):
                        painter.drawLine(QPointF(b1, hy), QPointF(b2, hy))
                else:
                    painter.drawLine(QPointF(a1, hy), QPointF(a2, hy))

        # ------ 端点实心点 ------
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(color)))
        for pos in self._pin_positions:
            painter.drawEllipse(pos, 2.6, 2.6)

        # ------ 中断点标记（在已选中的线上再次点击生成） ------
        for m in self.wire.get("break_marks") or []:
            try:
                bp = QPointF(float(m[0]), float(m[1]))
            except (TypeError, ValueError, IndexError):
                continue
            if _dist_to_polyline(self._points, bp) > 2.0:
                continue
            painter.setPen(QPen(INK("#212121"), 1.2))
            painter.setBrush(QBrush(QColor("#ffffff")))
            painter.drawEllipse(bp, 4.0, 4.0)
            painter.drawLine(QPointF(bp.x() - 3.0, bp.y() + 3.0),
                             QPointF(bp.x() + 3.0, bp.y() - 3.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # ------ 交叉标记 ------
        # 同 net：实心小圆点（电气连通）
        for cx, cy in join_pts:
            painter.drawEllipse(QPointF(cx, cy), 3.0, 3.0)
        # 不同 net：细圆弧跳线（只是线条，不能填充成实心半圆）
        if arc_h or arc_v:
            pen_arc = QPen(QColor(color), width)
            pen_arc.setStyle(Qt.PenStyle.DashDotLine if found
                             else _LINE_TYPE_MAP.get(line_type, Qt.PenStyle.SolidLine))
            pen_arc.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen_arc)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for c in arc_h:
                cx, cy = c["pt"]
                rect = QRectF(cx - ARC_R, cy - ARC_R, 2 * ARC_R, 2 * ARC_R)
                path = QPainterPath()
                path.moveTo(cx - ARC_R, cy)
                path.arcTo(rect, 180, -180)     # 上半弧 ⌒
                painter.drawPath(path)
            for c in arc_v:
                cx, cy = c["pt"]
                rect = QRectF(cx - ARC_R, cy - ARC_R, 2 * ARC_R, 2 * ARC_R)
                path = QPainterPath()
                path.moveTo(cx, cy - ARC_R)
                path.arcTo(rect, 90, 180)       # 左侧半弧
                painter.drawPath(path)

        # ------ 辅助接线接入宿主导线的位置：实心连接点 ------
        # 点位/端子通过小短线接到导线上时，接入处必须显示与并线一致的连接点；
        # 点画在辅助线图元上（远端 = 落在宿主导线上的位置），宿主不存在时不画。
        # 连接点始终可见：辅助线收缩成零长度（点位正压在线束上）时，
        # 用 aux_base 保存的接入点画点，不再因为“没有两个点”而整段不画。
        base = self.wire.get("aux_base")
        if isinstance(base, dict) and base.get("pos"):
            host = None
            if self.scene_ref is not None and base.get("uid"):
                host = self.scene_ref.find_wire_item(base.get("uid"))
            if host is not None:
                if len(self._points) >= 2:
                    p = self._points[-1]
                else:
                    try:
                        p = QPointF(float(base["pos"][0]), float(base["pos"][1]))
                    except (TypeError, ValueError, IndexError):
                        p = None
                if p is not None:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QBrush(INK("#212121")))
                    painter.drawEllipse(QPointF(p.x(), p.y()), 3.0, 3.0)

        # ---------- 选中的交叉点：蓝色圈高亮（右键可改变圆弧方向） ----------
        if self._sel_crossing:
            for c in self._crossings:
                if c.get("key") == self._sel_crossing:
                    cx, cy = c["pt"]
                    painter.setPen(QPen(INK("#1565c0"), 1.6))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawEllipse(QPointF(cx, cy), 10.0, 10.0)
                    break

        # ---------- 位置固定标记 ----------
        if self.wire.get("locked"):
            self._paint_lock_badge(painter)

        # ---------- 选中时显示分段中点手柄（拖动可移动该段） ----------
        if self.isSelected():
            painter.setPen(QPen(QColor("#ffffff"), 1.0))
            painter.setBrush(QBrush(INK("#1565c0")))
            for k, mid, _vertical in self._draggable_segments():
                painter.drawRect(QRectF(mid.x() - 3.5, mid.y() - 3.5, 7.0, 7.0))
            # 自由端点：空心圆手柄（拖动可移动线头）
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(INK("#1565c0"), 1.6))
            for _i, pt in self._free_endpoints():
                painter.drawEllipse(pt, 4.5, 4.5)

        # ---------- 跨页标记 ----------
        if self._cross_refs and self._pin_positions:
            ref = self._cross_refs[0]   # 有多个时只显示第一个
            label = f"→{ref.get('page_name', '')}"
            f6 = QFont()
            f6.setPointSizeF(7.0)
            painter.setFont(f6)
            # 在每个 pin position 旁画小矩形 + 文字；只在左端点旁画一次即可
            pos = self._pin_positions[0]
            # 找到端点出线方向（看 path 首段方向）
            side_dir = -1.0   # 默认画在左侧外面
            if len(self._points) >= 2:
                dx = self._points[1].x() - self._points[0].x()
                if abs(dx) > 0.01:
                    side_dir = -1.0 if dx > 0 else 1.0
            # 矩形 12×9，在端点外侧
            box_x = pos.x() + side_dir * 16.0
            box_y = pos.y() - 5
            box = QRectF(box_x, box_y, 12.0, 9.0)
            painter.setPen(QPen(INK("#1565c0"), 1.0))
            painter.setBrush(QBrush(INK("#ffffff")))
            painter.drawRect(box)
            # 箭头（三角指向外部）
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(INK("#1565c0")))
            tip_x = box.right() if side_dir < 0 else box.left()
            tip_y = box.center().y()
            tri = QPainterPath()
            if side_dir < 0:
                tri.moveTo(box.right(), box.top())
                tri.lineTo(tip_x + 4, tip_y)
                tri.lineTo(box.right(), box.bottom())
            else:
                tri.moveTo(box.left(), box.top())
                tri.lineTo(tip_x - 4, tip_y)
                tri.lineTo(box.left(), box.bottom())
            tri.closeSubpath()
            painter.drawPath(tri)
            # 文字（小字，画在矩形旁边）
            painter.setPen(QPen(INK("#1565c0")))
            text_x = box.right() + 4.0 if side_dir < 0 else box.left() - 120.0
            text_rect = QRectF(text_x, box_y - 1, 140, 12)
            align = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                     if side_dir < 0
                     else Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            painter.drawText(text_rect, align, label)

    # ---------- 折点拖动 / 整体平移 ----------
    def _snap(self, p):
        return QPointF(round(p.x() / GRID) * GRID, round(p.y() / GRID) * GRID)

    def _draggable_segments(self):
        """可拖中点的段列表 [(k, mid, vertical)]；贴引脚端点的段不允许拖。"""
        out = []
        pts = self._points
        pins = self._pin_positions
        for k in range(len(pts) - 1):
            p0, p1 = pts[k], pts[k + 1]
            if any(p0 == pin or p1 == pin for pin in pins):
                continue
            if abs(p1.x() - p0.x()) < 0.01 and abs(p1.y() - p0.y()) < 0.01:
                continue
            mid = QPointF((p0.x() + p1.x()) / 2, (p0.y() + p1.y()) / 2)
            out.append((k, mid, abs(p1.x() - p0.x()) < 0.01))
        return out

    def _segment_mid_at(self, pos, tol=7.0):
        """命中某段中点 → {"k": 段索引, "vertical": 是否垂直段}；否则 None。"""
        for k, mid, vertical in self._draggable_segments():
            if math.hypot(pos.x() - mid.x(), pos.y() - mid.y()) <= tol:
                return {"k": k, "vertical": vertical}
        return None

    def _free_endpoints(self):
        """可拖动的自由端点 [(polyline 索引, QPointF)]；贴引脚的端点除外。"""
        out = []
        pts = self._points
        if len(pts) < 2:
            return out
        pins = self._pin_positions
        for i in (0, len(pts) - 1):
            pt = pts[i]
            if any(pt == pin for pin in pins):
                continue
            out.append((i, pt))
        return out

    def _endpoint_at(self, pos, tol=7.0):
        for i, pt in self._free_endpoints():
            if math.hypot(pos.x() - pt.x(), pos.y() - pt.y()) <= tol:
                return i
        return None

    def _apply_endpoint_drag(self, pos):
        """拖动自由端点：吸附到网格；靠近其它导线端点/路径时直接吸上去（保证真正相连）。"""
        pt = QPointF(self._end_drag["x"], self._end_drag["y"])
        sp = self._snap(pos)
        scene = self.scene_ref
        end_snap = None
        if scene is not None:
            end_snap = scene._wire_end_snap_at(pos, exclude=self)
            if end_snap is not None:
                # 靠近另一根线的首/尾端 → 精确对齐到该端点（画蓝色捕捉方框）
                sp = QPointF(end_snap)
            else:
                for it in scene.items():
                    if it is self or not isinstance(it, WireItem) or len(it._points) < 2:
                        continue
                    c = it.nearest_on_path(pos)
                    if math.hypot(c.x() - pos.x(), c.y() - pos.y()) <= 8.0:
                        sp = c
                        break
            scene._end_snap = QPointF(end_snap) if end_snap is not None else None
        # 已生成的直线：首尾端点只允许沿该线轴向延长，不允许拉成折线
        if len(self._points) == 2:
            info = SchematicScene._straight_info(self._points)
            if info:
                _kind, _coord = info[0], info[1]
                if _kind == "h":
                    sp.setY(_coord)
                elif _kind == "v":
                    sp.setX(_coord)
        cand = []
        changed = False
        for wp in self.wire.get("points") or []:
            q = list(wp)
            if abs(wp[0] - pt.x()) < 0.6 and abs(wp[1] - pt.y()) < 0.6:
                q[0], q[1] = sp.x(), sp.y()
                changed = True
            cand.append(q)
        if changed and len(cand) >= 2:
            overlap = self._overlaps_with_others(self._candidate_path(cand))
            if overlap:
                if scene is not None:
                    scene.set_overlap_preview(overlap)
                return
            if scene is not None:
                scene.set_overlap_preview([])
            self.wire["points"] = cand
        self._end_drag["x"], self._end_drag["y"] = sp.x(), sp.y()
        self.refresh()

    def _cross_ref_pt(self):
        """跨接点标记的当前位置（已投影到导线路径上，保证永远贴在线束上）。"""
        if not self.wire.get("cross_ref"):
            return None
        pts = self._points
        if not pts:
            return None
        ref = None
        p = self.wire.get("cross_ref_pos")
        if p:
            try:
                ref = QPointF(float(p[0]), float(p[1]))
            except (TypeError, ValueError):
                ref = None
        if ref is None:
            ref = QPointF(pts[len(pts) // 2])
        return self.nearest_on_path(ref)

    def _sync_cross_marker(self):
        """同步跨接点标记：无名称则隐藏；有名称则投影到导线并跟随移动。"""
        name = str(self.wire.get("cross_ref") or "")
        if not name:
            if self._marker is not None:
                self._marker.setVisible(False)
            return
        anchor = self._cross_ref_pt()
        if anchor is None:
            return
        self.wire["cross_ref_pos"] = [round(anchor.x(), 1), round(anchor.y(), 1)]
        if self._marker is None:
            self._marker = CrossRefPointItem(self)
            self._marker.setZValue(2.0)
        self._marker.setPos(anchor)
        self._marker.sync_text()
        self._marker.setVisible(True)


    def nearest_on_path(self, pos):
        """返回折线上离 pos 最近的点（QPointF），用于把跨页标记吸附到线上。"""
        best = None
        bd = float("inf")
        pts = self._points
        for i in range(len(pts) - 1):
            p0, p1 = pts[i], pts[i + 1]
            dx, dy = p1.x() - p0.x(), p1.y() - p0.y()
            l2 = dx * dx + dy * dy
            t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((pos.x() - p0.x()) * dx
                                                       + (pos.y() - p0.y()) * dy) / l2))
            c = QPointF(p0.x() + t * dx, p0.y() + t * dy)
            d = (pos.x() - c.x()) ** 2 + (pos.y() - c.y()) ** 2
            if d < bd:
                bd = d
                best = c
        if best is None and pts:
            best = QPointF(pts[0])
        return best

    def segment_orientation_at(self, pos, tol=2.0):
        """判断 pos 落在导线哪条段上：返回 "h" 水平 / "v" 垂直 / None。

        用于端子放置时判断吸附点所在线段方向（垂直段可让端子对齐到同高引脚中心）。
        """
        best = None
        pts = self._points
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            dx, dy = b.x() - a.x(), b.y() - a.y()
            l2 = dx * dx + dy * dy
            if l2 <= 0.01:
                continue
            t = max(0.0, min(1.0, ((pos.x() - a.x()) * dx
                                   + (pos.y() - a.y()) * dy) / l2))
            cx, cy = a.x() + t * dx, a.y() + t * dy
            d = math.hypot(pos.x() - cx, pos.y() - cy)
            if d > tol:
                continue
            orient = "h" if abs(dy) <= 0.5 else "v"
            if best is None or d < best[0]:
                best = (d, orient)
        return best[1] if best else None

    def _apply_xr_drag(self, pos):
        """拖动跨页连接点标记：沿导线路径移动并吸附网格。"""
        c = self.nearest_on_path(pos)
        sp = self._snap(c)
        self.wire["cross_ref_pos"] = [sp.x(), sp.y()]
        self.refresh()

    # ---------- 线束（同网络相连导线） ----------
    def _connected_wires(self):
        """同一线束的导线集合（传递闭包，含自身），用于“线束性质”与查找识别。

        连接判定完全基于当前几何：端点重合、一根导线的端点落在另一根导线的路径上
        （T 型并线）、任一相交（十字交叉 / 共线重叠）、或跨接名称相同。
        注意：移动导线只移动被点中的那一根（多根需多选），本集合不再用于拖动。
        """
        scene = self.scene_ref
        if scene is None:
            return [self]
        wires = [it for it in scene.items()
                 if isinstance(it, WireItem) and len(it._points) >= 2]
        result = [self]
        seen = {id(self)}
        frontier = [self]
        while frontier:
            cur = frontier.pop()
            for it in wires:
                if id(it) in seen:
                    continue
                if self._wires_joined(cur, it):
                    result.append(it)
                    seen.add(id(it))
                    frontier.append(it)
        return result

    @staticmethod
    def _wires_joined(a, b):
        """两根导线是否属于同一线束：同一跨接名称 / 端点落在对方路径上 / 共线重叠。

        用户规则：只有一端真正搭在另一根线上（T 型、端点重合）或两线有共线重叠，
        才算同一根线；单纯十字交叉的两根线相互独立。也不能靠 net_id 之类的
        “历史连接”关系，否则导线移开后仍会被当成同一根。
        """
        ca = str(a.wire.get("cross_ref") or "").strip()
        cb = str(b.wire.get("cross_ref") or "").strip()
        if ca and ca == cb:
            return True
        a_pts, b_pts = a._points, b._points
        for pt in (a_pts[0], a_pts[-1]):
            if _dist_to_polyline(b_pts, pt) <= 3.0:
                return True
        for pt in (b_pts[0], b_pts[-1]):
            if _dist_to_polyline(a_pts, pt) <= 3.0:
                return True
        # 共线重叠 → 同一线束；单纯十字交叉不算（两边的线可独立选择、画跨接圆弧）
        return bool(_polyline_overlaps(a_pts, b_pts))

    def _covered_intervals(self, a, b):
        """a-b 段（轴对齐）被其它导线共线覆盖的区间列表 [(lo, hi)]。

        区间已裁剪到 a-b 段自身的范围，并按轴坐标排序、合并相邻区间。
        """
        vertical = abs(a.x() - b.x()) <= 0.6
        coord = a.x() if vertical else a.y()
        s0 = a.y() if vertical else a.x()
        s1 = b.y() if vertical else b.x()
        lo_seg, hi_seg = sorted((s0, s1))
        scene = self.scene_ref
        if scene is None:
            return []
        raw = []
        for it in scene.items():
            if not isinstance(it, WireItem) or it is self or len(it._points) < 2:
                continue
            hsegs, vsegs = it._collect_segments(it._points)
            for c, l, h in (vsegs if vertical else hsegs):
                if abs(c - coord) > 0.6:
                    continue
                lo, hi = (l, h) if l <= h else (h, l)
                lo, hi = max(lo, lo_seg), min(hi, hi_seg)
                if hi - lo > 0.8:
                    raw.append((lo, hi))
        raw.sort()
        merged = []
        for lo, hi in raw:
            if merged and lo <= merged[-1][1] + 0.8:
                merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
            else:
                merged.append((lo, hi))
        return merged

    def _trim_end(self, pts, tail=True):
        """去掉首/尾段与其它导线共线重叠的部分；返回是否有改动。

        L 型线接到另一根线上且末段压在它上面时，把末段裁掉，
        以相交部位作为新的起点/终点（不再保留重叠的尾巴）。
        """
        changed = False
        while len(pts) >= 2:
            a, b = (pts[-2], pts[-1]) if tail else (pts[1], pts[0])
            vertical = abs(a.x() - b.x()) <= 0.6
            s_a = a.y() if vertical else a.x()
            s_b = b.y() if vertical else b.x()
            hit = None
            for lo, hi in self._covered_intervals(a, b):
                if lo - 0.8 <= s_b <= hi + 0.8:
                    hit = (lo, hi)
                    break
            if hit is None:
                break
            lo, hi = hit
            # 新端点 = 覆盖区里靠近前一顶点的一端
            newv = lo if abs(s_a - lo) <= abs(s_a - hi) else hi
            if abs(newv - s_a) <= 1.0:
                # 整段都压在另一根线上 → 丢掉这段，端点回到相交处
                if tail:
                    pts.pop()
                else:
                    pts.pop(0)
                changed = True
                continue
            newpt = QPointF(a.x(), newv) if vertical else QPointF(newv, a.y())
            if tail:
                pts[-1] = newpt
            else:
                pts[0] = newpt
            changed = True
            break
        return changed

    def trim_overlaps(self):
        """画线后处理：首/尾段与其它导线共线重叠时，以相交部位作为新的起点/终点。

        L 型线连到另一根线上且末段与它重叠时，不再保留重叠的尾巴，
        而是变成从相交处出发的直线（或折线）。带引脚的导线同样适用：
        引脚位置固定不动，只裁掉压在别的导线上的自由段。
        """
        if len(self._points) < 2:
            return False
        pts = [QPointF(p) for p in self._points]
        changed = self._trim_end(pts, tail=True)
        rev = list(reversed(pts))
        if self._trim_end(rev, tail=True):
            pts = list(reversed(rev))
            changed = True
        if not changed or len(pts) < 2:
            return False

        # 端点被裁掉后若已不在引脚上 → 断开该端引脚引用：
        # 否则 refresh() 会把引脚坐标重新接回线头，被裁掉的尾巴又会长出来
        for k, idx in (("a", 0), ("b", -1)):
            ref = self.wire.get(k)
            if not isinstance(ref, dict) or not ref.get("el"):
                continue
            pe = self._pin_end(ref)
            if pe is None:
                continue
            end = pts[idx]
            if abs(end.x() - pe[0].x()) > 1.2 or abs(end.y() - pe[0].y()) > 1.2:
                self.wire[k] = None

        def _is_pin_pos(p):
            return any(abs(p.x() - q.x()) <= 0.8 and abs(p.y() - q.y()) <= 0.8
                       for q in self._pin_positions)

        # 与引脚重合的点不写入 points（引脚位置由 wire["a"]/["b"] 表示）
        keep = [p for p in pts if not _is_pin_pos(p)]
        if not keep:
            return False
        self.wire["points"] = [[round(p.x(), 1), round(p.y(), 1)] for p in keep]
        self.refresh()
        return True

    def _end_pos(self, k):
        """端点 k（"a"/"b"）的当前场景坐标（a 为首点，b 为尾点）。"""
        if len(self._points) < 2:
            return None
        return self._points[0] if k == "a" else self._points[-1]

    def _inherit_pins_from(self, other):
        """合并导线时，把对方端点的引脚引用接到自己对应位置的端点（保持电气连接）。"""
        changed = False
        for k in ("a", "b"):
            ref = other.wire.get(k)
            if not isinstance(ref, dict) or not ref.get("el"):
                continue
            pos = other._end_pos(k)
            if pos is None:
                continue
            for kk in ("a", "b"):
                if self.wire.get(kk):
                    continue
                p = self._end_pos(kk)
                if p is None:
                    continue
                if abs(p.x() - pos.x()) <= 1.2 and abs(p.y() - pos.y()) <= 1.2:
                    self.wire[kk] = dict(ref)
                    changed = True
                    break
        for key in ("cross_ref", "net_id"):
            if not self.wire.get(key) and other.wire.get(key):
                self.wire[key] = other.wire.get(key)
                changed = True
        # 线号/标注属性：本线缺失则沿用对方（同一线束共用线号，避免合并后标注丢失）
        for key in ("wire_designation", "annot_color", "annot_width"):
            if self.wire.get(key) in (None, "") and other.wire.get(key) not in (None, ""):
                self.wire[key] = other.wire.get(key)
                changed = True
        # 显式线标位置：合并后两段上的线标都要保留
        if isinstance(other.wire.get("annot_marks"), list):
            base = self.wire.get("annot_marks")
            marks = list(base) if isinstance(base, list) else []
            for m in other.wire["annot_marks"]:
                if m not in marks:
                    marks.append(list(m) if isinstance(m, (list, tuple)) else m)
            self.wire["annot_marks"] = marks
            changed = True
        return changed

    def _bind_pin_ref_at_end(self, ref):
        """把引脚引用接到与引脚位置重合的自由端点（裁剪/合并后恢复连接）。"""
        if not isinstance(ref, dict) or not ref.get("el"):
            return False
        pe = self._pin_end(ref)
        if pe is None or len(self._points) < 2:
            return False
        for k in ("a", "b"):
            if self.wire.get(k):
                continue
            p = self._end_pos(k)
            if (abs(p.x() - pe[0].x()) <= 1.2
                    and abs(p.y() - pe[0].y()) <= 1.2):
                self.wire[k] = dict(ref)
                self.refresh()
                return True
        return False

    def _candidate_path(self, raw_points):
        """候选点列（可能含斜线段）按直角规则展开成实际绘制折线（含首尾引脚）。

        拖动端点/折点时，斜线会被 ortho 自动补出拐点，若不按展开后的路径检查重叠，
        就会出现“看起来没重叠、落位后多出一段与别人平行的重叠线”的情况。
        """
        seq = []
        a = self._pin_end(self.wire.get("a"))
        b = self._pin_end(self.wire.get("b"))
        if a:
            seq.append(a[0])
        for p in raw_points or []:
            if isinstance(p, (list, tuple)):
                seq.append(QPointF(p[0], p[1]))
            else:
                seq.append(QPointF(p))
        if b:
            seq.append(b[0])
        return ortho_points(seq)

    def _overlaps_with_others(self, cand, exclude=None):
        """候选折线与场景内其它导线共线重叠的区间（红色点画线警告）。

        exclude：需要忽略的导线 id 集合（多选整体平移时，一起移动的线不算冲突）。
        """
        scene = self.scene_ref
        if scene is None or len(cand) < 2:
            return []
        out = []
        for it in scene.items():
            if (not isinstance(it, WireItem) or it is self
                    or len(it._points) < 2
                    or (exclude and id(it) in exclude)):
                continue
            out.extend(_polyline_overlaps(cand, it._points))
        return out

    def _pan_overlap(self, dx, dy):
        """线束平移到目标位置时，与线束外导线共线重叠的区间（红色点画线警告）。"""
        scene = self.scene_ref
        group = self._pan_group or [self]
        if scene is None or self._pan_saved_group is None:
            return []
        if abs(dx) < 0.01 and abs(dy) < 0.01:
            return []
        moved = {id(w) for w in group}
        out = []
        for w in group:
            saved = self._pan_saved_group.get(id(w))
            if saved is None:
                continue
            cand = [QPointF(p[0] + dx, p[1] + dy) for p in saved[0]]
            if len(cand) < 2:
                continue
            for it in scene.items():
                if (not isinstance(it, WireItem) or id(it) in moved
                        or len(it._points) < 2):
                    continue
                out.extend(_polyline_overlaps(cand, it._points))
        return out

    def _endpoint_snap_delta(self, saved_pts, dx, dy, tol=10.0):
        """整体平移时微调位移，使本线某个端点与其它导线的首/尾端精确重合。

        返回 (dx, dy, 命中的端点 QPointF 或 None)。saved_pts 为平移前的 wire["points"]。
        """
        scene = self.scene_ref
        if scene is None or len(saved_pts) < 2:
            return dx, dy, None
        best = None
        for it in scene.items():
            if not isinstance(it, WireItem) or it is self or len(it._points) < 2:
                continue
            for tp in (it._points[0], it._points[-1]):
                for ep in (saved_pts[0], saved_pts[-1]):
                    ex, ey = ep[0] + dx, ep[1] + dy
                    d = math.hypot(tp.x() - ex, tp.y() - ey)
                    if d <= tol and (best is None or d < best[0]):
                        best = (d, tp, ep[0], ep[1])
        if best is None:
            return dx, dy, None
        _d, tp, epx, epy = best
        return tp.x() - epx, tp.y() - epy, QPointF(tp)

    @staticmethod
    def _translate_saved(w, dx, dy, saved_pts, saved_xr):
        """按快照平移一根导线（含跨页标记）。"""
        w.wire["points"] = [[p[0] + dx, p[1] + dy] for p in saved_pts]
        if saved_xr:
            w.wire["cross_ref_pos"] = [saved_xr[0] + dx, saved_xr[1] + dy]
        w.refresh()

    def translate(self, dx, dy):
        """整体平移（含跨页标记），用于方向键微调 / 多选平移。

        位置固定的导线（wire["locked"]）不参与任何平移。
        """
        if self.wire.get("locked"):
            return
        pts = [list(p) for p in self.wire.get("points") or []]
        xr = self.wire.get("cross_ref_pos")
        self._translate_saved(self, dx, dy, pts, list(xr) if xr else None)

    def _apply_seg_drag(self, pos):
        """拖动段中点：段整体沿垂直方向平移（grid 吸附），两端顶点同步更新。

        目标位置与其它导线共线重叠时不允许落位，只在重叠处画红色点画线警告。
        """
        k = self._seg_drag["k"]
        vertical = self._seg_drag["vertical"]
        if k + 1 >= len(self._points):
            return
        p0, p1 = self._points[k], self._points[k + 1]
        sp = self._snap(pos)
        coord = sp.x() if vertical else sp.y()
        axis = 0 if vertical else 1
        cand = []
        changed = False
        for wp in self.wire.get("points") or []:
            q = list(wp)
            if ((abs(wp[0] - p0.x()) < 0.6 and abs(wp[1] - p0.y()) < 0.6)
                    or (abs(wp[0] - p1.x()) < 0.6 and abs(wp[1] - p1.y()) < 0.6)):
                q[axis] = coord
                changed = True
            cand.append(q)
        if changed and len(cand) >= 2:
            scene = self.scene_ref
            overlap = self._overlaps_with_others(self._candidate_path(cand))
            if overlap:
                if scene is not None:
                    scene.set_overlap_preview(overlap)
                return
            if scene is not None:
                scene.set_overlap_preview([])
            self.wire["points"] = cand
        self.refresh()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        scene = self.scene_ref
        if scene is None or scene.mode != "select":
            super().mousePressEvent(event)
            return
        pos = event.scenePos()
        # 0) 命中交叉点标记 → 只选中该交叉点（可右键改变圆弧方向），不进折点拖动
        cross = self.crossing_at(pos, 8.0)
        if cross is not None:
            scene.clearSelection()
            self.setSelected(True)
            self._sel_crossing = cross["key"]
            self.update()
            event.accept()
            return
        # Ctrl 点选：多选集合的加入/移出由 QGraphicsScene 处理（见基类），
        # 这里只吞掉事件，避免再启动拖动而把其他选中导线一起移走。
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.accept()
            return
        # 位置固定的导线：可选中，但禁止拖动折点/端点/线束
        if self.wire.get("locked"):
            scene.clearSelection()
            self.setSelected(True)
            event.accept()
            return
        # 1) 命中自由端点 → 端点拖动（折点（拐角）不提供拖动，只能拖线头与每段中点）
        ei = self._endpoint_at(pos, 7.0)
        if ei is not None:
            pt = self._points[ei]
            self._end_drag = {"k": ei, "x": pt.x(), "y": pt.y()}
            event.accept()
            scene.clearSelection()
            self.setSelected(True)
            return
        # 1.5) 命中段中点 → 分段拖动（整段沿垂直方向平移）
        seg = self._segment_mid_at(pos, 7.0)
        if seg is not None:
            self._seg_drag = seg
            event.accept()
            scene.clearSelection()
            self.setSelected(True)
            return
        # 2) 没命中折点，但 pos 在本线 path 附近 → 只移动当前这一根导线
        #    （多根一起移动请先用 Ctrl 多选，走 scene 的多选整体平移）
        if self._path.contains(pos) or _dist_to_polyline(self._points, pos) <= 6.0:
            group = [self]
            # 线束里只要有一根位置固定，整组都不能移动（只选中，不进入拖动）
            if any(w.wire.get("locked") for w in group):
                scene.clearSelection()
                self.setSelected(True)
                event.accept()
                return
            self._pan_press_pos = pos
            self._pan_group = group
            self._pan_saved_group = {
                id(w): ([list(p) for p in w.wire.get("points") or []],
                        list(w.wire.get("cross_ref_pos")) if w.wire.get("cross_ref_pos") else None)
                for w in group}
            event.accept()
            scene.clearSelection()
            self.setSelected(True)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._end_drag is not None:
            self._apply_endpoint_drag(event.scenePos())
            scene = self.scene_ref
            if scene is not None:
                scene.mark_dirty()
            event.accept()
            return
        if self._seg_drag is not None:
            self._apply_seg_drag(event.scenePos())
            scene = self.scene_ref
            if scene is not None:
                scene.mark_dirty()
            event.accept()
            return
        if self._pan_press_pos is not None and self._pan_saved_group is not None:
            pos = event.scenePos()
            delta_raw = pos - self._pan_press_pos
            # 线束整体平移也做 grid snap：把 delta 整体 round 到 grid
            dx = round(delta_raw.x() / GRID) * GRID
            dy = round(delta_raw.y() / GRID) * GRID
            scene = self.scene_ref
            # 本线端点平移到另一根线的首/尾端附近 → 微调平移量使两端精确重合
            saved_self = self._pan_saved_group.get(id(self))
            snap_pt = None
            if saved_self is not None:
                dx, dy, snap_pt = self._endpoint_snap_delta(saved_self[0], dx, dy)
            if scene is not None:
                scene._end_snap = snap_pt
            # 与其他导线共线重叠 → 不允许停在该位置，只在重叠处画红色点画线警告
            overlap = self._pan_overlap(dx, dy)
            if overlap:
                if scene is not None:
                    scene.set_overlap_preview(overlap)
                event.accept()
                return
            if scene is not None:
                scene.set_overlap_preview([])
            for w in self._pan_group:
                saved = self._pan_saved_group.get(id(w))
                if saved is None:
                    continue
                self._translate_saved(w, dx, dy, saved[0], saved[1])
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if (self._pan_press_pos is not None
                or self._seg_drag is not None or self._end_drag is not None):
            moved_group = list(self._pan_group or []) if self._pan_group else []
            self._pan_press_pos = None
            self._pan_saved_points = None
            self._pan_group = None
            self._pan_saved_group = None
            self._seg_drag = None
            self._end_drag = None
            scene = self.scene_ref
            if scene is not None:
                scene.set_overlap_preview([])
                scene._end_snap = None
                # 移动后：首/尾段压在其它导线上时把超出的部分裁掉（与画线时的处理一致）
                for w in moved_group:
                    try:
                        if w.scene() is scene and not w.wire.get("locked"):
                            w.trim_overlaps()
                    except Exception:
                        pass
                # 拖动结束后整理：拉直后的共线折点去掉、端点相接的线合并、穿越点拆成独立线
                try:
                    scene.normalize_junctions()
                except Exception:
                    pass
            event.accept()
            return
        super().mouseReleaseEvent(event)


class CrossRefPointItem(QGraphicsItem):
    """跨接点标记（空心圆 + 斜杠 + 名称）：独立可选、可框选、可删除。

    作为 WireItem 的子图元，位置始终吸附在导线路径上：拖动标记沿导线移动，
    导线整体平移 / 折点拖动后标记自动跟随（见 WireItem._sync_cross_marker）。
    """

    RADIUS = 5.5
    LABEL_H = 13.0

    def __init__(self, wire_item):
        super().__init__(wire_item)
        self.wire_item = wire_item
        self.wire = wire_item.wire
        self._name = str(self.wire.get("cross_ref") or "")
        self._press = None
        self._dragging = False
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(i18n.tr("跨接点：可拖动沿导线移动；Delete 删除；双击修改名称"))

    @property
    def name(self):
        return self._name

    def sync_text(self):
        name = str(self.wire.get("cross_ref") or "")
        if name != self._name:
            self._name = name
            self.prepareGeometryChange()
        self.update()

    def _label_rect(self):
        f = QFont()
        f.setPointSizeF(7.0)
        tw = QFontMetricsF(f).horizontalAdvance(self._name or "") + 8
        return QRectF(self.RADIUS + 1, -20.0, tw, self.LABEL_H)

    def boundingRect(self):
        r = self.RADIUS + 3
        return QRectF(-r, -r, 2 * r, 2 * r).united(self._label_rect()).adjusted(-2, -2, 2, 2)

    def shape(self):
        path = QPainterPath()
        path.addEllipse(QPointF(0, 0), self.RADIUS + 2, self.RADIUS + 2)
        if self._name:
            path.addRect(self._label_rect())
        return path

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self.RADIUS
        if self.isSelected():
            painter.setPen(QPen(INK("#1565c0"), 1.2, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(0, 0), r + 3.5, r + 3.5)
        pen = QPen(INK("#212121"), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(0, 0), r, r)
        d = (r + 2.5) * 0.7071
        painter.drawLine(QPointF(-d, d), QPointF(d, -d))
        if self._name:
            f = QFont()
            f.setPointSizeF(7.0)
            painter.setFont(f)
            box = self._label_rect()
            painter.setPen(QPen(QColor("#d84315"), 1.0))
            painter.setBrush(QBrush(INK("#fff3e0")))
            painter.drawRect(box)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, self._name)

    # ---------- 拖动：沿导线移动 ----------
    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        scene = self.scene()
        if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier) and scene is not None:
            scene.clearSelection()
        self.setSelected(True)
        self._press = event.scenePos()
        self._dragging = False
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        event.accept()

    def mouseMoveEvent(self, event):
        if self._press is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if not self._dragging and (event.scenePos() - self._press).manhattanLength() < 3:
            return
        self._dragging = True
        self.wire_item._apply_xr_drag(event.scenePos())
        scene = self.scene()
        if scene is not None:
            scene.mark_dirty()
        event.accept()

    def mouseReleaseEvent(self, event):
        self._press = None
        self._dragging = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        event.accept()


class CrossBlockItem(QGraphicsItem):
    """跨接块：虚线包围的矩形方块，含 N 个跨接点。

    不同图纸页面中同名的跨接块，其对应序号的跨接点自动合并为同一网络；
    每个点位还可单独设置跨接名称（同自定义名的点位跨页连通）。
    点位沿块底缘横向排布，点距可调；拖动右下角手柄可调整方块大小。
    双击方块可设置名称、跨接点位数与尺寸。
    """

    MARGIN = 14.0          # 点位距块左右边缘的留白
    HANDLE = 9.0           # 右下角调整大小手柄边长

    def __init__(self, element, scene_ref=None):
        super().__init__()
        self.element = element
        self.scene_ref = scene_ref
        self.element.setdefault("type", "cross_block")
        self.element.setdefault("uid", uuid.uuid4().hex)
        self.element.setdefault("name", "跨接块")
        self.element.setdefault("w", 100.0)
        self.element.setdefault("h", 60.0)
        self.element.setdefault("points", 2)
        self.element.setdefault("spacing", 40.0)   # 点位横向间距
        self._resizing = False
        self._hide_labels = False      # 图形化文字位置编辑器里隐藏内置文字，避免重影
        self._hide_all_text = False    # 图形化编辑器预览：名称/说明/点位文字全部隐藏
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.setCacheMode(QGraphicsItem.CacheMode.NoCache)
        # 置于导线之上：点位名称/说明文字不会被经过的导线盖住
        self.setZValue(1.2)
        self.setPos(element.get("x", 0), element.get("y", 0))

    # ---------- 几何 ----------
    @property
    def w(self):
        """块宽度：不小于容纳全部横向点位所需的最小宽度。"""
        return max(float(self.element.get("w", 100.0)), self.min_width())

    @property
    def h(self):
        return float(self.element.get("h", 60.0))

    @property
    def spacing(self):
        return float(self.element.get("spacing", 40.0))

    def min_width(self):
        n = max(1, int(self.element.get("points", 2) or 2))
        return self.MARGIN * 2 + (n - 1) * self.spacing

    @property
    def block_name(self):
        return self.element.get("name") or i18n.tr("跨接块")

    def pin_refs(self):
        """每点自定义跨接名称 {\"P1\": \"24V+\", ...}（未设置名称的点不在其中）。"""
        refs = self.element.get("pin_refs")
        return refs if isinstance(refs, dict) else {}

    def boundingRect(self):
        m = 16.0
        rect = QRectF(-self.w / 2 - m, -self.h / 2 - m, self.w + 2 * m, self.h + 2 * m + 12)
        # 文字位置可调（label_offsets），包围盒需覆盖拖动后的标签
        for i in range(max(1, int(self.element.get("points", 2) or 2))):
            rect = rect.united(self.label_rect(i))
        rect = rect.united(self.name_rect()).united(self.spec_rect())
        return rect.adjusted(-2, -2, 2, 2)

    def label_offsets(self):
        """每段文字相对默认位置的偏移 {"P1": [dx, dy], "name": [...], "spec": [...]}。"""
        offs = self.element.get("label_offsets")
        return offs if isinstance(offs, dict) else {}

    def _offset_for(self, key):
        off = self.label_offsets().get(key) or [0, 0]
        try:
            return float(off[0]), float(off[1])
        except (TypeError, ValueError, IndexError):
            return 0.0, 0.0

    @property
    def pin_radius(self):
        """跨接点圆点半径（每个块可单独调整）。"""
        try:
            return max(1.5, min(14.0, float(self.element.get("pin_radius") or 3.5)))
        except (TypeError, ValueError):
            return 3.5

    def _scene_pin_color(self, key, fallback):
        scene = self.scene_ref or self.scene()
        return getattr(scene, key, fallback) or fallback

    def pin_color_unconnected(self):
        """未连接点位颜色：块内自定义优先，否则取“设置”里的端子点默认颜色。"""
        return INK(self.element.get("pin_color")
                   or self._scene_pin_color("pin_color_default", "#d32f2f"))

    def pin_color_connected(self):
        """已连接点位颜色：块内自定义优先，否则取“设置”里的端子点已连接颜色。"""
        return INK(self.element.get("pin_color_connected")
                   or self._scene_pin_color("pin_color_connected", "#2e7d32"))

    def hidden_labels(self):
        v = self.element.get("hide_point_labels")
        return set(str(k) for k in v) if isinstance(v, (list, tuple, set)) else set()

    def spec_text(self):
        """说明文字：未设置时用默认“N 点 · 间距X”；显式设为空串表示删除该文字。"""
        if "spec_text" in self.element:
            return str(self.element.get("spec_text") or "")
        return i18n.trf("{n} 点 · 间距{spacing:.0f}",
                        n=int(self.element.get('points', 2) or 2), spacing=self.spacing)

    def show_name(self):
        return self.element.get("show_name", True) is not False

    def label_text(self, i):
        refs = self.pin_refs()
        return refs.get(f"P{i + 1}") or f"P{i + 1}"

    def label_rect(self, i):
        """第 i 个跨接点文字的局部矩形（相对于块中心；默认在点位下方居中）。"""
        pts = self.point_local_positions()
        if not pts:
            return QRectF()
        pt = pts[min(i, len(pts) - 1)]
        dx, dy = self._offset_for(f"P{i + 1}")
        f = QFont()
        f.setPointSizeF(7.5)
        tw = max(32.0, QFontMetricsF(f).horizontalAdvance(self.label_text(i)) + 6)
        return QRectF(pt.x() - tw / 2 + dx, self.h / 2 + 2 + dy, tw, 13.0)

    def name_rect(self):
        """块名称文字的局部矩形（默认块内上部居中，可调）。"""
        dx, dy = self._offset_for("name")
        w, h = self.w, self.h
        return QRectF(-w / 2 + 4 + dx, -h / 2 + 2 + dy, w - 8, h - 14)

    def spec_rect(self):
        """“N 点 · 间距”说明文字的局部矩形（默认左下角内侧，可调）。"""
        dx, dy = self._offset_for("spec")
        w, h = self.w, self.h
        return QRectF(-w / 2 + 3 + dx, h / 2 - 15 + dy, 90, 13)

    def point_local_positions(self):
        """N 个跨接点沿底缘横向排布，返回局部坐标列表。"""
        n = max(1, int(self.element.get("points", 2) or 2))
        w = self.w
        out = []
        for i in range(n):
            x = -w / 2 + self.MARGIN + i * self.spacing
            x = round(x / GRID) * GRID      # 点位必须落在网格上（块的场景位置本身已吸附）
            out.append(QPointF(x, self.h / 2))
        return out

    # ---------- 引脚（连线用，与 DeviceItem 同协议） ----------
    def pin_points(self):
        """返回 [(key, 场景坐标, 出线方向)]；key 为 "P1"/"P2"/…，点位在底缘向下出线。"""
        out = []
        for i, pt in enumerate(self.point_local_positions()):
            out.append((f"P{i + 1}", self.mapToScene(pt), 1))
        return out

    def pin_scene_pos(self, key):
        for k, sp, d in self.pin_points():
            if k == key:
                return sp, d
        return None

    def pin_at(self, scene_pos, tol=12.0):
        """命中测试：返回 {'item','key','pos','dir'} 或 None。"""
        best = None
        for key, sp, d in self.pin_points():
            dist = math.hypot(sp.x() - scene_pos.x(), sp.y() - scene_pos.y())
            if dist <= tol and (best is None or dist < best[0]):
                best = (dist, key, sp, d)
        if best:
            return {"item": self, "key": best[1], "pos": best[2], "dir": best[3]}
        return None

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = self._clamp_to_frame(value)
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.element["x"] = self.pos().x()
            self.element["y"] = self.pos().y()
            if self.scene_ref is not None:
                self.scene_ref.mark_dirty()
                self.scene_ref._device_moved(self.element.get("uid"))
        return super().itemChange(change, value)

    # ---------- 大小调整（右下角手柄） ----------
    def _on_handle(self, pos):
        """pos 为局部坐标；判断是否命中右下角手柄。"""
        hw = self.HANDLE
        return (abs(pos.x() - self.w / 2) <= hw / 2 + 2
                and abs(pos.y() - self.h / 2) <= hw / 2 + 2)

    def hoverMoveEvent(self, event):
        self.setCursor(Qt.CursorShape.SizeFDiagCursor if self._on_handle(event.pos())
                       else Qt.CursorShape.ArrowCursor)
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._on_handle(event.pos()):
            self._resizing = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resizing:
            p = event.scenePos()
            # 以块中心为参考计算新宽高（块中心固定，只改 w/h），并吸附网格
            center = self.scenePos()
            new_w = max(self.min_width(), round((p.x() - center.x()) * 2 / GRID) * GRID)
            new_h = max(30.0, round((p.y() - center.y()) * 2 / GRID) * GRID)
            if new_w != float(self.element.get("w", 0)) or new_h != float(self.element.get("h", 0)):
                self.prepareGeometryChange()
                self.element["w"] = new_w
                self.element["h"] = new_h
                if self.scene_ref is not None:
                    self.scene_ref.mark_dirty()
                    self.scene_ref._device_moved(self.element.get("uid"))
                self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._resizing:
            self._resizing = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _clamp_to_frame(self, value):
        """网格捕捉 + 限制在图框内。"""
        x = round(value.x() / GRID) * GRID
        y = round(value.y() / GRID) * GRID
        scene = self.scene_ref
        inner = scene.frame_inner if scene else None
        if inner is not None:
            x = max(inner.left() + self.w / 2 + 4, min(x, inner.right() - self.w / 2 - 4))
            y = max(inner.top() + self.h / 2 + 4, min(y, inner.bottom() - self.h / 2 - 4))
        return QPointF(x, y)

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.w, self.h
        rect = QRectF(-w / 2, -h / 2, w, h)
        # 背景颜色可由用户修改（element["bg_color"]）；未设置时用默认半透明紫底
        bg = str(self.element.get("bg_color") or "")
        if bg:
            bgc = QColor(bg)
            brush = QBrush(INK(bgc))
            border = bgc.darker(150)
            lum = 0.299 * bgc.red() + 0.587 * bgc.green() + 0.114 * bgc.blue()
            text_col = "#ffffff" if lum < 140 else "#212121"
        else:
            brush = QBrush(QColor(106, 27, 154, 20))
            border = QColor("#6a1b9a")
            text_col = "#4a148c"
        # 虚线包围的方块
        painter.setPen(QPen(INK(border), 1.8, Qt.PenStyle.DashLine))
        painter.setBrush(brush)
        painter.drawRect(rect)
        # 名称（上移避开底部点位行；位置可调）
        if not self._hide_all_text and self.show_name():
            f = QFont()
            f.setPointSizeF(8.5)
            f.setBold(True)
            painter.setFont(f)
            painter.setPen(QPen(INK(text_col)))
            painter.drawText(self.name_rect(),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                             self.block_name)
        # 跨接点圆点（底缘横排）+ 序号/自定义名称标注在块下方（位置可调）
        f2 = QFont()
        f2.setPointSizeF(7.5)
        painter.setFont(f2)
        scene = self.scene_ref or self.scene()
        connected = set()
        if scene is not None and hasattr(scene, "connected_pin_refs"):
            try:
                connected = scene.connected_pin_refs()
            except Exception:
                connected = set()
        uid = self.element.get("uid")
        refs = self.pin_refs()
        hidden = self.hidden_labels()
        radius = self.pin_radius
        dot_unconn = self.pin_color_unconnected()
        dot_conn = self.pin_color_connected()
        for i, pt in enumerate(self.point_local_positions()):
            key = f"P{i + 1}"
            is_conn = (uid is not None and (uid, key) in connected) or bool(refs.get(key))
            dot_color = dot_conn if is_conn else dot_unconn
            painter.setBrush(QBrush(dot_color))
            painter.setPen(QPen(dot_color.darker(140), 1.2))
            painter.drawEllipse(pt, radius, radius)
            if self._hide_labels or self._hide_all_text or key in hidden:
                continue
            text = self.label_text(i)
            if not text:
                continue
            # 文字衬底：导线从点位引出时不会把点位名称盖住
            halo = INK("#ffffff")
            halo.setAlpha(235)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(halo))
            painter.drawRect(self.label_rect(i).adjusted(-1, -1, 1, 1))
            painter.setPen(QPen(INK(text_col)))
            painter.drawText(self.label_rect(i),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                             text)
        # 点位数小标注（左下角内侧；位置可调；文字内容可自定义/删除）
        spec = self.spec_text()
        if not self._hide_all_text and spec:
            painter.setPen(QPen(INK(text_col)))
            painter.drawText(self.spec_rect(),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             spec)
        # 右下角调整大小手柄
        painter.setPen(QPen(INK(border), 1.0))
        painter.setBrush(QBrush(INK("#b39ddb")))
        painter.drawRect(QRectF(w / 2 - self.HANDLE, h / 2 - self.HANDLE,
                                self.HANDLE, self.HANDLE))
        # 选中框
        if self.isSelected():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(INK("#1565c0"), 1.8, Qt.PenStyle.DashLine))
            painter.drawRect(rect.adjusted(-5, -5, 5, 5))


class TextNoteItem(QGraphicsTextItem):
    """图纸文字备注：支持多行文字，可拖动、可选中，双击编辑内容与样式
    （字体/颜色/大小/旋转），随页面元素保存。"""

    DEFAULT_SIZE = 10.0

    def __init__(self, element, scene_ref=None):
        super().__init__()
        self.element = element
        self.scene_ref = scene_ref
        self.element.setdefault("type", "text_note")
        self.element.setdefault("uid", uuid.uuid4().hex)
        self.document().setDocumentMargin(2)
        self.setTextWidth(-1)      # 不自动折行：行宽由用户输入的多行内容决定
        self.setPlainText(str(element.get("text") or "备注"))
        self.element.setdefault("text", self.toPlainText())
        self.element.setdefault("size", self.DEFAULT_SIZE)
        self.element.setdefault("font", "")
        self.element.setdefault("color", "#212121")
        self.element.setdefault("rotation", 0.0)
        self._apply_style()
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setZValue(2.0)
        self.setToolTip(i18n.tr("文字备注：拖动调整位置，双击修改内容与样式（支持多行）"))
        self.setPos(float(self.element.get("x", 0) or 0),
                    float(self.element.get("y", 0) or 0))

    def _apply_style(self):
        """按 element 里的 size / font / color / rotation 同步显示（保存后重载一致）。"""
        self._size = float(self.element.get("size") or self.DEFAULT_SIZE)
        f = QFont(str(self.element.get("font") or ""))
        f.setPointSizeF(self._size)
        self.setFont(f)
        self.setDefaultTextColor(INK(self.element.get("color") or "#212121"))
        self.setRotation(float(self.element.get("rotation") or 0.0))

    def set_text(self, text):
        self.element["text"] = str(text)
        self.setPlainText(str(text))
        self.update()

    def set_style(self, font="", color="", size=None, rotation=None):
        """设置字体/颜色/大小/旋转并写回 element（空字符串表示不变）。"""
        if font:
            self.element["font"] = str(font)
        if color:
            self.element["color"] = str(color)
        if size is not None:
            self.element["size"] = float(size)
        if rotation is not None:
            self.element["rotation"] = float(rotation) % 360.0
        self._apply_style()
        self.update()

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            x = round(value.x() / GRID) * GRID
            y = round(value.y() / GRID) * GRID
            scene = self.scene_ref
            inner = getattr(scene, "frame_inner", None)
            if inner is not None:
                br = self.boundingRect()
                if br.width() < inner.width():
                    x = max(inner.left() + 2, min(x, inner.right() - br.width() - 2))
                if br.height() < inner.height():
                    y = max(inner.top() + 2, min(y, inner.bottom() - br.height() - 2))
            value = QPointF(x, y)
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.element["x"] = self.pos().x()
            self.element["y"] = self.pos().y()
            if self.scene_ref is not None:
                self.scene_ref.mark_dirty()
        return super().itemChange(change, value)


class ShapeItem(QGraphicsItem):
    """矩形 / 椭圆图形（主操作页面绘图工具）：随页面元素保存，可拖动、选中、删除。

    element: {type:"shape", kind:"rect"|"ellipse", x, y, w, h,
              line_color, fill_color, line_type, line_width}
    空 fill_color 表示不填充（只画轮廓）。选中后右下角手柄可拖拽调大小，
    调节方式与图形化点位编辑器一致；双击 / 右键设置填充。
    """

    HANDLE = 9.0   # 右下角缩放手柄边长

    def __init__(self, element, scene_ref=None):
        super().__init__()
        self.element = element
        self.scene_ref = scene_ref
        element.setdefault("type", "shape")
        element.setdefault("kind", "rect")
        element.setdefault("uid", uuid.uuid4().hex)
        element.setdefault("w", 100.0)
        element.setdefault("h", 60.0)
        element.setdefault("line_color", "#212121")
        element.setdefault("fill_color", "")
        element.setdefault("line_type", "solid")
        element.setdefault("line_width", 1.6)
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setZValue(1.0)
        self.setAcceptHoverEvents(True)
        self._resizing = False
        self._resize_base = None   # Shift 等比缩放的初始宽高
        self.setPos(float(element.get("x", 0) or 0), float(element.get("y", 0) or 0))
        self.setToolTip(i18n.tr("矩形 / 椭圆：拖动移动，右下角手柄调大小，双击设置填充，Delete 删除"))

    @property
    def kind(self):
        return str(self.element.get("kind") or "rect")

    def _rect(self):
        try:
            w = max(4.0, float(self.element.get("w") or 0))
            h = max(4.0, float(self.element.get("h") or 0))
        except (TypeError, ValueError):
            w, h = 4.0, 4.0
        return QRectF(0.0, 0.0, w, h)

    def _line_width(self):
        try:
            return float(self.element.get("line_width") or 1.6)
        except (TypeError, ValueError):
            return 1.6

    def boundingRect(self):
        m = 2.0 + self._line_width()
        return self._rect().adjusted(-m, -m, m + self.HANDLE, m + self.HANDLE)

    def shape(self):
        """点击命中区域：图形本体（椭圆内部同样可选中）。"""
        path = QPainterPath()
        if self.kind == "ellipse":
            path.addEllipse(self._rect())
        else:
            path.addRect(self._rect())
        return path

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self._rect()
        width = self._line_width()
        pen = QPen(INK(self.element.get("line_color") or "#212121"), width)
        pen.setStyle(_LINE_TYPE_MAP.get(str(self.element.get("line_type") or "solid"),
                                        Qt.PenStyle.SolidLine))
        painter.setPen(pen)
        fill = str(self.element.get("fill_color") or "")
        painter.setBrush(QBrush(INK(fill)) if fill else Qt.BrushStyle.NoBrush)
        if self.kind == "ellipse":
            painter.drawEllipse(r)
        else:
            painter.drawRect(r)
        if self.isSelected():
            # 选中提示 + 右下角缩放手柄（与图形化点位编辑器一致）
            painter.setPen(QPen(QColor("#1e88e5"), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(r.adjusted(-2, -2, 2, 2))
            painter.setPen(QPen(QColor("#1e88e5"), 1))
            painter.setBrush(QBrush(QColor("#1e88e5")))
            painter.drawRect(QRectF(r.right() - self.HANDLE / 2, r.bottom() - self.HANDLE / 2,
                                    self.HANDLE, self.HANDLE))

    def _handle_at(self, pos):
        r = self._rect()
        return (abs(pos.x() - r.right()) <= self.HANDLE
                and abs(pos.y() - r.bottom()) <= self.HANDLE)

    def hoverMoveEvent(self, event):
        self.setCursor(Qt.CursorShape.SizeFDiagCursor if self._handle_at(event.pos())
                       else Qt.CursorShape.ArrowCursor)
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.isSelected() and self._handle_at(event.pos())):
            self._resizing = True
            self._resize_base = (max(GRID, float(self.element.get("w") or GRID)),
                                 max(GRID, float(self.element.get("h") or GRID)))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resizing:
            lp = self.mapFromScene(event.scenePos())
            w = max(GRID, round(lp.x() / GRID) * GRID)
            h = max(GRID, round(lp.y() / GRID) * GRID)
            if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                    and self._resize_base is not None):
                bw, bh = self._resize_base
                scale = max(w / bw, h / bh)
                w = max(GRID, round(bw * scale / GRID) * GRID)
                h = max(GRID, round(bh * scale / GRID) * GRID)
            if w != self.element.get("w") or h != self.element.get("h"):
                self.prepareGeometryChange()
                self.element["w"] = w
                self.element["h"] = h
                if self.scene_ref is not None:
                    self.scene_ref.mark_dirty()
                self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._resizing:
            self._resizing = False
            self._resize_base = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if (self.scene_ref is not None
                and getattr(self.scene_ref, "shape_edit", None) is not None):
            self.scene_ref.shape_edit.emit(self)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event):
        if (self.scene_ref is not None
                and getattr(self.scene_ref, "shape_context", None) is not None):
            self.scene_ref.shape_context.emit(self, event.screenPos())
            event.accept()
            return
        super().contextMenuEvent(event)

    def set_line_type(self, line_type):
        self.element["line_type"] = line_type
        self.update()

    def set_fill_color(self, color):
        self.element["fill_color"] = color or ""
        if self.scene_ref is not None:
            self.scene_ref.mark_dirty()
        self.update()

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = QPointF(round(value.x() / GRID) * GRID,
                            round(value.y() / GRID) * GRID)
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.element["x"] = self.pos().x()
            self.element["y"] = self.pos().y()
            if self.scene_ref is not None:
                self.scene_ref.mark_dirty()
        return super().itemChange(change, value)


class ImageItem(QGraphicsItem):
    """图片素材图形项（从图片素材库拖入图纸）：可拖动、选中，右下角手柄调大小。

    element: {type:"image", uid, asset_id, x, y, w, h}
    原图保留在 _orig_pm，按当前宽高重新缩放（调节方式与图形化点位编辑器一致）。
    """

    HANDLE = 9.0   # 右下角缩放手柄边长

    def __init__(self, element, pixmap, scene_ref=None):
        super().__init__()
        self.element = element
        self.scene_ref = scene_ref
        self._orig_pm = QPixmap(pixmap)
        element.setdefault("type", "image")
        element.setdefault("uid", uuid.uuid4().hex)
        try:
            w = float(element.get("w") or 0)
            h = float(element.get("h") or 0)
        except (TypeError, ValueError):
            w, h = 0.0, 0.0
        if w <= 0 or h <= 0:
            w = max(GRID, float(self._orig_pm.width() or 40))
            h = max(GRID, float(self._orig_pm.height() or 40))
        element["w"], element["h"] = w, h
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setZValue(0.5)
        self.setAcceptHoverEvents(True)
        self._resizing = False
        self._resize_base = None   # Shift 等比缩放的初始宽高
        self._pm = QPixmap()
        self._rescale()
        self.setPos(float(element.get("x", 0) or 0), float(element.get("y", 0) or 0))
        self.setToolTip(i18n.tr("图片素材：拖动移动，右下角手柄调大小，Delete 删除"))

    def _rect(self):
        try:
            w = max(8.0, float(self.element.get("w") or 0))
            h = max(8.0, float(self.element.get("h") or 0))
        except (TypeError, ValueError):
            w, h = 8.0, 8.0
        return QRectF(0.0, 0.0, w, h)

    def _rescale(self):
        """按当前宽高重新缩放图片（始终基于原图，避免反复缩放失真）。"""
        r = self._rect()
        if self._orig_pm.isNull():
            self._pm = QPixmap()
            return
        self._pm = self._orig_pm.scaled(int(round(r.width())), int(round(r.height())),
                                        Qt.AspectRatioMode.IgnoreAspectRatio,
                                        Qt.TransformationMode.SmoothTransformation)

    def boundingRect(self):
        return self._rect().adjusted(-1.0, -1.0, self.HANDLE + 1.0, self.HANDLE + 1.0)

    def paint(self, painter, option, widget=None):
        r = self._rect()
        if not self._pm.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(r, self._pm, QRectF(self._pm.rect()))
        if self.isSelected():
            painter.setPen(QPen(QColor("#1e88e5"), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(r.adjusted(-1, -1, 1, 1))
            painter.setPen(QPen(QColor("#1e88e5"), 1))
            painter.setBrush(QBrush(QColor("#1e88e5")))
            painter.drawRect(QRectF(r.right() - self.HANDLE / 2, r.bottom() - self.HANDLE / 2,
                                    self.HANDLE, self.HANDLE))

    def _handle_at(self, pos):
        r = self._rect()
        return (abs(pos.x() - r.right()) <= self.HANDLE
                and abs(pos.y() - r.bottom()) <= self.HANDLE)

    def hoverMoveEvent(self, event):
        self.setCursor(Qt.CursorShape.SizeFDiagCursor if self._handle_at(event.pos())
                       else Qt.CursorShape.ArrowCursor)
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.isSelected() and self._handle_at(event.pos())):
            self._resizing = True
            r = self._rect()
            self._resize_base = (max(8.0, r.width()), max(8.0, r.height()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resizing:
            lp = self.mapFromScene(event.scenePos())
            w = max(8.0, lp.x())
            h = max(8.0, lp.y())
            if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                    and self._resize_base is not None):
                bw, bh = self._resize_base
                ratio = bh / bw if bw else 1.0
                w = max(8.0, max(w, h / ratio) if ratio else w)
                h = w * ratio
            if w != self.element.get("w") or h != self.element.get("h"):
                self.prepareGeometryChange()
                self.element["w"] = round(w, 1)
                self.element["h"] = round(h, 1)
                self._rescale()
                if self.scene_ref is not None:
                    self.scene_ref.mark_dirty()
                self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._resizing:
            self._resizing = False
            self._resize_base = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def reload_pixmap(self, pixmap):
        """图片素材内容被编辑后：替换原图并按当前宽高重绘。"""
        if pixmap is None or pixmap.isNull():
            return
        self._orig_pm = QPixmap(pixmap)
        self._rescale()
        self.update()

    def reset_default_size(self):
        """恢复默认尺寸：最长边不超过 160px（与拖入图纸时的默认一致）。"""
        w0 = float(self._orig_pm.width() or 1)
        h0 = float(self._orig_pm.height() or 1)
        scale = min(1.0, 160.0 / max(w0, h0))
        w = max(GRID, round(w0 * scale / GRID) * GRID)
        h = max(GRID, round(h0 * scale / GRID) * GRID)
        self.prepareGeometryChange()
        self.element["w"] = w
        self.element["h"] = h
        self._rescale()
        if self.scene_ref is not None:
            self.scene_ref.mark_dirty()
        self.update()

    def contextMenuEvent(self, event):
        if (self.scene_ref is not None
                and getattr(self.scene_ref, "image_context", None) is not None):
            self.scene_ref.image_context.emit(self, event.screenPos())
            event.accept()
            return
        super().contextMenuEvent(event)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = QPointF(round(value.x() / GRID) * GRID,
                            round(value.y() / GRID) * GRID)
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.element["x"] = self.pos().x()
            self.element["y"] = self.pos().y()
            if self.scene_ref is not None:
                self.scene_ref.mark_dirty()
        return super().itemChange(change, value)


class SchematicScene(QGraphicsScene):
    page_changed = Signal()
    wire_double_clicked = Signal(object)   # 双击导线 → 打开属性对话框
    cross_ref_clicked = Signal(object, object)  # 跨接模式点击导线 → (wire_item, scene_pos)
    cross_block_edit = Signal(object)      # 新建/双击跨接块 → 打开编辑对话框
    cross_point_edit = Signal(object)      # 双击跨接点标记 → 修改名称/删除
    text_note_edit = Signal(object)        # 新建/双击文字备注 → 打开编辑对话框
    shape_edit = Signal(object)            # 双击矩形/椭圆 → 打开填充设置
    shape_context = Signal(object, object) # 右键矩形/椭圆 → (图形项, 屏幕坐标)
    image_context = Signal(object, object) # 右键图片素材 → (图片项, 屏幕坐标)
    wire_found = Signal(object)            # 查找模式点击导线 → 在图纸导航中列出全部位置
    wire_annotate_requested = Signal(object, object)  # 线号标注：导线项 + 点击/线标场景坐标
    terminal_point_requested = Signal(object)  # 端子排放置模式点击图纸 → 放置下一个端子点位
    mode_changed = Signal(str)             # 模式切换 → "select" / "place" / "line" / "crossref" / "crossblock" / "find"
    elements_changed = Signal()            # 元件结构变化（放置/删除/撤销）→ 元件列表立即刷新
    divider_double_clicked = Signal(dict)  # 双击柜内/柜外分界线 → 打开编辑对话框

    def __init__(self, parent=None, db=None):
        super().__init__(parent)
        self.db = db
        self.pending_device = None
        self.pending_part = None
        self.pending_pins = None
        self._loading = False
        self.page_name = ""
        self.page_id = None           # 当前页面 id（主窗口注入）
        self.mode = "select"       # "select" / "place" / "line"
        # 画线状态：
        # _line_start: 起点 dict（引脚命中 dict，或 {"pos": QPointF, "free": True}）
        self._line_start = None
        self._line_pts = []        # 中途折点（场景坐标）
        self._line_hover = None    # 当前悬停命中的引脚
        self._line_on_wire = None  # 当前悬停命中的已有导线（点击 = 并线）
        self._mouse_pos = QPointF()
        self._terminal_hint = ""
        # 矩形 / 椭圆工具：拖拽起点与当前点（场景坐标），松手生成图形
        self._shape_start = None
        self._shape_end = None
        # 默认导线属性（由顶部工具栏设置，新建导线时沿用）
        self.default_wire = dict(WIRE_DEFAULTS)
        self.net_ensure = None    # 回调 () -> net_id，由主窗口注入（内部网络分组）
        self.net_cross_refs_callback = None   # 回调 net_id -> [{page_id, page_name, ...}]
        self.cross_nets_changed = None        # 回调 ()，删除/修改跨接点后重算跨接网络
        self.undo_callback = None          # 回调 rec_dict，由主窗口注入，用于 push undo
        # 选择/绘图模式按下时的页面快照：松开后若内容有变化，整页快照入撤销栈
        # （统一覆盖拖动、旋转、删除、新建图形等所有画图指令）
        self._mouse_snap_before = None
        # 点位颜色 / 查找减淡：由主窗口按设置注入
        self.pin_color_default = "#d32f2f"      # 端子点默认颜色（未连接）
        self.pin_color_connected = "#2e7d32"    # 端子点已连接后的颜色
        self.find_dim_opacity = 0.3             # 查找时未命中线束透明度（0.3 = 降低 70%）
        self._pin_conn_cache = None             # 已连接点位缓存 {(device_uid, pin_key)}
        # 多条柜子分界线
        self.dividers = []        # [{id, cabinet_id, label, y_pct, y}]
        # 图框几何（reload_frame 计算）
        self.frame_rect = QRectF()
        self.frame_inner = None
        self.frame_cfg = {}
        self.reload_frame({})
        # CAD 风格框选（select 模式空白处拖动）
        self._rubberband_active = False
        self._rubberband_start = QPointF()
        self._rubberband_rect = QRectF()
        self._rubberband_touching = False  # True=交集即选中；False=完全包含才选中
        # Ctrl 框选：在已有选择基础上追加
        self._rubberband_add = False
        self._rubberband_base_sel = []
        # 多选 WireItem 整体平移
        self._multi_drag_active = False
        self._multi_drag_start = QPointF()
        self._multi_drag_snap = False
        self._multi_drag_snap_saved = {}
        # 查找模式命中导线的 uid 集合（命中的导线画成绿色，便于辨认）
        self._find_wire_uids = set()
        # crossref 模式：捕捉到的线束末尾（(wire_item, QPointF) 或 None）
        self._xr_snap = None
        # 画线 / 拖动端点时捕捉到的线束端点（QPointF 或 None），画蓝色方框提示
        self._end_snap = None
        # 放置 / 拖动元件时吸附到导线上的点（QPointF 或 None），画方框帮助定位
        self._drag_snap = None
        self._place_snap = None
        # 同高对齐引导线：(y, x1, x2) 或 None，拖动/放置时画橙色虚线
        self._align_guide = None
        self._place_align_guide = None
        # 同列对齐引导线：(x, y1, y2) 或 None，拖动/放置时画竖向橙色虚线
        self._align_guide_v = None
        self._place_align_guide_v = None
        # 正交模式：画线只能水平/竖直（由工具栏切换）
        self.ortho_mode = False
        # 多选顺序跟踪：排列对齐"以最后选择的零部件为准"
        self._sel_order = []
        self._sel_prev = set()
        self.selectionChanged.connect(self._track_sel_order)
        # 存档读档视图：只读（不允许拖动 / 放置 / 连线 / 删除 / 编辑）
        self.read_only = False
        # 正式版图纸顶部说明（None=普通图纸；字符串=正式版名称）
        self.archive_banner = None
        # 导出 PDF：不画背景网格（避免 PDF 里出现灰色网格线）
        self.pdf_export_mode = False
        # 移动导线时的重叠警告线段 [(p1, p2)]，画成红色点画线
        self.overlap_preview = []

    def set_overlap_preview(self, segs):
        """设置/清除移动时的重叠警告（红色点画线）。"""
        new = list(segs or [])
        if new == self.overlap_preview:
            return
        self.overlap_preview = new
        self.update()

    def set_archive_banner(self, name):
        """正式版图纸：设置图框顶部说明文字（名称 + 无法修改提醒）；None 清除。"""
        self.archive_banner = (name or None)
        self.update()

    def set_read_only(self, on):
        """切换只读：读档查看时禁止一切修改操作（仍可缩放/平移查看）。"""
        self.read_only = bool(on)
        for it in self.items():
            if not isinstance(it, (DeviceItem, WireItem, CrossBlockItem, TextNoteItem,
                                   ShapeItem, ImageItem)):
                continue
            if self.read_only:
                it._ro_flags = (
                    bool(it.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable),
                    bool(it.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsSelectable))
                it.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)
                it.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, False)
            elif hasattr(it, "_ro_flags"):
                movable, selectable = it._ro_flags
                it.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, movable)
                it.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, selectable)
        if self.read_only:
            self.clearSelection()

    def _track_sel_order(self):
        """记录选择顺序：新选中的追加到末尾，取消选中的移除。"""
        cur = set(self.selectedItems())
        for it in cur - self._sel_prev:
            self._sel_order.append(it)
        self._sel_order = [it for it in self._sel_order if it in cur]
        self._sel_prev = cur

    def selected_devices_in_order(self):
        """按选择顺序返回当前选中的零部件（DeviceItem）列表。"""
        return [it for it in self._sel_order
                if isinstance(it, DeviceItem) and it.isSelected()]

    def align_selected(self, kind):
        """多选零部件排列：kind ∈ {"h","v","hdist","vdist"}。

        h/v：水平/垂直对齐，以最后选中的零部件为基准；hdist/vdist：水平/垂直均分。
        """
        devs = self.selected_devices_in_order()
        if len(devs) < 2:
            return False
        if kind in ("h", "v"):
            ref = devs[-1]
            if kind == "h":       # 水平对齐：统一 Y（对齐到最后选择者）
                y = round(ref.pos().y() / GRID) * GRID
                for d in devs:
                    d.setPos(d.pos().x(), y)
            else:                 # 垂直对齐：统一 X
                x = round(ref.pos().x() / GRID) * GRID
                for d in devs:
                    d.setPos(x, d.pos().y())
        else:
            key = (lambda d: d.pos().x()) if kind == "hdist" else (lambda d: d.pos().y())
            devs.sort(key=key)
            a, b = devs[0].pos(), devs[-1].pos()
            n = len(devs) - 1
            for i, d in enumerate(devs[1:-1], start=1):
                if kind == "hdist":
                    x = a.x() + (b.x() - a.x()) * i / n
                    d.setPos(round(x / GRID) * GRID, d.pos().y())
                else:
                    y = a.y() + (b.y() - a.y()) * i / n
                    d.setPos(d.pos().x(), round(y / GRID) * GRID)
        self.mark_dirty()
        return True

    # ---------- 交叉缓存 ----------
    def invalidate_wire_crossings(self):
        """任一导线几何变化后，让所有导线的交叉缓存失效并重绘（避免缺口错位导致线段消失）。"""
        self._pin_conn_cache = None
        for it in self.items():
            if isinstance(it, WireItem):
                it._crossings_dirty = True
                it._crossings = []      # 丢掉旧交叉缓存，避免拖动中残留旧点
                it.update()
            elif isinstance(it, CrossBlockItem):
                it.update()      # 点位连接状态（颜色）依赖导线端点，需同步重绘
        self.update()            # 前景层（连接点/交点标记）随拖动实时重绘

    def connected_pin_refs(self):
        """已连接点位集合 {(设备 uid, 引脚 key)}：导线端点为该引脚即视为已连接。"""
        if self._pin_conn_cache is None:
            refs = set()
            for it in self.items():
                if isinstance(it, WireItem):
                    for ref in (it.wire.get("a"), it.wire.get("b")):
                        if ref:
                            refs.add((ref.get("el"), ref.get("pin")))
            self._pin_conn_cache = refs
        return self._pin_conn_cache

    def set_find_highlight(self, wire_uids):
        """查找模式：命中导线画绿色点画线，其余线束降低透明度（值由设置决定）。"""
        self._find_wire_uids = {u for u in (wire_uids or []) if u}
        active = bool(self._find_wire_uids)
        for it in self.items():
            if isinstance(it, WireItem):
                hit = it.wire.get("uid") in self._find_wire_uids
                it.setOpacity(1.0 if (not active or hit) else self.find_dim_opacity)
                it.update()

    # ---------- 图框 ----------
    def reload_frame(self, cfg):
        """按图框设置重算几何并刷新背景。cfg 见 db.FRAME_DEFAULTS。"""
        from .db import frame_size_px
        self.frame_cfg = dict(cfg or {})
        w_mm, h_mm = frame_size_px(self.frame_cfg)
        self.frame_rect = QRectF(-w_mm / 2, -h_mm / 2, w_mm, h_mm)
        self.frame_inner = self.frame_rect.adjusted(FRAME_MARGIN, FRAME_MARGIN,
                                                    -FRAME_MARGIN, -FRAME_MARGIN)
        # 场景范围略大于图框，留出平移空间
        self.setSceneRect(self.frame_rect.adjusted(-500, -400, 500, 400))
        self.update()

    def set_page_name(self, name):
        self.page_name = name or ""
        self.update()

    # ---------- 柜子分界线（可多条，归属不同柜子，柜内可在任意一侧） ----------
    def set_dividers(self, dividers):
        """dividers: [{id, cabinet_id, cabinet_name, label, y_pct, inside_side}]"""
        self.dividers = []
        for d in dividers or []:
            y_pct = float(d.get("y_pct", 50.0))
            y = self.frame_inner.top() + self.frame_inner.height() * y_pct / 100.0
            self.dividers.append({
                "id": d.get("id"),
                "cabinet_id": d.get("cabinet_id"),
                "cabinet_name": d.get("cabinet_name") or "",
                "label": d.get("label") or "",
                "y_pct": y_pct,
                "inside_side": d.get("inside_side") or "bottom",
                "y": y,
            })
        self.update()

    def divider_at(self, pos, tol=8.0):
        """返回点击位置附近的分界线（±tol px，仅限图框内），没有则 None。"""
        fi = self.frame_inner
        if fi is None:
            return None
        if not (fi.left() <= pos.x() <= fi.right()):
            return None
        best = None
        for d in self.dividers:
            dy = abs(pos.y() - float(d.get("y", 0) or 0))
            if dy <= tol and (best is None or dy < best[0]):
                best = (dy, d)
        return best[1] if best else None

    # ---------- 状态 ----------
    def mark_dirty(self):
        if not self._loading:
            self.page_changed.emit()

    def set_pending_device(self, part, device, pins_subset=None):
        """设置待放置的零部件；若非空则自动切到 "place" 模式。
        pins_subset: list of pin_id，仅渲染/连线这些引脚（引脚级放置）。"""
        self.pending_part = part
        self.pending_device = device
        if part:
            self.pending_pins = pins_subset
            self.set_mode("place")
        else:
            self.pending_part = None
            self.pending_device = None
            self.pending_pins = None
            self._place_align_guide = None
            self._place_align_guide_v = None
            self._align_guide = None
            self._align_guide_v = None
            if self.mode == "place":
                self.set_mode("select")

    def set_mode(self, mode):
        """切换交互模式：select / place / line / crossref / crossblock / find / text / rect / ellipse。"""
        self.mode = mode
        # 清理画线状态
        self._line_start = None
        self._line_pts = []
        self._line_hover = None
        self._line_on_wire = None
        self._xr_snap = None
        # 清理矩形 / 椭圆拖拽状态
        self._shape_start = None
        self._shape_end = None
        if mode != "terminal_place":
            self._terminal_hint = ""
        for v in self.views():
            try:
                # 每个模式光标样式不同，便于一眼分辨当前模式；
                # 视图本体与视口同时设置，避免平移等操作残留的旧光标
                if hasattr(v, "apply_mode_cursor"):
                    v.apply_mode_cursor()
            except Exception:
                pass
        # "select" 模式清掉待放置
        if mode == "select":
            self.pending_part = None
            self.pending_device = None
            self.pending_pins = None
        self._end_snap = None
        self._place_snap = None
        self._drag_snap = None
        self._align_guide = None
        self._place_align_guide = None
        self._align_guide_v = None
        self._place_align_guide_v = None
        self.update()
        self.mode_changed.emit(mode)

    # ---------- 元件放置与维护 ----------
    def place_device(self, part, device, pos, pins_subset=None):
        """pins_subset: list of pin_id 表示本实例只渲染/连线这些引脚；None 表示全部。

        去重：同一个 part_id 在当前图纸只能放一次。已存在时高亮已放实例并返回 None。
        """
        # 网格最小距离：零部件位置一律吸附到网格，不允许随意放置
        # 单引脚实例例外：引脚要精确落在鼠标位置（吸附到导线时可能不是网格点）
        single_pin = pins_subset is not None and len(pins_subset) == 1
        if not single_pin:
            pos = QPointF(round(pos.x() / GRID) * GRID, round(pos.y() / GRID) * GRID)
        import json as _json
        part_id = part.get("id") if part else None
        connector_id = part.get("connector_id") if part else None
        # 去重检查：同一 (part_id, connector_id, 引脚实例) 只允许放一次；
        # 同一 part 的不同插头（connector_id 不同）可分别放置；
        # 单引脚实例（pins_shown 仅 1 个引脚）各自独立，不与整插头实例互斥
        def _pins_key(shown):
            try:
                arr = _json.loads(shown) if isinstance(shown, str) else shown
            except (ValueError, TypeError):
                arr = None
            if isinstance(arr, list) and len(arr) == 1:
                return ("pin", arr[0])
            return None

        new_key = _pins_key(_json.dumps(pins_subset) if pins_subset is not None else None)
        if part_id is not None:
            for it in self.items():
                if not isinstance(it, DeviceItem):
                    continue
                if getattr(it, "part_id", None) != part_id:
                    continue
                if getattr(it, "_connector_id", None) != connector_id:
                    continue
                if _pins_key(it.element.get("pins_shown")) != new_key:
                    continue
                self.clearSelection()
                it.setSelected(True)
                if self.views():
                    try:
                        self.views()[0].ensureVisible(it, 60, 60)
                    except Exception:
                        pass
                from PySide6.QtWidgets import QMessageBox
                QMessageBox.information(
                    None, i18n.tr("提示"),
                    i18n.trf("该零部件 “{name}” 已存在于图纸中，位置已高亮。",
                             name=part.get('name') or i18n.tr("未命名")))
                self.set_pending_device(None, None)
                return None
        items = [it for it in self.items() if isinstance(it, DeviceItem)]
        category = "cabinet" if part.get("kind") == "cabinet" else device.get("category", "other")
        tag = next_tag(items, category)
        element = {"uid": uuid.uuid4().hex, "part_id": part["id"],
                   "x": pos.x(), "y": pos.y(), "tag": tag,
                   "connector_id": connector_id}
        if pins_subset is not None:
            element["pins_shown"] = _json.dumps(pins_subset)
        item = DeviceItem(part, device, element, scene_ref=self)
        self.addItem(item)
        item.setPos(item._clamp_to_frame(pos))
        if single_pin:
            # 自动放置（端子排 / 单引脚）时，让该引脚精确落在目标点：
            # 鼠标移动时已算好的吸附点（导线/同高/同列）优先，落点立即贴线，无需再微调
            target = self._place_snap if self._place_snap is not None else pos
            sp_dir = item.pin_scene_pos(pins_subset[0])
            if sp_dir is not None:
                sp = sp_dir[0]
                item._no_grid = True
                try:
                    item.setPos(item.pos() + QPointF(target.x() - sp.x(),
                                                     target.y() - sp.y()))
                finally:
                    item._no_grid = False
        else:
            # 整插头 / 整件放置：离导线最近的引脚精确贴线；否则尝试同高对齐
            uid = item.element.get("uid")
            placed_snap = False
            for _key, sp, _dir in item.pin_points():
                found = self._nearest_wire_point(sp, 12.0, exclude_el=uid)
                if found is None:
                    continue
                wp = found[0]
                item._no_grid = True
                try:
                    item.setPos(item.pos() + QPointF(wp.x() - sp.x(), wp.y() - sp.y()))
                finally:
                    item._no_grid = False
                placed_snap = True
                break
            if not placed_snap:
                for _key, sp, _dir in item.pin_points():
                    other = self._nearest_pin_of_other(sp, ALIGN_TOL, exclude=item)
                    if other is None:
                        continue
                    dy = other[0].y() - sp.y()
                    if abs(dy) > 0.5:
                        item._no_grid = True
                        try:
                            item.setPos(item.pos().x(), item.pos().y() + dy)
                        finally:
                            item._no_grid = False
                    break
        # 放置完成后清空吸附点与对齐辅助线，避免残留在画布上
        self._place_snap = None
        self._place_align_guide = None
        self._place_align_guide_v = None
        self.set_pending_device(None, None)
        self.mark_dirty()
        if self.undo_callback is not None:
            import copy as _copy
            self.undo_callback({
                "op": "add_device",
                "uid": element["uid"],
                "element": _copy.deepcopy(element),
            })
        # 引脚落在已有导线上 → 自动补一条短线接入该导线（沿用同网络）
        # 注意顺序：先登记放置元件，再登记自动连线，撤销/重做时元件先于连线恢复
        self.auto_connect_pins(item)
        self.elements_changed.emit()      # 元件列表的点位绿/红状态立即刷新
        return item

    def remove_selected(self):
        before = self.page_state()      # 整页快照：删除图形/文字/图片等均可撤销
        sel = self.selectedItems()
        # 元件 / 跨接块删除后，与之相连的连线一并删除；
        # 单引脚“点位”例外：只删点位与其自身辅助接线，保留它接入的正常导线
        removed_uids = {it.element.get("uid") for it in sel
                        if isinstance(it, CrossBlockItem)}
        removed_uids |= {it.element.get("uid") for it in sel
                         if isinstance(it, DeviceItem) and not it.is_point}
        point_uids = {it.element.get("uid") for it in sel
                      if isinstance(it, DeviceItem) and it.is_point}
        changed = False
        # 线标（WireAnnotItem）单独删除：只清掉该处标注，不删除导线本身
        annot_marks = [it for it in sel if isinstance(it, WireAnnotItem)]
        for mark in annot_marks:
            owner = getattr(mark, "owner", None)
            if owner is None or owner.scene() is not self:
                continue
            lst = owner.wire.get("annot_marks")
            if isinstance(lst, list):
                # 显式线标：只移除被选中的那一处，线号仍保留在导线上
                idx = getattr(mark, "mark_index", None)
                if idx is None or not (0 <= idx < len(lst)):
                    idx = None
                    pos = getattr(mark, "mark_pos", None)
                    if pos is not None:
                        best = None
                        for i, m in enumerate(lst):
                            try:
                                dd = math.hypot(float(m[0]) - pos.x(),
                                                float(m[1]) - pos.y())
                            except (TypeError, ValueError, IndexError):
                                continue
                            if best is None or dd < best[0]:
                                best = (dd, i)
                        if best is not None:
                            idx = best[1]
                if idx is not None:
                    lst.pop(idx)
                owner.refresh()
            else:
                owner.wire["wire_designation"] = ""
                owner.wire.pop("annot_color", None)
                owner.wire.pop("annot_width", None)
                owner.refresh()      # 刷新后标注子图元会被移除
            if mark.scene() is not None:
                self.removeItem(mark)
            changed = True
        # 本次删除的所有导线 uid（含因元件被删而连带删除的导线），删除后清理其辅助接线
        removed_wire_uids = {it.wire.get("uid") for it in sel if isinstance(it, WireItem)}
        # 跨接点标记单独删除：只清掉导线上的跨接名，保留导线本身
        markers = [it for it in sel if isinstance(it, CrossRefPointItem)]
        for m in markers:
            m.wire["cross_ref"] = None
            m.wire.pop("cross_ref_pos", None)
            m.setSelected(False)
            m.wire_item.refresh()
            changed = True
        for it in sel:
            if isinstance(it, (DeviceItem, WireItem, CrossBlockItem, TextNoteItem,
                               ShapeItem, ImageItem)):
                self.removeItem(it)
                changed = True
        if removed_uids:
            # 与被删元件/跨接块相连的连线一并删除
            for w in [x for x in self.items() if isinstance(x, WireItem)]:
                # 注意：辅助接线的 b 为 None，get("b", {}) 会返回 None 而不是 {}，
                # 必须用 (get("b") or {}) 取 el，否则删除元件时抛异常、列表刷新被中断。
                a_el = (w.wire.get("a") or {}).get("el")
                b_el = (w.wire.get("b") or {}).get("el")
                if a_el in removed_uids or b_el in removed_uids:
                    removed_wire_uids.add(w.wire.get("uid"))
                    self.removeItem(w)
                    changed = True
        if point_uids:
            # 点位自身的辅助接线（aux_base 小短线）随点位删除；正常连接线保留
            for w in [x for x in self.items() if isinstance(x, WireItem)]:
                if (w.wire.get("aux_base")
                        and (w.wire.get("a") or {}).get("el") in point_uids):
                    removed_wire_uids.add(w.wire.get("uid"))
                    self.removeItem(w)
                    changed = True
        if removed_wire_uids and self.prune_aux_wires(removed_wire_uids):
            changed = True
        if point_uids:
            # 删除点位后清理残留连接点（与 finalize_device_move 一致）
            try:
                self.normalize_junctions()
            except Exception:
                pass
        if changed or removed_uids or point_uids:
            # 删除导线后，其他导线上缓存的并线连接点必须重算，否则会留下“幽灵”连接点
            self.invalidate_wire_crossings()
            self.mark_dirty()
        # 删除任何图元都可能改变引脚连接状态：先失效缓存，再重绘并通知元件列表
        self._pin_conn_cache = None
        self.update()
        if markers and self.cross_nets_changed is not None:
            self.cross_nets_changed()
        if changed:
            self.elements_changed.emit()  # 删除任何图元 → 元件列表与点位颜色立即同步
        self.push_page_undo(before, i18n.tr("删除图元"))

    def remove_part_instances(self, part_id):
        """删除本页上属于该零部件的全部实例（及其连线）。"""
        self.clearSelection()
        for it in self.items():
            if isinstance(it, DeviceItem) and it.element.get("part_id") == part_id:
                it.setSelected(True)
        self.remove_selected()

    def remove_device(self, device_item):
        """移除单个 DeviceItem 及与之相连的 WireItem（undo 友好）。

        单引脚“点位”只删除它自身的辅助接线，正常连接导线保留（只删点、保留线）。
        """
        if device_item is None:
            return
        uid = device_item.element.get("uid")
        is_point = bool(device_item.is_point)
        import copy as _copy
        element_snapshot = _copy.deepcopy(device_item.element)
        removed_wire_dicts = []
        removed_wire_uids = set()
        if uid is not None:
            for w in [x for x in self.items() if isinstance(x, WireItem)]:
                a_el = (w.wire.get("a") or {}).get("el")
                b_el = (w.wire.get("b") or {}).get("el")
                if is_point:
                    # 点位：只删除 aux_base 辅助接线（点位自身的小短线）
                    if a_el == uid and w.wire.get("aux_base"):
                        removed_wire_dicts.append(_copy.deepcopy(w.wire))
                        removed_wire_uids.add(w.wire.get("uid"))
                        self.removeItem(w)
                    continue
                if a_el == uid or b_el == uid:
                    removed_wire_dicts.append(_copy.deepcopy(w.wire))
                    removed_wire_uids.add(w.wire.get("uid"))
                    self.removeItem(w)
        # 与设备相连的导线删除后，挂在这些导线上的辅助接线一并删除，
        # 其 dict 并入 "wires" 快照，撤销时可完整恢复
        if removed_wire_uids:
            for dep in self.collect_aux_dependents(removed_wire_uids):
                removed_wire_dicts.append(_copy.deepcopy(dep.wire))
        self.removeItem(device_item)
        if removed_wire_uids:
            self.prune_aux_wires(removed_wire_uids)
        if is_point:
            # 删除点位后清理残留连接点
            try:
                self.normalize_junctions()
            except Exception:
                pass
        # 先失效缓存，再重绘，最后通知元件列表（保证绿色状态实时刷新）
        self._pin_conn_cache = None
        self.invalidate_wire_crossings()
        self.mark_dirty()
        self.update()
        self.elements_changed.emit()
        if self.undo_callback is not None:
            self.undo_callback({
                "op": "remove_device",
                "uid": uid,
                "element": element_snapshot,
                "wires": removed_wire_dicts,
            })

    def remove_wire(self, wire_uid):
        """按 uid 移除一段导线（连同它的辅助接线，undo 快照含 aux_wires）。"""
        for it in list(self.items()):
            if isinstance(it, WireItem) and it.wire.get("uid") == wire_uid:
                import copy as _copy
                wire_snapshot = _copy.deepcopy(it.wire)
                # 删除前先收集挂在这根线上的辅助接线（可能还有二级辅助线）
                aux_wires = self.collect_aux_dependents({wire_uid})
                aux_snapshots = [_copy.deepcopy(a.wire) for a in aux_wires]
                self.removeItem(it)
                for a in aux_wires:
                    if a.scene() is self:
                        self.removeItem(a)
                # 被删线可能是别的线的并线支路：重算剩余导线的连接点，避免残留实心圆点
                self._pin_conn_cache = None
                self.invalidate_wire_crossings()
                self.update()      # 点位“已连接”颜色立即恢复默认色
                self.mark_dirty()
                self.elements_changed.emit()   # 元件列表绿色状态立即同步
                if self.undo_callback is not None:
                    self.undo_callback({
                        "op": "remove_wire",
                        "uid": wire_uid,
                        "wire_dict": wire_snapshot,
                        "aux_wires": aux_snapshots,
                    })
                return True
        return False

    def addItem_back_from_dict(self, element_dict, resolve_part):
        """从序列化的 element dict 重新创建 DeviceItem（供 undo/redo 使用）。"""
        part, dev = resolve_part(element_dict.get("part_id"))
        if part is None:
            return None
        it = DeviceItem(part, dev, element_dict, scene_ref=self)
        self.addItem(it)
        self.mark_dirty()
        self.elements_changed.emit()
        return it

    def addWire_from_dict(self, wire_dict):
        """从序列化的 wire dict 重新创建 WireItem（供 undo/redo 使用）。"""
        import copy as _copy
        w = _copy.deepcopy(wire_dict)
        normalize_wire(w)
        wi = WireItem(w, scene_ref=self)
        # 辅助接线的引脚端与基础点可能暂时重合（无可见线段），但仍需保留，
        # 否则端子移动后无法自动跟随，点位也会丢失“已连接”状态。
        if wi.has_geometry() or w.get("aux_base"):
            self.addItem(wi)
            self._pin_conn_cache = None
            self.update()
            self.mark_dirty()
            return wi
        return None

    def load_elements(self, elements, resolve_part, wires=None):
        """按页面元素数据重建图元。

        resolve_part(part_id) 返回 (part, device_full)；找不到则返回 (None, None)。
        """
        self._loading = True
        self._pin_conn_cache = None
        for it in list(self.items()):
            if isinstance(it, (DeviceItem, WireItem, CrossBlockItem, TextNoteItem,
                               ShapeItem, ImageItem)):
                self.removeItem(it)
        for el in elements:
            if isinstance(el, dict) and el.get("type") == "cross_block":
                self.addItem(CrossBlockItem(el, scene_ref=self))
                continue
            if isinstance(el, dict) and el.get("type") == "text_note":
                self.addItem(TextNoteItem(el, scene_ref=self))
                continue
            if isinstance(el, dict) and el.get("type") == "shape":
                self.addItem(ShapeItem(el, scene_ref=self))
                continue
            if isinstance(el, dict) and el.get("type") == "image":
                pm = self._pixmap_for_asset(el.get("asset_id"))
                if pm is not None:
                    self.addItem(ImageItem(el, pm, scene_ref=self))
                continue
            part, dev = resolve_part(el.get("part_id"))
            if part is None:
                continue
            self.addItem(DeviceItem(part, dev, el, scene_ref=self))
        for w in wires or []:
            wi = WireItem(w, scene_ref=self)
            # 辅助接线（端子落在导线上）即使暂时无可见线段也要保留
            if wi.has_geometry() or w.get("aux_base"):
                self.addItem(wi)
        self._line_start = None
        self._line_pts = []
        self._line_hover = None
        # 切页保留画线 / 跨接 / 查找 / 标注模式（待放置元件跨页则取消）；
        # 必须走 set_mode 以同步光标与工具栏按钮状态，不能只改 self.mode。
        if self.mode in ("line", "crossref", "crossblock", "find", "annotate"):
            self.set_mode(self.mode)
        else:
            self.set_mode("select")
        self._loading = False
        if self.read_only:
            self.set_read_only(True)   # 载入后同样套用只读（新建图元默认可拖动）
        # 清理历史遗留的“宿主已删除”辅助接线
        self.prune_aux_wires()
        self.page_changed.emit()

    def serialize(self):
        return [it.element for it in self.items()
                if isinstance(it, (DeviceItem, CrossBlockItem, TextNoteItem, ShapeItem,
                                   ImageItem))]

    def serialize_wires(self):
        """保存导线数据；同时写入实际折线几何 _geom。

        引脚到引脚的导线 wire["points"] 为空（几何由引脚位置推算），
        查找连通性需要真实几何，这里统一把渲染用折线存进 _geom。
        """
        out = []
        for it in self.items():
            if not isinstance(it, WireItem):
                continue
            w = it.wire
            if len(w.get("points") or []) < 2 and len(it._points) >= 2:
                w["_geom"] = [[round(p.x(), 1), round(p.y(), 1)] for p in it._points]
            else:
                w.pop("_geom", None)
            out.append(w)
        return out

    def restore_wires(self, wire_dicts):
        """用给定导线字典整体替换画布上的所有导线（撤销/重做用，不做连接点重整）。"""
        import copy as _copy
        for it in list(self.items()):
            if isinstance(it, WireItem):
                self.removeItem(it)
        for wd in wire_dicts or []:
            self.addWire_from_dict(_copy.deepcopy(wd))
        self.invalidate_wire_crossings()
        self.update()
        self.mark_dirty()

    # ---------- 整页快照撤销 ----------
    def page_state(self):
        """当前页面的完整快照（图元 + 导线，深拷贝），用于撤销/重做任意绘图指令。"""
        import copy as _copy
        return {
            "page_id": getattr(self, "page_id", None),
            "elements": _copy.deepcopy(self.serialize()),
            "wires": _copy.deepcopy(self.serialize_wires()),
        }

    def push_page_undo(self, before, label="绘图操作"):
        """快照有变化时入撤销栈（before 为空或内容未变则忽略）。"""
        if before is None or self.undo_callback is None:
            return False
        after = self.page_state()
        if (before.get("elements") == after.get("elements")
                and before.get("wires") == after.get("wires")):
            return False
        self.undo_callback({
            "op": "page_snapshot", "label": i18n.tr(label),
            "page_id": before.get("page_id"),
            "before": before, "after": after,
        })
        return True

    # ---------- 连线 ----------
    def find_device_item(self, uid):
        if uid is None:
            return None
        for it in self.items():
            if isinstance(it, DeviceItem) and it.element.get("uid") == uid:
                return it
        return None

    def find_block_item(self, uid):
        """按 uid 查找跨接块实例（含场景坐标的引脚查找用）。"""
        if uid is None:
            return None
        for it in self.items():
            if isinstance(it, CrossBlockItem) and it.element.get("uid") == uid:
                return it
        return None

    def create_cross_block(self, pos):
        """跨接块模式点击空白处：生成虚线包围的方块（默认名称 + 2 个跨接点）。"""
        pos = self._snap(pos)
        n = 1 + len([it for it in self.items() if isinstance(it, CrossBlockItem)])
        el = {"type": "cross_block", "uid": uuid.uuid4().hex,
              "name": f"跨接块{n}", "x": pos.x(), "y": pos.y(),
              "w": 100.0, "h": 60.0, "points": 2}
        item = CrossBlockItem(el, scene_ref=self)
        self.addItem(item)
        item.setPos(item._clamp_to_frame(QPointF(pos.x(), pos.y())))
        self.clearSelection()
        item.setSelected(True)
        self.mark_dirty()
        return item

    def create_text_note(self, pos, text="备注"):
        """文字模式点击空白处：生成可拖动、可双击编辑的备注文字。"""
        pos = self._snap(pos)
        el = {"type": "text_note", "uid": uuid.uuid4().hex,
              "text": text, "size": TextNoteItem.DEFAULT_SIZE,
              "x": pos.x(), "y": pos.y()}
        item = TextNoteItem(el, scene_ref=self)
        item._is_new = True    # 新建标记：编辑对话框取消时直接删除
        self.addItem(item)
        self.clearSelection()
        item.setSelected(True)
        self.mark_dirty()
        return item

    def create_shape(self, kind, p1, p2):
        """矩形 / 椭圆模式拖拽结束：按工具栏当前线色/线型/线宽与填充色生成图形。"""
        x = min(p1.x(), p2.x())
        y = min(p1.y(), p2.y())
        w = abs(p2.x() - p1.x())
        h = abs(p2.y() - p1.y())
        if w < GRID or h < GRID:      # 太小视为误点，不生成
            return None
        dw = self.default_wire
        el = {"type": "shape", "kind": "rect" if kind == "rect" else "ellipse",
              "uid": uuid.uuid4().hex, "x": x, "y": y, "w": w, "h": h,
              "line_color": dw.get("color", "#212121"),
              "line_type": dw.get("line_type", "solid"),
              "line_width": dw.get("line_width", 1.6),
              # 填充不放在顶部工具栏：创建后双击 / 右键图形设置填充
              "fill_color": ""}
        item = ShapeItem(el, scene_ref=self)
        self.addItem(item)
        self.clearSelection()
        item.setSelected(True)
        self.mark_dirty()
        return item

    def _pixmap_for_asset(self, asset_id):
        """按图片素材 id 从工程库取出图像（缺失/损坏返回 None）。"""
        if self.db is None or asset_id is None:
            return None
        try:
            got = self.db.get_image_asset(int(asset_id))
        except (TypeError, ValueError):
            return None
        if not got:
            return None
        _name, blob = got
        img = QImage.fromData(blob)
        if img.isNull():
            return None
        return QPixmap.fromImage(img)

    def create_image_item(self, asset_id, pos):
        """图片素材拖入图纸：按素材 id 生成可拖动、可缩放的图片图形项。"""
        pm = self._pixmap_for_asset(asset_id)
        if pm is None:
            return None
        w0, h0 = float(pm.width() or 1), float(pm.height() or 1)
        # 默认显示：最长边不超过 160px（原图保留，缩放后仍清晰）
        scale = min(1.0, 160.0 / max(w0, h0))
        w = max(GRID, round(w0 * scale / GRID) * GRID)
        h = max(GRID, round(h0 * scale / GRID) * GRID)
        pos = self._snap(pos)
        el = {"type": "image", "uid": uuid.uuid4().hex, "asset_id": int(asset_id),
              "x": pos.x(), "y": pos.y(), "w": w, "h": h}
        item = ImageItem(el, pm, scene_ref=self)
        self.addItem(item)
        self.clearSelection()
        item.setSelected(True)
        self.mark_dirty()
        return item

    def _device_moved(self, uid):
        for it in self.items():
            if isinstance(it, WireItem) and uid in (
                    (it.wire.get("a") or {}).get("el"),
                    (it.wire.get("b") or {}).get("el")):
                it.refresh()

    def _pin_at(self, pos, tol=14.0):
        best = None
        for it in self.items():
            if isinstance(it, (DeviceItem, CrossBlockItem)):
                hit = it.pin_at(pos, tol)
                if hit:
                    d = math.hypot(hit["pos"].x() - pos.x(), hit["pos"].y() - pos.y())
                    if best is None or d < best[0]:
                        best = (d, hit)
        return best[1] if best else None

    def _wire_at(self, pos, tol=10.0):
        """命中已有连线（用于 T 型并线/沿用同一网络）。"""
        best = None
        for it in self.items():
            if isinstance(it, WireItem) and it._points:
                d = _dist_to_polyline(it._points, pos)
                if d <= tol and (best is None or d < best[0]):
                    best = (d, it)
        return best[1] if best else None

    def find_wire_item(self, uid):
        """按导线 uid 查找场景中的 WireItem。"""
        if not uid:
            return None
        for it in self.items():
            if isinstance(it, WireItem) and it.wire.get("uid") == uid:
                return it
        return None

    def _nearest_pin_of_other_x(self, pos, tol=ALIGN_TOL, exclude=None):
        """同列吸附：返回其他元件中与 pos 水平位置最接近的引脚 → (QPointF, DeviceItem)。

        只比较引脚点位中心 x（不看元件位置），用于同一竖列上排点。
        """
        best = None
        for it in self.items():
            if not isinstance(it, DeviceItem) or it is exclude:
                continue
            for _key, sp, _dir in it.pin_points():
                dx = abs(sp.x() - pos.x())
                if dx <= tol and (best is None or dx < best[0]):
                    best = (dx, QPointF(sp), it)
        return (best[1], best[2]) if best else None

    def _nearest_pin_of_other(self, pos, tol=ALIGN_TOL, exclude=None):
        """同高吸附：返回其他元件中与 pos 高度最接近的引脚 → (QPointF, DeviceItem)。

        只比较引脚点位中心 y（不看元件位置），用于同一横线上排点。
        """
        best = None
        for it in self.items():
            if not isinstance(it, DeviceItem) or it is exclude:
                continue
            for _key, sp, _dir in it.pin_points():
                dy = abs(sp.y() - pos.y())
                if dy <= tol and (best is None or dy < best[0]):
                    best = (dy, QPointF(sp), it)
        return (best[1], best[2]) if best else None

    def _nearest_wire_point(self, pos, tol=12.0, exclude_el=None):
        """离 pos 最近的导线上一点 → (QPointF, WireItem)；超出 tol 返回 None。

        exclude_el：元件 uid，跳过与该元件相连的导线（拖动自身时避免自我吸附）。
        """
        best = None
        for it in self.items():
            if not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            if exclude_el is not None and exclude_el in (
                    (it.wire.get("a") or {}).get("el"),
                    (it.wire.get("b") or {}).get("el")):
                continue
            c = it.nearest_on_path(pos)
            if c is None:
                continue
            d = math.hypot(c.x() - pos.x(), c.y() - pos.y())
            if d <= tol and (best is None or d < best[0]):
                best = (d, QPointF(c), it)
        return (best[1], best[2]) if best else None

    def refresh_aux_wires(self):
        """重新贴合辅助接线（端子/单引脚落在导线上时自动生成的短线）。"""
        for it in list(self.items()):
            if isinstance(it, WireItem) and it.wire.get("aux_base"):
                it.refresh()

    def collect_aux_dependents(self, removed_uids):
        """递归收集依赖被删导线（或宿主已不在场景中）的辅助接线 WireItem 列表。"""
        removed = {str(u) for u in (removed_uids or ()) if u is not None}
        out = []
        seen = set()
        while True:
            found = []
            for it in self.items():
                if not isinstance(it, WireItem) or id(it) in seen:
                    continue
                base = it.wire.get("aux_base")
                if not isinstance(base, dict):
                    continue
                raw_host = base.get("uid")
                host_uid = str(raw_host or "")
                # 宿主仍存在且未被删除 → 这根辅助线不受影响
                if (host_uid and host_uid not in removed
                        and self.find_wire_item(raw_host) is not None):
                    continue
                found.append(it)
            if not found:
                break
            for it in found:
                seen.add(id(it))
                out.append(it)
                removed.add(str(it.wire.get("uid") or ""))
        return out

    def prune_aux_wires(self, removed_uids=None):
        """删除宿主导线已不存在的辅助接线；返回是否删除过（删除后刷新交叉/连接缓存）。"""
        removed_any = False
        uids = removed_uids
        while True:
            deps = self.collect_aux_dependents(uids)
            if not deps:
                break
            for it in deps:
                if it.scene() is self:
                    self.removeItem(it)
                    removed_any = True
            uids = None     # 下一轮只按“宿主已不在场景”判断
        if removed_any:
            self._pin_conn_cache = None
            self.invalidate_wire_crossings()
            self.update()
            self.elements_changed.emit()
        return removed_any

    def _snap_wire_point(self, wire_item, pt):
        """导线上的落点吸附到网格：沿导线方向取整，垂直于导线的坐标保持导线坐标。

        导线本身可能不在网格上（旧数据/手工改折点），保持垂直坐标才能保证点仍贴线；
        沿导线方向吸附到 GRID 后，连接交点一定落在网格交叉点上。
        """
        orient = wire_item.segment_orientation_at(pt) if wire_item is not None else None
        if orient == "h":
            return QPointF(round(pt.x() / GRID) * GRID, pt.y())
        if orient == "v":
            return QPointF(pt.x(), round(pt.y() / GRID) * GRID)
        return QPointF(round(pt.x() / GRID) * GRID, round(pt.y() / GRID) * GRID)

    def _snap_point_device_to_wire(self, device, tol=12.0):
        """单点位拖动：把点位圆心精确落到最近导线的网格交点上（而不是任意贴线点）。"""
        if not isinstance(device, DeviceItem) or not device.is_point:
            return
        uid = (device.element or {}).get("uid")
        for _key, sp, _dir in device.pin_points():
            found = self._nearest_wire_point(sp, tol, exclude_el=uid)
            if found is None:
                return
            snap = self._snap_wire_point(found[1], found[0])
            device._no_grid = True
            try:
                device.setPos(device.pos() + QPointF(snap.x() - sp.x(),
                                                     snap.y() - sp.y()))
            finally:
                device._no_grid = False
            return

    def _reanchor_point_aux(self, device, tol=12.0):
        """单点位拖动结束：保持辅助接线，把它重锚到当前导线的网格交点。

        本轮规则（推翻上一轮“拖离即断开”）：
          - 点位仍贴线：基础点 = 当前导线上的网格交点（辅助线收缩到点位本身）；
          - 点位离开导线：保留原 aux_base 与 points，连线继续从接入点延伸到点位；
          - 任何情况下都不因拖动而删除辅助接线；宿主导线被删时由 prune 清理。
        """
        if not isinstance(device, DeviceItem) or not device.is_point:
            return
        uid = (device.element or {}).get("uid")
        if not uid:
            return
        pins = device.pin_points()
        if not pins:
            return
        sp = pins[0][1]
        aux = [it for it in self.items()
               if isinstance(it, WireItem) and it.wire.get("aux_base")
               and isinstance(it.wire.get("a"), dict)
               and it.wire["a"].get("el") == uid]
        if not aux:
            return
        found = self._nearest_wire_point(sp, tol, exclude_el=uid)
        if found is None:
            # 拖离导线：保留原接入点，辅助线继续延伸到点位（不断开）
            for it in aux:
                it.refresh()
            self._pin_conn_cache = None
            self.invalidate_wire_crossings()
            return
        host = found[1]
        snap = self._snap_wire_point(host, found[0])
        pos = [round(snap.x(), 1), round(snap.y(), 1)]
        for it in aux:
            it.wire["aux_base"] = {"uid": host.wire.get("uid"), "pos": list(pos)}
            it.wire["points"] = [list(pos)]
            if host.wire.get("net_id") is not None:
                it.wire["net_id"] = host.wire.get("net_id")
            it.refresh()
        self._pin_conn_cache = None
        self.invalidate_wire_crossings()

    def _prune_zero_length_wires(self):
        """清理悬空的零长度辅助接线（宿主导线/引脚已不存在时不留残余图元）。

        注意：点位正落在导线上时辅助接线收缩为一点（`_points` 少于两点），
        这种“隐形连接”保留了引脚与导线的电气连接，不能删除。
        """
        removed_any = False
        for it in list(self.items()):
            if not isinstance(it, WireItem) or not it.wire.get("aux_base"):
                continue
            base = it.wire.get("aux_base")
            host = (self.find_wire_item(base.get("uid"))
                    if isinstance(base, dict) and base.get("uid") else None)
            a_ref = it.wire.get("a") or {}
            pin_item = self.find_device_item(a_ref.get("el")) if a_ref.get("el") else None
            if host is None or pin_item is None:
                self.removeItem(it)
                removed_any = True
        if removed_any:
            self._pin_conn_cache = None
            self.invalidate_wire_crossings()
            self.update()

    def finalize_device_move(self, connect_new=False, device=None):
        """元件拖动结束：清吸附框、重贴辅助接线、整理连接点并刷新交叉缓存。

        connect_new=True 时，把该元件落在导线上的引脚补成辅助接线——
        以初次落点为基础点，之后再拖动端子，线束会从端子连回基础点。
        """
        self._drag_snap = None
        self._align_guide = None
        self._align_guide_v = None
        self._pin_conn_cache = None
        if connect_new and isinstance(device, DeviceItem):
            if device.is_point:
                # 单点位：圆心吸附到导线上的网格交点（需求 6）
                self._snap_point_device_to_wire(device)
            else:
                # 精确贴线：把离导线最近的引脚圆心对齐到导线中心（不受网格影响），
                # 保证拖动落点后视觉圆心与导线严格重合（需求 8）。
                uid = device.element.get("uid")
                for _key, sp, _dir in device.pin_points():
                    found = self._nearest_wire_point(sp, 12.0, exclude_el=uid)
                    if found is None:
                        continue
                    wp = found[0]
                    device._no_grid = True
                    try:
                        device.setPos(device.pos() + QPointF(wp.x() - sp.x(),
                                                             wp.y() - sp.y()))
                    finally:
                        device._no_grid = False
                    break
            self.auto_connect_pins(device)
            if device.is_point:
                self._reanchor_point_aux(device)
        for it in self.items():
            if isinstance(it, WireItem):
                it.refresh()
        try:
            self.normalize_junctions()
        except Exception:
            pass
        self._prune_zero_length_wires()
        self.invalidate_wire_crossings()
        self.update()

    def _pin_connected(self, hit, wire=None):
        """引脚是否已有导线端点连到它（可选限定某根导线）。"""
        for w in self.items():
            if not isinstance(w, WireItem):
                continue
            if wire is not None and w is not wire:
                continue
            if _wire_ref_pin(w.wire, hit):
                return True
        return False

    def connect_pin_to_wire(self, hit, wire):
        """把压在导线上的独立点位接入该导线（只保留点位处一个连接点）。"""
        if hit is None or wire is None or wire.scene() is not self:
            return False
        pos = QPointF(hit["pos"])
        target = wire.nearest_on_path(pos)
        if target is None:
            return False
        pin = dict(hit)
        pin["pos"] = QPointF(pos)
        made = self._add_aux_wire(pin, wire, target)
        if made is None:
            return False
        self._pin_conn_cache = None
        self.update()
        return True

    def _add_aux_wire(self, pin, host, base):
        """端子/单引脚落在导线上 → 建立“引脚 → 基础点”的辅助接线。

        基础点固定为初次放置时在宿主导线上的投影位置，不再沿导线多走一格，
        因此不会与原导线共线重叠产生多个相交点；端子移动时由 refresh 重贴远端。
        """
        if pin is None or host is None or host.scene() is not self:
            return None
        item = pin.get("item")
        el = (getattr(item, "element", None) or {}).get("uid")
        if not el:
            return None
        import copy as _copy
        before_wires = _copy.deepcopy(self.serialize_wires())
        bpt = QPointF(base)
        net = host.wire.get("net_id")
        if net is None and self.net_ensure is not None:
            net = self.net_ensure()
        wire = {"uid": uuid.uuid4().hex, "net_id": net,
                "a": {"el": el, "pin": pin.get("key")}, "b": None,
                "points": [[round(bpt.x(), 1), round(bpt.y(), 1)]],
                "aux_connect": True,
                "aux_base": {"uid": host.wire.get("uid"),
                             "pos": [round(bpt.x(), 1), round(bpt.y(), 1)]}}
        for k, v in self.default_wire.items():
            wire.setdefault(k, v)
        aux = WireItem(wire, scene_ref=self)
        self.addItem(aux)
        self._pin_conn_cache = None
        if self.undo_callback is not None:
            self.undo_callback({
                "op": "add_wire", "uid": wire["uid"],
                "wire_dict": _copy.deepcopy(wire),
                "before": before_wires,
                "after": _copy.deepcopy(self.serialize_wires()),
            })
        self.update()
        return aux

    def auto_connect_pins(self, item, tol=9.0):
        """新放置实例的引脚若落在已有导线上，自动补一条短线接入该导线。

        - 只连最近的一根导线（避免并行线被误连）；
        - 基础点固定为引脚在导线上的投影点，端子再移动时线束从端子连回该点；
        - 短接线通过 add_wire 创建，自动沿用该导线的 net_id（同一线束）。
        返回自动连接的引脚数量。
        """
        made = 0
        for key, pos, dir_xy in item.pin_points():
            hit = self._wire_at(pos, tol)
            if hit is None or len(hit._points) < 2:
                continue
            # 已经有导线从该引脚引出 → 不重复连接
            hit_key = {"item": item, "key": key}
            if any(isinstance(w, WireItem) and _wire_ref_pin(w.wire, hit_key)
                   for w in self.items() if isinstance(w, WireItem)):
                continue
            target = hit.nearest_on_path(pos)
            if target is None:
                continue
            pin = {"item": item, "key": key, "pos": QPointF(pos), "dir": dir_xy}
            made_w = self._add_aux_wire(pin, hit, target)
            if made_w is not None:
                made += 1
        if made:
            self.invalidate_wire_crossings()
        return made

    def _free_endpoint_at(self, pos, tol=12.0):
        """捕捉线束末尾（任一导线的首/尾端点），返回 (wire_item, QPointF) 或 None。"""
        best = None
        for it in self.items():
            if isinstance(it, WireItem) and len(it._points) >= 2:
                for pt in (it._points[0], it._points[-1]):
                    d = math.hypot(pos.x() - pt.x(), pos.y() - pt.y())
                    if d <= tol and (best is None or d < best[0]):
                        best = (d, it, QPointF(pt))
        return (best[1], best[2]) if best else None

    def _wire_end_snap_at(self, pos, exclude=None, tol=10.0):
        """捕捉离 pos 最近的导线首/尾端点（exclude=自身导线不参与），用于画线/拖端点吸附。"""
        best = None
        for it in self.items():
            if (not isinstance(it, WireItem) or it is exclude
                    or len(it._points) < 2):
                continue
            for pt in (it._points[0], it._points[-1]):
                d = math.hypot(pos.x() - pt.x(), pos.y() - pt.y())
                if d <= tol and (best is None or d < best[0]):
                    best = (d, QPointF(pt))
        return best[1] if best else None

    def _snap(self, pos):
        return QPointF(round(pos.x() / GRID) * GRID, round(pos.y() / GRID) * GRID)

    def _wire_net_id(self, a, b, points, mode="line"):
        """沿用相连引脚/线段已有的网络；否则新建一个内部网络。"""
        # 优先检查起/终点是否落在已有连线上（并线 / T 型连接）
        for pin in (a, b):
            if pin is None:
                continue
            pos = pin.get("pos")
            if pos is not None:
                hit = self._wire_at(pos, 12.0)
                if hit is not None and hit.wire.get("net_id") is not None:
                    return hit.wire.get("net_id")
        # 检查折点首尾是否落在已有连线上
        if points:
            for pos in (points[0], points[-1]):
                hit = self._wire_at(pos, 12.0)
                if hit is not None and hit.wire.get("net_id") is not None:
                    return hit.wire.get("net_id")
        # 与已有导线“有重复重叠段” → 同一根线（同一网络）。
        # 注意：单纯十字相交不算连通，交叉处仍画跨接半圆弧；
        # 只有端点落在已有线上（T 型分支）、或起止点在线上，才并成同一网络。
        seq = []
        if a and a.get("pos") is not None:
            seq.append(QPointF(a["pos"]))
        seq += [QPointF(p) for p in (points or [])]
        if b and b.get("pos") is not None:
            seq.append(QPointF(b["pos"]))
        ortho = ortho_points(seq)
        for it in self.items():
            if not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            for i in range(len(ortho) - 1):
                for j in range(len(it._points) - 1):
                    if _segments_overlap(ortho[i], ortho[i + 1],
                                         it._points[j], it._points[j + 1]):
                        if it.wire.get("net_id") is not None:
                            return it.wire.get("net_id")
        # 沿用相连引脚已有的网络
        for pin in (a, b):
            if not pin or pin.get("free"):
                continue
            for it in self.items():
                if isinstance(it, WireItem) and _wire_ref_pin(it.wire, pin):
                    return it.wire.get("net_id")
        if self.net_ensure is not None:
            return self.net_ensure()
        return None

    def add_wire(self, a, b, points=None, mode="line", aux_connect=False):
        """新建一段连线。

        a/b 为引脚命中 dict（item/key/pos/dir）或 None；
        也可为自由起点 {"pos": QPointF, "free": True}；
        points 为中途折点（场景坐标）；mode 用于 net_id 分配。
        """
        import copy as _copy
        # 落线前后各存一份导线快照：normalize_junctions 会拆分/合并既有导线，
        # 撤销时按快照整体恢复，避免只删新线而残留连接点。
        before_wires = _copy.deepcopy(self.serialize_wires())
        # 忽略自由起点/终点，add_wire 只接受真实引脚或 None
        def _pin_or_none(p):
            if p is None:
                return None
            if p.get("free"):
                return None
            return p
        a_pin = _pin_or_none(a)
        b_pin = _pin_or_none(b)
        if a_pin and b_pin and a_pin["item"] is b_pin["item"] and a_pin["key"] == b_pin["key"]:
            return None
        pts = [QPointF(p) for p in (points or [])]
        # 将自由起点/终点补进折点序列
        if a is not None and a.get("free"):
            pts.insert(0, a["pos"])
        if b is not None and b.get("free"):
            pts.append(b["pos"])
        if not a_pin and not b_pin and len(pts) < 2:
            return None
        wire = {"uid": uuid.uuid4().hex,
                "net_id": self._wire_net_id(a_pin, b_pin, pts, mode=mode),
                "a": {"el": a_pin["item"].element.get("uid"), "pin": a_pin["key"]} if a_pin else None,
                "b": {"el": b_pin["item"].element.get("uid"), "pin": b_pin["key"]} if b_pin else None,
                "points": [[round(p.x(), 1), round(p.y(), 1)] for p in pts]}
        if aux_connect:
            # 自动接线的辅助末端：只保留引脚端的连接点，避免落线时多出第二个交点
            wire["aux_connect"] = True
        # 补默认导线属性（颜色/线宽/线型/线号）——优先用工具栏设置的默认值
        for k, v in self.default_wire.items():
            wire.setdefault(k, v)
        w = WireItem(wire, scene_ref=self)
        # 相连导线共用线号：新线无线号时，继承与之相接/共线重叠的已有导线的标注
        if (not str(w.wire.get("wire_designation") or "").strip()
                and not w.wire.get("aux_base")):
            for it in self.items():
                if (not isinstance(it, WireItem) or len(it._points) < 2
                        or len(w._points) < 2
                        or not str(it.wire.get("wire_designation") or "").strip()):
                    continue
                if WireItem._wires_joined(it, w):
                    for key in ("wire_designation", "annot_color", "annot_width"):
                        if it.wire.get(key) not in (None, ""):
                            w.wire[key] = it.wire.get(key)
                    # 继承到线号后立即建立标注子图元（否则要等下次几何变化才显示）
                    w._sync_annot_mark()
                    break
        if not w.has_geometry():
            return None
        self.addItem(w)
        # 画线后：首/尾段与已有导线共线重叠时，以相交部位作为新的起点/终点
        orig_refs = {k: w.wire.get(k) for k in ("a", "b")}
        try:
            w.trim_overlaps()
        except Exception:
            pass
        if not w.has_geometry():
            self.removeItem(w)
            return None
        # 新线与已有导线完全重合（首尾相连且整段重叠）→ 合并成同一根线：
        # 把新线端点的引脚/跨接名称交给已有导线，新线不再单独存在
        host = self._wire_host_for(w)
        if host is not None:
            try:
                host._inherit_pins_from(w)
                self.removeItem(w)
                host.refresh()
            except Exception:
                pass
            w = host
        else:
            # 同轴直线部分重叠 → 也合并成一根（以已有导线延长到并集）
            merged = self._merge_collinear_partial(w)
            if merged is not None:
                w = merged
        # 裁剪时被断开的引脚引用：若最终导线端点仍落在该引脚上，重新接回
        for ref in orig_refs.values():
            if not isinstance(ref, dict) or not ref.get("el"):
                continue
            if any(isinstance(w.wire.get(k), dict)
                   and w.wire.get(k).get("el") == ref.get("el")
                   and w.wire.get(k).get("pin") == ref.get("pin")
                   for k in ("a", "b")):
                continue
            try:
                w._bind_pin_ref_at_end(ref)
            except Exception:
                pass
        # 端点相接的两根线合并成一根折线；连接点处穿过的线拆成独立线（见 normalize_junctions）
        try:
            self.normalize_junctions()
        except Exception:
            pass
        self._pin_conn_cache = None
        self.update()          # 点位“已连接”颜色立即刷新
        self.mark_dirty()
        if self.undo_callback is not None:
            self.undo_callback({
                "op": "add_wire",
                "uid": w.wire["uid"],
                "wire_dict": _copy.deepcopy(w.wire),
                "before": before_wires,
                "after": _copy.deepcopy(self.serialize_wires()),
            })
        return w

    def _wire_host_for(self, w):
        """若 w 整段落在某根已有导线上（完全重叠）且引脚可转移，返回那根导线。"""
        for it in self.items():
            if not isinstance(it, WireItem) or it is w or len(it._points) < 2:
                continue
            if not _polyline_covered_by(w._points, it._points):
                continue
            if self._can_inherit_pins(w, it):
                return it
        return None

    @staticmethod
    def _straight_info(pts):
        """直线（两顶点）的轴向信息：(axis, coord, lo, hi, 首点是否低端)；非直线返回 None。"""
        if len(pts) != 2:
            return None
        p0, p1 = pts[0], pts[1]
        if abs(p0.y() - p1.y()) <= 0.6 and abs(p0.x() - p1.x()) > 0.6:
            return ("h", p0.y(), min(p0.x(), p1.x()), max(p0.x(), p1.x()), p0.x() <= p1.x())
        if abs(p0.x() - p1.x()) <= 0.6 and abs(p0.y() - p1.y()) > 0.6:
            return ("v", p0.x(), min(p0.y(), p1.y()), max(p0.y(), p1.y()), p0.y() <= p1.y())
        return None

    def _merge_collinear_partial(self, w):
        """两根同轴直线部分重叠（且依次首尾相接）→ 合并成一根，返回合并后的导线。

        只扩展自由端（有引脚的端点不移动），合并后另一根线被删除。
        """
        wi = self._straight_info(w._points)
        if wi is None:
            return None
        for it in self.items():
            if not isinstance(it, WireItem) or it is w:
                continue
            hi = self._straight_info(it._points)
            if hi is None or hi[0] != wi[0] or abs(hi[1] - wi[1]) > 0.6:
                continue
            lo, up = min(hi[2], wi[2]), max(hi[3], wi[3])
            gap = min(hi[3], wi[3]) - max(hi[2], wi[2])
            if gap < -0.8:
                continue        # 两段之间还有空隙，不算同一根线
            need_lo = lo < hi[2] - 0.8
            need_hi = up > hi[3] + 0.8
            if not need_lo and not need_hi:
                continue        # 新线整根落在已有导线上（由 _wire_host_for 处理）
            low_key = "a" if hi[4] else "b"
            high_key = "b" if hi[4] else "a"
            if need_lo and it.wire.get(low_key):
                continue        # 该端有引脚，不能延长
            if need_hi and it.wire.get(high_key):
                continue
            # 新线的引脚必须落在并集端点上，否则合并后会丢失引脚连接
            ok = True
            for k in ("a", "b"):
                ref = w.wire.get(k)
                if not isinstance(ref, dict) or not ref.get("el"):
                    continue
                pos = w._end_pos(k)
                s = pos.x() if wi[0] == "h" else pos.y()
                c = pos.y() if wi[0] == "h" else pos.x()
                if abs(c - hi[1]) > 1.2 or min(abs(s - lo), abs(s - up)) > 1.2:
                    ok = False
                    break
                if abs(s - lo) <= 1.2 and it.wire.get(low_key):
                    ok = False
                    break
                if abs(s - up) <= 1.2 and it.wire.get(high_key):
                    ok = False
                    break
            if not ok:
                continue
            first, last = (lo, up) if hi[4] else (up, lo)
            if hi[0] == "h":
                it.wire["points"] = [[round(first, 1), round(hi[1], 1)],
                                     [round(last, 1), round(hi[1], 1)]]
            else:
                it.wire["points"] = [[round(hi[1], 1), round(first, 1)],
                                     [round(hi[1], 1), round(last, 1)]]
            it.refresh()
            try:
                it._inherit_pins_from(w)
                it.refresh()
            except Exception:
                pass
            self.removeItem(w)
            self.invalidate_wire_crossings()
            return it
        return None

    # ---------- 端点相接合并 / 穿越点拆分（整理导线端点关系） ----------
    JOIN_TOL = 1.2

    @staticmethod
    def _simplify_point_list(pts):
        """去掉重复点与共线的中间折点（拉直后不再保留多余的拐角）。"""
        out = []
        for p in pts:
            q = [float(p[0]), float(p[1])]
            if out and abs(q[0] - out[-1][0]) < 0.6 and abs(q[1] - out[-1][1]) < 0.6:
                continue
            out.append(q)
        i = 1
        while i < len(out) - 1:
            p0, p1, p2 = out[i - 1], out[i], out[i + 1]
            same_v = abs(p0[0] - p1[0]) < 0.6 and abs(p1[0] - p2[0]) < 0.6
            same_h = abs(p0[1] - p1[1]) < 0.6 and abs(p1[1] - p2[1]) < 0.6
            if same_v or same_h:
                del out[i]
                continue
            i += 1
        return out

    def _simplify_wire(self, w):
        """导线：去掉共线中间折点（拖动拉直后拐点自动消失）。"""
        pts = w.wire.get("points") or []
        if len(pts) < 3:
            return False
        new = self._simplify_point_list(pts)
        if len(new) < 2 or len(new) == len(pts):
            return False
        w.wire["points"] = [[round(p[0], 1), round(p[1], 1)] for p in new]
        w.refresh()
        return True

    def normalize_junctions(self, max_pass=3):
        """整理导线端点关系（画线结束 / 拖动结束 / 合并后调用）。

        规则：
          1) 共线折点去掉 —— 折弯被拉直后自动成为一根直段；
          2) 两根线只在端点相遇（该点没有第三根线、也没有线从中间穿过）→ 合成一根折线；
          3) 该点有线从中间穿过、或还有别的线端 → 把穿过的线在该点断成两根独立的线。
        """
        if getattr(self, "read_only", False):
            return
        for w in list(self.items()):
            if isinstance(w, WireItem) and not w.wire.get("locked"):
                self._simplify_wire(w)
        self._merging = True
        try:
            for _ in range(max_pass):
                if not self._junction_pass():
                    break
        finally:
            self._merging = False
        self.invalidate_wire_crossings()
        self.update()

    def _junction_pass(self):
        wires = [it for it in self.items()
                 if isinstance(it, WireItem) and len(it._points) >= 2
                 and not it.wire.get("locked")]
        if len(wires) < 2:
            return False
        ends = []
        for w in wires:
            for k in ("a", "b"):
                if w.wire.get("aux_connect") and k == "b":
                    continue        # 辅助接线的远端不参与连接点判定
                p = w._end_pos(k)
                if p is not None:
                    ends.append((p, w, k))
        clusters = []          # [(QPointF, [(wire, k)])]
        for p, w, k in ends:
            for c in clusters:
                if _same_pt(c[0], p, self.JOIN_TOL):
                    c[1].append((w, k))
                    break
            else:
                clusters.append((p, [(w, k)]))
        changed = False
        for cp, group in clusters:
            uniq = []
            seen = set()
            for w, k in group:
                if id(w) in seen:
                    continue
                seen.add(id(w))
                uniq.append((w, k))
            live = [(w, k) for w, k in uniq if w.scene() is self]
            if not live:
                continue
            # 该点是否有其它导线从中间穿过（折点或段内）
            passers = []
            for w in wires:
                if any(w is x[0] for x in live) or w.scene() is not self:
                    continue
                idx = self._path_point_index(w, cp)
                if idx is not None:
                    passers.append((w, idx))
            if len(live) == 2 and not passers:
                if self._merge_endpoint_pair(live[0][0], live[0][1],
                                             live[1][0], live[1][1]):
                    changed = True
                continue
            # 连接点（T 型/分支）：经过该点的线拆成独立的线
            for w, idx in passers:
                if self._split_wire_at(w, cp, idx):
                    changed = True
        return changed

    @staticmethod
    def _path_point_index(w, p):
        """p 落在导线 w 路径的内部（折点或段内）→ 返回插入/命中索引；端点或不在线上 → None。"""
        pts = w._points
        if len(pts) < 2:
            return None
        for i in range(1, len(pts) - 1):
            if _same_pt(pts[i], p, 1.2):
                return i
        for i in range(len(pts) - 1):
            if _pt_on_segment(pts[i], pts[i + 1], p, 1.2):
                return i + 1
        return None

    def _merge_endpoint_pair(self, w1, k1, w2, k2):
        """两根线在公共端点（均为自由端）处接成一根折线；w1 保留、w2 删除。"""
        if w1 is w2 or w1.scene() is not self or w2.scene() is not self:
            return False
        if w1.wire.get(k1) or w2.wire.get(k2):
            return False        # 引脚端点不能变成折线内部的拐点
        a1 = [list(q) for q in (w1.wire.get("points") or [])]
        a2 = [list(q) for q in (w2.wire.get("points") or [])]
        if not a1 or not a2:
            return False
        if k1 == "b":
            seq1, a_ref = a1, w1.wire.get("a")
        else:
            seq1, a_ref = list(reversed(a1)), w1.wire.get("b")
        if k2 == "a":
            seq2, b_ref = a2, w2.wire.get("b")
        else:
            seq2, b_ref = list(reversed(a2)), w2.wire.get("a")
        pts = self._simplify_point_list(seq1 + seq2)
        if len(pts) < 2:
            return False
        cand = [QPointF(p[0], p[1]) for p in pts]
        # 合并后与第三条线共线重叠 / 自身折返重叠 → 不合并（避免出现压线或尖角
        others = [it for it in self.items()
                  if isinstance(it, WireItem) and it is not w1 and it is not w2
                  and len(it._points) >= 2]
        for it in others:
            if _polyline_overlaps(cand, it._points, tol=1.5):
                return False
        if _path_self_overlaps(cand):
            return False
        w1.wire["points"] = [[round(p[0], 1), round(p[1], 1)] for p in pts]
        w1.wire["a"] = dict(a_ref) if isinstance(a_ref, dict) else None
        w1.wire["b"] = dict(b_ref) if isinstance(b_ref, dict) else None
        if not w1.wire.get("cross_ref") and w2.wire.get("cross_ref"):
            w1.wire["cross_ref"] = w2.wire.get("cross_ref")
            if w2.wire.get("cross_ref_pos"):
                w1.wire["cross_ref_pos"] = list(w2.wire["cross_ref_pos"])
        # 线号/标注属性：w1 缺失则继承 w2（合并成一根后线号不能丢）
        for key in ("wire_designation", "annot_color", "annot_width"):
            if w1.wire.get(key) in (None, "") and w2.wire.get(key) not in (None, ""):
                w1.wire[key] = w2.wire.get(key)
        # 显式线标位置：两段上的线标合并保留
        if isinstance(w2.wire.get("annot_marks"), list):
            base = w1.wire.get("annot_marks")
            marks = list(base) if isinstance(base, list) else []
            for m in w2.wire["annot_marks"]:
                if m not in marks:
                    marks.append(list(m) if isinstance(m, (list, tuple)) else m)
            w1.wire["annot_marks"] = marks
        self.removeItem(w2)
        w1.refresh()
        return True

    def _split_wire_at(self, w, p, idx=None, manual=False):
        """把导线 w 在 p 处断成两根独立的导线（p 在路径内部）。

        manual=True 时表示用户在已选中的线上再次点击 → 生成“中断点”，
        两段都记录中断点百分比，线束图据此把电缆分段。
        """
        if w.scene() is not self or w.wire.get("locked"):
            return False
        full = [QPointF(q) for q in w._points]
        if idx is None:
            idx = self._path_point_index(w, p)
        if idx is None or idx <= 0 or idx >= len(full):
            return False
        if not _same_pt(full[idx], p):
            full.insert(idx, QPointF(p))
        if idx >= len(full) - 1:
            return False
        part1, part2 = full[:idx + 1], full[idx:]
        if len(part1) < 2 or len(part2) < 2:
            return False
        pe_a = w._pin_end(w.wire.get("a"))
        pe_b = w._pin_end(w.wire.get("b"))
        a_pos = pe_a[0] if pe_a else None
        b_pos = pe_b[0] if pe_b else None
        a_ref = w.wire.get("a") if _same_pt(part1[0], a_pos) else None
        b_ref = w.wire.get("b") if _same_pt(part2[-1], b_pos) else None
        # 除几何/端点/跨接名外全部属性随两段复制：wire_designation / annot_color /
        # annot_width 也在其中，保证拆分后各段仍保留线号与标注信息
        attrs = {k: v for k, v in w.wire.items()
                 if k not in ("points", "a", "b", "uid", "cross_ref", "cross_ref_pos")}
        # 显式线标：按落点所在段分配，避免两段都重复画同一个线标
        all_marks = w.wire.get("annot_marks")
        marks1, marks2 = None, None
        if isinstance(all_marks, list):
            marks1, marks2 = [], []
            for m in all_marks:
                try:
                    q = QPointF(float(m[0]), float(m[1]))
                except (TypeError, ValueError, IndexError):
                    continue
                target = marks1 if _dist_to_polyline(part1, q) <= _dist_to_polyline(part2, q) \
                    else marks2
                target.append([float(m[0]), float(m[1])])
        xr_name = w.wire.get("cross_ref")
        xr_pos = w.wire.get("cross_ref_pos")
        p1_has_xr = True
        if xr_name and xr_pos:
            try:
                xr = QPointF(float(xr_pos[0]), float(xr_pos[1]))
            except (TypeError, ValueError):
                xr = None
            p1_has_xr = (xr is not None
                         and _dist_to_polyline(part1, xr) <= _dist_to_polyline(part2, xr))

        def _make(pts, ref_a, ref_b, with_xr, marks=None):
            body = list(pts)
            if ref_a is not None and body:
                body = body[1:]
            if ref_b is not None and body:
                body = body[:-1]
            data = dict(attrs)
            data["uid"] = uuid.uuid4().hex
            data["a"] = dict(ref_a) if isinstance(ref_a, dict) else None
            data["b"] = dict(ref_b) if isinstance(ref_b, dict) else None
            data["points"] = [[round(q.x(), 1), round(q.y(), 1)] for q in body]
            if marks is not None:
                data["annot_marks"] = [list(m) for m in marks]
            if with_xr and xr_name:
                data["cross_ref"] = xr_name
                if xr_pos:
                    data["cross_ref_pos"] = list(xr_pos)
            return WireItem(data, scene_ref=self)

        it1 = _make(part1, a_ref, None, p1_has_xr, marks1)
        it2 = _make(part2, None, b_ref, not p1_has_xr, marks2)
        if not it1.has_geometry() or not it2.has_geometry():
            return False
        if manual:
            # 中断点：记录比例（沿折线 0~1），两段共享同一份列表，线束图据此分段
            total = 0.0
            for q1, q2 in zip(full, full[1:]):
                total += math.hypot(q2.x() - q1.x(), q2.y() - q1.y())
            frac = 0.5
            if total > 1e-6:
                acc = 0.0
                for q1, q2 in zip(full[:idx], full[1:idx + 1]):
                    acc += math.hypot(q2.x() - q1.x(), q2.y() - q1.y())
                frac = max(0.05, min(0.95, acc / total))
            old = []
            for v in w.wire.get("break_fracs") or []:
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
                if 0 < v < 1:
                    old.append(round(v, 3))
            fracs = sorted(set(old + [round(frac, 3)]))
            marks = [[round(p.x(), 1), round(p.y(), 1)]]
            for m in w.wire.get("break_marks") or []:
                if isinstance(m, (list, tuple)) and len(m) >= 2:
                    marks.append([float(m[0]), float(m[1])])
            for it in (it1, it2):
                it.wire["break_fracs"] = list(fracs)
                it.wire["break_marks"] = [list(m) for m in marks]
        self.addItem(it1)
        self.addItem(it2)
        self.removeItem(w)
        it1.refresh()
        it2.refresh()
        return True

    @staticmethod
    def _can_inherit_pins(w, host):
        """w 的引脚端点是否都能落到 host 的自由端点上（合并后才不会丢失引脚连接）。"""
        for k in ("a", "b"):
            ref = w.wire.get(k)
            if not isinstance(ref, dict) or not ref.get("el"):
                continue
            pos = w._end_pos(k)
            if pos is None:
                return False
            ok = False
            for kk in ("a", "b"):
                if host.wire.get(kk):
                    continue
                p = host._end_pos(kk)
                if p is None:
                    continue
                if abs(p.x() - pos.x()) <= 1.2 and abs(p.y() - pos.y()) <= 1.2:
                    ok = True
                    break
            if not ok:
                return False
        return True

    def _line_anchor(self):
        """画线当前锚点（最后一个折点，没有折点时用起点）。"""
        if self._line_pts:
            return self._line_pts[-1]
        if self._line_start is not None:
            return self._line_start.get("pos")
        return None

    def set_ortho_mode(self, on):
        """正交模式：画线只能水平/竖直；关闭时保留原有轴向容错逻辑。"""
        self.ortho_mode = bool(on)
        self.update()

    def _axis_lock_point(self, anchor, p):
        """画线轴向容错：以锚点为起点，近似水平/垂直的落点自动拉直。

        只有横向位移为主（|dx| >= |dy|）时才锁定 y；纵向位移为主时才锁定 x，
        避免把斜线的两个分量都强行拉直。
        正交模式下无条件锁定到与锚点同一轴，不受 AXIS_TOL 限制。
        """
        if anchor is None or p is None:
            return p
        dx = p.x() - anchor.x()
        dy = p.y() - anchor.y()
        if getattr(self, "ortho_mode", False):
            if abs(dx) >= abs(dy):
                return QPointF(p.x(), anchor.y())
            return QPointF(anchor.x(), p.y())
        if abs(dy) <= AXIS_TOL and abs(dx) >= abs(dy):
            return QPointF(p.x(), anchor.y())
        if abs(dx) <= AXIS_TOL and abs(dy) > abs(dx):
            return QPointF(anchor.x(), p.y())
        return QPointF(p)

    @staticmethod
    def _axis_point_on_wire(w, anchor, aim):
        """取导线上的落点，优先与锚点同轴，避免落线后多出无用拐点和短残段。"""
        if anchor is not None:
            hsegs, vsegs = w._collect_segments(w._points)
            for hy, x1, x2 in hsegs:
                if (abs(hy - anchor.y()) <= 0.6
                        and min(x1, x2) - 0.6 <= aim.x() <= max(x1, x2) + 0.6):
                    return QPointF(aim.x(), hy)
            for vx, y1, y2 in vsegs:
                if (abs(vx - anchor.x()) <= 0.6
                        and min(y1, y2) - 0.6 <= aim.y() <= max(y1, y2) + 0.6):
                    return QPointF(vx, aim.y())
        return w.nearest_on_path(aim)

    def _finish_wire(self, end_pin=None):
        """结束当前画线：起点可为引脚或自由点，中途折点来自连续点击。"""
        start = self._line_start
        pts = []
        for p in self._line_pts:
            if not pts or abs(p.x() - pts[-1].x()) > 0.01 or abs(p.y() - pts[-1].y()) > 0.01:
                pts.append(p)
        self._line_start = None
        self._line_pts = []
        self._line_hover = None
        self._end_snap = None
        if start is None:
            if len(pts) < 2:
                self.update()
                return None
        elif not pts and end_pin is None:
            self.update()
            return None
        w = self.add_wire(start, end_pin, pts, mode=self.mode)
        self.update()
        return w

    # ---------- 绘制 ----------
    def drawBackground(self, painter, rect):
        # 工作区底色与纸面区分：图纸外为浅灰（深色主题为深灰），突出图框边界
        if self.pdf_export_mode:
            painter.fillRect(rect, INK("#ffffff"))
        else:
            painter.fillRect(rect, QColor("#171d25") if DARK_CANVAS else QColor("#e7ecf3"))
        fr, fi = self.frame_rect, self.frame_inner
        if fr.isNull() or fi is None:
            return

        if not self.pdf_export_mode:
            # 纸面投影，让图纸像一张纸浮在工作区上
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(10, 20, 35, 30) if not DARK_CANVAS
                             else QColor(0, 0, 0, 90))
            painter.drawRoundedRect(fr.adjusted(2, 3, 4, 6), 3, 3)
        painter.fillRect(fr, INK("#ffffff"))

        # 导出 PDF：只画图框，不画背景网格（网格线打印出来是灰底噪点）
        if not self.pdf_export_mode:
            # 图框内网格
            major = GRID * 5
            painter.setClipRect(fi)
            grid_minor = QColor(255, 255, 255, 26) if DARK_CANVAS else QColor(0, 0, 0, 16)
            grid_major = QColor(255, 255, 255, 54) if DARK_CANVAS else QColor(0, 0, 0, 38)
            painter.setPen(QPen(grid_minor, 0.6))
            x = math.ceil(fi.left() / GRID) * GRID
            while x <= fi.right():
                if x % major != 0:
                    painter.drawLine(QPointF(x, fi.top()), QPointF(x, fi.bottom()))
                x += GRID
            y = math.ceil(fi.top() / GRID) * GRID
            while y <= fi.bottom():
                if y % major != 0:
                    painter.drawLine(QPointF(fi.left(), y), QPointF(fi.right(), y))
                y += GRID
            painter.setPen(QPen(grid_major, 0.6))
            x = math.ceil(fi.left() / major) * major
            while x <= fi.right():
                painter.drawLine(QPointF(x, fi.top()), QPointF(x, fi.bottom()))
                x += major
            y = math.ceil(fi.top() / major) * major
            while y <= fi.bottom():
                painter.drawLine(QPointF(fi.left(), y), QPointF(fi.right(), y))
                y += major
            painter.setClipping(False)

        self._draw_frame(painter)

    def _draw_frame(self, painter):
        """EPLAN 风格图框：外框、内框、列号/行字母、标题栏、柜内柜外分隔线。"""
        fr, fi = self.frame_rect, self.frame_inner
        cfg = self.frame_cfg
        pen = QPen(INK("#212121"), 1.6)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(fr)
        painter.setPen(QPen(INK("#212121"), 1.0))
        painter.drawRect(fi)

        cols = max(1, int(cfg.get("cols", 8)))
        rows = max(1, int(cfg.get("rows", 6)))
        f = QFont()
        f.setPointSizeF(8)
        painter.setFont(f)

        # 列号（顶/底），在内框与边框之间的留白带中
        col_w = fi.width() / cols
        for i in range(cols):
            label = str(i + 1)
            cx = fi.left() + (i + 0.5) * col_w
            painter.drawText(QRectF(cx - 20, fr.top() + 1, 40, FRAME_MARGIN - 2),
                             Qt.AlignmentFlag.AlignCenter, label)
            painter.drawText(QRectF(cx - 20, fr.bottom() - FRAME_MARGIN + 1, 40, FRAME_MARGIN - 2),
                             Qt.AlignmentFlag.AlignCenter, label)
            if i > 0:
                painter.drawLine(QPointF(fi.left() + i * col_w, fr.top()),
                                 QPointF(fi.left() + i * col_w, fi.top()))
                painter.drawLine(QPointF(fi.left() + i * col_w, fi.bottom()),
                                 QPointF(fi.left() + i * col_w, fr.bottom()))
        # 行字母（左/右）
        row_h = fi.height() / rows
        for i in range(rows):
            label = chr(ord("A") + i) if i < 26 else str(i + 1)
            cy = fi.top() + (i + 0.5) * row_h
            painter.drawText(QRectF(fr.left() + 1, cy - 10, FRAME_MARGIN - 2, 20),
                             Qt.AlignmentFlag.AlignCenter, label)
            painter.drawText(QRectF(fr.right() - FRAME_MARGIN + 1, cy - 10, FRAME_MARGIN - 2, 20),
                             Qt.AlignmentFlag.AlignCenter, label)
            if i > 0:
                painter.drawLine(QPointF(fr.left(), fi.top() + i * row_h),
                                 QPointF(fi.left(), fi.top() + i * row_h))
                painter.drawLine(QPointF(fi.right(), fi.top() + i * row_h),
                                 QPointF(fr.right(), fi.top() + i * row_h))

        # 柜子分界线：用户右键添加，可多条、不同柜子，柜内可指定在上或在下
        f2 = QFont()
        f2.setPointSizeF(9)
        f2.setBold(True)
        for d in self.dividers:
            painter.setPen(QPen(QColor("#c62828"), 2.2))
            painter.drawLine(QPointF(fi.left(), d["y"]), QPointF(fi.right(), d["y"]))
            inside_top = d.get("inside_side") != "bottom"
            above, below = (i18n.tr("柜内"), i18n.tr("柜外")) if inside_top \
                else (i18n.tr("柜外"), i18n.tr("柜内"))
            painter.setFont(f2)
            painter.setPen(QPen(INK("#1565c0")))
            painter.drawText(QPointF(fi.left() + 8, d["y"] - 7), above)
            painter.setPen(QPen(INK("#2e7d32")))
            painter.drawText(QPointF(fi.left() + 8, d["y"] + 18), below)
            title = d["cabinet_name"] or ""
            if d["label"]:
                title = f"{title} · {d['label']}" if title else d["label"]
            if title:
                painter.setPen(QPen(QColor("#c62828")))
                painter.drawText(QPointF(fi.right() - 220, d["y"] - 7), title)

        # 标题栏（内框右下角）；宽高可由用户在图框设置中自定义
        try:
            tb_w = float(cfg.get("tb_w") or 470.0)
            tb_h = float(cfg.get("tb_h") or 92.0)
        except (TypeError, ValueError):
            tb_w, tb_h = 470.0, 92.0
        tb_w = max(120.0, min(tb_w, fi.width() * 0.75))
        tb_h = max(40.0, min(tb_h, fi.height() * 0.5))
        tb = QRectF(fi.right() - tb_w, fi.bottom() - tb_h, tb_w, tb_h)
        painter.setPen(QPen(INK("#212121"), 1.0))
        painter.setBrush(QBrush(INK("#ffffff")))
        painter.drawRect(tb)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        r1 = QRectF(tb.left(), tb.top(), tb.width() * 0.62, tb.height() * 0.42)
        r2 = QRectF(tb.left() + tb.width() * 0.62, tb.top(), tb.width() * 0.38, tb.height() * 0.42)
        r3 = QRectF(tb.left(), tb.top() + tb.height() * 0.42, tb.width() * 0.34, tb.height() * 0.58)
        r4 = QRectF(tb.left() + tb.width() * 0.34, tb.top() + tb.height() * 0.42,
                    tb.width() * 0.33, tb.height() * 0.58)
        r5 = QRectF(tb.left() + tb.width() * 0.67, tb.top() + tb.height() * 0.42,
                    tb.width() * 0.33, tb.height() * 0.58)
        for r in (r1, r2, r3, r4, r5):
            painter.drawRect(r)
        f3 = QFont()
        f3.setPointSizeF(8)
        painter.setFont(f3)
        painter.setPen(QPen(INK("#212121")))

        def cell(rect, title, value):
            painter.setPen(QPen(QColor("#888888")))
            painter.drawText(rect.adjusted(5, 2, -4, -4),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, title)
            painter.setPen(QPen(INK("#212121")))
            painter.drawText(rect.adjusted(5, 14, -4, -2),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, value)

        cell(r1, i18n.tr("项目名称"), str(cfg.get("project", "")))
        cell(r2, i18n.tr("图号"), str(cfg.get("drawing_no", "")))
        cell(r3, i18n.tr("设计"), str(cfg.get("designer", "")))
        cell(r4, i18n.tr("审核"), str(cfg.get("checker", "")))
        cell(r5, i18n.tr("日期 / 页名"), f"{cfg.get('date', '')}   {self.page_name}")

    def drawForeground(self, painter, rect):
        """前景绘制：正式版说明 + CAD 框选矩形 + line 模式下的悬停/预览线。"""
        # 正式版图纸：图框顶部说明（名称 + 无法修改提醒）
        if self.archive_banner:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            f = QFont()
            f.setPointSizeF(11.0)
            f.setBold(True)
            painter.setFont(f)
            painter.setPen(QPen(INK("#c62828")))
            band = QRectF(self.frame_rect.left() + 10, self.frame_rect.top() + 4,
                          self.frame_rect.width() - 20, 22)
            painter.drawText(
                band, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                i18n.trf("{banner}｜本图为正式版图纸，无法修改", banner=self.archive_banner))
            painter.setPen(QPen(INK("#c62828"), 1.2))
            painter.drawLine(QPointF(band.left(), band.bottom() + 1),
                             QPointF(band.right(), band.bottom() + 1))
        # 移动导线时的重叠警告：红色点画线（该位置不允许停放）
        if self.overlap_preview:
            pen = QPen(INK("#d32f2f"), 3.0, Qt.PenStyle.DashDotLine)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for p1, p2 in self.overlap_preview:
                painter.drawLine(p1, p2)
        # 并线连接点：同一位置有 ≥2 根导线端点 → 画实心连接点
        self._draw_junction_dots(painter)
        # CAD 框选矩形（前景绘制，虚线）
        if self._rubberband_active and not self._rubberband_rect.isNull():
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            if self._rubberband_touching:
                # 往左上拖：绿色框（交集即选中）
                pen_color = INK("#2e7d32")
                fill = QColor(46, 125, 50, 30)
            else:
                # 往右下拖：蓝色框（完全包含才选中）
                pen_color = INK("#1565c0")
                fill = QColor(21, 101, 192, 28)
            pen = QPen(pen_color, 1.2, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(QBrush(fill))
            painter.drawRect(self._rubberband_rect)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # crossref 模式：捕捉到线束末尾 → 末尾显示蓝色方框
        if self.mode == "crossref" and self._xr_snap is not None:
            sp = self._xr_snap[1]
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setPen(QPen(INK("#1565c0"), 2.0))
            painter.setBrush(QBrush(QColor(33, 150, 243, 70)))
            painter.drawRect(QRectF(sp.x() - 5, sp.y() - 5, 10, 10))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 画线 / 拖动端点：捕捉到线束首/尾端 → 显示蓝色捕捉方框
        if self._end_snap is not None:
            sp = self._end_snap
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setPen(QPen(INK("#1565c0"), 2.0))
            painter.setBrush(QBrush(QColor(33, 150, 243, 70)))
            painter.drawRect(QRectF(sp.x() - 5, sp.y() - 5, 10, 10))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 放置 / 拖动吸附：靠近导线时在导线上画方框帮助定位
        for sp in (self._drag_snap, self._place_snap):
            if sp is None:
                continue
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setPen(QPen(INK("#1565c0"), 2.0))
            painter.setBrush(QBrush(QColor(33, 150, 243, 70)))
            painter.drawRect(QRectF(sp.x() - 5, sp.y() - 5, 10, 10))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 同高对齐：拖动 / 放置时画横向橙色虚线，方便同一横线上排点
        for guide in (self._align_guide, self._place_align_guide):
            if guide is None:
                continue
            y, x1, x2 = guide
            pen = QPen(INK("#fb8c00"), 1.4, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(x1 - 14, y), QPointF(x2 + 14, y))

        # 同列对齐：拖动 / 放置时画竖向橙色虚线，方便同一竖列上排点
        for guide in (self._align_guide_v, self._place_align_guide_v):
            if guide is None:
                continue
            x, y1, y2 = guide
            pen = QPen(INK("#fb8c00"), 1.4, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(x, y1 - 14), QPointF(x, y2 + 14))

        # 矩形 / 椭圆工具：拖拽中的预览（线色/线型/填充色与生成后的图形一致）
        if self._shape_start is not None and self._shape_end is not None:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            r = QRectF(self._shape_start, self._shape_end).normalized()
            dw = self.default_wire
            pen = QPen(INK(dw.get("color") or "#212121"),
                       float(dw.get("line_width", 1.6) or 1.6))
            pen.setStyle(_LINE_TYPE_MAP.get(str(dw.get("line_type") or "solid"),
                                            Qt.PenStyle.SolidLine))
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self.mode == "ellipse":
                painter.drawEllipse(r)
            else:
                painter.drawRect(r)

        # terminal_place 模式：光标旁显示下一个待放置的端子点位
        if self.mode == "terminal_place":
            self._draw_terminal_hint(painter)

        # line 模式：悬停引脚高亮 + 已点击折点到光标的直角预览 + 起止提示
        if self.mode != "line":
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 悬停引脚高亮
        if self._line_hover is not None:
            painter.setPen(QPen(INK("#1565c0"), 1.6))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(self._line_hover["pos"], 7.0, 7.0)
        # 起点提示
        if self._line_start is not None:
            s = self._line_start
            painter.setBrush(QBrush(QColor("#ff9800")))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(s["pos"], 4.0, 4.0)
        if self._line_start is None and not self._line_pts:
            return
        seq = []
        if self._line_start is not None:
            s = self._line_start
            if s.get("free"):
                seq.append(s["pos"])
            else:
                seq.append(s["pos"])
        seq += self._line_pts
        if self._line_hover is not None:
            h = self._line_hover
            seq.append(h["pos"])
        elif self._end_snap is not None:
            seq.append(self._end_snap)
        else:
            # 预览点与落点一致：同样套用轴向容错
            seq.append(self._axis_lock_point(self._line_anchor(),
                                             self._snap(self._mouse_pos)))
        painter.setPen(QPen(QColor("#c62828"), 1.6, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(ortho_path(seq))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#c62828")))
        for p in self._line_pts:
            painter.drawEllipse(p, 2.4, 2.4)
        self._draw_line_hud(painter)

    def set_terminal_hint(self, text):
        """设置端子放置模式光标旁的提示（例如“下一个：端子 1A”）。"""
        self._terminal_hint = str(text or "")
        self.update()

    def _draw_terminal_hint(self, painter):
        text = self._terminal_hint
        if not text:
            return
        s = self._view_scale()
        inv = 1.0 / s
        f = QFont()
        f.setPointSizeF(max(6.5, 8.8 * inv))
        fm = QFontMetricsF(f)
        w = fm.horizontalAdvance(text) + 14 * inv
        h = fm.height() + 8 * inv
        r = QRectF(self._mouse_pos.x() + 14 * inv, self._mouse_pos.y() + 12 * inv, w, h)
        # 吸附到导线时，提示框跟着吸附点走，避免与定位方框错位
        if self._place_snap is not None:
            r.moveTo(self._place_snap.x() + 14 * inv, self._place_snap.y() + 12 * inv)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(255, 255, 255, 240) if not DARK_CANVAS
                                else QColor(28, 34, 42, 240)))
        painter.drawRoundedRect(r, 4 * inv, 4 * inv)
        painter.setPen(QPen(QColor("#c62828"), 0.9 * inv))
        painter.drawRoundedRect(r, 4 * inv, 4 * inv)
        painter.setFont(f)
        painter.setPen(QPen(INK("#b71c1c")))
        painter.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

    def _view_scale(self):
        """当前视图缩放（用于让画线提示始终保持屏幕大小恒定）。"""
        for v in self.views():
            try:
                return max(0.15, float(v.transform().m11()))
            except Exception:
                continue
        return 1.0

    def _draw_line_hud(self, painter):
        """画线模式的即时提示：吸附标签 + 左下角操作指引（不随缩放变小）。"""
        s = self._view_scale()
        inv = 1.0 / s
        # 悬停到已有导线：橙色高亮，让用户清楚“点这里会并线到哪根线”
        if self._line_on_wire is not None and self._line_on_wire._points:
            pen = QPen(QColor(230, 120, 20, 170), 5.0 * inv)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline(self._line_on_wire._points)
        # 光标旁的吸附类型标签
        tag, tag_col = None, QColor("#607d8b")
        if self._line_hover is not None:
            tag, tag_col = i18n.tr("引脚吸附 · 点击即接线"), QColor("#1565c0")
        elif self._end_snap is not None:
            tag, tag_col = i18n.tr("端点吸附 · 自动相连"), QColor("#1565c0")
        elif self._line_on_wire is not None:
            tag, tag_col = i18n.tr("并线 · 在这里形成 T 型连接"), QColor("#e06b1f")
        if tag:
            f = QFont()
            f.setPointSizeF(max(6.0, 8.0 * inv))
            painter.setFont(f)
            fm = QFontMetricsF(f)
            tw, th = fm.horizontalAdvance(tag) + 14 * inv, fm.height() + 6 * inv
            anchor = self._mouse_pos
            r = QRectF(anchor.x() + 16 * inv, anchor.y() - th - 14 * inv, tw, th)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor(255, 255, 255, 235) if not DARK_CANVAS
                                    else QColor(30, 36, 44, 235)))
            painter.drawRoundedRect(r, 4 * inv, 4 * inv)
            painter.setPen(QPen(tag_col, 0.8 * inv))
            painter.drawRoundedRect(r, 4 * inv, 4 * inv)
            painter.setPen(QPen(tag_col))
            painter.drawText(r, Qt.AlignmentFlag.AlignCenter, tag)
        # 左下角操作指引卡片：随状态变化，明确“下一步做什么”
        views = self.views()
        if not views:
            return
        vis = views[0].mapToScene(views[0].viewport().rect()).boundingRect()
        if self._line_start is None and not self._line_pts:
            step = i18n.tr("第 1 步：单击确定起点（可落在引脚 / 线束端点 / 导线上）")
        else:
            n = len(self._line_pts)
            step = (i18n.trf("第 2 步：已加 {n} 个折点 · 继续单击加折点，", n=n)
                    + i18n.tr("双击 / 右键 / Enter 结束"))
        keys = i18n.tr("Backspace 撤销上一点   ·   Esc 退出画线")
        f1 = QFont()
        f1.setPointSizeF(max(6.0, 8.6 * inv))
        f1.setBold(True)
        f2 = QFont()
        f2.setPointSizeF(max(5.6, 7.6 * inv))
        fm1, fm2 = QFontMetricsF(f1), QFontMetricsF(f2)
        pad_x, pad_y = 14 * inv, 5 * inv
        w = max(fm1.horizontalAdvance(step), fm2.horizontalAdvance(keys)) + pad_x + 10 * inv
        h = fm1.height() + fm2.height() + pad_y * 2
        r = QRectF(vis.left() + 12 * inv, vis.bottom() - h - 12 * inv, w, h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(255, 255, 255, 240) if not DARK_CANVAS
                                else QColor(28, 34, 42, 240)))
        painter.drawRoundedRect(r, 6 * inv, 6 * inv)
        painter.setPen(QPen(QColor(224, 97, 28, 200), 0.9 * inv))
        painter.drawRoundedRect(r, 6 * inv, 6 * inv)
        # 左侧橙色竖条，突出“当前正在做什么”
        bar = QRectF(r.left(), r.top() + 4 * inv, 3 * inv, r.height() - 8 * inv)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#e0611c")))
        painter.drawRoundedRect(bar, 1.5 * inv, 1.5 * inv)
        r1 = QRectF(r.left() + pad_x, r.top() + pad_y,
                    r.width() - pad_x - 8 * inv, fm1.height())
        r2 = QRectF(r.left() + pad_x, r1.bottom(), r1.width(), fm2.height())
        painter.setFont(f1)
        painter.setPen(QPen(INK("#1b2430")))
        painter.drawText(r1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, step)
        painter.setFont(f2)
        painter.setPen(QPen(INK("#6b7684")))
        painter.drawText(r2, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, keys)

    # ---------- 连接点 / 交叉点框选 ----------
    def _draw_junction_dots(self, painter):
        """并线 / 分支处的实心连接点。

        导线在连接点被拆成多根独立线后，各段端点重合在同一位置；
        这里按端点聚类重新画出实心点，表示“这些线在电气上是连在一起的”。
        纯十字交叉（没有端点落在交点）不会画点。
        """
        buckets = {}
        for it in self.items():
            if not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            for k in ("a", "b"):
                p = it._end_pos(k)
                if p is None:
                    continue
                key = (int(round(p.x() / 4.0)), int(round(p.y() / 4.0)))
                b = buckets.get(key)
                if b is None:
                    b = buckets[key] = [set(), QPointF(p), False]
                b[0].add(id(it))
                if it.isSelected():
                    b[2] = True
        pts = [b[1] for b in buckets.values() if len(b[0]) >= 2 and not b[2]]
        if not pts:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(INK("#212121")))
        for p in pts:
            painter.drawEllipse(p, 3.0, 3.0)

    def _clear_sel_crossings(self):
        """清除所有线束上选中的交叉点标记。"""
        for it in self.items():
            if isinstance(it, WireItem) and getattr(it, "_sel_crossing", None):
                it._sel_crossing = None
                it.update()

    def _select_crossings_in(self, rect):
        """框选：把落在矩形内的交叉点标记为选中（同一线束取离框中心最近的一处）。"""
        if rect.isNull() or rect.width() < 1 or rect.height() < 1:
            return
        center = rect.center()
        for it in self.items():
            if not isinstance(it, WireItem):
                continue
            if it._crossings_dirty:
                it._compute_crossings()
            best = None
            for c in it._crossings:
                p = QPointF(c["pt"][0], c["pt"][1])
                if rect.contains(p):
                    d = math.hypot(p.x() - center.x(), p.y() - center.y())
                    if best is None or d < best[0]:
                        best = (d, c["key"])
            key = best[1] if best else None
            if it._sel_crossing != key:
                it._sel_crossing = key
                it.update()

    # ---------- 交互 ----------
    def mousePressEvent(self, event):
        if getattr(self, "read_only", False):
            # 读档查看：画布只读，不放置 / 不连线 / 不框选
            event.accept()
            return
        mode = self.mode
        # 选择 / 矩形 / 椭圆 / 文字 / 跨接块：按下即记录页面快照，
        # 松开时如内容有变化（拖动、新建图形、编辑属性等）统一入撤销栈
        self._mouse_snap_before = None
        if event.button() == Qt.MouseButton.LeftButton and mode in (
                "select", "rect", "ellipse", "text", "crossblock"):
            self._mouse_snap_before = self.page_state()
        if mode == "line":
            if event.button() == Qt.MouseButton.LeftButton:
                pos = event.scenePos()
                hit = self._pin_at(pos)
                end_snap = self._wire_end_snap_at(pos)
                on_wire = self._wire_at(pos, 10.0)
                if self._line_start is None and not self._line_pts:
                    # 起点：优先引脚，其次线束端点/已有连线（并线），最后空白自由点
                    if hit is not None:
                        # 点位压在导线上但尚未连接 → 询问是否直接连接到该线
                        if on_wire is not None and not self._pin_connected(hit, on_wire):
                            ans = QMessageBox.question(
                                None, i18n.tr("连接到导线"),
                                i18n.trf("点位 “{key}” 与一根导线重叠但尚未连接，\n"
                                         "是否将该点位连接到这根导线上？",
                                         key=hit['key']),
                                QMessageBox.StandardButton.Yes
                                | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.Yes)
                            if ans == QMessageBox.StandardButton.Yes:
                                self.connect_pin_to_wire(hit, on_wire)
                                self.update()
                                event.accept()
                                return
                        self._line_start = hit
                    elif end_snap is not None:
                        self._line_start = {"pos": QPointF(end_snap), "free": True}
                    elif on_wire is not None:
                        # 起点直接落在已有导线上 → 取线上最近点，保证真正并线
                        self._line_start = {
                            "pos": QPointF(on_wire.nearest_on_path(pos)), "free": True}
                    else:
                        self._line_start = {"pos": self._snap(pos), "free": True}
                elif hit is not None:
                    # 终点落在引脚上，结束本段
                    self._finish_wire(hit)
                elif end_snap is not None:
                    # 终点落在另一根线的首/尾端 → 精确对齐并结束本段（默认相连）
                    self._line_pts.append(QPointF(end_snap))
                    self._finish_wire(None)
                elif on_wire is not None:
                    # 终点落在已有连线上 → 并线（T 型连接），结束本段
                    # 落点优先与上一点同轴：否则会插入多余拐点，裁掉重叠尾巴后只剩一段短残线
                    self._line_pts.append(
                        self._axis_point_on_wire(on_wire, self._line_anchor(), self._snap(pos)))
                    self._finish_wire(None)
                else:
                    # 继续添加直角折点；共线的中途点先接受，落线后由简化逻辑合并
                    # 轴向容错：轻微偏移的落点自动吸附到与上一折点同轴
                    snap = self._snap(pos)
                    self._line_pts.append(self._axis_lock_point(self._line_anchor(), snap))
                self.update()
                event.accept()
                return
            # 右键不拦截：交给 SchematicView 处理拖动平移图纸，不打断画线
        if mode == "place":
            if event.button() == Qt.MouseButton.LeftButton:
                pos = event.scenePos()
                snap = self._place_snap if self._place_snap is not None else QPointF(pos)
                if self._place_snap is None:
                    snap = QPointF(round(pos.x() / GRID) * GRID,
                                   round(pos.y() / GRID) * GRID)
                    if self._place_align_guide is not None:
                        # 同高吸附：y 对齐到附近引脚中心
                        snap.setY(self._place_align_guide[0])
                    if self._place_align_guide_v is not None:
                        # 同列吸附：x 对齐到附近引脚中心
                        snap.setX(self._place_align_guide_v[0])
                self.place_device(self.pending_part, self.pending_device,
                                  QPointF(snap), pins_subset=self.pending_pins)
                event.accept()
                return
            if event.button() == Qt.MouseButton.RightButton:
                self.set_mode("select")
                event.accept()
                return

        # ---------- crossref 模式：点击导线设定跨接名称（优先捕捉线束末尾） ----------
        if mode == "crossref":
            if event.button() == Qt.MouseButton.LeftButton:
                pos = event.scenePos()
                snap = self._free_endpoint_at(pos)
                if snap is not None:
                    self.cross_ref_clicked.emit(snap[0], snap[1])
                else:
                    hit = self._wire_at(pos, 10.0)
                    if hit is not None:
                        self.cross_ref_clicked.emit(hit, QPointF(pos))
                self._xr_snap = None
                self.update()
                event.accept()
                return
            # 右键不拦截：交给 SchematicView 拖动平移；Esc 退出模式

        # ---------- terminal_place 模式：点击图纸放置下一个端子点位 ----------
        if mode == "terminal_place":
            if event.button() == Qt.MouseButton.LeftButton:
                pos = self._place_snap
                if pos is None:
                    # 没有导线吸附点 → 网格吸附；附近有同高/同列引脚则对齐到该位置
                    pos = QPointF(round(event.scenePos().x() / GRID) * GRID,
                                  round(event.scenePos().y() / GRID) * GRID)
                    if self._place_align_guide is not None:
                        pos.setY(self._place_align_guide[0])
                    if self._place_align_guide_v is not None:
                        pos.setX(self._place_align_guide_v[0])
                self.terminal_point_requested.emit(QPointF(pos))
                event.accept()
                return
            # 右键不拦截：交给 SchematicView 拖动平移图纸；命中已有图元也不影响

        # ---------- annotate 模式：点击导线 → 首次设置线号；已有线号则直接在点击处生成线标 ----------
        if mode == "annotate":
            if event.button() == Qt.MouseButton.LeftButton:
                hit = self._wire_at(event.scenePos(), 10.0)
                if hit is not None:
                    self.wire_annotate_requested.emit(hit, QPointF(event.scenePos()))
                event.accept()
                return
            # 右键不拦截：交给 SchematicView 拖动平移图纸；点击空白不退出

        # ---------- crossblock 模式：点击空白放置虚线方块，双击可编辑 ----------
        if mode == "crossblock":
            if event.button() == Qt.MouseButton.LeftButton:
                pos = event.scenePos()
                it = self.itemAt(pos, QTransform())
                if isinstance(it, CrossBlockItem):
                    super().mousePressEvent(event)   # 点击已有方块：走选择/拖动
                    return
                item = self.create_cross_block(pos)
                self.cross_block_edit.emit(item)
                self.update()
                event.accept()
                return
            if event.button() == Qt.MouseButton.RightButton:
                self.set_mode("select")
                event.accept()
                return

        # ---------- 矩形 / 椭圆模式：按住拖出图形，松手生成（与图形化点位编辑一致） ----------
        if mode in ("rect", "ellipse"):
            if event.button() == Qt.MouseButton.LeftButton:
                pos = self._snap(event.scenePos())
                self._shape_start = QPointF(pos)
                self._shape_end = QPointF(pos)
                self.update()
                event.accept()
                return
            if event.button() == Qt.MouseButton.RightButton:
                self.set_mode("select")
                event.accept()
                return

        # ---------- text 模式：点击空白放置文字备注，随后回到选择模式 ----------
        if mode == "text":
            if event.button() == Qt.MouseButton.LeftButton:
                hit = self.itemAt(event.scenePos(), QTransform())
                if isinstance(hit, TextNoteItem):
                    # 点中已有备注：选中它并回到选择模式（不再叠加新备注）
                    self.set_mode("select")
                    self.clearSelection()
                    hit.setSelected(True)
                    event.accept()
                    return
                item = self.create_text_note(event.scenePos())
                self.text_note_edit.emit(item)
                self.set_mode("select")
                event.accept()
                return
            if event.button() == Qt.MouseButton.RightButton:
                self.set_mode("select")
                event.accept()
                return

        # ---------- find 模式：单击导线 → 打开查找窗口，命中页面与导线绿色显示 ----------
        if mode == "find":
            if event.button() == Qt.MouseButton.LeftButton:
                # 只允许单根线：多选状态下的点击不生效
                selected = [it for it in self.selectedItems() if isinstance(it, WireItem)]
                hit = self._wire_at(event.scenePos(), 10.0)
                self.clearSelection()
                if len(selected) >= 2 or hit is None:
                    event.accept()
                    return
                hit.setSelected(True)
                self.wire_found.emit(hit)
                event.accept()
                return
            # 右键只用于拖动图纸平移（由视图处理），不退出查找模式
            event.accept()
            return

        # ---------- select 模式：CAD 框选 + 多选 WireItem 整体平移 ----------
        if mode == "select" and event.button() == Qt.MouseButton.LeftButton:
            pos = event.scenePos()
            # 再次点击已选中的导线 → 在该位置生成中断点（线束图据此分段）
            hit_wire = self._wire_at(pos, 8.0)
            last = getattr(self, "_last_wire_click", None)
            if (hit_wire is not None and last is not None
                    and last[0] == hit_wire.wire.get("uid")
                    and hit_wire.isSelected()
                    and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier)
                    and abs(pos.x() - last[1]) < 40 and abs(pos.y() - last[2]) < 40):
                self._last_wire_click = None
                if self._split_wire_at(hit_wire, pos, manual=True):
                    event.accept()
                    return
            self._last_wire_click = ((hit_wire.wire.get("uid"), pos.x(), pos.y())
                                     if hit_wire is not None else None)
            # 多选 WireItem 整体平移：已有 >=2 个 WireItem 被选中，鼠标在这些选中 WireItem 路径附近且没命中任何折点
            selected_wires = [it for it in self.selectedItems() if isinstance(it, WireItem)]
            # Ctrl 只负责多选，不启动整体平移
            if (len(selected_wires) >= 2
                    and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier)):
                # 如果鼠标命中任何一条的折点 → 让 WireItem 自己处理折点拖动（不进多选平移）
                hit_any_vertex = any(w._find_nearest_point(pos, 8.0) is not None for w in selected_wires)
                if not hit_any_vertex:
                    on_any_path = any(_dist_to_polyline(w._points, pos) <= 6.0 for w in selected_wires)
                    if on_any_path:
                        # 选中集合里只要有一根位置固定导线 → 整组禁止移动
                        if any(w.wire.get("locked") for w in selected_wires):
                            event.accept()
                            return
                        self._multi_drag_active = True
                        self._multi_drag_start = pos
                        self._multi_drag_snap = False
                        self._multi_drag_snap_saved = {
                            id(w): ([list(p) for p in w.wire.get("points") or []],
                                    list(w.wire.get("cross_ref_pos"))
                                    if w.wire.get("cross_ref_pos") else None)
                            for w in selected_wires
                        }
                        event.accept()
                        return
            # 框选：命中空白（scene.itemAt 返回 None）
            item_at = self.itemAt(pos, QTransform())
            if item_at is None:
                self._rubberband_active = True
                self._rubberband_start = pos
                self._rubberband_rect = QRectF(pos, pos)
                self._rubberband_touching = False
                self._rubberband_add = bool(
                    event.modifiers() & Qt.KeyboardModifier.ControlModifier)
                if self._rubberband_add:
                    self._rubberband_base_sel = list(self.selectedItems())
                else:
                    self._rubberband_base_sel = []
                    self._clear_sel_crossings()
                    self.clearSelection()
                self.update()
                event.accept()
                return
        # 其他情况（点到 DeviceItem、单 WireItem、或非 select 模式的默认交互）走基类
        if mode == "select":
            self._clear_sel_crossings()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if getattr(self, "read_only", False):
            event.accept()
            return
        if self.mode == "line" and event.button() == Qt.MouseButton.LeftButton:
            if self._line_start is not None or self._line_pts:
                self._finish_wire(None)
                event.accept()
                return
        # select 模式下双击导线 → 打开导线属性（颜色/线宽/线型/线号）
        if self.mode == "select" and event.button() == Qt.MouseButton.LeftButton:
            pos = event.scenePos()
            # 分界线优先命中：双击横线即可修改位置（不受下方图元干扰）
            d = self.divider_at(pos)
            if d is not None:
                self.divider_double_clicked.emit(d)
                event.accept()
                return
            it = self.itemAt(pos, QTransform())
            if isinstance(it, CrossRefPointItem):
                self.cross_point_edit.emit(it)   # 双击跨接点 → 改名 / 删除
                event.accept()
                return
            if isinstance(it, CrossBlockItem):
                self.cross_block_edit.emit(it)   # 双击跨接块 → 编辑名称/点位数
                event.accept()
                return
            if isinstance(it, TextNoteItem):
                self.text_note_edit.emit(it)     # 双击文字备注 → 修改内容
                event.accept()
                return
            if isinstance(it, WireAnnotItem):
                # 双击线标 → 与双击导线一致：打开线号修改框（可改线号，不新增线标）
                if it.owner is not None:
                    self.wire_double_clicked.emit(it.owner)
                event.accept()
                return
            if isinstance(it, WireItem):
                self.wire_double_clicked.emit(it)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        # crossref 模式：捕捉线束末尾并显示蓝色方框提示
        if self.mode == "crossref":
            self._xr_snap = self._free_endpoint_at(event.scenePos())
            self.update()
            super().mouseMoveEvent(event)
            return
        if self.mode in ("place", "terminal_place"):
            self._mouse_pos = event.scenePos()
            single = self.pending_pins is not None and len(self.pending_pins) == 1
            self._place_align_guide = None
            self._place_align_guide_v = None
            if self.mode == "terminal_place" or single:
                # 双向对齐监测：同时查找同高（y）与同列（x）的附近引脚
                other = self._nearest_pin_of_other(self._mouse_pos, ALIGN_TOL)
                other_x = self._nearest_pin_of_other_x(self._mouse_pos, ALIGN_TOL)
                guide_y = other[0].y() if other is not None else None
                guide_x = other_x[0].x() if other_x is not None else None
                # 导线吸附：垂直段 → 高度对齐到同高引脚；水平段 → x 对齐到同列引脚
                found = self._nearest_wire_point(self._mouse_pos, 12.0)
                if found is not None:
                    fp, fitem = found[0], found[1]
                    orient = fitem.segment_orientation_at(fp)
                    if guide_y is not None and orient == "v":
                        snap = QPointF(fp.x(), guide_y)
                    elif guide_x is not None and orient == "h":
                        snap = QPointF(guide_x, fp.y())
                    else:
                        snap = QPointF(fp)
                elif guide_x is not None or guide_y is not None:
                    # 无导线吸附：x 取同列对齐（否则网格），y 取同高对齐（否则网格）
                    x = (guide_x if guide_x is not None
                         else round(self._mouse_pos.x() / GRID) * GRID)
                    y = (guide_y if guide_y is not None
                         else round(self._mouse_pos.y() / GRID) * GRID)
                    snap = QPointF(x, y)
                else:
                    snap = None
                self._place_snap = snap
                if other is not None:
                    # 虚线区间至少覆盖同高引脚、当前鼠标与最终吸附点
                    xs = [self._mouse_pos.x(), other[0].x()]
                    if snap is not None:
                        xs.append(snap.x())
                    self._place_align_guide = (guide_y, min(xs), max(xs))
                if other_x is not None:
                    # 竖向虚线区间至少覆盖同列引脚、当前鼠标与最终吸附点
                    ys = [self._mouse_pos.y(), other_x[0].y()]
                    if snap is not None:
                        ys.append(snap.y())
                    self._place_align_guide_v = (guide_x, min(ys), max(ys))
            else:
                self._place_snap = None
            self.update()
            super().mouseMoveEvent(event)
            return
        if self.mode == "line":
            self._mouse_pos = event.scenePos()
            self._line_hover = self._pin_at(self._mouse_pos)
            # 悬停到另一根线的首/尾端 → 显示捕捉方框（点击即精确相连）
            self._end_snap = (self._wire_end_snap_at(self._mouse_pos)
                              if self._line_hover is None else None)
            # 悬停到已有导线上 → 高亮该线（点击 = 并线成 T 型连接）
            self._line_on_wire = (None if (self._line_hover is not None
                                          or self._end_snap is not None)
                                  else self._wire_at(self._mouse_pos))
            self.update()
            super().mouseMoveEvent(event)
            return
        # 矩形 / 椭圆：拖动中实时更新预览
        if self.mode in ("rect", "ellipse") and self._shape_start is not None:
            self._shape_end = self._snap(event.scenePos())
            self.update()
            event.accept()
            return
        # CAD 框选
        if self._rubberband_active:
            pos = event.scenePos()
            self._rubberband_rect = QRectF(self._rubberband_start, pos).normalized()
            # 方向判断：往左拖（左上）→ 绿色框 + 交集即选中；往右拖（右下）→ 蓝框 + 完全包含
            self._rubberband_touching = pos.x() < self._rubberband_start.x()
            if self._rubberband_rect.width() < 1 and self._rubberband_rect.height() < 1:
                # 矩形太小，先不动 selection
                self.update()
                event.accept()
                return
            # 根据方向决定 Intersects / Contains
            sel_mode = (Qt.ItemSelectionMode.IntersectsItemShape
                        if self._rubberband_touching
                        else Qt.ItemSelectionMode.ContainsItemShape)
            path = QPainterPath()
            path.addRect(self._rubberband_rect)
            self.setSelectionArea(
                path,
                Qt.ItemSelectionOperation.ReplaceSelection,
                sel_mode,
            )
            # Ctrl 框选：保留框选前已选中的对象（追加而不是替换）
            for it in self._rubberband_base_sel:
                if it.scene() is self:
                    it.setSelected(True)
            # 交叉点不是独立图元：框选矩形内的交叉点一并选中（蓝色圈提示，右键可改圆弧方向）
            self._select_crossings_in(self._rubberband_rect)
            self.update()
            event.accept()
            return
        # 多选 WireItem 整体平移
        if self._multi_drag_active:
            pos = event.scenePos()
            selected_wires = [it for it in self.selectedItems() if isinstance(it, WireItem)]
            if not selected_wires:
                self._multi_drag_active = False
                event.accept()
                return
            delta_raw = pos - self._multi_drag_start
            dx = round(delta_raw.x() / GRID) * GRID
            dy = round(delta_raw.y() / GRID) * GRID
            # 先检查目标位置是否与未参与移动的导线共线重叠；重叠则拒绝落位并红色警告
            moving = {id(w) for w in selected_wires}
            overlap = []
            for w in selected_wires:
                saved = self._multi_drag_snap_saved.get(id(w))
                if saved is None or len(saved[0]) < 2:
                    continue
                cand = [QPointF(p[0] + dx, p[1] + dy) for p in saved[0]]
                overlap.extend(w._overlaps_with_others(cand, exclude=moving))
            if overlap:
                self.set_overlap_preview(overlap)
                event.accept()
                return
            self.set_overlap_preview([])
            self._multi_drag_snap = True
            for w in selected_wires:
                if w.wire.get("locked"):
                    continue
                saved = self._multi_drag_snap_saved.get(id(w))
                if saved is None:
                    continue
                WireItem._translate_saved(w, dx, dy, saved[0], saved[1])
            self.mark_dirty()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        before, self._mouse_snap_before = self._mouse_snap_before, None
        if self._shape_start is not None:
            # 矩形 / 椭圆拖拽结束：生成图形，保持当前工具模式便于连续绘制
            p1 = self._shape_start
            p2 = self._shape_end if self._shape_end is not None else p1
            self._shape_start = None
            self._shape_end = None
            self.create_shape("ellipse" if self.mode == "ellipse" else "rect", p1, p2)
            self.update()
            self.push_page_undo(before, i18n.tr("新增图形"))
            event.accept()
            return
        if self._rubberband_active:
            self._rubberband_active = False
            self._rubberband_rect = QRectF()
            self._rubberband_add = False
            self._rubberband_base_sel = []
            self.update()
            self.push_page_undo(before, i18n.tr("框选"))
            event.accept()
            return
        if self._multi_drag_active:
            self._multi_drag_active = False
            self._multi_drag_snap = False
            moved = [it for it in self.selectedItems() if isinstance(it, WireItem)]
            self._multi_drag_snap_saved = {}
            self.set_overlap_preview([])
            # 与单根拖动一致：移动后裁掉压在其它导线上的尾巴，再整理连接点
            for w in moved:
                try:
                    if w.scene() is self and not w.wire.get("locked"):
                        w.trim_overlaps()
                except Exception:
                    pass
            try:
                self.normalize_junctions()
            except Exception:
                pass
            self.push_page_undo(before, i18n.tr("移动导线"))
            event.accept()
            return
        super().mouseReleaseEvent(event)
        # 选择模式下的图元拖动 / 属性拖拽等：内容有变化则整页快照入撤销栈
        self.push_page_undo(before, i18n.tr("移动图元"))

    def break_current_wire(self):
        """打断当前线束：结束正在画的导线并清空状态，仍留在画线模式。

        与画线模式下按 Enter 的行为完全一致，供主窗口全局快捷键调用。
        返回是否真的执行了打断（未处于画线模式时返回 False）。
        """
        if self.mode != "line":
            return False
        self._finish_wire(None)
        self.update()
        return True

    def keyPressEvent(self, event):
        if (event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete)
                and self.mode == "line"):
            # 画线中按 Backspace/Delete：撤销上一个折点（没有折点则撤销起点）
            if self._line_pts:
                self._line_pts.pop()
            elif self._line_start is not None:
                self._line_start = None
            self.update()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            if self.mode == "line":
                # Esc 中断画线：保留当前已画线段，然后退出画线模式
                if self._line_start is not None or self._line_pts:
                    self._finish_wire(None)
                self.set_mode("select")
                event.accept()
                return
            if self.mode in ("place", "crossref", "crossblock", "find", "text", "annotate",
                             "terminal_place"):
                self.set_mode("select")
                event.accept()
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.mode == "line":
            # Enter：结束当前导线并清空状态，仍留在画线模式，可立刻开始画下一条线
            self.break_current_wire()
            event.accept()
            return
        super().keyPressEvent(event)


class SchematicView(QGraphicsView):
    """支持滚轮缩放、中键/右键平移、框选的画布视图。"""

    context_requested = Signal(QPointF)      # 空白处右键（场景坐标）
    rename_part_requested = Signal(object)   # 请求重命名项目零部件（DeviceItem）
    dropped_part = Signal(str, QPointF)      # 从元件列表拖入：(payload, 场景坐标)
                                             # payload: "part:{id}" 或 "conn:{part_id}:{connector_id}"
    dropped_image = Signal(str, QPointF)     # 从图片素材库拖入：(asset_id, 场景坐标)

    def __init__(self, scene, parent=None):
        super().__init__(scene, parent)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)  # 关闭原生框选：scene 自实现 CAD 风格框选
        self.setAcceptDrops(True)
        # 全视口重绘：避免拖动零部件时旧像素残留（残影）
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self._panning = False
        self._pan_start = QPoint()
        # 右键：拖动平移图纸；单击（未拖动）弹出菜单
        self._rmb_press = None
        self._rmb_panning = False

    def apply_mode_cursor(self):
        """按场景当前模式统一设置视图与视口光标（平移结束后也用它恢复）。"""
        scene = self.scene()
        mode = getattr(scene, "mode", "select")
        if mode == "crossref":
            cur = _cross_ref_cursor()
        elif mode == "annotate":
            cur = _annot_cursor()
        elif mode == "terminal_place":
            cur = _terminal_cursor()
        elif mode == "find":
            cur = _find_cursor()
        elif mode in ("line", "crossblock"):
            cur = _line_cursor()
        elif mode in ("rect", "ellipse"):
            cur = QCursor(Qt.CursorShape.CrossCursor)
        elif mode == "text":
            cur = QCursor(Qt.CursorShape.IBeamCursor)
        elif mode == "place" and getattr(scene, "pending_part", None):
            cur = _place_cursor()
        else:
            cur = QCursor(Qt.CursorShape.ArrowCursor)
        self.setCursor(cur)
        self.viewport().setCursor(cur)

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        # 缩放范围限制：过度缩小会导致拖动零部件时"拖一点就在图纸上移动很大范围"
        # （1 屏幕像素 = 1/缩放 个场景像素；缩到 0.4 以下拖动会明显"发飘"）
        cur = self.transform().m11()
        if (factor > 1 and cur >= 8.0) or (factor < 1 and cur <= 0.4):
            event.accept()
            return
        self.scale(factor, factor)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            scene = self.scene()
            wires = [it for it in scene.selectedItems() if isinstance(it, WireItem)] if scene else []
            if wires:
                # 方向键：把选中的导线（含跨页标记）移动一个网格；
                # 选中集合里有位置固定导线 → 整组都不能动
                if not any(w.wire.get("locked") for w in wires):
                    dx = GRID if key == Qt.Key.Key_Right else (-GRID if key == Qt.Key.Key_Left else 0)
                    dy = GRID if key == Qt.Key.Key_Down else (-GRID if key == Qt.Key.Key_Up else 0)
                    for w in wires:
                        w.translate(dx, dy)
                    # 与拖动松手一致：裁掉压在其它导线上的尾巴并整理连接点，
                    # 否则原连接点处拆开的两段会留下“幽灵”连接点
                    for w in wires:
                        try:
                            if w.scene() is scene:
                                w.trim_overlaps()
                        except Exception:
                            pass
                    try:
                        scene.normalize_junctions()
                    except Exception:
                        pass
                    scene.mark_dirty()
            # 未选中导线时也不平移图纸：方向键吞掉
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_start = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._rmb_press = event.position().toPoint()
            self._rmb_panning = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._panning:
            delta = event.position().toPoint() - self._pan_start
            self._pan_start = event.position().toPoint()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        if self._rmb_press is not None and event.buttons() & Qt.MouseButton.RightButton:
            pos = event.position().toPoint()
            if not self._rmb_panning and (pos - self._rmb_press).manhattanLength() > 6:
                self._rmb_panning = True
                self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._rmb_panning:
                delta = pos - self._rmb_press
                self._rmb_press = pos
                self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
                self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton and self._panning:
            self._panning = False
            self.apply_mode_cursor()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton and self._rmb_press is not None:
            was_pan = self._rmb_panning
            press_pt = self._rmb_press
            self._rmb_press = None
            self._rmb_panning = False
            self.apply_mode_cursor()
            if was_pan:
                event.accept()
                return
            vp_pos = event.position().toPoint()
            mode = getattr(self.scene(), "mode", "select")
            if (vp_pos - press_pt).manhattanLength() <= 6 and mode == "line":
                # 画线模式下右键单击 = 结束当前这一根线（与双击 / Enter 一致）
                self.scene().break_current_wire()
                event.accept()
                return
            if ((vp_pos - press_pt).manhattanLength() <= 6
                    and mode == "select"):
                if not self._item_menu(vp_pos):
                    self.context_requested.emit(self.mapToScene(vp_pos))
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def _item_menu(self, vp_pos):
        """右键单击元件/连线时弹出操作菜单。返回是否已处理。"""
        item = self.itemAt(vp_pos)
        if isinstance(item, DeviceItem):
            menu = QMenu(self)
            act_rename = menu.addAction(i18n.tr("重命名零部件…"))
            act_delete = menu.addAction(i18n.tr("删除元件"))
            chosen = menu.exec(self.viewport().mapToGlobal(vp_pos))
            if chosen is act_rename:
                self.rename_part_requested.emit(item)
            elif chosen is act_delete:
                self.scene().clearSelection()
                item.setSelected(True)
                self.scene().remove_selected()
            return True
        # 导线右键：交给主窗口统一处理（支持选中集合、固定位置、复制粘贴等）
        return False

    # ---------- 从元件列表拖入 ----------
    _PART_MIME = "application/x-project-part-id"
    _IMAGE_MIME = "application/x-image-asset-id"

    def _has_payload(self, event):
        return (event.mimeData().hasFormat(self._PART_MIME)
                or event.mimeData().hasFormat(self._IMAGE_MIME))

    def dragEnterEvent(self, event):
        if self._has_payload(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self._has_payload(event):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        md = event.mimeData()
        if md.hasFormat(self._IMAGE_MIME):
            try:
                payload = bytes(md.data(self._IMAGE_MIME)).decode()
            except UnicodeDecodeError:
                return
            self.dropped_image.emit(payload, self.mapToScene(event.position().toPoint()))
            event.acceptProposedAction()
        elif md.hasFormat(self._PART_MIME):
            try:
                payload = bytes(md.data(self._PART_MIME)).decode()
            except UnicodeDecodeError:
                return
            self.dropped_part.emit(payload, self.mapToScene(event.position().toPoint()))
            event.acceptProposedAction()
        else:
            super().dropEvent(event)
