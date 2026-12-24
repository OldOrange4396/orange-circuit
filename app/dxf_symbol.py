"""可随符号保存的完整 DXF 图形，曲线与文字保持各自的数据类型。"""
from pathlib import PureWindowsPath

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QFont, QFontDatabase, QFontMetricsF, QPainterPath, QPainterPathStroker,
                           QPen, QTransform)


DEFAULT_DXF_LINE_WIDTH = 0.6


def text_font(text):
    font = QFont(text.get("font") or "Arial")
    font.setPixelSize(100)
    font.setBold(bool(text.get("bold")))
    font.setItalic(bool(text.get("italic")))
    return font


def decode_path(commands):
    path = QPainterPath()
    for command in commands:
        op, *v = command
        if op == "M": path.moveTo(*v)
        elif op == "L": path.lineTo(*v)
        elif op == "C": path.cubicTo(*v)
        elif op == "Q": path.quadTo(*v)
    return path


def encode_path(path):
    commands = []
    i = 0
    while i < path.elementCount():
        e = path.elementAt(i)
        if e.isMoveTo(): commands.append(["M", e.x, e.y])
        elif e.isLineTo(): commands.append(["L", e.x, e.y])
        else:
            b, c = path.elementAt(i + 1), path.elementAt(i + 2)
            commands.append(["C", e.x, e.y, b.x, b.y, c.x, c.y])
            i += 2
        i += 1
    return commands


def read_dxf(path=None, *, doc=None):
    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext, recorder
    from ezdxf.addons.drawing.config import Configuration, TextPolicy
    from ezdxf.addons.drawing.text import simplified_text_chunks
    from ezdxf.disassemble import recursive_decompose
    from ezdxf.fonts.fonts import FontMeasurements
    from ezdxf.math import Vec3

    if doc is None:
        doc = ezdxf.readfile(path)
    context = RenderContext(doc)
    backend = recorder.Recorder()
    Frontend(context, backend, Configuration(text_policy=TextPolicy.IGNORE)).draw_layout(
        doc.modelspace(), finalize=True)
    geometry = QPainterPath()
    fills = []

    def add_path(source, target=None):
        target = geometry if target is None else target
        for sub in source.sub_paths():
            curve = sub.to_path()
            target.moveTo(curve.start.x, -curve.start.y)
            for command in curve:
                name = command.type.name
                if name == "LINE_TO":
                    target.lineTo(command.end.x, -command.end.y)
                elif name == "CURVE4_TO":
                    target.cubicTo(command.ctrl1.x, -command.ctrl1.y,
                                     command.ctrl2.x, -command.ctrl2.y,
                                     command.end.x, -command.end.y)
                elif name == "CURVE3_TO":
                    target.quadTo(command.ctrl.x, -command.ctrl.y,
                                    command.end.x, -command.end.y)
                elif name == "MOVE_TO":
                    target.moveTo(command.end.x, -command.end.y)

    for record, _ in backend.player().recordings():
        if isinstance(record, recorder.PointsRecord):
            points = list(record.points.vertices())
            if len(points) < 2: continue
            target = QPainterPath() if len(points)>2 else geometry
            target.moveTo(points[0].x, -points[0].y)
            for point in points[1:]: target.lineTo(point.x, -point.y)
            if len(points)>2:
                target.closeSubpath()
                fills.append(target)
        elif isinstance(record, recorder.SolidLinesRecord):
            points = list(record.lines.vertices())
            for a, b in zip(points[::2], points[1::2]):
                geometry.moveTo(a.x, -a.y)
                geometry.lineTo(b.x, -b.y)
        elif isinstance(record, recorder.PathRecord): add_path(record.path)
        elif isinstance(record, recorder.FilledPathsRecord):
            filled = QPainterPath()
            filled.setFillRule(Qt.FillRule.OddEvenFill)
            for source in record.paths: add_path(source, filled)
            if not filled.isEmpty(): fills.append(filled)

    # 用实际显示字体的度量计算文字对齐、行距和变换，保留文字字符串。
    class Metrics:
        def __init__(self, font):
            self.fm = QFontMetricsF(font)
        def get_font_measurements(self, face, cap_height=1):
            k = cap_height / self.fm.capHeight()
            return FontMeasurements(0, cap_height, self.fm.xHeight()*k, self.fm.descent()*k)
        def get_text_line_width(self, text, face, cap_height=1):
            return self.fm.horizontalAdvance(text)*cap_height/self.fm.capHeight()

    texts = []
    bounds = geometry.boundingRect() if not geometry.isEmpty() else None
    for filled in fills:
        bounds = filled.boundingRect() if bounds is None else bounds.united(filled.boundingRect())
    font_styles = {}
    for entity in recursive_decompose(doc.modelspace()):
        if entity.dxftype() not in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF"): continue
        if not context.resolve_all(entity).is_visible: continue
        face = context.resolve_font(entity)
        raw = entity.plain_text()
        style_name = entity.dxf.get("style", "Standard")
        has_cjk = any("\u3400" <= c <= "\u9fff" for c in raw)
        style_key = (style_name, has_cjk)
        if style_key not in font_styles:
            style = doc.styles.get(style_name) if style_name in doc.styles else None
            family, italic, bold = style.get_extended_font_data() if style else ("", False, False)
            filename = PureWindowsPath(style.dxf.font or "").stem if style else ""
            resolved = face.family if face else "Arial"
            fallback = "Microsoft YaHei" if has_cjk else resolved
            # CAD may name a TTF that Windows supplies as a TTC. Prefer its installed
            # family over the DXF renderer's substitute so the glyph keeps its bearings.
            candidates = (family, filename, fallback, resolved)
            family = next((name for name in candidates if name and QFontDatabase.hasFamily(name)),
                          fallback)
            font_styles[style_key] = {"font": family, "bold": bold, "italic": italic}
        font_data = font_styles[style_key]
        font = text_font(font_data)
        metrics = Metrics(font)
        for value, matrix, height in simplified_text_chunks(entity, metrics, font_face=face):
            origin = matrix.transform(Vec3())
            a = matrix.transform_direction(Vec3(1, 0, 0))
            b = matrix.transform_direction(Vec3(0, 1, 0))
            k = height/metrics.fm.capHeight()
            transform = QTransform(a.x*k, -a.y*k, -b.x*k, b.y*k, origin.x, -origin.y)
            # 某些替代字体的字形边界异常大，使用实际排版宽度和行高。
            r = transform.mapRect(QRectF(0, -metrics.fm.ascent(),
                                         metrics.fm.horizontalAdvance(value), metrics.fm.height()))
            bounds = r if bounds is None else bounds.united(r)
            texts.append({"text": value, **font_data,
                          "matrix": [transform.m11(), transform.m12(), transform.m21(),
                                     transform.m22(), transform.dx(), transform.dy()]})
    if bounds is None or (geometry.isEmpty() and not fills and not texts):
        raise ValueError("该 DXF 中没有可导入的可见图形或文字。")
    geometry.translate(-bounds.x(), -bounds.y())
    for filled in fills: filled.translate(-bounds.x(), -bounds.y())
    for text in texts:
        text["matrix"][4] -= bounds.x()
        text["matrix"][5] -= bounds.y()
    from .manual_dxf import drawing_state
    state = drawing_state(doc)
    return {**({"manual": state} if state else {}), "type": "dxf", "commands": encode_path(geometry), "texts": texts,
            "fills": [encode_path(filled) for filled in fills],
            "source_w": max(bounds.width(), 0.001), "source_h": max(bounds.height(), 0.001),
            "line_width": DEFAULT_DXF_LINE_WIDTH, "stroke": "#212121"}


def _resize_filled_strokes(fills, width_delta):
    """按线宽差向外扩张或向内收缩，保留实心线条及闭合轮廓中的孔。"""
    silhouette = fills[0]
    for filled in fills[1:]:
        silhouette = silhouette.united(filled)
    stroker = QPainterPathStroker()
    stroker.setWidth(abs(width_delta))
    stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    edge = stroker.createStroke(silhouette)
    if width_delta > 0:
        return silhouette.united(edge)
    return silhouette.subtracted(edge)


def paint_dxf(painter, data, color, path=None, fills=None, *, text_color=None):
    """与编辑器、原理图及 PDF 共用矢量绘制，不依赖原始 DXF 文件。"""
    painter.save()
    painter.translate(float(data.get("x", 0)), float(data.get("y", 0)))
    sx = float(data["w"])/data["source_w"]
    sy = float(data["h"])/data["source_h"]
    # 线宽按符号坐标定义，调整图形大小不会把线条过度放粗。
    transform = QTransform.fromScale(sx, sy)
    line_width = float(data.get("line_width", DEFAULT_DXF_LINE_WIDTH))
    if fills is None:
        fills = [decode_path(commands) for commands in data.get("fills", [])]
    if fills:
        scaled_fills = [transform.map(filled) for filled in fills]
        width_delta = line_width - DEFAULT_DXF_LINE_WIDTH
        if abs(width_delta) > 1e-6:
            scaled_fills = [_resize_filled_strokes(scaled_fills, width_delta)]
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        for filled in scaled_fills:
            painter.drawPath(filled)
    painter.setPen(QPen(color, line_width))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(transform.map(path if path is not None else decode_path(data["commands"])))
    texts = data.get("texts", [])
    if texts and (data.get("mirror_x") or data.get("mirror_y")):
        # 撤销图形镜像对 DXF 文字的影响，保留文字位置和方向。
        cx, cy = float(data["w"]) / 2, float(data["h"]) / 2
        rotation = float(data.get("rotation") or 0)
        text_transform = (QTransform().translate(cx, cy).rotate(-rotation)
                          .scale(-1 if data.get("mirror_x") else 1,
                                 -1 if data.get("mirror_y") else 1)
                          .rotate(rotation).translate(-cx, -cy))
        painter.setTransform(text_transform, True)
    painter.scale(sx, sy)
    painter.setPen(QPen(color if text_color is None else text_color))
    for text in texts:
        painter.save()
        painter.setTransform(QTransform(*text["matrix"]), True)
        painter.setFont(text_font(text))
        painter.drawText(QPointF(), text["text"])
        painter.restore()
    painter.restore()
