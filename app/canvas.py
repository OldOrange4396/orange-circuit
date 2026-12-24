"""原理图画布：QGraphicsScene/View、柜内/柜外中线、元件图元。"""
import json
import math
import copy
import re
import time
import uuid

from PySide6.QtCore import (QEvent, QPoint, QPointF, QRect, QRectF, QSettings, Qt,
                            QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QCursor, QFont, QFontMetricsF, QImage,
                           QPainter, QPainterPath, QPainterPathStroker, QPixmap, QPen, QPolygonF,
                           QTextLayout, QTextOption, QTransform)
from PySide6.QtWidgets import (QGraphicsEffect, QGraphicsItem, QGraphicsScene,
                               QGraphicsRectItem, QGraphicsSimpleTextItem, QGraphicsTextItem, QGraphicsView,
                               QMenu, QMessageBox)

from .color_dialog import choose_color
from . import canvas_background, drawing_languages, i18n, theme
from .text_format import apply_text_format, text_format
from .symbol_text import draw_centered_text
from .schematic_remarks import (DeviceRemarkItem, PART_REMARK, REMARKS,
                                cross_table_cells, cross_table_style, remark_offsets, remark_style, remark_text)
from .db import (CATEGORY_NAMES, FRAME_CHANGE_COLUMNS, FRAME_CHANGE_ROWS, Database,
                 MOUNT_NAMES, TAG_PREFIX, WIRE_DEFAULTS, decode_point_remarks, line_spacing, normalize_wire,
                 point_remark_key, resolve_variant, plug_display_name, supports_point_remarks, terminal_sequence,
                 connector_remark_key, single_pin_instance, supports_connector_remarks,
                 uses_pin_level_symbols, wire_pin_removal_updates)


DEFAULT_SYMBOL_TEXT_COLOR = "#000000"
DEFAULT_SCHEMATIC_WIRE_COLOR = "#d32f2f"
# 主线用绿色，相邻子线层级使用明显不同的色相。
WIRE_FIND_COLORS = ("#00872c", "#800fb9", "#0059bd", "#c34900",
                    "#00777e", "#b8205d", "#946001")
WIRE_FIND_DARK_COLORS = ("#39ed65", "#d68aff", "#58b2ff", "#ff9b50",
                         "#50e0da", "#ff78a7", "#ffe75a")
DEFAULT_DIVIDER_COLOR = "#c62828"
REPEAT_CONNECT_MODES = ("repeat_connect_pick", "repeat_connect")
WIRE_DRAW_MODES = ("line", "line_diagonal")
BRANCH_PASS_THROUGH_CATEGORIES = {"cabinet", "terminal", "plug"}


def wire_find_color(depth=0, *, dark=False, unannotated=False):
    if unannotated:
        return QColor("#ff6376" if dark else "#e01832")
    colors = WIRE_FIND_DARK_COLORS if dark else WIRE_FIND_COLORS
    return QColor(colors[min(depth, len(colors) - 1)])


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


def default_pin_template():
    return {"w": 44, "h": 36,
            "shapes": [{"type": "rect", "x": -22, "y": -18, "w": 44, "h": 36,
                        "stroke": "#212121", "fill": ""}],
            "pins": [{"pin_id": "BASE", "x": 0, "y": -18, "label": "1"}],
            "labels": [{"text": "{pin}", "x": 7, "y": -3, "size": 7.5,
                        "stroke": DEFAULT_SYMBOL_TEXT_COLOR}]}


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
                            element="", pin_def="", pin_desc="", remark="", pin_map=None,
                            pin_remark="", preserve_pin_label=False, pin_meta_for=None,
                            point_remark="", point_remark_for=None):
    """模板说明文字占位符替换（编辑器预览与图纸渲染共用，保证所见即所得）。

    {pin}=引脚序号  {name}=零部件名称  {plug}=零件端插头型号  {wire_plug}=线束端插头型号
    {plug_no}=插头序号  {term}=端子排自动序号
    {remark}=元件备注（元件列表“备注”列，即新建/编辑元件时填写的内容）
    {pin_def}=引脚类型  {pin_desc}=引脚定义  {pin_remark}=引脚备注
    {point_remark}=项目元件的当前点位备注
    {element}=元件名称（元件列表中新建的元件名称，即项目零部件名称）
    {pin:1000055}=指定引脚序号，{pin_def:1000055}/{pin_desc:1000055}/{pin_remark:1000055}
    用同一引脚 ID 读取类型、定义和备注。
    pin_map 为 {pin_id: 引脚序号}，缺省时显式引脚引用按空处理。
    {part}=旧版柜内零部件名称（兼容旧模板）  {count}/{tag}/{model} 为旧版保留。
    占位符为空时（如整插头实例没有单个针脚号）连带去掉相邻的 "-" "·" "/" 分隔符，
    避免标题末尾或中间留下悬空分隔符（"A柜-插头1-{pin}" → "A柜-插头1"）。
    """
    t = str(text or "")
    literal_pins = []

    def pin_value(value):
        if not preserve_pin_label:
            return str(value)
        # 用临时占位保留后缀中的空格、连字符等，清理模板分隔符后再恢复原文。
        literal_pins.append(str(value))
        return f"\x01{len(literal_pins) - 1}\x02"

    # 带引脚 ID 的字段始终读取所选引脚，不使用当前绘制点位的属性。
    if "{pin" in t or "{point_remark:" in t:
        pmap = pin_map or {}
        fields = {"pin_def": 0, "pin_desc": 1, "pin_remark": 2}

        def _pin_ref(m):
            field, raw = m.group(1), m.group(2).strip()
            try:
                pin_id = int(raw)
            except ValueError:
                pin_id = raw
            if field == "pin":
                value = pmap.get(raw, pmap.get(pin_id))
                return "\x00" if value in (None, "") else pin_value(value)
            if field == "point_remark":
                return (point_remark_for(pin_id) if point_remark_for else "") or "\x00"
            if pin_meta_for is not None and (raw in pmap or pin_id in pmap):
                return pin_meta_for(pin_id)[fields[field]] or "\x00"
            return "\x00"

        t = re.sub(r"\{(pin|pin_def|pin_desc|pin_remark|point_remark):([^{}]+)\}", _pin_ref, t)
        # 找不到关联引脚：连同相邻分隔符一起删除，避免留下悬空占位符
        t = re.sub(r"[-·/ ]\s*\x00", "", t)
        t = re.sub(r"\x00\s*[-·/ ]", "", t)
        t = t.replace("\x00", "")
    # 插头显示名去“插头”前缀，直接用序号（{plug_no} 保持原样）
    if plug:
        plug = plug_display_name(plug, plug_no)
    for key, val in (("pin", pin_label), ("name", part_name),
                     ("plug", plug), ("wire_plug", wire_plug), ("plug_no", plug_no),
                     ("term", term), ("element", element), ("remark", remark),
                     ("pin_def", pin_def), ("pin_desc", pin_desc), ("pin_remark", pin_remark),
                     ("point_remark", point_remark),
                     ("part", part), ("count", count), ("tag", tag), ("model", model)):
        ph = "{" + key + "}"
        s = "" if val is None else str(val)
        if s:
            t = t.replace(ph, pin_value(s) if key == "pin" and ph in t else s)
            continue
        # 空占位符：连同相邻分隔符一起删除
        t = re.sub(r"[-·/ ]\s*" + re.escape(ph), "", t)
        t = re.sub(re.escape(ph) + r"\s*[-·/ ]", "", t)
        t = t.replace(ph, "")
    # 只清理空占位符相邻的分隔符，保留说明中手动输入的标点。
    if literal_pins:
        t = re.sub(r"\x01(\d+)\x02", lambda m: literal_pins[int(m.group(1))], t)
    return t

# Qt 线型映射
_LINE_TYPE_MAP = {
    "solid": Qt.PenStyle.SolidLine,
    "dash": Qt.PenStyle.DashLine,
    "dot": Qt.PenStyle.DotLine,
    "dashdot": Qt.PenStyle.DashDotLine,
}


def apply_line_style(pen, line_type, spacing=100):
    pen.setStyle(_LINE_TYPE_MAP.get(line_type, Qt.PenStyle.SolidLine))
    scale = line_spacing(spacing) / 100
    if scale != 1:
        pattern = pen.dashPattern()
        if pattern:
            pattern[1::2] = [gap * scale for gap in pattern[1::2]]
            pen.setDashPattern(pattern)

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


_WIRE_NAME_TO_HEX = {name: hexv for hexv, name in _WIRE_COLOR_NAMES.items()}
# “白/白色”两套叫法都要能解析（线号标注默认值写的是“白色”）
_WIRE_COLOR_ALIASES = {"白色": "#ffffff", "黑色": "#000000"}


def wire_color_hex(value):
    """颜色名称 / #hex → #RRGGBB；无法识别返回空串。

    线号标注的颜色字段存的是“颜色名称”（白色/红/…），绘制线标文字时需要
    还原成真实颜色；自定义色直接存 #hex，原样解析。
    """
    s = str(value or "").strip()
    if not s:
        return ""
    c = QColor(s)
    if c.isValid():
        return c.name()
    if s in _WIRE_COLOR_ALIASES:
        return _WIRE_COLOR_ALIASES[s]
    if s in _WIRE_NAME_TO_HEX:
        return _WIRE_NAME_TO_HEX[s]
    for name, hexv in _WIRE_NAME_TO_HEX.items():
        if s.startswith(name) or name.startswith(s):
            return hexv
    return ""


def INK(color):
    """按纸面配色转换灰阶，工程蓝图沿用其专用配色。"""
    if not DARK_CANVAS or theme.current() != "blueprint":
        return theme.monochrome_ink(color, DARK_CANVAS)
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


def _paint_position_lock(painter, center, scale=1.0):
    painter.save()
    painter.translate(center)
    painter.scale(scale, scale)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(QPen(INK("#546e7a"), 1.0))
    painter.setBrush(QBrush(INK("#ffffff")))
    painter.drawEllipse(QPointF(), 4.6, 4.6)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(QRectF(-2.2, -3.0, 4.4, 4.4), 0, 180 * 16)
    painter.setBrush(QBrush(INK("#546e7a")))
    painter.drawRoundedRect(QRectF(-2.8, -0.6, 5.6, 4.2), 0.9, 0.9)
    painter.restore()


def _find_gray(color, *, stroke=False):
    paper = QColor(theme.canvas(theme.current())["paper"]).lightness()
    # A continuous wire covers more pixels than the thin symbol strokes.
    contrast = 172 if stroke else 212
    level = max(0, paper - contrast) if paper >= 128 else min(255, paper + contrast)
    gray = QColor(level, level, level)
    gray.setAlpha(QColor(color).alpha())
    return gray


def _with_opacity(color, factor):
    result = QColor(color)
    result.setAlphaF(result.alphaF() * max(0.0, min(1.0, factor)))
    return result


class _FindGrayEffect(QGraphicsEffect):
    """Draw detail in the same gray as the frame while retaining image shading."""
    def __init__(self, opacity):
        super().__init__()
        self.dim_opacity = opacity

    def draw(self, painter):
        offset = QPoint()
        pixmap = self.sourcePixmap(Qt.CoordinateSystem.DeviceCoordinates, offset,
                                   self.PixmapPadMode.NoPad)
        if pixmap.isNull():
            return
        source = pixmap.toImage()
        image = source.convertToFormat(QImage.Format.Format_Grayscale8).convertToFormat(
            QImage.Format.Format_ARGB32_Premultiplied)
        tint = _find_gray("#ffffff")
        tint.setAlphaF(0.75)
        brush = QPainter(image)
        brush.fillRect(image.rect(), tint)
        brush.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        brush.drawImage(QPointF(), source)
        brush.end()
        painter.save()
        painter.setOpacity(painter.opacity() * self.dim_opacity)
        painter.setWorldTransform(QTransform())
        painter.drawImage(offset, image)
        painter.restore()


class _DeviceTextPainter:
    def __init__(self, painter, text_transform=None, text_color=None, text_filter=None,
                 raw_text=None):
        self.painter = painter
        self.text_transform = (painter.worldTransform().inverted()[0] * text_transform
                               if text_transform is not None else None)
        self.text_color = text_color
        self.text_filter = text_filter
        self.raw_text = raw_text

    def __getattr__(self, name):
        return getattr(self.painter, name)

    def drawText(self, *args, translate_text=True, capture_raw=True):
        painter = self.painter
        if translate_text and self.text_filter is not None:
            args = (*args[:-1], self.text_filter(args[-1]))
        elif capture_raw and self.raw_text is not None:
            self.raw_text(args[-1])
        painter.save()
        try:
            if self.text_transform is not None:
                painter.setWorldTransform(painter.worldTransform() * self.text_transform)
            if self.text_color is not None and self.text_color.isValid():
                painter.setPen(self.text_color)
            return painter.drawText(*args)
        finally:
            painter.restore()


def _draw_symbol_centered_text(painter, point, text, *, translate=True):
    if isinstance(painter, _DeviceTextPainter):
        if translate and painter.text_filter is not None:
            text = painter.text_filter(text)
        elif not translate and painter.raw_text is not None:
            painter.raw_text(text)
        draw_centered_text(painter, point, text,
                           draw_text=lambda pos, line: painter.drawText(
                               pos, line, translate_text=False, capture_raw=False))
    else:
        draw_centered_text(painter, point, text)


def device_drawing_texts(db, elements, untranslated=None):
    """Collect rendered symbol labels after resolving pins and placeholders."""
    scene = SchematicScene(db=db)
    records = {}
    for element in elements:
        part_id = element["part_id"]
        if part_id not in records:
            records[part_id] = db.get_part_context(part_id)
        part, device = records[part_id]
        if part:
            scene.addItem(DeviceItem(part, device, dict(element), scene_ref=scene))
    rows = {}

    def collect_text(text):
        rows[text] = None
        return text

    image = QImage(1, 1, QImage.Format.Format_ARGB32)
    painter = QPainter(image)
    try:
        for item in reversed(scene.items()):
            if isinstance(item, DeviceItem):
                item._paint_base(_DeviceTextPainter(painter, text_filter=collect_text,
                                                   raw_text=untranslated), None)
                if untranslated is not None:
                    for key in remark_offsets(item.element):
                        untranslated(remark_text(item.part, item.device, key))
    finally:
        painter.end()
    return rows


GRID = 10          # 捕捉网格
# 连接端在宿主段内的可移动边界：两端各向内缩 2 格（20px）。
# 投影/滑动区间统一为 [段起点 + CONN_INSET, 段终点 - CONN_INSET]，
# 越界一律硬夹在边界上，继续往外拖也不再移动。
CONN_INSET = 2 * GRID
ALIGN_TOL = 8.0    # 同高对齐吸附阈值（只比较引脚点位中心 y）
AXIS_TOL = 18.0    # 画线轴向容错：轻微偏移也自动锁定为水平/垂直（约 2 格）
FRAME_MARGIN = 20  # 图框内边框留白


def _frame_text_font(size, bold=False, tracking=0.0):
    font = QFont("Microsoft YaHei")
    font.setPointSizeF(max(1.0, size))
    font.setBold(bool(bold))
    if tracking:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, tracking)
    return font


def _fit_frame_text(rect, text, pt, bold=False, tracking=0.0):
    """把文字压进单元格：按格宽/格高等比缩字号，仍放不下则省略，绝不压框线。

    返回 (最终文字, 最终字号)。图框外框与单元格尺寸始终由配置决定，不随文字变化。
    """
    text = str(text or "")
    if not text:
        return text, max(3.0, float(pt))
    inner_w = max(1.0, rect.width() - 5.0)
    inner_h = max(1.0, rect.height() - 2.5)
    size = max(3.0, float(pt))

    def metrics(point_size):
        return QFontMetricsF(_frame_text_font(point_size, bold, tracking))

    fm = metrics(size)
    need_w = fm.horizontalAdvance(text)
    need_h = fm.height()
    scale = 1.0
    if need_w > inner_w > 0:
        scale = min(scale, inner_w / need_w)
    if need_h > inner_h > 0:
        scale = min(scale, inner_h / need_h)
    if scale < 1.0:
        size = max(3.0, size * scale * 0.97)
        fm = metrics(size)
    if fm.horizontalAdvance(text) > inner_w:
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight,
                             max(8.0, inner_w))
    return text, size

ARC_R = 6.0        # 交叉跳线圆弧半径
ARC_KEEPOUT = 8.0  # 交叉点距线段端点小于该值时不挖圆弧（避免整段线段被挖空消失）
BREAK_SNAP_TOL = 20.0  # 中断模式吸附容差：鼠标距导线 ≤2 格即可吸上（取最近的一根）
ANNOT_MAX_DIST_KEY = "schematic/annot_max_dist"      # 线标文字拖动限距（px，设置组可调）
ANNOT_MAX_DIST_DEFAULT = 160.0
ANNOT_FONT_FAMILY_KEY = "schematic/annot_font_family"  # 线标字体族（空=界面默认）
ANNOT_FONT_SIZE_KEY = "schematic/annot_font_size"      # 线标字号（pt）
ANNOT_FONT_SIZE_DEFAULT = 6.6
ANNOT_TEXT_FORMAT_KEY = "schematic/annot_text_format"
ANNOT_TEXT_COLOR_KEY = "schematic/annot_text_color"    # 线标文字颜色
ANNOT_SLASH_COLOR_KEY = "schematic/annot_slash_color"  # 线标斜杠颜色
ANNOT_VERT_SIDE_KEY = "schematic/annot_vert_side"    # 竖线标注默认位置：left / right
ANNOT_HORIZ_SIDE_KEY = "schematic/annot_horiz_side"  # 横线标注默认位置：above / below
ANNOT_DEFAULT_WIDTH = 0.75  # mm²

ANNOT_SIDES = ("left", "right", "above", "below")


def annotation_max_dist():
    """线标文字拖动限距（px）：读取设置，异常值回退默认 160。"""
    try:
        v = float(QSettings().value(ANNOT_MAX_DIST_KEY, ANNOT_MAX_DIST_DEFAULT))
    except (TypeError, ValueError):
        return ANNOT_MAX_DIST_DEFAULT
    return max(10.0, min(2000.0, v))


def annotation_font():
    """线标字体：字体族与字号均可由设置组调整。"""
    font = QFont()
    family = str(QSettings().value(ANNOT_FONT_FAMILY_KEY, "") or "").strip()
    if family:
        font.setFamily(family)
    try:
        size = float(QSettings().value(ANNOT_FONT_SIZE_KEY, ANNOT_FONT_SIZE_DEFAULT))
    except (TypeError, ValueError):
        size = ANNOT_FONT_SIZE_DEFAULT
    font.setPointSizeF(max(4.0, min(48.0, size)))
    return apply_text_format(font, QSettings().value(ANNOT_TEXT_FORMAT_KEY, {}))


def _annot_color(key, default):
    """线标文字/斜杠颜色：读取设置中的 #hex，非法值回退默认。"""
    v = str(QSettings().value(key, default) or default).strip()
    return QColor(v) if QColor(v).isValid() else QColor(default)


def annotation_default_side(orient):
    """线标默认摆放方向：竖线取设置里的左/右，横线取上/下。

    无线段方向（斜线/无法判定）时退回“右侧”，与旧版固定右侧的行为兼容。
    """
    s = QSettings()
    if orient == "v":
        v = str(s.value(ANNOT_VERT_SIDE_KEY, "right") or "right")
        return v if v in ("left", "right") else "right"
    if orient == "h":
        v = str(s.value(ANNOT_HORIZ_SIDE_KEY, "above") or "above")
        return v if v in ("above", "below") else "above"
    return "right"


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
    return choose_color(c, parent, title, alpha=True)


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

    def __init__(self, part, device, element, scene_ref=None, *, connector_symbol=None):
        super().__init__()
        self.part = part or {}
        self.device = device or {}
        self._text_color = QColor(self.part.get("text_color") or "")
        self._point_remarks = (decode_point_remarks(self.part.get("pin_remarks"))
                               if supports_point_remarks(self.device) else {})
        self.element = element
        self.scene_ref = scene_ref
        self._remark_items = {}
        self.part_id = self.part.get("id")          # 便于外部直接访问
        # 镜像状态：水平/垂直镜像只翻转符号本体与引脚位置，随页面保存
        self._geometry_mirror = QTransform()
        self._mirror_x = bool(element.get("mirror_x"))
        self._mirror_y = bool(element.get("mirror_y"))
        # 元件备注 {remark} 全元件只画一处：本次绘制周期内是否已画出
        self._remark_drawn = False
        # 本实例是否负责绘制该元件的 {remark}（惰性计算，每次绘制重置）
        self._remark_owner_ok = None
        self._press_pos = None       # 拖动起点（判断鼠标释放时是否真的移动过）
        self._point_slide = None
        self._press_locked = False   # 本次按下时本体是否因“引脚已接入”而锁定拖动
        self._move_guard = None      # 按下时对所接导线的快照（松手落点冲突判定用）
        self._wire_follow_paths = None
        self._wire_follow_started = False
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
        if element.get("locked"):
            self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)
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
        self._custom_symbol = self._parse_custom_symbol()
        self._connector_symbol = None
        # 单体符号由设备级画布保存。旧实例仍可保留插头 ID 用于识别点位，
        # 回退到插头图形只适用于尚无设备级符号的旧单体设备。
        if self._variant != "simple" or self._custom_symbol is None:
            self._connector_symbol = self._parse_custom_symbol_text(connector_symbol)
            db = getattr(self.scene_ref, "db", None)
            if self._connector_id and self._connector_symbol is None and db is not None:
                try:
                    self._connector_symbol = self._parse_custom_symbol_text(
                        db.get_connector_symbol(self._connector_id))
                except Exception:
                    self._connector_symbol = None
            if self._connector_symbol is not None:
                self._custom_symbol = self._connector_symbol
        # 端子排模板：device.symbol.terminal_template（图形化只编辑一个模板端子，其余按模板复制）
        self._terminal_template = None
        _raw = self.device.get("symbol")
        if isinstance(_raw, str):
            try:
                _raw = json.loads(_raw)
            except Exception:
                _raw = None
        self._device_symbol = _raw if isinstance(_raw, dict) else None
        if isinstance(_raw, dict) and isinstance(_raw.get("terminal_template"), dict) \
                and isinstance(_raw["terminal_template"].get("shapes"), list):
            self._terminal_template = normalize_symbol_origin(_raw["terminal_template"])
        # 引脚模板（控制器/电控柜）：图形化只编辑一个基准点位，其余点位复用同一图形，
        # 引脚说明文字按各自序号适配
        self._pin_template = None
        self._pin_symbols_map = {}
        if isinstance(_raw, dict) and isinstance(_raw.get("pin_symbols"), dict):
            # 端子排：每个引脚一套独立图形（图形化编辑器逐个引脚编辑）
            symbols = _raw["pin_symbols"]
            cache = getattr(scene_ref, "_reference_pin_symbols", None)
            if cache is not None and id(symbols) in cache:
                self._pin_symbols_map = cache[id(symbols)][1]
            else:
                self._pin_symbols_map = {
                    k: normalize_symbol_origin(v) for k, v in symbols.items()
                    if isinstance(v, dict)}
                if cache is not None:
                    cache[id(symbols)] = (symbols, self._pin_symbols_map)
        _raw_pin_template = None
        if isinstance(_raw, dict) and isinstance(_raw.get("pin_template"), dict) \
                and isinstance(_raw["pin_template"].get("shapes"), list):
            _raw_pin_template = _raw["pin_template"]
            self._pin_template = normalize_symbol_origin(_raw_pin_template)
        # 多页符号优先使用逐点位图形，旧版共用模板仍支持按插头覆盖。
        self._pin_symbol = None
        _subset = element.get("pins_shown")
        if isinstance(_subset, str):
            try:
                _subset = json.loads(_subset)
            except Exception:
                _subset = None
        _single_pid = (_subset[0] if isinstance(_subset, (list, tuple))
                       and len(_subset) == 1 else None)
        if isinstance(_single_pid, str) and _single_pid.isdigit():
            _single_pid = int(_single_pid)
        pin_level = uses_pin_level_symbols(self.device)
        if pin_level and _single_pid is not None:
            self._conn_variant = None
        if _single_pid is not None and isinstance(_raw, dict):
            _prefer_pin_symbol = self.category != "terminal"
            if pin_level and (_prefer_pin_symbol or self._pin_template is None):
                _ps = self._pin_symbol_for(_single_pid)
                if _ps is None and _prefer_pin_symbol and self._variant == "multipage":
                    _pin_syms = _raw.get("pin_symbols")
                    if isinstance(_pin_syms, dict) and _pin_syms:
                        live_pins = self._live_pin_labels()
                        first_pin_id = next((p["id"] for c in self.device.get("connectors", [])
                                             for p in c.get("pins", []) if p.get("id") is not None), None)
                        _ps = normalize_symbol_origin(Database.inherited_pin_symbol(
                            _pin_syms, first_pin_id, _single_pid,
                            live_pins.get(_single_pid, str(_single_pid))))
                if _ps is not None:
                    self._pin_template = _ps
                    self._pin_symbol = _ps
            if self._pin_template and self._connector_id is not None \
                    and not (_prefer_pin_symbol and self._pin_symbol is not None):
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
                        # 交叉引用说明按插头保存：图形共用，说明文字与位置随插头覆盖
                        if "xref_note" in _ov:
                            merged["xref_note"] = _ov["xref_note"]
                        for _k in ("xref_note_x", "xref_note_y"):
                            if _ov.get(_k) is not None:
                                merged[_k] = float(_ov[_k]) - (_tox if _k.endswith("x") else _toy)
                        self._pin_template = merged
        if _single_pid is not None and self._pin_template is not None \
                and pin_level:
            # 单引脚实例：图纸必须与图形化编辑器里该引脚画布完全一致，
            # 因此以该引脚自己的图形为准，不再叠加设备级旧 symbol
            self._custom_symbol = None
        if (_single_pid is not None and self._variant == "multipage"
                and self._pin_template is None and self._pin_symbol is None
                and self.category != "terminal"):
            self._pin_template = self._terminal_template or default_pin_template()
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
            self._seed_xref_note()
            self.refresh_remarks()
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
                and ((pin_level and _single_pid is not None)
                     or self.category in ("cabinet", "controller", "terminal"))):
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
        self._seed_xref_note()
        self.refresh_remarks()

    def remark_pin_key(self, pin_id):
        if pin_id is None:
            return None
        for connector in self.device.get("connectors") or ():
            cid = connector.get("id")
            if self._connector_id is not None and cid != self._connector_id:
                continue
            if any(str(pin.get("id")) == str(pin_id) for pin in connector.get("pins") or ()):
                return point_remark_key(cid, pin_id)
        return None

    def refresh_remarks(self, style=None):
        for note in self._remark_items.values():
            scene = note.scene()
            note.setParentItem(None)
            if scene is not None:
                scene.removeItem(note)
        self._remark_items.clear()
        offsets = remark_offsets(self.element)
        if not offsets:
            return
        style = remark_style() if style is None else style
        point_remarks = decode_point_remarks(self.part.get("pin_remarks"))
        anchors = {PART_REMARK: QPointF()}
        if self._connector_id is not None and supports_connector_remarks(self.device):
            anchors[connector_remark_key(self._connector_id)] = QPointF()
        for pin_id, position, _direction in self.pin_points():
            key = self.remark_pin_key(pin_id)
            if key is not None:
                anchors[key] = self.mapFromScene(position)
        for key, offset in offsets.items():
            text = remark_text(self.part, self.device, key, point_remarks)
            if text and key in anchors:
                note = DeviceRemarkItem(self, key, anchors[key], text, offset, style, dark=DARK_CANVAS)
                if self.scene_ref is not None and self.scene_ref.read_only:
                    note.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)
                    note.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, False)
                self._remark_items[key] = note

    def _xref_symbol_sources(self):
        """符号级交叉引用说明来源（图形化点位编辑器保存的 xref_note* 字段）。"""
        for sym in (self._pin_symbol, self._connector_symbol, self._pin_template,
                    self._terminal_template, self._custom_symbol, self._device_symbol):
            if isinstance(sym, dict):
                yield sym

    def _seed_xref_note(self):
        """元素还没有交叉引用说明时，从符号带入同一组字段（文字和相对坐标）。

        点位编辑器保存的 xref_note_x/y 是“相对符号原点”的局部坐标，
        图纸上换算成绝对坐标；之后用户在图纸上拖动/编辑即写回元素自身，
        两处共用 xref_note / xref_note_x / xref_note_y。
        """
        el = self.element
        if "xref_note" in el or isinstance(el.get("xref_notes"), list):
            return
        for sym in self._xref_symbol_sources():
            text = str(sym.get("xref_note") or "")
            if not text:
                continue
            el["xref_note"] = text
            sx, sy = sym.get("xref_note_x"), sym.get("xref_note_y")
            try:
                if sx is not None and sy is not None:
                    el["xref_note_x"] = float(el.get("x", 0) or 0) + float(sx)
                    el["xref_note_y"] = float(el.get("y", 0) or 0) + float(sy)
            except (TypeError, ValueError):
                pass
            return

    @staticmethod
    def _symbol_geometry(symbol):
        bounds = QPainterPath()
        for shape in symbol.get("shapes", ()):
            kind = shape.get("type")
            path = QPainterPath()
            if kind == "rect":
                path.addRect(QRectF(shape["x"], shape["y"], shape["w"], shape["h"]))
            elif kind == "dxf":
                from .dxf_symbol import decode_path
                transform = QTransform().translate(shape["x"], shape["y"])
                transform.scale(shape["w"]/shape["source_w"],
                                shape["h"]/shape["source_h"])
                geometry = decode_path(shape["commands"])
                for commands in shape.get("fills", []):
                    geometry.addPath(decode_path(commands))
                path = transform.map(geometry)
            elif kind == "image":
                width, height = shape.get("w"), shape.get("h")
                if not (width and height):
                    image = QImage(shape.get("path", ""))
                    width, height = image.width(), image.height()
                path.addRect(QRectF(shape.get("x", 0), shape.get("y", 0), width, height))
            elif kind == "ellipse":
                path.addEllipse(QPointF(shape["cx"], shape["cy"]), shape["rx"], shape["ry"])
            elif kind == "line":
                path.moveTo(shape["x1"], shape["y1"])
                path.lineTo(shape["x2"], shape["y2"])
            else:
                continue
            bounds.addPath(DeviceItem._symbol_shape_transform(shape).map(path))
        return bounds

    @staticmethod
    def _symbol_shape_transform(shape):
        x, y = float(shape.get("px") or 0), float(shape.get("py") or 0)
        sx = -1 if shape.get("mirror_x") else 1
        sy = -1 if shape.get("mirror_y") else 1
        return (QTransform().translate(x, y).scale(sx, sy)
                .rotate(float(shape.get("rotation") or 0)).translate(-x, -y))

    def _graphical_center(self):
        if self._custom_symbol:
            geometry = self._symbol_geometry(self._custom_symbol)
        elif self._pin_template and not self.is_cabinet and not self._conn_variant and (
                self._variant == "terminal" or getattr(self, "_force_terminal_style", False)):
            template = self._pin_template
            shape = self._symbol_geometry(template)
            pin = (template.get("pins") or [{}])[0]
            geometry = QPainterPath()
            for _, _, point, _ in self._pins:
                geometry.addPath(shape.translated(point.x() - float(pin.get("x", 0)),
                                                 point.y() - float(pin.get("y", 0))))
        else:
            return QPointF()
        return geometry.boundingRect().center() if not geometry.isEmpty() else QPointF()

    def _apply_mirror_transform(self):
        self.prepareGeometryChange()
        self._geometry_mirror = QTransform()
        if not (self._mirror_x or self._mirror_y):
            return
        center = self._graphical_center()
        self._geometry_mirror.translate(center.x(), center.y())
        self._geometry_mirror.scale(-1 if self._mirror_x else 1, -1 if self._mirror_y else 1)
        self._geometry_mirror.translate(-center.x(), -center.y())

    def _transform_at_pin(self, change):
        # 固定符号原始最上排最右引脚，连续旋转、镜像和重载都使用同一物理点。
        scene = self.scene_ref
        local = min((pin[2] for pin in self._pins),
                    key=lambda pt: (round(pt.y(), 4), -pt.x()), default=None)
        origin = self.pos()
        if local is not None:
            anchor = self.mapToScene(self._geometry_mirror.map(local))
        change()
        if local is not None:
            shift = anchor - self.mapToScene(self._geometry_mirror.map(local))
            # 精确补偿，避免二次网格吸附和导线重复跟随。
            moving = getattr(scene, "_moving_selection", False)
            if scene is not None:
                scene._moving_selection = True
            try:
                self.setPos(origin + shift)
            finally:
                if scene is not None:
                    scene._moving_selection = moving
        if scene is not None and self.scene() is scene:
            delta = self.pos() - origin
            scene._device_moved(self.element["uid"], delta.x(), delta.y())
            scene.invalidate_wire_crossings()
            scene.mark_dirty()
        self.update()

    def rotate90(self):
        def rotate():
            self.setRotation((self.rotation() + 90.0) % 360.0)
            self.element["rotation"] = self.rotation()
        self._transform_at_pin(rotate)

    def apply_mirror(self, horizontal):
        """切换水平/垂直镜像并写回 element；水平镜像左右翻转，垂直镜像上下翻转。"""
        if horizontal:
            self._mirror_x = not self._mirror_x
            self.element["mirror_x"] = bool(self._mirror_x)
        else:
            self._mirror_y = not self._mirror_y
            self.element["mirror_y"] = bool(self._mirror_y)
        self._transform_at_pin(self._apply_mirror_transform)
        self.refresh_remarks()
        self.update()

    def _build_pin_colors(self):
        """点位颜色表 {pin_id: color}：来自设备符号 / 插头级符号 JSON 的 pins[].color，
        与图形化编辑器中的点位颜色一致；后解析的符号优先。

        柜子/端子排/控制器等模板点位：图形化编辑器只编辑一个基准点位（pin_id=BASE），
        该颜色对所有复用模板的点位统一生效，因此单独记到 _template_pin_color。
        """
        self._pin_colors = {}
        self._template_pin_color = ""
        # 新数据记录文字中心，旧数据保持原来的底边纵向偏移。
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
                            float(p.get("lr_y") if p.get("lr_y") is not None else -4),
                            p.get("lr_anchor") == "center")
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
                if self.category == "terminal":
                    out[pid] = "" if num is None else str(num)
                    continue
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
        """端子排自动序号（如 3 或旧版多层的 3-2）。"""
        if self.category != "terminal":
            return ""
        return terminal_sequence({"model": self._connector_model, "plug_no": self._connector_plug_no})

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

    def _part_remark(self):
        """元件备注（{remark} 占位符）：优先元件列表填写的备注，退回设备库备注。"""
        if self.part.get("kind") == "cabinet":
            return str(self.part.get("remark") or "")
        return str(self.part.get("remark") or self.device.get("remark") or "")

    def _pin_label_map(self):
        """引脚 ID → 引脚序号（{pin:引脚ID} 显式引用时按整元件全部引脚解析）。"""
        return {pid: str(lb or "") for lb, _m, _pt, pid in self._pins_all
                if pid is not None}

    def _remark_owner(self):
        """同一元件在图纸上可能同时有整体/插头/点位多个实例，选出唯一绘制 {remark} 的实例。

        元件备注属于整个元件：优先整体实例（未限定插头、未限定点位），
        其次按 Z 值与 uid 稳定排序；只有一个实例时就是它自己。
        """
        scene = self.scene_ref
        if scene is None or self.part_id is None:
            return self
        try:
            items = [it for it in scene.items()
                     if isinstance(it, DeviceItem) and it.part_id == self.part_id
                     and it.isVisible()]
        except Exception:
            return self
        if not items:
            return self

        def _rank(it):
            whole = (it._connector_id is None
                     and not it.element.get("pins_shown"))
            return (not it._has_part_remark_label(), not whole, it.zValue(),
                    str(it.element.get("uid") or ""))

        return min(items, key=_rank)

    def _has_part_remark_label(self):
        if self._custom_symbol:
            symbols = (self._custom_symbol,)
        elif self._pin_template or self._terminal_template:
            symbols = (self._pin_template or self._terminal_template,)
        else:
            symbols = (self._pin_symbol_for(pid) for _, _, _, pid in self._pins)
        return any("{remark}" in str(label.get("text") or "")
                   for symbol in symbols if symbol
                   for label in symbol.get("labels") or () if isinstance(label, dict))

    def _may_draw_remark(self):
        """本实例是否为该元件唯一负责绘制 {remark} 的实例（每次绘制惰性计算）。"""
        if self._remark_owner_ok is None:
            self._remark_owner_ok = self._remark_owner() is self
        return self._remark_owner_ok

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
        """是否单引脚点位。"""
        return single_pin_instance(self.element or {})

    def boundingRect(self):
        # 外扩覆盖全部绘制内容：左右针脚号文字 ±60，上方说明文字/标题（最低到 -42），
        # 下方引脚说明文字；不足会导致拖动/滚动时局部不重绘（残影）或文字被裁
        rect = QRectF(-self._w / 2 - 60, -self._h / 2 - 42,
                      self._w + 120, self._h + 84)
        return rect.united(self._geometry_mirror.mapRect(rect))

    def shape(self):
        # 命中/选择范围以符号占位框（虚线框）内部为准，而不是外扩的 boundingRect
        path = QPainterPath()
        path.addRect(QRectF(-self._w / 2, -self._h / 2, self._w, self._h))
        return self._geometry_mirror.map(path)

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
            out.append((key, self.mapToScene(self._geometry_mirror.map(pt)), (dx, dy)))
        return out

    def _default_pin_color(self):
        scene = self.scene_ref
        return getattr(scene, "pin_color_default", "#d32f2f") or "#d32f2f"

    def _pin_radius(self):
        """端子点半径：取符号 JSON 里的 pin_radius（图形化编辑器可调），默认 4。"""
        for src in (self._custom_symbol, self._pin_template,
                    getattr(self, "_terminal_template", None), self._pin_symbol):
            if isinstance(src, dict) and src.get("pin_radius"):
                try:
                    return max(1.0, min(10.0, float(src.get("pin_radius"))))
                except (TypeError, ValueError):
                    continue
        return 4.0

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
                return scene.connected_pin_ink()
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
            dot_color = self._pin_color_for(key, fallback)
            painter.setBrush(QBrush(dot_color))
            painter.drawEllipse(pt, radius, radius)
            if self.is_point and self._pin_is_connected(key):
                # 单点位直连导线（例如导入的点位）没有辅助短线，接入处不会由导线画点，
                # 这里在点位圆心补一个连接点，保证与手动放到线上的点位外观一致。
                painter.save()
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(pt, 3.0, 3.0)
                painter.restore()
        if not show_labels:
            return
        for label, _, pt, pid in self._pins:
            if not self._show_label(pid):
                continue   # 序号在图形化编辑器里被删除（隐藏），图纸同步不显示
            text = str(label or pid or "")
            if not text:
                continue   # 标签为空时用引脚号兜底，避免序号空白
            painter.setPen(QPen(INK(DEFAULT_SYMBOL_TEXT_COLOR)))
            off = self._pin_label_offsets.get(pid)
            if off is None and outline:
                # 与图形化编辑器默认一致：序号在圆点正上方（底边距圆心 9px）
                off = (0.0, -9.0, False)
            if off is not None:
                lx, ly, centered = off
                if centered:
                    self._draw_centered_pin_number(painter, pt + QPointF(lx, ly), text)
                else:
                    self._draw_pin_number(painter, QRectF(pt.x() + lx - 40, pt.y() + ly - 18, 80, 18),
                                          Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, text)
            elif pt.x() < 0:
                self._draw_pin_number(painter, QRectF(pt.x() - 48, pt.y() - 9, 42, 18),
                                      Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
            else:
                self._draw_pin_number(painter, QRectF(pt.x() + 6, pt.y() - 9, 42, 18),
                                      Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    def _draw_pin_number(self, painter, rect, alignment, text):
        """序号的对齐位置随点位镜像，字形由文字画笔按原方向绘制。"""
        align = Qt.AlignmentFlag
        if self._mirror_x and alignment & (align.AlignLeft | align.AlignRight):
            alignment ^= align.AlignLeft | align.AlignRight
        if self._mirror_y and alignment & (align.AlignTop | align.AlignBottom):
            alignment ^= align.AlignTop | align.AlignBottom
        rect = self._geometry_mirror.mapRect(rect)
        if isinstance(painter, _DeviceTextPainter):
            painter.drawText(rect, alignment, text, translate_text=False)
        else:
            painter.drawText(rect, alignment, text)

    def _draw_centered_pin_number(self, painter, point, text):
        _draw_symbol_centered_text(painter, self._geometry_mirror.map(point), text, translate=False)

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
        if change == QGraphicsItem.GraphicsItemChange.ItemRotationHasChanged:
            for remark in getattr(self, "_remark_items", {}).values():
                remark.setRotation(-float(value))
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            uid = self.element.get("uid")
            if (self.element.get("locked") or
                    (self.scene_ref is not None and self.scene_ref._device_has_locked_wire(uid))):
                return QPointF(self.pos())
            if getattr(self.scene_ref, "_moving_selection", False):
                return value
            # 拖动过程中只计算吸附与走线约束，不做重叠预检：
            # 实时否决会让元件在拖动中途静默停住（用户看到“跟随一段后不跟了”）。
            # 重叠冲突统一在松手落点判定（mouseReleaseEvent）。
            return self._snap_drag_position(value)
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            old_x = float(self.element.get("x", self.pos().x()) or 0)
            old_y = float(self.element.get("y", self.pos().y()) or 0)
            new_x, new_y = self.pos().x(), self.pos().y()
            self.element["x"] = new_x
            self.element["y"] = new_y
            if self.scene_ref is not None and not getattr(self.scene_ref, "_moving_selection", False):
                self.scene_ref.mark_dirty()
                if self._wire_follow_paths is not None and (new_x != old_x or new_y != old_y):
                    self._wire_follow_started = True
                self.scene_ref._device_moved(self.element.get("uid"), new_x - old_x,
                                             new_y - old_y, self._wire_follow_paths)
        return super().itemChange(change, value)

    def mousePressEvent(self, event):
        self._press_pos = QPointF(self.pos())
        scene = self.scene_ref
        self._point_slide = self._point_slide_bounds() if self.is_point else None
        self._press_locked = bool(scene is not None and (
            self.element.get("locked")
            or scene._device_has_locked_wire(self.element.get("uid"))))
        if self._press_locked:
            scene._device_lock_hint = (QPointF(self.pos()), i18n.tr("元件或所接导线的位置已锁定"))
            for view in scene.views():
                view.viewport().setCursor(Qt.CursorShape.ForbiddenCursor)
            scene.update()
        # 拖动开始前快照接在本元件上的导线：松手落点若造成新的同轴重叠/自压，
        # 元件与所接导线整体退回按下位置。
        # 辅助接线也保存接入锚点，但不参与重叠判定。
        self._move_guard = None
        self._wire_follow_paths = None
        self._wire_follow_started = False
        if scene is not None and not self._press_locked:
            self._wire_follow_paths = {}
            uid = (self.element or {}).get("uid")
            if uid:
                self._move_guard = scene._device_move_snapshot(uid)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.scene_ref is not None:
            scene = self.scene_ref
            # 松手清除拖动期间的提示。
            if scene._edge_hint is not None:
                scene._edge_hint = None
                scene.update()
            if self._press_locked:
                self._press_locked = False
                for view in scene.views():
                    view.viewport().unsetCursor()
            # 只有真正拖动过的元件才需要做落点检查
            moved = (self._press_pos is not None
                     and (self.pos() - self._press_pos).manhattanLength() > 0.5)
            # 落点判定：拖动过程中照常跟随鼠标；松手时才检查所接导线是否因本次
            # 拖动产生了新的同轴重叠/自压，冲突则整体退回并给出可见提示。
            rejected = False
            if (self._wire_follow_started and self._press_pos is not None
                    and (self.pos() - self._press_pos).manhattanLength() < 0.001):
                self._restore_move_snapshot(self._move_guard or [])
            if moved and self._move_guard:
                if scene._device_move_conflicts(self._move_guard):
                    self._restore_move_snapshot(self._move_guard)
                    scene._move_reject_hint = QPointF(self.pos())
                    scene.update()
                    rejected = True
            # 未接入的元件（点位 / 无任何引脚接入的插头、整件）：
            # 松手时若引脚压在导线交叉处（十字/T 型），不允许落在那儿
            # → 退回拖动前的位置并给出可见提示。
            if (moved and not rejected and self._press_pos is not None
                    and not self._attached_aux_wires()):
                hit = self._pin_crossing_hit()
                if hit is not None:
                    self._restore_move_snapshot(self._move_guard or [])
                    scene._point_cross_hint = QPointF(hit)
                    scene.update()
            self._press_pos = None
            self._point_slide = None
            self._move_guard = None
            self._wire_follow_paths = None
            scene.finalize_device_move()

    def _restore_move_snapshot(self, snapshot):
        """还原拖动前的元件位置、导线路径和连接数据。"""
        if self._press_pos is None:
            return
        scene = self.scene_ref
        self._no_grid = True
        try:
            self.setPos(QPointF(self._press_pos))
        finally:
            self._no_grid = False
        # Qt 可能忽略极小的 setPos 差值，但存档坐标仍应精确回到起点。
        self.element["x"] = self._press_pos.x()
        self.element["y"] = self._press_pos.y()
        if scene is None:
            return
        restored = []
        for d in snapshot:
            w = scene.find_wire_item(d.get("uid"))
            if w is None:
                continue
            w.wire.clear()
            w.wire.update(d["data"])
            restored.append(w)
        for w in restored:
            if not w.wire.get("aux_base"):
                w.refresh()
        scene._refresh_aux_wires()

    def _attached_aux_wires(self):
        """本元件任意引脚被手动接入导线时，返回 [(辅助接线, 宿主导线), ...]。

        接入关系与点位同源：辅助接线的 `a.el` 是本元件 uid，
        `aux_base = {"uid": 宿主 uid, "pos": 接入点}`。
        多引脚插头/整件可能同时存在多根辅助接线，这里全部返回，
        用于“有任意引脚已接入 → 本体锁定拖动”的判定。
        """
        scene = self.scene_ref
        uid = (self.element or {}).get("uid")
        if scene is None or not uid:
            return []
        out = []
        for it in scene.items():
            if not isinstance(it, WireItem) or not it.wire.get("aux_base"):
                continue
            a = it.wire.get("a") or {}
            if a.get("el") != uid:
                continue
            base = it.wire.get("aux_base") or {}
            host = scene.find_wire_item(base.get("uid")) if base.get("uid") else None
            if host is not None and host is not it and len(host._points) >= 2:
                out.append((it, host))
        return out

    def _point_move_wires(self):
        """返回实际接到点位的导线。"""
        if not self.is_point or self.scene_ref is None:
            return set()
        wires = {wire for wire in self.scene_ref._device_wires(self.element.get("uid"))
                 if wire._points and not wire.wire.get("aux_base")}
        wires.update(host for _, host in self._attached_aux_wires())
        return wires

    def _point_slide_bounds(self):
        """按按下时与点位相接的线段锁定方向，允许拉长线端。"""
        scene = self.scene_ref
        wires = self._point_move_wires()
        pins = self.pin_points() if wires else []
        if not pins:
            return None
        point = pins[0][1]
        auxiliaries = self._attached_aux_wires()
        aux_hosts = {host for _, host in auxiliaries}
        supports = [(wire, None) for wire in wires - aux_hosts]
        supports.extend((aux, host) for aux, host in auxiliaries if len(aux._points) >= 2)
        supports.extend((host, aux) for aux, host in auxiliaries if len(aux._points) < 2)
        limits = [[-math.inf, math.inf], [-math.inf, math.inf]]
        for wire, related in supports:
            path = [QPointF(*p) for p in scene._simplify_point_list(
                [p.toTuple() for p in wire._points])]
            segment = next(((a, b) for a, b in zip(path, path[1:])
                            if _pt_seg_dist(point, a, b) <= 1.2), None)
            if segment is None:
                return [[0, 0], [0, 0]]
            a, b = segment
            axis = 0 if abs(a.y() - b.y()) <= 0.6 else 1
            coord = QPointF.x if axis == 0 else QPointF.y
            lo, hi = sorted((coord(a) - coord(point), coord(b) - coord(point)))
            end = _endpoint_key(path, point.x(), point.y())
            aux_lead = bool(wire.wire.get("aux_base"))
            follows_host_end = related is not None and not aux_lead and scene._aux_terminal_host(related)
            if end is not None and (related is None or aux_lead or follows_host_end):
                bend = b if end == "a" else a
                can_reach_bend = aux_lead or len(path) > 2
                clearance = 0.0 if can_reach_bend else GRID
                if abs(lo) <= 1.2:
                    lo, hi = -math.inf, max(0.0, hi - clearance)
                elif abs(hi) <= 1.2:
                    lo, hi = min(0.0, lo + clearance), math.inf
                if related is None and len(path) > 2:
                    lo, hi = -math.inf, math.inf
                # 与垂直宿主相接的辅助线可以收为零，也可以在同轴另一侧重新拉出。
                if aux_lead and len(path) == 2:
                    opposite = "v" if axis == 0 else "h"
                    if related.segment_orientation_at(bend, tol=1.2) == opposite:
                        lo, hi = -math.inf, math.inf
            for anchor in scene._wire_junction_points(wire) + wire._tap_points():
                if _pt_seg_dist(anchor, a, b) <= 1.2:
                    distance = coord(anchor) - coord(point)
                    if distance < -1.2:
                        lo = max(lo, distance + 1.2)
                    elif distance > 1.2:
                        hi = min(hi, distance - 1.2)
            limits[axis][0] = max(limits[axis][0], min(0.0, lo))
            limits[axis][1] = min(limits[axis][1], max(0.0, hi))
            limits[1 - axis] = [0, 0]
        return limits

    def _pin_crossing_hit(self):
        """点位任一引脚圆心是否压在导线交叉处（十字/T 型）→ 返回交叉点坐标或 None。"""
        scene = self.scene_ref
        if scene is None:
            return None
        for _key, sp, _dir in self.pin_points():
            hit = scene._crossing_at_pos(sp)
            if hit is not None:
                return hit
        return None

    def allows_single_contact(self):
        """独立放置的插头点位、端子点位与单点插头都允许单点接线。"""
        if len(self._pins) != 1:
            return False
        if self.is_point:
            return True
        connectors = self.device.get("connectors") or []
        if self._connector_id is not None:
            connectors = [c for c in connectors if c.get("id") == self._connector_id]
        if connectors:
            return sum(len(c.get("pins") or []) for c in connectors) == 1
        return len(self._pins_all) == 1

    def _cursor_pin_offset(self):
        """按屏幕方向选择最上排最右侧的实际引脚，兼容旋转和镜像。"""
        pins = self.pin_points()
        if not pins:
            return None
        anchor = min((pt for _, pt, _ in pins), key=lambda pt: (round(pt.y(), 4), -pt.x()))
        return anchor - self.pos()

    def _snap_drag_position(self, requested):
        """拖动时让引脚中心同高或同列，已接导线的约束优先。"""
        scene = self.scene_ref
        # 图框只界定出图范围，元件可移到框外。
        value = QPointF(requested) if getattr(self, "_no_grid", False) else scene._snap(requested)
        if self.is_point and not getattr(self, "_no_grid", False):
            limits = self._point_slide if self._press_pos is not None else self._point_slide_bounds()
            if limits is not None:
                origin = self._press_pos if self._press_pos is not None else self.pos()
                pin = self.pin_points()[0][1]
                offset = pin - self.pos()
                wanted = requested + offset
                snapped = scene._snap(wanted)
                # 辅助接线落回宿主时允许精确吸附到非网格坐标，线头在松手后恢复宿主轴向。
                for aux, host in self._attached_aux_wires():
                    if not aux._points:
                        continue
                    anchor = aux._points[-1]
                    axis = host.segment_orientation_at(anchor, tol=1.2)
                    if (axis == "v" and limits[1] == [0, 0]
                            and abs(wanted.x() - anchor.x()) <= GRID / 2):
                        snapped.setX(anchor.x())
                    elif (axis == "h" and limits[0] == [0, 0]
                          and abs(wanted.y() - anchor.y()) <= GRID / 2):
                        snapped.setY(anchor.y())
                delta = snapped - offset - origin
                if self._press_pos is not None and scene is not None:
                    raw = requested - origin
                    normal = ((limits[0] == [0, 0] and abs(raw.x()) > 1.2)
                              or (limits[1] == [0, 0] and abs(raw.y()) > 1.2))
                    scene._edge_hint = ((pin, i18n.tr("点位只能沿导线方向移动"))
                                        if normal else None)
                    scene.update()
                return origin + QPointF(max(limits[0][0], min(limits[0][1], delta.x())),
                                        max(limits[1][0], min(limits[1][1], delta.y())))
        grabber = scene.mouseGrabberItem() if scene is not None else None
        dragging = (scene is not None and scene.mode == "select"
                    and (grabber is self or self.isSelected() and isinstance(grabber, DeviceItem)))
        if not dragging:
            return value
        if (getattr(self, "_no_grid", False) or grabber is not self
                or any(isinstance(it, DeviceItem) and it is not self for it in scene.selectedItems())):
            return value

        x_match, y_match = scene._drag_pin_matches(self, requested)
        snapped = QPointF(
            requested.x() + x_match[1].x() - x_match[0].x() if x_match else value.x(),
            requested.y() + y_match[1].y() - y_match[0].y() if y_match else value.y())
        snapped = self._limit_wire_travel(snapped)
        scene._show_drag_pin_guides(x_match, y_match, snapped - requested)
        return snapped

    def _limit_wire_travel(self, target):
        """以按下时的直线为基准，避免引脚越过另一端或把导线压成零长度。"""
        if self._press_pos is None or not self._move_guard or self.is_point:
            return target
        uid = self.element["uid"]
        delta = target - self._press_pos
        for saved in self._move_guard:
            wire, path = saved["data"], saved["before"]
            if len(path) != 2 or wire.get("aux_base") or wire.get("diagonal"):
                continue
            a = (wire.get("a") or {}).get("el") == uid
            b = (wire.get("b") or {}).get("el") == uid
            if a == b:
                continue
            span = path[1] - path[0] if a else path[0] - path[1]
            for axis in (0, 1):
                length = span.x() if axis == 0 else span.y()
                if abs(length) <= 0.01:
                    continue
                limit = math.copysign(max(0.0, abs(length) - GRID), length)
                distance = delta.x() if axis == 0 else delta.y()
                if (distance - limit) * length > 0:
                    if axis == 0:
                        delta.setX(limit)
                    else:
                        delta.setY(limit)
        return self._press_pos + delta

    def paint(self, painter, option, widget=None):
        languages = getattr(self.scene_ref, "drawing_languages", None)
        text_filter = None
        if languages and languages.active != drawing_languages.CHINESE:
            def text_filter(text):
                return languages.translate("schematic", text)

        text_color = self._text_color
        if DARK_CANVAS and self.scene_ref is not None and self.scene_ref._find_context_dimmed():
            text_color = _find_gray(text_color if text_color.isValid() else "#212121")
        text_painter = painter
        if text_color.isValid() or text_filter is not None:
            text_painter = _DeviceTextPainter(painter, text_color=text_color,
                                              text_filter=text_filter)
        if self._mirror_x or self._mirror_y:
            painter.save()
            original = painter.worldTransform()
            painter.setWorldTransform(self._geometry_mirror, True)
            try:
                self._paint_base(_DeviceTextPainter(painter, original, text_color,
                                                     text_filter), option, widget)
            finally:
                painter.restore()
        else:
            self._paint_base(text_painter, option, widget)
        self._paint_cross_ref_label(text_painter)
        if self.element.get("locked") and not getattr(self.scene_ref, "pdf_export_mode", False):
            badge = self._geometry_mirror.mapRect(
                QRectF(-self._w / 2, -self._h / 2, self._w, self._h))
            _paint_position_lock(painter, badge.topRight() + QPointF(6, -6), 1.3)

    def _paint_cross_ref_label(self, painter):
        """可选：在元件下方绘制跨页交叉引用短标注（设置里可开关）。"""
        scene = self.scene_ref
        if scene is None or not getattr(scene, "show_cross_ref_labels", False):
            return
        provider = getattr(scene, "cross_ref_provider", None)
        if provider is None:
            return
        try:
            text = provider(self)
        except Exception:
            text = ""
        if not text:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor("#1565c0")))
        f = QFont()
        f.setPointSizeF(7.5)
        painter.setFont(f)
        painter.drawText(QRectF(-self._w / 2 - 30, self._h / 2 + 12,
                                self._w + 60, 16),
                         Qt.AlignmentFlag.AlignCenter, text)

    def _paint_base(self, painter, option, widget=None):
        # 每个元件每次绘制只允许出现一处 {remark}（元件备注），
        # 不按引脚 / 插头重复；标志在本次绘制周期内共享。
        self._remark_drawn = False
        self._remark_owner_ok = None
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
            part_sym = None      # 含元件级说明的引脚图形（不一定是第一个引脚）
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
                    self._draw_pin_number(painter, QRectF(pt.x() - 8, pt.y(), 16, 18),
                                          Qt.AlignmentFlag.AlignCenter, str(label or pid or ""))
                    continue
                if first_sym is None:
                    first_sym = sym
                if part_sym is None and any(
                        isinstance(l, dict) and l.get("scope") == "part"
                        for l in (sym.get("labels") or [])):
                    part_sym = sym
                _bp = (sym.get("pins") or [{}])[0]
                base = QPointF(float(_bp.get("x", 0) or 0), float(_bp.get("y", 0) or 0))
                painter.save()
                painter.translate(pt.x() - base.x(), pt.y() - base.y())
                self._paint_symbol_shapes(painter, sym)
                painter.restore()
                covered = self._paint_template_pin_labels(painter, sym, only_key=key)
                self._paint_default_pin_numbers(painter, sym, covered, only_key=key)
            # 零部件级说明：只画一次；优先用真正带元件级说明的引脚图形，
            # 这样在任意一个点位（如 {pin:引脚ID}）添加的说明都能显示出来
            label_sym = part_sym or first_sym
            if label_sym is not None:
                self._paint_part_labels(painter, label_sym)
                has_part_labels = part_sym is not None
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
                self._draw_pin_number(painter, QRectF(pt.x() - 8, pt.y(), 16, 18),
                                      Qt.AlignmentFlag.AlignCenter, str(label or pid or ""))
        # 外框：有模板/逐引脚图形时不再额外生成框线（图形范围以自定义图形为准）
        if not self._terminal_template and not self._pin_symbols_map:
            painter.setPen(QPen(QColor(CAT_COLORS.get(self.category, "#546e7a")), 1.6))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect)

    def _label_connector(self, pid, model):
        """说明跟随放置的插头。旧图按引脚归属匹配，型号仅在唯一时可用。"""
        connectors = self.device.get("connectors") or ()
        if self._connector_id is not None:
            for conn in connectors:
                if conn.get("id") == self._connector_id:
                    return conn
        if pid is not None:
            owners = [c for c in connectors if any(
                str(p.get("id")) == str(pid) for p in c.get("pins") or ())]
            if len(owners) == 1:
                return owners[0]
            if owners:
                connectors = owners
        if model:
            connectors = [c for c in connectors if c.get("model") == model]
        return connectors[0] if len(connectors) == 1 else {}

    def _label_plug_fields(self, pid, model):
        conn = self._label_connector(pid, model)
        number = conn.get("plug_no") or ""
        if self.category == "terminal":
            number = self._terminal_seq() or number
        return (conn.get("model") or model or "", conn.get("model_wire") or "",
                number, len(conn.get("pins") or self._pins_all))

    def _pin_meta(self, pid):
        """返回引脚类型、定义和备注。"""
        if pid is None:
            return "", "", ""
        for c in self.device.get("connectors", []) or []:
            for p in c.get("pins", []) or []:
                if isinstance(p, dict) and p.get("id") == pid:
                    return (str(p.get("definition") or ""),
                            str(p.get("description") or ""),
                            str(p.get("remark") or ""))
        return "", "", ""

    def _point_remark(self, pid, plug_model=""):
        if not self._point_remarks or pid is None:
            return ""
        if self._connector_id is not None:
            return self._point_remarks.get(point_remark_key(self._connector_id, pid), "")
        matches = [conn for conn in self.device.get("connectors") or ()
                   if any(pin.get("id") == pid for pin in conn.get("pins") or ())]
        if len(matches) > 1 and plug_model:
            matches = [conn for conn in matches if conn.get("model") == plug_model]
        if len(matches) == 1:
            return self._point_remarks.get(point_remark_key(matches[0]["id"], pid), "")
        return ""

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
        pin_map = self._pin_label_map()
        for i, (label, md, pt, pid) in enumerate(self._pins):
            key = pid if pid is not None else f"idx:{i}"
            if only_key is not None and key != only_key:
                continue
            plug_name, wire_name, plug_no, n = self._label_plug_fields(pid, md)
            pin_def, pin_desc, pin_remark = self._pin_meta(pid)
            for l in labels:
                raw = normalize_label_template(l.get("text", "{pin}"))
                has_remark = "{remark}" in raw
                draw_remark = (has_remark and not self._remark_drawn
                               and self._may_draw_remark())
                # 元件备注属于整个元件：全元件只画一处（同一元件的其它实例也不重复）；
                # 其余位置只去掉备注部分，标签里的 {pin} 等占位符仍照常显示。
                lx, ly = float(l.get("x", 0)), float(l.get("y", 0))
                tx, ty = min(tmpl_pins, key=lambda t: math.hypot(t[0] - lx, t[1] - ly))
                text = fill_label_placeholders(
                    raw,
                    pin_label=label, part_name=self._device_name(),
                    plug=plug_name, wire_plug=wire_name or "", term=self._terminal_seq(),
                    part=self._part_name(), plug_no=plug_no or "",
                    element=self._part_name(), pin_def=pin_def, pin_desc=pin_desc,
                    pin_remark=pin_remark,
                    point_remark=self._point_remark(pid, md),
                    point_remark_for=self._point_remark,
                    remark=self._part_remark() if draw_remark else "",
                    pin_map=pin_map, pin_meta_for=self._pin_meta,
                    count=n, tag=self.element.get("tag", ""),
                    model=self.device.get("part_number", ""),
                    preserve_pin_label=self.category == "terminal")
                if not text.strip():
                    continue     # 替换后为空：交给默认序号，避免出现空白
                if draw_remark:
                    self._remark_drawn = True
                pos = QPointF(pt.x() + lx - tx, pt.y() + ly - ty)
                if raw.strip() == "{pin}":
                    pos = self._geometry_mirror.map(pos)
                self._draw_label_text(painter, l, pos, text)
                if "{point_remark}" not in raw or "{pin}" in raw:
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
        painter.setPen(QPen(INK(DEFAULT_SYMBOL_TEXT_COLOR)))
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
            if base.get("lr_anchor") == "center":
                self._draw_centered_pin_number(painter, pt + QPointF(lr_x, lr_y), text)
            else:
                self._draw_pin_number(painter, QRectF(pt.x() + lr_x - 30, pt.y() + lr_y - 14, 60, 14),
                                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, text)

    def _paint_part_labels(self, painter, tmpl):
        """绘制模板里的零部件级说明文字（scope=part）：每个实例只画一次。

        用于插头名+点位数、零部件名等整体说明；支持 {name}/{plug}/{count} 占位符。
        """
        labels = [l for l in (tmpl.get("labels") or [])
                  if isinstance(l, dict) and l.get("scope") == "part"]
        if not labels:
            return
        visible = self._pins or self._pins_all
        md = visible[0][1] if visible else ""
        owner_pid = visible[0][3] if visible else None
        plug_name, wire_name, plug_no, n = self._label_plug_fields(owner_pid, md)
        # 单引脚实例（从设备中调用单个引脚）：部件说明同样支持 {pin} 显示引脚序号
        pin_label = self._pins[0][0] if len(self._pins) == 1 else ""
        pin_id = self._pins[0][3] if len(self._pins) == 1 else None
        pin_def, pin_desc, pin_remark = self._pin_meta(pin_id)
        for l in labels:
            raw = normalize_label_template(l.get("text", "{name}"))
            has_remark = "{remark}" in raw
            draw_remark = (has_remark and not self._remark_drawn
                           and self._may_draw_remark())
            # 元件备注属于整个元件：全元件只画一处（引脚级说明已画过则去掉备注部分）
            text = fill_label_placeholders(
                raw,
                pin_label=pin_label,
                part_name=self._device_name(),
                plug=plug_name, wire_plug=wire_name, term=self._terminal_seq(),
                part=self._part_name(), plug_no=plug_no,
                element=self._part_name(), pin_def=pin_def, pin_desc=pin_desc,
                pin_remark=pin_remark,
                point_remark=self._point_remark(pin_id, md),
                point_remark_for=self._point_remark,
                remark=self._part_remark() if draw_remark else "", pin_map=self._pin_label_map(),
                pin_meta_for=self._pin_meta,
                count=n, tag=self.element.get("tag", ""),
                model=self.device.get("part_number", ""),
                preserve_pin_label=self.category == "terminal")
            if not text.strip():
                continue
            if draw_remark:
                self._remark_drawn = True
            pos = QPointF(float(l.get("x", 0)), float(l.get("y", 0)))
            pin_ref = re.fullmatch(r"\{pin:([^{}]+)\}", raw.strip())
            if ((raw.strip() == "{pin}" and pin_id is not None)
                    or (pin_ref and any(str(pid) == pin_ref[1].strip() for _, _, _, pid in self._pins))):
                pos = self._geometry_mirror.map(pos)
            self._draw_label_text(painter, l, pos, text)

    @staticmethod
    def _draw_label_text(painter, l, pos, text):
        """按标签配置绘制文字，兼容未迁移的旧版左上角坐标。"""
        f = QFont()
        f.setPointSizeF(float(l.get("size", 7.5)))
        painter.setFont(apply_text_format(f, l))
        painter.setPen(QPen(INK(l.get("stroke") or DEFAULT_SYMBOL_TEXT_COLOR)))
        rot = float(l.get("rotation", 0) or 0)
        metrics = painter.fontMetrics()
        painter.save()
        painter.translate(pos)
        if rot:
            painter.rotate(rot)
        if l.get("anchor") == "center":
            _draw_symbol_centered_text(painter, QPointF(), text)
        else:
            for line, value in enumerate(text.split("\n")):
                painter.drawText(QPointF(0, metrics.ascent() + line * metrics.lineSpacing()), value)
        painter.restore()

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

        各图形的旋转与镜像沿用编辑器保存的参考点。
        """
        for s in (sym or {}).get("shapes", []):
            t = s.get("type")
            painter.save()
            transform = self._symbol_shape_transform(s)
            if not transform.isIdentity():
                painter.setTransform(transform, True)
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
            if t == "dxf":
                from .dxf_symbol import paint_dxf
                paint_dxf(painter, s, INK(s.get("stroke", "#212121")),
                          text_color=INK(s.get("text_color") or DEFAULT_SYMBOL_TEXT_COLOR))
            elif t == "rect":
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
                painter.setFont(apply_text_format(f, s))
                painter.setPen(QPen(INK(s.get("stroke") or DEFAULT_SYMBOL_TEXT_COLOR)))
                if s.get("anchor") == "center":
                    _draw_symbol_centered_text(painter, QPointF(s["x"], s["y"]), s.get("text", ""))
                else:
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


def _pt_seg_dist(p, a, b):
    """点 p 到线段 a-b 的最近距离（用于判断导线之间是否相接）。"""
    ax, ay = float(a.x()), float(a.y())
    bx, by = float(b.x()), float(b.y())
    px, py = float(p.x()), float(p.y())
    dx, dy = bx - ax, by - ay
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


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
    """两条线段是否有“长度大于 0”的共线重叠（仅端点相接不算）。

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
    elif (ah or av) and (bh or bv):
        return False
    else:
        step = a2 - a1
        length = math.hypot(step.x(), step.y())
        if length <= tol:
            return False
        unit = step / length
        starts = (b1 - a1, b2 - a1)
        if any(abs(unit.x() * p.y() - unit.y() * p.x()) > tol for p in starts):
            return False
        lo1, hi1 = 0.0, length
        lo2, hi2 = sorted(QPointF.dotProduct(unit, p) for p in starts)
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


def _nearest_on_polyline(pts, pos, inset=0.0):
    """折线上离 pos 最近的点（QPointF）。

    内缩边界（边缘保护）：inset>0 时每段允许区间为
    [段起点 + inset, 段终点 - inset]（沿该段轴向计算），越界一律夹在
    内缩后的边界上，横宿主只改 x、竖宿主只改 y。
    折线按“当前所在那一段”各自内缩，因此拐点附近同样留出 inset。
    若某段长度 ≤ 2*inset（区间为空），退化取该段中点，避免出现反向区间。
    inset=0 时退化为普通投影（每段 [0, 1]）。
    """
    if not pts:
        return None
    best = None
    bd = float("inf")
    n = len(pts)
    for i in range(n - 1):
        a, b = pts[i], pts[i + 1]
        dx, dy = b.x() - a.x(), b.y() - a.y()
        seg2 = dx * dx + dy * dy
        if seg2 < 0.01:
            c = QPointF(a)
        elif inset > 0:
            length = math.sqrt(seg2)
            if length <= 2 * inset:
                # 短段区间为空：退化到段中点
                c = QPointF((a.x() + b.x()) / 2.0, (a.y() + b.y()) / 2.0)
            else:
                lo, hi = inset / length, 1.0 - inset / length
                t = max(lo, min(hi, ((pos.x() - a.x()) * dx
                                     + (pos.y() - a.y()) * dy) / seg2))
                c = QPointF(a.x() + t * dx, a.y() + t * dy)
        else:
            t = max(0.0, min(1.0, ((pos.x() - a.x()) * dx
                                   + (pos.y() - a.y()) * dy) / seg2))
            c = QPointF(a.x() + t * dx, a.y() + t * dy)
        d = (pos.x() - c.x()) ** 2 + (pos.y() - c.y()) ** 2
        if d < bd:
            bd = d
            best = c
    if best is None:
        best = QPointF(pts[0])
    return best


def _dist_to_polyline(pts, pos, inset=0.0):
    """点到折线的最短距离，用于在已有连线上做 T 型并线。

    inset 见 `_nearest_on_polyline`。连接端判定默认按完整段量距（inset=0）：
    能落在内缩区间里的点必然也在完整段上，不会出现“画着连接点却算断开”。
    """
    q = _nearest_on_polyline(pts, pos, inset)
    if q is None:
        return 1e9
    return math.hypot(pos.x() - q.x(), pos.y() - q.y())


def wire_bundle_color(wire):
    """线束图使用的线材颜色：bundle_color 优先，缺省回退导线绘制色。

    bundle_color 可存颜色名称（设置页色板里的“红/白/蓝”…）或历史 #hex；
    统一解析成可渲染的 #hex 返回（`bundle_color_hex` 作为自定义名称的兜底）。
    线束颜色只影响线束图中该线束/电缆的显示，原理图导线自身始终用 color 绘制，
    两个字段互不覆盖，也不影响线号标注文字。
    """
    w = wire if isinstance(wire, dict) else {}
    raw = str(w.get("bundle_color") or "").strip()
    h = wire_color_hex(raw)
    if h:
        return h
    extra = str(w.get("bundle_color_hex") or "").strip()
    c = QColor(extra)
    if c.isValid():
        return c.name()
    if raw:
        return raw                  # 旧数据/无法解析的名称原样返回
    return str(w.get("color") or "")


class _WireBundleProxy:
    """给 wire dict 套上 WireItem 的几何接口，供 _wires_joined 复用。"""

    __slots__ = ("wire", "_points")

    def __init__(self, wire, points):
        self.wire = wire
        self._points = points


def _wire_at_break(wire, p, tol=1.5):
    """p 是否是 wire（原始 dict）的断口位置。"""
    if p is None or not isinstance(wire, dict):
        return False
    for m in wire.get("break_marks") or []:
        try:
            if (abs(float(m[0]) - p.x()) <= tol
                    and abs(float(m[1]) - p.y()) <= tol):
                return True
        except (TypeError, ValueError, IndexError):
            continue
    return False


def _wire_conn_value(wire, k):
    """从 wire dict 读端口的持久连接值（宿主 uid 字符串或 True）；无则 None。"""
    d = (wire or {}).get("end_conn")
    if isinstance(d, dict):
        v = d.get(k)
        if v:
            return v
    return None


def wire_has_pin_access(w):
    """导线是否接入了元件点位（设备引脚/点位）：命中即整条锁死。

    三类物理接入，与 `WireItem._has_pin_access` 同口径：
      1. 辅助接线自身（`wire["aux_base"]` 为真）；
      2. 端点接引脚（`wire["a"/"b"]` 直接引用，或端点坐标压在引脚上）；
      3. 本线上有 `aux_base` 正式接入点（点位经辅助接线挂在中段/端点）。
    只读主线自身字段会漏掉第 2/3 类（实测主线 a/b/end_conn/aux_base 全为 null），
    所以这里必须同时反查辅助接线。
    """
    wire = getattr(w, "wire", None)
    if not isinstance(wire, dict):
        return False
    if wire.get("aux_base"):
        return True
    if w._pin_ends():
        return True
    return bool(w._tap_points())


def _aux_host_anchor(host, base_pos=None, pin_pos=None, *, preserve_contact=False):
    """辅助接线锚点：端点接入不内缩；中段接入按 CONN_INSET 夹取。

    端点接入判定：引脚坐标与宿主首/尾端点重合（≤1.0）。
    端点接入若也做 `CONN_INSET` 内缩，`aux_base.pos` 会与可见引脚/端点
    相差 2 格，按下真实端点时既锁不住、又会误命中辅助线。
    """
    if host is None or len(getattr(host, "_points", []) or []) < 2:
        return None
    if pin_pos is not None:
        for ep in (host._points[0], host._points[-1]):
            if math.hypot(ep.x() - pin_pos.x(), ep.y() - pin_pos.y()) <= 1.0:
                return QPointF(ep)
        if base_pos is not None:
            # 已接在同一线段上的引脚继续贴着原线，宿主缩短时不强制内缩锚点。
            # 否则会从原本重合的位置拉出一截共线的辅助接线。
            for a, b in zip(host._points, host._points[1:]):
                if (_pt_seg_dist(base_pos, a, b) <= 1.2
                        and _pt_seg_dist(pin_pos, a, b) <= 0.15):
                    return QPointF(pin_pos)
    if (preserve_contact and base_pos is not None
            and _dist_to_polyline(host._points, base_pos) <= 0.15):
        return QPointF(base_pos)
    q = base_pos if base_pos is not None else pin_pos
    if q is None:
        return None
    if base_pos is not None and any(_same_pt(base_pos, p, 0.8)
                                    for p in (host._points[0], host._points[-1])):
        return host.nearest_on_path(base_pos)
    return host.nearest_on_path(q, CONN_INSET)


def _endpoint_key(pts, cx, cy, tol=0.8):
    """(cx, cy) 是否落在折线 pts 的首/尾端点：返回 "a"/"b"/None。"""
    if len(pts) < 2:
        return None
    if abs(pts[0].x() - cx) < tol and abs(pts[0].y() - cy) < tol:
        return "a"
    if abs(pts[-1].x() - cx) < tol and abs(pts[-1].y() - cy) < tol:
        return "b"
    return None


def cross_blocks_by_uid(pages):
    return {str(element["uid"]): element for page in pages for element in page.get("elements", [])
            if isinstance(element, dict) and element.get("type") == "cross_block"
            and element.get("uid")}


def cross_block_wire_names(wire, blocks):
    """返回导线两端实际接入的可见跨接块点位。"""
    names = {}
    for end in ("a", "b"):
        ref = wire.get(end)
        if not isinstance(ref, dict) or not ref.get("pin"):
            continue
        block = blocks.get(str(ref.get("el")))
        if block is None:
            continue
        pin = str(ref["pin"])
        if pin in (block.get("hide_point_labels") or ()):
            continue
        block_name = block.get("name") or "跨接块"
        names[f"{block_name}.{pin}"] = None
    return tuple(names)


def wires_joined(a_wire, a_pts, b_wire, b_pts):
    """两根导线是否“实际电气连通”（场景、跨页查找、ERC、线号归并共用）。

    判定：
      1) 端点对端点重合 → 同一根线在此续接；
      2) 一根导线的端点落在另一根导线路径上，且该端带持久 `end_conn` 接入标记
         （或旧数据只记 True）→ 连通；无标记的纯几何相碰不算；
      3) 共线重叠 → 连通；单纯十字交叉不算；
      4) 两线之间**所有**接触点都在任一方 `break_marks` 断口上 → 电气断开。
    旧口径里查找索引/ERC 各自按纯几何、`net_id` 分组，断口不参与，
    导致 T 型在连接点打断后三根线仍被当成一条；本函数是唯一判定来源。
    """
    if len(a_pts) < 2 or len(b_pts) < 2:
        return False
    contacts = []
    # 硬边界：连接点一律被夹在宿主段内（两端各内缩 2 格），接触判定按完整段
    # 量距即可——能落在内缩区间的点必然在段上，保证“画着连接点”与“算作连通”一致。
    for k, pt in (("a", a_pts[0]), ("b", a_pts[-1])):
        if _dist_to_polyline(b_pts, pt) <= 3.0:
            contacts.append((pt, k, a_wire, b_wire, b_pts))
    for k, pt in (("a", b_pts[0]), ("b", b_pts[-1])):
        if _dist_to_polyline(a_pts, pt) <= 3.0:
            contacts.append((pt, k, b_wire, a_wire, a_pts))
    # 断口：所有接触点都被任一方标为断口 → 电气上不再相连
    if contacts and all(_wire_at_break(a_wire, pt) or _wire_at_break(b_wire, pt)
                        for pt, _k, _t, _o, _tp in contacts):
        return False
    ca = str((a_wire or {}).get("cross_ref") or "").strip()
    cb = str((b_wire or {}).get("cross_ref") or "").strip()
    if ca and ca == cb:
        return True
    for pt, k, toucher, target, target_pts in contacts:
        if _endpoint_key(target_pts, pt.x(), pt.y()) is not None:
            return True         # 端点对端点：同一根线在此续接（拐角/分段）
        v = _wire_conn_value(toucher, k)
        if v is None:
            continue            # 纯几何接触（拖动造成）→ 不算接通
        if not isinstance(v, str) or v == str((target or {}).get("uid")):
            return True
    return bool(_polyline_overlaps(a_pts, b_pts))


def wire_rays_at(points, contact):
    """Orthogonal directions in which the wire leaves a contact."""
    rays = set()
    for a, b in zip(points, points[1:]):
        if _pt_seg_dist(contact, a, b) > 1.2:
            continue
        axis = 0 if abs(b.x() - a.x()) >= abs(b.y() - a.y()) else 1
        for endpoint in (a, b):
            delta = endpoint - contact
            along = delta.x() if axis == 0 else delta.y()
            if abs(along) > 1.2:
                rays.add((axis, 1 if along > 0 else -1))
    return rays


def wire_contact_group(wire, point, paths):
    """Find the wires electrically joined at this particular point."""
    touching = {}
    for record, points in paths:
        if (_wire_at_break(record, point) or record.get("aux_base")
                or not wire_rays_at(points, point)):
            continue
        touching[id(record)] = (record, _endpoint_key(points, point.x(), point.y()), points)
    if id(wire) not in touching:
        return []
    connected = [touching.pop(id(wire))]
    for record, end, _ in connected:
        for key, (other, other_end, _) in list(touching.items()):
            conn = _wire_conn_value(record, end)
            other_conn = _wire_conn_value(other, other_end)
            if ((end and other_end)
                    or (end and (conn is True or conn == other.get("uid") and conn is not None))
                    or (other_end and (other_conn is True
                                       or other_conn == record.get("uid") and other_conn is not None))):
                connected.append(touching.pop(key))
    return [(record, wire_rays_at(points, point)) for record, _, points in connected]


def clear_wire_designation(wire, parent=None, *, restore_parent=True):
    """Remove the label and optionally restore the parent line's identity."""
    name = wire.get("branch_parent")
    for field in ("wire_designation", "branch_parent", "annot_prefix",
                  "annot_marks", "annot_offsets", "annot_width", "annot_color",
                  "bundle_color", "bundle_color_hex",
                  "cross_annot_inherited", "branch_child_end"):
        wire.pop(field, None)
    if name and restore_parent:
        wire["wire_designation"] = name
        wire["annot_marks"] = []
        for field in ("annot_prefix", "annot_width", "annot_color"):
            if parent is not None and field in parent:
                wire[field] = parent[field]


def wire_direction_spans(points):
    """Merge same-direction neighbors into one visible straight run."""
    runs = []
    for a, b in zip(points, points[1:]):
        if _same_pt(a, b):
            continue
        if runs:
            start, end = runs[-1]
            previous, step = end - start, b - a
            cross = previous.x() * step.y() - previous.y() * step.x()
            if abs(cross) < 0.01 and QPointF.dotProduct(previous, step) > 0:
                runs[-1] = (start, b)
                continue
        runs.append((a, b))
    return runs


def _annotation_fraction(a, b):
    """按几何方向从左或从上取 40%，与画线方向无关。"""
    forward = a.x() <= b.x() if abs(b.x()-a.x()) >= abs(b.y()-a.y()) else a.y() <= b.y()
    return 0.4 if forward else 0.6


def wire_annotation_mid(points):
    ends = max(wire_direction_spans(points),
               key=lambda pair: (pair[1] - pair[0]).manhattanLength(),
               default=None)
    if ends is None:
        return None
    a, b = ends
    return a + (b-a) * _annotation_fraction(a, b)


def wire_bundles(wire_dicts, *, include_geometric_contacts=True):
    """把导线 dict 按线束分组（跨页自动标注用）。

    连接规则 = WireItem._wires_joined（同一 cross_ref 名称 / 端点相接 /
    带 end_conn 标记的 T 接 / 共线重叠）+ 连接点几何接触：
    只要一根线的端点搭在另一根线路径上（含端点重合），用户眼里就是“连接点”，
    线号/线束必须视为同一根线。`_wires_joined` 对无标记的 T 接不算连通，
    但拆分/拖动/旧数据常会丢标记，若按它分组，同一段连接会得到两个线号
    （自动标注重复的根因），因此这里再补一次几何并查。
    输入 dict 可能只有 points 或 _geom（渲染折线）；没有几何的导线各自成组。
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

    def _contact_point(pa, pb):
        """端点搭在对方线上（含端点重合）且不在断口 → 视为连接点连通。"""
        if _polyline_overlaps(pa._points, pb._points):
            return True
        hits = []
        for pt in (pa._points[0], pa._points[-1]):
            if _dist_to_polyline(pb._points, pt) <= 3.0:
                hits.append((pt, pa.wire, pb.wire))
        for pt in (pb._points[0], pb._points[-1]):
            if _dist_to_polyline(pa._points, pt) <= 3.0:
                hits.append((pt, pb.wire, pa.wire))
        if not hits:
            return False
        return not all(_wire_at_break(w1, pt) or _wire_at_break(w2, pt)
                       for pt, w1, w2 in hits)

    for i in range(n):
        if len(proxies[i]._points) < 2:
            continue
        for j in range(i + 1, n):
            if len(proxies[j]._points) < 2:
                continue
            if (WireItem._wires_joined(proxies[i], proxies[j])
                    or (include_geometric_contacts and _contact_point(proxies[i], proxies[j]))):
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
    """p 是否落在线段 a-b 内部（不含两端点）。"""
    if _same_pt(a, p, tol) or _same_pt(b, p, tol):
        return False
    if abs(a.y() - b.y()) <= 0.6:      # 水平段
        return (abs(p.y() - a.y()) <= tol
                and min(a.x(), b.x()) - tol <= p.x() <= max(a.x(), b.x()) + tol)
    if abs(a.x() - b.x()) <= 0.6:      # 垂直段
        return (abs(p.x() - a.x()) <= tol
                and min(a.y(), b.y()) - tol <= p.y() <= max(a.y(), b.y()) + tol)
    return _pt_seg_dist(p, a, b) <= tol


def _path_has_self_overlap(pts, tol=0.6):
    """折线自身是否有同轴重叠（折返压线，短到 1px 也算）。

    画线时“往右 10、往左 5、再往右 10”产生的压线必须拒绝；
    相邻段也要比较：共线反向 = 原路折返，`_segments_overlap` 会得到
    “被折返段长度”的正重叠；共线同向只是延长，重叠长度为 0，不误判。
    仅端点相接（重叠长度≈0）不算。
    """
    n = len(pts) - 1
    if n < 2:
        return False
    for i in range(n):
        for j in range(i + 1, n):
            if _segments_overlap(pts[i], pts[i + 1], pts[j], pts[j + 1], tol=tol):
                return True
    return False


def _has_collinear_overlap(pa, pb, tol=0.6):
    """两条折线之间是否存在同轴正长度重叠（端点相接不算）。"""
    for i in range(len(pa) - 1):
        for j in range(len(pb) - 1):
            if _segments_overlap(pa[i], pa[i + 1], pb[j], pb[j + 1], tol=tol):
                return True
    return False


def _path_self_connected(pts, tol=1.0):
    """折线是否有顶点落回自己更早画过的段上（自连接 / 绕回自身）。

    画线时不断追加折点；若某个折点落回本线更早的**非相邻**段
    （含落在自交叉点上再继续延伸、闭合回起点等），即视为“接到自己身上”，
    必须拒绝：否则会在自身生成连接点，把一根线拆成两段网络。
    相邻段共享的折点不算（那是正常拐角）。端点重合（闭合）也算自连接。
    """
    n = len(pts)
    if n < 3:
        return False
    for i in range(2, n):
        p = pts[i]
        for j in range(i - 1):
            a, b = pts[j], pts[j + 1]
            if _same_pt(a, p, tol) or _same_pt(b, p, tol):
                return True
            if _pt_on_segment(a, b, p, tol=tol):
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

    斜杠固定在导线上的标记点；文字可按默认方向摆放，也可用鼠标拖到任意位置
    （拖动结果写入 wire["annot_offsets"]，限距读取“线号标注”设置组）。
    双击不弹窗；选中后 Delete 删除（由 SchematicScene 处理）。
    """

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self._mid = QPointF()
        self._slash_half = QPointF(4.0, -4.0)
        self.mark_pos = QPointF()   # 该线标在图纸上的位置（网格化后的点击点）
        self.mark_index = None      # 在 wire["annot_marks"] 中的序号
        self._lines = []
        self._font = QFont()
        self._font.setPointSizeF(6.6)
        self._text_rect = QRectF()
        self._side = "right"
        self._press_scene = None
        self._drag_rect0 = None      # 按下时的文字矩形（手动拖文字，斜杠不动）
        self._drag_scene0 = None
        self._drag_anchor = None
        self._drag_wires = []
        self._drag_target = None
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        # 不使用 ItemIsMovable：拖动只改文字矩形，斜杠（_mid）始终固定在导线上
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setAcceptHoverEvents(False)
        self.setZValue(owner.zValue() + 0.4)

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self._text_rect.height() > 0):
            self._drag_scene0 = QPointF(event.scenePos())
            self._drag_rect0 = QRectF(self._text_rect)
            self._press_scene = QPointF(event.scenePos())
            stroker = QPainterPathStroker()
            stroker.setWidth(5.0)
            slash_hit = stroker.createStroke(self._slash_path()).contains(event.pos())
            if slash_hit or event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self._drag_anchor = QPointF(self._mid)
                name = self.owner.wire.get("wire_designation")
                self._drag_target = self.owner
                self._drag_wires = [self.owner]
                if name:
                    self._drag_wires.extend(wire for wire in self.owner._connected_wires()
                                            if wire is not self.owner and not wire.wire.get("aux_base")
                                            and wire.wire.get("wire_designation") == name)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        """双击线标不再弹任何窗口（含只读内容窗），直接吞掉事件。"""
        event.accept()

    def mouseMoveEvent(self, event):
        """拖动文字：斜杠保持不动，只移动文字框（超出限距实时夹住）。"""
        if (self._drag_rect0 is not None
                and event.buttons() & Qt.MouseButton.LeftButton):
            delta = event.scenePos() - self._drag_scene0
            if delta.manhattanLength() > 2.0:
                box = QRectF(self._drag_rect0)
                if self._drag_anchor is not None:
                    cursor = self._drag_anchor + delta
                    candidates = [(wire, wire.nearest_on_path(cursor)) for wire in self._drag_wires]
                    valid = [(wire, point) for wire, point in candidates if point is not None]
                    if valid:
                        target, anchor = min(
                            valid, key=lambda row: (row[1] - cursor).manhattanLength())
                        self.prepareGeometryChange()
                        self._drag_target = target
                        self._slash_half = self._wire_slash_half(target)
                        self._mid = anchor
                        self._text_rect = box.translated(anchor - self._drag_anchor)
                        self.update()
                    event.accept()
                    return
                dx = box.left() - self._mid.x() + delta.x()
                dy = box.top() - self._mid.y() + delta.y()
                dx, dy = self._clamp_offset(dx, dy, box.width(), box.height())
                box.moveTo(self._mid.x() + dx, self._mid.y() + dy)
                self.prepareGeometryChange()
                self._text_rect = box
                self.update()
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        """拖动结束：把文字相对斜杠的偏移写入 annot_offsets（超限距则夹住）。"""
        drag_rect, self._drag_rect0 = self._drag_rect0, None
        anchor, self._drag_anchor = self._drag_anchor, None
        self._drag_scene0 = None
        if self._drag_target is not None and self._drag_target is not self.owner:
            self.prepareGeometryChange()
            self._slash_half = self._wire_slash_half(self.owner)
        target, self._drag_target = self._drag_target, None
        self._drag_wires = []
        press, self._press_scene = self._press_scene, None
        super().mouseReleaseEvent(event)
        if drag_rect is None or press is None:
            return
        w = self.owner.wire if self.owner is not None else {}
        idx = self.mark_index
        if not isinstance(idx, int) or idx < 0:
            return
        if (event.scenePos() - press).manhattanLength() <= 3.0:
            return
        if anchor is not None:
            marks = w.get("annot_marks")
            if isinstance(marks, list) and idx < len(marks) and anchor != self._mid:
                scene = self.scene()
                position = [round(self._mid.x(), 1), round(self._mid.y(), 1)]
                if target is not None and target is not self.owner and target.scene() is scene:
                    offsets = w.get("annot_offsets")
                    offset = offsets.pop(idx) if isinstance(offsets, list) and idx < len(offsets) else None
                    marks.pop(idx)
                    target_marks = list(target.wire.get("annot_marks") or [])
                    target_offsets = list(target.wire.get("annot_offsets") or [])
                    target.wire["annot_marks"] = target_marks
                    target.wire["annot_offsets"] = target_offsets
                    while len(target_offsets) < len(target_marks):
                        target_offsets.append(None)
                    target_offsets.append(offset)
                    target_marks.append(position)
                    target.refresh()
                else:
                    marks[idx] = position
                self.owner.refresh()
                if scene is not None:
                    scene.mark_dirty()
            return
        left = self._text_rect.left() - self._mid.x()
        top = self._text_rect.top() - self._mid.y()
        left, top = self._clamp_offset(left, top,
                                       self._text_rect.width(), self._text_rect.height())
        offsets = w.get("annot_offsets")
        if not isinstance(offsets, list):
            offsets = []
        while len(offsets) <= idx:
            offsets.append(None)
        offsets[idx] = [round(left, 1), round(top, 1)]
        w["annot_offsets"] = offsets
        scene = self.scene()
        if scene is not None:
            try:
                self.owner.refresh()
                scene.mark_dirty()
            except RuntimeError:
                pass

    def _clamp_offset(self, dx, dy, tw, th):
        """限距：文字框中心到斜杠的距离不超过设置值，超出按比例夹住。"""
        max_dist = annotation_max_dist()
        cx = dx + tw / 2.0
        cy = dy + th / 2.0
        dist = math.hypot(cx, cy)
        if dist <= max_dist or dist <= 1e-6:
            return dx, dy
        k = max_dist / dist
        return cx * k - tw / 2.0, cy * k - th / 2.0

    def update_geometry(self, mid, lines, font, side="right", offset=None):
        """更新标注几何：mid 为斜杠位置，lines 为三行文字，font 为文字字体。

        side 为默认摆放方向（left / right / above / below）；
        offset 为该线标拖过的文字偏移 [dx, dy]（相对斜杠），优先于 side。
        """
        self.prepareGeometryChange()
        self._mid = QPointF(mid)
        self._slash_half = self._wire_slash_half(self.owner)
        self.mark_pos = QPointF(mid)
        self.setPos(0.0, 0.0)      # 位置由 annot_marks / annot_offsets 决定
        self._lines = [str(t) for t in (lines or [])]
        self._font = QFont(font)
        self._side = side if side in ANNOT_SIDES else "right"
        fm = QFontMetricsF(self._font)
        th = fm.height()
        tw = max((fm.horizontalAdvance(t) for t in self._lines), default=0.0)
        box_w, box_h = tw + 4.0, th * len(self._lines)
        dx = dy = None
        if offset is not None:
            try:
                dx, dy = float(offset[0]), float(offset[1])
            except (TypeError, ValueError, IndexError):
                dx = dy = None
        if dx is not None:
            dx, dy = self._clamp_offset(dx, dy, box_w, box_h)
            left, top = self._mid.x() + dx, self._mid.y() + dy
        elif self._side == "left":
            left = self._mid.x() - 7.0 - box_w
            top = self._mid.y() - box_h / 2.0
        elif self._side == "above":
            left = self._mid.x() - box_w / 2.0
            top = self._mid.y() - 6.0 - box_h
        elif self._side == "below":
            left = self._mid.x() - box_w / 2.0
            top = self._mid.y() + 6.0
        else:                      # right（旧版行为：斜杠右侧、垂直居中）
            left = self._mid.x() + 7.0
            top = self._mid.y() - box_h / 2.0
        self._text_rect = QRectF(left, top, box_w, box_h)
        self.update()

    @staticmethod
    def _wire_slash_half(wire):
        """斜线的标记短杠以导线方向为基准顺时针旋转 45°。"""
        if wire.wire.get("diagonal") and len(wire._points) == 2:
            delta = wire._points[1] - wire._points[0]
            dx, dy = delta.x(), delta.y()
            if abs(dx) > 0.01 and abs(dy) > 0.01:
                # 画布 y 轴向下，旋转后的向量保持与原短杠相同的长度。
                return QPointF(dx - dy, dx + dy) * (4.0 / math.hypot(dx, dy))
        return QPointF(4.0, -4.0)

    def _slash_path(self):
        path = QPainterPath()
        path.moveTo(self._mid - self._slash_half)
        path.lineTo(self._mid + self._slash_half)
        return path

    def boundingRect(self):
        # 文字拖远后，斜杠仍须位于 Qt 的命中范围内。
        slash = self._slash_path().boundingRect().adjusted(-3, -3, 3, 3)
        return self._text_rect.adjusted(-3, -3, 3, 3).united(slash)

    def shape(self):
        """斜杠描边 + 文字矩形，保证线标能点中。"""
        stroker = QPainterPathStroker()
        stroker.setWidth(3.0)
        path = stroker.createStroke(self._slash_path())
        if self._text_rect.height() > 0:
            path.addRect(self._text_rect.adjusted(-1, -1, 1, 1))
        return path

    def _find_dim_factor(self):
        """所属导线在查找模式下被变淡时的 alpha 系数，否则 1.0。"""
        scene = self.scene()
        if scene is None or not getattr(scene, "_find_active", False):
            return 1.0
        if ((self.owner.wire.get("branch_parent") or getattr(scene, "_find_focus_uids", None) is not None)
                and not self.owner._find_dimmed()):
            return 1.0
        try:
            return max(0.0, min(1.0, float(getattr(scene, "find_dim_opacity", 0.3))))
        except (TypeError, ValueError):
            return 0.3

    def paint(self, painter, option, widget=None):
        if not self._lines:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dim = self._find_dim_factor()

        def _faded(col):
            if (self.scene() and self.scene()._find_context_dimmed()
                    and self.owner.wire.get("uid") not in self.scene()._find_wire_uids):
                col = _find_gray(col)
            return _with_opacity(col, dim)

        # 选中：文字区淡蓝底 + 蓝色虚线框
        if self.isSelected():
            box = self._text_rect.adjusted(-1.5, -1, 1.5, 1)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor(33, 150, 243, 40)))
            painter.drawRect(box)
            painter.setPen(QPen(INK("#1565c0"), 1.0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(box)
        # 标记短杠穿过导线，位置固定不随文字拖动。
        painter.setPen(QPen(_faded(INK(_annot_color(ANNOT_SLASH_COLOR_KEY, theme.WIRE_LABEL_BLUE))), 1.3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self._slash_path())
        # 文字（字体/颜色均由“线号标注”设置组控制）
        painter.setFont(self._font)
        fm = QFontMetricsF(self._font)
        th = fm.height()
        top = self._text_rect.top()
        painter.setPen(QPen(_faded(INK(_annot_color(ANNOT_TEXT_COLOR_KEY, theme.WIRE_LABEL_BLUE)))))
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
        self._dangling_ends = []      # 悬空端头（画小叉），随交叉缓存一起重算
        self._sel_crossing = None     # 当前选中的交叉点 key（可右键改变圆弧方向）
        self._boxed_crossings = set()
        self._drag_idx = None         # 折点拖动：wire["points"] 的 index
        self._drag_offset = QPointF() # 按下位置到折点的偏移
        self._pan_press_pos = None    # 整体平移：scene 坐标起始点
        self._pan_lock_axis = ""      # 单连接点平移的方向锁："h"/"v"/""（不限）
        self._pan_saved_points = None # 整体平移：按下时的 wire["points"] 快照
        self._seg_drag = None         # 分段中点拖动：{"k": 段索引, "vertical": 是否垂直段}
        self.setAcceptHoverEvents(True)
        self._end_drag = None         # 自由端点拖动：端点、原路径和接入点
        self._marker = None           # 跨接点标记（独立可选子图元，随导线移动）
        self._annot_items = []        # 线号标注（独立可选子图元，一根线可有多个）
        self._pan_group = None        # 整体平移时联动的同网络线束（含自身）
        self._pan_saved_group = None  # 线束平移前的快照 {id(w): (points, cross_ref_pos)}
        self._pin_lock_flash = None   # 接引脚端点的锁定反馈位置（按下时显示禁止标记）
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
                owner = self.scene_ref.find_device_item((self.wire.get("a") or {}).get("el"))
                anchor = _aux_host_anchor(host, q, a[0] if a else None,
                                          preserve_contact=owner is not None and owner.is_point)
                if anchor is not None:
                    # 端子重新落回宿主导线上 → 辅助线收缩为 0（基础点即端子当前位置），
                    # 避免辅助线与原导线共线重叠而出现多个相交点。
                    if pts:
                        pts[-1] = QPointF(anchor)
                    else:
                        pts = [QPointF(anchor)]
                    # 容差夹取后的实际锚点写回持久数据，保证接入点判定
                    # （_tap_points/连接点/悬空叉）与绘制位置始终同一坐标。
                    base["pos"] = [round(anchor.x(), 1), round(anchor.y(), 1)]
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
        if self.wire.get("diagonal"):
            self._points = [seq[0], seq[-1]] if len(seq) >= 2 else seq
            self._path = QPainterPath()
            if len(self._points) == 2:
                self._path.moveTo(self._points[0])
                self._path.lineTo(self._points[1])
        else:
            self._points = ortho_points(seq)
            self._path = ortho_path(seq)
        self._crossings_dirty = True
        # 跨接点标记：始终吸附在当前导线上，导线移动/改折点后自动跟随
        self._sync_cross_marker()
        # 线号标注：独立可选子图元，位置随导线几何重算
        self._sync_annot_mark()
        # 几何变化后，scene 内所有导线的交叉缓存都要失效（否则拖动时缺口位置错乱、线看起来消失）
        inv = getattr(self.scene_ref, "invalidate_wire_crossings", None)
        if inv is not None and not getattr(self.scene_ref, "_moving_selection", False):
            inv()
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

    def set_line_color(self, color):
        """切换导线绘制颜色（选中导线时由工具栏颜色按钮调用）。

        只改原理图导线自身的绘制颜色，不触碰线号标注颜色 / 线束颜色字段。
        """
        color = str(color or "").strip()
        if not color:
            return
        self.wire["color"] = color
        if self.scene_ref is not None:
            self.scene_ref.mark_dirty()
        scene = self.scene()
        if scene is not None:
            # 圆弧可能由交叉的另一根线绘制。
            scene.update(self.sceneBoundingRect())
        else:
            self.update()

    def boundingRect(self):
        return self._path.boundingRect().adjusted(-16, -16, 16, 16)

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

    @staticmethod
    def _collect_segments_idx(pts):
        """同 `_collect_segments`，但带段索引：([(i, 段)], [(j, 段)])。

        自交叉判定要排除相邻段（共享拐点只是折角，不是交叉）。
        """
        hsegs = []
        vsegs = []
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            if abs(a.y() - b.y()) < 0.01 and abs(a.x() - b.x()) > 0.01:
                hsegs.append((i, (a.y(), a.x(), b.x())))
            elif abs(a.x() - b.x()) < 0.01 and abs(a.y() - b.y()) > 0.01:
                vsegs.append((i, (a.x(), a.y(), b.y())))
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
            - **同一条线自己与自己的交叉**同样按“十字交叉”画半圆弧：
              本线水平段 × 本线垂直段逐对登记，相邻段（共享折角）不算交叉。
              自交叉不可能是连接点（画线已拒绝自连接），因此恒为 arc。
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
        bounds = getattr(scene, "_reference_wire_bounds", None)
        if bounds is not None:
            area = self.sceneBoundingRect().adjusted(-4, -4, 4, 4)
            candidates = (wire for rect, wire in bounds if rect.intersects(area))
        else:
            candidates = scene.items()
        for it in candidates:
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
            # 对方端点接入本线中间段：即使两段共线、没有 h×v 交叉，也必须有连接点。
            # 只由宿主这一侧登记，同一点不会画两次。
            for k in ("a", "b"):
                ref = it.wire.get(k)
                if isinstance(ref, dict) and ref.get("el"):
                    continue        # 接引脚的一端由元件/辅助线负责
                p = it._end_pos(k)
                if p is None:
                    continue
                if not it._conn_matches(k, self):
                    continue        # 连接点只认画线接入写入的持久标记（含宿主 uid）
                at_end, inside = self._wire_point_flags(self, p.x(), p.y())
                if at_end:
                    # 两根线端点续接仍保持电气相连。三端汇合由场景集中绘制圆点。
                    continue
                if not inside:
                    # 兼容旧工程中略偏离宿主中心线的接入位置。
                    q = _nearest_on_polyline(self._points, p)
                    if (q is None
                            or math.hypot(q.x() - p.x(), q.y() - p.y()) > 1.2):
                        continue
                if self._at_break(self, p) or self._at_break(it, p):
                    continue        # 打断处不画任何符号
                key = f"{round(p.x(), 1)},{round(p.y(), 1)}"
                if key in seen:
                    continue
                seen.add(key)
                out.append({"pt": (p.x(), p.y()), "same_net": True,
                            "role": self._axis_at(self._points, p),
                            "side": "h", "arc": False, "key": key, "other": it})
        # 同一条线自己与自己的交叉：与普通十字交叉同规则画半圆弧。
        # 排除相邻段（共享折点只是拐角）；other 传 self，圆弧归属恒为自身。
        my_h_idx, my_v_idx = self._collect_segments_idx(self._points)
        for hi, h in my_h_idx:
            for vi, v in my_v_idx:
                if abs(hi - vi) == 1:
                    continue
                self._add_crossing(out, seen, h, v, "h", self, my_dir == "h")
        self._crossings = out

    def _at_cross_connection(self, p, tol=2.0, *, ignore_pin=None):
        """端头是否落在跨接点标记 / 跨接块的接点上。

        跨接点属于已连接的接点，端头压在上面时不能再画“未连接”小叉。
        """
        scene = self.scene_ref
        if scene is None:
            return False
        for it in scene.items():
            if isinstance(it, CrossRefPointItem):
                q = it.scenePos()
                if abs(q.x() - p.x()) <= tol and abs(q.y() - p.y()) <= tol:
                    return True
            elif isinstance(it, CrossBlockItem):
                for key, sp, _d in it.pin_points():
                    if (it.element.get("uid"), key) == ignore_pin:
                        continue
                    if abs(sp.x() - p.x()) <= tol and abs(sp.y() - p.y()) <= tol:
                        return True
        return False

    def _compute_dangling_ends(self):
        """重算悬空端头：未接引脚、未真正电气接入其它导线的端点。

        口径：叉的有无**只取决于该端是否真正电气连通**，不看几何是否碰到别的线。
        - 不出叉：带 `end_conn` 持久标记且宿主链路成立（画线接入）、接设备引脚/点位、
          接在跨接点/跨接块上（那一侧成立）；
        - 出叉：悬空端、拖动后与别的线端点重合但没有持久标记、中断断开后的两个新端。
        只用于绘制“未连接”小叉 ×；随交叉缓存一起失效重算，
        拖动/删除后按当前几何刷新，不会残留旧标记。
        """
        out = []
        if len(self._points) >= 2:
            for k in ("a", "b"):
                ref = self.wire.get(k)
                if isinstance(ref, dict) and ref.get("el"):
                    continue        # 接设备引脚
                p = self._end_pos(k)
                if p is None:
                    continue
                if self._end_kind(k):
                    continue        # 已真正接入其它导线（持久标记 + 宿主成立）
                if k == "b" and self._aux_end_connected(p):
                    continue        # 辅助接线的远端通过 aux_base 挂在宿主线上
                if self._at_cross_connection(p):
                    continue        # 已接跨接点/跨接块（那一侧成立）
                if self._end_has_tap(p):
                    continue        # 点位/端子正式接入在这个端点上（拖到线端 / 手动接入）
                if self._end_has_junction(p):
                    continue        # 另一根线的持久连接端接在此处（硬边界下只会落在端点）
                out.append(QPointF(p))
        self._dangling_ends = out

    def _aux_end_connected(self, point):
        base = self.wire.get("aux_base")
        if self.scene_ref is None or not isinstance(base, dict):
            return False
        host = self.scene_ref.find_wire_item(base.get("uid"))
        return (host is not None and host is not self and len(host._points) >= 2
                and _dist_to_polyline(host._points, point) <= 1.2
                and not self._at_break(host, point) and not self._at_break(self, point))

    def _end_has_tap(self, p, tol=1.2):
        """该端点是否有点位/端子正式接入（辅助接线的接入点正好落在端点上）。

        点位压在导线中间段时宿主端点本来就不涉及；压在导线末端时必须按“已连接”
        处理（不出叉）。接入点受硬边界约束，越界时只会停在端点本身，所以这里
        只认端点坐标，不再放宽到端点外的区域。
        拖动点位时辅助接线锚点随点位沿线移动，移开后端点不再被
        接入、叉自动恢复；接入数据在 aux_base 里持久保存，重载后状态一致。
        """
        return any(_same_pt(p, t, tol) for t in self._tap_points())

    def _end_has_junction(self, p, tol=1.2):
        """判断本端是否属于有明确接线记录的同一连接点。"""
        scene = self.scene_ref
        if scene is None or len(self._points) < 2 or self._at_break(self, p):
            return False
        for it in scene.items():
            if it is self or not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            for key in ("a", "b"):
                q = it._end_pos(key)
                if (q is not None and _same_pt(p, q, tol) and it._conn_matches(key, self)
                        and not it._at_break(it, q)):
                    return True
        return False

    @staticmethod
    def _pt_eq(p, cx, cy, tol=0.8):
        return abs(p.x() - cx) < tol and abs(p.y() - cy) < tol

    @classmethod
    def _end_key_at(cls, w, cx, cy):
        """交叉点若落在 w 的首/尾端点，返回 "a"/"b"；否则 None。"""
        pts = getattr(w, "_points", None) or []
        if len(pts) < 2:
            return None
        if cls._pt_eq(pts[0], cx, cy):
            return "a"
        if cls._pt_eq(pts[-1], cx, cy):
            return "b"
        return None

    def conn_flag(self, k):
        """有持久连接记录时返回 True，单纯几何接触不算连接。"""
        d = self.wire.get("end_conn")
        if isinstance(d, dict) and d.get(k):
            return True
        return None

    def conn_host(self, k):
        """该端口连接的宿主导线 uid；None 表示旧数据（只记 True，不限宿主）。"""
        d = self.wire.get("end_conn")
        if isinstance(d, dict):
            v = d.get(k)
            if isinstance(v, str) and v:
                return v
        return None

    def _invalidate_end_conn(self, *keys):
        """作废端口的持久连接标记（拖端点 / 拖段中点后恢复为“未连接”）。

        只清标记、不碰几何：写入 wire dict，随图纸保存；撤销快照里带着旧标记，
        撤销即可恢复。作废后即使端头被拖回原来的接触位置，也不会再生成连接点。
        返回是否真的改动了数据。
        """
        d = self.wire.get("end_conn")
        if not isinstance(d, dict):
            return False
        changed = False
        for k in keys:
            if k in d:
                d.pop(k, None)
                changed = True
        if not changed:
            return False
        if d:
            self.wire["end_conn"] = d
        else:
            self.wire.pop("end_conn", None)
        return True

    def _conn_matches(self, k, other):
        """该端口的持久连接标记是否指向导线 other（几何接触只是必要条件）。"""
        if self.conn_flag(k) is not True:
            return False
        host = self.conn_host(k)
        if host is None:
            return True
        return str(other.wire.get("uid")) == host

    def _mark_drawn_connections(self, *, junction_endpoints=False):
        """画线落点：端点接入其它导线中间段 → 记录“连接由画线产生”（含宿主 uid）。

        只有在这里写入的持久标记才允许生成连接点；几何接触只是必要条件。
        """
        scene = self.scene_ref
        if scene is None:
            return
        my_uid = str(self.wire.get("uid"))
        d = self.wire.get("end_conn")
        d = dict(d) if isinstance(d, dict) else {}
        changed = False
        for k in ("a", "b"):
            ref = self.wire.get(k)
            if isinstance(ref, dict) and ref.get("el"):
                continue
            p = self._end_pos(k)
            if p is None:
                continue
            host_uid = None
            endpoint_hosts = []
            for it in scene.items():
                if it is self or not isinstance(it, WireItem) or len(it._points) < 2:
                    continue
                other_uid = str(it.wire.get("uid"))
                if other_uid == my_uid:
                    continue
                if _dist_to_polyline(it._points, p) > 3.0:
                    continue
                endpoint, interior = WireItem._wire_point_flags(it, p.x(), p.y())
                if interior:
                    host_uid = other_uid
                    break
                if junction_endpoints and endpoint and not it._at_break(it, p):
                    endpoint_hosts.append(it)
            if host_uid is None and len(endpoint_hosts) > 1:
                # 此处是拆成多段的干线接点，重画的线端仍需显式登记宿主。
                host = min(endpoint_hosts, key=lambda it: (bool(it.wire.get("branch_parent")),
                                                           str(it.wire.get("uid"))))
                host_uid = host.wire["uid"]
                for it in endpoint_hosts:
                    end = _endpoint_key(it._points, p.x(), p.y())
                    previous = scene.find_wire_item(it.conn_host(end))
                    if previous is not None and _dist_to_polyline(previous._points, p) <= 1.2:
                        continue
                    recorded = it.wire.get("end_conn")
                    conn = dict(recorded) if isinstance(recorded, dict) else {}
                    conn[end] = my_uid if it is host else host_uid
                    it.wire["end_conn"] = conn
            if host_uid and d.get(k) != host_uid:
                d[k] = host_uid
                changed = True
        if changed:
            self.wire["end_conn"] = d
        # 反向情形：本线从别人的端点上方穿过（对方端头贴在本线中间段上），
        # 同样是“画线接入”，把对方的端头登记到本线 uid。
        for it in scene.items():
            if it is self or not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            other_uid = str(it.wire.get("uid"))
            if other_uid == my_uid:
                continue
            od = it.wire.get("end_conn")
            od = dict(od) if isinstance(od, dict) else {}
            och = False
            for j in ("a", "b"):
                ep = it._end_pos(j)
                if ep is None:
                    continue
                if not WireItem._wire_point_flags(self, ep.x(), ep.y())[1]:
                    continue
                previous = scene.find_wire_item(it.conn_host(j))
                if (previous is not None and previous is not self and it._end_kind(j) == "junction"):
                    continue     # 穿过已有接点的新线不能覆盖原有宿主引用
                if od.get(j) != my_uid:
                    od[j] = my_uid
                    och = True
            if och:
                it.wire["end_conn"] = od

    @classmethod
    def _wire_point_flags(cls, w, cx, cy):
        """交叉点在导线上的位置类型：(是否首/尾端点, 是否线内部)。

        内部 = 落在某段内部或折点处（不含首尾端点）。
        """
        pts = getattr(w, "_points", None) or []
        if len(pts) < 2:
            return False, False
        if cls._pt_eq(pts[0], cx, cy) or cls._pt_eq(pts[-1], cx, cy):
            return True, False
        for p in pts[1:-1]:
            if cls._pt_eq(p, cx, cy):
                return False, True
        q = QPointF(cx, cy)
        for a, b in zip(pts, pts[1:]):
            if _pt_on_segment(a, b, q, 1.2):
                return False, True
        return False, False

    @staticmethod
    def _at_break(w, p, tol=1.5):
        """p 是否是该导线的断口位置（打断后两段共享的端点）。

        断口只用于“电气上断开”，不画任何符号。
        """
        return _wire_at_break(getattr(w, "wire", None), p, tol)

    @classmethod
    def _axis_at(cls, pts, p, tol=1.2):
        """p 在本线折线上所属段的轴向（"h"/"v"）；找不到默认 "h"。

        严格按完整段判定：连接端可移动区间是段两端各内缩 2 格，必然落在段内，
        因此不需要（也不允许）放宽到段外。
        """
        n = len(pts)
        for a, b in zip(pts, pts[1:]):
            if abs(a.y() - b.y()) <= 0.6 and abs(a.x() - b.x()) > 0.6:
                if (abs(p.y() - a.y()) <= tol
                        and min(a.x(), b.x()) - tol <= p.x()
                        <= max(a.x(), b.x()) + tol):
                    return "h"
            elif abs(a.x() - b.x()) <= 0.6 and abs(a.y() - b.y()) > 0.6:
                if (abs(p.x() - a.x()) <= tol
                        and min(a.y(), b.y()) - tol <= p.y()
                        <= max(a.y(), b.y()) + tol):
                    return "v"
        return "h"

    @classmethod
    def _crossing_kind(cls, a, b, cx, cy):
        """交叉性质。

        junction：端点接入另一根线的中间段 → 实心连接点；
        corner：端点对端点相接（共线续接 / L 形拐角）→ 属于同一根线的延伸，
                不画连接点也不画弧（画线落点时由 add_wire(merge_ends=True) 合并）；
        cross：双方都从中间穿过（→ 跨接半圆弧）。
        """
        ea, ia = cls._wire_point_flags(a, cx, cy)
        eb, ib = cls._wire_point_flags(b, cx, cy)
        if (ea and ib) or (eb and ia):
            # 端点接中间段：连接点只认“画线接入时写入的持久标记”（end_conn=True）。
            # 任何拖动/移动产生的接触都按未连接交叉处理（保留圆弧 + 悬空小叉）。
            if ea:
                end_w, end_k = a, cls._end_key_at(a, cx, cy)
                through_w = b
            else:
                end_w, end_k = b, cls._end_key_at(b, cx, cy)
                through_w = a
            if end_w is None or not end_w._conn_matches(end_k, through_w):
                return "cross"
            return "junction"
        if ia and ib:
            return "cross"
        return "corner"

    def _add_crossing(self, out, seen, h, v, role, other, draw_on_h):
        """登记一个交叉点。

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
        if self._at_break(self, QPointF(cx, cy)) or self._at_break(other, QPointF(cx, cy)):
            return          # 打断处不画连接点、也不画跨接弧
        kind = self._crossing_kind(self, other, cx, cy)
        if kind == "corner":
            # 两根线在此处均非端点也非内部（几何上不应出现），保守跳过
            return
        if kind == "cross":
            # 单纯十字交叉：靠近任一线段端点的交叉不挖缺口（避免整段被吃掉）。
            # 必须同时检查水平段与垂直段端点，两根线才会得出同一结论，
            # 否则会出现“一方挖了缺口、另一方跳过画弧”的缺口。
            # 例外：端点搭在中间段的“未连接交叉”（拖动产生）只检查被穿过的那根线——
            # 端点一侧本来就要画悬空小叉，不需要为它留缺口，圆弧必须保留。
            _hy, hx1, hx2 = h
            _vx, vy1, vy2 = v
            self_end = self._wire_point_flags(self, cx, cy)[0]
            other_end = other._wire_point_flags(other, cx, cy)[0]
            if self_end != other_end:
                through_is_h = role != "h" if self_end else role == "h"
                near = (min(abs(cx - hx1), abs(cx - hx2)) if through_is_h
                        else min(abs(cy - vy1), abs(cy - vy2)))
                draw_on_h = through_is_h
            else:
                near = min(abs(cx - hx1), abs(cx - hx2),
                           abs(cy - vy1), abs(cy - vy2))
            if near < ARC_KEEPOUT:
                return
        seen.add(key)
        # 端点接入另一根线中间段 → T 型真连接，画实心点；
        # 单纯十字交叉（两侧都从中间穿过）→ 画跨接圆弧，表示两根线相互独立、不连通
        junction = (kind == "junction")
        force = ((self.wire.get("cross_dirs") or {}).get(key)
                 or (other.wire.get("cross_dirs") or {}).get(key))
        _, hx1, hx2 = h
        _, vy1, vy2 = v
        available = set()
        if min(abs(cx - hx1), abs(cx - hx2)) >= ARC_R:
            available.add("h")
        if min(abs(cy - vy1), abs(cy - vy2)) >= ARC_R:
            available.add("v")
        if force in available:
            draw_on_h = force == "h"
        # 圆弧方向只有两种：画在水平线侧（"h"）或画在竖线侧（"v"）
        side = "h" if draw_on_h else "v"
        # 每处交叉只由 uid 较小的一根线画一个半圆弧：两根线各自计算交叉时
        # 都会认为“自己这一侧该画弧”，双方各画半弧就会拼成一个整圆。
        arc = (not junction) and self._is_arc_owner(other)
        out.append({"pt": (cx, cy), "same_net": junction, "role": role, "side": side,
                    "arc": arc, "key": key, "other": other, "available": available})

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
        crossing = next((c for c in self._crossings if c["key"] == str(key)), None)
        if crossing and crossing["other"] is not self:
            other_dirs = crossing["other"].wire.get("cross_dirs")
            if isinstance(other_dirs, dict):
                other_dirs.pop(str(key), None)
        self._crossings_dirty = True
        self.refresh()

    def toggle_crossing_dir(self, key):
        """切换某个交叉点圆弧方向（圆弧只有两个方向 → 旋转指令等于换向）。"""
        if self._crossings_dirty:
            self._compute_crossings()
        c = next((x for x in self._crossings if x["key"] == key), None)
        if c is None or c.get("same_net"):
            return False
        direction = "v" if c.get("side") == "h" else "h"
        if direction not in c.get("available", ()):
            return False
        self.set_crossing_dir(key, direction)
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
        line_type = str(self.wire.get("line_type") or "solid")
        spacing = line_spacing(self.wire.get("line_spacing")) if line_type != "solid" else 100
        return (str(self.wire.get("color") or "#212121").lower(), width,
                line_type, spacing, self.isSelected())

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
        bounds = getattr(scene, "_reference_wire_bounds", None)
        if bounds is not None:
            # 完全重复的段必定经过本段中点附近，保留原有端点及样式精确判定。
            mid = (lo + hi) / 2
            x, y = (coord, mid) if vertical else (mid, coord)
            area = QRectF(x-2, y-2, 4, 4)
            candidates = (wire for rect, wire in bounds if rect.intersects(area))
        else:
            candidates = scene.items()
        for it in candidates:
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
        _paint_position_lock(painter, mid)

    def _annotation_mid(self):
        """线标基准点：最长直段的 40% 位置；无可画线段时返回 None。"""
        return wire_annotation_mid(self._points)

    def safe_annotation_point(self, near=None):
        """Choose a point with room for the label slash and crossing symbols."""
        result = self.annotation_placement(near)
        return result[1] if result else None

    def annotation_placement(self, near=None):
        """Return the placement rank and point for a safe straight span."""
        if self._crossings_dirty:
            self._compute_crossings()
        blocked = [QPointF(*crossing["pt"]) for crossing in self._crossings]
        if self.scene_ref is not None:
            blocked.extend(self.scene_ref._wire_junction_points(self))
        blocked.extend(self._tap_points())
        candidates = []
        for a, b in wire_direction_spans(self._points):
            length = (b-a).manhattanLength()
            if length <= 0:
                continue
            if near is not None and _pt_seg_dist(near, a, b) > 0.8:
                continue
            obstacles = {(p-a).manhattanLength() for p in blocked
                         if _pt_seg_dist(p, a, b) <= 1.2}
            margin = ARC_R + 4.0
            if near is None:
                intervals = self._cut_interval(0.0, length, sorted(obstacles), ARC_R)
                margin = max(4.0, 1.5 * QFontMetricsF(annotation_font()).height())
            else:
                cuts = sorted({0.0, length, *obstacles})
                intervals = zip(cuts, cuts[1:])
            for left, right in intervals:
                minimum = 8.0 if near is None else 2 * margin
                if right - left < minimum:
                    continue
                if near is None:
                    preferred = length * _annotation_fraction(a, b)
                    pad = min(4.0, (right-left) / 2)
                    offset = min(right-pad, max(left+pad, preferred))
                    score = (right-left >= 2 * margin, length, -abs(offset-preferred))
                else:
                    preferred = (near-a).manhattanLength()
                    offset = min(right-margin, max(left+margin, preferred))
                    score = (True, 0, -abs(offset-preferred))
                point = a + (b-a) * (offset / length)
                candidates.append((score, point))
        return max(candidates, key=lambda row: row[0], default=None)

    def _annot_bundle_defaults(self):
        """线标缺失颜色/线径时的兜底：优先同束已有标注，其次标注默认设置。"""
        color = ""
        width = None
        designation = str(self.wire.get("wire_designation") or "").strip()
        try:
            others = list(self._connected_wires() or [])
        except Exception:
            others = []
        for w in [self] + others:
            data = self.wire if w is self else w.wire
            c = str(data.get("annot_color") or "").strip()
            if c and not color:
                color = c
            wv = data.get("annot_width")
            same_designation = (not designation
                                or str(data.get("wire_designation") or "").strip() == designation)
            if same_designation and width in (None, "") and wv not in (None, ""):
                width = wv
        if width in (None, ""):
            width = ANNOT_DEFAULT_WIDTH
        return color or "白色", width

    def _annotation_lines(self):
        """线标文字：线号 + 颜色名称 + 线径，始终三行。

        颜色/线径缺省（旧数据没有值）时按同束已有标注补齐，再回落到
        「线号标注」默认设置（颜色默认白色、线径默认 0.75），不显示 None。
        没有线号时不画线标（不再长期显示“（未编号）”）。
        """
        des = str(self.wire.get("wire_designation") or "").strip()
        raw_color = str(self.wire.get("annot_color") or "").strip()
        width_val = self.wire.get("annot_width")
        # 线号是线标的主体：没有线号就不画线标（不再长期显示“（未编号）”）。
        # 空壳/缺线号由打开工程修复或用线号标注工具补全。
        des = des or str(self.wire.get("annot_prefix") or "").strip()
        if not des:
            return []
        if not raw_color or width_val in (None, ""):
            fb_color, fb_width = self._annot_bundle_defaults()
            if not raw_color:
                raw_color = fb_color
            if width_val in (None, ""):
                width_val = fb_width
        if QColor(raw_color).isValid():
            color_text = wire_color_name(raw_color)
        else:
            color_text = raw_color or "白色"
        try:
            width_text = f"{float(width_val):g}"
        except (TypeError, ValueError):
            width_text = str(width_val).strip() or f"{ANNOT_DEFAULT_WIDTH:g}"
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
        """只读取已放置的线标位置。"""
        marks = self.wire.get("annot_marks")
        out = []
        for m in marks if isinstance(marks, list) else ():
            try:
                out.append(QPointF(float(m[0]), float(m[1])))
            except (TypeError, ValueError, IndexError, KeyError):
                continue
        return out

    def _sync_annot_mark(self):
        """有线号且已放置标注时，同步线标图元。"""
        positions = self._annot_positions()
        if self.wire.get("aux_base") or not positions:
            self._drop_annot_mark()
            return
        lines = self._annotation_lines()
        lines = [text if index == 0 else
                 drawing_languages.display(self.scene_ref, "schematic", text)
                 for index, text in enumerate(lines)]
        if not any(lines):
            self._drop_annot_mark()
            return
        items = getattr(self, "_annot_items", None)
        if items is None:
            items = self._annot_items = []
        font = annotation_font()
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
            # 默认方向按该处线段方向取设置值；拖过的线标用自身偏移，不被默认值覆盖
            orient = self.segment_orientation_at(pos)
            side = annotation_default_side(orient)
            offsets = self.wire.get("annot_offsets")
            offset = offsets[i] if isinstance(offsets, list) and i < len(offsets) else None
            item.update_geometry(pos, lines, font, side=side, offset=offset)

    def _find_dimmed(self):
        """查找模式下有命中、且本导线不在命中集合：绘制时用半透明描边变淡。"""
        scene = self.scene_ref
        if not getattr(scene, "_find_active", False):
            return False
        focus_uids = getattr(scene, "_find_focus_uids", None)
        visible_uids = scene._find_wire_uids if focus_uids is None else focus_uids
        return self.wire.get("uid") not in visible_uids

    def _dimmed_color(self, color):
        """Apply the find opacity while preserving the stroke RGB."""
        if not self._find_dimmed():
            return QColor(color)
        try:
            k = float(getattr(self.scene_ref, "find_dim_opacity", 0.3))
        except (TypeError, ValueError):
            k = 0.3
        if self.wire.get("uid") not in self.scene_ref._find_wire_uids:
            color = _find_gray(color, stroke=True)
            alpha = max(0.0, min(1.0, k))
        else:
            # 同连通家族但未被选中的分支/主线：略亮于非连接灰线，弱于选中焦点线
            alpha = max(min(1.0, k + 0.12), 0.38)
        return _with_opacity(color, alpha)

    def _stroke_color(self):
        if self.wire.get("uid") in getattr(self.scene_ref, "_find_wire_uids", set()):
            if getattr(self.scene_ref, "_find_unannotated", False):
                return wire_find_color(dark=DARK_CANVAS, unannotated=True)
            depth = getattr(self.scene_ref, "_find_branch_depths", {}).get(self.wire.get("uid"), 0)
            if not depth and self.wire.get("branch_parent"):
                depth = 1
            return wire_find_color(depth, dark=DARK_CANVAS)
        return INK(self.wire.get("color") or "#212121")

    def _crossing_arc_color(self, crossing):
        source = self if crossing["side"] == crossing["role"] else crossing["other"]
        return source._dimmed_color(source._stroke_color())

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # ------ 颜色 / 线宽 / 线型 ------
        color = self._stroke_color()
        try:
            width = float(self.wire.get("line_width", 1.6))
        except (TypeError, ValueError):
            width = 1.6
        line_type = self.wire.get("line_type") or "solid"
        # 查找模式命中的导线：选中导线加粗并带外光晕突出显示，同家族未选中导线变细变暗
        found = (self.wire.get("uid") in getattr(self.scene_ref, "_find_wire_uids", set()))
        found_focus = found and not self._find_dimmed()
        if found:
            style = (Qt.PenStyle.DashLine if getattr(self.scene_ref, "_find_unannotated", False)
                     else Qt.PenStyle.DashDotLine)
            if found_focus:
                pen = QPen(QColor(color), max(width, 3.0), style)
            else:
                pen = QPen(self._dimmed_color(color), max(min(width, 1.6), 1.4), style)
        elif self.isSelected():
            pen = QPen(INK("#1565c0"), max(width, 2.6))
            apply_line_style(pen, "dash" if line_type == "solid" else line_type,
                             100 if line_type == "solid" else self.wire.get("line_spacing"))
        else:
            pen = QPen(self._dimmed_color(color), width)
            apply_line_style(pen, line_type, self.wire.get("line_spacing"))
        if found_focus:
            halo_pen = QPen(_with_opacity(color, 0.26), max(width, 3.0) + 3.6, Qt.PenStyle.SolidLine)
            halo_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            halo_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(halo_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(self._path)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # ------ 交叉点 ------
        if self._crossings_dirty:
            self._compute_crossings()
            self._compute_dangling_ends()
        # 需要挖缺口的交叉：圆弧画在哪一侧，就由那一侧的线段断开
        # （圆弧可能由另一根线绘制，所以这里只按 side 判断，不看 arc 归属）
        cut_h = [c for c in self._crossings if c.get("side") == "h" and not c["same_net"]]
        cut_v = [c for c in self._crossings if c.get("side") == "v" and not c["same_net"]]
        # 实际绘制半圆弧的交叉（每处交叉只有 uid 较小的一方画一个弧）
        arc_h = [c for c in self._crossings if c["arc"] and c.get("side") == "h"]
        arc_v = [c for c in self._crossings if c["arc"] and c.get("side") == "v"]
        joins = [c for c in self._crossings if c["same_net"]]

        # ------ 绘制线段（重复重叠部分只画一次；只打断本线负责画弧的那一侧） ------
        hsegs, vsegs = self._collect_segments(self._points)
        if self.wire.get("diagonal") and not (hsegs or vsegs):
            painter.drawPath(self._path)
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
        pin_color = (self.scene_ref.connected_pin_ink() if self.scene_ref is not None
                     else self._dimmed_color(color))
        if self.scene_ref is not None and self.scene_ref._find_context_dimmed():
            pin_color = _with_opacity(pin_color, self.scene_ref.find_object_dim_opacity)
        painter.setBrush(QBrush(pin_color))
        for pos in self._pin_positions:
            painter.drawEllipse(pos, 2.6, 2.6)

        # ------ 交叉标记 ------
        # 中断点不画任何符号（break_marks 只用于电气断开判定与线束图记录）
        for crossing in joins:
            cx, cy = crossing["pt"]
            painter.setBrush(QBrush(self.scene_ref.wire_junction_ink((self, crossing["other"]), dim=True)))
            painter.drawEllipse(QPointF(cx, cy), 3.0, 3.0)
        # 不同 net：细圆弧跳线（只是线条，不能填充成实心半圆）
        if arc_h or arc_v:
            pen_arc = QPen(color, width)
            apply_line_style(pen_arc, "dashdot" if found else line_type,
                             100 if found else self.wire.get("line_spacing"))
            pen_arc.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for c in arc_h:
                cx, cy = c["pt"]
                rect = QRectF(cx - ARC_R, cy - ARC_R, 2 * ARC_R, 2 * ARC_R)
                path = QPainterPath()
                path.moveTo(cx - ARC_R, cy)
                path.arcTo(rect, 180, -180)     # 上半弧 ⌒
                pen_arc.setColor(self._crossing_arc_color(c))
                painter.setPen(pen_arc)
                painter.drawPath(path)
            for c in arc_v:
                cx, cy = c["pt"]
                rect = QRectF(cx - ARC_R, cy - ARC_R, 2 * ARC_R, 2 * ARC_R)
                path = QPainterPath()
                path.moveTo(cx, cy - ARC_R)
                path.arcTo(rect, 90, 180)       # 左侧半弧
                pen_arc.setColor(self._crossing_arc_color(c))
                painter.setPen(pen_arc)
                painter.drawPath(path)

        # ------ 悬空端头：未连接小叉 × ------
        # 跟图纸一起缩放：尺寸与线宽都用世界坐标常量（不再按 1/sc 反算），
        # 视图放大叉也放大；尺寸比连接点（r=4.6）略大。
        if self._dangling_ends:
            r = 5.0
            pen_x = QPen(self._dimmed_color(color), 1.3)
            pen_x.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen_x)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for pos in self._dangling_ends:
                painter.drawLine(QPointF(pos.x() - r, pos.y() - r),
                                 QPointF(pos.x() + r, pos.y() + r))
                painter.drawLine(QPointF(pos.x() - r, pos.y() + r),
                                 QPointF(pos.x() + r, pos.y() - r))

        # ------ 接引脚端点被按住时的锁定反馈（红色禁止圈 ⊘） ------
        # 引脚连接优先锁定：该端不允许被拖着离开引脚，按下时只给视觉反馈。
        if self._pin_lock_flash is not None:
            p = self._pin_lock_flash
            pen_lock = QPen(INK("#c62828"), 1.4)
            pen_lock.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen_lock)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(p, 7.0, 7.0)
            painter.drawLine(QPointF(p.x() - 4.0, p.y() + 4.0),
                             QPointF(p.x() + 4.0, p.y() - 4.0))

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
                    at_pin = any(math.hypot(p.x() - q.x(), p.y() - q.y()) <= 0.8
                                 for q in self._pin_positions)
                    painter.setBrush(QBrush(pin_color if at_pin else self.scene_ref.wire_junction_ink(
                        (self, host), dim=True)))
                    painter.drawEllipse(QPointF(p.x(), p.y()), 3.0, 3.0)

        # ---------- 选中的交叉点：蓝色圈高亮（右键可改变圆弧方向） ----------
        for crossing in self._crossings:
            key = crossing["key"]
            if key == self._sel_crossing or key in self._boxed_crossings:
                cx, cy = crossing["pt"]
                painter.setPen(QPen(INK("#1565c0"), 1.6))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPointF(cx, cy), 10.0, 10.0)

        # ---------- 位置固定标记 ----------
        if self.wire.get("locked") and not getattr(self.scene_ref, "pdf_export_mode", False):
            self._paint_lock_badge(painter)

        # ---------- 选中时显示分段中点手柄（拖动可移动该段） ----------
        if self.isSelected() and not self.wire.get("locked"):
            painter.setPen(QPen(QColor("#ffffff"), 1.0))
            painter.setBrush(QBrush(INK("#1565c0")))
            for _start, _end, mid, _vertical in self._draggable_segments():
                painter.drawRect(QRectF(mid.x() - 3.5, mid.y() - 3.5, 7.0, 7.0))
            # 自由端点：空心圆手柄（拖动可移动线头）
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(INK("#1565c0"), 1.6))
            for _i, pt in self._free_endpoints():
                painter.drawEllipse(pt, 4.5, 4.5)

    # ---------- 折点拖动 / 整体平移 ----------
    def _snap(self, p):
        return QPointF(round(p.x() / GRID) * GRID, round(p.y() / GRID) * GRID)

    def _end_kind(self, k):
        """端点连接类型：pin=接设备引脚 / junction=接在另一根导线上 / ""=悬空。

        连接关系由**持久标记**决定（`wire["end_conn"][k] is True`，只在画线落点时写入），
        几何只用来确认该端点当前确实还贴在对方线上（防止宿主删除后留下幽灵点）。
        它决定该端点能不能拖动、以及整条导线能不能平移（见 move_capability）。
        """
        ref = self.wire.get(k)
        if isinstance(ref, dict) and ref.get("el"):
            return "pin"
        end = self._end_pos(k)
        scene = self.scene_ref
        if end is None or scene is None:
            return ""
        # 连接点只认“画线落点时写入的持久标记”（end_conn=True）。
        # 几何接触（含拖动造成的压线/搭线）一律不算接上。
        if self.conn_flag(k) is not True:
            return ""
        for it in scene.items():
            if it is self or not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            if str(it.wire.get("uid")) == str(self.wire.get("uid")):
                continue
            if _dist_to_polyline(it._points, end) <= 3.0:
                if not self._conn_matches(k, it):
                    continue        # 持久标记指向的宿主不是这根线（拖出来的接触不算接上）
                if self._at_break(self, end) or self._at_break(it, end):
                    continue        # 断口处不再视为“接上”，两段可各自移动
                return "junction"
        return ""

    def _has_connected_end(self):
        """是否至少有一端处于连接状态。

        已删除宿主留下的历史标记不能锁住自由端。
        """
        if any(self._end_kind(k) == "junction" for k in ("a", "b")):
            return True
        return self._has_pin_access()

    def _pin_ends(self):
        """接在设备引脚/点位上的端点列表（物理口径，不要求 wire 里有引用）。"""
        out = []
        for k in ("a", "b"):
            if self._end_kind(k) == "pin" or self._end_pin_hit(k) is not None:
                out.append(k)
        return out

    def _end_pin_hit(self, k, tol=3.0):
        """端点坐标是否物理压在某个设备引脚/点位上。

        主线常常不持有 `wire["a"/"b"]` 引脚引用（点位经辅助接线挂在中段），
        只用引用判定会漏掉这种情况，所以这里按坐标直接命中 `_pin_at`。
        """
        ref = self.wire.get(k)
        if not (isinstance(ref, dict) and ref.get("el")):
            # 中断工具主动断开的引脚端：端点仍停在原位，但已不连通
            if k in (self.wire.get("pin_detached") or []):
                return None
        pt = self._end_pos(k)
        scene = self.scene_ref
        if pt is None or scene is None:
            return None
        return scene._pin_at(pt, tol)

    def _has_pin_access(self):
        """是否经设备引脚/点位接入（物理口径）。

        覆盖：
          1. 端点坐标与设备引脚重合（主线端点未写引用也算）；
          2. 本线上有 `aux_base` 正式接入点（点位经辅助接线挂在中段/端点）；
          3. `wire["a"/"b"]` 直接引用引脚。
        注意：仅几何擦过引脚不算接入（单体/分离符号放置时不自动建连线），
        必须由用户显式接入（端点点在引脚上或生成 aux_base）才计入。
        统一判定收口到模块级 `wire_has_pin_access`，所有移动入口共用同一口径。
        """
        return wire_has_pin_access(self)

    def _lock_anchor(self):
        """整条锁定反馈的落点：优先接入点，其次引脚端，最后线头。"""
        taps = self._tap_points()
        if taps:
            return QPointF(taps[0])
        for k, i in (("a", 0), ("b", len(self._points) - 1)):
            if self._end_kind(k) == "pin" or self._end_pin_hit(k) is not None:
                return QPointF(self._points[i])
        if self._pin_positions:
            return QPointF(self._pin_positions[0])
        return QPointF(self._points[0]) if self._points else QPointF()

    def _lock_feedback(self, pos=None, cursor=True):
        """拒绝移动的可见反馈：红色 ⊘ 锁定标记 +（鼠标入口）禁止光标。"""
        self._pin_lock_flash = (QPointF(pos) if pos is not None
                                else self._lock_anchor())
        scene = self.scene_ref
        view = scene.views()[0] if scene is not None and scene.views() else None
        if cursor and view is not None:
            view.viewport().setCursor(Qt.CursorShape.ForbiddenCursor)
        self.update()

    def _joined_host_axis(self, k):
        """连接端所贴宿主段的方向："h"/"v"；找不到返回 ""。

        只认持久 `end_conn` 指向的真实宿主（`_conn_matches`），
        几何上偶然贴上的其它线不参与方向判定。
        """
        end = self._end_pos(k)
        scene = self.scene_ref
        if end is None or scene is None:
            return ""
        for it in scene.items():
            if it is self or not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            if str(it.wire.get("uid")) == str(self.wire.get("uid")):
                continue
            if not self._conn_matches(k, it):
                continue
            # 取离端头最近的完整宿主段定轴向；内缩边界只限制“能停在哪”，
            # 不影响“贴在哪一段”，所以这里按完整段量距。
            best = None
            n = len(it._points)
            for i in range(n - 1):
                p0, p1 = it._points[i], it._points[i + 1]
                c = _nearest_on_polyline([p0, p1], end)
                if c is None:
                    continue
                d = math.hypot(end.x() - c.x(), end.y() - c.y())
                if best is None or d < best[0]:
                    best = (d, p0, p1)
            if best is None or best[0] > 3.0:
                continue
            p0, p1 = best[1], best[2]
            if abs(p0.y() - p1.y()) < 0.5:
                return "h"
            if abs(p0.x() - p1.x()) < 0.5:
                return "v"
        return ""

    def _pan_axis(self, ka, kb):
        """连接点可沿宿主滑动的方向："h"/"v"/""（无连接点/两个连接点异轴）。

        这是只读描述，**不是移动锁**：
          - 沿该方向整体平移 → 连接点沿宿主滑动，导线刚性跟随；
          - 垂直该方向平移 → 连接点固定在宿主上、自由折点随动，
            表现为该方向的延长/伸缩（见 `_translate_saved`）。
        双端接设备引脚的线由 `move_capability` 判为不可平移，不走这里。
        """
        axes = []
        for k, kind in (("a", ka), ("b", kb)):
            if kind == "junction":
                ax = self._joined_host_axis(k)
                if ax:
                    axes.append(ax)
        if not axes:
            return ""
        if len(set(axes)) == 1:
            return axes[0]
        return ""

    def _tap_points(self):
        """本导线上的正式接入点（点位/端子接入导线，持久数据 `aux_base`）。

        接入关系记录在辅助接线的 `wire["aux_base"] = {"uid": 宿主 uid, "pos": 接入点}`，
        随页面导线一起保存；重载后据此仍能锁定宿主、仍显示已连接，
        不依赖任何运行时缓存或 net_id。
        """
        scene = self.scene_ref
        uid = str(self.wire.get("uid") or "")
        if scene is None or not uid:
            return []
        out = []
        for it in scene.items():
            if not isinstance(it, WireItem) or not it.wire.get("aux_base"):
                continue
            base = it.wire.get("aux_base")
            if not isinstance(base, dict) or str(base.get("uid") or "") != uid:
                continue
            pos = base.get("pos")
            try:
                out.append(QPointF(float(pos[0]), float(pos[1])))
            except (TypeError, ValueError, IndexError):
                continue
        return out

    @staticmethod
    def _seg_has_tap(p0, p1, taps, tol=1.2):
        """段 p0-p1 上是否有接入点（含端点位置）。"""
        for t in taps:
            if (_same_pt(t, p0, tol) or _same_pt(t, p1, tol)
                    or _pt_on_segment(p0, p1, t, tol)):
                return True
        return False

    def move_capability(self):
        """当前移动能力（只读描述，供交互与测试使用）。

        方向判定：
          - 接了元件点位（设备引脚/点位）→ 整条锁死，`pan=False`；
          - 其余端点组合（含连接点 junction）→ 可整体平移；
            `pan_axis` 是连接点可滑动的宿主轴向（只读描述，不锁方向）：
              * 沿宿主方向平移 → 连接点沿宿主滑动、导线刚性跟随；
              * 垂直宿主方向平移 → 连接端固定在宿主、自由折点随动（延长/伸缩）。
        """
        ka, kb = self._end_kind("a"), self._end_kind("b")
        locked = self.wire.get("locked") or wire_has_pin_access(self)
        pan = not locked
        return {
            "a": ka, "b": kb,
            "pan": pan,
            "pan_axis": self._pan_axis(ka, kb) if pan else "",
            "ends": [i for i, _p in self._free_endpoints()],
            "segments": len(self._draggable_segments()),
        }

    def _draggable_segments(self):
        """返回可拖线段的起止索引、中点和方向。"""
        if self.wire.get("locked"):
            return []
        pts = self._points
        taps = self._tap_points()
        pins = list(self._pin_positions)
        for key in ("a", "b"):
            hit = self._end_pin_hit(key)
            if hit is not None:
                pins.append(hit["pos"])
        spans = []
        for k, (start, end) in enumerate(zip(pts, pts[1:])):
            vertical = abs(end.x() - start.x()) < 0.01
            if spans and spans[-1][2] == vertical:
                first = pts[spans[-1][0]]
                if QPointF.dotProduct(start - first, end - start) > 0:
                    spans[-1] = (spans[-1][0], k + 1, vertical)
                    continue
            spans.append((k, k + 1, vertical))

        ka, kb = self._end_kind("a"), self._end_kind("b")
        if self.wire.get("aux_base"):
            return []
        out = []
        for start, end, vertical in spans:
            p0, p1 = pts[start], pts[end]
            first, last = start == 0, end == len(pts) - 1
            if (first and ka == "pin") or (last and kb == "pin"):
                continue
            if self._seg_has_tap(p0, p1, pins) or self._seg_has_tap(p0, p1, taps):
                continue
            out.append((start, end, (p0 + p1) / 2, vertical))
        return out

    @staticmethod
    def _segment_cursor(seg):
        return Qt.CursorShape.SizeHorCursor if seg["vertical"] else Qt.CursorShape.SizeVerCursor

    def hoverMoveEvent(self, event):
        seg = None
        if self.isSelected() and self.scene_ref is not None and self.scene_ref.mode == "select":
            seg = self._segment_mid_at(event.scenePos())
        if seg:
            self.setCursor(self._segment_cursor(seg))
        elif self.hasCursor():
            self.unsetCursor()
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def _segment_mid_at(self, pos, tol=7.0):
        for start, end, mid, vertical in self._draggable_segments():
            if math.hypot(pos.x() - mid.x(), pos.y() - mid.y()) <= tol:
                return {"k": start, "end": end, "vertical": vertical}
        return None

    def _selected_segment_at(self, pos, tol=7.0):
        if not self.isSelected():
            return None
        for start, end, _mid, vertical in self._draggable_segments():
            p0, p1 = self._points[start], self._points[end]
            if (_pt_seg_dist(pos, p0, p1) <= tol
                    and min((pos - p0).manhattanLength(), (pos - p1).manhattanLength()) > tol):
                return {"k": start, "end": end, "vertical": vertical}
        return None

    def _free_endpoints(self):
        """可拖动的自由端点 [(polyline 索引, QPointF)]。

        贴引脚 / 连接点 / 点位接入点的端点除外：接入点固定，不能被端点拖动带走。
        """
        out = []
        pts = self._points
        if len(pts) < 2:
            return out
        if self.wire.get("locked") or self.wire.get("aux_base"):
            return out
        pins = self._pin_positions
        taps = self._tap_points()
        for k, i in (("a", 0), ("b", len(pts) - 1)):
            pt = pts[i]
            if any(_same_pt(pt, pin, 1.2) for pin in pins):
                continue
            if any(_same_pt(pt, t, 1.2) for t in taps):
                continue
            if self._end_kind(k):
                continue
            if self._end_pin_hit(k) is not None:
                continue        # 物理压在设备引脚/点位上的端点不可拖
            out.append((i, pt))
        return out

    def _endpoint_at(self, pos, tol=7.0):
        for i, pt in self._free_endpoints():
            if math.hypot(pos.x() - pt.x(), pos.y() - pt.y()) <= tol:
                return i
        return None

    def _connected_endpoint_at(self, pos, tol=8.0):
        """命中已连接的线端时只选中导线，保留连接。"""
        if wire_has_pin_access(self):
            return None
        pts = self._points
        if len(pts) < 2:
            return None
        pins = list(self._pin_positions)
        for k in ("a", "b"):
            hit = self._end_pin_hit(k)
            if hit is not None:
                pins.append(hit["pos"])
        for k, i in (("a", 0), ("b", len(pts) - 1)):
            if self._end_kind(k) != "junction":
                continue
            pt = pts[i]
            if self._at_break(self, pt) or any(_same_pt(pt, pin, 1.2) for pin in pins):
                continue
            if math.hypot(pos.x() - pt.x(), pos.y() - pt.y()) <= tol:
                return i
        return None

    def _new_drag_contact(self, path, previous, *, moving=()):
        """允许线段内部交叉，禁止拖动产生新的端点、折点搭接。"""
        if self.scene_ref is None or len(path) < 2:
            return False
        for other in self.scene_ref.items():
            if not isinstance(other, WireItem) or other is self or other in moving:
                continue
            fixed = other._points
            if not fixed:
                continue
            for i, point in enumerate(path):
                if _dist_to_polyline(fixed, point) > 1.2:
                    continue
                end = "a" if i == 0 else "b" if i == len(path)-1 else None
                if end and self._conn_matches(end, other):
                    original = previous[0 if end == "a" else -1]
                    if _dist_to_polyline(fixed, original) <= 1.2:
                        continue
                if not any(_same_pt(point, old, 0.1) for old in previous):
                    return True
            for i, point in enumerate(fixed):
                if _dist_to_polyline(path, point) > 1.2 or _dist_to_polyline(previous, point) <= 1.2:
                    continue
                end = "a" if i == 0 else "b" if i == len(fixed)-1 else None
                if end and other._conn_matches(end, self):
                    continue
                return True
        return False

    def _skip_wire_landing(self, target, origin, horizontal):
        """自由端正好压线时沿伸缩方向跳到下一空格，不更改连接关系。"""
        if self.scene_ref is None or _same_pt(target, origin, 0.1):
            return target
        direction = target.x() - origin.x() if horizontal else target.y() - origin.y()
        step = math.copysign(GRID, direction)
        delta = QPointF(step, 0) if horizontal else QPointF(0, step)
        others = [w._points for w in self.scene_ref.items()
                  if isinstance(w, WireItem) and w is not self and w._points]
        for _ in range(8):
            if not any(_dist_to_polyline(pts, target) <= 1.2 for pts in others):
                return target
            target = target + delta
        return None

    def _apply_endpoint_drag(self, pos):
        """沿末段轴向伸缩自由端，保留另一端、折点和已有接入。"""
        drag = self._end_drag
        if self.wire.get("locked"):
            return False
        key, initial, anchors = drag
        points = [QPointF(p) for p in initial]
        if key == "a":
            points.reverse()
        pivot, old_end = points[-2:]
        end = self._snap(pos)
        if self.wire.get("diagonal"):
            if _same_pt(end, pivot, 0.1):
                return False
        else:
            horizontal = abs(old_end.y() - pivot.y()) <= 0.5
            if horizontal:
                end.setY(pivot.y())
            else:
                end.setX(pivot.x())
            minimum = min(GRID, (old_end - pivot).manhattanLength())
            by_axis = QPointF(1 if old_end.x() > pivot.x() else -1, 0) if horizontal else (
                QPointF(0, 1 if old_end.y() > pivot.y() else -1))
            if QPointF.dotProduct(end - pivot, by_axis) < minimum:
                end = pivot + by_axis * minimum
            end = self._skip_wire_landing(end, old_end, horizontal)
            if end is None or QPointF.dotProduct(end - pivot, by_axis) < minimum:
                return False
        if any(_pt_seg_dist(anchor, pivot, end) > 0.8 for anchor in anchors):
            return False
        points[-1] = end
        if key == "a":
            points.reverse()
        if _same_pt(end, self._end_pos(key), 0.01):
            return False
        scene = self.scene_ref
        if self._new_drag_contact(points, initial):
            return False
        if _path_has_self_overlap(points) and not _path_has_self_overlap(initial):
            return False
        if scene is not None and any(
                isinstance(other, WireItem) and other is not self
                and _has_collinear_overlap(points, other._points)
                and not _has_collinear_overlap(initial, other._points)
                for other in scene.items()):
            return False
        self._invalidate_end_conn(key)
        detached = [end_key for end_key in self.wire.get("pin_detached") or ()
                    if end_key != key]
        if detached:
            self.wire["pin_detached"] = detached
        else:
            self.wire.pop("pin_detached", None)
        self._set_path_points(points)
        return True

    def _move_annot_marks(self, old_path, new_path, marks, *, follow_end=None):
        """标注随线路移动，支路延长时保持与移动引脚的沿线距离。"""
        if not marks or len(old_path) < 2 or len(new_path) < 2:
            return
        if old_path == new_path:
            self.wire["annot_marks"] = list(marks)
            return

        def segments(path):
            return [(a, b - a, math.hypot(b.x() - a.x(), b.y() - a.y()))
                    for a, b in zip(path, path[1:]) if a != b]

        old_segments, new_segments = segments(old_path), segments(new_path)
        old_length = sum(length for _, _, length in old_segments)
        new_length = sum(length for _, _, length in new_segments)
        if not old_length or not new_length:
            return
        moved = []
        for mark in marks:
            try:
                pt = QPointF(float(mark[0]), float(mark[1]))
            except (TypeError, ValueError, IndexError, KeyError):
                moved.append(mark)
                continue
            best = (math.inf, 0.0)
            offset = 0.0
            for start, step, length in old_segments:
                t = min(1.0, max(0.0, QPointF.dotProduct(pt - start, step) / length ** 2))
                best = min(best, ((pt - (start + step * t)).manhattanLength(), offset + t * length))
                offset += length
            distance = best[1] * new_length / old_length
            if new_length >= old_length and follow_end is not None:
                distance = best[1] if follow_end == "a" else new_length - old_length + best[1]
            anchor = new_path[-1]
            for start, step, length in new_segments:
                if distance <= length:
                    anchor = start + step * (distance / length)
                    break
                distance -= length
            moved.append([round(anchor.x(), 1), round(anchor.y(), 1)])
        self.wire["annot_marks"] = moved

    def _set_path_points(self, points, *, annotation_source=None, follow_end=None):
        old_path, marks = (annotation_source if annotation_source is not None else
                           (self._points, self.wire.get("annot_marks")))
        self._move_annot_marks(old_path, points, marks, follow_end=follow_end)
        start = 1 if self._pin_end(self.wire.get("a")) is not None else 0
        stop = -1 if self._pin_end(self.wire.get("b")) is not None else None
        self.wire["points"] = [[round(p.x(), 1), round(p.y(), 1)]
                               for p in points[start:stop]]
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


    def nearest_on_path(self, pos, inset=0.0):
        """返回折线上离 pos 最近的可落点（QPointF），用于投影连接端/跨页标记。

        内缩边界（边缘保护）：inset>0 时每段只在 [起点+inset, 终点-inset]
        区间内取点，越界硬夹在边界上；短段（≤2*inset）退化为段中点。
        连接端统一传 CONN_INSET（=2*GRID）。
        """
        return _nearest_on_polyline(self._points, pos, inset)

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

    def _end_adjacent_axis(self, k):
        """端点 k 相邻段的走向："h" / "v" / None（点位单轴锁定用）。"""
        pts = self._points
        if len(pts) < 2:
            return None
        a, b = (pts[0], pts[1]) if k == "a" else (pts[-2], pts[-1])
        return "h" if abs(b.y() - a.y()) <= 0.5 else "v"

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
    def _conn_value(w, k):
        """从 wire dict 读端口的持久连接值（宿主 uid 字符串或 True）；无则 None。

        做成静态方法是为了让 `_WireBundleProxy`（只有 dict）也能复用同一判定。
        """
        return _wire_conn_value(getattr(w, "wire", None), k)

    @staticmethod
    def _wires_joined(a, b):
        """两根导线是否属于同一线束（统一走模块级 `wires_joined`）。

        判定与连接点同源：同一跨接名称 / 端点对端点相接（同一根线在此续接）/
        **带持久连接标记**的接触（画线接入）/ 共线重叠。
        单纯几何接触（拖动造成的端点压在别的线中间段）不算接通——
        否则拖动就会把两根线“并”成一个线束，与“连接点只能由画线接入产生”冲突。
        断口两端也不相接（由断口判定单独拦掉）。
        也不能靠 net_id 之类的“历史连接”关系，否则导线移开后仍会被当成同一根。
        """
        return wires_joined(a.wire, a._points, b.wire, b._points)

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

    def _translate_saved(self, dx, dy, saved_pts, saved_xr, saved_taps=None, marks=None):
        """按快照平移导线和标注，连接端留在宿主上并按需续线。"""
        # 接了元件点位（设备引脚/点位）的导线：整条锁死，
        # 法向/轴向都不允许（所有平移入口的最终兜底）。
        if self.wire.get("locked"):
            return False
        if wire_has_pin_access(self):
            self._lock_feedback()
            return False
        pts = [list(p) for p in saved_pts]
        previous = copy.deepcopy(self.wire)
        old_path = [QPointF(p) for p in self._points]
        n = len(pts)
        junction_ends = []
        if n:
            for k in ("a", "b"):
                if self._end_kind(k) == "junction":
                    junction_ends.append((k, 0 if k == "a" else n - 1))
            offsets = [[dx, dy] for _ in pts]
            for k, idx in junction_ends:
                ax = self._joined_host_axis(k)
                if ax == "h":
                    offsets[idx][1] = 0.0
                elif ax == "v":
                    offsets[idx][0] = 0.0
            pts = [[p[0] + o[0], p[1] + o[1]] for p, o in zip(pts, offsets)]
        self.wire["points"] = pts
        # 留下端点和超出宿主的折点，以便沿原连接续出折线。
        scene = self.scene_ref
        if scene is not None:
            prefix, suffix = [], []
            for k, idx in junction_ends:
                host = (scene.find_wire_item(self.conn_host(k))
                        if self.conn_host(k) else None)
                if host is None or host is self:
                    continue
                cur = pts[idx]
                anchor = host.nearest_on_path(QPointF(cur[0], cur[1]))
                if anchor is None:
                    continue
                if (abs(anchor.x() - cur[0]) > 0.5
                        or abs(anchor.y() - cur[1]) > 0.5):
                    if k == "a":
                        prefix = [[anchor.x(), anchor.y()]]
                    else:
                        suffix = [[anchor.x(), anchor.y()]]
            pts = prefix + pts + suffix
            self.wire["points"] = pts
        if saved_xr:
            self.wire["cross_ref_pos"] = [saved_xr[0] + dx, saved_xr[1] + dy]
        if saved_taps is None:
            saved_taps = self._tap_anchors_state()
        self._apply_tap_shift(saved_taps, dx, dy)
        original_path = ortho_points([QPointF(*p) for p in saved_pts])
        self._move_annot_marks(original_path, self._candidate_path(pts),
                              previous.get("annot_marks") if marks is None else marks)
        self.refresh()
        if self._follow_attached_ends(old_path):
            return True
        self.wire.clear()
        self.wire.update(previous)
        self.refresh()
        return False

    def _follow_attached_ends(self, old_path, *, moving_wires=()):
        """宿主移动后，已有接入端随宿主更新，分支远端保持原位。"""
        scene = self.scene_ref
        if scene is None or len(old_path) < 2:
            return True
        # 延伸到宿主末端时会自动补折点，点数变化也必须检查新搭接与重叠。
        if (len(self._points) < 2 or self._new_drag_contact(self._points, old_path, moving=moving_wires)
                or _path_has_self_overlap(self._points)
                or any(isinstance(other, WireItem) and other is not self
                       and other not in moving_wires
                       and _has_collinear_overlap(self._points, other._points)
                       for other in scene.items())):
            self._set_path_points(old_path)
            return False
        if len(self._points) != len(old_path):
            return True
        snapshots = {}
        blocked_at = None
        for branch in list(scene.items()):
            if not isinstance(branch, WireItem) or branch is self or branch in moving_wires:
                continue
            points = [list(p) for p in branch.wire.get("points") or []]
            if not points:
                continue
            changed = False
            for key, index in (("a", 0), ("b", len(points) - 1)):
                if branch.conn_host(key) != self.wire.get("uid"):
                    continue
                old = QPointF(*points[index])
                if branch.wire.get("locked"):
                    if _dist_to_polyline(self._points, old) > 0.8:
                        blocked_at = old
                    continue
                for j, (p, q) in enumerate(zip(old_path, old_path[1:])):
                    if _pt_seg_dist(old, p, q) > 1.2:
                        continue
                    start, end = self._points[j], self._points[j + 1]
                    neighbor = QPointF(*points[1 if key == "a" else -2]) if len(points) > 1 else old
                    if abs(start.y() - end.y()) <= 0.5:
                        new = QPointF(neighbor.x(), start.y())
                        axis = 0
                    elif abs(start.x() - end.x()) <= 0.5:
                        new = QPointF(start.x(), neighbor.y())
                        axis = 1
                    else:
                        continue
                    coord = new.x() if axis == 0 else new.y()
                    lo, hi = sorted((start.x(), end.x()) if axis == 0
                                    else (start.y(), end.y()))
                    coord = max(lo, min(hi, coord))
                    new = QPointF(coord, start.y()) if axis == 0 else QPointF(start.x(), coord)
                    points[index] = [round(new.x(), 1), round(new.y(), 1)]
                    changed = True
                    break
            if changed:
                snapshots[branch] = [list(p) for p in branch.wire.get("points") or []]
                before = list(branch._points)
                branch.wire["points"] = points
                branch.refresh()
                if (len(branch._points) < 2 or
                        branch._new_drag_contact(branch._points, before, moving=moving_wires)):
                    blocked_at = old
        changed_wires = [self, *snapshots]
        wires = [w for w in scene.items() if isinstance(w, WireItem)]
        overlap = any(_path_has_self_overlap(w._points)
                      or any(other is not w and _has_collinear_overlap(w._points, other._points)
                             for other in wires)
                      for w in changed_wires)
        if overlap or blocked_at is not None:
            self._set_path_points(old_path)
            for branch, points in snapshots.items():
                branch.wire["points"] = points
                branch.refresh()
            scene._edge_hint = ((blocked_at, i18n.tr("连接导线已锁定"))
                                if blocked_at is not None else
                                (QPointF(old_path[0]), i18n.tr("导线不能重叠")))
            scene.update()
            return False
        return True

    def _tap_anchors_state(self):
        """本线作为宿主时，所有点位/端子接入点的当前快照。"""
        scene = self.scene_ref
        uid = str(self.wire.get("uid") or "")
        state = []
        if scene is None or not uid:
            return state
        for it in scene.items():
            if not isinstance(it, WireItem) or it is self:
                continue
            base = it.wire.get("aux_base")
            if not isinstance(base, dict) or str(base.get("uid") or "") != uid:
                continue
            pos = base.get("pos")
            if not isinstance(pos, (list, tuple)) or len(pos) < 2:
                continue
            state.append((it, [float(pos[0]), float(pos[1])],
                          [list(p) for p in it.wire.get("points") or []
                           if isinstance(p, (list, tuple)) and len(p) >= 2]))
        return state

    @staticmethod
    def _apply_tap_shift(state, dx, dy):
        """按快照把接入点搬到 (原位置 + 位移量)，宿主平移时保持连接。"""
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            return
        for it, pos, wpts in state:
            if it.wire.get("locked"):
                continue
            base = it.wire.get("aux_base")
            base["pos"] = [pos[0] + dx, pos[1] + dy]
            it.wire["points"] = [[p[0] + dx, p[1] + dy] for p in wpts]
            it.refresh()

    def translate(self, dx, dy):
        """整体平移（含跨页标记），用于方向键微调 / 多选平移。

        位置固定的导线（wire["locked"]）不参与平移；接了元件点位的导线
        整条锁死（法向/轴向都不动）；其余导线都可平移，连接端由
        `_translate_saved` 约束在宿主上滑动。
        """
        if self.wire.get("locked"):
            return
        if wire_has_pin_access(self):
            self._lock_feedback(cursor=False)
            return
        # 移动不写任何连接标记：连接点只由画线落点产生，几何接触不算连接。
        pts = [list(p) for p in self.wire.get("points") or []]
        xr = self.wire.get("cross_ref_pos")
        self._translate_saved(dx, dy, pts, list(xr) if xr else None)

    def _apply_seg_drag(self, pos):
        """直线和折线共用同一套法向拖动、连接跟随及碰撞检查。"""
        if self.wire.get("locked"):
            return
        drag = self._seg_drag
        k = drag["k"]
        axis = QPointF(1, 0) if drag["vertical"] else QPointF(0, 1)
        base = drag["origin"]
        displacement = self._snap(pos - base)
        delta = axis * (displacement.x() if drag["vertical"] else displacement.y())
        old_path = self._points
        points = [QPointF(p) for p in drag["points"]]
        end = drag.get("end", k + 1)
        for index, neighbor in ((k, k - 1), (end, end + 1)):
            if not 0 <= neighbor < len(points):
                continue
            # 保留相邻折点，避免伸缩过头后线段折回。
            old_length = QPointF.dotProduct(points[index] - points[neighbor], axis)
            new_length = old_length + QPointF.dotProduct(delta, axis)
            if old_length * new_length <= 0 or abs(new_length) < min(GRID, abs(old_length)):
                return
        for index in range(k, end + 1):
            points[index] += delta
        if points == old_path or _path_has_self_overlap(points):
            return
        # 折角处的分支与折角同步伸缩。先计算全部新位置，避免拿新主线
        # 与尚未移动的旧分支做重叠判断，也避免失败时只移动一半。
        scene = self.scene_ref
        wires = [w for w in scene.items() if isinstance(w, WireItem)] if scene else []
        paths = {self: points}
        for key, idx in (("a", 0), ("b", len(points) - 1)):
            if not k <= idx <= end or self._end_kind(key) != "junction":
                continue
            hosts = [w for w in wires if w is not self and len(w._points) >= 2
                     and self._conn_matches(key, w)
                     and _dist_to_polyline(w._points, old_path[idx]) <= 1.2
                     and not self._at_break(w, old_path[idx])]
            if len(hosts) != 1:
                return
            host = hosts[0]
            if self._at_break(host, points[idx]):
                return
            # 两根线的端头拼成折角时，伸缩另一根线，不能留下短尾。
            for side, tip, neighbor in (("a", 0, 1), ("b", -1, -2)):
                if not _same_pt(host._points[tip], old_path[idx], 1.2):
                    continue
                if (host.wire.get("locked") or host.wire.get("aux_base")
                        or host._end_kind(side) == "pin" or host._end_pin_hit(side)):
                    return
                arm = host._points[tip] - host._points[neighbor]
                if (abs(QPointF.dotProduct(arm, axis)) < 0.5
                        or QPointF.dotProduct(arm, points[idx]-host._points[neighbor]) <= 0):
                    return
                paths.setdefault(host, list(host._points))[tip] = points[idx]
                break
            else:
                # 真正的 T 接只沿原宿主直段滑动。
                if not any(_pt_seg_dist(old_path[idx], a, b) <= 1.2
                           and _pt_seg_dist(points[idx], a, b) <= 1.2
                           for a, b in wire_direction_spans(host._points)):
                    return
        shift = points[k] - old_path[k]
        for branch in wires:
            if branch is self or len(branch._points) < 2:
                continue
            for key, idx, adjacent in (("a", 0, 1), ("b", -1, -2)):
                tip = branch._points[idx]
                if (not branch._conn_matches(key, self)
                        or self._at_break(branch, tip) or self._at_break(self, tip)):
                    continue
                if _pt_seg_dist(tip, old_path[k], old_path[end]) > 1.2:
                    # 相邻段缩短时不能越过留在该段上的连接点。
                    if (_dist_to_polyline(old_path, tip) <= 1.2
                            and _dist_to_polyline(points, tip) > 1.2):
                        return
                    continue
                if branch.wire.get("locked") or branch.wire.get(key):
                    return
                path = paths.setdefault(branch, list(branch._points))
                arm = tip - path[adjacent]
                if (abs(QPointF.dotProduct(arm, axis)) < 0.5
                        or QPointF.dotProduct(arm, arm + shift) <= 0):
                    return
                path[idx] = tip + shift
        for wire, path in paths.items():
            if wire is not self:
                # 跟随伸缩的支线仍须覆盖其余固定接入点。
                anchors = [*wire._tap_points(), *scene._wire_junction_points(wire)]
                if any(_dist_to_polyline(path, pt) > 1.2
                       and not any(_same_pt(pt, old, 1.2) and new != old
                                   for old, new in zip(wire._points, path))
                       for pt in anchors):
                    return
            if (_path_has_self_overlap(path)
                    or wire._new_drag_contact(path, wire._points, moving=paths)
                    or any(other is not wire and _has_collinear_overlap(
                        path, paths.get(other, other._points)) for other in wires)):
                return
        for wire, path in paths.items():
            wire._set_path_points(path)


    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        scene = self.scene_ref
        if scene is None or scene.mode != "select":
            super().mousePressEvent(event)
            return
        pos = event.scenePos()
        # 已连接的端点只选中，留给打断工具处理接线关系。
        ei_conn = self._connected_endpoint_at(pos)
        if ei_conn is not None:
            event.accept()
            scene.clearSelection()
            self.setSelected(True)
            return
        # 0.5) 命中交叉点标记 → 只选中该交叉点（可右键改变圆弧方向），不进折点拖动
        handle = None
        if self.isSelected() and not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            handle = self._segment_mid_at(pos, 4.0)
        cross = self.crossing_at(pos, 8.0)
        if cross is not None and handle is None:
            scene.clearSelection()
            self.setSelected(True)
            self._sel_crossing = cross["key"]
            if cross.get("same_net"):
                # 点中连接点 → 记住它，供“先点连接点再点打断”
                scene.set_junction_pick(pos)
            else:
                scene.clear_junction_pick()
            self.update()
            event.accept()
            return
        scene.clear_junction_pick()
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
        # 自由端仍可伸缩，即使另一端接了引脚；其余拖动沿用接入限制。
        ei = self._endpoint_at(pos)
        if ei is not None:
            key = "a" if ei == 0 else "b"
            end = self._points[ei]
            pivot = self._points[1 if key == "a" else -2]
            anchors = [p for p in (*scene._wire_junction_points(self), *self._tap_points())
                       if _pt_seg_dist(p, pivot, end) <= 0.8]
            self._end_drag = (key, [QPointF(p) for p in self._points], anchors)
            event.accept()
            scene.clearSelection()
            self.setSelected(True)
            return
        seg = self._segment_mid_at(pos, 7.0) or self._selected_segment_at(pos)
        if seg is not None:
            self._seg_drag = dict(seg, origin=QPointF(pos),
                                  points=[QPointF(p) for p in self._points])
            self.setCursor(self._segment_cursor(seg))
            if event.widget() is not None:
                event.widget().setCursor(self.cursor())
            event.accept()
            scene.clearSelection()
            self.setSelected(True)
            return
        if wire_has_pin_access(self):
            if scene._device_pin_at(pos) is not None:
                event.ignore()
                return
            self._lock_feedback(pos)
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
            # 没接点位的线两个方向都可整体平移；连接点由 _translate_saved
            # 约束在宿主上滑动，垂直宿主方向即延长/伸缩。
            self._pan_lock_axis = ""
            self._pan_press_pos = pos
            self._pan_group = group
            self._pan_saved_group = {
                id(w): ([list(p) for p in w.wire.get("points") or []],
                        list(w.wire.get("cross_ref_pos")) if w.wire.get("cross_ref_pos") else None,
                        w._tap_anchors_state(), list(w.wire.get("annot_marks") or []))
                for w in group}
            # 拖动导线不与其它线做任何交互：不吸附、不跟随、不合并、不生成连接点。
            event.accept()
            scene.clearSelection()
            self.setSelected(True)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._end_drag is not None:
            if self._apply_endpoint_drag(event.scenePos()) and self.scene_ref is not None:
                self.scene_ref.mark_dirty()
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
            # 单连接点的线只允许沿宿主线方向平移（方向约束是自身自由度，不是跨线交互）
            if self._pan_lock_axis == "v":
                dx = 0
            elif self._pan_lock_axis == "h":
                dy = 0
            scene = self.scene_ref
            # 拖动导线不与其它线做任何交互：不吸附到其它线、不带动挂接端点、
            # 不合并、不生成连接点；只做自身网格对齐后的整体平移。
            # 整线平移（_pan_lock_axis 为空）两个方向都可拖：连接端由
            # _translate_saved 约束在宿主上滑动，垂直宿主方向即延长/伸缩。
            if scene is not None:
                scene._end_snap = None
                scene.set_overlap_preview([])
            for w in self._pan_group:
                saved = self._pan_saved_group.get(id(w))
                if saved is not None:
                    w._translate_saved(dx, dy, *saved)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        # 松手清除导线拖动期间的提示。
        scene = self.scene_ref
        if scene is not None and getattr(scene, "_edge_hint", None) is not None:
            scene._edge_hint = None
            scene.update()
        # 引脚端点锁定反馈随松手复位（禁止光标 + 红色 ⊘）
        if self._pin_lock_flash is not None:
            self._pin_lock_flash = None
            scene = self.scene_ref
            if scene is not None and scene.views():
                scene.views()[0].viewport().unsetCursor()
            self.update()
        if (self._pan_press_pos is not None
                or self._seg_drag is not None or self._end_drag is not None):
            self._pan_press_pos = None
            self._pan_lock_axis = ""
            self._pan_saved_points = None
            self._pan_group = None
            self._pan_saved_group = None
            if self._seg_drag is not None:
                self.unsetCursor()
                if event.widget() is not None:
                    event.widget().unsetCursor()
            self._seg_drag = None
            self._end_drag = None
            scene = self.scene_ref
            if scene is not None:
                scene.set_overlap_preview([])
                scene._end_snap = None
                # 不再在松手时裁线/合并/拆线：移动只改被移动的导线本身，
                # 保证“之前是什么线依然保持什么线”（重叠与合并交给显式的粘合工具）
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
        self._formatting = text_format(self.wire.get("cross_ref_format"))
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
        display_name = name
        formatting = text_format(self.wire.get("cross_ref_format"))
        if display_name != getattr(self, "_display_name", self._name) or formatting != self._formatting:
            self.prepareGeometryChange()
        self._formatting = formatting
        self._display_name = display_name
        if name != self._name:
            self._name = name
        self.update()

    def _label_font(self):
        f = QFont()
        f.setPointSizeF(7.0)
        return apply_text_format(f, self._formatting)

    def _label_rect(self):
        f = self._label_font()
        tw = QFontMetricsF(f).horizontalAdvance(getattr(self, "_display_name", self._name)) + 8
        return QRectF(self.RADIUS + 1, -20.0, tw, self.LABEL_H)

    def boundingRect(self):
        r = self.RADIUS + 3
        return QRectF(-r, -r, 2 * r, 2 * r).united(self._label_rect()).adjusted(-2, -2, 2, 2)

    def shape(self):
        path = QPainterPath()
        path.addEllipse(QPointF(0, 0), self.RADIUS + 2, self.RADIUS + 2)
        if getattr(self, "_display_name", self._name):
            path.addRect(self._label_rect())
        return path

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self.RADIUS
        if self.isSelected():
            painter.setPen(QPen(INK("#1565c0"), 1.2, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(0, 0), r + 3.5, r + 3.5)
        pen = QPen(QColor(theme.cross_icon_accent()), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(0, 0), r, r)
        d = (r + 2.5) * 0.7071
        painter.drawLine(QPointF(-d, d), QPointF(d, -d))
        display_name = getattr(self, "_display_name", self._name)
        if display_name:
            painter.setFont(self._label_font())
            box = self._label_rect()
            painter.setPen(QPen(QColor("#d84315"), 1.0))
            painter.setBrush(QBrush(INK("#fff3e0")))
            painter.drawRect(box)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, display_name)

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
    每个点位可附加备注，点位编号独立用于跨页连通。
    点位沿块边缘横向排布，点距可调；拖动右下角手柄可调整方块大小。
    双击方块可设置名称、跨接点位数与尺寸。
    """

    DEFAULT_BG = "#00ffffff"
    DEFAULT_INK = "#000000"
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
        self.element.setdefault("rotation", 0)      # 0/90/180/270（绕块中心）
        self.element.setdefault("mirror_x", False)  # 水平镜像
        self.element.setdefault("mirror_y", False)  # 垂直镜像
        self._resizing = False
        self._pin_drag = None
        self._pin_drag_cursor = None
        self._hide_labels = False      # 图形化文字位置编辑器里隐藏内置文字，避免重影
        self._hide_all_text = False    # 图形化编辑器预览：名称/说明/点位文字全部隐藏
        self._pin_remark_cache = None
        self._table_resize = None
        self._table_drag = None
        self._table_hovered = False
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.setCacheMode(QGraphicsItem.CacheMode.NoCache)
        # 置于导线之上：点位名称/说明文字不会被经过的导线盖住
        self.setZValue(1.2)
        self.setPos(element.get("x", 0), element.get("y", 0))

    # ---------- 旋转 / 镜像 ----------
    def _local_transform(self, include_mirror=True):
        """块内几何的旋转/镜像矩阵（绕块中心，局部原点）。

        只作用于方框、点位圆点、连线方向与选中框；所有文字保持正向水平，
        因此不使用 QGraphicsItem 自身的 transform（那会把文字一起转/翻）。
        """
        t = QTransform()
        if include_mirror and self.element.get("mirror_x"):
            t.scale(-1, 1)
        if include_mirror and self.element.get("mirror_y"):
            t.scale(1, -1)
        rot = int(self.element.get("rotation", 0) or 0) % 360
        if rot:
            t.rotate(rot)
        return t

    def _map_local(self, pt):
        """把未变换的局部坐标映射到旋转/镜像后的局部坐标。"""
        return self._local_transform().map(pt)

    def _notify_transformed(self):
        self.prepareGeometryChange()
        if self.scene_ref is not None:
            self.scene_ref.mark_dirty()
            self.scene_ref._device_moved(self.element.get("uid"))
        self.update()

    def rotate90(self):
        """右旋 90°（绕块中心），写回 element 持久化；文字方向保持不变。"""
        self.element["rotation"] = (int(self.element.get("rotation", 0) or 0) + 90) % 360
        self._notify_transformed()

    def mirror(self, horizontal=True):
        """水平 / 垂直镜像（绕块中心），写回 element 持久化；文字方向保持不变。"""
        key = "mirror_x" if horizontal else "mirror_y"
        self.element[key] = not bool(self.element.get(key))
        self._notify_transformed()

    # ---------- 几何 ----------
    @property
    def w(self):
        """块宽度：不小于容纳可见点位所需的最小宽度。"""
        return max(float(self.element.get("w", 100.0)), self.min_width())

    @property
    def h(self):
        return float(self.element.get("h", 60.0))

    @property
    def spacing(self):
        return float(self.element.get("spacing", 40.0))

    def min_width(self):
        count = max(1, int(self.element.get("points", 2) or 2))
        return self.required_width(count, self.spacing, self.pin_radius,
                                   self.hidden_pins(), self._saved_pin_x())

    @classmethod
    def required_width(cls, count, spacing, radius, hidden, positions=None):
        visible = [i for i in range(count) if f"P{i + 1}" not in hidden]
        if isinstance(positions, list) and len(positions) == count:
            extent = max((abs(positions[i]) + radius for i in visible), default=0)
            return 2 * max(cls.MARGIN, extent)
        if not visible:
            return 2 * cls.MARGIN
        margin = max(cls.MARGIN, radius + GRID / 2)
        return 2 * margin + (len(visible) - 1) * spacing

    def _saved_pin_x(self):
        positions = self.element.get("pin_x")
        count = max(1, int(self.element.get("points", 2) or 2))
        if (isinstance(positions, list) and len(positions) == count
                and all(isinstance(x, (int, float)) and math.isfinite(x) for x in positions)):
            return positions
        return None

    @staticmethod
    def right_pin_positions(visible, count, width, spacing, radius):
        """从可见点的右侧排新点；没有可见点时从块的左边距开始。"""
        step = max(round(spacing / GRID), math.ceil(2 * radius / GRID)) * GRID
        margin = max(CrossBlockItem.MARGIN, radius + GRID / 2)
        first = max(visible) + step if visible else math.ceil((-width / 2 + margin) / GRID) * GRID
        return [first + i * step for i in range(count)]

    @property
    def block_name(self):
        return self.element.get("name") or i18n.tr("跨接块")

    def pin_refs(self):
        """每点自定义跨接名称 {\"P1\": \"24V+\", ...}（未设置名称的点不在其中）。"""
        refs = self.element.get("pin_refs")
        return refs if isinstance(refs, dict) else {}

    def _raw_rect(self):
        return QRectF(-self.w / 2, -self.h / 2, self.w, self.h)

    def _map_rect(self, rect):
        """把未变换的局部矩形按旋转/镜像映射（取其四角的外接矩形）。"""
        t = self._local_transform()
        pts = [t.map(rect.topLeft()), t.map(rect.topRight()),
               t.map(rect.bottomLeft()), t.map(rect.bottomRight())]
        xs = [p.x() for p in pts]
        ys = [p.y() for p in pts]
        return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))

    def boundingRect(self):
        m = 16.0
        rect = self._map_rect(self._raw_rect()).adjusted(-m, -m, m, m + 12)
        # 文字一律正向水平：包围盒取“变换后的锚点 + 原文字宽高”
        for i in range(max(1, int(self.element.get("points", 2) or 2))):
            rect = rect.united(self.label_rect(i))
        rect = rect.united(self.name_rect()).united(self.spec_rect())
        if self.element.get("show_pin_remarks"):
            rect = rect.united(self.pin_remark_table()[0])
        return rect.adjusted(-4, -4, 4, 4)

    def pin_remark_table(self):
        anchor = self._map_rect(self._raw_rect()).topRight()
        anchor += QPointF(*(self.element.get("pin_remark_table_offset") or (0, 0)))
        notes = self.pin_refs()
        hidden = self.hidden_pins()
        keys = (f"P{i}" for i in range(1, int(self.element["points"]) + 1))
        rows = tuple((key, str(notes.get(key) or "")) for key in keys if key not in hidden)
        headings = (i18n.tr("序号"), i18n.tr("备注"))
        style = cross_table_style()
        if size := self.element.get("pin_remark_table_size"):
            style.update(width=size[0], height=size[1])
        layout_key = (anchor, self.block_name, headings, rows, style)
        if self._pin_remark_cache is None or self._pin_remark_cache[0] != layout_key:
            self._pin_remark_cache = (layout_key, cross_table_cells(anchor, self.block_name, headings, rows, style))
        return self._pin_remark_cache[1]

    def pin_remark_table_at(self, point):
        return bool(self.element.get("show_pin_remarks") and self.pin_remark_table()[0].contains(point))

    def _table_handle(self):
        corner = self.pin_remark_table()[0].bottomRight()
        return QRectF(corner.x() - self.HANDLE, corner.y() - self.HANDLE, self.HANDLE, self.HANDLE)

    def toggle_pin_remark_table(self):
        scene = self.scene_ref
        before = scene.page_state()
        self.prepareGeometryChange()
        self.element["show_pin_remarks"] = not self.element.get("show_pin_remarks")
        if scene.selected_cross_table is self:
            scene.select_cross_table(None)
        self.update()
        scene.mark_dirty()
        scene.push_page_undo(before, i18n.tr("点位备注表"))

    def shape(self):
        """选中范围以跨接块的虚线边框为准。"""
        path = QPainterPath()
        path.addRect(self._raw_rect())
        path = self._local_transform().map(path)
        if self.element.get("show_pin_remarks"):
            path.setFillRule(Qt.FillRule.WindingFill)
            path.addRect(self.pin_remark_table()[0])
        return path

    def contains(self, point):
        # 点位中心与调整手柄位于边框上，点击命中时包含矩形的四条边。
        inverse = self._local_transform().inverted()[0]
        return self._raw_rect().contains(inverse.map(point)) or self.pin_remark_table_at(point)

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

    def hidden_pins(self):
        v = self.element.get("hide_point_labels")
        return set(str(k) for k in v) if isinstance(v, (list, tuple, set)) else set()

    def _visible_pin_indices(self, count):
        hidden = self.hidden_pins()
        return [i for i in range(count) if f"P{i + 1}" not in hidden]

    def restore_pin_clearance(self, previously_hidden):
        """重新显示点位时，只挪开与已有可见点位重叠的、刚显示的点位。"""
        shown = previously_hidden - self.hidden_pins()
        positions = self._saved_pin_x()
        if not shown or positions is None:
            return
        restored = {i for i in range(len(positions)) if f"P{i + 1}" in shown}
        occupied = [positions[i] for i in self._visible_pin_indices(len(positions))
                    if i not in restored]
        result = list(positions)
        for i in sorted(restored):
            x = positions[i]
            distance = GRID
            while not self._pin_x_is_free(x, occupied):
                left = positions[i] - distance
                x = left if self._pin_x_is_free(left, occupied) else positions[i] + distance
                distance += GRID
            result[i] = x
            occupied.append(x)
        if result != positions:
            self.element["pin_x"] = result

    def spec_text(self):
        """说明文字：未设置时用默认“N 点 · 间距X”；显式设为空串表示删除该文字。"""
        if "spec_text" in self.element:
            return str(self.element.get("spec_text") or "")
        return i18n.trf("{n} 点 · 间距{spacing:.0f}",
                        n=int(self.element.get('points', 2) or 2), spacing=self.spacing)

    def show_name(self):
        return self.element.get("show_name", True) is not False

    def label_text(self, i):
        return f"P{i + 1}"

    def label_format(self, *, name=False):
        styles = self.element.get("text_format") or {}
        return styles.get("name", {"bold": True}) if name else styles.get("labels")

    def _label_font(self, *, name=False):
        font = QFont()
        font.setPointSizeF(8.5 if name else 7.5)
        return apply_text_format(font, self.label_format(name=name))

    def label_rect(self, i):
        """第 i 个跨接点文字的局部矩形：位置随块旋转，文字保持正向水平。"""
        pts = self.point_local_positions()
        if not pts:
            return QRectF()
        pt = pts[min(i, len(pts) - 1)]
        dx, dy = self._offset_for(f"P{i + 1}")
        f = self._label_font()
        tw = max(32.0, QFontMetricsF(f).horizontalAdvance(self.label_text(i)) + 6)
        # 竖排（旋转 90/270）时文字仍是横排：外移“半个文字宽度”，
        # 使整段文字落在块外，不再压到方框与点位。
        gap = (tw / 2 + 2) if int(self.element.get("rotation", 0) or 0) % 180 == 90 else 6.5
        anchor = self._local_transform().map(
            QPointF(pt.x() + dx, pt.y() + 2 + gap + dy))
        return QRectF(anchor.x() - tw / 2, anchor.y() - 6.5, tw, 13.0)

    def _upright_box_width(self):
        """旋转后方框在水平方向的实际宽度（文字永远水平，需按此收窄防止溢出）。"""
        if int(self.element.get("rotation", 0) or 0) % 180 == 90:
            return self.h
        return self.w

    def name_rect(self):
        """块名称文字的局部矩形：中心随块旋转，文字保持正向水平。"""
        dx, dy = self._offset_for("name")
        w, h = self.w, self.h
        raw = QRectF(-w / 2 + 4 + dx, -h / 2 + 2 + dy, w - 8, h - 14)
        c = self._local_transform().map(raw.center())
        tw = max(40.0, min(raw.width(), self._upright_box_width() - 8))
        return QRectF(c.x() - tw / 2, c.y() - raw.height() / 2,
                      tw, raw.height())

    def spec_rect(self):
        """“N 点 · 间距”说明文字的局部矩形：中心随块旋转，文字保持正向水平。"""
        dx, dy = self._offset_for("spec")
        w, h = self.w, self.h
        rot = int(self.element.get("rotation", 0) or 0) % 360
        if rot % 180 == 90:
            # 竖排：文字仍横排，宽度取实际文字宽度，并整段移到块外
            # （与点位标签分居两侧，避免互相压叠）。
            f = self._label_font()
            tw = QFontMetricsF(f).horizontalAdvance(self.spec_text()) + 8
            side = 1 if self.element.get("pins_at_top") else -1
            c = self._local_transform().map(QPointF(dx, side * (h / 2 + 2 + tw / 2) + dy))
            return QRectF(c.x() - tw / 2, c.y() - 6.5, tw, 13)
        raw = QRectF(-w / 2 + 3 + dx, h / 2 - 15 + dy, 90, 13)
        c = self._local_transform().map(raw.center())
        tw = max(60.0, min(90.0, self._upright_box_width() - 6))
        return QRectF(c.x() - tw / 2, c.y() - 6.5, tw, 13)

    def point_local_positions(self):
        """新建跨接块用上缘，旧数据保留原来的底缘点位。"""
        y = -self.h / 2 if self.element.get("pins_at_top") else self.h / 2
        positions = self._saved_pin_x()
        if positions is not None:
            return [QPointF(x, y) for x in positions]
        count = max(1, int(self.element.get("points", 2) or 2))
        w = self.w
        margin = max(self.MARGIN, self.pin_radius + GRID / 2)
        positions = [round((-w / 2 + margin + i * self.spacing) / GRID) * GRID
                     for i in range(count)]
        hidden = self.hidden_pins()
        visible = [i for i in range(count) if f"P{i + 1}" not in hidden]
        if hidden and visible and positions[visible[-1]] + self.pin_radius > w / 2:
            # 缩窄后将可见点位依序排入块内。隐藏点位仍有位置，供已有导线引用。
            packed = positions[:len(visible)]
            vacated = [positions[i] for i in visible if i >= len(packed)]
            shown = set(visible)
            for i, x in zip((i for i in range(len(packed)) if i not in shown), vacated):
                positions[i] = x
            for i, x in zip(visible, packed):
                positions[i] = x
        return [QPointF(x, y) for x in positions]

    # ---------- 引脚（连线用，与 DeviceItem 同协议） ----------
    def pin_points(self):
        """返回 [(key, 场景坐标, 出线方向)]；key 为 "P1"/"P2"/…。

        点位坐标与出线方向随旋转/镜像变换；文字不使用该变换（保持正向）。
        """
        t = self._local_transform()
        v = t.map(QPointF(1, 0)) - t.map(QPointF(0, 0))
        dx = 1 if v.x() > 0.5 else (-1 if v.x() < -0.5 else 0)
        dy = 1 if v.y() > 0.5 else (-1 if v.y() < -0.5 else 0)
        out = []
        for i, pt in enumerate(self.point_local_positions()):
            out.append((f"P{i + 1}", self.mapToScene(self._map_local(pt)), (dx, dy)))
        return out

    def pin_scene_pos(self, key):
        for k, sp, d in self.pin_points():
            if k == key:
                return sp, d
        return None

    def pin_at(self, scene_pos, tol=12.0):
        """命中测试：返回 {'item','key','pos','dir'} 或 None。"""
        best = None
        hidden = self.hidden_pins()
        for key, sp, d in self.pin_points():
            if key in hidden:
                continue
            dist = math.hypot(sp.x() - scene_pos.x(), sp.y() - scene_pos.y())
            if dist <= tol and (best is None or dist < best[0]):
                best = (dist, key, sp, d)
        if best:
            return {"item": self, "key": best[1], "pos": best[2], "dir": best[3]}
        return None

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            if not getattr(self.scene_ref, "_moving_selection", False):
                value = self._clamp_to_frame(value)
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.element["x"] = self.pos().x()
            self.element["y"] = self.pos().y()
            if self.scene_ref is not None and not getattr(self.scene_ref, "_moving_selection", False):
                self.scene_ref.mark_dirty()
                self.scene_ref._device_moved(self.element.get("uid"))
        return super().itemChange(change, value)

    # ---------- 大小调整（右下角手柄） ----------
    def _on_handle(self, pos):
        """pos 为局部坐标；手柄位置随旋转/镜像变换，按变换后的位置命中。"""
        hp = self._map_local(QPointF(self.w / 2, self.h / 2))
        hw = self.HANDLE
        return (abs(pos.x() - hp.x()) <= hw / 2 + 2
                and abs(pos.y() - hp.y()) <= hw / 2 + 2)

    def hoverMoveEvent(self, event):
        hovered = self.pin_remark_table_at(event.pos())
        if hovered != self._table_hovered:
            self._table_hovered = hovered
            self.update()
        if hovered:
            self.setCursor(Qt.CursorShape.SizeFDiagCursor if self._table_handle().contains(event.pos())
                           else Qt.CursorShape.SizeAllCursor)
        elif self.pin_at(event.scenePos(), self.pin_radius + 2):
            self.setCursor(Qt.CursorShape.SizeHorCursor if int(self.element["rotation"] or 0) % 180 == 0
                           else Qt.CursorShape.SizeVerCursor)
        elif self._on_handle(event.pos()):
            rot = int(self.element.get("rotation", 0) or 0) % 180
            self.setCursor(Qt.CursorShape.SizeFDiagCursor if rot == 0
                           else Qt.CursorShape.SizeBDiagCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        if self._table_hovered:
            self._table_hovered = False
            self.update()
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self.pin_remark_table_at(event.pos()):
                if self.scene_ref is not None and not self.scene_ref.read_only:
                    self.scene_ref.select_cross_table(self)
                    if self._table_handle().contains(event.pos()):
                        self._table_resize = self.pin_remark_table()[0].bottomRight() - event.pos()
                    else:
                        origin = QPointF(*(self.element.get("pin_remark_table_offset") or (0, 0)))
                        self._table_drag = origin - event.pos()
                event.accept()
                return
            hit = self.pin_at(event.scenePos(), self.pin_radius + 2)
            if hit is not None:
                key = hit["key"]
                scene = self.scene_ref
                if scene is not None and not scene.read_only:
                    locked = self.element.get("locked") or any(
                        wire.wire.get("locked") for wire in
                        scene._device_wires(self.element["uid"], pin_key=key))
                    index = int(key[1:]) - 1
                    inverse = self._local_transform().inverted()[0]
                    origin = inverse.map(event.pos()).x()
                    positions = self.point_local_positions()
                    occupied = [positions[i].x() for i in self._visible_pin_indices(len(positions))
                                if i != index]
                    self._pin_drag = (index, origin, positions[index].x(), self._saved_pin_x(),
                                      inverse, occupied, None if locked else {})
                    self._pin_drag_cursor = (positions[index].x(), 0)
                    if locked:
                        scene._device_lock_hint = (hit["pos"], i18n.tr("元件或所接导线的位置已锁定"))
                        scene.update()
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton and self._on_handle(event.pos()):
            self._resizing = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._table_drag is not None:
            offset = event.pos() + self._table_drag
            self.prepareGeometryChange()
            self.element["pin_remark_table_offset"] = list(offset.toTuple())
            self.scene_ref.mark_dirty()
            self.update()
            event.accept()
            return
        if self._table_resize is not None:
            top_left = self.pin_remark_table()[0].topLeft()
            extent = event.pos() + self._table_resize - top_left
            size = [max(100, min(1200, round(extent.x()))), max(0, round(extent.y()))]
            self.prepareGeometryChange()
            self.element["pin_remark_table_size"] = size
            self.scene_ref.mark_dirty()
            self.update()
            event.accept()
            return
        if self._pin_drag is not None:
            index, origin, start, saved, inverse, occupied, paths = self._pin_drag
            if paths is None:
                event.accept()
                return
            points = self.point_local_positions()
            desired = start + inverse.map(event.pos()).x() - origin
            world = self.mapToScene(self._map_local(QPointF(desired, points[index].y())))
            # 半格时总取同一侧，避免 round 的偶数舍入让相邻半格跳过中间网格。
            snapped = QPointF(math.floor(world.x() / GRID + 0.5) * GRID,
                              math.floor(world.y() / GRID + 0.5) * GRID)
            target = round(inverse.map(self.mapFromScene(snapped)).x(), 1)
            current = [p.x() for p in points]
            previous, direction = self._pin_drag_cursor
            if target != previous:
                direction = 1 if target > previous else -1
                self._pin_drag_cursor = (target, direction)
            # 越过占用格后，鼠标可能还在点位后方。继续向前拖时不反向跳回。
            x = (self._next_pin_grid_x(current[index], target, occupied)
                 if (target - current[index]) * direction > 0 else None)
            if x is not None and x != current[index]:
                self.prepareGeometryChange()
                current[index] = x
                if saved is None and x == start:
                    self.element.pop("pin_x", None)
                else:
                    self.element["pin_x"] = current
                self.scene_ref._device_moved(self.element["uid"], drag_paths=paths,
                                             pin_key=f"P{index + 1}")
                self.scene_ref._pin_conn_cache = None
                self.scene_ref.invalidate_wire_crossings()
                self.scene_ref.mark_dirty()
                self.update()
            pin = self.pin_scene_pos(f"P{index + 1}")
            self.scene_ref._show_cross_block_pin_guide(self, pin[0])
            event.accept()
            return
        if self._resizing:
            # 反变换回块内未旋转坐标系：旋转/镜像后手柄位置会变，直接读场景位移会弄反轴向
            inv = self._local_transform().inverted()[0]
            lp = inv.map(event.scenePos() - self.scenePos())
            new_w = max(self.min_width(), round(abs(lp.x()) * 2 / GRID) * GRID)
            new_h = max(30.0, round(abs(lp.y()) * 2 / GRID) * GRID)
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

    def _pin_x_is_free(self, x, occupied):
        clearance = 2 * self.pin_radius
        return all(abs(x - other) >= clearance for other in occupied)

    def _next_pin_grid_x(self, current, target, occupied):
        """普通移动走一格；越过连续占用格时落到第一个空格。"""
        delta = round(target - current, 6)
        if delta == 0:
            return None
        remaining_steps = max(0, math.ceil(abs(delta) / GRID) - 1)
        x = target - math.copysign(remaining_steps * GRID, delta)
        step = math.copysign(GRID, delta)
        limit = self.w / 2 - self.pin_radius
        while -limit <= x <= limit:
            if self._pin_x_is_free(x, occupied):
                return x
            x += step
        return None

    def mouseReleaseEvent(self, event):
        if self._table_resize is not None or self._table_drag is not None:
            self._table_resize = None
            self._table_drag = None
            self.update()
            event.accept()
            return
        if self._pin_drag is not None:
            self._pin_drag = None
            self._pin_drag_cursor = None
            self.scene_ref._show_drag_pin_guides(None, None, QPointF())
            event.accept()
            return
        if self._resizing:
            self._resizing = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _scene_half_extents(self):
        """块在图框内占用的半宽/半高：旋转 90°/270° 时横纵互换。"""
        if int(self.element.get("rotation", 0) or 0) % 180 == 90:
            return self.h / 2, self.w / 2
        return self.w / 2, self.h / 2

    def _clamp_to_frame(self, value):
        """让 P1 吸附图纸网格，同时让整个跨接块留在图框内。"""
        anchor = self._map_local(self.point_local_positions()[0])
        scene = self.scene_ref
        inner = scene.frame_inner if scene else None
        snapped = QPointF(round((value.x() + anchor.x()) / GRID) * GRID,
                          round((value.y() + anchor.y()) / GRID) * GRID)
        if inner is None:
            return snapped - anchor
        hw, hh = self._scene_half_extents()
        bounds = inner.adjusted(hw + 4, hh + 4, -hw - 4, -hh - 4).translated(anchor)

        def clamp_grid(coordinate, low, high):
            first = math.ceil(low / GRID) * GRID
            last = math.floor(high / GRID) * GRID
            if first <= last:
                return max(first, min(coordinate, last))
            return max(low, min(coordinate, high))

        return QPointF(clamp_grid(snapped.x(), bounds.left(), bounds.right()),
                       clamp_grid(snapped.y(), bounds.top(), bounds.bottom())) - anchor

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.w, self.h
        rect = QRectF(-w / 2, -h / 2, w, h)
        bgc = QColor(self.element.get("bg_color") or self.DEFAULT_BG)
        brush = (QBrush(INK(bgc)) if bgc.isValid() and bgc.alpha() > 0
                 else QBrush(Qt.BrushStyle.NoBrush))
        custom_border = self.element.get("border_color")
        border = INK(custom_border) if custom_border else QColor(theme.cross_icon_accent())
        text_col = INK(self.element.get("text_color") or self.DEFAULT_INK)
        scene = self.scene_ref or self.scene()
        connected = set()
        if scene is not None and hasattr(scene, "connected_pin_refs"):
            try:
                connected = scene.connected_pin_refs()
            except Exception:
                connected = set()
        uid = self.element.get("uid")
        hidden = self.hidden_pins()
        radius = self.pin_radius
        dot_unconn = self.pin_color_unconnected()
        dot_conn = self.pin_color_connected()

        # ---- 形状部分：随 rotation / mirror 变换（方框、点位、手柄、选中框） ----
        painter.save()
        painter.setTransform(self._local_transform(), True)
        painter.setPen(QPen(border, 1.8, Qt.PenStyle.DashLine))
        painter.setBrush(brush)
        painter.drawRect(rect)
        for i, pt in enumerate(self.point_local_positions()):
            key = f"P{i + 1}"
            if key in hidden:
                continue
            is_conn = (uid, key) in connected
            dot_color = dot_conn if is_conn else dot_unconn
            painter.setBrush(QBrush(dot_color))
            painter.setPen(QPen(dot_color.darker(140), 1.2))
            painter.drawEllipse(pt, radius, radius)
        # 右下角调整大小手柄
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(QBrush(INK("#b39ddb")))
        painter.drawRect(QRectF(w / 2 - self.HANDLE, h / 2 - self.HANDLE,
                                self.HANDLE, self.HANDLE))
        painter.restore()

        # 文字锚点随跨接块变换，字形保持正向。
        if not self._hide_all_text and self.show_name():
            painter.setFont(self._label_font(name=True))
            painter.setPen(QPen(text_col))
            painter.drawText(self.name_rect(),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                             drawing_languages.display(self.scene_ref, "schematic", self.block_name))
        painter.setFont(self._label_font())
        for i in range(len(self.point_local_positions())):
            key = f"P{i + 1}"
            if self._hide_labels or self._hide_all_text or key in hidden:
                continue
            text = self.label_text(i)
            if not text:
                continue
            painter.setPen(QPen(text_col))
            painter.drawText(self.label_rect(i),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                             text)
        # 点位数小标注（位置可调；文字内容可自定义/删除）
        spec = self.spec_text()
        if not self._hide_all_text and spec:
            painter.setPen(QPen(text_col))
            painter.drawText(self.spec_rect(),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             drawing_languages.display(self.scene_ref, "schematic", spec))

        if not self._hide_all_text and self.element.get("show_pin_remarks"):
            table, cells = self.pin_remark_table()
            ink = QColor("#ffffff" if DARK_CANVAS else "#000000")
            painter.setPen(QPen(ink, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for cell, text, font, flags in cells:
                painter.drawRect(cell)
                painter.setFont(font)
                painter.drawText(cell.adjusted(4, 2, -4, -2), flags, text)
            if self._table_hovered or self._table_resize is not None:
                painter.drawRect(self._table_handle())
            if scene is not None and scene.selected_cross_table is self:
                painter.setPen(QPen(INK("#1565c0"), 1.4, Qt.PenStyle.DashLine))
                painter.drawRect(table.adjusted(-2, -2, 2, 2))

        # 选中框最后画，保持最上层
        if self.isSelected():
            painter.save()
            painter.setTransform(self._local_transform(), True)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(INK("#1565c0"), 1.8, Qt.PenStyle.DashLine))
            painter.drawRect(rect.adjusted(-5, -5, 5, 5))
            painter.restore()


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
        self.element.setdefault("text", "备注")
        self.setPlainText(drawing_languages.display(self.scene_ref, "schematic", self.element["text"]))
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
        self.setFont(apply_text_format(f, self.element))
        self.setDefaultTextColor(INK(self.element.get("color") or "#212121"))
        self.setRotation(float(self.element.get("rotation") or 0.0))
        self._sync_text_width()

    def _sync_text_width(self):
        """固定文档排版宽度，避免同一份 QTextDocument 被多个视图按不同
        绘制设备重算理想宽度（查找窗口与主视图共享 scene，表现为切页后
        文字被轻微重排）。宽度取文档的真实理想宽度，并关闭自动折行；
        多行仍按原有换行显示。倾斜 / 粗体字体的字形度量只要有一点差异，
        也不会再把行末最后一个字挤到下一行。
        """
        doc = self.document()
        doc.setDocumentMargin(2)
        option = doc.defaultTextOption()
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        doc.setDefaultTextOption(option)
        # idealWidth() 已包含文档边距，且使用与文字排版相同的字形度量。
        # 额外留 1px 仅用于吸收绘制时的亚像素取整。
        self.setTextWidth(max(1.0, doc.idealWidth() + 1.0))

    def paint(self, painter, option, widget=None):
        color = INK(self.element.get("color") or "#212121")
        if color != self.defaultTextColor():
            self.setDefaultTextColor(color)
        super().paint(painter, option, widget)

    def set_text(self, text):
        self.element["text"] = str(text)
        self.refresh_drawing_text()

    def refresh_drawing_text(self):
        self.setPlainText(drawing_languages.display(self.scene_ref, "schematic", self.element["text"]))
        self._sync_text_width()
        self.update()

    def set_style(self, font="", color="", size=None, rotation=None, *, formatting=None):
        """设置字体/颜色/大小/旋转并写回 element（空字符串表示不变）。"""
        if font:
            self.element["font"] = str(font)
        if color:
            self.element["color"] = str(color)
        if size is not None:
            self.element["size"] = float(size)
        if rotation is not None:
            self.element["rotation"] = float(rotation) % 360.0
        if formatting is not None:
            self.element.update(text_format(formatting))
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

    element: {type:"shape", kind:"rect"|"ellipse"|"arrow", x, y, w, h,
              line_color, fill_color, line_type, line_width,
              from_x, from_y, head_size}   # from_* / head_size 仅箭头使用
    空 fill_color 表示不填充（只画轮廓）。选中后右下角手柄可拖拽调大小，
    双击设置填充（箭头设置大小/颜色/线型）。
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
        if str(element.get("kind")) == "arrow":
            element.setdefault("from_x", 0)
            element.setdefault("from_y", 0)
            element.setdefault("head_size", 10.0)
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setZValue(-1.0)
        self.setAcceptHoverEvents(True)
        self._resizing = False
        self._resize_base = None   # Shift 等比缩放的初始宽高
        self._resize_scene0 = None # 按下时的场景坐标（西/北边拖动时定位用）
        self._resize_key = None    # 当前拖动的缩放手柄
        self.setPos(float(element.get("x", 0) or 0), float(element.get("y", 0) or 0))
        self.setToolTip(i18n.tr("图形：拖动移动，四角/四边手柄调大小，双击设置属性，Delete 删除")
                        if self.kind != "arrow"
                        else i18n.tr("箭头：拖动移动，右下角手柄调大小，双击设置颜色/大小/线型，Delete 删除"))

    @property
    def kind(self):
        return str(self.element.get("kind") or "rect")

    def _rect(self):
        try:
            w = float(self.element.get("w") or 0)
            h = float(self.element.get("h") or 0)
        except (TypeError, ValueError):
            w, h = 4.0, 4.0
        if self.kind == "arrow":
            # 箭头是线状图元：允许宽或高为 0（纯水平 / 纯竖直箭头）
            return QRectF(0.0, 0.0, max(0.0, w), max(0.0, h))
        return QRectF(0.0, 0.0, max(4.0, w), max(4.0, h))

    def _head_size(self):
        try:
            return max(3.0, min(80.0, float(self.element.get("head_size") or 10.0)))
        except (TypeError, ValueError):
            return 10.0

    def _arrow_points(self):
        """箭头起点 / 终点（相对 item 本地坐标）：由包围盒与 from_x/from_y 决定方向。"""
        r = self._rect()
        fx = 0.0 if str(self.element.get("from_x", 0)) in ("0", "0.0") else 1.0
        fy = 0.0 if str(self.element.get("from_y", 0)) in ("0", "0.0") else 1.0
        start = QPointF(fx * r.width(), fy * r.height())
        end = QPointF((1.0 - fx) * r.width(), (1.0 - fy) * r.height())
        return start, end

    def _arrow_path(self):
        start, end = self._arrow_points()
        path = QPainterPath(start)
        path.lineTo(end)
        return path

    def _line_width(self):
        try:
            return float(self.element.get("line_width") or 1.6)
        except (TypeError, ValueError):
            return 1.6

    def boundingRect(self):
        # 四周统一外扩到能完整覆盖缩放手柄，避免手柄贴在边界外时点击落空
        if self.kind == "arrow":
            m = self._line_width() + self._head_size() + 3.0 + self.HANDLE
            return self._rect().adjusted(-m, -m, m, m)
        m = 2.0 + self._line_width() + self.HANDLE
        return self._rect().adjusted(-m, -m, m, m)

    def shape(self):
        """点击命中区域：图形本体 + 选中后的缩放手柄。

        手柄位于图形路径之外（椭圆四角尤其明显），如果不并入 shape()，
        点击手柄会被判定为点中空白画布，从而清空选中、无法缩放。
        """
        outline = QPainterPath()
        if self.kind == "arrow":
            outline = self._arrow_path()
        elif self.kind == "ellipse":
            outline.addEllipse(self._rect())
        else:
            outline.addRect(self._rect())

        if self.kind == "arrow" or not self._has_fill():
            stroker = QPainterPathStroker()
            stroker.setWidth(max(6.0, self._line_width() + 6.0))
            path = stroker.createStroke(outline)
        else:
            path = outline
        if self.isSelected():
            handles = QPainterPath()
            half = self.HANDLE / 2.0
            for pt in self._resize_handles().values():
                handles.addRect(QRectF(pt.x() - half, pt.y() - half,
                                       self.HANDLE, self.HANDLE))
            return path.united(handles)
        return path

    def _has_fill(self):
        color = QColor(self.element.get("fill_color") or "")
        return color.isValid() and color.alpha() > 0

    def rotate90(self):
        """绕自身中心顺时针旋转 90°：交换宽高并回算位置（箭头同步换向）。"""
        r = self._rect()
        cx = self.pos().x() + r.width() / 2.0
        cy = self.pos().y() + r.height() / 2.0
        ow, oh = r.width(), r.height()
        self.prepareGeometryChange()
        self.element["w"], self.element["h"] = oh, ow
        self.element["x"] = cx - oh / 2.0
        self.element["y"] = cy - ow / 2.0
        if self.kind == "arrow":
            fx = 0 if str(self.element.get("from_x", 0)) in ("0", "0.0") else 1
            fy = 0 if str(self.element.get("from_y", 0)) in ("0", "0.0") else 1
            self.element["from_x"] = fy
            self.element["from_y"] = 1 - fx
        self.setPos(float(self.element["x"]), float(self.element["y"]))
        self.update()

    def mirror(self, horizontal=True):
        """镜像：箭头翻转方向；矩形/椭圆记录镜像标记（几何对称时外观不变）。"""
        if self.kind == "arrow":
            key = "from_x" if horizontal else "from_y"
            cur = 0 if str(self.element.get(key, 0)) in ("0", "0.0") else 1
            self.element[key] = 1 - cur
        else:
            key = "mirror_x" if horizontal else "mirror_y"
            self.element[key] = not bool(self.element.get(key))
        self.update()

    def _ink(self, color):
        return getattr(self.scene_ref, "shape_ink", INK)(color)

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self._rect()
        width = self._line_width()
        pen = QPen(self._ink(self.element.get("line_color") or "#212121"), width)
        apply_line_style(pen, self.element.get("line_type") or "solid", self.element.get("line_spacing"))
        painter.setPen(pen)
        fill = QBrush(self._ink(self.element["fill_color"])) if self._has_fill() else Qt.BrushStyle.NoBrush
        painter.setBrush(fill)
        if self.kind == "arrow":
            self._paint_arrow(painter, pen)
        elif self.kind == "ellipse":
            painter.drawEllipse(r)
        else:
            painter.drawRect(r)
        if self.isSelected() and not getattr(self.scene_ref, "export_mode", False):
            # 选中提示 + 缩放手柄（矩形/椭圆四角四边，箭头仅右下角）
            painter.setPen(QPen(QColor("#1e88e5"), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(r.adjusted(-2, -2, 2, 2))
            painter.setPen(QPen(QColor("#1e88e5"), 1))
            painter.setBrush(QBrush(QColor("#1e88e5")))
            for pt in self._resize_handles().values():
                painter.drawRect(QRectF(pt.x() - self.HANDLE / 2,
                                        pt.y() - self.HANDLE / 2,
                                        self.HANDLE, self.HANDLE))

    def _paint_arrow(self, painter, pen):
        """画直线箭身 + 实心箭头（箭头尖在终点）。"""
        start, end = self._arrow_points()
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(start, end)
        length = math.hypot(end.x() - start.x(), end.y() - start.y())
        if length < 1.0:
            return
        head = min(self._head_size(), max(4.0, length * 0.9))
        ang = math.atan2(end.y() - start.y(), end.x() - start.x())
        spread = 0.42
        p1 = QPointF(end.x() - math.cos(ang - spread) * head,
                     end.y() - math.sin(ang - spread) * head)
        p2 = QPointF(end.x() - math.cos(ang + spread) * head,
                     end.y() - math.sin(ang + spread) * head)
        head_path = QPainterPath()
        head_path.moveTo(end)
        head_path.lineTo(p1)
        head_path.lineTo(p2)
        head_path.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(self._ink(self.element.get("line_color") or "#212121")))
        painter.drawPath(head_path)

    def _resize_handles(self):
        """缩放手柄位置（本地坐标）：矩形/椭圆 8 个，箭头仅右下角。"""
        r = self._rect()
        if self.kind == "arrow":
            return {"se": QPointF(r.right(), r.bottom())}
        cx, cy = r.center().x(), r.center().y()
        return {
            "nw": QPointF(r.left(), r.top()), "n": QPointF(cx, r.top()),
            "ne": QPointF(r.right(), r.top()), "e": QPointF(r.right(), cy),
            "se": QPointF(r.right(), r.bottom()), "s": QPointF(cx, r.bottom()),
            "sw": QPointF(r.left(), r.bottom()), "w": QPointF(r.left(), cy),
        }

    def _handle_at(self, pos):
        """返回命中的手柄 key（n/e/s/w/ne/nw/se/sw），未命中返回 None。"""
        half = self.HANDLE / 2.0 + 1.0
        for key, pt in self._resize_handles().items():
            if abs(pos.x() - pt.x()) <= half and abs(pos.y() - pt.y()) <= half:
                return key
        return None

    def _handle_cursor(self, key):
        if key in ("nw", "se"):
            return Qt.CursorShape.SizeFDiagCursor
        if key in ("ne", "sw"):
            return Qt.CursorShape.SizeBDiagCursor
        if key in ("n", "s"):
            return Qt.CursorShape.SizeVerCursor
        if key in ("e", "w"):
            return Qt.CursorShape.SizeHorCursor
        return Qt.CursorShape.ArrowCursor

    def hoverMoveEvent(self, event):
        key = self._handle_at(event.pos())
        self.setCursor(self._handle_cursor(key) if key else Qt.CursorShape.ArrowCursor)
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        key = (self._handle_at(event.pos())
               if event.button() == Qt.MouseButton.LeftButton and self.isSelected()
               else None)
        if key:
            self._resizing = True
            self._resize_key = key
            self._resize_base = (self.pos().x(), self.pos().y(),
                                 max(GRID, float(self.element.get("w") or GRID)),
                                 max(GRID, float(self.element.get("h") or GRID)))
            self._resize_scene0 = QPointF(event.scenePos())
            event.accept()
            return
        super().mousePressEvent(event)

    def _resized_geometry(self, key, base, dx, dy, keep_ratio=False):
        """按手柄方向把位移换算成新的 (x, y, w, h)，坐标与尺寸对齐 GRID。"""
        gx, gy, bw, bh = base
        left, top = gx, gy
        right, bottom = gx + bw, gy + bh
        if "w" in key:
            left = min(gx + round(dx / GRID) * GRID, right - GRID)
        if "e" in key:
            right = max(gx + bw + round(dx / GRID) * GRID, left + GRID)
        if "n" in key:
            top = min(gy + round(dy / GRID) * GRID, bottom - GRID)
        if "s" in key:
            bottom = max(gy + bh + round(dy / GRID) * GRID, top + GRID)
        w, h = max(GRID, right - left), max(GRID, bottom - top)
        if keep_ratio and key in ("nw", "ne", "sw", "se") and bw > 0 and bh > 0:
            aspect = bw / bh
            if w / h > aspect:
                h = w / aspect
            else:
                w = h * aspect
            w = max(GRID, round(w / GRID) * GRID)
            h = max(GRID, round(h / GRID) * GRID)
            if "w" in key:
                left = right - w
            else:
                right = left + w
            if "n" in key:
                top = bottom - h
            else:
                bottom = top + h
        return left, top, max(GRID, right - left), max(GRID, bottom - top)

    def mouseMoveEvent(self, event):
        if self._resizing:
            if self.kind == "arrow":
                # 箭头是线状图元：保持原右下角手柄逻辑（本地坐标改宽高）
                lp = self.mapFromScene(event.scenePos())
                w = max(GRID, round(lp.x() / GRID) * GRID)
                h = max(GRID, round(lp.y() / GRID) * GRID)
                if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                        and self._resize_base is not None):
                    bw, bh = self._resize_base[2], self._resize_base[3]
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
            base = self._resize_base
            delta = event.scenePos() - self._resize_scene0
            nx, ny, nw, nh = self._resized_geometry(
                self._resize_key, base, delta.x(), delta.y(),
                bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            if (nx, ny) != (self.pos().x(), self.pos().y()):
                self.prepareGeometryChange()
                self.setPos(nx, ny)      # itemChange 同步 element x/y
            if nw != self.element.get("w") or nh != self.element.get("h"):
                self.prepareGeometryChange()
                self.element["w"] = nw
                self.element["h"] = nh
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
            self._resize_scene0 = None
            self._resize_key = None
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
        if self.kind != "arrow":
            event.accept()
            return
        if (self.scene_ref is not None
                and getattr(self.scene_ref, "shape_context", None) is not None):
            self.scene_ref.shape_context.emit(self, event.screenPos())
            event.accept()
            return
        super().contextMenuEvent(event)

    def set_line_type(self, line_type):
        self.element["line_type"] = line_type
        self.update()

    def set_line_color(self, color):
        """切换矩形/椭圆/箭头的轮廓颜色（选中图形时由工具栏颜色按钮调用）。"""
        color = str(color or "").strip()
        if not color:
            return
        self.element["line_color"] = color
        if self.scene_ref is not None:
            self.scene_ref.mark_dirty()
        self.update()

    def set_fill_color(self, color):
        self.prepareGeometryChange()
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
        """按当前宽高重新缩放图片（始终基于原图，避免反复缩放失真）。

        先按 element 中的 rotation / mirror_* 变换原图，再缩放到当前宽高，
        保证旋转 90° 后宽高互换、镜像方向持久生效。
        """
        r = self._rect()
        if self._orig_pm.isNull():
            self._pm = QPixmap()
            return
        pm = QPixmap(self._orig_pm)
        try:
            rot = int(self.element.get("rotation") or 0) % 360
        except (TypeError, ValueError):
            rot = 0
        if rot:
            pm = pm.transformed(QTransform().rotate(rot),
                                Qt.TransformationMode.SmoothTransformation)
        if self.element.get("mirror_x") or self.element.get("mirror_y"):
            pm = pm.transformed(QTransform().scale(
                -1 if self.element.get("mirror_x") else 1,
                -1 if self.element.get("mirror_y") else 1),
                Qt.TransformationMode.SmoothTransformation)
        self._pm = pm.scaled(int(round(r.width())), int(round(r.height())),
                             Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)

    def rotate90(self):
        """绕自身中心顺时针旋转 90°：交换宽高、保持中心并持久化 rotation。"""
        r = self._rect()
        cx, cy = self.pos().x() + r.width() / 2.0, self.pos().y() + r.height() / 2.0
        ow, oh = r.width(), r.height()
        self.prepareGeometryChange()
        try:
            rot = int(self.element.get("rotation") or 0)
        except (TypeError, ValueError):
            rot = 0
        self.element["rotation"] = (rot + 90) % 360
        self.element["w"], self.element["h"] = oh, ow
        self.element["x"] = cx - oh / 2.0
        self.element["y"] = cy - ow / 2.0
        self.setPos(float(self.element["x"]), float(self.element["y"]))
        self._rescale()
        self.update()

    def mirror(self, horizontal=True):
        """镜像图片：切换 mirror_x / mirror_y 并重绘。"""
        key = "mirror_x" if horizontal else "mirror_y"
        self.element[key] = not bool(self.element.get(key))
        self._rescale()
        self.update()

    def boundingRect(self):
        return self._rect().adjusted(-1.0, -1.0, self.HANDLE + 1.0, self.HANDLE + 1.0)

    def paint(self, painter, option, widget=None):
        r = self._rect()
        if not self._pm.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(r, self._pm, QRectF(self._pm.rect()))
        if self.isSelected() and not getattr(self.scene_ref, "export_mode", False):
            painter.setPen(QPen(QColor("#1e88e5"), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(r.adjusted(-1, -1, 1, 1))
            painter.setPen(QPen(QColor("#1e88e5"), 1))
            painter.setBrush(QBrush(QColor("#1e88e5")))
            painter.drawRect(QRectF(r.right() - self.HANDLE / 2, r.bottom() - self.HANDLE / 2,
                                    self.HANDLE, self.HANDLE))

    def _handle_at(self, pos):
        r = self._rect()
        half = self.HANDLE / 2.0 + 2.0
        return (abs(pos.x() - r.right()) <= half
                and abs(pos.y() - r.bottom()) <= half)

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


XREF_NOTE_COLORS = {"text": "#1565c0", "border": "#1565c0", "bg": "#00ffffff"}


def xref_note_style(overrides=None):
    """交叉引用说明样式，兼容添加独立样式之前的全局配置。"""
    settings = QSettings()
    overrides = overrides if isinstance(overrides, dict) else {}
    try:
        size = float(overrides.get("size", settings.value("schematic/xref_font_size", 8.0)) or 8.0)
    except (TypeError, ValueError):
        size = 8.0
    colors = {}
    for key, default in XREF_NOTE_COLORS.items():
        value = overrides.get(key, settings.value(f"schematic/xref_{key}_color", default))
        color = QColor(str(value or default))
        colors[key] = color if color.isValid() else QColor(default)
    return {
        "family": str(overrides.get("family", settings.value("schematic/xref_font_family", "")) or ""),
        "size": max(5.0, min(48.0, size)),
        **text_format(overrides),
        **colors,
    }


class CrossRefNoteItem(QGraphicsItem):
    """元件交叉引用说明框：每条引用一个独立框，可拖动、可缩放，双击可跳转到引用目标。

    数据存在宿主 DeviceItem 的 element 中：
      xref_notes = [{"ref_uid", "label", "text", "x", "y", "w", "h", "style"}, ...]
      xref_note / xref_note_x / xref_note_y（旧单框字段，向后兼容）
    元件删除则对应说明框移除；元件移动时按原相对偏移跟随。
    """

    PAD_X = 6.0
    PAD_Y = 4.0
    MIN_W = 60.0
    MIN_H = 28.0
    EDGE = 7.0     # 边角拖动热区宽度

    # 说明框中心到宿主元件中心的最大距离（px，与标注共用 label_max_dist 设置）
    @classmethod
    def max_dist(cls):
        try:
            from . import harness_config
            return float(harness_config.num("label_max_dist"))
        except Exception:
            return 160.0

    def __init__(self, owner_uid, ref_uid, label, text, pos, scene_ref=None, note=None):
        super().__init__()
        self.owner_uid = owner_uid
        self.ref_uid = ref_uid
        self.label = str(label or "")
        self.scene_ref = scene_ref
        self._text = str(text or "")
        self._displayed_text = drawing_languages.display(scene_ref, "schematic", self._text)
        self._note = note if isinstance(note, dict) else {}
        self._style = xref_note_style(self._note.get("style"))
        try:
            self._w = float(self._note.get("w", 0) or 0)
            self._h = float(self._note.get("h", 0) or 0)
        except (TypeError, ValueError):
            self._w = self._h = 0.0
        self._resize_edges = set()
        self._resize_start = None
        self._restoring = True
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.setZValue(1.5)
        self.setPos(pos)
        self._restoring = False

    def set_text(self, text):
        self._text = str(text or "")
        self.refresh_drawing_text()

    def refresh_drawing_text(self):
        text = drawing_languages.display(self.scene_ref, "schematic", self._text)
        if text == self._displayed_text:
            return
        self.prepareGeometryChange()
        self._displayed_text = text
        self.update()

    def display_text(self):
        return self._displayed_text

    def _font(self):
        st = self._style
        f = QFont()
        if st["family"]:
            f.setFamily(st["family"])
        f.setPointSizeF(st["size"])
        return apply_text_format(f, st)

    def _inner_width(self):
        return max(20.0, self._width() - self.PAD_X * 2)

    def _natural_width(self):
        fm = QFontMetricsF(self._font())
        lines = self.display_text().split("\n") or [""]
        return max((fm.horizontalAdvance(line) for line in lines), default=0) + self.PAD_X * 2

    def _width(self):
        return self._w if self._w > 0 else self._natural_width()

    def _text_height(self, width=None):
        """按框宽自动换行后的文字高度（不含内边距）。"""
        inner = self._inner_width() if width is None else max(20.0, width - self.PAD_X * 2)
        return QFontMetricsF(self._font()).boundingRect(
            QRectF(0, 0, inner, 100000.0), int(Qt.TextFlag.TextWordWrap),
            self.display_text()).height()

    def _height(self):
        auto_h = self._text_height() + self.PAD_Y * 2
        return max(auto_h, self._h if self._h > 0 else 0.0)

    def boundingRect(self):
        return QRectF(0, 0, self._width(), self._height())

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        st = self._style
        rect = self.boundingRect()
        painter.setPen(QPen(st["border"], 1.0, Qt.PenStyle.DashLine))
        painter.setBrush(QBrush(st["bg"]))
        painter.drawRoundedRect(rect, 3, 3)
        if self.isSelected():
            painter.setPen(QPen(QColor("#e65100"), 1.0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 3, 3)
        painter.setPen(QPen(st["text"]))
        painter.setFont(self._font())
        painter.drawText(rect.adjusted(self.PAD_X, self.PAD_Y,
                                       -self.PAD_X, -self.PAD_Y),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
                         | Qt.TextFlag.TextWordWrap,
                         self.display_text())

    def _resize_edges_at(self, pos):
        """命中框边/角时返回 {'l','r','t','b'} 子集，否则空集。"""
        br = self.boundingRect()
        e = set()
        if pos.x() <= self.EDGE:
            e.add("l")
        elif pos.x() >= br.width() - self.EDGE:
            e.add("r")
        if pos.y() <= self.EDGE:
            e.add("t")
        elif pos.y() >= br.height() - self.EDGE:
            e.add("b")
        return e

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.scene() is not None:
            edges = self._resize_edges_at(event.pos())
            if edges:
                self._resize_edges = edges
                self._resize_start = (event.scenePos(), QPointF(self.pos()),
                                      self._width(), self._height())
                self.setSelected(True)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resize_edges and self._resize_start is not None:
            sp = event.scenePos()
            start_sp, start_pos, start_w, start_h = self._resize_start
            dx, dy = sp.x() - start_sp.x(), sp.y() - start_sp.y()
            w, h, x, y = start_w, start_h, start_pos.x(), start_pos.y()
            if "r" in self._resize_edges:
                w = max(self.MIN_W, start_w + dx)
            if "l" in self._resize_edges:
                w = max(self.MIN_W, start_w - dx)
                x = start_pos.x() + (start_w - w)
            if "b" in self._resize_edges:
                h = max(self.MIN_H, start_h + dy)
            if "t" in self._resize_edges:
                h = max(self.MIN_H, start_h - dy)
                y = start_pos.y() + (start_h - h)
            self.prepareGeometryChange()
            self._w, self._h = w, h
            self._restoring = True
            self.setPos(QPointF(x, y))
            self._restoring = False
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def hoverMoveEvent(self, event):
        e = self._resize_edges_at(event.pos())
        if ("l" in e and "t" in e) or ("r" in e and "b" in e):
            self.setCursor(QCursor(Qt.CursorShape.SizeFDiagCursor))
        elif ("r" in e and "t" in e) or ("l" in e and "b" in e):
            self.setCursor(QCursor(Qt.CursorShape.SizeBDiagCursor))
        elif "l" in e or "r" in e:
            self.setCursor(QCursor(Qt.CursorShape.SizeHorCursor))
        elif "t" in e or "b" in e:
            self.setCursor(QCursor(Qt.CursorShape.SizeVerCursor))
        else:
            self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        super().hoverMoveEvent(event)

    def _owner_item(self):
        if self.scene_ref is None:
            return None
        return self.scene_ref.find_device_item(self.owner_uid)

    def _clamp_to_owner(self, value):
        """说明框中心到宿主元件中心的距离不超过 max_dist（等比夹住）。"""
        owner = self._owner_item()
        if owner is None:
            return value
        anchor = owner.pos()
        br = self.boundingRect()
        center = QPointF(value.x() + br.width() / 2, value.y() + br.height() / 2)
        dx, dy = center.x() - anchor.x(), center.y() - anchor.y()
        dist = math.hypot(dx, dy)
        md = self.max_dist()
        if dist > md > 0:
            scale = md / dist
            center = QPointF(anchor.x() + dx * scale, anchor.y() + dy * scale)
        return QPointF(center.x() - br.width() / 2, center.y() - br.height() / 2)

    def write_position(self):
        """把当前拖动位置（场景坐标）写回说明条目；兼容旧单框字段。"""
        owner = self._owner_item()
        if owner is None:
            return
        el = owner.element
        if isinstance(el.get("xref_notes"), list) and el["xref_notes"]:
            for note in el["xref_notes"]:
                if note.get("ref_uid") == self.ref_uid:
                    note["x"] = self.pos().x()
                    note["y"] = self.pos().y()
                    break
        else:
            # 旧单框字段：直接写回
            el["xref_note_x"] = self.pos().x()
            el["xref_note_y"] = self.pos().y()
        if self.scene_ref is not None:
            self.scene_ref.mark_dirty()

    def write_size(self):
        """把当前手动调整的框宽/框高写回说明条目（重开工程保留尺寸）。"""
        owner = self._owner_item()
        if owner is None:
            return
        el = owner.element
        notes = el.get("xref_notes")
        if isinstance(notes, list) and notes:
            for note in notes:
                if note.get("ref_uid") == self.ref_uid:
                    note["w"] = self._w
                    note["h"] = self._h
                    break
        if self.scene_ref is not None:
            self.scene_ref.mark_dirty()
            self.scene_ref.update()

    def mouseReleaseEvent(self, event):
        if self._resize_edges:
            self._resize_edges = set()
            self._resize_start = None
            self.write_size()
            self.write_position()      # 拖左边/上边时位置也会变，一并持久化
            event.accept()
            return
        super().mouseReleaseEvent(event)
        if not self._restoring:
            self.write_position()

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            # 只有用户拖动时吸附网格并限距；加载/跟随保持精确相对偏移。
            if not self._restoring:
                value = self._clamp_to_owner(
                    QPointF(round(value.x() / 5) * 5, round(value.y() / 5) * 5))
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            if not self._restoring:
                self.write_position()
        return super().itemChange(change, value)

    def contextMenuEvent(self, event):
        if self.scene_ref is not None:
            self.scene_ref.xref_note_menu.emit(self.owner_uid, self.ref_uid,
                                               event.screenPos())
            event.accept()
            return
        super().contextMenuEvent(event)


class DrawingGraphics:
    def create_shape(self, kind, p1, p2):
        """矩形 / 椭圆 / 箭头模式拖拽结束：按工具栏当前线色/线型/线宽与填充色生成图形。"""
        x = min(p1.x(), p2.x())
        y = min(p1.y(), p2.y())
        w = abs(p2.x() - p1.x())
        h = abs(p2.y() - p1.y())
        kind = "arrow" if kind == "arrow" else ("rect" if kind == "rect" else "ellipse")
        if kind == "arrow":
            # 箭头允许纯水平 / 纯竖直：只要求长度够，避免误点
            if max(w, h) < GRID:
                return None
        elif w < GRID or h < GRID:      # 太小视为误点，不生成
            return None
        dw = self.default_wire
        el = {"type": "shape", "kind": kind,
              "uid": uuid.uuid4().hex, "x": x, "y": y, "w": w, "h": h,
              "line_color": self.default_shape_color,
              "line_type": dw.get("line_type", "solid"),
              "line_spacing": line_spacing(dw.get("line_spacing")),
              "line_width": dw.get("line_width", 1.6),
              # 填充不放在顶部工具栏：创建后双击 / 右键图形设置填充
              "fill_color": ""}
        if kind == "arrow":
            # 方向 = 拖拽方向：from_x/from_y 记录起点在包围盒的哪个角
            el["from_x"] = 0 if p2.x() >= p1.x() else 1
            el["from_y"] = 0 if p2.y() >= p1.y() else 1
            el["head_size"] = 10.0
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


class SchematicScene(QGraphicsScene, DrawingGraphics):
    page_changed = Signal()
    wire_double_clicked = Signal(object)   # 双击导线 → 打开属性对话框
    cross_ref_clicked = Signal(object, object)  # 跨接模式点击导线 → (wire_item, scene_pos)
    cross_block_edit = Signal(object, bool)  # 跨接块、是否新建
    cross_table_settings_requested = Signal()
    cross_point_edit = Signal(object)      # 双击跨接点标记 → 修改名称/删除
    text_note_edit = Signal(object)        # 新建/双击文字备注 → 打开编辑对话框
    shape_edit = Signal(object)            # 双击矩形/椭圆 → 打开填充设置
    shape_context = Signal(object, object) # 右键箭头 → (图形项, 屏幕坐标)
    image_context = Signal(object, object) # 右键图片素材 → (图片项, 屏幕坐标)
    xref_note_edit = Signal(object)        # 添加交叉引用 → 元件 uid
    xref_note_activate = Signal(object, object)  # 双击说明框 → (元件 uid, 引用目标 uid)
    xref_note_menu = Signal(object, object, object)  # 右键说明框 → (元件 uid, ref_uid, 屏幕坐标)
    device_remark_changed = Signal()
    wire_found = Signal(object)            # 查找模式点击导线 → 在图纸导航中列出全部位置
    wire_annotate_requested = Signal(object, object)  # 线号标注：导线项 + 点击/线标场景坐标
    wire_branch_annotate_requested = Signal(object, object)  # 线号分支标注：导线项 + 点击坐标
    wire_break_requested = Signal(object, object)  # 中断点工具：导线项 + 点击场景坐标
    inline_wire_number_needed = Signal(object, str)
    wire_split_done = Signal(object, object)       # 手动断开完成：(分段列表, 原线号)
    trim_rejected = Signal(str)
    glue_target_chosen = Signal(object, object, object)
    wire_glue_requested = Signal(object)           # 粘合线束工具：点击的导线项
    terminal_point_requested = Signal(object)  # 端子排放置模式点击图纸 → 放置下一个端子点位
    mode_changed = Signal(str)             # 模式切换 → "select" / "place" / "line" / "crossref" / "crossblock" / "find"
    elements_changed = Signal()            # 元件结构变化（放置/删除/撤销）→ 元件列表立即刷新
    divider_double_clicked = Signal(dict)  # 双击柜内/柜外分界线 → 打开编辑对话框
    frame_edit_requested = Signal()        # 双击图框空白处 → 打开图框内容编辑对话框
    device_instance_double_clicked = Signal(object, object)  # 双击插头/点位实例 → (图元, 命中的引脚键)
    instance_highlight_cleared = Signal()  # 点击空白 / Esc → 清除元件列表紫色定位

    def __init__(self, parent=None, db=None):
        super().__init__(parent)
        # PySide 处理选中态时可能改变 Python 图元的所有权。场景显式持有
        # 图元，避免取消选择释放最后一个引用，把仍在图纸上的图元回收。
        self._retained_items = set()
        self.db = db
        self.pending_device = None
        self.pending_part = None
        self.pending_pins = None
        self._loading = False
        # 画布背景图配置（平铺 / 居中 / 拉伸、透明度、模糊、去饱和）
        self._bg_cfg = canvas_background.load("schematic")
        self.page_name = ""
        self.page_id = None           # 当前页面 id（主窗口注入）
        self._glue_choice = None
        self._glue_hover = None
        self.mode = "select"       # "select" / "place" / "line"
        self.selected_cross_table = None
        # 文字工具子模式：normal=普通备注 / xref=交叉引用备注（三工具共享）
        # 画线状态：
        # _line_start: 起点 dict（引脚命中 dict，或 {"pos": QPointF, "free": True}）
        self._line_start = None
        self._line_pts = []        # 中途折点（场景坐标）
        self._line_hover = None    # 当前悬停命中的引脚
        self._line_on_wire = None  # 当前悬停命中的已有导线（点击 = 并线）
        self._line_snap_is_bend = False
        self._line_overlap_blocked = False   # 预览：折返自压/与已有导线同轴重叠
        self._repeat_samples = []
        self._repeat_anchor = None
        self._repeat_pick_pos = None
        self._repeat_source = None
        self._repeat_hover = None
        self._repeat_preview = None
        # 画线时可与任意引脚/点位对齐的虚线辅助线（仅提示，不改变落点/吸附）
        self._wire_align_guide = None     # 横向： (y, x1, x2)
        self._wire_align_guide_v = None   # 竖向： (x, y1, y2)
        self._mouse_pos = QPointF()
        self._terminal_hint = ""
        # 矩形 / 椭圆工具：拖拽起点与当前点（场景坐标），松手生成图形
        self._shape_start = None
        self._shape_end = None
        # 默认导线属性（由顶部工具栏设置，新建导线时沿用）
        self.default_wire = dict(WIRE_DEFAULTS, color=DEFAULT_SCHEMATIC_WIRE_COLOR)
        self.default_shape_color = WIRE_DEFAULTS["color"]
        self.net_ensure = None    # 回调 () -> net_id，由主窗口注入（内部网络分组）
        self.cross_nets_changed = None        # 回调 ()，删除跨接点或跨接块后同步跨接网络
        self.undo_callback = None          # 回调 rec_dict，由主窗口注入，用于 push undo
        # 回调 (part_id, connector_id, pin_id) -> 冲突提示文案/None：由主窗口做跨图纸唯一性校验
        self.placement_guard = None
        # 交叉引用：是否在元件旁显示短标注 / 标注文字提供回调
        self.show_cross_ref_labels = False
        self.cross_ref_provider = None      # 回调(DeviceItem) -> str
        # 选择/绘图模式按下时的页面快照：松开后若内容有变化，整页快照入撤销栈
        # （统一覆盖拖动、旋转、删除、新建图形等所有画图指令）
        self._mouse_snap_before = None
        self._mouse_drag_markers = None
        self._point_group_drag = None
        # 点位颜色 / 查找减淡：由主窗口按设置注入
        self.pin_color_default = "#d32f2f"      # 端子点默认颜色（未连接）
        self.pin_color_connected = "#2e7d32"    # 端子点已连接后的颜色
        self.find_object_dim_opacity = 0.45
        self.find_dim_opacity = 0.3             # 查找时未命中线束透明度（0.3 = 降低 70%）
        self._pin_conn_cache = None             # 已连接点位缓存 {(device_uid, pin_key)}
        self._junction_pick = None              # 选中模式下点中的连接点（供“先选后打断”）
        # 多条柜子分界线
        self.dividers = []        # [{id, cabinet_id, label, y_pct, y}]
        self.divider_color = DEFAULT_DIVIDER_COLOR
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
        # 框选事件处理中 = 只做选中：删除/清理/重建类 API 一律拒绝执行，
        # 防止选中触发的联动槽（交叉引用刷新、辅助接线清理等）误删图元。
        self._select_only_running = False
        # 多选 WireItem 整体平移
        self._last_wire_click = None
        # 手动断开批次：break_junction 期间收集分段，结束后一次性通知主窗口弹窗
        self._split_batch = None
        # 查找模式命中导线的 uid 集合（命中的导线画成绿色，便于辨认）
        self._find_wire_uids = set()
        # 查找模式是否处于“有命中”的变淡状态（非命中导线用半透明描边变淡）
        self._find_active = False
        # 断开导线时查询“该线所属电气网络已有线号”的回调（主窗口注入，
        # 用于跨接点/跨接块把线号带到另一页时也能触发分段重设弹窗）
        self.network_designation_resolver = None
        # crossref 模式：捕捉到的线束末尾（(wire_item, QPointF) 或 None）
        self._xr_snap = None
        # 中断点模式：悬停吸附结果 {"pt": QPointF, "kind": "grid"/"junction", "wire": WireItem|None}
        self._break_snap = None
        # 点位被拦在导线交叉处时的高亮位置（QPointF 或 None）：
        # 前景层画红色虚线圆 + 文字提示，说明“交叉处不能放置点位”
        self._point_cross_hint = None
        # 多引脚插头/整件因“有引脚已接入导线”被锁定拖动时的高亮位置（QPointF 或 None）
        self._device_lock_hint = None
        # 元件拖动松手时会造成导线重叠、已退回原位的高亮位置（QPointF 或 None）
        self._move_reject_hint = None
        # 拖动被拒绝时的高亮位置和原因：
        # 松手或下一次按下时清除。
        self._edge_hint = None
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
        self._thumbnail_rendering = False
        # 移动导线时的重叠警告线段 [(p1, p2)]，画成红色点画线
        self.overlap_preview = []

    def addItem(self, item):
        super().addItem(item)
        self._retained_items.add(item)

    def removeItem(self, item):
        super().removeItem(item)
        self._retained_items.discard(item)

    def clear(self):
        try:
            super().clear()
        finally:
            self._retained_items.clear()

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
                                   ShapeItem, ImageItem, DeviceRemarkItem)):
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
            if self.mode in REPEAT_CONNECT_MODES:
                self.set_mode("select")

    def _track_sel_order(self):
        """记录选择顺序：新选中的追加到末尾，取消选中的移除。"""
        cur = set(self.selectedItems())
        if cur:
            self.select_cross_table(None)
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
        if self._loading and hasattr(self, "_reference_pin_symbols"):
            # 只读整页重建的导线均自带待计算标记，首次绘制前无需逐条重置整页。
            return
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

    def connected_pin_ink(self):
        color = INK(self.pin_color_connected or "#2e7d32")
        return _find_gray(color) if self._find_context_dimmed() else color

    def wire_junction_ink(self, wires, *, dim=False):
        colors = (QColor(wire.wire.get("color") or "#212121") for wire in wires)
        color = INK(min(colors, key=lambda candidate: candidate.rgb()))
        if dim and self._find_context_dimmed():
            color = _with_opacity(_find_gray(color), self.find_dim_opacity)
        return color

    def set_find_highlight(self, wire_uids, branch_uids=(), *, unannotated=False, active=False,
                           focus_uids=None):
        """Apply find highlights and dim the drawing context."""
        self._find_wire_uids = {u for u in (wire_uids or []) if u}
        self._find_focus_uids = None if focus_uids is None else set(focus_uids)
        self._find_branch_uids = set(branch_uids)
        self._find_branch_depths = (dict(branch_uids) if isinstance(branch_uids, dict)
                                    else dict.fromkeys(branch_uids, 1))
        self._find_active = bool(self._find_wire_uids) or unannotated or active
        self._find_unannotated = unannotated
        if self._find_active:
            self.clearSelection()
        for it in self.items():
            if isinstance(it, WireItem):
                it.update()
        self._update_find_context_opacity()

    def _find_context_dimmed(self):
        return not self.pdf_export_mode and self._find_active

    def _update_find_context_opacity(self):
        dim = self._find_context_dimmed()
        if not dim and not getattr(self, "_find_context_was_dimmed", False):
            return
        self._find_context_was_dimmed = dim
        for item in self.items():
            if not isinstance(item, (DeviceItem, TextNoteItem, ShapeItem, ImageItem,
                                     CrossBlockItem, CrossRefNoteItem, CrossRefPointItem)):
                continue
            if dim:
                if not hasattr(item, "_opacity_before_find"):
                    item._opacity_before_find = item.opacity()
                    item.setGraphicsEffect(_FindGrayEffect(self.find_object_dim_opacity))
                effect = item.graphicsEffect()
                effect.dim_opacity = self.find_object_dim_opacity
                effect.update()
            elif hasattr(item, "_opacity_before_find"):
                item.setOpacity(item._opacity_before_find)
                item.setGraphicsEffect(None)
                del item._opacity_before_find
        self.update()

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
                "color": d.get("color") or "",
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

    def set_device_remark(self, item, key, show):
        if self.read_only or item.scene() is not self:
            return
        offsets = dict(remark_offsets(item.element))
        if show == (key in offsets) or (show and not remark_text(item.part, item.device, key)):
            return
        before = self.page_state()
        if show:
            offsets[key] = None
        else:
            offsets.pop(key)
        if offsets:
            item.element[REMARKS] = offsets
        else:
            item.element.pop(REMARKS, None)
        item.refresh_remarks()
        self.push_page_undo(before, "显示备注" if show else "删除备注")
        # 备注只改变图纸文字。用独立信号保存，避免重建元件列表并重算列宽。
        self.device_remark_changed.emit()

    def refresh_remark_ink(self):
        for item in self.items():
            if isinstance(item, DeviceRemarkItem):
                item.refresh_ink(DARK_CANVAS)

    def refresh_device_remarks(self):
        style = remark_style()
        for item in self.items():
            if isinstance(item, DeviceItem) and remark_offsets(item.element):
                item.refresh_remarks(style)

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
        """切换交互模式：select / place / line / crossref / crossblock / find / text / rect / ellipse。

        line = 正交折线（多次点击加折点）。
        """
        self.select_cross_table(None)
        self.mode = mode
        self._glue_choice = None
        self._glue_hover = None
        if mode != "wire_trim":
            self._trim_boundary_uid = None
        if mode != "repeat_connect":
            self._repeat_samples = []
            self._repeat_anchor = None
        self._repeat_pick_pos = None
        self._repeat_source = None
        self._repeat_hover = None
        self._repeat_preview = None
        # 清理画线状态
        self._line_start = None
        self._line_pts = []
        self._line_hover = None
        self._line_on_wire = None
        self._line_snap_is_bend = False
        self._xr_snap = None
        self._wire_align_guide = None
        self._wire_align_guide_v = None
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
        self._break_snap = None
        self._point_cross_hint = None
        self._device_lock_hint = None
        self._move_reject_hint = None
        self._edge_hint = None
        self._align_guide = None
        self._place_align_guide = None
        self._align_guide_v = None
        self._place_align_guide_v = None
        self.update()
        self.mode_changed.emit(mode)

    # ---------- 元件放置与维护 ----------
    def place_device(self, part, device, pos, pins_subset=None, *, from_list=False):
        """pins_subset: list of pin_id 表示本实例只渲染/连线这些引脚；None 表示全部。

        去重：同一个 part_id 在当前图纸只能放一次。已存在时高亮已放实例并返回 None。
        """
        # 网格最小距离：零部件位置一律吸附到网格，不允许随意放置
        # 单引脚实例例外：引脚要精确落在鼠标位置（吸附到导线时可能不是网格点）
        single_pin = pins_subset is not None and len(pins_subset) == 1
        cursor = QPointF(pos)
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
        # 跨图纸唯一性：主窗口注入的校验器会扫描全工程（含本页实时内容）。
        # 命中时直接拦下本次放置，并提示冲突所在的图纸与位置。
        if part_id is not None and self.placement_guard is not None:
            target_pin = new_key[1] if new_key is not None else None
            reason = self.placement_guard(part_id, connector_id, target_pin)
            if reason:
                from PySide6.QtWidgets import QMessageBox
                self.set_pending_device(None, None)
                QMessageBox.warning(None, i18n.tr("插头/点位唯一"), reason)
                return None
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
        if part.get("_placement_remark"):
            element[REMARKS] = {part["_placement_remark"]: None}
        item = DeviceItem(part, device, element, scene_ref=self)
        connect_on_place = item.is_point or item._variant in ("terminal", "multipage")
        before = self.page_state() if (connect_on_place or from_list) and self.undo_callback is not None else None
        self.addItem(item)
        item.setPos(pos)
        if from_list and not single_pin:
            offset = item._cursor_pin_offset()
            if offset is not None:
                found = (self._nearest_wire_point(cursor, tol=GRID / 2)
                         if len(item._pins) == 1 else None)
                target = found[0] if found else self._snap(cursor)
                item._no_grid = True
                try:
                    item.setPos(target - offset)
                finally:
                    item._no_grid = False
        elif single_pin:
            # 自动放置（端子排 / 单引脚）时，让该引脚精确落在目标点：
            # 鼠标移动时已算好的吸附点（导线/同高/同列）优先，落点立即贴线，无需再微调。
            # 没有预览吸附点时（如从元件列表直接拖放）也要落到网格上：
            # 靠近导线 → 吸附到该导线的网格交点；否则普通网格点。
            # 列表拖放不经过放置预览，禁止复用上一次悬停的坐标。
            use_preview = (not from_list and self._place_snap is not None
                           and self._place_snap == pos)
            target = QPointF(pos) if use_preview else self._snap_point_landing(cursor)
            sp_dir = item.pin_scene_pos(pins_subset[0])
            if sp_dir is not None:
                sp = sp_dir[0]
                item._no_grid = True
                try:
                    item.setPos(item.pos() + QPointF(target.x() - sp.x(),
                                                     target.y() - sp.y()))
                finally:
                    item._no_grid = False
        # 任何引脚都不允许落在导线交叉处（十字/T 型）：
        # 拒绝本次放置（移除刚建的图元、不写撤销记录），保留放置模式并给出提示。
        hit = item._pin_crossing_hit()
        if hit is not None:
            self.removeItem(item)
            self._point_cross_hint = QPointF(hit)
            self._place_snap = None
            self.update()
            return None
        # 放置完成后清空吸附点与对齐辅助线，避免残留在画布上
        self._place_snap = None
        self._place_align_guide = None
        self._place_align_guide_v = None
        self.set_pending_device(None, None)
        self.mark_dirty()
        connected = False
        if item.is_point:
            connected = self._connect_landed_pins(item)
        elif from_list:
            contacts = self._landing_contacts(item)
            if len(contacts) == 1:
                connected = self.connect_pin_to_wire(*contacts[0], record_undo=False)
            elif len(contacts) == 2 and all(_same_pt(h["pos"], self._snap(h["pos"]), 0.01)
                                            for h, _ in contacts):
                connected = self._insert_on_wire(self._insertion_plan(contacts), before)
        elif connect_on_place and item.allows_single_contact():
            connected = self._connect_landed_pins(item)
        if connected:
            self.push_page_undo(before, i18n.tr("放置元件"))
        elif self.undo_callback is not None:
            import copy as _copy
            self.undo_callback({
                "op": "add_device",
                "uid": element["uid"],
                "element": _copy.deepcopy(element),
            })
        self.elements_changed.emit()
        return item

    def select_cross_table(self, block):
        previous = self.selected_cross_table
        if previous is block:
            return
        if block is not None:
            self.clearSelection()
        self.selected_cross_table = block
        if previous is not None:
            previous.update()
        if block is not None:
            block.update()

    def remove_selected(self, *, items=None, label="删除图元"):
        if self._select_only_running:
            # 框选/选中联动期间绝不允许删除图元（只能由用户显式删除）
            return
        if items is None and self.selected_cross_table is not None:
            if not self.read_only:
                self.selected_cross_table.toggle_pin_remark_table()
            return
        before = self.page_state()      # 整页快照：删除图形/文字/图片等均可撤销
        sel = self.selectedItems() if items is None else items
        # 元件及跨接块的端点解除连接，普通导线保留。
        removed_blocks = {it.element.get("uid") for it in sel
                          if isinstance(it, CrossBlockItem)}
        removed_uids = removed_blocks | {it.element.get("uid") for it in sel
                                         if isinstance(it, DeviceItem) and not it.is_point}
        point_uids = {it.element.get("uid") for it in sel
                      if isinstance(it, DeviceItem) and it.is_point}
        changed = False
        # 线标（WireAnnotItem）单独删除：只清掉该处标注，不删除导线本身
        annot_marks = [it for it in sel if isinstance(it, WireAnnotItem)]
        removed_branches = set()
        removed_des = set()
        for mark in annot_marks:
            owner = getattr(mark, "owner", None)
            if owner is None or owner.scene() is not self:
                continue
            old_des = str(owner.wire.get("wire_designation") or "").strip()
            lst = owner.wire.get("annot_marks")
            if isinstance(lst, list):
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
                    offs = owner.wire.get("annot_offsets")
                    if isinstance(offs, list) and 0 <= idx < len(offs):
                        offs.pop(idx)   # 位置偏移与线标一一对应，同时移除
                if not lst:
                    if old_des:
                        removed_des.add(old_des)
                    clear_wire_designation(owner.wire, restore_parent=False)
                owner.refresh()
            else:
                if old_des:
                    removed_des.add(old_des)
                clear_wire_designation(owner.wire, restore_parent=False)
                owner.refresh()      # 刷新后标注子图元会被移除
            if mark.scene() is not None:
                self.removeItem(mark)
            changed = True
        # 本次删除的所有导线 uid（含因元件被删而连带删除的导线），删除后清理其辅助接线
        removed_wire_uids = {it.wire.get("uid") for it in sel if isinstance(it, WireItem)}
        for it in sel:
            if isinstance(it, WireItem):
                d = str(it.wire.get("wire_designation") or "").strip()
                if d:
                    removed_des.add(d)
        # 主线号被删后，当前页上所有以它为祖先的子线号（含多级子线如 GND/5 -> GND/5/8）一并清除，不保留孤立子线号
        if removed_des:
            remaining_wires = [
                it for it in self.items()
                if isinstance(it, WireItem) and it.wire.get("uid") not in removed_wire_uids
            ]
            still_present = {
                str(it.wire.get("wire_designation") or "").strip()
                for it in remaining_wires
                if str(it.wire.get("wire_designation") or "").strip()
            }
            dead = {d for d in removed_des if d not in still_present}
            if dead:
                expanded = set(dead)
                grown = True
                while grown:
                    grown = False
                    for it in remaining_wires:
                        w = it.wire
                        wdes = str(w.get("wire_designation") or "").strip()
                        wp = str(w.get("branch_parent") or "").strip()
                        if wp in expanded or any(wdes.startswith(p + "/") for p in expanded):
                            if wdes and wdes not in expanded:
                                expanded.add(wdes)
                                grown = True
                for it in remaining_wires:
                    w = it.wire
                    wdes = str(w.get("wire_designation") or "").strip()
                    wp = str(w.get("branch_parent") or "").strip()
                    if (wdes in expanded or wp in expanded
                            or any(wdes.startswith(p + "/") for p in expanded)):
                        clear_wire_designation(w, restore_parent=False)
                        getattr(self, "_find_branch_uids", set()).discard(w.get("uid"))
                        getattr(self, "_find_branch_depths", {}).pop(w.get("uid"), None)
                        it.refresh()
                        changed = True
        self._last_cleared_wire_designations = set(removed_des)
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
        # 说明框是独立场景项，宿主元件删除时必须同步移除（撤销由页面快照恢复）。
        removed_device_uids = removed_uids | point_uids
        if removed_device_uids:
            for note in [x for x in self.items() if isinstance(x, CrossRefNoteItem)]:
                if note.owner_uid in removed_device_uids:
                    self.removeItem(note)
                    changed = True
            # 级联删除：其它元件上指向被删部分的说明条目同步移除，不留悬空引用
            if self._prune_xref_refs(removed_device_uids):
                changed = True
        if removed_device_uids:
            wires = {item.wire["uid"]: item for item in self.items() if isinstance(item, WireItem)}
            records = [dict(wire.wire, _geom=[p.toTuple() for p in wire._points])
                       for wire in wires.values()]
            updates = wire_pin_removal_updates(records, removed_device_uids, point_uids)
            refreshed = []
            for uid, data in updates.items():
                wire = wires[uid]
                if data is None:
                    removed_wire_uids.add(uid)
                    self.removeItem(wire)
                    continue
                wire.wire.clear()
                wire.wire.update(data)
                refreshed.append(wire)
            for wire in refreshed:
                wire.refresh()
            if updates:
                changed = True
        if removed_wire_uids and self.prune_aux_wires(removed_wire_uids):
            changed = True
        self._preserve_trunk_after_branch_delete(
            [item for item in sel if isinstance(item, WireItem)])
        if point_uids:
            # 删除点位后连接关系由几何实时计算，不再整理/切分其它导线
            self.invalidate_wire_crossings()
        if changed or removed_uids or point_uids:
            # 删除导线后，其他导线上缓存的并线连接点必须重算，否则会留下“幽灵”连接点
            self.invalidate_wire_crossings()
            self.mark_dirty()
        # 删除任何图元都可能改变引脚连接状态：先失效缓存，再重绘并通知元件列表
        self._pin_conn_cache = None
        self.update()
        if (markers or removed_blocks) and self.cross_nets_changed is not None:
            self.cross_nets_changed()
        if changed:
            self.elements_changed.emit()  # 删除任何图元 → 元件列表与点位颜色立即同步
        self.push_page_undo(before, i18n.tr(label))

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
        if device_item is not None and not self._select_only_running:
            self.clearSelection()
            device_item.setSelected(True)
            self.remove_selected()

    def remove_wire(self, wire_uid):
        """按 uid 移除一段导线（连同它的辅助接线，undo 快照含 aux_wires）。"""
        for it in list(self.items()):
            if isinstance(it, WireItem) and it.wire.get("uid") == wire_uid:
                before = self.page_state() if self.undo_callback is not None else None
                # 删除前先收集挂在这根线上的辅助接线（可能还有二级辅助线）
                aux_wires = self.collect_aux_dependents({wire_uid})
                self.removeItem(it)
                for a in aux_wires:
                    if a.scene() is self:
                        self.removeItem(a)
                self._preserve_trunk_after_branch_delete([it])
                # 被删线可能是别的线的并线支路：重算剩余导线的连接点，避免残留实心圆点
                self._pin_conn_cache = None
                self.invalidate_wire_crossings()
                self.update()      # 点位“已连接”颜色立即恢复默认色
                self.mark_dirty()
                self.elements_changed.emit()   # 元件列表绿色状态立即同步
                if before is not None:
                    self.push_page_undo(before, i18n.tr("删除导线"))
                return True
        return False

    def _preserve_trunk_after_branch_delete(self, removed):
        """Keep the two straight-through ends of a former T connected."""
        if not removed:
            return
        survivors = [it for it in self.items() if isinstance(it, WireItem)
                     and len(it._points) >= 2 and not it.wire.get("aux_base")]
        paths = [(it.wire, it._points) for it in survivors + removed]
        for branch in removed:
            if branch.wire.get("aux_base") or len(branch._points) < 2:
                continue
            for point in (branch._points[0], branch._points[-1]):
                group = wire_contact_group(branch.wire, point, paths)
                rays_by_wire = {id(wire): rays for wire, rays in group}
                ends = [(it, _endpoint_key(it._points, point.x(), point.y()))
                        for it in survivors if id(it.wire) in rays_by_wire]
                if len(ends) != 2 or not all(key for _, key in ends):
                    continue
                (left, a), (right, b) = ends
                lr, rr = (rays_by_wire[id(it.wire)] for it in (left, right))
                if len(lr) != 1 or len(rr) != 1:
                    continue
                axis, sign = next(iter(lr))
                if rr != {(axis, -sign)} or not any(
                        direction != axis for direction, _ in rays_by_wire.get(id(branch.wire), ())):
                    continue
                for it, key, peer in ((left, a, right), (right, b, left)):
                    it.wire.setdefault("end_conn", {})[key] = peer.wire["uid"]
        # 先保留贯通的主线，再释放失去宿主的支线端点。
        self._clear_orphan_wire_ends()

    def _clear_orphan_wire_ends(self):
        """在删除或完整载入后清理失效端口，不通过几何重合创建新连接。"""
        wires = [it for it in self.items() if isinstance(it, WireItem)]
        live = {it.wire.get("uid") for it in wires}
        for wire in wires:
            for key in ("a", "b"):
                if not wire.conn_flag(key):
                    continue
                host = wire.conn_host(key)
                # 旧版只记录布尔值，没有宿主编号，需核实端点是否仍有连接。
                orphan = host not in live if host else not wire._end_kind(key)
                if orphan:
                    wire._invalidate_end_conn(key)
                    wire._crossings_dirty = True
                    wire.update()


    def addItem_back_from_dict(self, element_dict, resolve_part):
        """从序列化的 element dict 重新创建 DeviceItem（供 undo/redo 使用）。"""
        part, dev = resolve_part(element_dict.get("part_id"))
        if part is None:
            return None
        it = DeviceItem(part, dev, copy.deepcopy(element_dict), scene_ref=self)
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
        if self._select_only_running:
            # 框选只做选中：不允许在选中联动中整页重建（会表现为“元件全部消失”）
            return
        self._loading = True
        self.clear_erc_highlight()
        self.select_cross_table(None)
        self._pin_conn_cache = None
        # 重建后的图元即使 UID 相同，也不能继续重建前的点击或拖动。
        self._mouse_snap_before = None
        self._mouse_drag_markers = None
        self._last_wire_click = None
        self._selection_drag = None
        self._selection_drag_blocked = False
        self._point_group_drag = None
        self._rubberband_active = False
        self._rubberband_rect = QRectF()
        self._rubberband_add = False
        self._rubberband_base_sel.clear()
        self._junction_pick = None
        self.set_overlap_preview([])
        for it in list(self.items()):
            if isinstance(it, (DeviceItem, WireItem, CrossBlockItem, TextNoteItem,
                               ShapeItem, ImageItem, CrossRefNoteItem)):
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
            ditem = DeviceItem(part, dev, el, scene_ref=self)
            self.addItem(ditem)
            # 交叉引用说明挂为该元件的子图元（每条引用一个独立框，跟随元件移动）
            for note in self._element_xref_notes(el):
                self._add_xref_note_item(ditem, el, note)
        # serialize_wires 保存从顶层到底层的顺序，重建时先添加底层。
        for w in reversed(wires or []):
            wi = WireItem(w, scene_ref=self)
            # 辅助接线（端子落在导线上）即使暂时无可见线段也要保留
            if wi.has_geometry() or w.get("aux_base"):
                self.addItem(wi)
        self._line_start = None
        self._line_pts = []
        self._line_hover = None
        # 切页保留画线 / 跨接 / 查找 / 标注模式（待放置元件跨页则取消）；
        # 必须走 set_mode 以同步光标与工具栏按钮状态，不能只改 self.mode。
        if self.mode in (*WIRE_DRAW_MODES, "crossref", "crossblock", "find", "annotate",
                         "branch_annot", "wire_break", "wire_glue", "wire_trim"):
            self.set_mode(self.mode)
        else:
            self.set_mode("select")
        self._loading = False
        if self.read_only:
            self.set_read_only(True)   # 载入后同样套用只读（新建图元默认可拖动）
        # 清理历史遗留的“宿主已删除”辅助接线
        self.prune_aux_wires()
        self._clear_orphan_wire_ends()
        self._refresh_aux_wires()
        self.page_changed.emit()

    def serialize(self):
        # items() 返回从上到下的堆叠顺序；保存时反转成“底层→顶层”，
        # 重新载入后 Z 序与撤销前一致（否则撤销后图层顺序会整体翻转）
        out = []
        for it in reversed(list(self.items())):
            if isinstance(it, (DeviceItem, CrossBlockItem, TextNoteItem, ShapeItem,
                               ImageItem)):
                out.append(it.element)
        return out

    def wire_copy_selection(self, selected):
        """补齐同一根导线在图纸中被拆开的连续段。"""
        wires = list(dict.fromkeys(w for w in selected if len(w._points) >= 2))
        seen = set(wires)
        for wire in wires:
            if wire.wire.get("aux_base"):
                continue
            for end, point in (("a", wire._points[0]), ("b", wire._points[-1])):
                if wire.wire.get(end) or _wire_at_break(wire.wire, point):
                    continue
                nearby = {
                    id(item.wire): item
                    for item in self.items(QRectF(point.x() - 1.2, point.y() - 1.2, 2.4, 2.4))
                    if isinstance(item, WireItem) and len(item._points) >= 2
                }
                group = wire_contact_group(wire.wire, point,
                                           [(item.wire, item._points) for item in nearby.values()])
                if len(group) < 2:
                    continue
                reverse_rays = {(axis, -direction)
                                for axis, direction in wire_rays_at(wire._points, point)}
                continuations = []
                for record, rays in group:
                    if record is wire.wire or (len(group) > 2 and not (rays & reverse_rays)):
                        continue
                    item = nearby[id(record)]
                    other_end = _endpoint_key(item._points, point.x(), point.y())
                    if not other_end or record.get(other_end):
                        continue
                    if wire.wire.get("net_id") == record.get("net_id"):
                        continuations.append(item)
                if len(continuations) == 1 and continuations[0] not in seen:
                    seen.add(continuations[0])
                    wires.append(continuations[0])
        return wires

    def serialize_wires(self, *, copy_records=False):
        """保存导线数据；同时写入实际折线几何 _geom。

        引脚到引脚的导线 wire["points"] 为空（几何由引脚位置推算），
        查找连通性需要真实几何，这里统一把渲染用折线存进 _geom。
        """
        out = []
        for it in self.items():
            if not isinstance(it, WireItem):
                continue
            w = dict(it.wire) if copy_records else it.wire
            stored = w.get("points") or []
            if len(it._points) >= 2 and (w.get("a") or w.get("b")
                                         or len(stored) != len(it._points)):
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
        for wd in reversed(wire_dicts or []):
            self.addWire_from_dict(_copy.deepcopy(wd))
        self._clear_orphan_wire_ends()
        self._refresh_aux_wires()
        self.invalidate_wire_crossings()
        self.update()
        self.mark_dirty()

    def _refresh_aux_wires(self, wires=None):
        """先更新宿主，再让辅助接线贴回实际线路。"""
        pending = {it.wire.get("uid"): it for it in (self.items() if wires is None else wires)
                   if isinstance(it, WireItem) and isinstance(it.wire.get("aux_base"), dict)}

        def refresh(uid):
            wire = pending.pop(uid)
            host_uid = wire.wire["aux_base"].get("uid")
            if host_uid in pending:
                refresh(host_uid)
            wire.refresh()

        while pending:
            refresh(next(iter(pending)))

    # ---------- 整页快照撤销 ----------
    def page_state(self):
        """当前页面的完整快照（图元 + 导线 + 选中态，深拷贝），用于撤销/重做任意绘图指令。"""
        import copy as _copy
        selected = [it.element.get("uid") for it in self.items()
                    if isinstance(it, (DeviceItem, ShapeItem)) and it.isSelected()]
        selected += [it.wire.get("uid") for it in self.items()
                     if isinstance(it, WireItem) and it.isSelected()]
        return {
            "page_id": getattr(self, "page_id", None),
            "elements": _copy.deepcopy(self.serialize()),
            "wires": _copy.deepcopy(self.serialize_wires()),
            "selected": selected,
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
            "related_pages": before.pop("_inline_pages", None),
            "reference_parts": before.pop("_reference_parts", None),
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

    def clear_erc_highlight(self):
        """清除原理图画布上临时的 ERC 故障定位红框。"""
        for box in list(getattr(self, "_erc_highlight_items", ()) or ()):
            try:
                if box.scene() is self:
                    self.removeItem(box)
            except RuntimeError:
                pass
        self._erc_highlight_items = []

    def show_erc_highlight(self, *, el_uids=(), pin_ids=(), wire_uids=(), points=()):
        """在故障点位、器件或导线周围绘制高亮红框，返回所有红框的联合区域 QRectF（或 None）。"""
        self.clear_erc_highlight()
        rects = []
        covered_els = set()

        for el_uid, pin_id in (pin_ids or ()):
            dev = self.find_device_item(el_uid)
            if dev is None:
                continue
            res = dev.pin_scene_pos(pin_id)
            if res is not None:
                pt = res[0]
                rects.append(QRectF(pt.x() - 18.0, pt.y() - 18.0, 36.0, 36.0))
                covered_els.add(el_uid)

        for el_uid in (el_uids or ()):
            if el_uid in covered_els:
                continue
            dev = self.find_device_item(el_uid)
            if dev is not None:
                rects.append(dev.sceneBoundingRect().adjusted(-10.0, -10.0, 10.0, 10.0))

        wanted_wires = set(wire_uids or ())
        if wanted_wires:
            for it in self.items():
                if isinstance(it, WireItem) and it.wire.get("uid") in wanted_wires:
                    rects.append(it.sceneBoundingRect().adjusted(-8.0, -8.0, 8.0, 8.0))

        for pt in (points or ()):
            if len(pt) >= 2:
                rects.append(QRectF(float(pt[0]) - 18.0, float(pt[1]) - 18.0, 36.0, 36.0))

        if not rects:
            return None

        pen = QPen(QColor("#ff1744"), 2.6, Qt.PenStyle.DashLine)
        brush = QBrush(QColor(255, 23, 68, 36))
        union_rect = QRectF()
        created = []
        for r in rects:
            box = QGraphicsRectItem(r)
            box.setPen(pen)
            box.setBrush(brush)
            box.setZValue(9500)
            box.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self.addItem(box)
            created.append(box)
            union_rect = r if union_rect.isNull() else union_rect.united(r)
        self._erc_highlight_items = created
        return union_rect

    def select_uids(self, uids):
        """按 uid 还原撤销/重做后的选中态。"""
        wanted = {u for u in (uids or []) if u is not None}
        self.clearSelection()
        if not wanted:
            return
        for it in self.items():
            if isinstance(it, (DeviceItem, ShapeItem)) and it.element.get("uid") in wanted:
                it.setSelected(True)
            elif isinstance(it, WireItem) and it.wire.get("uid") in wanted:
                it.setSelected(True)

    def refresh_cross_ref_notes(self):
        """重建当前页的交叉引用说明（每条引用一个独立框；编辑/显隐后调用）。"""
        if self._select_only_running:
            # 框选只做选中：不允许在选中联动中重建/移除任何图元
            return
        for it in list(self.items()):
            if isinstance(it, CrossRefNoteItem):
                self.removeItem(it)
        for it in list(self.items()):
            if not isinstance(it, DeviceItem):
                continue
            el = it.element or {}
            notes = self._element_xref_notes(el)
            for note in notes:
                self._add_xref_note_item(it, el, note)

    def _add_xref_note_item(self, device_item, el, note):
        """按说明条目创建说明框（场景坐标，绝对位置存 element）。"""
        abs_x = float(note.get("x", el.get("x", 0) + 70) or 0)
        abs_y = float(note.get("y", el.get("y", 0) - 40) or 0)
        nitem = CrossRefNoteItem(el.get("uid"), note.get("ref_uid"),
                                 note.get("label"), note.get("text"),
                                 QPointF(abs_x, abs_y), scene_ref=self,
                                 note=note)
        self.addItem(nitem)
        return nitem

    def shift_xref_notes(self, owner_uid, dx, dy):
        """元件移动时，把它的说明框与存档坐标一起平移相同偏移（自动跟随）。"""
        if not dx and not dy:
            return
        owner = self.find_device_item(owner_uid)
        if owner is None:
            return
        notes = owner.element.get("xref_notes")
        if isinstance(notes, list):
            for note in notes:
                if note.get("x") is not None:
                    note["x"] = float(note["x"]) + dx
                if note.get("y") is not None:
                    note["y"] = float(note["y"]) + dy
        elif owner.element.get("xref_note"):
            # 旧单框数据也保持原相对偏移
            owner.element["xref_note_x"] = float(
                owner.element.get("xref_note_x", owner.pos().x() + 70) or 0) + dx
            owner.element["xref_note_y"] = float(
                owner.element.get("xref_note_y", owner.pos().y() - 40) or 0) + dy
        for it in self.items():
            if isinstance(it, CrossRefNoteItem) and it.owner_uid == owner_uid:
                it._restoring = True
                it.setPos(it.pos().x() + dx, it.pos().y() + dy)
                it._restoring = False

    def prune_xref_notes(self, valid_uids):
        """删除指向已不存在出现处的说明条目（级联删除，不留悬空引用）。

        valid_uids 为工程内仍然存在的出现处 uid 集合；旧单框虚拟 uid
        ``__legacy__`` 不受影响。返回是否发生了清理。
        """
        if self._select_only_running:
            return False
        valid = {uid for uid in (valid_uids or ()) if uid is not None}
        changed = False
        for it in self.items():
            if not isinstance(it, DeviceItem):
                continue
            notes = it.element.get("xref_notes")
            if not isinstance(notes, list) or not notes:
                continue
            keep = [n for n in notes
                    if n.get("ref_uid") == "__legacy__"
                    or n.get("ref_uid") in valid]
            if len(keep) != len(notes):
                it.element["xref_notes"] = keep
                changed = True
        if changed:
            self.refresh_cross_ref_notes()
            self.mark_dirty()
            self.elements_changed.emit()
        return changed

    def _prune_xref_refs(self, removed_uids):
        """删除被引元件后，移除其它元件上指向它的说明（就地级联）。"""
        if self._select_only_running:
            # 框选期间不允许级联清理任何引用/说明
            return False
        removed = {uid for uid in (removed_uids or ()) if uid is not None}
        if not removed:
            return False
        changed = False
        for it in self.items():
            if not isinstance(it, DeviceItem):
                continue
            notes = it.element.get("xref_notes")
            if not isinstance(notes, list) or not notes:
                continue
            keep = [n for n in notes if n.get("ref_uid") not in removed]
            if len(keep) != len(notes):
                it.element["xref_notes"] = keep
                changed = True
        if changed:
            self.refresh_cross_ref_notes()
            self.mark_dirty()
            self.update()
        return changed

    @staticmethod
    def _element_xref_notes(el):
        """把元素上的说明字段统一为列表（兼容旧单框 xref_note* 字段）。"""
        notes = el.get("xref_notes")
        if isinstance(notes, list) and notes:
            return notes
        # 旧数据：单框多行文本 → 转成一条列表项
        text = str(el.get("xref_note") or "")
        if not text:
            return []
        return [{"ref_uid": "__legacy__", "label": "", "text": text,
                 "x": el.get("xref_note_x", el.get("x", 0) + 70),
                 "y": el.get("xref_note_y", el.get("y", 0) - 40)}]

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
              "w": 100.0, "h": 60.0, "points": 2, "spec_text": "", "pins_at_top": True}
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

    def _device_wires(self, uid, *, pin_key=None):
        """接在该元件引脚上的导线。"""
        return [it for it in self.items()
                if isinstance(it, WireItem) and any(
                    (ref := it.wire.get(end) or {}).get("el") == uid
                    and (pin_key is None or ref.get("pin") == pin_key) for end in ("a", "b"))]

    def _device_has_locked_wire(self, uid):
        if not uid:
            return False
        for wire in self.items():
            if not isinstance(wire, WireItem) or not wire.wire.get("locked"):
                continue
            for key in ("a", "b"):
                ref = wire.wire.get(key)
                if isinstance(ref, dict) and ref.get("el") == uid:
                    return True
        return False

    def _device_move_snapshot(self, uid):
        """保存已接导线的几何，用于拖动落点冲突判定和回退。"""
        wires = self._device_wires(uid)
        device = self.find_device_item(uid)
        if device is not None:
            for aux in list(wires):
                bound = self._aux_terminal_host(aux, at_pin=device.is_point)
                if bound is not None and bound[0] not in wires:
                    wires.append(bound[0])
        return [self._wire_move_snapshot(w, check_overlap=not w.wire.get("aux_base")) for w in wires]

    @staticmethod
    def _wire_move_snapshot(wire, *, check_overlap=True):
        return {"uid": wire.wire.get("uid"), "data": copy.deepcopy(wire.wire),
                "before": [QPointF(p) for p in wire._points], "check_overlap": check_overlap}

    def _device_move_conflicts(self, snapshot):
        """松手落点：本次拖动是否让被带走的导线产生**新的**同轴重叠 / 自压。

        只与“不会被一起带走”的导线比较；拖动前已存在的重叠不算新增，
        避免历史数据把元件永久钉死。
        """
        carried = {d.get("uid") for d in snapshot if d["check_overlap"]}
        if not carried:
            return False
        others = [o for o in self.items()
                  if isinstance(o, WireItem)
                  and o.wire.get("uid") not in carried
                  and len(o._points) >= 2]
        for d in snapshot:
            if not d["check_overlap"]:
                continue
            w = self.find_wire_item(d.get("uid"))
            if w is None or len(w._points) < 2:
                continue
            before = d.get("before") or []
            after = w._points
            if not _path_has_self_overlap(before) and _path_has_self_overlap(after):
                return True
            for o in others:
                if (not _has_collinear_overlap(before, o._points)
                        and _has_collinear_overlap(after, o._points)):
                    return True
        return False

    def _wire_junction_points(self, it, tol=1.5):
        """返回带有连接记录的分叉点，忽略单纯的几何相交。"""
        pts = it._points
        out = []
        if len(pts) < 2:
            return out
        for other in self.items():
            if not isinstance(other, WireItem) or other is it:
                continue
            for key in ("a", "b"):
                p = other._end_pos(key)
                if (p is not None and other._conn_matches(key, it)
                        and _dist_to_polyline(pts, p) <= tol
                        and not other._at_break(other, p) and not it._at_break(it, p)
                        and not any(_same_pt(p, q, 0.6) for q in out)):
                    out.append(QPointF(p))
        return out

    def _sliding_lead_host(self, wire, pin_key, path):
        """直线支路接在垂直的宿主段上时，找出该连接点可滑动的宿主段。"""
        if len(path) < 2 or wire.wire.get("aux_base"):
            return None
        far_key = "b" if pin_key == "a" else "a"
        if wire.wire.get(far_key) or wire.conn_flag(far_key) is not True:
            return None
        far = path[-1 if far_key == "b" else 0]
        pin = path[0 if pin_key == "a" else -1]
        if wire._at_break(wire, far):
            return None
        if abs(pin.x() - far.x()) <= 0.5 and all(abs(p.x() - far.x()) <= 0.5 for p in path):
            host_horizontal = True
        elif abs(pin.y() - far.y()) <= 0.5 and all(abs(p.y() - far.y()) <= 0.5 for p in path):
            host_horizontal = False
        else:
            return None
        host_id = wire.conn_host(far_key)
        candidates = [self.find_wire_item(host_id)] if host_id else self.items()
        for host in candidates:
            if not isinstance(host, WireItem) or host is wire or host._at_break(host, far):
                continue
            points = [QPointF(*p) for p in self._simplify_point_list(
                [(p.x(), p.y()) for p in host._points])]
            for a, b in zip(points, points[1:]):
                horizontal = abs(a.y() - b.y()) <= 0.5
                if horizontal == host_horizontal and _pt_seg_dist(far, a, b) <= 1.2:
                    return a, b, horizontal
        return None

    def _route_sliding_lead(self, wire, key, pin, path):
        """沿宿主滑动直支线，越过实际端点时用一个直角续回端点。"""
        segment = self._sliding_lead_host(wire, key, path)
        if segment is None:
            return None
        a, b, horizontal = segment
        target = QPointF(pin.x(), a.y()) if horizontal else QPointF(a.x(), pin.y())
        far = "b" if key == "a" else "a"
        anchor = _nearest_on_polyline([a, b], target)
        if anchor is None:
            return None
        old = path[-1 if key == "a" else 0]
        current = wire._end_pos(far)
        host = self.find_wire_item(wire.conn_host(far))
        stops = self._wire_junction_points(host) + host._tap_points() if host else []
        if any(_pt_seg_dist(p, old, anchor) <= 0.8 and not _same_pt(p, old, 0.8)
               and (current is None or not _same_pt(p, current, 0.8)) for p in stops):
            return None
        route = ortho_points([pin, target, anchor])
        if any(_has_collinear_overlap(route, other) for other in self._pin_follow_hosts(wire, far, anchor)):
            return None
        return route if key == "a" else route[::-1]

    def _shorten_free_host_tail(self, wire, key, pin, path, drag_paths, device):
        """When the branch starts at a free trunk end, keep that end with the branch."""
        far = "b" if key == "a" else "a"
        host = self.find_wire_item(wire.conn_host(far))
        if host is None or host.wire.get("locked") or len(path) != 2:
            return None
        origin = path[-1 if key == "a" else 0]
        saved = (drag_paths or {}).get((host, wire))
        trunk, marks = saved if saved is not None else (list(host._points),
                                                        copy.deepcopy(host.wire.get("annot_marks")))
        end = _endpoint_key(trunk, origin.x(), origin.y())
        if (end is None or host.wire.get(end) or host.conn_flag(end)
                or host._at_break(host, origin) or host._at_cross_connection(origin)):
            return None
        neighbor = trunk[1 if end == "a" else -2]
        horizontal = abs(neighbor.y() - origin.y()) <= 0.5
        old_pin = path[0 if key == "a" else -1]
        if (horizontal and abs(old_pin.x() - origin.x()) > 0.5
                or not horizontal and abs(old_pin.y() - origin.y()) > 0.5):
            return None
        target = QPointF(pin.x(), origin.y()) if horizontal else QPointF(origin.x(), pin.y())
        if saved is None and _same_pt(target, origin, 0.01):
            return None
        contacts = list(host._tap_points())
        contacts.extend(QPointF(*mark[:2]) for mark in host.wire.get("break_marks") or ())
        for other in self.items():
            if other is wire or not isinstance(other, WireItem):
                continue
            for endpoint in ("a", "b"):
                if other._conn_matches(endpoint, host) and (p := other._end_pos(endpoint)) is not None:
                    contacts.append(p)
        can_shorten = (not host._at_break(host, target)
                       and (_pt_on_segment(neighbor, origin, target) or _same_pt(target, origin, 0.01)))
        if can_shorten and not _same_pt(target, origin, 0.01):
            can_shorten = not any(_pt_seg_dist(p, origin, target) <= 0.8
                                  and not _same_pt(p, target, 0.8) for p in contacts)
        if not can_shorten and saved is None:
            return None
        if drag_paths is not None and saved is None:
            drag_paths[(host, wire)] = (trunk, marks)
        if device is not None and device._move_guard is not None:
            if not any(data["uid"] == host.wire["uid"] for data in device._move_guard):
                device._move_guard.append(self._wire_move_snapshot(host))
        updated = list(trunk)
        if can_shorten:
            updated[0 if end == "a" else -1] = target
        host._set_path_points(updated, annotation_source=(trunk, marks), follow_end=end)
        if can_shorten:
            route = [pin, target]
            return route if key == "a" else route[::-1]
        return None

    @staticmethod
    def _follow_pin_end(path, pin, anchors, hosts=()):
        """平移贴引脚的首段，只改变相邻垂直段的长度。"""
        if _same_pt(path[0], pin, 0.01):
            return path
        original, neighbor = path[:2]
        horizontal = abs(original.y() - neighbor.y()) <= 0.5
        index = 1
        while index < len(path) - 1:
            after = path[index + 1]
            if abs((after.y() - original.y()) if horizontal
                   else (after.x() - original.x())) > 0.5:
                break
            index += 1
        bend = path[index]
        if index < len(path) - 1:
            # 新折点取首段的新位置与下一段原轴的交点，原折点由它替换。
            # 例如首段竖直时用 pin.x 与 bend.y，下一段的高度和远端都保持不变。
            elbow = QPointF(bend.x(), pin.y()) if horizontal else QPointF(pin.x(), bend.y())
            route = ortho_points([pin, elbow, *path[index + 1:]])
            if (all(_dist_to_polyline(route, p) <= 0.8 for p in anchors)
                    and not any(_has_collinear_overlap(route, host) for host in hosts)):
                return route

        # 直线的远端或首段上的实际分叉需要保持连接。
        fixed = [p for p in anchors if _pt_seg_dist(p, original, bend) <= 0.8]
        anchor = min(fixed, key=lambda p: (p - original).manhattanLength(), default=bend)
        if not _same_pt(anchor, bend, 0.01):
            # 保留同一条直线内所有位于该接入点之后的顶点。
            index = next(i for i in range(1, index + 1)
                         if _pt_seg_dist(anchor, path[i - 1], path[i]) <= 0.8)
            tail = [anchor, *path[index:]]
        else:
            tail = path[index:]
        elbow = QPointF(anchor.x(), pin.y()) if horizontal else QPointF(pin.x(), anchor.y())
        candidate = ortho_points([pin, elbow, *tail])
        if (not _path_has_self_overlap(candidate)
                and not any(_has_collinear_overlap(candidate, host) for host in hosts)):
            return candidate

        # 分叉将首段固定时，避免局部接线折返压在原线段上。
        if horizontal:
            x = (original.x() + anchor.x()) / 2
            detour = [QPointF(x, pin.y()), QPointF(x, anchor.y())]
        else:
            y = (original.y() + anchor.y()) / 2
            detour = [QPointF(pin.x(), y), QPointF(anchor.x(), y)]
        return ortho_points([pin, *detour, *tail])

    def _pin_follow_hosts(self, wire, key, endpoint):
        """收集远端接线处的干线段，包含在该连接点拆开的另一侧。"""
        if not wire.conn_flag(key) or wire._at_break(wire, endpoint):
            return []
        hosts = []
        for other in self.items():
            if (not isinstance(other, WireItem) or other is wire or len(other._points) < 2
                    or other._at_break(other, endpoint)):
                continue
            if _dist_to_polyline(other._points, endpoint) <= 1.2:
                hosts.append(other._points)
        return hosts

    def _device_moved(self, uid, dx=0.0, dy=0.0, drag_paths=None, *,
                      pin_key=None, moving_uids=None):
        """移动引脚侧线段，保持相邻线段的轴向和后续路径。"""
        device = self.find_device_item(uid) or self.find_block_item(uid)
        moving_uids = {uid} if moving_uids is None else moving_uids
        for wire in self._device_wires(uid, pin_key=pin_key):
            if wire.wire.get("locked"):
                continue
            if wire.wire.get("aux_base") or len(wire._points) < 2:
                if device is not None and wire.wire.get("aux_base"):
                    self._follow_aux_terminal(wire, drag_paths,
                                              at_pin=isinstance(device, DeviceItem) and device.is_point)
                wire.refresh()
                continue
            if drag_paths is not None and wire in drag_paths:
                path, anchors, marks = drag_paths[wire]
            else:
                path = [QPointF(p) for p in wire._points]
                anchors = self._wire_junction_points(wire) + list(wire._tap_points())
                marks = copy.deepcopy(wire.wire.get("annot_marks"))
                if drag_paths is not None:
                    drag_paths[wire] = (path, anchors, marks)
            annotation_source = path, marks
            pins = {}
            for key in ("a", "b"):
                ref = wire.wire.get(key) or {}
                if (ref.get("el") in moving_uids and (pin_key is None or ref.get("pin") == pin_key)
                        and (end := wire._pin_end(ref)) is not None):
                    pins[key] = end[0]
            if wire.wire.get("diagonal"):
                wire._set_path_points([pins.get("a", path[0]), pins.get("b", path[-1])],
                                      annotation_source=annotation_source)
                continue
            if len(pins) == 1 and not anchors:
                key, pin = next(iter(pins.items()))
                route = (self._shorten_free_host_tail(wire, key, pin, path, drag_paths, device)
                         if isinstance(device, DeviceItem) and not device.is_point else None)
                if route is None:
                    route = self._route_sliding_lead(wire, key, pin, path)
                if route is not None:
                    wire._set_path_points(route, annotation_source=annotation_source, follow_end=key)
                    continue
            if len(path) == 2 and len(pins) == 2 and not anchors:
                path = ortho_points([pins["a"], pins["b"]])
            else:
                if "a" in pins:
                    hosts = self._pin_follow_hosts(wire, "b", path[-1])
                    path = self._follow_pin_end(path, pins["a"], anchors, hosts)
                if "b" in pins and len(path) >= 2:
                    hosts = self._pin_follow_hosts(wire, "a", path[0])
                    path = list(reversed(self._follow_pin_end(
                        list(reversed(path)), pins["b"], anchors, hosts)))
            wire._set_path_points(path, annotation_source=annotation_source,
                                  follow_end=next(iter(pins)) if len(pins) == 1 else None)
        self.shift_xref_notes(uid, dx, dy)

    def _follow_aux_terminal(self, aux, drag_paths, *, at_pin=False):
        """旧图纸用辅助线接在自由端时，让该线端按单体符号的普通接线随动。"""
        if drag_paths is not None:
            if aux not in drag_paths:
                drag_paths[aux] = self._aux_terminal_host(aux, at_pin=at_pin)
            bound = drag_paths[aux]
        else:
            bound = self._aux_terminal_host(aux, at_pin=at_pin)
        pin = aux._pin_end(aux.wire.get("a"))
        if bound is None or pin is None:
            return
        host, key = bound
        saved = (drag_paths or {}).get(host)
        if saved is None:
            saved = (list(host._points), self._wire_junction_points(host) + host._tap_points(),
                     copy.deepcopy(host.wire.get("annot_marks")))
            if drag_paths is not None:
                drag_paths[host] = saved
        path, anchors, marks = saved
        origin = path[0 if key == "a" else -1]
        anchors = [p for p in anchors if not _same_pt(p, origin, 0.8)]
        route = self._route_sliding_lead(host, key, pin[0], path) if not anchors else None
        if route is None:
            far = "b" if key == "a" else "a"
            if key == "b":
                path = path[::-1]
            route = self._follow_pin_end(path, pin[0], anchors, self._pin_follow_hosts(host, far, path[-1]))
            if key == "b":
                route = route[::-1]
        if len(route) < 2:
            return
        host._set_path_points(route, annotation_source=(saved[0], marks), follow_end=key)
        end = [round(pin[0].x(), 1), round(pin[0].y(), 1)]
        aux.wire["aux_base"]["pos"] = end
        aux.wire["points"] = [list(end)]

    def _device_pin_at(self, pos, tol=8.0):
        """落点附近是否有元件引脚（返回该 DeviceItem 或 None）。

        导线 z 值高于元件，按下时导线先拿到事件；当接入点同时是某个点位引脚时，
        需要让线把按下事件放行给下面一层的元件，元件才能被拖动。
        """
        for it in self.items():
            if not isinstance(it, DeviceItem):
                continue
            for rec in it.pin_points():
                sp = rec[1]
                if math.hypot(sp.x() - pos.x(), sp.y() - pos.y()) <= tol:
                    return it
        return None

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

    def begin_wire_trim(self, boundary):
        if (self.read_only or boundary.scene() is not self or boundary.wire.get("aux_base")
                or len(boundary._points) < 2):
            return False
        self._trim_boundary_uid = boundary.wire["uid"]
        self.set_mode("wire_trim")
        return True

    @staticmethod
    def _trim_paths(points, boundary, pos):
        """沿导线从空头找第一个剪切边界，折点不算连接点。"""
        from PySide6.QtCore import QLineF
        click = _nearest_on_polyline(points, pos)
        for key, path in (("a", points), ("b", points[::-1])):
            for i, (a, b) in enumerate(zip(path, path[1:]), 1):
                line = QLineF(a, b)
                hits = []
                for c, d in zip(boundary, boundary[1:]):
                    kind, p = line.intersects(QLineF(c, d))
                    if kind == QLineF.IntersectionType.BoundedIntersection:
                        hits.append(p)
                if not hits:
                    continue
                cut = min(hits, key=lambda p: (p-a).manhattanLength())
                removed = path[:i] + [cut]
                if _same_pt(cut, click, 0.1) or _dist_to_polyline(removed, click) > 0.1:
                    break
                kept = [cut] + path[i+1:] if _same_pt(cut, b, 0.01) else [cut] + path[i:]
                return key, removed, kept if key == "a" else kept[::-1]
        return None

    def trim_wire_at(self, pos):
        if self.read_only or self.mode != "wire_trim":
            return False
        boundary = self.find_wire_item(self._trim_boundary_uid)
        target = self._wire_at(pos)
        if (not boundary or not target or target is boundary or target.wire.get("locked")
                or target.wire.get("aux_base") or len(target._points) < 2):
            return False
        paths = self._trim_paths(target._points, boundary._points, pos)
        if not paths:
            return False
        key, removed, kept = paths
        data = target.wire
        whole = len(kept) < 2
        def loses(p):
            return (_dist_to_polyline(removed, p) <= 1.5
                    and (whole or not _same_pt(p, removed[-1], 0.1)))

        # 两个方向的连接都要检查：支线也可能把本线记录为宿主。
        if (data.get(key) or target.conn_flag(key) or target._at_cross_connection(target._end_pos(key))
                or any(loses(p) for p in self._wire_junction_points(target))):
            return False
        cross = target._cross_ref_pt()
        if cross is not None and loses(cross):
            return False
        for aux in self.collect_aux_dependents({data["uid"]}):
            base = aux.wire.get("aux_base") or {}
            if base.get("uid") == data["uid"] and (whole or not base.get("pos")
                    or loses(QPointF(*base["pos"]))):
                return False
        if whole:
            other = "b" if key == "a" else "a"
            if data.get(other) or target._at_cross_connection(target._end_pos(other)):
                return False
            self.remove_wire(data["uid"])
        else:
            before = self.page_state()
            marks = data.get("annot_marks") or []
            indices = [i for i, m in enumerate(marks) if not loses(QPointF(*m[:2]))]
            if len(indices) != len(marks):
                data["annot_marks"] = [marks[i] for i in indices]
                offsets = data.get("annot_offsets") or []
                data["annot_offsets"] = [offsets[i] for i in indices if i < len(offsets)]
            if data.get("break_marks"):
                data["break_marks"] = [m for m in data["break_marks"] if not loses(QPointF(*m[:2]))]
            target._set_path_points(kept, annotation_source=([], []))
            self._pin_conn_cache = None
            self.invalidate_wire_crossings()
            self.mark_dirty()
            self.push_page_undo(before, i18n.tr("剪切导线"))
            self.elements_changed.emit()
        self.clearSelection()
        self.set_mode("select")
        return True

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

    def _drag_pin_matches(self, device, requested):
        """比较拖动后的引脚中心，找偏移最小的同列和同高点位。"""
        delta = requested - device.pos()
        moving = [pos + delta for _, pos, _ in device.pin_points()]
        nearest = [None, None]
        for item in self.items():
            if item is device or not isinstance(item, (DeviceItem, CrossBlockItem)) or not item.isVisible():
                continue
            for _, target, _ in item.pin_points():
                for point in moving:
                    dx, dy = abs(target.x() - point.x()), abs(target.y() - point.y())
                    for axis, score in enumerate(((dx, dy), (dy, dx))):
                        if score[0] <= ALIGN_TOL and (nearest[axis] is None or score < nearest[axis][0]):
                            nearest[axis] = score, (point, target)
        return [match[1] if match else None for match in nearest]

    def _show_drag_pin_guides(self, x_match, y_match, offset):
        """只画最终位置确实对齐的辅助线。"""
        horizontal = vertical = None
        if x_match:
            point, target = x_match
            point = point + offset
            if abs(point.x() - target.x()) <= 0.01 and abs(point.y() - target.y()) > 0.5:
                vertical = (target.x(), min(point.y(), target.y()), max(point.y(), target.y()))
        if y_match:
            point, target = y_match
            point = point + offset
            if abs(point.y() - target.y()) <= 0.01 and abs(point.x() - target.x()) > 0.5:
                horizontal = (target.y(), min(point.x(), target.x()), max(point.x(), target.x()))
        if (horizontal, vertical) != (self._align_guide, self._align_guide_v):
            self._align_guide, self._align_guide_v = horizontal, vertical
            self.update()

    def _show_cross_block_pin_guide(self, block, point):
        """在拖动后的实际网格落点与最近的同列点位之间画提示线。"""
        targets = (pos for pos in self._alignment_pins(exclude=block)
                   if abs(point.x() - pos.x()) <= 0.01 and abs(point.y() - pos.y()) > 0.5)
        target = min(targets, key=lambda pos: abs(point.y() - pos.y()), default=None)
        match = (point, target) if target is not None else None
        self._show_drag_pin_guides(match, None, QPointF())

    def _alignment_pins(self, exclude=None):
        for item in self.items():
            if item is exclude or not isinstance(item, (DeviceItem, CrossBlockItem)) or not item.isVisible():
                continue
            hidden = item.hidden_pins() if isinstance(item, CrossBlockItem) else ()
            yield from (pos for key, pos, _ in item.pin_points() if key not in hidden)

    def _placement_alignment(self, pos):
        """查找单点放置时最近的同高和同列目标。"""
        row = column = None
        row_score = column_score = (ALIGN_TOL, math.inf)
        for point in self._alignment_pins():
            dx, dy = abs(point.x() - pos.x()), abs(point.y() - pos.y())
            if (dy, dx) < row_score:
                row, row_score = point, (dy, dx)
            if (dx, dy) < column_score:
                column, column_score = point, (dx, dy)
        return row, column

    def _wire_align_guides(self, pos, tol=ALIGN_TOL):
        """画线中鼠标与任意引脚/点位同高或同列时，返回对齐辅助虚线。

        返回 (横向, 竖向)：横向=(y, x1, x2) 表示同高、竖向=(x, y1, y2) 表示同列，
        区间覆盖该引脚与鼠标之间（±14 由绘制处补齐）。只用于提示，不改变落点/吸附。
        """
        h = v = None
        hd = vd = None
        for it in self.items():
            if not isinstance(it, DeviceItem):
                continue
            for _key, sp, _dir in it.pin_points():
                dx = abs(sp.x() - pos.x())
                dy = abs(sp.y() - pos.y())
                # 同高：优先最近的引脚所在行；光标正好落在该引脚上时不画零长度线
                if dy <= tol and dx > 0.5 and (hd is None or dy < hd):
                    hd = dy
                    h = (sp.y(), min(sp.x(), pos.x()), max(sp.x(), pos.x()))
                # 同列：优先最近的引脚所在列
                if dx <= tol and dy > 0.5 and (vd is None or dx < vd):
                    vd = dx
                    v = (sp.x(), min(sp.y(), pos.y()), max(sp.y(), pos.y()))
        return h, v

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

    def _grid_on_wire(self, wire, pos):
        """取导线上离 pos 最近的网格点（画线起点必须落在网格上）。

        水平段固定 y、x 取整到 GRID；垂直段对称；斜线吸附到线上的投影。
        """
        best = None
        for a, b in zip(wire._points, wire._points[1:]):
            if abs(a.x() - b.x()) <= 0.6 and abs(a.y() - b.y()) > 0.6:
                cand = QPointF(a.x(), round(pos.y() / GRID) * GRID)
                lo, hi = sorted((a.y(), b.y()))
                cand.setY(min(max(cand.y(), lo), hi))
            elif abs(a.y() - b.y()) <= 0.6 and abs(a.x() - b.x()) > 0.6:
                cand = QPointF(round(pos.x() / GRID) * GRID, a.y())
                lo, hi = sorted((a.x(), b.x()))
                cand.setX(min(max(cand.x(), lo), hi))
            else:
                cand = _nearest_on_polyline([a, b], pos) or a
            d = math.hypot(cand.x() - pos.x(), cand.y() - pos.y())
            if best is None or d < best[0]:
                best = (d, cand)
        return best[1] if best else self._snap(pos)

    @classmethod
    def _landing_elbow(cls, host, landing, prev):
        """落线到 host 中间段时，返回应插在 landing 前的“接近点”。

        保证 接近点 → landing 这一段垂直于宿主（水平宿主接竖线、垂直宿主接横线），
        避免末段与宿主共线重叠，也避免拐点被当成普通交叉挖缺口。
        端点相接（拐角）或无法垂直化时不插点。
        """
        if host is None or landing is None or prev is None:
            return []
        seg = cls._host_segment_at(host.wire.get("points") or [], landing)
        if seg is None:
            return []
        if seg[0] == "h":
            approach = QPointF(landing.x(), prev.y())
        else:
            approach = QPointF(prev.x(), landing.y())
        if (abs(approach.x() - landing.x()) < 0.6
                and abs(approach.y() - landing.y()) < 0.6):
            return []
        if (abs(approach.x() - prev.x()) < 0.6
                and abs(approach.y() - prev.y()) < 0.6):
            return []
        return [approach]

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
        if self._select_only_running:
            return False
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

    def _update_placement_snap(self, pos):
        """预览与最终点击使用同一套吸附计算，始终以本次事件位置为准。"""
        self._mouse_pos = QPointF(pos)
        single = self.pending_pins is not None and len(self.pending_pins) == 1
        self._place_align_guide = None
        self._place_align_guide_v = None
        if self.mode == "terminal_place" or single:
            # 双向对齐监测：同时查找同高（y）与同列（x）的附近引脚
            other, other_x = self._placement_alignment(self._mouse_pos)
            guide_y = other.y() if other is not None else None
            guide_x = other_x.x() if other_x is not None else None
            # 导线吸附：垂直段 → 高度对齐到同高引脚；水平段 → x 对齐到同列引脚
            found = self._nearest_wire_point(self._mouse_pos, 12.0)
            if found is not None:
                fp, fitem = found[0], found[1]
                orient = fitem.segment_orientation_at(fp)
                aligned = None
                if guide_y is not None and orient == "v":
                    aligned = QPointF(fp.x(), guide_y)
                elif guide_x is not None and orient == "h":
                    aligned = QPointF(guide_x, fp.y())
                if aligned is not None and fitem.segment_orientation_at(aligned, tol=0.01) == orient:
                    snap = aligned
                else:
                    # 与导线一致的网格：沿导线方向取整，垂直方向保持导线坐标
                    snap = self._snap_wire_point(fitem, fp)
            else:
                snap = self._snap(self._mouse_pos)
                if guide_x is not None:
                    snap.setX(guide_x)
                if guide_y is not None:
                    snap.setY(guide_y)
            self._place_snap = snap
            if other is not None and abs(snap.y() - guide_y) <= 0.01:
                # 虚线区间至少覆盖同高引脚、当前鼠标与最终吸附点
                xs = [self._mouse_pos.x(), other.x(), snap.x()]
                self._place_align_guide = (guide_y, min(xs), max(xs))
            if other_x is not None and abs(snap.x() - guide_x) <= 0.01:
                # 竖向虚线区间至少覆盖同列引脚、当前鼠标与最终吸附点
                ys = [self._mouse_pos.y(), other_x.y(), snap.y()]
                self._place_align_guide_v = (guide_x, min(ys), max(ys))
        else:
            self._place_snap = None

    def _snap_point_landing(self, pos, tol=12.0):
        """单点位落点吸附：靠近导线 → 该导线上的网格交点；否则普通网格点。

        与放置预览（`_place_snap`）用同一套规则，保证“预览位置 = 实际落点”。
        """
        found = self._nearest_wire_point(pos, tol)
        if found is not None:
            return self._snap_wire_point(found[1], found[0])
        return QPointF(round(pos.x() / GRID) * GRID, round(pos.y() / GRID) * GRID)

    def _crossing_at_pos(self, pos, tol=1.0):
        """pos 是否正好压在导线交叉处（十字或 T 型）→ 返回交叉点坐标，否则 None。

        数据源与画弧/连接点完全同源（`WireItem._crossings`）：
        十字交叉 arc=True、带持久 end_conn 的 T 型 junction 都会登记，
        因此“被拦下的位置”就是“会出现异常图形的位置”。
        """
        if pos is None:
            return None
        for it in self.items():
            if not isinstance(it, WireItem) or not it._points:
                continue
            if it._crossings_dirty:
                it._compute_crossings()
            for c in it._crossings:
                cx, cy = c["pt"]
                if abs(cx - pos.x()) <= tol and abs(cy - pos.y()) <= tol:
                    return QPointF(cx, cy)
        return None

    def _prune_zero_length_wires(self):
        """清理悬空的零长度辅助接线（宿主导线/引脚已不存在时不留残余图元）。

        注意：点位正落在导线上时辅助接线收缩为一点（`_points` 少于两点），
        这种“隐形连接”保留了引脚与导线的电气连接，不能删除。
        """
        if self._select_only_running:
            return
        removed_any = False
        for it in list(self.items()):
            if not isinstance(it, WireItem) or not it.wire.get("aux_base"):
                continue
            base = it.wire.get("aux_base")
            host = (self.find_wire_item(base.get("uid"))
                    if isinstance(base, dict) and base.get("uid") else None)
            a_ref = it.wire.get("a") or {}
            owner = a_ref.get("el")
            pin_item = (self.find_device_item(owner) or self.find_block_item(owner)) if owner else None
            if host is None or pin_item is None:
                self.removeItem(it)
                removed_any = True
        if removed_any:
            self._pin_conn_cache = None
            self.invalidate_wire_crossings()
            self.update()

    def finalize_device_move(self):
        """元件拖动结束：清吸附框、整理连接点并刷新交叉缓存。

        图内移动仅保留既有连接，新增接线由元件右键菜单触发。
        """
        self._drag_snap = None
        self._align_guide = None
        self._align_guide_v = None
        self._pin_conn_cache = None
        for it in self.items():
            if isinstance(it, WireItem):
                it.refresh()
        # 元件移动后不再整理/切分导线：连接关系由几何实时计算
        self._prune_zero_length_wires()
        self.invalidate_wire_crossings()
        self.update()
        # 移动完成后刷新交叉引用索引（x/y 已写回 element，跨页位置才准确）
        self.elements_changed.emit()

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

    def _landing_contacts(self, item, *, manual=False):
        """Count all touching pins before filtering occupied or ambiguous contacts."""
        wires = [w for w in self.items() if isinstance(w, WireItem)]
        hosts = [w for w in wires if not w.wire.get("aux_base") and len(w._points) >= 2]
        contacts = []
        for key, pos, direction in item.pin_points():
            hit = dict(item=item, key=key, pos=pos, dir=direction)
            matches = [w for w in hosts if _dist_to_polyline(w._points, pos) <= 0.15]
            if not matches:
                continue
            if (len(matches) != 1 or len(contacts) >= 2 or matches[0].wire.get("locked")
                    or matches[0]._at_break(matches[0], pos)
                    or any(_wire_ref_pin(w.wire, hit) for w in wires)):
                return []
            contacts.append((hit, matches[0]))
        if len(contacts) == 1 and not manual and not item.allows_single_contact():
            return []
        return contacts

    def _insertion_plan(self, contacts):
        if len(contacts) != 2:
            return None
        (first, host), (last, other) = contacts
        if host is not other or host.wire.get("diagonal"):
            return None
        points = host._points
        for idx, (a, b) in enumerate(zip(points, points[1:]), 1):
            if a.x() != b.x() and a.y() != b.y():
                continue
            if any(_dist_to_polyline([a, b], h["pos"]) > 0.15 for h in (first, last)):
                continue
            left, right = sorted((first, last), key=lambda h: (h["pos"] - a).manhattanLength())
            gap = [left["pos"], right["pos"]]
            if (_same_pt(*gap) or _same_pt(points[0], gap[0]) or _same_pt(points[-1], gap[1])
                    or any(_dist_to_polyline(gap, q) <= 0.15 for q in self._wire_junction_points(host))):
                return None
            for wire in self.items():
                if not isinstance(wire, WireItem):
                    continue
                base = wire.wire.get("aux_base") or {}
                if (base.get("uid") == host.wire["uid"] and wire._points
                        and _dist_to_polyline(gap, wire._points[-1]) <= 0.15):
                    return None
            return host, idx, left, right
        return None

    def inline_network(self, seed):
        """实际电气连通组。编号相同或有父子编号关系不代表仍然相连。"""
        resolver = getattr(self, "inline_network_resolver", None)
        if resolver:
            return resolver(seed)
        return list(seed._connected_wires()), {}

    def set_inline_number(self, seed, number, before, *, network=None):
        """清除断开侧的旧主号、子号和标注，再为整侧创建一个主标注。"""
        items, remote = network or self.inline_network(seed)
        net = seed.wire.get("net_id") or uuid.uuid4().hex

        def assign(wire):
            clear_wire_designation(wire, restore_parent=False)
            wire.update(net_id=net, wire_designation=number, annot_marks=[])
            if number and not wire.get("aux_base"):
                wire.update(annot_color="白", annot_width=ANNOT_DEFAULT_WIDTH)

        changes = []
        for pid, (page, ids) in remote.items():
            old = {"elements": page["elements"], "wires": copy.deepcopy(page["wires"])}
            for wire in page["wires"]:
                if wire.get("uid") in ids:
                    assign(wire)
            self.db.set_page_wires(pid, page["wires"])
            changes.append(dict(page_id=pid, before=old,
                                after=dict(elements=page["elements"], wires=page["wires"])))
        if changes and before is not None:
            before["_inline_pages"] = changes
        for item in items:
            assign(item.wire)
        if number:
            point = seed.safe_annotation_point()
            target = seed
            if point is None:
                choices = [(place[0], it, place[1]) for it in items
                           if not it.wire.get("aux_base") and (place := it.annotation_placement())]
                if choices:
                    _, target, point = max(choices, key=lambda c: c[0])
                else:
                    point = seed._annotation_mid()
            if point is not None:
                target.wire["annot_marks"] = [[point.x(), point.y()]]
        for item in items:
            item.refresh()
        self.mark_dirty()
        self.update()

    def _insert_on_wire(self, plan, before):
        if not plan:
            return False
        host, idx, left, right = plan
        if not self._split_wire_at(host, left["pos"], idx, insertion=(left, right), undo_state=before):
            return False
        self._pin_conn_cache = None
        self.invalidate_wire_crossings()
        self.mark_dirty()
        self.update()
        return True

    def _detached_contacts(self, item, only_pin=None):
        """只恢复重合且由更换引脚断开的线头，不把经过元件的普通导线并入。"""
        if self.read_only or not isinstance(item, DeviceItem) or item.scene() is not self:
            return []
        pins = list(item.pin_points())
        matches = []
        for w in self.items():
            if not isinstance(w, WireItem) or w.wire.get("locked") or w.wire.get("aux_base"):
                continue
            for end in w.wire.get("pin_detached") or ():
                if end not in ("a", "b") or w.wire.get(end) or w.conn_flag(end):
                    continue
                p = w._end_pos(end)
                if p is None or w._at_break(w, p) or w._end_has_junction(p) or w._at_cross_connection(p):
                    continue
                keys = [key for key, pos, _ in pins if _same_pt(p, pos, 0.8)]
                if len(keys) == 1 and (only_pin is None or only_pin == keys[0]):
                    matches.append((w, end, keys[0]))
        return matches

    def _restore_detached_contacts(self, item, matches):
        before = self.page_state()
        paths = {}
        for wire, end, key in matches:
            paths.setdefault(wire, list(wire._points))
            wire.wire[end] = {"el": item.element["uid"], "pin": key}
            remaining = [k for k in wire.wire["pin_detached"] if k != end]
            if remaining:
                wire.wire["pin_detached"] = remaining
            else:
                wire.wire.pop("pin_detached", None)
        for wire, path in paths.items():
            wire._set_path_points(path)
        self._pin_conn_cache = None
        self.invalidate_wire_crossings()
        self.mark_dirty()
        self.push_page_undo(before, i18n.tr("连接到线束"))
        self.elements_changed.emit()
        self.update()

    def connect_component_to_wire(self, item):
        if self.read_only or item.scene() is not self:
            return False
        detached = self._detached_contacts(item)
        if detached:
            self._restore_detached_contacts(item, detached)
            return True
        contacts = self._landing_contacts(item, manual=True)
        if len(contacts) == 1:
            if not self.connect_pin_to_wire(*contacts[0]):
                return False
            self.mark_dirty()
            return True
        plan = self._insertion_plan(contacts)
        if not plan:
            return False
        before = self.page_state()
        if not self._insert_on_wire(plan, before):
            return False
        self.push_page_undo(before, i18n.tr("连接到线束"))
        return True

    def _connect_landed_pins(self, item):
        """放置时只接入圆心实际落在导线上的未接引脚。"""
        connected = False
        for key, pos, direction in item.pin_points():
            pin = {"item": item, "key": key, "pos": pos, "dir": direction}
            if self._pin_connected(pin):
                continue
            host = self._wire_at(pos, 0.15)
            if host is None or len(host._points) < 2 or host._at_break(host, pos):
                continue
            target = host.nearest_on_path(pos)
            if self._add_aux_wire(pin, host, target, record_undo=False) is not None:
                connected = True
        if connected:
            self.invalidate_wire_crossings()
        return connected

    def connect_pin_to_wire(self, hit, wire, *, record_undo=True):
        """自由线端直接接入符号引脚，线中段或单点位使用辅助接线。"""
        if hit is None or wire is None or wire.scene() is not self:
            return False
        pos = QPointF(hit["pos"])
        item = hit["item"]
        target_pin = (item.element["uid"], hit["key"]) if isinstance(item, CrossBlockItem) else None
        key = self._free_wire_terminal(wire, pos, ignore_pin=target_pin)
        if key is not None and (isinstance(item, CrossBlockItem)
                                or isinstance(item, DeviceItem) and not item.is_point):
            before = self.page_state() if record_undo else None
            path = list(wire._points)
            path[0 if key == "a" else -1] = pos
            wire.wire[key] = {"el": item.element["uid"], "pin": hit["key"]}
            self._pin_conn_cache = None
            wire._set_path_points(ortho_points(path))
            self.invalidate_wire_crossings()
            self.mark_dirty()
            self.push_page_undo(before, i18n.tr("连接到导线"))
            return True
        target = wire.nearest_on_path(pos)
        if target is None:
            return False
        pin = dict(hit)
        pin["pos"] = QPointF(pos)
        made = self._add_aux_wire(pin, wire, target, record_undo=record_undo)
        if made is None:
            return False
        self._pin_conn_cache = None
        self.update()
        return True

    def _free_wire_terminal(self, host, point, *, except_aux=None, ignore_pin=None):
        if host.wire.get("locked") or host.wire.get("aux_base") or len(host._points) < 2:
            return None
        key = _endpoint_key(host._points, point.x(), point.y())
        if (key is None or host.wire.get(key) or host.conn_flag(key) or host._at_break(host, point)
                or host._at_cross_connection(point, ignore_pin=ignore_pin) or host._end_has_junction(point)):
            return None
        hosts = [wire for wire in self.items() if isinstance(wire, WireItem)
                 and wire is not host and wire is not except_aux]
        for wire in hosts:
            base = wire.wire.get("aux_base") or {}
            if base.get("uid") == host.wire["uid"] and wire._points and _same_pt(wire._points[-1], point, 1.2):
                return None
            if (_endpoint_key(wire._points, point.x(), point.y()) is not None
                    and not wire._at_break(wire, point)):
                return None
        return key

    def _aux_terminal_host(self, aux, *, at_pin=False):
        base = aux.wire.get("aux_base")
        if not isinstance(base, dict) or not aux._points or (at_pin and len(aux._points) != 1):
            return None
        host = self.find_wire_item(base.get("uid"))
        ref = aux.wire.get("a") or {}
        key = self._free_wire_terminal(host, aux._points[-1], except_aux=aux,
                                       ignore_pin=(ref.get("el"), ref.get("pin"))) if host else None
        return (host, key) if key is not None else None

    def _add_aux_wire(self, pin, host, base, *, record_undo=True):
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
        undo = self.undo_callback if record_undo else None
        before_wires = copy.deepcopy(self.serialize_wires()) if undo is not None else None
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
        if undo is not None:
            undo({
                "op": "add_wire", "uid": wire["uid"],
                "wire_dict": copy.deepcopy(wire),
                "before": before_wires,
                "after": copy.deepcopy(self.serialize_wires()),
            })
        self.update()
        return aux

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

    def _wire_draw_snap_at(self, pos, tol=10.0):
        """捕捉最近的线端或真实折点，忽略同一直线上的冗余顶点。"""
        best = None
        for it in self.items():
            if not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            points = it._points
            candidates = [(points[0], False), (points[-1], False)]
            for prev, point, after in zip(points, points[1:], points[2:]):
                a, b = point - prev, after - point
                if abs(a.x() * b.y() - a.y() * b.x()) > 0.01:
                    candidates.append((point, True))
            for pt, is_bend in candidates:
                d = math.hypot(pos.x() - pt.x(), pos.y() - pt.y())
                key = (d, is_bend)
                if d <= tol and (best is None or key < best[0]):
                    best = (key, QPointF(pt))
        return (best[1], best[0][1]) if best else (None, False)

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
        path = seq if mode == "line_diagonal" else ortho_points(seq)
        for it in self.items():
            if not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            for i in range(len(path) - 1):
                for j in range(len(it._points) - 1):
                    if _segments_overlap(path[i], path[i + 1],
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

    @staticmethod
    def _designation_sort_key(des):
        """线号自然序：W2 < W3 < W10（数字按数值比较，字母不区分大小写）。"""
        parts = re.split(r"(\d+)", str(des or ""))
        return [(0, int(t)) if t.isdigit() else (1, t.lower()) for t in parts if t]

    def _apply_designation_group(self, host, des, color="", width=None):
        """把线号写到 host 和同一连接内的非分支段，保留已有线标位置。

        用于“用户确认保留哪个线号”之后：合并结果以及仍与它相连的各段统一为该号，
        与拆分对话框的“连通组同步改号”同口径。
        """
        des = str(des or "").strip()
        if not des:
            return
        for w in host._connected_wires():
            if w is not host and (w.wire.get("aux_base") or w.wire.get("branch_parent")):
                continue
            w.wire["wire_designation"] = des
            if color and not str(w.wire.get("annot_color") or "").strip():
                w.wire["annot_color"] = color
            if w.wire.get("annot_width") in (None, "") and width not in (None, ""):
                w.wire["annot_width"] = width
            w.refresh()

    def unify_connected_designations(self):
        """并线/接点后：同一电气连接只保留一个线号。

        用户规则：把 W3 连到 W2 之后，W3 的旧线号必须消失，整条连接统一为 W2。
        同一连通子图内出现多个线号时，保留自然序最小的一个，其余非分支段改号并同步颜色；
        分支段（branch_parent）保留自己的分支号，不参与合并。
        """
        wires = [it for it in self.items()
                 if isinstance(it, WireItem) and len(it._points) >= 2
                 and not it.wire.get("aux_base")]
        seen = set()
        changed = False
        for start in wires:
            if id(start) in seen:
                continue
            group, stack = [], [start]
            seen.add(id(start))
            while stack:
                cur = stack.pop()
                group.append(cur)
                for it in wires:
                    if id(it) in seen:
                        continue
                    if WireItem._wires_joined(cur, it):
                        seen.add(id(it))
                        stack.append(it)
            des = {str(w.wire.get("wire_designation") or "").strip() for w in group}
            des.discard("")
            if len(des) < 2:
                continue
            keep = min(des, key=self._designation_sort_key)
            keepers = [w for w in group
                       if not w.wire.get("branch_parent")
                       and str(w.wire.get("wire_designation") or "").strip() == keep]
            color = ""
            width = None
            if keepers:
                color = str(keepers[0].wire.get("annot_color") or "").strip()
                width = keepers[0].wire.get("annot_width")
            for w in group:
                if w.wire.get("branch_parent"):
                    continue
                if str(w.wire.get("wire_designation") or "").strip() == keep:
                    continue
                w.wire["wire_designation"] = keep
                if color:
                    w.wire["annot_color"] = color
                if w.wire.get("annot_width") in (None, "") and width not in (None, ""):
                    w.wire["annot_width"] = width
                w.refresh()
                changed = True
        return changed

    def add_wire(self, a, b, points=None, mode="line", aux_connect=False,
                 merge_ends=False, *, endpoint_hosts=None, record_undo=True):
        """新建一段连线。

        a/b 为引脚命中 dict（item/key/pos/dir）或 None；
        也可为自由起点 {"pos": QPointF, "free": True}；
        points 为中途折点（场景坐标）；mode 用于 net_id 分配。
        """
        # 落线前后各存一份导线快照：normalize_junctions 会拆分/合并既有导线，
        # 撤销时按快照整体恢复，避免只删新线而残留连接点。
        undo = self.undo_callback if record_undo else None
        before_wires = copy.deepcopy(self.serialize_wires()) if undo is not None else None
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
        diagonal = mode == "line_diagonal"
        if not aux_connect:
            # 画线模式禁止同轴重叠：被包含、部分重叠、跨出宿主一端/两端都拒绝，
            # 只在端点处相接（T 型接入）允许。预览与落点共用同一判定。
            # 折线顺序必须是 起点→中途折点→终点；两端都是引脚时不能把
            # 两端先拼在一起（那样正交补点会算出与实际不同的路径，
            # 可能漏判重叠）。
            guard = []
            pp = a_pin.get("pos") if a_pin is not None else None
            if pp is not None:
                guard.append(pp if isinstance(pp, QPointF) else QPointF(pp[0], pp[1]))
            guard += [QPointF(p) for p in pts]
            pp = b_pin.get("pos") if b_pin is not None else None
            if pp is not None:
                guard.append(pp if isinstance(pp, QPointF) else QPointF(pp[0], pp[1]))
            if diagonal and (len(guard) != 2 or _same_pt(*guard, 0.1)):
                return None
            path = guard if diagonal else ortho_points(guard)
            if (self._wire_overlap_blocked(path)
                    or diagonal and self._diagonal_overlap_blocked(path)):
                return None
            # 自连接兜底：折点不得落回本线更早画过的段（绕回自身 / 闭合回起点），
            # 否则会在自身产生连接点；预览已拦，这里覆盖粘连/落点等其它入口。
            if _path_self_connected(path):
                return None
        net_id = next((host.wire["net_id"] for host in (endpoint_hosts or {}).values()
                       if host.wire.get("net_id") is not None), None)
        # 指定接入宿主的路径已精确定位，保留样板线的长度和亚网格坐标。
        stored_points = ([[p.x(), p.y()] for p in pts] if endpoint_hosts is not None
                         else [[round(p.x(), 1), round(p.y(), 1)] for p in pts])
        wire = {"uid": uuid.uuid4().hex,
                "net_id": (net_id if net_id is not None
                           else self._wire_net_id(a_pin, b_pin, pts, mode=mode)),
                "a": {"el": a_pin["item"].element.get("uid"), "pin": a_pin["key"]} if a_pin else None,
                "b": {"el": b_pin["item"].element.get("uid"), "pin": b_pin["key"]} if b_pin else None,
                "points": stored_points}
        if diagonal:
            wire["diagonal"] = True
        if aux_connect:
            # 自动接线的辅助末端：只保留引脚端的连接点，避免落线时多出第二个交点
            wire["aux_connect"] = True
        if endpoint_hosts:
            wire["end_conn"] = {k: host.wire["uid"] for k, host in endpoint_hosts.items()}
        # 补默认导线属性（颜色/线宽/线型/线号）——优先用工具栏设置的默认值
        for k, v in self.default_wire.items():
            wire.setdefault(k, v)
        w = WireItem(wire, scene_ref=self)
        if not w.has_geometry() or _path_has_self_overlap(list(w._points)):
            return None
        # A newly drawn end deliberately landing on a break reconnects that node.
        if merge_ends:
            for it in self.items():
                if not isinstance(it, WireItem) or len(it._points) < 2:
                    continue
                for point in (w._points[0], w._points[-1]):
                    if (_wire_at_break(it.wire, point)
                            and _endpoint_key(it._points, point.x(), point.y())):
                        self._restore_glued_breaks(it, point)
                        it.refresh()
                        self.invalidate_wire_crossings()
        # 相连导线共用线号：新线无线号时，继承与之相接/共线重叠的已有导线的标注
        if (not str(w.wire.get("wire_designation") or "").strip()
                and not w.wire.get("aux_base")):
            for it in self.items():
                if (not isinstance(it, WireItem) or len(it._points) < 2
                        or len(w._points) < 2
                        or not str(it.wire.get("wire_designation") or "").strip()):
                    continue
                if WireItem._wires_joined(it, w):
                    for key in ("wire_designation", "annot_color", "annot_width",
                                "branch_parent"):
                        if it.wire.get(key) not in (None, ""):
                            w.wire[key] = it.wire.get(key)
                    # 继承到线号后立即建立标注子图元（否则要等下次几何变化才显示）
                    w._sync_annot_mark()
                    break
        self.addItem(w)
        # 画线接入建立的连接记到端头上（只有这类连接才能生成连接点）
        if endpoint_hosts is None:
            w._mark_drawn_connections(junction_endpoints=merge_ends)
        # 画线落点：端点对端点相接 = 同一根线的延伸 → 并入宿主，不生成连接点。
        # 只在画线结束（merge_ends=True）时发生；拖动/挪线不会自动并入其它导线。
        survivor = self._merge_continuation(w) if merge_ends else None
        # 桥接两根既有导线时，第一次合并只接通一侧。
        # 沿合并后仍存在的自由端继续收拢，直到两端均无可续接宿主。
        if survivor is not None:
            while True:
                joined = self._merge_continuation(survivor)
                if joined is None:
                    break
                survivor = joined
        # 不限制线束重叠：落线时不再裁掉新线压在已有导线上的尾巴，
        # 需要合并时用显式的“粘合线束”工具。
        # 画线只改动新线本身：不再把新线并进已有导线、不再延长已有导线、
        # 也不再把已有导线在连接点处切开（“之前是什么线依然保持什么线”）。
        # 连接关系由 wire_connections() 单独按几何表达；需要合并请用粘合工具。
        # 并线后线号归并：整条连接只保留一个线号（W3 连到 W2 → 只留 W2）
        try:
            self.unify_connected_designations()
        except Exception:
            pass
        self._pin_conn_cache = None
        self.invalidate_wire_crossings()
        self.update()          # 点位“已连接”颜色立即刷新
        self.mark_dirty()
        if undo is not None:
            undo({
                "op": "add_wire",
                "uid": w.wire["uid"],
                "wire_dict": copy.deepcopy(w.wire),
                "before": before_wires,
                "after": copy.deepcopy(self.serialize_wires()),
            })
        return survivor or w

    # ---------- 连接关系（单独的数据表达，不切分导线） ----------
    def wire_connections(self, tol=3.0):
        """当前页导线连接点列表：[{"pt": QPointF, "uids": [uid, ...]}]。

        连接关系 = 某根导线的首/尾端点落在另一根导线路径 tol 内（T 型接入、
        端点相接、共线重叠端点）。只做几何汇总，不修改任何导线图元。
        """
        wires = [it for it in self.items()
                 if isinstance(it, WireItem) and len(it._points) >= 2]
        groups = {}
        for w in wires:
            uid = str(w.wire.get("uid"))
            for k in ("a", "b"):
                p = w._end_pos(k)
                if p is None:
                    continue
                key = (round(p.x(), 1), round(p.y(), 1))
                groups.setdefault(key, {"pt": QPointF(p), "uids": []})
                if uid not in groups[key]["uids"]:
                    groups[key]["uids"].append(uid)
                for other in wires:
                    if other is w:
                        continue
                    if _dist_to_polyline(other._points, p) <= tol:
                        ou = str(other.wire.get("uid"))
                        if ou not in groups[key]["uids"]:
                            groups[key]["uids"].append(ou)
        return [v for v in groups.values() if len(v["uids"]) >= 2]

    # ---------- 连接点（端点接入另一根线的中间段） ----------
    @staticmethod
    def _host_segment_at(pts, p, tol=3.0):
        """p 落在 pts 折线的哪一段内部：返回 ("h"/"v", lo, hi) 或 None。

        只认线段内部；端点/顶点上的相接是“续画/拐角”，不算接入中间段。
        """
        for i in range(len(pts) - 1):
            ax, ay = pts[i]
            bx, by = pts[i + 1]
            if ((abs(p.x() - ax) <= 0.6 and abs(p.y() - ay) <= 0.6)
                    or (abs(p.x() - bx) <= 0.6 and abs(p.y() - by) <= 0.6)):
                continue
            if abs(ay - by) <= 0.6 and abs(ax - bx) > 0.6:
                lo, hi = min(ax, bx), max(ax, bx)
                if lo - 0.6 <= p.x() <= hi + 0.6 and abs(p.y() - ay) <= tol:
                    return "h", lo, hi
            elif abs(ax - bx) <= 0.6 and abs(ay - by) > 0.6:
                lo, hi = min(ay, by), max(ay, by)
                if lo - 0.6 <= p.y() <= hi + 0.6 and abs(p.x() - ax) <= tol:
                    return "v", lo, hi
        return None

    def _wire_overlap_blocked(self, pts, exclude=None):
        """候选折线是否与已有导线存在“同轴重叠段”。

        画线模式不允许产生任何同轴重叠：
        - 候选段整段落在宿主段内（被包含）；
        - 候选段只与宿主段部分重叠、或跨出宿主一端/两端；
        - 候选段把宿主整段包住。
        只要同轴且区间有正长度交集就拒绝；仅在端点处相接（T 型接入，
        重叠长度≈0）仍允许。判定用导线的实际渲染折线（含引脚端点与直角
        拐点），避免只看存储折点漏掉宿主。
        """
        segs = []
        for a, b in zip(pts, pts[1:]):
            if abs(a.y() - b.y()) <= 0.6 and abs(a.x() - b.x()) > 0.6:
                segs.append(("h", a.y(), min(a.x(), b.x()), max(a.x(), b.x())))
            elif abs(a.x() - b.x()) <= 0.6 and abs(a.y() - b.y()) > 0.6:
                segs.append(("v", a.x(), min(a.y(), b.y()), max(a.y(), b.y())))
        if not segs:
            return False
        for o in self.items():
            if not isinstance(o, WireItem) or o is exclude:
                continue
            wpts = list(o._points) if len(o._points) >= 2 else []
            if not wpts:
                wpts = [QPointF(float(p[0]), float(p[1]))
                        for p in (o.wire.get("points") or [])
                        if isinstance(p, (list, tuple)) and len(p) >= 2]
            for c, d in zip(wpts, wpts[1:]):
                if abs(c.y() - d.y()) <= 0.6 and abs(c.x() - d.x()) > 0.6:
                    axis, co = "h", c.y()
                    lo, hi = min(c.x(), d.x()), max(c.x(), d.x())
                elif abs(c.x() - d.x()) <= 0.6 and abs(c.y() - d.y()) > 0.6:
                    axis, co = "v", c.x()
                    lo, hi = min(c.y(), d.y()), max(c.y(), d.y())
                else:
                    continue
                for ax2, co2, lo2, hi2 in segs:
                    if ax2 != axis or abs(co2 - co) > 0.6:
                        continue
                    overlap = min(hi, hi2) - max(lo, lo2)
                    if overlap > 0.6:
                        return True
        return False

    def _diagonal_overlap_blocked(self, path):
        return any(isinstance(wire, WireItem) and wire.wire.get("diagonal")
                   and _has_collinear_overlap(path, wire._points)
                   for wire in self.items())

    def _junction_points(self, tol=3.0):
        """当前页全部连接点：[{"pt", "wires", "through": [(w, idx)], "ends": [(w, k)]}]。"""
        wires = [it for it in self.items()
                 if isinstance(it, WireItem) and len(it._points) >= 2]
        cands = []
        for w in wires:
            for k in ("a", "b"):
                p = w._end_pos(k)
                if p is None:
                    continue
                if not w.conn_flag(k) is True:
                    continue        # 未由画线接入的端头不参与连接点判定
                for other in wires:
                    if other is w or _dist_to_polyline(other._points, p) > tol:
                        continue
                    if not w._conn_matches(k, other):
                        continue    # 持久标记指向的宿主不是这根线（拖出来的接触不算）
                    if WireItem._at_break(w, p) or WireItem._at_break(other, p):
                        continue        # 断口不是连接点
                    if WireItem._wire_point_flags(other, p.x(), p.y())[1]:
                        cands.append(QPointF(p))
                        break
        out = []
        seen = set()
        for p in cands:
            key = (round(p.x(), 1), round(p.y(), 1))
            if key in seen:
                continue
            seen.add(key)
            involved, through, ends = [], [], []
            for w in wires:
                for k in ("a", "b"):
                    q = w._end_pos(k)
                    if (q is not None and abs(q.x() - p.x()) < 1.0
                            and abs(q.y() - p.y()) < 1.0):
                        ends.append((w, k))
                        if w not in involved:
                            involved.append(w)
                idx = self._path_point_index(w, p)
                if idx is not None:
                    through.append((w, idx))
                    if w not in involved:
                        involved.append(w)
            if through:
                out.append({"pt": QPointF(p), "wires": involved,
                            "through": through, "ends": ends})
        return out

    def junction_at(self, pos, tol=8.0):
        """按坐标命中一个连接点；没有则返回 None。"""
        best = None
        for j in self._junction_points():
            d = math.hypot(pos.x() - j["pt"].x(), pos.y() - j["pt"].y())
            if d <= tol and (best is None or d < best[0]):
                best = (d, j)
        return best[1] if best else None

    def break_target(self, wire, pos, tol=GRID):
        """打断落点吸附：连接点 > 导线端点 > 线上最近的网格点。

        返回 (QPointF, kind)，kind ∈ {"junction", "end", "grid"}。
        落点必须真正落在网格上（宿主导线不在网格上时返回 (None, "")，不允许打断）。
        """
        if wire is None or wire.scene() is not self or len(wire._points) < 2:
            return None, ""
        # 1) 吸附到已有连接点（必须在该导线路径上）
        best = None
        for j in self._junction_points():
            d = math.hypot(pos.x() - j["pt"].x(), pos.y() - j["pt"].y())
            if d > min(tol, 3.0) or (best is not None and d >= best[0]):
                continue
            if self._path_point_index(wire, j["pt"]) is not None:
                best = (d, QPointF(j["pt"]))
        if best is not None:
            return best[1], "junction"
        # 2) 吸附到导线首/尾端点
        for k in ("a", "b"):
            p = wire._end_pos(k)
            if p is not None and math.hypot(pos.x() - p.x(), pos.y() - p.y()) <= tol:
                return QPointF(p), "end"
        # 3) 线上离鼠标最近的点按网格取整
        try:
            q = wire.nearest_on_path(pos)
        except Exception:
            return None, ""
        if q is None:
            return None, ""
        pt = None
        for a, b in zip(wire._points, wire._points[1:]):
            if abs(a.y() - b.y()) <= 0.6:
                if (abs(q.y() - a.y()) <= 0.8
                        and min(a.x(), b.x()) - 0.8 <= q.x() <= max(a.x(), b.x()) + 0.8):
                    lo, hi = min(a.x(), b.x()), max(a.x(), b.x())
                    pt = QPointF(max(lo, min(hi, round(q.x() / GRID) * GRID)), a.y())
                    break
            elif abs(a.x() - b.x()) <= 0.6:
                if (abs(q.x() - a.x()) <= 0.8
                        and min(a.y(), b.y()) - 0.8 <= q.y() <= max(a.y(), b.y()) + 0.8):
                    lo, hi = min(a.y(), b.y()), max(a.y(), b.y())
                    pt = QPointF(a.x(), max(lo, min(hi, round(q.y() / GRID) * GRID)))
                    break
        if pt is None:
            return None, ""
        # 网格校验：两个坐标都必须是 GRID 的整数倍
        for v in (pt.x(), pt.y()):
            if abs(v / GRID - round(v / GRID)) > 0.01:
                return None, ""
        if (WireItem._pt_eq(wire._points[0], pt.x(), pt.y())
                or WireItem._pt_eq(wire._points[-1], pt.x(), pt.y())):
            return pt, "end"
        return pt, "grid"

    def _break_snap_at(self, pos):
        """中断点模式悬停吸附：连接点 > 最近导线上的网格落点。

        容差 BREAK_SNAP_TOL（2 格）：鼠标只需在导线附近即可吸上，多根线取最近的
        一根；落点仍由 break_target 计算，因此“必须在网格上”的约束完全保持——
        导线不在网格上（或落点正好是端点/引脚）时不产生吸附，也就不会显示反馈。
        返回 {"pt", "kind", "wire"} 或 None。
        """
        # 0) 点位/引脚与导线的连接处优先：吸附到连接坐标本身（引脚或 aux_base 锚点）
        link = self.pin_wire_link_at(pos, 12.0)
        if link is not None:
            return {"pt": QPointF(link["pt"]), "kind": "pin_conn",
                    "wire": None, "link": link}
        j = self.junction_at(pos, 3.0)
        if j is not None:
            return {"pt": QPointF(j["pt"]), "kind": "junction", "wire": None}
        hit = self._wire_at(pos, BREAK_SNAP_TOL)
        if hit is None or hit.wire.get("locked"):
            return None
        pt, kind = self.break_target(hit, pos, tol=12.0)
        if pt is None or kind not in ("grid", "junction"):
            return None
        # 与点击逻辑保持一致：落点附近有连接点时，点击会打断连接点 → 预览也显示在连接点上
        j2 = self.junction_at(pt, 3.0)
        if j2 is not None:
            return {"pt": QPointF(j2["pt"]), "kind": "junction", "wire": hit}
        return {"pt": QPointF(pt), "kind": kind, "wire": hit}

    def pin_wire_link_at(self, pos, tol=12.0):
        """中断点模式：命中“点位/引脚与导线的连接处” → 连接描述（只读）。

        返回 {"kind": "end"|"tap", "wire": WireItem, "k": "a"|"b",
              "aux": WireItem|None, "host": WireItem|None, "pt": QPointF} 或 None。
        end = 引脚接在导线端点；tap = 引脚经辅助接线接在导线中段（含零长度辅助线）。
        """
        if pos is None:
            return None
        best = None

        def _consider(link):
            nonlocal best
            pt = link["pt"]
            d = math.hypot(pt.x() - pos.x(), pt.y() - pos.y())
            if best is None or d < best[0]:
                best = (d, link)

        # 1) 命中引脚：按持久引脚引用找接线（覆盖端子排/多页/单体/分离/独立点位）
        hit = self._pin_at(pos, tol)
        if hit is not None:
            el = (getattr(hit.get("item"), "element", None) or {}).get("uid")
            pin = hit.get("key")
            if el is not None:
                for w in self.items():
                    if not isinstance(w, WireItem):
                        continue
                    for k in ("a", "b"):
                        ref = w.wire.get(k)
                        if not isinstance(ref, dict):
                            continue
                        if ref.get("el") != el or ref.get("pin") != pin:
                            continue
                        base = w.wire.get("aux_base")
                        if isinstance(base, dict):
                            host = (self.find_wire_item(base.get("uid"))
                                    if base.get("uid") else None)
                            bpos = base.get("pos")
                            try:
                                pt = QPointF(float(bpos[0]), float(bpos[1]))
                            except (TypeError, ValueError, IndexError):
                                pt = QPointF(hit["pos"])
                            _consider({"kind": "tap", "wire": w, "k": k,
                                       "aux": w, "host": host, "pt": pt})
                        else:
                            _consider({"kind": "end", "wire": w, "k": k,
                                       "aux": None, "host": None,
                                       "pt": QPointF(hit["pos"])})

        # 2) 命中宿主上的接入锚点（aux_base.pos）
        for w in self.items():
            if not isinstance(w, WireItem):
                continue
            base = w.wire.get("aux_base")
            if not isinstance(base, dict):
                continue
            host = self.find_wire_item(base.get("uid")) if base.get("uid") else None
            if host is None or host is w or len(host._points) < 2:
                continue
            bpos = base.get("pos")
            try:
                pt = QPointF(float(bpos[0]), float(bpos[1]))
            except (TypeError, ValueError, IndexError):
                continue
            if math.hypot(pt.x() - pos.x(), pt.y() - pos.y()) > tol:
                continue
            k = ("a" if isinstance(w.wire.get("a"), dict) and w.wire["a"].get("el")
                 else "b")
            _consider({"kind": "tap", "wire": w, "k": k, "aux": w,
                       "host": host, "pt": pt})
        return best[1] if best else None

    def break_pin_connection_at(self, pos, tol=12.0):
        """中断工具：断开“点位/引脚与导线”的连接。

        - 引脚接导线端点：清 a/b 引脚引用，端点恢复悬空（几何不拆、折点数不变）；
        - 引脚接中段（T 型）/辅助接线：删除辅助接线与其 aux_base，宿主导线保持完整。
        返回断开数量（0/1）；撤销由 page_snapshot 恢复。
        """
        link = self.pin_wire_link_at(pos, tol)
        if link is None:
            return 0
        w = link.get("wire")
        if w is None or w.scene() is not self or w.wire.get("locked"):
            return 0
        before = self.page_state()
        if link.get("kind") == "end":
            k = link.get("k")
            if k not in ("a", "b"):
                return 0
            # 先记住引脚端坐标：清引用后把它落成普通折点，导线视觉上不缩短
            end_pt = w._end_pos(k)
            w.wire[k] = None
            w._invalidate_end_conn(k)
            # 标记该端为“主动断开的引脚端”：坐标仍压在引脚上，但不再算连接
            detached = list(w.wire.get("pin_detached") or [])
            if k not in detached:
                detached.append(k)
            w.wire["pin_detached"] = detached
            pts = w.wire.get("points") or []
            if end_pt is not None and isinstance(pts, list):
                try:
                    edge = pts[0 if k == "a" else -1]
                    edge_pt = QPointF(float(edge[0]), float(edge[1]))
                except (TypeError, ValueError, IndexError):
                    edge_pt = None
                if edge_pt is None or not _same_pt(edge_pt, end_pt):
                    q = [round(end_pt.x(), 1), round(end_pt.y(), 1)]
                    if k == "a":
                        pts.insert(0, q)
                    else:
                        pts.append(q)
                    w.wire["points"] = pts
            w.refresh()
        else:
            aux = link.get("aux") or w
            if aux.scene() is not self:
                return 0
            dependents = self.collect_aux_dependents({aux.wire.get("uid")})
            self.removeItem(aux)
            for a in dependents:
                if a is not aux and a.scene() is self:
                    self.removeItem(a)
        self._pin_conn_cache = None
        self.invalidate_wire_crossings()
        self.mark_dirty()
        self.update()
        self.elements_changed.emit()
        self.push_page_undo(before, "断开点位连接")
        return 1

    def set_junction_pick(self, pos):
        """选中模式下点中连接点 → 记住它，供“先点连接点再点打断”。"""
        self._junction_pick = self.junction_at(pos)
        return self._junction_pick

    def picked_junction(self):
        j = getattr(self, "_junction_pick", None)
        if j is None:
            return None
        # 图纸可能已变化，按坐标重新校验
        return self.junction_at(j["pt"], tol=3.0)

    def clear_junction_pick(self):
        self._junction_pick = None

    def break_junction(self, j):
        """打断一个连接点：把所有“穿过该点”的导线都在此断开（分支端点无需再切）。

        分支端点导线（只把端点搭在连接点上）也补一条中断标记：
        连接点处一旦打断，该连接点必须彻底消失，断口端不再画悬空小叉。
        """
        if not j:
            return 0
        p = QPointF(j["pt"])
        done = 0
        split_parts = []
        # 一次打断连接点可能断开多根线：先收集分段，结束后只弹一次重设线号窗口
        prev_batch = self._split_batch
        batch = [] if prev_batch is None else prev_batch
        self._split_batch = batch
        try:
            for w, idx in list(j.get("through") or []):
                if w.scene() is not self:
                    continue
                pieces = self._split_wire_at(w, QPointF(p), idx, manual=True)
                if pieces:
                    done += 1
                    split_parts.extend(pieces)
        finally:
            self._split_batch = prev_batch
        if done:
            affected = split_parts[:]
            for w, _k in list(j.get("ends") or []):
                if w.scene() is not self or w.wire.get("locked"):
                    continue
                affected.append(w)
                # 分支端点导线也是断开后独立的一段：必须进入重设线号弹窗
                if batch:
                    seen_seg = [it for entry in batch for it in entry[0]]
                    if w not in seen_seg:
                        batch.append(([w], ""))
                if WireItem._at_break(w, p):
                    continue
                marks = w.wire.get("break_marks")
                if not isinstance(marks, list):
                    marks = []
                marks.append([round(p.x(), 1), round(p.y(), 1)])
                w.wire["break_marks"] = marks
                w.refresh()
            group = uuid.uuid4().hex
            for wire in affected:
                end = _endpoint_key(wire._points, p.x(), p.y())
                if end is not None:
                    groups = dict(wire.wire.get("break_junction_ends") or {})
                    groups[end] = group
                    wire.wire["break_junction_ends"] = groups
            self._junction_pick = None
            self.invalidate_wire_crossings()
            self.mark_dirty()
        # 一次性汇总：穿透线被拆出的各段 + 分支端点导线（所有断开后的段）
        if prev_batch is None and batch:
            segs = [it for entry in batch for it in entry[0]]
            # 各段拆出时已按“本地线号 → 网络线号”记录原线号（跨页也能带出来）
            original = next((str(entry[1]).strip() for entry in batch
                             if str(entry[1] or "").strip()), "")
            if original and len(segs) >= 2:
                self.wire_split_done.emit(segs, original)
        return done

    def glue_plans(self, w1, w2):
        """只延伸自由端。返回两端的键和交点，键为 None 表示该线作为 T 形主线。"""
        if self.read_only or w1 is w2 or any(
                w is None or w.scene() is not self or len(w._points) < 2
                or w.wire.get("diagonal") or w.wire.get("locked") or w.wire.get("aux_base")
                for w in (w1, w2)):
            return []

        def ends(w, other):
            for key, tip, inner in (("a", w._points[0], w._points[1]),
                                    ("b", w._points[-1], w._points[-2])):
                if (self._glue_free_end(w, key, other) and not w._end_has_junction(tip)
                        and not w._at_cross_connection(tip)):
                    yield key, tip, tip - inner

        def reaches(p, direction, join):
            delta = join - p
            return (abs(direction.x()*delta.y() - direction.y()*delta.x()) < 1e-6
                    and QPointF.dotProduct(delta, direction) >= 0
                    and not self._wire_overlap_blocked([p, join]))

        plans = []
        for branch, host in ((w1, w2), (w2, w1)):
            for key, p, direction in ends(branch, host):
                for a, b in zip(host._points, host._points[1:]):
                    if direction.x() and a.x() == b.x():
                        join = QPointF(a.x(), p.y())
                    elif direction.y() and a.y() == b.y():
                        join = QPointF(p.x(), a.y())
                    else:
                        continue
                    if (_pt_seg_dist(join, a, b) > 0.01 or _endpoint_key(host._points, join.x(), join.y())
                            or not reaches(p, direction, join) or host._at_break(host, join)
                            or self._other_free_end_at(w1, w2, join)):
                        continue
                    keys = (key, None) if branch is w1 else (None, key)
                    plans.append(((join-p).manhattanLength(), (*keys, join)))

        for k1, p, d in ends(w1, w2):
            for k2, q, e in ends(w2, w1):
                if d.x() and e.y():
                    join = QPointF(q.x(), p.y())
                elif d.y() and e.x():
                    join = QPointF(p.x(), q.y())
                else:
                    join = QPointF(q)  # 平行时只有同轴且相向才可粘合
                    if QPointF.dotProduct(d, e) >= 0:
                        continue
                if (not reaches(p, d, join) or not reaches(q, e, join)
                        or self._other_free_end_at(w1, w2, join)):
                    continue
                first = w1._points if k1 == "b" else w1._points[::-1]
                second = w2._points if k2 == "a" else w2._points[::-1]
                if not _path_has_self_overlap(ortho_points([*first, join, *second])):
                    plans.append(((join-p).manhattanLength() + (join-q).manhattanLength(),
                                  (k1, k2, join)))
        # 同一折点可能同时命中相邻两段，只画一个候选标记。
        unique = {}
        for _, plan in sorted(plans, key=lambda entry: entry[0]):
            p = plan[2]
            unique.setdefault((p.x(), p.y()), plan)
        return list(unique.values())

    def begin_glue_choice(self, w1, w2, plans):
        self.set_mode("wire_glue")
        self._glue_choice = (w1.wire["uid"], w2.wire["uid"], plans)
        self.clearSelection()
        w1.setSelected(True)
        w2.setSelected(True)
        self.update()

    def _glue_hit(self, pos):
        plans = self._glue_choice[2]
        plan = min(plans, key=lambda entry: QPointF.dotProduct(entry[2]-pos, entry[2]-pos))
        delta = plan[2] - pos
        return plan if math.hypot(delta.x(), delta.y()) * self._view_scale() <= 12 else None

    def _draw_glue_choice(self, painter):
        uid1, uid2, plans = self._glue_choice
        wires = self.find_wire_item(uid1), self.find_wire_item(uid2)
        if None in wires:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        scale = self._view_scale()
        for plan in plans:
            hover = plan == self._glue_hover
            color = QColor("#ffb52e" if hover else "#22d9ff")
            p = plan[2]
            painter.setPen(QPen(color, (3 if hover else 2)/scale, Qt.PenStyle.DashLine))
            for w, key in zip(wires, plan[:2]):
                if key is not None and (tip := w._end_pos(key)) is not None:
                    painter.drawLine(tip, p)
            painter.setPen(QPen(QColor("#102332"), 1.5/scale))
            painter.setBrush(color)
            radius = (9 if hover else 7)/scale
            painter.drawEllipse(p, radius, radius)
            painter.setBrush(QColor("#102332"))
            painter.drawEllipse(p, 2/scale, 2/scale)
        painter.restore()

    def _glue_free_end(self, w, k, other):
        """中断产生的自由端允许显式粘合，已接引脚或宿主的端点不参与。"""
        p = w._end_pos(k)
        if (p is None or w.wire.get(k) or w._end_kind(k)
                or (k == "b" and w._aux_end_connected(p))):
            return False
        # 部分旧工程的断口仍记录了打断前相邻线段的 UID。
        return (w.conn_flag(k) is not True
                or (_wire_at_break(w.wire, p)
                    and w.conn_host(k) == str(other.wire.get("uid") or "")))

    def _other_free_end_at(self, w1, w2, p, tol=0.8):
        """除 w1/w2 外，是否还有第三根线在同一位置有自由端点。"""
        for it in self.items():
            if (not isinstance(it, WireItem) or it is w1 or it is w2
                    or len(it._points) < 2):
                continue
            for k in ("a", "b"):
                q = it._end_pos(k)
                if q is not None and _same_pt(q, p, tol):
                    return True
        return False

    def can_glue(self, w1, w2):
        return bool(self.glue_plans(w1, w2))

    @staticmethod
    def glue_priority(w):
        return (min(p.y() for p in w._points), min(p.x() for p in w._points),
                str(w.wire["uid"]))

    def glue_wires(self, w1, w2, designation=None, *, plan=None):
        """按图面从上到下、同高从左到右选线号，避免受选择顺序影响。"""
        plans = self.glue_plans(w1, w2)
        if plan is None and len(plans) == 1:
            plan = plans[0]
        if plan not in plans:
            return False
        key1, key2, join = plan
        ordered = sorted((w1, w2), key=self.glue_priority)
        src = next((w for w in ordered if str(w.wire.get("wire_designation") or "").strip()), ordered[0])
        chosen = str((src.wire.get("wire_designation") if designation is None else designation) or "").strip()
        style = {key: src.wire.get(key) for key in ("annot_color", "annot_width")}
        net = src.wire.get("net_id") or w1.wire.get("net_id") or w2.wire.get("net_id") or uuid.uuid4().hex
        if key1 is None or key2 is None:
            host, branch, key = (w1, w2, key2) if key1 is None else (w2, w1, key1)
            path = list(branch._points)
            path[0 if key == "a" else -1] = join
            branch.wire.setdefault("end_conn", {})[key] = host.wire["uid"]
            branch._set_path_points(path, annotation_source=([], []))
            self._restore_glued_breaks(branch, join)
            host.refresh()
        else:
            if not self._merge_endpoint_pair(w1, key1, w2, key2, strict=False, join=join):
                return False
            self._restore_glued_breaks(w1, join, w2)
            self._remap_wire_refs(w2, [w1])
        for wire in w1._connected_wires():
            if wire not in (w1, w2) and (wire.wire.get("aux_base") or wire.wire.get("branch_parent")):
                continue
            wire.wire.update(net_id=net, wire_designation=chosen)
            if not chosen:
                wire.wire.pop("annot_marks", None)
                wire.wire.pop("annot_offsets", None)
            for field, value in style.items():
                if value and not wire.wire.get(field):
                    wire.wire[field] = value
            wire.refresh()
        self.invalidate_wire_crossings()
        self._pin_conn_cache = None
        self.mark_dirty()
        return True

    @staticmethod
    def _restore_glued_breaks(wire, join, other=None):
        raw = list(wire.wire.get("break_marks") or [])
        if other is not None:
            raw.extend(other.wire.get("break_marks") or [])
        if not raw:
            return
        points = []
        for mark in raw:
            try:
                pos = QPointF(float(mark[0]), float(mark[1]))
            except (IndexError, TypeError, ValueError):
                continue
            if not _same_pt(pos, join, 1.5) and not any(_same_pt(pos, p, 0.8) for p in points):
                points.append(pos)
        if not points:
            wire.wire.pop("break_marks", None)
            wire.wire.pop("break_fracs", None)
            return

        wire.wire["break_marks"] = [[p.x(), p.y()] for p in points]
        segments = [(a, b, (b - a).manhattanLength())
                    for a, b in zip(wire._points, wire._points[1:])]
        total = sum(length for _, _, length in segments)
        distance = 0.0
        fractions = set()
        for a, b, length in segments:
            for p in points:
                if length > 0 and _pt_seg_dist(p, a, b) <= 1.2:
                    along = distance + min(length, (p - a).manhattanLength())
                    if 0 < along < total:
                        fractions.add(round(along / total, 3))
            distance += length
        if fractions:
            wire.wire["break_fracs"] = sorted(fractions)
        else:
            wire.wire.pop("break_fracs", None)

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

    def _merge_endpoint_pair(self, w1, k1, w2, k2, strict=True, *, join=None):
        """两根线在公共端点（均为自由端）处接成一根折线；w1 保留、w2 删除。

        strict=True 时额外拒绝“合并后与第三条线共线重叠”（整理端点关系时用）；
        画线落点的续接合并传 strict=False，落线入口已检查新线与已有导线的重叠。
        """
        if w1 is w2 or w1.scene() is not self or w2.scene() is not self:
            return False
        if w1.wire.get("diagonal") or w2.wire.get("diagonal"):
            return False  # 单段导线保留各自端点，端点重合仍然导通。
        if w1.wire.get(k1) or w2.wire.get(k2):
            return False        # 引脚端点不能变成折线内部的拐点
        first, second = w1._points, w2._points
        if len(first) < 2 or len(second) < 2:
            return False
        src_a = (w1, "a" if k1 == "b" else "b")
        src_b = (w2, "b" if k2 == "a" else "a")
        a_ref, b_ref = (wire.wire.get(key) for wire, key in (src_a, src_b))
        seq1 = first if k1 == "b" else first[::-1]
        seq2 = second if k2 == "a" else second[::-1]
        # 存储折点不含引脚坐标。合并两段引脚引线时，共用的线尾可能是
        # 唯一的存储点，必须用包含两端引脚的实际路径判定是否成线。
        path = ortho_points([*seq1, join, *seq2] if join is not None else [*seq1, *seq2])
        if len(path) < 2 or _path_has_self_overlap(path):
            return False
        pts = self._simplify_point_list([(p.x(), p.y()) for p in path])
        if len(pts) < 2:
            return False
        cand = [QPointF(p[0], p[1]) for p in pts]
        # 合并后与第三条线共线重叠 / 自身折返重叠 → 不合并（避免出现压线或尖角
        if strict:
            for it in self.items():
                if (not isinstance(it, WireItem) or it is w1 or it is w2
                        or len(it._points) < 2):
                    continue
                if _polyline_overlaps(cand, it._points, tol=1.5):
                    return False
        start = 1 if w1._pin_end(a_ref) is not None else 0
        stop = -1 if w2._pin_end(b_ref) is not None else None
        w1.wire["points"] = [[round(p[0], 1), round(p[1], 1)] for p in pts[start:stop]]
        w1.wire["a"] = dict(a_ref) if isinstance(a_ref, dict) else None
        w1.wire["b"] = dict(b_ref) if isinstance(b_ref, dict) else None
        if not w1.wire.get("cross_ref") and w2.wire.get("cross_ref"):
            w1.wire["cross_ref"] = w2.wire.get("cross_ref")
            w1.wire["cross_ref_format"] = text_format(w2.wire.get("cross_ref_format"))
            if w2.wire.get("cross_ref_pos"):
                w1.wire["cross_ref_pos"] = list(w2.wire["cross_ref_pos"])
        # 线号/标注属性：w1 缺失则继承 w2（合并成一根后线号不能丢）
        for key in ("wire_designation", "annot_color", "annot_width", "branch_parent"):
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
        # 连接标记随端点一起搬家：合并后 w1 的两个自由端分别来自
        # w1 的远端与 w2 的远端，各自的持久连接标记必须跟着走，
        # 否则“画线接入”的连接点在合并后凭空消失。
        detached = [end for end, (wire, key) in (("a", src_a), ("b", src_b))
                    if key in (wire.wire.get("pin_detached") or ())]
        if detached:
            w1.wire["pin_detached"] = detached
        else:
            w1.wire.pop("pin_detached", None)
        break_groups = {end: group for end, (wire, key) in (("a", src_a), ("b", src_b))
                        if (group := (wire.wire.get("break_junction_ends") or {}).get(key))}
        if break_groups:
            w1.wire["break_junction_ends"] = break_groups
        else:
            w1.wire.pop("break_junction_ends", None)

        def _raw_conn(it, key):
            if it.conn_flag(key) is not True:
                return None
            return it.conn_host(key) or True

        ec = {"a": _raw_conn(*src_a), "b": _raw_conn(*src_b)}
        ec = {k: v for k, v in ec.items() if v is not None}
        if ec or "end_conn" in w1.wire:
            # 合并点变成折线内部拐点 → 该端原有的连接标记必须丢弃
            if ec:
                w1.wire["end_conn"] = ec
            else:
                w1.wire.pop("end_conn", None)
        # 反向登记（别人的端头接在 w2 上）→ 改指向 w1，w2 的 uid 即将消失
        old_uid, new_uid = str(w2.wire.get("uid")), str(w1.wire.get("uid"))
        for it in self.items():
            if not isinstance(it, WireItem) or it is w1:
                continue
            d = it.wire.get("end_conn")
            if isinstance(d, dict) and old_uid in d.values():
                it.wire["end_conn"] = {k: (new_uid if v == old_uid else v)
                                       for k, v in d.items()}
        self.removeItem(w2)
        w1.refresh()
        return True

    def _continuation_host(self, w, p):
        """画线落点：在 p 处与新线端点重合的宿主自由端点 → (host, "a"/"b") 或 None。

        只有“唯一一根宿主导线”在该点有自由端点时才返回；三根以上导线共点时
        保持原样（避免随意吞掉一条线），交给连接点表达。
        """
        found = []
        for it in self.items():
            if it is w or not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            if it.scene() is not self:
                continue
            for hk in ("a", "b"):
                q = it._end_pos(hk)
                if q is None or not _same_pt(q, p, self.JOIN_TOL):
                    continue
                ref = it.wire.get(hk)
                if isinstance(ref, dict) and ref.get("el"):
                    continue            # 接引脚的一端不能并成折点
                if WireItem._at_break(it, q):
                    continue            # 断口处不得自动合并回去
                found.append((it, hk))
                break
        if len(found) != 1:
            return None
        host, end = found[0]
        # T 接只有一根支线端头可见，但它已接到贯穿此处的干线上。
        # 与新线合并会把支线的接线端变成折线内部，丢掉原来的连接记录。
        for other in self.items():
            if (other is w or other is host or not isinstance(other, WireItem)
                    or len(other._points) < 2 or self._path_point_index(other, p) is None
                    or other._at_break(other, p)):
                continue
            if host._conn_matches(end, other):
                return None
        return host, end

    def _merge_continuation(self, w):
        """画线落点时，把新线并入端点相接的宿主导线（端点对端点 = 同一根线的延伸）。

        只在新线有自由端、且该点只有唯一宿主自由端点时合并；
        宿主保留自己的线号/线径/颜色等属性，新线缺失的属性才补进去。
        仍有断口标记的端点不合并。
        """
        if w.scene() is not self:
            return None
        for k in ("a", "b"):
            ref = w.wire.get(k)
            if isinstance(ref, dict) and ref.get("el"):
                continue                # 接引脚的一端不参与合并
            p = w._end_pos(k)
            if p is None or WireItem._at_break(w, p):
                continue
            host = self._continuation_host(w, p)
            if host is None:
                continue
            h, hk = host
            if self._merge_endpoint_pair(h, hk, w, k, strict=False):
                return h
        return None

    def device_branch_scope(self, selected, position, *, network_parent=None, junction_choices=None,
                            through_repairs=None):
        """Resolve the clicked branch at a numbered electrical connection."""
        wires = [item for item in self.items() if isinstance(item, WireItem)
                 and len(item._points) >= 2 and not item.wire.get("aux_base")]
        if selected not in wires:
            return None
        paths = [(item.wire, item._points) for item in wires]
        ancestry = {record["wire_designation"]: record["branch_parent"] for record, _ in paths
                    if record.get("wire_designation") and record.get("branch_parent")}
        blocks = {str(item.element.get("uid")): item for item in self.items()
                  if isinstance(item, CrossBlockItem)}
        device_uids = {str(item.element.get("uid")) for item in self.items()
                       if isinstance(item, DeviceItem)
                       and item.category not in BRANCH_PASS_THROUGH_CATEGORIES}
        endpoints = {(point.x(), point.y()) for _, path in paths for point in (path[0], path[-1])}
        nodes, loads, edges = {}, set(), []
        device_terminals = set()
        pin_nodes = set()
        joined_ends = set()
        bent_edges = set()
        cross_entries = {}
        inherited_entries = {}
        main_cross_nodes = set()
        picked = None
        click = selected.nearest_on_path(position) if position is not None else selected._annotation_mid()
        if click is None:
            return None
        for item in wires:
            path = item._points
            distances = [0.0]
            for a, b in zip(path, path[1:]):
                distances.append(distances[-1] + (b - a).manhattanLength())

            def offset(point):
                for i, (a, b) in enumerate(zip(path, path[1:])):
                    if _pt_seg_dist(point, a, b) <= 0.8:
                        return distances[i] + min((b-a).manhattanLength(), (point-a).manhattanLength())
                return None

            cuts = {}
            taps = list(item._tap_points())
            cross = item._cross_ref_pt()
            contacts = taps + ([cross] if cross is not None else [])
            for point in [QPointF(x, y) for x, y in endpoints] + contacts:
                distance = offset(point)
                if distance is None:
                    continue
                group = wire_contact_group(item.wire, point, paths)
                end = _endpoint_key(path, point.x(), point.y())
                tap = any(_same_pt(point, p, 0.8) for p in contacts)
                if not end and not tap and len(group) < 2:
                    continue
                node = (round(point.x(), 1), round(point.y(), 1),
                        frozenset(id(record) for record, _ in group) or frozenset((id(item.wire),)))
                cuts[round(distance, 3)] = (point, node)
                if tap or (end and item.wire.get(end)):
                    loads.add(node)
                if end and len(group) > 1:
                    target = _wire_conn_value(item.wire, end)
                    if target is True or (isinstance(target, str) and any(
                            record.get("uid") == target for record, _ in group)):
                        joined_ends.add(node)
                if (cross is not None and _same_pt(point, cross, 0.8)
                        and not item.wire.get("branch_parent")):
                    main_cross_nodes.add(node)
                inherited = item.wire.get("cross_annot_inherited")
                inherited_cross = (cross is not None and _same_pt(point, cross, 0.8)
                                   and inherited and inherited == item.wire.get("cross_ref"))
                ref = item.wire.get(end) if end else None
                if isinstance(ref, dict) and ref.get("el"):
                    pin_nodes.add(node)
                if isinstance(ref, dict) and str(ref.get("el")) in device_uids:
                    device_terminals.add(node)
                block = blocks.get(str(ref.get("el"))) if isinstance(ref, dict) else None
                if block is not None:
                    pin = str(ref.get("pin") or "")
                    inherited_cross = inherited_cross or (pin and pin not in block.hidden_pins()
                                                           and inherited == f"{block.block_name}.{pin}")
                if inherited_cross:
                    inherited_entries.setdefault(item.wire.get("wire_designation"), set()).add(node)
                if (item.wire.get("branch_parent")
                        and (inherited_cross or (end and item.wire.get("branch_child_end") == end))):
                    cross_entries.setdefault(item.wire.get("wire_designation"), set()).add(node)
            bounds = sorted(cuts)
            click_offset = offset(click) if item is selected else None
            for lo, hi in zip(bounds, bounds[1:]):
                left, source = cuts[lo]
                right, target = cuts[hi]
                inner = [point for d, point in zip(distances, path) if lo + 0.01 < d < hi - 0.01]
                span = [left, *inner, right]
                if len(wire_direction_spans(span)) > 1:
                    bent_edges.add(len(edges))
                forward = (inner[0] if inner else right) - left
                backward = (inner[-1] if inner else left) - right
                index = len(edges)
                edges.append((item, source, target, left if lo > 0.01 else None,
                              right if hi < distances[-1] - 0.01 else None))
                for node, delta in ((source, forward), (target, backward)):
                    axis = 0 if abs(delta.x()) > abs(delta.y()) else 1
                    nodes.setdefault(node, {})[index] = (axis, 1 if delta.x() + delta.y() > 0 else -1)
                if item is selected and click_offset is not None and lo <= click_offset <= hi:
                    picked = index
        if picked is None:
            return None

        # 多个自由端因拖动而重合时，和画布的实心接点一样，必须有
        # 指向同组导线的持久连接。普通两段续接不额外产生分支边界。
        detached = {}
        for node, incident in nodes.items():
            if (len(incident) < 3 or node in joined_ends or node in pin_nodes
                    or node in loads):
                continue
            for i in tuple(incident):
                item, a, b, start, end = edges[i]
                isolated = (node[0], node[1], frozenset((id(item.wire),)))
                if isolated == node:
                    continue
                edges[i] = (item, isolated if a == node else a, isolated if b == node else b,
                            start, end)
                detached.setdefault(isolated, {})[i] = incident.pop(i)
        nodes.update(detached)

        def opposite(edge, node):
            _, a, b, _, _ = edges[edge]
            return b if a == node else a

        def leads_to_cross_entry(edge, junction, designation, entries):
            if not entries:
                return False
            start = opposite(edge, junction)
            pending, visited = [start], {junction, start}
            for node in pending:
                if node in entries:
                    return True
                for i in nodes[node]:
                    other = opposite(i, node)
                    if other not in visited and edges[i][0].wire.get("wire_designation") == designation:
                        visited.add(other)
                        pending.append(other)
            return False

        def follow(node, stops=(), *, pass_connections=False):
            edge, route = picked, []
            while len(nodes[node]) == 2 and node not in device_terminals:
                other = next(i for i in nodes[node] if i != edge)
                if node in loads or node in stops:
                    if not pass_connections:
                        break
                    current_name = edges[edge][0].wire.get("wire_designation")
                    next_name = edges[other][0].wire.get("wire_designation")
                    if (current_name and next_name and next_name not in line_family(current_name)
                            and current_name not in line_family(next_name)):
                        break
                if other == picked or other in route:
                    return None
                route.append(other)
                edge, node = other, opposite(other, node)
            return node, edge, route

        def line_family(designation):
            family = {designation}
            ancestor = ancestry.get(designation)
            while ancestor and ancestor not in family:
                family.add(ancestor)
                ancestor = ancestry.get(ancestor)
            return family

        def downstream_scope(parent, junction, incoming, route):
            """以主线接点为边界，沿子线这一侧追踪所有连续导线。"""
            children = {edges[i][0].wire.get("wire_designation") for i in route
                        if edges[i][0].wire.get("branch_parent") == parent} - {None, "", parent}
            if len(children) > 1:
                return None
            family = line_family(parent)
            allowed = family | children | {None, ""}
            # 跨页继承该线号的点位是父线来线端，不能从下游支路折回去重编号。
            feeds = set().union(*(inherited_entries.get(name, ()) for name in family))

            def can_include(i):
                wire = edges[i][0].wire
                return not wire.get("locked") and wire.get("wire_designation") in allowed

            if any(not can_include(i) for i in route):
                return None
            start = opposite(incoming, junction)
            if start in feeds:
                return None
            pending, visited, covered = [start], {start}, {incoming}
            for node in pending:
                if node in device_terminals:
                    continue
                for i in nodes[node]:
                    if i in covered or not can_include(i):
                        continue
                    other = opposite(i, node)
                    if other == junction or other in feeds:
                        return None
                    covered.add(i)
                    if other not in visited:
                        visited.add(other)
                        pending.append(other)
            return (covered, visited) if covered.issuperset(route) else None

        def branch_result(parent, covered, terminal):
            segments = []
            for i, (item, _, _, start, end) in enumerate(edges):
                if i not in covered:
                    continue
                if segments and i-1 in covered and segments[-1][0] is item:
                    segments[-1] = (item, segments[-1][1], end)
                else:
                    segments.append((item, start, end))
            segments.sort(key=lambda segment: segment[0] is not selected)
            child_end = QPointF(terminal[0], terminal[1]) if len(nodes[terminal]) >= 3 else None
            return parent, segments, child_end

        ends = [follow(node, joined_ends, pass_connections=True) for node in edges[picked][1:3]]

        if junction_choices is not None:
            sides = [follow(node, pin_nodes) for node in edges[picked][1:3]]
            if all(side is not None and side[0] not in pin_nodes and len(nodes[side[0]]) >= 3
                   for side in sides) and sides[0][0] != sides[1][0]:
                declared = selected.wire.get("branch_parent")
                for root, downstream in (sides, sides[::-1]):
                    junction, incoming, root_route = root
                    terminal, _, end_route = downstream
                    names = {edges[i][0].wire.get("wire_designation") for i in nodes[junction]
                             if i != incoming} - {None, ""}
                    if declared and declared in names:
                        names = {declared}
                    parents = {name for name in names if not ((line_family(name) - {name}) & names)}
                    parent = next(iter(parents)) if len(parents) == 1 else (
                        network_parent if not parents else None)
                    scope = None
                    if parent:
                        result = downstream_scope(parent, junction, incoming, {picked, *root_route, *end_route})
                        if result is not None:
                            scope = branch_result(parent, result[0], terminal)
                    junction_choices.append((QPointF(junction[0], junction[1]), scope))
                return None

        # 末端到第一个电气分支接点的路径由连通图决定。折点、绘制方向、
        # 直通段是否与引线共用记录都不参与判断。只向接点外查找父号。
        for root, downstream in (ends, ends[::-1]):
            if root is None or downstream is None:
                continue
            junction, incoming, root_route = root
            terminal, _, end_route = downstream
            if len(nodes[junction]) < 3 or len(nodes[terminal]) != 1:
                continue
            route = {picked, *root_route, *end_route}
            if any(edges[i][0].wire.get("locked") for i in route):
                return None
            lead = {edges[i][0] for i in route}
            peers = [i for i in nodes[junction] if i != incoming]
            through = {edges[i][0] for i in peers}
            names = {item.wire.get("wire_designation") for item in through} - {None, ""}
            declared = {item.wire.get("branch_parent") for item in through} - {None, ""}
            lead_parent = {item.wire.get("branch_parent") for item in lead} - {None, ""}
            # 旧版误标时，接点外也可能已被写入同一子号。保留独立线标和
            # 已明确指定的下级分支，不把它们当作误标修复。
            # 跨页继承的子线号本身可作为新分支的父号，不能按历史误标回退一级。
            inherited_lead = (len(names) == 1 and all(
                item.wire.get("wire_designation") in names
                and item.wire.get("cross_annot_inherited")
                and not item.wire.get("annot_marks") for item in lead))
            old_child = (not inherited_lead and len(declared) == 1 and len(names) == 1
                         and (not lead_parent or lead_parent == declared)
                         and not any(item.wire.get("branch_child_end")
                                     or (item not in lead and item.wire.get("annot_marks"))
                                     for item in through))
            source = None
            if not names or old_child:
                sources = {}
                seen_edges = set(route)
                pending = [(junction, i) for i in peers]
                for node, i in pending:
                    if i in seen_edges:
                        continue
                    seen_edges.add(i)
                    item = edges[i][0]
                    wire = item.wire
                    name = wire.get("wire_designation")
                    if name and name not in names:
                        if not declared or name in declared:
                            sources[name] = wire
                        continue
                    if (wire.get("locked") or wire.get("cross_ref") or wire.get("branch_child_end")
                            or (item not in lead and wire.get("annot_marks"))):
                        continue
                    through.add(item)
                    far = opposite(i, node)
                    if far != junction and far not in device_terminals:
                        pending.extend((far, j) for j in nodes[far] if j not in seen_edges)
                if len(sources) == 1:
                    parent, source = next(iter(sources.items()))
                    names = {parent}
                elif not names:
                    names = lead_parent or ({network_parent} if network_parent else set())
            parents = {name for name in names if not ((line_family(name) - {name}) & names)}
            if len(parents) != 1:
                return None
            parent = next(iter(parents))
            if lead_parent and lead_parent != {parent} and not inherited_lead:
                return None
            result = downstream_scope(parent, junction, incoming, route)
            if result is None or result[0] != route:
                return None
            if through_repairs is not None and source is not None:
                through_repairs.extend((item, source) for item in through
                                       if not item.wire.get("locked") and not item.wire.get("cross_ref")
                                       and not item.wire.get("branch_child_end"))
            return branch_result(parent, route, terminal)

        # 其余情况沿支路回溯到有线号依据的接点。
        selected_name = selected.wire.get("wire_designation")
        declared_parent = selected.wire.get("branch_parent")
        searchable = line_family(selected_name) | {None, ""}
        a, b = edges[picked][1:3]
        pending = [(a, picked, (picked,), ends[1][0] if ends[1] else b),
                   (b, picked, (picked,), ends[0][0] if ends[0] else a)]
        seen = {(a, picked), (b, picked)}
        anchored_scopes = []
        for junction, incoming, route, terminal in pending:
            device_terminal = junction in device_terminals
            incident = nodes[junction]
            peers = {i: edges[i][0].wire for i in incident if i != incoming and i not in route}
            candidates = {wire.get("wire_designation") for wire in peers.values()} - {None, ""}
            if declared_parent:
                candidates.intersection_update({declared_parent})
            elif selected_name:
                candidates = {name for name in candidates
                              if name == selected_name or selected_name not in line_family(name)}
            candidates = candidates - {name for name in candidates
                                       if (line_family(name) - {name}) & candidates}
            if len(candidates) == 1:
                parent = next(iter(candidates))
                parent_edges = [i for i, wire in peers.items() if wire.get("wire_designation") == parent]
                parent_rays = {incident[i] for i in parent_edges}
                axis, _ = incident[incoming]
                goes_through = {(1-axis, -1), (1-axis, 1)} <= parent_rays
                anchored = any(peers[i].get("annot_marks") or leads_to_cross_entry(
                    i, junction, parent, inherited_entries.get(parent, set())) for i in parent_edges)
                distinct_parent = parent != selected_name
                if ((device_terminal and len(incident) >= 2)
                        or (len(incident) >= 3 and (distinct_parent or (anchored and goes_through)))):
                    result = downstream_scope(parent, junction, incoming, route)
                    if result is not None:
                        anchored_scopes.append((not anchored, len(route), parent, result[0], terminal))
                    continue
            if device_terminal:
                continue
            for i, wire in peers.items():
                other = opposite(i, junction)
                if ((other, i) not in seen and not wire.get("locked")
                        and wire.get("wire_designation") in searchable):
                    seen.add((other, i))
                    pending.append((other, i, (*route, i), terminal))
        if anchored_scopes:
            _, _, parent, covered, terminal = min(anchored_scopes, key=lambda scope: scope[:2])
            return branch_result(parent, covered, terminal)

        for root, downstream in (ends, ends[::-1]):
            if root is None or downstream is None:
                continue
            junction, incoming, root_route = root
            terminal, outgoing, end_route = downstream
            incident = nodes[junction]
            if len(incident) < 3 or terminal == junction:
                continue
            route = [picked, *root_route, *end_route]
            if any(edges[i][0].wire.get("locked") for i in route):
                continue
            nested = set()
            for i in incident:
                item = edges[i][0]
                end = _endpoint_key(item._points, junction[0], junction[1])
                designation = item.wire.get("wire_designation")
                if i == incoming or not designation or not item.wire.get("branch_parent"):
                    continue
                if ((end and item.wire.get("branch_child_end") == end)
                        or leads_to_cross_entry(i, junction, designation, cross_entries.get(designation, set()))):
                    nested.add(designation)
            if nested:
                names = nested
            else:
                axis, sign = incident[incoming]
                through = {(1-axis, -1), (1-axis, 1)}
                continued_ray = (axis, -sign)
                if continued_ray in incident.values():
                    picked_name = edges[incoming][0].wire.get("wire_designation")
                    if picked_name and any(ray == continued_ray and leads_to_cross_entry(
                            edge, junction, picked_name, main_cross_nodes) for edge, ray in incident.items()
                            if edges[edge][0].wire.get("wire_designation") == picked_name):
                        continue
                    # A terminal lead can run along the bus axis before turning
                    # toward the load. Its scope still ends at the actual junction.
                    if terminal not in loads or len(nodes[terminal]) != 1:
                        continue
                    route_edges = set(route)
                    if not (bent_edges & route_edges or any(
                            len(rays) == 2 and rays.keys() <= route_edges
                            and len({axis for axis, _ in rays.values()}) == 2
                            for rays in nodes.values())):
                        continue
                    through = {continued_ray}
                elif not through.issubset(incident.values()):
                    continue
                names = {edges[i][0].wire.get("wire_designation") for i in incident
                         if i != incoming and incident[i] in through
                         and not edges[i][0].wire.get("branch_parent")} - {None, ""}
                if not names and network_parent:
                    names = {network_parent}
            if len(names) != 1:
                continue
            parent = next(iter(names))
            result = downstream_scope(parent, junction, incoming, route)
            if result is None:
                continue
            covered, visited = result
            if not (len(loads & visited) > 1 and main_cross_nodes & visited):
                return branch_result(parent, covered, terminal)

        # 同轴接续、端子上的并线以及没有设备负载的支路，也可以基于实际连接点编号。
        local_ends = [follow(node, joined_ends) for node in edges[picked][1:3]]
        for root, downstream in (ends, ends[::-1], local_ends, local_ends[::-1]):
            if root is None or downstream is None:
                continue
            junction, incoming, root_route = root
            terminal, _, end_route = downstream
            incident = nodes[junction]
            if (terminal == junction or len(incident) < 2
                    or (len(incident) == 2 and junction not in loads and junction not in joined_ends)):
                continue
            route = {picked, *root_route, *end_route}
            names = {edges[i][0].wire.get("wire_designation") for i in incident if i not in route} - {None, ""}
            incoming_name = edges[incoming][0].wire.get("wire_designation")
            if incoming_name in names:
                parent = incoming_name
            elif names:
                parents = {name for name in names if not ((line_family(name) - {name}) & names)}
                parent = next(iter(parents)) if len(parents) == 1 else None
            else:
                parent = network_parent
            if parent is None:
                continue
            result = downstream_scope(parent, junction, incoming, route)
            if result is not None:
                return branch_result(parent, result[0], terminal)
        return None

    def split_connected_wire_at(self, wire, position):
        pieces = self._split_wire_at(wire, position)
        if pieces:
            left, right = pieces
            left.wire.setdefault("end_conn", {})["b"] = right.wire["uid"]
            right.wire.setdefault("end_conn", {})["a"] = left.wire["uid"]
            left.refresh()
            right.refresh()
        return pieces

    def _split_wire_at(self, w, p, idx=None, manual=False, *, insertion=None, undo_state=None):
        """把导线 w 在 p 处断成两根独立的导线（p 在路径内部）。

        manual=True 时表示用户明确执行打断命令，生成“中断点”，
        两段都记录中断点百分比，线束图据此把电缆分段。
        """
        if w.scene() is not self or w.wire.get("locked"):
            return False
        full = [QPointF(q) for q in w._points]
        if idx is None:
            idx = self._path_point_index(w, p)
        if idx is None or idx <= 0 or idx >= len(full):
            return False
        inner_a = inner_b = None
        if insertion:
            left, right = insertion
            part1, part2 = full[:idx], full[idx:]
            if not _same_pt(part1[-1], left["pos"], 0.15):
                part1.append(left["pos"])
            if not _same_pt(part2[0], right["pos"], 0.15):
                part2.insert(0, right["pos"])
            inner_b = {"el": left["item"].element["uid"], "pin": left["key"]}
            inner_a = {"el": right["item"].element["uid"], "pin": right["key"]}
        else:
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
                 if k not in ("points", "a", "b", "uid", "cross_ref", "cross_ref_pos",
                              "annot_offsets")}
        old_des = str(attrs.get("wire_designation") or "").strip()
        local_des = old_des
        # 跨页场景：本地这段可能没有线号（线号在另一页、靠跨接点/跨接块连通），
        # 回退到主窗口注入的网络线号，保证断开后仍会触发分段重设弹窗。
        if not old_des:
            resolver = getattr(self, "network_designation_resolver", None)
            if resolver is not None:
                try:
                    old_des = str(resolver(w) or "").strip()
                except Exception:
                    old_des = ""
        # 原线号应留在“原来带线标”的那一段，而不是固定留在 part1：
        # 导线点序可能是从右往左画的，否则左侧段会被清空、右侧段反而继承 W3。
        keep_first = True
        label_pos = None
        all_marks = w.wire.get("annot_marks")
        all_offsets = w.wire.get("annot_offsets")
        if isinstance(all_marks, list) and all_marks:
            try:
                label_pos = QPointF(float(all_marks[0][0]), float(all_marks[0][1]))
            except (TypeError, ValueError, IndexError):
                label_pos = None
        if label_pos is None and local_des:
            label_pos = w._annotation_mid()
        if label_pos is not None:
            d1 = _dist_to_polyline(part1, label_pos)
            d2 = _dist_to_polyline(part2, label_pos)
            if abs(d1 - d2) < 1e-6:
                # 线标正好落在断点上（自动线标通常在中点）：优先把原线号留在
                # 屏幕左侧（竖线则上侧）的那一段，符合“左侧那段保留原号”的预期。
                if abs(part1[0].x() - part2[0].x()) > 1e-6:
                    keep_first = part1[0].x() <= part2[0].x()
                else:
                    keep_first = part1[0].y() <= part2[0].y()
            else:
                keep_first = d1 <= d2
        # 显式线标：按落点所在段分配，避免两段都重复画同一个线标；
        # 拖动偏移与线标一一对应，按同一归属拆分到两段，避免错位。
        marks1, marks2 = None, None
        offs1, offs2 = [], []
        if isinstance(all_marks, list):
            marks1, marks2 = [], []
            for i, m in enumerate(all_marks):
                try:
                    q = QPointF(float(m[0]), float(m[1]))
                except (TypeError, ValueError, IndexError):
                    continue
                use_first = _dist_to_polyline(part1, q) <= _dist_to_polyline(part2, q)
                target = marks1 if use_first else marks2
                target.append([float(m[0]), float(m[1])])
                off = (all_offsets[i] if isinstance(all_offsets, list)
                       and i < len(all_offsets) else None)
                (offs1 if use_first else offs2).append(off)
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

        def _make(pts, ref_a, ref_b, with_xr, marks=None, offsets=None):
            body = list(pts)
            if ref_a is not None and body:
                body = body[1:]
            if ref_b is not None and body:
                body = body[:-1]
            data = dict(attrs)
            data.pop("_geom", None)
            data["uid"] = uuid.uuid4().hex
            data["a"] = dict(ref_a) if isinstance(ref_a, dict) else None
            data["b"] = dict(ref_b) if isinstance(ref_b, dict) else None
            data["points"] = [[round(q.x(), 1), round(q.y(), 1)] for q in body]
            if marks is not None:
                data["annot_marks"] = [list(m) for m in marks]
                if offsets:
                    data["annot_offsets"] = list(offsets)
            if with_xr and xr_name:
                data["cross_ref"] = xr_name
                data["cross_ref_format"] = text_format(w.wire.get("cross_ref_format"))
                if xr_pos:
                    data["cross_ref_pos"] = list(xr_pos)
            return WireItem(data, scene_ref=self)

        it1 = _make(part1, a_ref, inner_b, p1_has_xr, marks1, offs1)
        it2 = _make(part2, inner_a, b_ref, not p1_has_xr, marks2, offs2)
        # 持久连接标记只属于原线它自己那一侧的端头：另一侧是断口，
        # 若照抄过来会被当成“已接入”，断口端就不画悬空小叉、还会凭空多出连接点。
        for it, own_key in ((it1, "a"), (it2, "b")):
            if it.wire.get("branch_child_end") != own_key:
                it.wire.pop("branch_child_end", None)
            ec = it.wire.get("end_conn")
            if isinstance(ec, dict):
                ec = {k: v for k, v in ec.items() if k == own_key}
            if ec:
                it.wire["end_conn"] = ec
            else:
                it.wire.pop("end_conn", None)
            groups = it.wire.get("break_junction_ends") or {}
            if own_key in groups:
                it.wire["break_junction_ends"] = {own_key: groups[own_key]}
            else:
                it.wire.pop("break_junction_ends", None)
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
        # 中断断开后各段不得继续共用原线号：原线号只留在“原来带线标”的那一段，
        # 其余段先清空，由主窗口弹出“分段重设线号”窗口让用户逐段填写。
        if insertion:
            for segment in (it1, it2):
                if not segment.wire.get("net_id"):
                    segment.wire["net_id"] = uuid.uuid4().hex
                marks = segment.wire.get("annot_marks")
                if marks:
                    segment.wire["annot_marks"] = [
                        list(segment.nearest_on_path(QPointF(*m[:2])).toTuple()) for m in marks]
        if manual or insertion:
            if old_des:
                keep, drop = (it1, it2) if keep_first else (it2, it1)
                if not str(keep.wire.get("wire_designation") or "").strip():
                    keep.wire["wire_designation"] = old_des
                drop.wire["wire_designation"] = ""
                # 线号被清空的段不能再留下原线标的颜色/线径/位置，
                # 否则会出现“有标注位置、没有线号”的空壳线标（点不中、显示为空）。
                drop.wire.pop("annot_color", None)
                drop.wire.pop("annot_width", None)
                drop.wire.pop("annot_marks", None)
                drop.wire.pop("annot_offsets", None)
                # 换新的 net_id：清空线号的一段不再共享历史网络身份
                drop.wire["net_id"] = uuid.uuid4().hex
            else:
                it2.wire["net_id"] = uuid.uuid4().hex
        self.addItem(it1)
        self.addItem(it2)
        # 拆分后原线 uid 消失：别的导线持久指向它的连接标记（end_conn / aux_base）
        # 必须改指向“仍然包含该连接点”的那一段，否则原来挂在这根线上的支线会失去归属
        # （连接点消失、线号无法继承 → 显示“（未编号）”）。
        self._remap_wire_refs(w, [it1, it2])
        self.removeItem(w)
        it1.refresh()
        it2.refresh()
        if insertion and old_des:
            network = self.inline_network(drop)
            if keep not in network[0]:
                # 本段没有主标注时，实际主标注可能在同侧续线或跨页线上。
                if not all_marks:
                    def has_label(record):
                        return (record.get("wire_designation") == old_des
                                and bool(record.get("annot_marks")))
                    local, remote = network
                    if (any(has_label(it.wire) for it in local)
                            or any(has_label(row) for page, ids in remote.values()
                                   for row in page["wires"] if row.get("uid") in ids)):
                        keep, drop = drop, keep
                        keep.wire["wire_designation"] = old_des
                        keep.wire["net_id"], drop.wire["net_id"] = (
                            drop.wire["net_id"], keep.wire["net_id"])
                        for field in ("annot_width", "annot_color"):
                            if field in drop.wire:
                                keep.wire[field] = drop.wire[field]
                        keep.refresh()
                        network = self.inline_network(drop)
                self.set_inline_number(drop, "", undo_state, network=network)
                self.inline_wire_number_needed.emit(drop, old_des)
        if manual:
            if self._split_batch is not None:
                self._split_batch.append(([it1, it2], old_des))
            else:
                self.wire_split_done.emit([it1, it2], old_des)
        return [it1, it2]

    def _remap_wire_refs(self, old, segments):
        """原导线被拆分/替换后，把其它导线指向它的持久引用改指向新段。

        引用有两种：端点的 `end_conn`（画线接入的宿主导线）与辅助接线的
        `aux_base`（{"uid", "pos"}）。按引用点实际落在哪一段上来归属，
        保证断点另一侧的支线仍挂在本该挂的那一段上。
        """
        old_uid = str(old.wire.get("uid") or "")
        segments = [seg for seg in (segments or []) if seg.scene() is self]
        if not old_uid or not segments:
            return

        def _owner(pos):
            best = None
            for seg in segments:
                d = _dist_to_polyline(seg._points, pos)
                if best is None or d < best[0]:
                    best = (d, seg)
            return best[1] if best else segments[0]

        for it in self.items():
            if it is old or not isinstance(it, WireItem):
                continue
            changed = False
            conn = it.wire.get("end_conn")
            if isinstance(conn, dict) and old_uid in conn.values():
                conn = dict(conn)
                for k, v in list(conn.items()):
                    if v != old_uid:
                        continue
                    p = it._end_pos(k)
                    if p is None:
                        continue
                    conn[k] = str(_owner(p).wire.get("uid"))
                it.wire["end_conn"] = conn
                changed = True
            base = it.wire.get("aux_base")
            if isinstance(base, dict) and str(base.get("uid") or "") == old_uid:
                pos = base.get("pos")
                try:
                    p = QPointF(float(pos[0]), float(pos[1]))
                except (TypeError, ValueError, IndexError):
                    p = None
                if p is not None:
                    base = dict(base)
                    base["uid"] = str(_owner(p).wire.get("uid"))
                    it.wire["aux_base"] = base
                    changed = True
            if changed:
                it.refresh()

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

    def start_repeat_connect(self):
        """把选中导线的完整路径作为接线样板。"""
        wires = [it for it in self.selectedItems() if isinstance(it, WireItem)
                 and len(it._points) >= 2]
        if self.read_only or not wires:
            return False
        last = self._last_wire_click
        reference = next((wire for wire in wires if last and wire.wire["uid"] == last[0]), wires[0])
        pick = self._repeat_pick_pos if self.mode == "repeat_connect_pick" else None
        if pick is None and last and reference.wire["uid"] == last[0]:
            pick = QPointF(last[1], last[2])
        self._repeat_samples = self.wire_copy_selection(wires)
        run = self.wire_copy_selection([reference])
        ends = [(wire._points[index], wire._points[neighbor], wire.wire.get(key))
                for wire in run
                for key, index, neighbor in (("a", 0, 1), ("b", -1, -2))]
        outer = [end for end in ends if sum(_same_pt(end[0], other[0]) for other in ends) == 1]
        choices = outer or ends
        if pick is not None:
            anchor = min(choices, key=lambda end: (end[0] - pick).manhattanLength())
        else:
            anchor = next((end for end in choices if end[2]), choices[0])
        self._repeat_anchor = (anchor[0], anchor[1] - anchor[0])
        self.set_mode("repeat_connect")
        return True

    def wait_for_repeat_sample(self):
        self.clearSelection()
        self._last_wire_click = None
        self.set_mode("repeat_connect_pick")

    def _pick_repeat_sample(self, pos, *, toggle=False):
        wire = self._wire_at(pos, 8.0)
        if not toggle:
            self.clearSelection()
        self._repeat_pick_pos = None
        if wire is not None and len(wire._points) >= 2:
            wire.setSelected(not wire.isSelected())
            self._last_wire_click = None
            if wire.isSelected():
                self._repeat_pick_pos = QPointF(pos)
                self._last_wire_click = (wire.wire["uid"], pos.x(), pos.y())

    def repeat_key_event(self, event):
        """重复连接的按键优先于窗口快捷键与有焦点的控件。"""
        key = event.key()
        confirm = (self.mode == "repeat_connect_pick"
                   and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                   and event.modifiers() in (Qt.KeyboardModifier.NoModifier,
                                             Qt.KeyboardModifier.KeypadModifier))
        if self.mode not in REPEAT_CONNECT_MODES or (key != Qt.Key.Key_Escape and not confirm):
            return False
        event.accept()
        if event.type() == QEvent.Type.KeyPress:
            if confirm:
                self.start_repeat_connect()
            else:
                self.instance_highlight_cleared.emit()
                self.set_mode("select")
        return True

    def _repeat_pick_source(self, cursor):
        pin = self._pin_at(cursor)
        if pin is not None:
            point = QPointF(pin["pos"])
            host = self._wire_at(point, 0.8)
        else:
            snap, _ = self._wire_draw_snap_at(cursor)
            host = self._wire_at(snap, 0.8) if snap is not None else self._wire_at(cursor)
            point = (snap if snap is not None else self._grid_on_wire(host, cursor)
                     if host is not None else self._snap(cursor))
        if host is not None and (len(host._points) < 2 or _wire_at_break(host.wire, point)):
            host = None
        return point, pin, host

    def _repeat_routes(self, source, cursor):
        """整体平移样板，按出线侧镜像，保留全部折点及导线间距。"""
        origin, first_step = self._repeat_anchor
        vertical = abs(first_step.x()) <= 0.01
        axis = QPointF.y if vertical else QPointF.x
        steer = axis(cursor - source)
        flip = -1 if abs(steer) > 0.01 and steer * axis(first_step) < 0 else 1
        scale_x, scale_y = (1, flip) if vertical else (flip, 1)
        return [(sample, [source + QPointF((p.x() - origin.x()) * scale_x,
                                          (p.y() - origin.y()) * scale_y)
                          for p in sample._points]) for sample in self._repeat_samples]

    def _repeat_target(self, landing, preferred):
        search = QRectF(landing.x() - 1, landing.y() - 1, 2, 2)
        hosts = [it for it in self.items(search)
                 if isinstance(it, WireItem) and len(it._points) >= 2
                 and _dist_to_polyline(it._points, landing) <= 1e-6
                 and not _wire_at_break(it.wire, landing)]
        host = next((it for it in hosts if it.wire.get("uid") == preferred),
                    hosts[0] if hosts else None)
        return self._pin_at(landing, 1e-6), host

    def _repeat_attach_pin(self, pin, host, pos):
        if pin is None or self._pin_connected(pin, host):
            return
        uid = host.wire["uid"]
        if not any(isinstance(w, WireItem) and _wire_ref_pin(w.wire, pin)
                   and (w.wire.get("aux_base") or {}).get("uid") == uid for w in self.items()):
            return self._add_aux_wire(pin, host, pos, record_undo=False)

    def _repeat_click(self, cursor):
        if not self._repeat_samples or any(w.scene() is not self for w in self._repeat_samples):
            self.set_mode("select")
            return
        if self._repeat_source is None:
            self._repeat_source = self._repeat_pick_source(cursor)
            self._update_repeat_preview(cursor)
            return
        source, start_pin, source_host = self._repeat_source
        routes, valid = self._update_repeat_preview(cursor)
        if not valid:
            return
        before = self.page_state()
        targets = []
        for sample, path in routes:
            endpoints = [(start_pin, source_host) if _same_pt(pos, source, 1e-6)
                         else self._repeat_target(pos, sample.conn_host(key))
                         for key, pos in (("a", path[0]), ("b", path[-1]))]
            targets.append(endpoints)
        copies = {}
        for (sample, path), endpoints in zip(routes, targets):
            hosts = {}
            ends = []
            for key, pos, (pin, host) in zip(("a", "b"), (path[0], path[-1]), endpoints):
                if host is not None and host.scene() is self:
                    hosts[key] = host
                ends.append(pin if pin is not None and key not in hosts else {"pos": pos, "free": True})
            wire = self.add_wire(*ends, path[1:-1], endpoint_hosts=hosts, record_undo=False)
            if wire is None:
                self.restore_wires(before["wires"])
                self.cancel_repeat_preview()
                self.set_mode("select")
                return
            copies[sample.wire["uid"]] = wire
            for key, pos, (pin, _host) in zip(("a", "b"), (path[0], path[-1]), endpoints):
                if key in hosts:
                    self._repeat_attach_pin(pin, hosts[key], pos)
        for sample, _path in routes:
            wire = copies[sample.wire["uid"]]
            for key in ("a", "b"):
                host = copies.get(sample.conn_host(key))
                if host is not None and not wire.wire.get(key) and not wire.conn_host(key):
                    wire.wire.setdefault("end_conn", {})[key] = host.wire["uid"]
            wire.refresh()
        self.invalidate_wire_crossings()
        self.cancel_repeat_preview()
        self.push_page_undo(before, i18n.tr("重复连接"))

    def _update_repeat_preview(self, cursor):
        source = self._repeat_source[0]
        routes = self._repeat_routes(source, cursor)
        paths = [path for _sample, path in routes]
        valid = not any(self._line_seq_blocked(path) for path in paths)
        if valid:
            valid = not any(_polyline_overlaps(path, other)
                            for index, path in enumerate(paths) for other in paths[:index])
        self._repeat_preview = paths, valid
        ends = [point for path in paths for point in (path[0], path[-1])
                if not _same_pt(point, source, 1e-6)]
        point = min(ends, key=lambda p: (p - cursor).manhattanLength(), default=None)
        self._repeat_hover = (point if valid and point is not None
                              and any(self._repeat_target(point, None)) else None)
        self.update()
        return routes, valid

    def cancel_repeat_preview(self):
        self._repeat_source = None
        self._repeat_hover = None
        self._repeat_preview = None
        self.update()

    def _line_anchor(self):
        """画线当前锚点（最后一个折点，没有折点时用起点）。"""
        if self._line_pts:
            return self._line_pts[-1]
        if self._line_start is not None:
            return self._line_start.get("pos")
        return None

    def _line_would_be_blocked(self, extra=()):
        """画线候选（起点 + 已定折点 + 本次落点）是否不可落。

        两类都拒绝，预览与落点共用同一判定：
        1) 与已有导线同轴重叠（含被包含/部分重叠/跨端）；
        2) 这条线自己折返压回前面已画的段（例：右 10、左 5、右 10）。
        """
        seq = []
        if self._line_start is not None:
            p = self._line_start.get("pos")
            if p is not None:
                seq.append(QPointF(p))
        seq += [QPointF(p) for p in self._line_pts]
        seq += [QPointF(p) for p in extra if p is not None]
        return self._line_seq_blocked(seq)

    def _bend_landing_points(self, bend):
        """优先沿当前走向接到折点，若末段压线则尝试另一侧进入。"""
        anchor = self._line_anchor()
        direct = [bend]
        if (anchor is None or abs(anchor.x() - bend.x()) < 0.01
                or abs(anchor.y() - bend.y()) < 0.01
                or not self._line_would_be_blocked(direct)):
            return direct
        for elbow in (QPointF(anchor.x(), bend.y()), QPointF(bend.x(), anchor.y())):
            candidate = [elbow, bend]
            if not self._line_would_be_blocked(candidate):
                return candidate
        return direct

    def _line_seq_blocked(self, seq):
        """已拼好的画线序列是否不可落。

        三类都拒绝，预览与落点共用同一判定：
        1) 自身折返压线（同轴重叠）；
        2) 某个折点落回本线更早的段（连接到自身已画过的部分）；
        3) 与已有导线同轴重叠。
        """
        path = ortho_points(seq)
        return (_path_has_self_overlap(path)
                or _path_self_connected(path)
                or self._wire_overlap_blocked(path))

    def _axis_lock_point(self, anchor, p):
        """画线轴向容错：以锚点为起点，近似水平/垂直的落点自动拉直。

        只有横向位移为主（|dx| >= |dy|）时才锁定 y；纵向位移为主时才锁定 x，
        避免把斜线的两个分量都强行拉直。
        """
        if anchor is None or p is None:
            return p
        dx = p.x() - anchor.x()
        dy = p.y() - anchor.y()
        if abs(dy) <= AXIS_TOL and abs(dx) >= abs(dy):
            return QPointF(p.x(), anchor.y())
        if abs(dx) <= AXIS_TOL and abs(dy) > abs(dx):
            return QPointF(anchor.x(), p.y())
        return QPointF(p)

    def _finish_wire(self, end_pin=None):
        """结束当前画线：起点可为引脚或自由点，中途折点来自连续点击。"""
        start = self._line_start
        pts = []
        for p in self._line_pts:
            if not pts or abs(p.x() - pts[-1].x()) > 0.01 or abs(p.y() - pts[-1].y()) > 0.01:
                pts.append(p)
        if end_pin is not None:
            # 两种直角进入方向共用预览判定。镜像后默认拐向可能恰好压住原有线段。
            landing = self._bend_landing_points(end_pin["pos"])
            if self._line_would_be_blocked(landing):
                self.update()
                return None
            pts.extend(landing[:-1])
        self._line_start = None
        self._line_pts = []
        self._line_hover = None
        self._end_snap = None
        self._line_snap_is_bend = False
        if start is None:
            if len(pts) < 2:
                self.update()
                return None
        elif not pts and end_pin is None:
            self.update()
            return None
        w = self.add_wire(start, end_pin, pts, mode=self.mode, merge_ends=True)
        self.update()
        return w

    def _diagonal_wire_point(self, pos, pin, snapped, host):
        if pin is not None:
            return pin
        if snapped is not None:
            point = snapped
        elif host is not None:
            point = self._grid_on_wire(host, pos)
        else:
            point = self._snap(pos)
        return {"pos": point, "free": True}

    def _diagonal_wire_click(self, pos):
        pin = self._pin_at(pos)
        snapped, _ = self._wire_draw_snap_at(pos)
        endpoint = self._diagonal_wire_point(pos, pin, snapped, self._wire_at(pos, 10.0))
        if self._line_start is None:
            self._line_start = endpoint
        elif self.add_wire(self._line_start, endpoint, mode="line_diagonal", merge_ends=True):
            self._line_start = None
        self.update()

    # ---------- 绘制 ----------
    def reload_background(self):
        """背景图设置变更后重新读取并立即重绘。"""
        self._bg_cfg = canvas_background.load("schematic")
        self.update()

    def render_drawing_thumbnail(self, painter, target):
        frame = self.frame_rect
        if frame.isEmpty():
            return
        scale = min(target.width() / frame.width(), target.height() / frame.height())
        sheet = QRectF(0, 0, frame.width() * scale, frame.height() * scale)
        sheet.moveCenter(target.center())
        self._thumbnail_rendering = True
        try:
            self.render(painter, sheet, frame, Qt.AspectRatioMode.KeepAspectRatio)
        finally:
            self._thumbnail_rendering = False

    def drawBackground(self, painter, rect):
        pal = theme.canvas(theme.current())
        # 工作区底色与纸面区分：图纸外为灰/深色底，突出图框边界
        if self._thumbnail_rendering:
            painter.fillRect(rect, QColor(pal["paper"]))
        elif self.pdf_export_mode:
            # 导出固定白纸：不读取主题色、不画背景图
            painter.fillRect(rect, QColor("#ffffff"))
        else:
            painter.fillRect(rect, QColor(pal["workspace"]))
            # 背景图只放在图框之外的画布工作区；纸张与图框内保持干净。
            canvas_background.paint(
                painter, rect.united(self.sceneRect()), self._bg_cfg)
        fr, fi = self.frame_rect, self.frame_inner
        if fr.isNull() or fi is None:
            return

        if not self.pdf_export_mode and not self._thumbnail_rendering:
            # 纸面投影，让图纸像一张纸浮在工作区上
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(*pal["shadow"]))
            painter.drawRoundedRect(fr.adjusted(2, 3, 4, 6), 3, 3)
        painter.fillRect(fr, QColor("#ffffff") if self.pdf_export_mode
                         else QColor(pal["paper"]))

        # 导出 PDF：只画图框，不画背景网格（网格线打印出来是灰底噪点）
        if not self.pdf_export_mode and not self._thumbnail_rendering:
            # 图框内网格
            major = GRID * 5
            painter.setClipRect(fi)
            grid_minor = QColor(*pal["grid_minor"])
            grid_major = QColor(*pal["grid_major"])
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

        painter.save()
        if self._find_context_dimmed():
            painter.setOpacity(painter.opacity() * self.find_object_dim_opacity)
        self._draw_frame(painter)
        painter.restore()

    def _frame_ink(self, color):
        return _find_gray(color) if self._find_context_dimmed() else INK(color)

    def _draw_frame(self, painter):
        """EPLAN 风格图框：外框、内框、列号/行字母、标题栏、柜内柜外分隔线。"""
        fr, fi = self.frame_rect, self.frame_inner
        cfg = self.frame_cfg
        pen = QPen(self._frame_ink("#212121"), 1.6)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(fr)
        painter.setPen(QPen(self._frame_ink("#212121"), 1.0))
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
            divider_ink = self._frame_ink(d["color"] or self.divider_color)
            painter.setPen(QPen(divider_ink, 2.2))
            painter.drawLine(QPointF(fi.left(), d["y"]), QPointF(fi.right(), d["y"]))
            inside_top = d.get("inside_side") != "bottom"
            above, below = ("柜内", "柜外") if inside_top else ("柜外", "柜内")
            painter.setFont(f2)
            painter.setPen(QPen(self._frame_ink("#1565c0")))
            painter.drawText(QPointF(fi.left() + 8, d["y"] - 7),
                             drawing_languages.display(self, "schematic", above))
            painter.setPen(QPen(self._frame_ink("#2e7d32")))
            painter.drawText(QPointF(fi.left() + 8, d["y"] + 18),
                             drawing_languages.display(self, "schematic", below))
            title = drawing_languages.display(self, "schematic", d["cabinet_name"])
            if d["label"]:
                label = drawing_languages.display(self, "schematic", d["label"])
                if label:
                    title = f"{title} · {label}" if title else label
            if title:
                painter.setPen(QPen(divider_ink))
                x = fi.right() - 8 - painter.fontMetrics().horizontalAdvance(title)
                painter.drawText(QPointF(x, d["y"] - 7), title)

        # 标题栏：与线束图共用同一套 8 行 × 11 列版式（尺寸固定，不随文字变化）
        self._draw_title_block(painter)

    def title_block_layout(self, rect=None):
        """标题栏表格线 + 文字（与线束图同一套字段与行列结构）。

        返回 {"rect", "lines": [(x1,y1,x2,y2)], "texts": [(rect, text, pt, bold, align)]}。
        绘制与 PDF 导出共用同一份版式，避免漂移。
        """
        cfg = self.frame_cfg or {}
        tb = rect
        if tb is None:
            fi = self.frame_inner
            try:
                tb_w = float(cfg.get("tb_w") or 720.0)
                tb_h = float(cfg.get("tb_h") or 160.0)
            except (TypeError, ValueError):
                tb_w, tb_h = 720.0, 160.0
            tb_w = max(240.0, min(tb_w, fi.width() * 0.75))
            tb_h = max(160.0, min(tb_h, max(160.0, fi.height() * 0.5)))
            tb = QRectF(fi.right() - tb_w, fi.bottom() - tb_h, tb_w, tb_h)
        W, H = tb.width(), tb.height()
        if W < 8 or H < 8:
            return {"rect": tb, "lines": [], "texts": []}

        def px(f):
            return tb.left() + W * f

        def py(f):
            return tb.top() + H * f

        rows = (0.0, 0.1237, 0.2473, 0.3746, 0.4982, 0.6254, 0.7491, 0.8763, 1.0)
        cols = (0.0, 0.0549, 0.1109, 0.1658, 0.2887, 0.3546, 0.4435,
                0.5884, 0.6553, 0.7223, 1.0)
        scol = (0.0, 0.0659, 0.2217, 0.2887, 0.4435)
        lines = []
        texts = []

        def hline(y, x1, x2):
            lines.append((x1, y, x2, y))

        def vline(x, y1, y2):
            lines.append((x, y1, x, y2))

        base = max(4.2, min(9.0, H / 8.0 * 0.36))

        def field(key, *legacy):
            value = cfg.get(key)
            if value in (None, ""):
                for old in legacy:
                    value = cfg.get(old)
                    if value not in (None, ""):
                        break
            return str(value or "")

        def cell(r1, r2, c1, c2, text, bold=False, pt=None, align=None):
            rect = QRectF(px(c1), py(r1), px(c2) - px(c1), py(r2) - py(r1))
            texts.append((rect, str(text or ""), float(pt or base), bool(bold), align))

        # 外框
        hline(py(0), px(0), px(1))
        hline(py(1), px(0), px(1))
        vline(px(0), py(0), py(1))
        vline(px(1), py(0), py(1))

        # 更改记录表：表头 + 3 行数据，均分标题栏上部 4 行，消除上方空档
        ch = [rows[0] + (rows[4] - rows[0]) * k / 4.0 for k in range(5)]
        for f in cols[1:7]:
            vline(px(f), py(rows[0]), py(rows[4]))
        for r in ch[1:4]:
            hline(py(r), px(cols[0]), px(cols[6]))
        # 图纸名称 / 单位名称 / 图号
        vline(px(cols[6]), py(rows[0]), py(rows[8]))
        vline(px(cols[9]), py(rows[0]), py(rows[8]))
        hline(py(rows[2]), px(cols[9]), px(cols[10]))
        # 更改记录表与下方签署区的分界：整行贯通（含图纸名称下方与右侧空白列）
        hline(py(rows[4]), px(cols[0]), px(cols[10]))
        # 签署区：4 行 × 4 列（标签/值/标签/值）
        for f in scol[1:4]:
            vline(px(f), py(rows[4]), py(rows[8]))
        for r in rows[5:8]:
            hline(py(r), px(scol[0]), px(scol[4]))
        # 阶段标记 / 数量 / 比例 / 共X页 / 第X页
        vline(px(cols[7]), py(rows[4]), py(rows[8]))
        vline(px(cols[8]), py(rows[4]), py(rows[6]))
        # 「共 X 页 / 第 X 页」只保留上下边界，不在文字中间画横线
        for r in (rows[5], rows[6]):
            hline(py(r), px(cols[6]), px(cols[9]))
        span = cols[7] - cols[6]
        for k in (1.0 / 3.0, 2.0 / 3.0):
            vline(px(cols[6] + span * k), py(rows[5]), py(rows[6]))

        cell(rows[5], rows[6], cols[6], cols[6] + span / 3.0,
             field("stage", "stage_mark"), pt=base, align="center")
        # 更改记录数据行：表头一行 + 3 行数据
        for i, (_, label) in enumerate(FRAME_CHANGE_COLUMNS):
            cell(ch[0], ch[1], cols[i], cols[i + 1], i18n.tr(label), pt=base)
        for row, keys in enumerate(FRAME_CHANGE_ROWS, start=1):
            for i, key in enumerate(keys):
                cell(ch[row], ch[row + 1], cols[i], cols[i + 1], field(key), pt=base)
        # 图纸名称（放大加粗）/ 单位名称 / 图号
        title = field("drawing_name") or field("project") or str(self.page_name or "")
        cell(rows[0], rows[4], cols[6], cols[9], title,
             bold=True, pt=base * 1.8, align="center")
        cell(rows[0], rows[2], cols[9], cols[10], field("company"),
             pt=base, align="center")
        cell(rows[2], rows[4], cols[9], cols[10], field("drawing_no"),
             pt=base, align="center")
        # 签署区 4 行（校对=checker，审核=reviewer，与线束图一致）
        sign_rows = (
            ("designer", "设计", "process", "工艺"),
            ("drafter", "制图", "standard", "标准"),
            ("checker", "校对", "approver", "批准"),
            ("reviewer", "审核", "date", "日期"),
        )
        for i, (k1, l1, k2, l2) in enumerate(sign_rows):
            r1, r2 = rows[4 + i], rows[5 + i]
            cell(r1, r2, scol[0], scol[1], i18n.tr(l1), pt=base)
            cell(r1, r2, scol[1], scol[2], field(k1, "proofreader"),
                 pt=base)
            cell(r1, r2, scol[2], scol[3], i18n.tr(l2), pt=base)
            cell(r1, r2, scol[3], scol[4], field(k2), pt=base)
        # 阶段标记 / 数量 / 比例
        cell(rows[4], rows[5], cols[6], cols[7], i18n.tr("阶段标记"),
             pt=base, align="center")
        cell(rows[4], rows[5], cols[7], cols[8], i18n.tr("数量"), pt=base)
        cell(rows[4], rows[5], cols[8], cols[9], i18n.tr("比例"), pt=base)
        cell(rows[5], rows[6], cols[7], cols[8], field("quantity"),
             pt=base, align="center")
        cell(rows[5], rows[6], cols[8], cols[9], field("ratio", "scale"),
             pt=base, align="center")
        # 共 X 页 / 第 X 页
        pages_total = field("pages_total", "page_total") or "1"
        page_no = field("page_no") or "1"
        cell(rows[6], rows[8], cols[6], cols[7],
             i18n.trf("共 {n} 页", n=pages_total), pt=base, align="center")
        cell(rows[6], rows[8], cols[7], cols[9],
             i18n.trf("第 {n} 页", n=page_no), pt=base, align="center")
        # 备注使用标题栏右下角原有空区，每行单独布局，画布、PDF 和 DXF 共用。
        remark = field("title_remark")
        if remark:
            font = QFont("Microsoft YaHei")
            font.setPointSizeF(base)
            fm = QFontMetricsF(font)
            note_width = max(1.0, px(cols[10]) - px(cols[9]) - 5)
            note_height = py(rows[8]) - py(rows[4])
            line_count = max(1, int(note_height / (fm.height() + 3)))
            wrapped = []
            option = QTextOption()
            option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
            for paragraph in remark.splitlines():
                if not paragraph:
                    wrapped.append("")
                else:
                    layout = QTextLayout(paragraph, font)
                    layout.setTextOption(option)
                    encoded = paragraph.encode("utf-16-le")
                    layout.beginLayout()
                    while len(wrapped) <= line_count:
                        line = layout.createLine()
                        if not line.isValid():
                            break
                        line.setLineWidth(note_width)
                        start = line.textStart() * 2
                        end = start + line.textLength() * 2
                        wrapped.append(encoded[start:end].decode("utf-16-le").strip())
                    layout.endLayout()
                if len(wrapped) > line_count:
                    break
            if len(wrapped) > line_count:
                wrapped[line_count - 1] = fm.elidedText(
                    wrapped[line_count - 1] + "…", Qt.TextElideMode.ElideRight, note_width)
            step = (rows[8] - rows[4]) / line_count
            for i, text in enumerate(wrapped[:line_count]):
                top = rows[4] + step * i
                cell(top, top + step, cols[9], cols[10], text, pt=base)
        return {"rect": tb, "lines": lines, "texts": texts}

    def _draw_title_block(self, painter):
        """绘制标题栏：固定单元格 + 自动缩字号/省略，文字不压框线。"""
        layout = self.title_block_layout()
        tb = layout["rect"]
        painter.setPen(QPen(self._frame_ink("#212121"), 1.2))
        background = INK("#ffffff")
        if theme.current() == "lightgray" and not self.pdf_export_mode:
            background = QColor(theme.canvas("lightgray")["paper"])
        painter.setBrush(QBrush(background))
        painter.drawRect(tb)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(self._frame_ink("#212121"), 1.0))
        for x1, y1, x2, y2 in layout["lines"]:
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        for rect, text, pt, bold, align in layout["texts"]:
            if not str(text or "").strip():
                continue
            tracking = 1.2 if self.pdf_export_mode and bold else 0.0
            text, size = _fit_frame_text(rect, text, pt, bold, tracking)
            font = _frame_text_font(size, bold, tracking)
            painter.setFont(font)
            painter.setPen(QPen(self._frame_ink("#212121")))
            flags = Qt.AlignmentFlag.AlignVCenter
            flags |= (Qt.AlignmentFlag.AlignHCenter if align == "center"
                      else Qt.AlignmentFlag.AlignLeft)
            pad_l, pad_r = (2.0, 2.0) if align == "center" else (3.0, 2.0)
            painter.drawText(rect.adjusted(pad_l, 1.0, -pad_r, -1.0), flags, text)

    def drawForeground(self, painter, rect):
        """前景绘制：正式版说明 + CAD 框选矩形 + line 模式下的悬停/预览线。"""
        if self._thumbnail_rendering:
            self._draw_junction_dots(painter)
            return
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
        if self._glue_choice:
            self._draw_glue_choice(painter)
        if self.mode == "repeat_connect":
            if self._repeat_preview and self._repeat_preview[0]:
                paths, valid = self._repeat_preview
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                color = INK("#2e7d32" if valid else "#9e9e9e")
                color.setAlphaF(0.30)
                painter.setPen(QPen(color, 1.8, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                for path in paths:
                    painter.drawPolyline(QPolygonF(path))
            if self._repeat_hover is not None:
                point = self._repeat_hover
                painter.setPen(QPen(INK("#2e7d32"), 1.2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(QRectF(point.x() - 5, point.y() - 5, 10, 10))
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

        # 中断点模式：悬停吸附反馈 → 在“将要断开的网格点”画一个红圈（连接点处为橙圈）
        if self.mode == "wire_break" and self._break_snap is not None:
            sp = self._break_snap["pt"]
            kind = self._break_snap.get("kind")
            if kind == "junction":
                color = INK("#fb8c00")
            elif kind == "pin_conn":
                color = INK("#2e7d32")     # 点位-导线连接：绿色高亮
            else:
                color = INK("#c62828")
            fill = QColor(color)
            fill.setAlpha(60)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(color, 2.0))
            painter.setBrush(QBrush(fill))
            painter.drawEllipse(sp, 6.0, 6.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawEllipse(sp, 1.6, 1.6)

        # 点位被拦在导线交叉处：红色虚线圆 + 文字提示（拖到/放到十字或 T 型交叉处时可见）
        if self._point_cross_hint is not None:
            cp = self._point_cross_hint
            color = INK("#d32f2f")
            fill = QColor(color)
            fill.setAlpha(28)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(color, 1.6, Qt.PenStyle.DashLine))
            painter.setBrush(QBrush(fill))
            painter.drawEllipse(cp, 10.0, 10.0)
            f = QFont()
            f.setPointSizeF(8.0)
            painter.setFont(f)
            painter.setPen(QPen(color))
            painter.drawText(QRectF(cp.x() - 80, cp.y() + 13, 160, 16),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                             i18n.tr("交叉处不能放置点位"))

        # 多引脚插头/整件：有引脚已接入导线 → 本体锁定拖动，红色禁止框 + 文字提示
        if self._device_lock_hint is not None:
            lp, reason = self._device_lock_hint
            color = INK("#d32f2f")
            fill = QColor(color)
            fill.setAlpha(24)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(color, 1.8, Qt.PenStyle.DashLine))
            painter.setBrush(QBrush(fill))
            painter.drawEllipse(lp, 16.0, 16.0)
            painter.drawLine(QPointF(lp.x() - 11, lp.y() - 11),
                             QPointF(lp.x() + 11, lp.y() + 11))
            f = QFont()
            f.setPointSizeF(8.0)
            painter.setFont(f)
            painter.setPen(QPen(color))
            painter.drawText(QRectF(lp.x() - 110, lp.y() + 19, 220, 16),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                             reason)

        # 元件拖动松手时会造成导线重叠 → 已退回原位：红色禁止框 + 文字提示
        if self._move_reject_hint is not None:
            rp = self._move_reject_hint
            color = INK("#d32f2f")
            fill = QColor(color)
            fill.setAlpha(24)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(color, 1.8, Qt.PenStyle.DashLine))
            painter.setBrush(QBrush(fill))
            painter.drawEllipse(rp, 16.0, 16.0)
            painter.drawLine(QPointF(rp.x() - 11, rp.y() - 11),
                             QPointF(rp.x() + 11, rp.y() + 11))
            f = QFont()
            f.setPointSizeF(8.0)
            painter.setFont(f)
            painter.setPen(QPen(color))
            painter.drawText(QRectF(rp.x() - 130, rp.y() + 19, 260, 16),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                             i18n.tr("移动后会与已有导线重叠，已退回原位"))

        # 拖动被拒绝时显示具体原因。
        if self._edge_hint is not None:
            ep, edge_text = self._edge_hint
            color = INK("#d32f2f")
            fill = QColor(color)
            fill.setAlpha(24)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(color, 1.8, Qt.PenStyle.DashLine))
            painter.setBrush(QBrush(fill))
            painter.drawEllipse(ep, 14.0, 14.0)
            painter.drawLine(QPointF(ep.x() - 10, ep.y() - 10),
                             QPointF(ep.x() + 10, ep.y() + 10))
            f = QFont()
            f.setPointSizeF(8.0)
            painter.setFont(f)
            painter.setPen(QPen(color))
            painter.drawText(QRectF(ep.x() - 140, ep.y() + 18, 280, 16),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                             edge_text)

        # 画线时捕捉线端或折点，用同一蓝色方框提示准确落点。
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

        # 矩形 / 椭圆 / 箭头工具：拖拽中的预览（线色/线型/填充色与生成后的图形一致）
        if self._shape_start is not None and self._shape_end is not None:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            r = QRectF(self._shape_start, self._shape_end).normalized()
            dw = self.default_wire
            pen = QPen(INK(self.default_shape_color),
                       float(dw.get("line_width", 1.6) or 1.6))
            apply_line_style(pen, dw.get("line_type") or "solid", dw.get("line_spacing"))
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self.mode == "arrow":
                s, e = self._shape_start, self._shape_end
                painter.drawLine(s, e)
                length = math.hypot(e.x() - s.x(), e.y() - s.y())
                if length >= 1.0:
                    head = min(10.0, max(4.0, length * 0.9))
                    ang = math.atan2(e.y() - s.y(), e.x() - s.x())
                    spread = 0.42
                    p1 = QPointF(e.x() - math.cos(ang - spread) * head,
                                 e.y() - math.sin(ang - spread) * head)
                    p2 = QPointF(e.x() - math.cos(ang + spread) * head,
                                 e.y() - math.sin(ang + spread) * head)
                    hp = QPainterPath()
                    hp.moveTo(e)
                    hp.lineTo(p1)
                    hp.lineTo(p2)
                    hp.closeSubpath()
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QBrush(INK(dw.get("color") or "#212121")))
                    painter.drawPath(hp)
            elif self.mode == "ellipse":
                painter.drawEllipse(r)
            else:
                painter.drawRect(r)

        # terminal_place 模式：光标旁显示下一个待放置的端子点位
        if self.mode == "terminal_place":
            self._draw_terminal_hint(painter)

        # line 模式：悬停引脚高亮 + 预览（折线直角 + 轴向引导）
        if self.mode not in WIRE_DRAW_MODES:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 与任意引脚/点位同高或同列：虚线辅助线贯穿对齐方向（仅提示，不影响落点/吸附）
        painter.setPen(QPen(INK("#fb8c00"), 1.2, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._wire_align_guide is not None:
            gy, gx1, gx2 = self._wire_align_guide
            painter.drawLine(QPointF(gx1 - 14, gy), QPointF(gx2 + 14, gy))
        if self._wire_align_guide_v is not None:
            gx, gy1, gy2 = self._wire_align_guide_v
            painter.drawLine(QPointF(gx, gy1 - 14), QPointF(gx, gy2 + 14))
        # 悬停引脚高亮
        diagonal = self.mode == "line_diagonal"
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
            if diagonal:
                self._line_overlap_blocked = False
                self._draw_line_hud(painter)
            return
        seq = []
        if self._line_start is not None:
            s = self._line_start
            if s.get("free"):
                seq.append(s["pos"])
            else:
                seq.append(s["pos"])
        seq += self._line_pts
        if diagonal:
            endpoint = self._diagonal_wire_point(self._mouse_pos, self._line_hover, self._end_snap,
                                                 self._line_on_wire)
            seq.append(endpoint["pos"])
        elif self._line_hover is not None:
            seq.extend(self._bend_landing_points(self._line_hover["pos"]))
        elif self._end_snap is not None:
            seq.extend(self._bend_landing_points(self._end_snap)
                       if self._line_snap_is_bend else [self._end_snap])
        elif self._line_on_wire is not None:
            # 与落笔一致：落在宿主上并保证末段垂直（T 型接入）
            land = QPointF(self._grid_on_wire(self._line_on_wire,
                                              self._snap(self._mouse_pos)))
            seq.extend(self._landing_elbow(self._line_on_wire, land,
                                           self._line_anchor()))
            seq.append(land)
        else:
            # 预览点与落点一致：同样套用轴向容错
            seq.append(self._axis_lock_point(self._line_anchor(),
                                             self._snap(self._mouse_pos)))
        # 预览与落点同一判定：折返自压 / 与已有导线同轴重叠时提前给出“不可落”反馈
        self._line_overlap_blocked = (self._wire_overlap_blocked(seq) or self._diagonal_overlap_blocked(seq)
                                      if diagonal else self._line_seq_blocked(seq))
        wire_ink = INK(self.default_wire["color"])
        pen_col = QColor("#9e9e9e") if self._line_overlap_blocked else wire_ink
        pen = QPen(pen_col, float(self.default_wire.get("line_width") or 1.6))
        apply_line_style(pen, self.default_wire.get("line_type") or "solid",
                         self.default_wire.get("line_spacing"))
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if diagonal:
            painter.drawLine(seq[0], seq[-1])
        else:
            painter.drawPath(ortho_path(seq))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(wire_ink))
        for p in self._line_pts:
            painter.drawEllipse(p, 2.4, 2.4)
        if self._line_overlap_blocked and seq:
            self._draw_blocked_mark(painter, seq[-1])
        self._draw_line_hud(painter)

    def _draw_blocked_mark(self, painter, p):
        """不可落点标记：红圈 + 斜杠（屏幕尺寸恒定）。"""
        inv = 1.0 / self._view_scale()
        r = 6.0 * inv
        painter.setPen(QPen(QColor("#c62828"), 1.6 * inv))
        painter.setBrush(QBrush(QColor(255, 255, 255, 200) if not DARK_CANVAS
                                else QColor(30, 36, 44, 200)))
        painter.drawEllipse(p, r, r)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(p.x() - r * 0.7, p.y() + r * 0.7),
                         QPointF(p.x() + r * 0.7, p.y() - r * 0.7))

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
        if self._line_overlap_blocked:
            tag, tag_col = i18n.tr("折返自压 / 连接到自己 / 与已有导线重叠 · 不能落线"), QColor("#c62828")
        elif self._line_hover is not None:
            tag, tag_col = i18n.tr("引脚吸附 · 点击即接线"), QColor("#1565c0")
        elif self._end_snap is not None:
            tag = i18n.tr("折点吸附 · 点击即接线" if self._line_snap_is_bend else "端点吸附 · 自动相连")
            tag_col = QColor("#1565c0")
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
        elif self.mode == "line_diagonal":
            step = i18n.tr("第 2 步：单击确定终点，完成斜线")
        else:
            n = len(self._line_pts)
            step = (i18n.trf("第 2 步：已加 {n} 个折点 · 继续单击加折点，", n=n)
                    + i18n.tr("双击或右键结束"))
        f1 = QFont()
        f1.setPointSizeF(max(6.0, 8.6 * inv))
        f1.setBold(True)
        fm1 = QFontMetricsF(f1)
        pad_x, pad_y = 14 * inv, 5 * inv
        w = fm1.horizontalAdvance(step) + pad_x + 10 * inv
        h = fm1.height() + pad_y * 2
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
        painter.setFont(f1)
        painter.setPen(QPen(INK("#1b2430")))
        painter.drawText(r1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, step)

    # ---------- 连接点 / 交叉点框选 ----------
    def _draw_junction_dots(self, painter):
        """并线 / 分支处的实心连接点（判定见 `_junction_dot_points`）。"""
        pts = self._junction_dot_points(with_color=True)
        connected = self.connected_pin_refs()
        if not pts and not connected:
            return
        painter.save()
        base_opacity = painter.opacity()
        if self._find_context_dimmed():
            painter.setOpacity(painter.opacity() * self.find_dim_opacity)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        for p, color in pts:
            painter.setBrush(QBrush(_find_gray(color) if self._find_context_dimmed() else color))
            painter.drawEllipse(p, 3.0, 3.0)
        if self._find_context_dimmed():
            painter.setOpacity(base_opacity * self.find_object_dim_opacity)
        # 只用已建立的引脚引用覆盖点位的内圈，防止上层导线把绿色切成两半。
        owners = {uid for uid, _ in connected}
        if owners:
            painter.setBrush(QBrush(self.connected_pin_ink()))
            for item in self.items():
                if not isinstance(item, DeviceItem) or not item.isVisible():
                    continue
                uid = item.element.get("uid")
                if uid not in owners:
                    continue
                custom = (item._custom_symbol or item._variant == "terminal"
                          or getattr(item, "_force_terminal_style", False))
                radius = max(0.5, item._pin_radius() - 0.6) if custom else 2.6
                for key, point, _ in item.pin_points():
                    if (uid, key) in connected:
                        painter.drawEllipse(point, radius, radius)
        painter.restore()

    def _junction_dot_points(self, *, with_color=False):
        """并线 / 分支处实心连接点的位置列表（绘制与断言共用同一判定）。

        导线在连接点被拆成多根独立线后，各段端点重合在同一位置；
        这里按端点聚类重新画出实心点，表示“这些线在电气上是连在一起的”。
        纯十字交叉（没有端点落在交点）不会画点。

        连接依据与连接点同源：**只看持久标记 `end_conn`**。两端点重合但都没
        画线接入过（例如拖动/移动后恰好碰在一起）不画点，否则拖动就会凭空
        画出连接点——这是用户反复反馈的那个“拖动后又出现连接点”。
        断口端不参与聚类：中断后断点是悬空端点（小叉），不是连接点；
        剔除断口端后仍需 ≥3 根线在此相接才画点（拐角两根续接不画）。
        """
        buckets = {}
        pin_colors = {}
        pts = []
        items = self.items()
        block_colors = {it.element.get("uid"): it.pin_color_connected()
                        for it in items if isinstance(it, CrossBlockItem)}
        hidden_pins = {(it.element.get("uid"), key)
                       for it in items if isinstance(it, CrossBlockItem)
                       for key in it.hidden_pins()}
        connected_color = self.connected_pin_ink()
        for it in items:
            if not isinstance(it, WireItem) or len(it._points) < 2:
                continue
            for k in ("a", "b"):
                p = it._end_pos(k)
                if p is None:
                    continue
                ref = it.wire.get(k)
                if (isinstance(ref, dict) and ref.get("el")
                        and (ref["el"], ref.get("pin")) not in hidden_pins):
                    color = block_colors.get(ref["el"], connected_color)
                    pin_colors[(round(p.x(), 1), round(p.y(), 1))] = color
                    if not it.isSelected() and not it.wire.get("aux_base"):
                        pts.append((QPointF(p), color))
                if it._at_break(it, p):
                    # 断口端不是连接点：按悬空端点（小叉）绘制，不参与并线聚类
                    continue
                key = (int(round(p.x() / 4.0)), int(round(p.y() / 4.0)))
                b = buckets.get(key)
                if b is None:
                    b = buckets[key] = {"ends": [], "pt": QPointF(p)}
                b["ends"].append((it, k))
        for b in buckets.values():
            ends = b["ends"]
            # 连接点只属于“多根线在此相接”：拐角（两根线端点续接）不画点；
            # 断口端已在上面的聚类里剔除，若被中断后只剩 ≤2 根仍相连，同样不画。
            if len({id(it) for it, _k in ends}) < 3:
                continue
            uids = {str(it.wire.get("uid")) for it, _k in ends}
            linked = False
            for it, k in ends:
                v = WireItem._conn_value(it, k)
                if v is None:
                    continue
                if not isinstance(v, str) or v in uids:
                    linked = True       # 旧数据只记 True；或确实指向同簇某根线
                    break
            if linked:
                p = b["pt"]
                color = pin_colors.get((round(p.x(), 1), round(p.y(), 1)))
                if color is None:
                    color = self.wire_junction_ink(it for it, _ in ends)
                pts.append((p, color))
        return pts if with_color else [p for p, _ in pts]

    def _arc_at(self, pos):
        """命中画出来的半圆，即使指针离开原线段的选区。"""
        radius = ARC_R + 3.0
        region = QRectF(pos.x() - radius, pos.y() - radius, 2 * radius, 2 * radius)
        best = None
        for wire in self.items(region, Qt.ItemSelectionMode.IntersectsItemBoundingRect):
            if not isinstance(wire, WireItem):
                continue
            if wire._crossings_dirty:
                wire._compute_crossings()
            for crossing in wire._crossings:
                if not crossing["arc"]:
                    continue
                x, y = crossing["pt"]
                dx, dy = pos.x() - x, pos.y() - y
                distance = math.hypot(dx, dy)
                outside = dx if crossing["side"] == "v" else dy
                error = abs(distance - ARC_R)
                if distance <= 2.0 or (outside <= 2.0 and error <= 3.0):
                    score = min(distance, error)
                    if best is None or score < best[0]:
                        best = (score, wire, crossing["key"])
        return (best[1], best[2]) if best else None

    def _clear_sel_crossings(self):
        for wire in self.items():
            if isinstance(wire, WireItem) and (wire._sel_crossing or wire._boxed_crossings):
                wire._sel_crossing = None
                wire._boxed_crossings.clear()
                wire.update()

    def _select_crossings_in(self, rect):
        """框选圆弧只标记绘制它的一根线，防止同一弧被旋转两次。"""
        for wire in self.items():
            if not isinstance(wire, WireItem):
                continue
            if wire._crossings_dirty:
                wire._compute_crossings()
            keys = {c["key"] for c in wire._crossings
                    if c["arc"] and rect.contains(QPointF(*c["pt"]))}
            if wire._boxed_crossings != keys:
                wire._boxed_crossings = keys
                wire.update()

    def _apply_rubberband_selection(self, rect, touching, add):
        """框选只做选中：按图元真实 shape 判定，异常按图元隔离，绝不删除/隐藏。

        touching=True（左上拖）→ 相交即选中；touching=False（右下拖）→ 完全包含才选中。
        Qt 的“完全包含”会先看图元外扩后的 boundingRect（DeviceItem 外扩 60/42px
        以容纳针脚号/标题），框住符号本体时仍会被判“未包含”，因此这里统一按
        shape() 补选，保证“框住元件即选中元件”，且文字/说明框只参与选中。
        """
        path = QPainterPath()
        path.addRect(rect)
        mode = (Qt.ItemSelectionMode.IntersectsItemShape if touching
                else Qt.ItemSelectionMode.ContainsItemShape)
        self.setSelectionArea(path, Qt.ItemSelectionOperation.ReplaceSelection, mode)
        for it in list(self.items()):
            if it.isSelected():
                continue
            if it.parentItem() is not None or it.scene() is not self:
                continue
            if not (it.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsSelectable):
                continue
            try:
                shape = it.sceneTransform().map(it.shape())
                hit = path.intersects(shape) if touching else path.contains(shape)
            except Exception:      # noqa: BLE001
                # 单个图元形状异常只跳过该图元，不中断框选
                continue
            if hit:
                it.setSelected(True)
        # Ctrl 框选：保留框选前已选中的对象（追加而不是替换）
        for it in self._rubberband_base_sel:
            if it.scene() is self:
                it.setSelected(True)
        # 交叉点不是独立图元：框选矩形内的交叉点一并选中（蓝色圈提示，右键可改圆弧方向）
        self._select_crossings_in(rect)

    # ---------- 交互 ----------
    def mousePressEvent(self, event):
        if getattr(self, "read_only", False):
            # 读档查看：画布只读，不放置 / 不连线 / 不框选
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self.selected_cross_table is not None:
            point = self.selected_cross_table.mapFromScene(event.scenePos())
            if not self.selected_cross_table.pin_remark_table_at(point):
                self.select_cross_table(None)
        # 新的按下动作开始，清掉上次拖动的提示。
        self._point_cross_hint = None
        self._device_lock_hint = None
        self._move_reject_hint = None
        self._edge_hint = None
        mode = self.mode
        if mode == "repeat_connect_pick" and event.button() == Qt.MouseButton.LeftButton:
            self._pick_repeat_sample(event.scenePos(),
                                     toggle=bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
            event.accept()
            return
        if mode == "repeat_connect" and event.button() == Qt.MouseButton.LeftButton:
            self._repeat_click(event.scenePos())
            event.accept()
            return
        # 点击画布空白处 → 清除元件列表的紫色定位高亮（保持展开状态）
        if (mode == "select" and event.button() == Qt.MouseButton.LeftButton
                and self.itemAt(event.scenePos(), QTransform()) is None):
            self.instance_highlight_cleared.emit()
        # 连接点预选：点空白或别处时清除（点连接点本身由 WireItem 重新登记）
        if (mode == "select" and event.button() == Qt.MouseButton.LeftButton
                and self._junction_pick is not None
                and self.junction_at(event.scenePos(), 8.0) is None):
            self._junction_pick = None
        # 选择 / 矩形 / 椭圆 / 文字 / 跨接块：按下即记录页面快照，
        # 松开时如内容有变化（拖动、新建图形、编辑属性等）统一入撤销栈
        self._mouse_snap_before = None
        self._mouse_drag_markers = None
        if event.button() == Qt.MouseButton.LeftButton and mode in (
                "select", "rect", "ellipse", "text", "crossblock"):
            self._mouse_snap_before = self.page_state()
        if mode == "line_diagonal" and event.button() == Qt.MouseButton.LeftButton:
            self._diagonal_wire_click(event.scenePos())
            event.accept()
            return
        if mode == "line" and event.button() == Qt.MouseButton.LeftButton:
            pos = event.scenePos()
            hit = self._pin_at(pos)
            end_snap, is_bend = self._wire_draw_snap_at(pos)
            on_wire = self._wire_at(pos, 10.0)
            if self._line_start is None and not self._line_pts:
                # 起点：优先引脚，其次线束端点/已有连线（并线），最后空白自由点
                if hit is not None:
                    # 只有点中圆点并且圆心落在导线上，才询问是否直接接入。
                    item = hit["item"]
                    detached = self._detached_contacts(item, hit["key"])
                    radius = item._pin_radius() if isinstance(item, DeviceItem) else item.pin_radius
                    contact = (self._wire_at(hit["pos"], 0.15)
                               if math.hypot(pos.x() - hit["pos"].x(),
                                             pos.y() - hit["pos"].y()) <= radius else None)
                    if detached or (contact is not None and len(contact._points) >= 2
                                    and not self._pin_connected(hit, contact)):
                        message = ("点位 “{key}” 与一根导线重叠但尚未连接，\n"
                                   "是否将该点位连接到这根导线上？"
                                   if isinstance(item, DeviceItem) and item.is_point else
                                   "引脚 “{key}” 与一根导线重叠但尚未连接，\n"
                                   "是否将该引脚连接到这根导线上？")
                        ans = QMessageBox.question(
                            None, i18n.tr("连接到导线"),
                            i18n.trf(message, key=hit["key"]),
                            QMessageBox.StandardButton.Yes
                            | QMessageBox.StandardButton.No,
                            QMessageBox.StandardButton.Yes)
                        if detached:
                            if ans == QMessageBox.StandardButton.Yes:
                                self._restore_detached_contacts(item, detached)
                            event.accept()
                            return
                        if ans == QMessageBox.StandardButton.Yes:
                            self.connect_pin_to_wire(hit, contact)
                            self.update()
                            event.accept()
                            return
                    self._line_start = hit
                elif end_snap is not None:
                    self._line_start = {"pos": QPointF(end_snap), "free": True}
                elif on_wire is not None:
                    # 起点落在已有导线上 → 吸附到该线上的最近网格点（起点必须在网格上）
                    self._line_start = {
                        "pos": QPointF(self._grid_on_wire(on_wire, pos)), "free": True}
                else:
                    self._line_start = {"pos": self._snap(pos), "free": True}
            elif hit is not None:
                # 终点落在引脚上，结束本段
                self._finish_wire(hit)
            elif end_snap is not None:
                cand = self._bend_landing_points(end_snap) if is_bend else [end_snap]
                if not self._line_would_be_blocked(cand):
                    self._line_pts.extend(cand)
                    self._finish_wire(None)
            elif on_wire is not None:
                # 终点落在已有连线上 → T 型接入，结束本段。
                # 接入段必须垂直于宿主：否则末段会与宿主共线重叠，且拐点会被误判成交叉。
                land = QPointF(self._grid_on_wire(on_wire, pos))
                anchor = self._line_anchor()
                cand = self._landing_elbow(on_wire, land, anchor) + [land]
                if not self._line_would_be_blocked(cand):
                    self._line_pts.extend(cand)
                    self._finish_wire(None)
            else:
                # 继续添加直角折点；共线的中途点先接受，落线后由简化逻辑合并
                # 轴向容错：轻微偏移的落点自动吸附到与上一折点同轴
                snap = self._snap(pos)
                cand = [self._axis_lock_point(self._line_anchor(), snap)]
                # 与已有导线同轴重叠 → 拒绝这一落点（预览已提示不可落）
                if not self._line_would_be_blocked(cand):
                    self._line_pts.extend(cand)
            self.update()
            event.accept()
            return
        # 右键不拦截：交给 SchematicView 处理拖动平移图纸，不打断画线
        if mode == "place":
            if event.button() == Qt.MouseButton.LeftButton:
                self._update_placement_snap(event.scenePos())
                snap = self._place_snap if self._place_snap is not None else self._snap(event.scenePos())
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
                self._update_placement_snap(event.scenePos())
                self.terminal_point_requested.emit(QPointF(self._place_snap))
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

        # ---------- branch_annot 模式：点击已标线号的导线 → 为这一段设置分支线号 ----------
        if mode == "branch_annot":
            if event.button() == Qt.MouseButton.LeftButton:
                hit = self._wire_at(event.scenePos(), 10.0)
                if hit is not None:
                    self.wire_branch_annotate_requested.emit(
                        hit, QPointF(event.scenePos()))
                event.accept()
                return
            # 右键不拦截：交给 SchematicView 拖动平移图纸；点击空白不退出

        # ---------- wire_break 模式：点击导线 → 在吸附点快速打断（中断点） ----------
        if mode == "wire_break":
            if event.button() == Qt.MouseButton.LeftButton:
                pos = QPointF(event.scenePos())
                # 0) 点位/引脚与导线的连接处：直接断开该连接（优先于导线-导线断口）
                if self.break_pin_connection_at(pos):
                    self._break_snap = None
                    self.update()
                    event.accept()
                    return
                # 优先使用悬停吸附结果：看到哪里高亮，就断在哪里
                snap = self._break_snap
                if (snap is not None and snap.get("wire") is not None
                        and snap["wire"].scene() is not self):
                    snap = None         # 吸附到的导线已被删除/替换 → 丢弃，重新判断
                if snap is None:
                    snap = self._break_snap_at(pos)
                if snap is not None:
                    hit = snap.get("wire")
                    pos = QPointF(snap["pt"])
                else:
                    hit = self._wire_at(pos, 10.0)
                # 捕捉：连接点半径略大于导线命中半径，点击落在连接点附近也算命中
                if hit is not None or self.junction_at(pos, 12.0) is not None:
                    self.wire_break_requested.emit(hit, pos)
                self._break_snap = None
                self.update()
                event.accept()
                return
            # 右键不拦截：交给 SchematicView 拖动平移图纸；点击空白不退出

        if mode == "wire_trim" and event.button() == Qt.MouseButton.LeftButton:
            if not self.trim_wire_at(event.scenePos()):
                self.trim_rejected.emit(i18n.tr("只能剪切与边界线相交的悬空侧，不能剪掉已有连接"))
            event.accept()
            return

        if self._glue_choice and event.button() == Qt.MouseButton.LeftButton:
            plan = self._glue_hit(event.scenePos())
            if plan is not None:
                uid1, uid2, _ = self._glue_choice
                self.set_mode("select")
                self.glue_target_chosen.emit(self.find_wire_item(uid1), self.find_wire_item(uid2), plan)
            event.accept()
            return

        # 粘合模式下依次拾取两根线
        if mode == "wire_glue":
            if event.button() == Qt.MouseButton.LeftButton:
                hit = self._wire_at(event.scenePos(), 10.0)
                if hit is not None:
                    self.wire_glue_requested.emit(hit)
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
                self.cross_block_edit.emit(item, True)
                self.update()
                event.accept()
                return
            if event.button() == Qt.MouseButton.RightButton:
                self.set_mode("select")
                event.accept()
                return

        # ---------- 矩形 / 椭圆 / 箭头模式：按住拖出图形，松手生成 ----------
        if mode in ("rect", "ellipse", "arrow"):
            if event.button() == Qt.MouseButton.LeftButton:
                # 点中已有图形时切换到选择模式并交给图元处理，
                # 否则用户画完图形后无法再点中它（手柄也就永远不出现）。
                hit = self.itemAt(event.scenePos(), QTransform())
                if isinstance(hit, ShapeItem):
                    self.set_mode("select")
                    super().mousePressEvent(event)
                    event.accept()
                    return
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

        # ---------- find 模式：只在等待查找对象时接受一次导线点击 ----------
        if mode == "find":
            if not self._find_active and event.button() == Qt.MouseButton.LeftButton:
                # 只允许单根线：多选状态下的点击不生效
                selected = [it for it in self.selectedItems() if isinstance(it, WireItem)]
                hit = self._wire_at(event.scenePos(), 10.0)
                self.clearSelection()
                if len(selected) < 2 and hit is not None:
                    self.wire_found.emit(hit)
            # 右键只用于拖动图纸平移（由视图处理），不退出查找模式
            event.accept()
            return

        # ---------- select 模式：CAD 框选 + 多选 WireItem 整体平移 ----------
        if mode == "select" and event.button() == Qt.MouseButton.LeftButton:
            pos = event.scenePos()
            self._selection_drag_blocked = False
            self._selection_drag = None
            self._point_group_drag = None
            hit = self.itemAt(pos, QTransform())
            if isinstance(hit, CrossBlockItem) and (hit.pin_at(pos, hit.pin_radius + 2)
                                                   or hit.pin_remark_table_at(hit.mapFromScene(pos))):
                self._last_wire_click = None
                super().mousePressEvent(event)
                return
            if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                owners, items, wires = self._selected_move_items()
                while hit is not None and hit.parentItem() is not None:
                    hit = hit.parentItem()
                if (not wires and len(items) > 1
                        and (hit in items or self._device_pin_at(pos) in owners)
                        and any(isinstance(owner, DeviceItem) and owner._point_move_wires()
                                for owner in owners)):
                    self._last_wire_click = None
                    if all(isinstance(item, DeviceItem) and item.is_point for item in items):
                        lead = hit if hit in items else self._device_pin_at(pos)
                        self._point_group_drag = self._point_group_snapshot(pos, lead, items)
                        if self._point_group_drag is not None:
                            self._mouse_drag_markers = self._move_marker_conflicts()
                    else:
                        self._device_lock_hint = (
                            QPointF(pos), i18n.tr("多选点位需与所接导线一起整体移动"))
                    self._selection_drag_blocked = self._point_group_drag is None
                    self.update()
                    event.accept()
                    return
                if (items and wires and (hit in items or hit in wires
                        or (isinstance(hit, CrossRefNoteItem)
                            and self.find_device_item(hit.owner_uid) in owners)
                        or any(_dist_to_polyline(w._points, pos) <= 6.0 for w in wires))):
                    self._last_wire_click = None
                    anchor = hit.pin_points()[0][1] if isinstance(hit, CrossBlockItem) else None
                    self._selection_drag = self._selection_move_snapshot(
                        pos, owners, items, wires, grid_anchor=anchor)
                    self._selection_drag_blocked = self._selection_drag is None
                    event.accept()
                    return
                arc = self._arc_at(pos)
                if arc is not None:
                    wire, key = arc
                    self.clearSelection()
                    self._clear_sel_crossings()
                    self.clear_junction_pick()
                    wire._sel_crossing = key
                    wire.update()
                    event.accept()
                    return
            # 选择模式只记录重复接线的参考位置，打断必须显式调用工具。
            hit_wire = self._wire_at(pos, 8.0)
            self._last_wire_click = ((hit_wire.wire.get("uid"), pos.x(), pos.y())
                                     if hit_wire is not None else None)
            # 多选 WireItem 整体平移：已有 >=2 个 WireItem 被选中，鼠标在这些选中 WireItem 路径附近且没命中任何折点
            selected_wires = [it for it in self.selectedItems() if isinstance(it, WireItem)]
            # Ctrl 只负责多选，不启动整体平移
            if (len(selected_wires) >= 2
                    and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier)):
                # 如果鼠标命中任何一条的自由端点 → 让 WireItem 自己处理端点拖动（不进多选平移）
                hit_any_vertex = any(w._endpoint_at(pos, 7.0) is not None for w in selected_wires)
                if not hit_any_vertex:
                    on_any_path = any(_dist_to_polyline(w._points, pos) <= 6.0 for w in selected_wires)
                    if on_any_path:
                        # 选中集合里只要有一根位置固定导线 / 有连接端 / 接了元件点位
                        # → 整组禁止移动
                        if any(w.wire.get("locked") for w in selected_wires):
                            event.accept()
                            return
                        blocked = next(
                            (w for w in selected_wires
                             if w._end_kind("a") or w._end_kind("b")
                             or wire_has_pin_access(w)), None)
                        if blocked is not None:
                            if wire_has_pin_access(blocked):
                                blocked._lock_feedback(pos)
                            event.accept()
                            return
                        self._last_wire_click = None
                        self._selection_drag = self._selection_move_snapshot(pos, [], [], selected_wires)
                        self._selection_drag_blocked = self._selection_drag is None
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
                    # 本次框选只改选中态：清空/追加选择期间禁止任何删除/清理
                    self._select_only_running = True
                    try:
                        self._clear_sel_crossings()
                        self.clearSelection()
                    finally:
                        self._select_only_running = False
                self.update()
                event.accept()
                return
        # 其他情况（点到 DeviceItem、单 WireItem、或非 select 模式的默认交互）走基类
        if mode == "select":
            self._clear_sel_crossings()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self.read_only or self.mode == "find":
            event.accept()
            return
        if self.mode == "crossblock" and event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.scenePos(), QTransform())
            if isinstance(item, CrossBlockItem):
                if item.pin_remark_table_at(item.mapFromScene(event.scenePos())):
                    self.cross_table_settings_requested.emit()
                else:
                    self.cross_block_edit.emit(item, False)
                event.accept()
                return
        if self.mode == "repeat_connect_pick" and event.button() == Qt.MouseButton.LeftButton:
            self._pick_repeat_sample(event.scenePos(),
                                     toggle=bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
            event.accept()
            return
        if self.mode == "repeat_connect" and event.button() == Qt.MouseButton.LeftButton:
            self._repeat_click(event.scenePos())
            event.accept()
            return
        if self.mode == "line_diagonal" and event.button() == Qt.MouseButton.LeftButton:
            if self._line_start is not None:
                self._diagonal_wire_click(event.scenePos())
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
            if isinstance(it, CrossRefNoteItem):
                self.xref_note_activate.emit(it.owner_uid, it.ref_uid)
                event.accept()
                return
            if isinstance(it, CrossRefPointItem):
                self.cross_point_edit.emit(it)   # 双击跨接点 → 改名 / 删除
                event.accept()
                return
            if isinstance(it, CrossBlockItem):
                if it.pin_remark_table_at(it.mapFromScene(pos)):
                    self.cross_table_settings_requested.emit()
                else:
                    self.cross_block_edit.emit(it, False)
                event.accept()
                return
            if isinstance(it, TextNoteItem):
                self.text_note_edit.emit(it)     # 双击文字备注 → 修改内容
                event.accept()
                return
            if isinstance(it, WireAnnotItem):
                # 双击线标：打开只读标注内容（线号/颜色/线径），内容取自所属导线
                if it.owner is not None:
                    self.wire_annotate_requested.emit(it.owner, None)
                event.accept()
                return
            if isinstance(it, WireItem):
                self.wire_double_clicked.emit(it)
                event.accept()
                return
            # 双击插头/点位实例 → 元件列表对应节点紫色定位（插头级或单引脚点位）
            dev = it if isinstance(it, DeviceItem) else None
            pin_key = None
            if dev is not None:
                hit = dev.pin_at(pos, 18.0)
                pin_key = hit["key"] if hit else None
            else:
                hit = self._pin_at(pos, 18.0)
                if hit is not None and isinstance(hit.get("item"), DeviceItem):
                    dev, pin_key = hit["item"], hit["key"]
            if dev is not None:
                self.device_instance_double_clicked.emit(dev, pin_key)
                event.accept()
                return
        # select 模式下双击图框：只认标题栏（图纸名称/图号/签署区）这一块。
        # 画布空白、图形、连线等处一律不弹图框内容，避免打断正常编辑。
        if self.mode == "select" and event.button() == Qt.MouseButton.LeftButton:
            pos = event.scenePos()
            if self.frame_rect.contains(pos) \
                    and self.title_block_layout()["rect"].contains(pos):
                self.frame_edit_requested.emit()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if self._glue_choice:
            hover = self._glue_hit(event.scenePos())
            if hover != self._glue_hover:
                self._glue_hover = hover
                self.update()
            event.accept()
            return
        if (self.mode == "select" and self._mouse_snap_before is not None
                and event.buttons() & Qt.MouseButton.LeftButton
                and self._mouse_drag_markers is None):
            self._mouse_drag_markers = self._move_marker_conflicts()
        if self.mode == "repeat_connect":
            if not self._repeat_samples or any(w.scene() is not self for w in self._repeat_samples):
                self.set_mode("select")
            elif self._repeat_source is not None:
                self._update_repeat_preview(event.scenePos())
            else:
                pin = self._pin_at(event.scenePos())
                point = pin["pos"] if pin is not None else None
                if point != self._repeat_hover:
                    self._repeat_hover = point
                    self.update()
            event.accept()
            return
        # crossref 模式：捕捉线束末尾并显示蓝色方框提示
        if self.mode == "crossref":
            self._xr_snap = self._free_endpoint_at(event.scenePos())
            self.update()
            super().mouseMoveEvent(event)
            return
        # 中断点模式：鼠标靠近导线 → 吸附到该导线上的网格落点并高亮显示
        if self.mode == "wire_break":
            snap = self._break_snap_at(event.scenePos())
            if snap != self._break_snap:
                self._break_snap = snap
                self.update()
            super().mouseMoveEvent(event)
            return
        if self.mode in ("place", "terminal_place"):
            self._update_placement_snap(event.scenePos())
            self.update()
            super().mouseMoveEvent(event)
            return
        if self.mode in WIRE_DRAW_MODES:
            self._mouse_pos = event.scenePos()
            self._line_hover = self._pin_at(self._mouse_pos)
            # 与任意引脚/点位同高或同列 → 显示虚线辅助线（仅提示，不改变落点/吸附）
            self._wire_align_guide, self._wire_align_guide_v = \
                self._wire_align_guides(self._mouse_pos)
            # 引脚优先，其次捕捉最近的线端或折点。
            self._end_snap, self._line_snap_is_bend = (
                self._wire_draw_snap_at(self._mouse_pos)
                if self._line_hover is None else (None, False))
            # 悬停到已有导线上 → 高亮该线（点击 = 并线成 T 型连接）
            self._line_on_wire = (None if (self._line_hover is not None
                                          or self._end_snap is not None)
                                  else self._wire_at(self._mouse_pos))
            self.update()
            super().mouseMoveEvent(event)
            return
        # 矩形 / 椭圆 / 箭头：拖动中实时更新预览
        if self.mode in ("rect", "ellipse", "arrow") and self._shape_start is not None:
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
            self._select_only_running = True
            try:
                self._apply_rubberband_selection(
                    self._rubberband_rect,
                    self._rubberband_touching,
                    self._rubberband_add)
            finally:
                self._select_only_running = False
            self.update()
            event.accept()
            return
        if getattr(self, "_selection_drag_blocked", False):
            event.accept()
            return
        if self._point_group_drag is not None:
            self._move_point_group(event.scenePos())
            event.accept()
            return
        selection_drag = getattr(self, "_selection_drag", None)
        if selection_drag is not None:
            anchor = selection_drag[-1]
            delta = self._snap(event.scenePos() - selection_drag[0] + anchor) - anchor
            self._move_selection(selection_drag, delta)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def _selected_move_items(self):
        """选区内的点位主体、可平移图元和导线。"""
        selected = self.selectedItems()
        owners = [it for it in selected if isinstance(it, (DeviceItem, CrossBlockItem))]
        items = [it for it in selected
                 if isinstance(it, (DeviceItem, CrossBlockItem, TextNoteItem, ShapeItem, ImageItem))]
        wires = [it for it in selected if isinstance(it, WireItem)]
        return owners, items, wires

    def _point_group_snapshot(self, start, lead, items):
        """共同位移取所有点位允许范围的交集，保留初始线形供跟随。"""
        positions = {item: QPointF(item.pos()) for item in items}
        limits = [[-math.inf, math.inf], [-math.inf, math.inf]]
        affected = {}
        for item, original in positions.items():
            uid = item.element["uid"]
            if item.element.get("locked") or self._device_has_locked_wire(uid):
                self._device_lock_hint = (
                    QPointF(start), i18n.tr("元件或所接导线的位置已锁定"))
                return None
            bounds = item._point_slide_bounds()
            if bounds is not None:
                for limit, (low, high) in zip(limits, bounds):
                    limit[0] = max(limit[0], low)
                    limit[1] = min(limit[1], high)
            affected.update((row["uid"], row["data"]) for row in self._device_move_snapshot(uid))
        return (QPointF(start), lead.pin_points()[0][1], positions, limits, affected)

    def _move_point_group(self, cursor):
        start, anchor, positions, limits, affected = self._point_group_drag
        raw = cursor - start
        wanted = self._snap(anchor + raw) - anchor
        dx, dy = (max(low, min(high, value))
                  for value, (low, high) in zip(wanted.toTuple(), limits))
        delta = QPointF(dx, dy)
        previous = {item: item.pos() - original for item, original in positions.items()}
        blocked = any(low == high == 0 and abs(value) > 1.2
                      for value, (low, high) in zip(raw.toTuple(), limits))
        self._edge_hint = ((anchor, i18n.tr("点位只能沿导线方向移动")) if blocked else None)
        if all(delta == shift for shift in previous.values()):
            self.update()
            return
        self._moving_selection = True
        try:
            for item, original in positions.items():
                item.setPos(original)
            restored = []
            for uid, data in affected.items():
                wire = self.find_wire_item(uid)
                if wire is not None:
                    wire.wire.clear()
                    wire.wire.update(copy.deepcopy(data))
                    restored.append(wire)
            for wire in restored:
                if not wire.wire.get("aux_base"):
                    wire.refresh()
            self._refresh_aux_wires(restored)
            for item, original in positions.items():
                item.setPos(original + delta)
        finally:
            self._moving_selection = False
        uids = {item.element["uid"] for item in positions}
        for item, shift in previous.items():
            uid = item.element["uid"]
            change = delta - shift
            if delta.isNull():
                self.shift_xref_notes(uid, change.x(), change.y())
            else:
                self._device_moved(uid, change.x(), change.y(), moving_uids=uids)
        self.invalidate_wire_crossings()
        self.mark_dirty()

    def _selection_move_snapshot(self, start, owners, items, wires, *, grid_anchor=None):
        selected_uids = {it.element.get("uid") for it in owners}
        all_wires = {it for it in self.items() if isinstance(it, WireItem)}
        moving_wires = set(wires)
        point_wires = set()
        fixed_points = []
        for item in self.items():
            if not isinstance(item, DeviceItem) or not item.is_point:
                continue
            attached = item._point_move_wires()
            if item in owners:
                if not attached.issubset(moving_wires):
                    return None
                point_wires.update(attached)
            elif attached & moving_wires:
                fixed_points.append((item, attached & moving_wires))
        if fixed_points and not point_wires:
            return None
        # 点位在宿主上时，零长度辅助接线也属于本次位移（框选可能命中不到它）。
        moving_wires.update(w for w in all_wires if any(
            (w.wire.get(key) or {}).get("el") in selected_uids for key in ("a", "b")))
        if (any(w.wire.get("locked") for w in moving_wires)
                or any(it.element.get("locked") for it in owners)
                or (any(w.wire.get("locked") for w in all_wires - moving_wires)
                    and any(self._device_has_locked_wire(uid) for uid in selected_uids))
                or (not owners and not self._all_wire_points_selected(moving_wires, selected_uids))):
            return None
        whole_network = (all_wires == moving_wires
                         and self._all_wire_points_selected(moving_wires, selected_uids))
        rigid_wires, limits = (set(), None)
        if point_wires and not whole_network:
            rigid_wires, limits = self._point_move_limits(
                point_wires, moving_wires, all_wires, selected_uids, fixed_points)
        return (QPointF(start), {it: QPointF(it.pos()) for it in items},
                {w: copy.deepcopy(w.wire) for w in moving_wires}, whole_network, rigid_wires, limits,
                QPointF(grid_anchor) if grid_anchor is not None else QPointF())

    def _point_move_limits(self, point_wires, moving_wires, all_wires, selected_uids, fixed_points):
        """选中的点位和线保持原形，接到固定干线时只沿干线平移。"""
        by_uid = {str(w.wire.get("uid")): w for w in all_wires}
        links = {w: {} for w in all_wires}

        def connect(branch, host, point):
            links[branch].setdefault(host, []).append((host, point, 1))
            links[host].setdefault(branch, []).append((host, point, -1))

        def contact_limits(carrier, point, direction):
            path = [QPointF(*p) for p in self._simplify_point_list(
                [p.toTuple() for p in carrier._points])]
            segment = next(((a, b) for a, b in zip(path, path[1:])
                            if _pt_seg_dist(point, a, b) <= 1.2), None)
            if segment is None:
                return None
            a, b = segment
            axis = 0 if abs(a.y() - b.y()) <= 0.6 else 1
            coord = QPointF.x if axis == 0 else QPointF.y
            lo, hi = sorted((direction * (coord(a) - coord(point)),
                             direction * (coord(b) - coord(point))))
            for neighbor, contacts in links[carrier].items():
                if (neighbor in moving_wires) != (carrier in moving_wires):
                    continue
                for line, other_point, _ in contacts:
                    if line is carrier and _pt_seg_dist(other_point, a, b) <= 1.2:
                        distance = direction * (coord(other_point) - coord(point))
                        if distance < -1.2:
                            lo = max(lo, distance + 1.2)
                        elif distance > 1.2:
                            hi = min(hi, distance - 1.2)
            return axis, min(0.0, lo), max(0.0, hi)

        endpoints = []
        for wire in all_wires:
            base = wire.wire.get("aux_base")
            host = by_uid.get(str(base.get("uid"))) if isinstance(base, dict) else None
            if host is not None and host is not wire and wire._points:
                connect(wire, host, wire._points[-1])
            for key in ("a", "b"):
                point = wire._end_pos(key)
                if point is None or wire._at_break(wire, point):
                    continue
                if not base:
                    endpoints.append((wire, point))
                if wire.conn_flag(key) is not True:
                    continue
                uid = wire.conn_host(key)
                candidates = (by_uid.get(uid),) if uid is not None else all_wires
                for host in candidates:
                    if (host is not None and host is not wire and not host._at_break(host, point)
                            and _dist_to_polyline(host._points, point) <= 1.2):
                        connect(wire, host, point)

        # 兼容旧图纸中没有 end_conn、直接在同一点续接的线端。
        for i, (wire, point) in enumerate(endpoints):
            for other, other_point in endpoints[:i]:
                if (wire is not other and other not in links[wire]
                        and _same_pt(point, other_point, 0.8)):
                    links[wire][other] = [(other, point, 1)]
                    links[other][wire] = [(wire, other_point, 1)]

        stationary_contacts = {}
        for item, hosts in fixed_points:
            aux_hosts = {host for _, host in item._attached_aux_wires()}
            for host in hosts - aux_hosts:
                for _, point, _ in item.pin_points():
                    if _dist_to_polyline(host._points, point) <= 1.2:
                        stationary_contacts.setdefault(host, []).append((host, point, -1))
        seen = point_wires | {wire for _, hosts in fixed_points for wire in hosts}
        pending = list(seen)
        limits = [[-math.inf, math.inf], [-math.inf, math.inf]]
        for wire in pending:
            if any(isinstance(ref := wire.wire.get(key), dict) and ref.get("el")
                   and ref["el"] not in selected_uids
                   and wire._pin_end(ref) is not None for key in ("a", "b")):
                return seen, [[0, 0], [0, 0]]
            boundary_contacts = list(stationary_contacts.get(wire, ()))
            for other, contacts in links[wire].items():
                if other in moving_wires:
                    if other not in seen:
                        seen.add(other)
                        pending.append(other)
                    continue
                boundary_contacts.extend(contacts)
            for carrier, point, direction in boundary_contacts:
                constraint = contact_limits(carrier, point, direction)
                if constraint is None:
                    return seen, [[0, 0], [0, 0]]
                axis, lo, hi = constraint
                limits[axis][0] = max(limits[axis][0], lo)
                limits[axis][1] = min(limits[axis][1], hi)
                limits[1 - axis] = [0, 0]
        return seen, limits

    def _move_selection(self, snapshot, delta):
        start, items, wires, whole_network, rigid_wires, limits, _grid_anchor = snapshot
        if limits is not None:
            normal = ((limits[0] == [0, 0] and abs(delta.x()) > 1.2)
                      or (limits[1] == [0, 0] and abs(delta.y()) > 1.2))
            self._edge_hint = ((start, i18n.tr("点位只能沿导线方向移动")) if normal else None)
            delta = QPointF(max(limits[0][0], min(limits[0][1], delta.x())),
                            max(limits[1][0], min(limits[1][1], delta.y())))
        previous_positions = {item: QPointF(item.pos()) for item in items}
        moving_uids = {w.wire.get("uid") for w in wires}
        previous_wires = {} if whole_network else {
            w: copy.deepcopy(w.wire) for w in self.items() if isinstance(w, WireItem)
            and (w in wires or any(w.conn_host(key) in moving_uids for key in ("a", "b")))}
        old_paths = {} if whole_network else {w: list(w._points) for w in wires}
        self._moving_selection = True
        try:
            for item, original in items.items():
                item.setPos(original + delta)
            for wire, original in wires.items():
                data = copy.deepcopy(original)
                data["points"] = [[p[0] + delta.x(), p[1] + delta.y()]
                                  for p in data.get("points") or []]
                rigid = whole_network or wire in rigid_wires
                path = None
                for key, index in (() if rigid else (("a", 0), ("b", -1))):
                    if not data["points"] or wire._end_kind(key) != "junction":
                        continue
                    anchor = QPointF(*original["points"][index])
                    host = self.find_wire_item(wire.conn_host(key))
                    if host is None and wire.isSelected() and wire.conn_host(key) is None:
                        # 旧工程的连接标记只有 True，只有宿主唯一时才沿它移动。
                        candidates = [other for other in self.items()
                                      if isinstance(other, WireItem) and other is not wire
                                      and _dist_to_polyline(other._points, anchor) <= 1.2
                                      and not other._at_break(other, anchor)]
                        if len(candidates) == 1:
                            host = candidates[0]
                    if host is None or host in wires:
                        continue
                    if path is None:
                        path = wire._candidate_path(data["points"])
                    if len(path) < 2:
                        break
                    pin_key = "b" if key == "a" else "a"
                    pin = wire._pin_end(original.get(pin_key))
                    if wire.isSelected():
                        # 整体拖动时，已选支线的线身随选区平移，接点沿未选干线移动。
                        # 只调整靠干线的最后一段，保留靠元件的一侧和中间折点。
                        host_path = self._simplify_point_list([p.toTuple() for p in host._points])
                        segment = self._host_segment_at(host_path, anchor)
                        if segment is not None:
                            axis, lo, hi = segment
                            if axis == "h":
                                landing = QPointF(max(lo, min(hi, anchor.x() + delta.x())), anchor.y())
                            else:
                                landing = QPointF(anchor.x(), max(lo, min(hi, anchor.y() + delta.y())))
                            if not any(_pt_seg_dist(QPointF(mark[0], mark[1]), anchor, landing) <= 1.5
                                       for mark in host.wire.get("break_marks") or ()
                                       if isinstance(mark, (list, tuple)) and len(mark) >= 2
                                       and all(isinstance(value, (float, int)) for value in mark[:2])):
                                anchor = landing
                    elif pin and not (self._wire_junction_points(wire) or wire._tap_points()):
                        saved_path = [QPointF(*p) for p in original.get("_geom") or []]
                        route = self._route_sliding_lead(wire, pin_key, pin[0], saved_path)
                        if route is not None:
                            path = route
                            continue
                    hosts = self._pin_follow_hosts(wire, key, anchor)
                    if key == "a":
                        path = self._follow_pin_end(path, anchor, (), hosts)
                    else:
                        path = list(reversed(self._follow_pin_end(path[::-1], anchor, (), hosts)))
                if path is not None and len(path) >= 2:
                    start = 1 if wire._pin_end(data.get("a")) is not None else 0
                    stop = -1 if wire._pin_end(data.get("b")) is not None else None
                    data["points"] = [[round(p.x(), 1), round(p.y(), 1)] for p in path[start:stop]]
                base = data.get("aux_base")
                if isinstance(base, dict) and base.get("pos"):
                    base["pos"] = [base["pos"][0] + delta.x(), base["pos"][1] + delta.y()]
                cross_pos = data.get("cross_ref_pos")
                if isinstance(cross_pos, (tuple, list)) and len(cross_pos) >= 2:
                    data["cross_ref_pos"] = [cross_pos[0] + delta.x(), cross_pos[1] + delta.y()]
                fields = ("break_marks", "annot_marks") if rigid else ("break_marks",)
                for field in fields:
                    if data.get(field):
                        data[field] = [[p[0] + delta.x(), p[1] + delta.y()]
                                       if isinstance(p, (tuple, list)) and len(p) >= 2 else p
                                       for p in data[field]]
                if whole_network and data.get("cross_dirs"):
                    directions = {}
                    for key, side in data["cross_dirs"].items():
                        try:
                            x, y = map(float, key.split(","))
                        except ValueError:
                            directions[key] = side
                        else:
                            directions[f"{round(x + delta.x(), 1)},{round(y + delta.y(), 1)}"] = side
                    data["cross_dirs"] = directions
                wire.wire.clear()
                wire.wire.update(data)
            for wire, original in wires.items():
                if not wire.wire.get("aux_base"):
                    wire.refresh()
                    if not whole_network and wire not in rigid_wires:
                        path = original.get("_geom") or original.get("points") or []
                        wire._move_annot_marks([QPointF(*p) for p in path], wire._points,
                                              original.get("annot_marks"))
                        wire._sync_annot_mark()
            self._refresh_aux_wires(wires)
            # 锁定连接或重叠检查否决任意导线时，整个选区一起退回。
            rejected = not whole_network and not all(
                wire._follow_attached_ends(old_paths[wire], moving_wires=wires)
                for wire in wires if wire not in rigid_wires and not wire.wire.get("aux_base"))
            if rejected:
                for item, previous in previous_positions.items():
                    item.setPos(previous)
                for wire, previous in previous_wires.items():
                    wire.wire.clear()
                    wire.wire.update(previous)
                for wire in previous_wires:
                    if not wire.wire.get("aux_base"):
                        wire.refresh()
                self._refresh_aux_wires(previous_wires)
            else:
                for item, previous in previous_positions.items():
                    if isinstance(item, DeviceItem) and (
                            item.element.get("xref_notes") or item.element.get("xref_note")):
                        shift = item.pos() - previous
                        self.shift_xref_notes(item.element.get("uid"), shift.x(), shift.y())
        finally:
            self._moving_selection = False
        self.invalidate_wire_crossings()
        self.mark_dirty()

    def _all_wire_points_selected(self, wires, selected_uids):
        """整体拖动要求直接引脚、辅助接入和物理接触点位全部选中。"""
        hosts = {w.wire.get("uid") for w in wires}
        for item in self.items():
            if isinstance(item, WireItem):
                base = item.wire.get("aux_base")
                attached = ((isinstance(base, dict) and base.get("uid") in hosts)
                            or any(item.conn_host(k) in hosts for k in ("a", "b")))
                if item in wires or attached:
                    for key in ("a", "b"):
                        ref = item.wire.get(key)
                        if isinstance(ref, dict) and ref.get("el") not in selected_uids:
                            return False
            elif isinstance(item, DeviceItem) and item.element.get("uid") not in selected_uids:
                for _, pin, _ in item.pin_points():
                    if any(_dist_to_polyline(w._points, pin) <= 1.2 for w in wires):
                        return False
        return True

    def _move_marker_conflicts(self):
        """查找同一位置的连接点和断口／悬空端，复用实际绘图的连接判定。"""
        wires = [w for w in self.items() if isinstance(w, WireItem)]
        connected = self._junction_dot_points()
        disconnected = []
        for wire in wires:
            if wire._crossings_dirty:
                wire._compute_crossings()
            wire._compute_dangling_ends()
            connected.extend(QPointF(*c["pt"]) for c in wire._crossings if c["same_net"])
            connected.extend(wire._pin_positions)
            disconnected.extend(wire._dangling_ends)
            disconnected.extend(p for p in (wire._end_pos("a"), wire._end_pos("b"))
                                if p is not None and wire._at_break(wire, p))
            base = wire.wire.get("aux_base")
            if isinstance(base, dict) and isinstance(base.get("pos"), (list, tuple)) and wire._points:
                p = wire._points[-1]
                if wire._aux_end_connected(p):
                    connected.append(p)
        return {(round(p.x(), 1), round(p.y(), 1)) for p in disconnected
                if any(_same_pt(p, q, 1.2) for q in connected)}

    @staticmethod
    def _move_overlap(previous, current, changed):
        """返回新增的重叠区间，避免旧重叠使整张图纸无法继续编辑。"""
        def overlaps_with(path, other, self_overlap):
            if self_overlap:
                return [pair for i in range(len(path) - 2)
                        for pair in _polyline_overlaps(path[i:i + 2], path[i + 1:], min_len=0.6)]
            return _polyline_overlaps(path, other, min_len=0.6)

        checked = set()
        for uid in changed:
            path = current[uid]
            for other_uid, other_path in current.items():
                pair = frozenset((uid, other_uid))
                if pair in checked:
                    continue
                checked.add(pair)
                self_overlap = uid == other_uid
                overlaps = overlaps_with(path, other_path, self_overlap)
                if not overlaps:
                    continue
                old_overlaps = overlaps_with(previous.get(uid, []),
                                             previous.get(other_uid, []), self_overlap)
                for a, b in overlaps:
                    if not any(_pt_seg_dist(a, p, q) <= 0.6 and _pt_seg_dist(b, p, q) <= 0.6
                               for p, q in old_overlaps):
                        return (a + b) / 2
        return None

    def _commit_move(self, before, label, old_marker_conflicts, *, whole_network=False):
        if before is None or old_marker_conflicts is None:
            return self.push_page_undo(before, label)
        previous = {w["uid"]: [QPointF(*p) for p in (w.get("_geom") or w.get("points") or [])]
                    for w in before["wires"]}
        wires = {w.wire["uid"]: w for w in self.items() if isinstance(w, WireItem)}
        current = {uid: [QPointF(round(p.x(), 1), round(p.y(), 1)) for p in w._points]
                   for uid, w in wires.items()}
        changed = {uid for uid, path in current.items() if previous.get(uid) != path}
        if not changed and (not whole_network or previous.keys() == current.keys()):
            return self.push_page_undo(before, label)
        if whole_network:
            uid = next((uid for uid in changed if previous.get(uid) and current[uid]), None)
            if uid is not None and previous.keys() == current.keys():
                delta = current[uid][0] - previous[uid][0]
                if all(len(path) == len(current[key]) and all(
                        _same_pt(p + delta, q, 0.11) for p, q in zip(path, current[key]))
                       for key, path in previous.items()):
                    return self.push_page_undo(before, label)
            point = current[uid][0] if uid is not None else QPointF()
            return self._restore_rejected_move(before, point, i18n.tr("无法保持整图线形，已退回原位"))
        for saved_wire in before["wires"]:
            uid = saved_wire["uid"]
            if uid in changed and saved_wire.get("annot_marks") == wires[uid].wire.get("annot_marks"):
                wire = wires[uid]
                wire._move_annot_marks(previous[uid], current[uid], saved_wire.get("annot_marks"))
                wire._sync_annot_mark()
            marks = saved_wire.get("break_marks")
            if (uid not in changed or not marks or len(previous[uid]) < 2
                    or len(current[uid]) < 2 or wires[uid].wire.get("break_marks") != marks):
                continue
            # 单线、线端和元件跟随移动时，属于线端的断口跟着线端走。
            moved_marks = list(marks)
            for index, mark in enumerate(marks):
                try:
                    point = QPointF(float(mark[0]), float(mark[1]))
                except (TypeError, ValueError, IndexError, KeyError):
                    continue
                for end in (0, -1):
                    if _same_pt(point, previous[uid][end], 1.2):
                        moved_marks[index] = list(current[uid][end].toTuple())
                        break
            if moved_marks != marks:
                wires[uid].wire["break_marks"] = moved_marks
                self.invalidate_wire_crossings()
        overlap = self._move_overlap(previous, current, changed)
        reason = i18n.tr("移动后会与已有导线重叠，已退回原位")
        if overlap is None:
            marker_conflicts = self._move_marker_conflicts() - old_marker_conflicts
            if not marker_conflicts:
                return self.push_page_undo(before, label)
            overlap = QPointF(*min(marker_conflicts))
            reason = i18n.tr("连接点和断点不能重合，已退回原位")
        return self._restore_rejected_move(before, overlap, reason)

    def _restore_rejected_move(self, before, point, reason):
        parts = {item.part_id: ({k: v for k, v in item.part.items() if k != "connector_id"}, item.device)
                 for item in self.items() if isinstance(item, DeviceItem)}
        self.load_elements(before["elements"], lambda pid: parts.get(pid, (None, None)), before["wires"])
        self.select_uids(before["selected"])
        self.elements_changed.emit()
        self._edge_hint = (point, reason)
        self.update()
        return False

    def mouseReleaseEvent(self, event):
        before, self._mouse_snap_before = self._mouse_snap_before, None
        markers, self._mouse_drag_markers = self._mouse_drag_markers, None
        if self._point_group_drag is not None:
            self._point_group_drag = None
            self._edge_hint = None
            self.finalize_device_move()
            self._commit_move(before, i18n.tr("移动图元"), markers)
            event.accept()
            return
        if getattr(self, "_selection_drag_blocked", False):
            self._selection_drag_blocked = False
            self._selection_drag = None
            event.accept()
            return
        if getattr(self, "_selection_drag", None) is not None:
            label = "移动图元" if self._selection_drag[1] else "移动导线"
            whole_network = self._selection_drag[3]
            self._selection_drag = None
            self._edge_hint = None
            self.update()
            self._commit_move(before, i18n.tr(label), markers, whole_network=whole_network)
            event.accept()
            return
        self._selection_drag = None
        # 松手清除画线对齐辅助虚线（离开对齐位置由 mouseMove 实时清除）
        if self._wire_align_guide is not None or self._wire_align_guide_v is not None:
            self._wire_align_guide = None
            self._wire_align_guide_v = None
            self.update()
        # 松手清除拖动期间的提示。
        if self._edge_hint is not None:
            self._edge_hint = None
            self.update()
        if self._shape_start is not None:
            # 矩形 / 椭圆拖拽结束：生成图形，保持当前工具模式便于连续绘制
            p1 = self._shape_start
            p2 = self._shape_end if self._shape_end is not None else p1
            self._shape_start = None
            self._shape_end = None
            self.create_shape({"ellipse": "ellipse", "arrow": "arrow"}.get(self.mode, "rect"),
                              p1, p2)
            self.update()
            self.push_page_undo(before, i18n.tr("新增图形"))
            event.accept()
            return
        if self._rubberband_active:
            # 松手只结束框选状态：选择不是文档编辑，不入撤销栈、不做任何删除/清理
            self._rubberband_active = False
            self._rubberband_rect = QRectF()
            self._rubberband_add = False
            self._rubberband_base_sel = []
            self.update()
            event.accept()
            return
        grabber = self.mouseGrabberItem()
        table_resize = isinstance(grabber, CrossBlockItem) and grabber._table_resize is not None
        remark_drag = (isinstance(grabber, DeviceRemarkItem)
                       or isinstance(grabber, CrossBlockItem) and grabber._table_drag is not None)
        super().mouseReleaseEvent(event)
        # 选择模式下的图元拖动 / 属性拖拽等：内容有变化则整页快照入撤销栈
        label = "调整点位备注表大小" if table_resize else "移动备注" if remark_drag else "移动图元"
        self._commit_move(before, i18n.tr(label), markers)

    def break_current_wire(self):
        """打断当前线束：结束正在画的导线并清空状态，仍留在画线模式。

        与画线模式下按 Enter 的行为完全一致，供主窗口全局快捷键调用。
        返回是否真的执行了打断（未处于画线模式时返回 False）。
        """
        if self.mode not in WIRE_DRAW_MODES:
            return False
        self._finish_wire(None)
        self.update()
        return True

    def keyPressEvent(self, event):
        from .selection import is_select_all, select_scene_items
        if self.repeat_key_event(event):
            return
        if is_select_all(event) and select_scene_items(self):
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            # Esc 一律清除元件列表的紫色定位高亮（不改变节点展开状态）
            self.instance_highlight_cleared.emit()
        if (event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete)
                and self.mode in WIRE_DRAW_MODES):
            # 画线中按 Backspace/Delete：撤销上一个折点（没有折点则撤销起点）
            if self._line_pts:
                self._line_pts.pop()
            elif self._line_start is not None:
                self._line_start = None
            self.update()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            if self.mode in WIRE_DRAW_MODES:
                # Esc 中断画线：保留当前已画线段，然后退出画线模式
                if self._line_start is not None or self._line_pts:
                    self._finish_wire(None)
                self.set_mode("select")
                event.accept()
                return
            if self.mode in ("place", "crossref", "crossblock", "find", "text",
                             "annotate", "branch_annot", "terminal_place", "arrow",
                             "wire_break", "wire_glue", "wire_trim"):
                self.set_mode("select")
                event.accept()
                return
            if self.mode == "select":
                # 选择模式下 Esc：取消当前选中（导线/元件等），不改变模式
                self.select_cross_table(None)
                if self.selectedItems():
                    self.clearSelection()
                event.accept()
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.mode in WIRE_DRAW_MODES:
            # Enter：结束当前导线并清空状态，仍留在画线模式，可立刻开始画下一条线
            self.break_current_wire()
            event.accept()
            return
        super().keyPressEvent(event)


class SchematicView(QGraphicsView):
    """支持滚轮缩放、中键/右键平移、框选的画布视图。"""

    ZOOM_MIN = 0.001
    ZOOM_MAX = 20.0

    context_requested = Signal(QPointF)      # 空白处右键（场景坐标）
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
        # 双击标题栏的视口级兜底（即使场景/图元抢先处理也一定弹图框内容）
        self.viewport().installEventFilter(self)
        self._frame_last_click = (0.0, QPoint())
        self._frame_click_guard = 0.0

    def _frame_caption_double_click(self, vp_point):
        """视口坐标落在标题栏内 → 打开当前页图框内容，返回是否已处理。"""
        scene = self.scene()
        if scene is None or getattr(scene, "mode", "select") != "select" \
                or getattr(scene, "read_only", False):
            return False
        pos = self.mapToScene(vp_point)
        frame = getattr(scene, "frame_rect", None)
        if frame is None or not frame.contains(pos):
            return False
        try:
            tb = scene.title_block_layout()["rect"]
        except Exception:
            return False
        if not tb.contains(pos):
            return False
        scene.frame_edit_requested.emit()
        return True

    def eventFilter(self, obj, event):
        if obj is not self.viewport():
            return super().eventFilter(obj, event)
        et = event.type()
        # 真实鼠标：按“两次左键按下”自行判定双击，避免系统双击间隔/微移或
        # 图元抢焦点导致 MouseButtonDblClick 根本不到达视图
        if et == QEvent.Type.MouseButtonPress \
                and event.button() == Qt.MouseButton.LeftButton:
            now = time.monotonic()
            pt = event.position().toPoint()
            t0, p0 = self._frame_last_click
            self._frame_last_click = (now, pt)
            if now - t0 <= 0.6 and (pt - p0).manhattanLength() <= 12:
                if self._frame_caption_double_click(pt):
                    self._frame_click_guard = now
                    event.accept()
                    return True
            return super().eventFilter(obj, event)
        if et == QEvent.Type.MouseButtonDblClick \
                and event.button() == Qt.MouseButton.LeftButton:
            if time.monotonic() - self._frame_click_guard > 0.4 \
                    and self._frame_caption_double_click(event.position().toPoint()):
                event.accept()
                return True
        return super().eventFilter(obj, event)

    def apply_mode_cursor(self):
        """按场景当前模式统一设置视图与视口光标（平移结束后也用它恢复）。"""
        scene = self.scene()
        mode = getattr(scene, "mode", "select")
        if mode == "crossref":
            cur = _cross_ref_cursor()
        elif mode == "wire_trim":
            from .drawing_icons import mode_icon
            pm = QPixmap(24, 24)
            pm.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pm)
            for color, width in (("#171717", 3.6), ("#ffffff", 1.6)):
                mode_icon(mode, color, stroke_width=width).paint(painter, 0, 0, 24, 24)
            painter.end()
            cur = QCursor(pm, 13, 12)
        elif mode in ("annotate", "branch_annot"):
            cur = _annot_cursor()
        elif mode == "terminal_place":
            cur = _terminal_cursor()
        elif mode == "find":
            cur = _find_cursor()
        elif mode in (*WIRE_DRAW_MODES, "crossblock", "repeat_connect"):
            cur = _line_cursor()
        elif mode in ("rect", "ellipse", "arrow"):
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
        cur = self.transform().m11()
        if ((factor > 1 and cur >= self.ZOOM_MAX)
                or (factor < 1 and cur <= self.ZOOM_MIN)):
            event.accept()
            return
        target = max(self.ZOOM_MIN, min(self.ZOOM_MAX, cur * factor))
        self.scale(target / cur, target / cur)
        event.accept()

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            scene = self.scene()
            if scene is not None and scene.mode == "select" and not scene.read_only:
                owners, items, selected_wires = scene._selected_move_items()
                if items and selected_wires:
                    snapshot = scene._selection_move_snapshot(QPointF(), owners, items, selected_wires)
                    if snapshot is not None:
                        before = scene.page_state()
                        markers = scene._move_marker_conflicts()
                        dx = GRID * ((key == Qt.Key.Key_Right) - (key == Qt.Key.Key_Left))
                        dy = GRID * ((key == Qt.Key.Key_Down) - (key == Qt.Key.Key_Up))
                        scene._move_selection(snapshot, QPointF(dx, dy))
                        scene._commit_move(before, i18n.tr("移动图元"), markers,
                                           whole_network=snapshot[3])
                    event.accept()
                    return
            wires = ([it for it in scene.selectedItems() if isinstance(it, WireItem)]
                     if scene is not None and not scene.read_only
                     and scene.mode not in REPEAT_CONNECT_MODES else [])
            if wires:
                # 方向键：把选中的导线（含跨页标记）移动一个网格；
                # 选中集合里有位置固定导线 → 整组都不能动；
                # 有连接端（引脚/连接点）的导线也不整体移动（连接端不许拖走）
                if not any(w.wire.get("locked") for w in wires):
                    before = scene.page_state()
                    markers = scene._move_marker_conflicts()
                    dx = GRID if key == Qt.Key.Key_Right else (-GRID if key == Qt.Key.Key_Left else 0)
                    dy = GRID if key == Qt.Key.Key_Down else (-GRID if key == Qt.Key.Key_Up else 0)
                    free_group = (len(wires) > 1 and all(
                        not (w._has_connected_end() or wire_has_pin_access(w)) for w in wires))
                    group = None
                    if free_group:
                        group = scene._selection_move_snapshot(QPointF(), [], [], wires)
                        if group is not None:
                            scene._move_selection(group, QPointF(dx, dy))
                    else:
                        for w in wires:
                            w.translate(dx, dy)
                    # 不再裁线/合并/拆线：保持每根线原有边界
                    scene._commit_move(before, i18n.tr("移动导线"), markers,
                                       whole_network=group is not None and group[3])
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
        if getattr(self.scene(), "mode", None) == "branch_annot":
            # Qt may apply a hovered graphics item's cursor during dispatch.
            self.viewport().setCursor(self.cursor())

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
            if (vp_pos - press_pt).manhattanLength() <= 6 and mode == "repeat_connect":
                self.scene().cancel_repeat_preview()
                event.accept()
                return
            if (vp_pos - press_pt).manhattanLength() <= 6 and mode in WIRE_DRAW_MODES:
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
        if isinstance(item, ShapeItem) and item.kind != "arrow":
            return True
        scene = self.scene()
        if item is None or isinstance(item, WireItem):
            pos = self.mapToScene(vp_pos)
            for block in scene.items():
                if not isinstance(block, CrossBlockItem):
                    continue
                local = block.mapFromScene(pos)
                bounds = block._map_rect(block._raw_rect())
                right_edge = QRectF(bounds.right(), bounds.top(), 24, bounds.height())
                if ((item is None and right_edge.contains(local))
                        or (block.element.get("show_pin_remarks")
                            and block.pin_remark_table()[0].contains(local))):
                    item = block
                    break
        if isinstance(item, CrossBlockItem):
            if not scene.read_only:
                menu = QMenu(self)
                label = "隐藏点位备注" if item.element.get("show_pin_remarks") else "显示点位备注"
                menu.addAction(i18n.tr(label), item.toggle_pin_remark_table)
                menu.exec(self.viewport().mapToGlobal(vp_pos))
            return True
        if isinstance(item, DeviceRemarkItem):
            if not scene.read_only:
                menu = QMenu(self)
                menu.addAction(i18n.tr("删除备注"),
                               lambda: scene.set_device_remark(item.owner, item.key, False))
                menu.exec(self.viewport().mapToGlobal(vp_pos))
            return True
        if isinstance(item, DeviceItem):
            if scene.read_only:
                return True
            menu = QMenu(self)
            contacts = scene._landing_contacts(item, manual=True)
            connect = menu.addAction(i18n.tr("连接到线束"), lambda: scene.connect_component_to_wire(item))
            connect.setEnabled(bool(scene._detached_contacts(item)) or len(contacts) == 1
                               or bool(scene._insertion_plan(contacts)))
            if item._variant in ("split", "multipage"):
                uid = item.element.get("uid")
                menu.addAction(i18n.tr("添加交叉引用"),
                               lambda: scene.xref_note_edit.emit(uid))
            hit = item.pin_at(self.mapToScene(vp_pos))
            pin_id = hit["key"] if hit else item._pins[0][3] if item.is_point and item._pins else None
            targets = [(PART_REMARK, "显示元件备注", "删除元件备注")]
            if item._connector_id is not None and supports_connector_remarks(item.device):
                targets.append((connector_remark_key(item._connector_id), "显示插头备注", "删除插头备注"))
            pin_key = item.remark_pin_key(pin_id)
            if pin_key is not None:
                targets.append((pin_key, "显示点位备注", "删除点位备注"))
            for key, show_label, delete_label in targets:
                shown = key in remark_offsets(item.element)
                action = menu.addAction(i18n.tr(delete_label if shown else show_label),
                                        lambda k=key, show=not shown: scene.set_device_remark(item, k, show))
                action.setEnabled(shown or bool(remark_text(item.part, item.device, key)))
            menu.exec(self.viewport().mapToGlobal(vp_pos))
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
