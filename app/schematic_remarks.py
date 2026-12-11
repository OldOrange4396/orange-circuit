"""Display project component and point remarks next to their schematic symbols."""

import math

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF
from PySide6.QtWidgets import QGraphicsItem, QGraphicsSimpleTextItem

from . import drawing_languages
from .db import decode_point_remarks, point_remark_key


REMARKS = "schematic_remarks"
PART_REMARK = "part"
STYLE_KEY = "schematic/remark_style"
CROSS_TABLE_STYLE_KEY = "schematic/cross_block_remark_table"
CROSS_TABLE_FIELDS = {
    "width": (230, 100, 1200), "number_percent": (25, 10, 65),
    "header_pt": (9, 4, 72), "body_pt": (8, 4, 72),
    "row_height": (22, 12, 160), "gap": (16, 0, 300),
}


def cross_table_style():
    data = QSettings().value(CROSS_TABLE_STYLE_KEY, {})
    data = data if isinstance(data, dict) else {}
    style = {"family": str(data.get("family") or "")}
    for key, (default, low, high) in CROSS_TABLE_FIELDS.items():
        try:
            style[key] = max(low, min(high, int(data.get(key, default))))
        except (TypeError, ValueError, OverflowError):
            style[key] = default
    return style


def cross_table_cells(anchor, title, headings, rows, style):
    """Return the title, headers and wrapped cells of the schematic remark table."""
    header = QFont(style["family"]) if style["family"] else QFont()
    header.setPointSize(style["header_pt"])
    header.setBold(True)
    body = QFont(header)
    body.setPointSize(style["body_pt"])
    body.setBold(False)
    width = style["width"]
    number_width = width * style["number_percent"] / 100
    x, y = anchor.x() + style["gap"], anchor.y()
    cells = []
    for index, values in enumerate(((title,), headings, *rows)):
        font = header if index < 2 else body
        metrics = QFontMetricsF(font)
        widths = (width,) if index == 0 else (number_width, width - number_width)
        wrap = Qt.TextFlag.TextWrapAnywhere.value
        height = max(style["row_height"], *(metrics.boundingRect(
            QRectF(0, 0, w - 8, 10000), wrap, text).height() + 6 for w, text in zip(widths, values)))
        left = x
        for column, (w, text) in enumerate(zip(widths, values)):
            align = (Qt.AlignmentFlag.AlignHCenter if index < 2 or column == 0 else Qt.AlignmentFlag.AlignLeft)
            cells.append((QRectF(left, y, w, height), text, font,
                          wrap | align.value | Qt.AlignmentFlag.AlignVCenter.value))
            left += w
        y += height
    natural_height = y - anchor.y()
    height = max(natural_height, style.get("height", 0))
    if height > natural_height:
        factor = height / natural_height
        for cell, *_ in cells:
            cell.setRect(cell.x(), anchor.y() + (cell.y() - anchor.y()) * factor,
                         cell.width(), cell.height() * factor)
    return QRectF(x, anchor.y(), width, height), cells


def remark_style():
    style = QSettings().value(STYLE_KEY, {})
    style = style if isinstance(style, dict) else {}
    color = QColor(str(style.get("color") or "#000000"))
    if not color.isValid():
        color = QColor("#000000")

    def number(key, default, low, high):
        try:
            return max(low, min(high, float(style.get(key, default))))
        except (ValueError, TypeError):
            return default

    return {
        "family": str(style.get("family") or ""),
        "color": color.name(QColor.NameFormat.HexArgb if color.alpha() < 255
                            else QColor.NameFormat.HexRgb),
        "size": number("size", 10, 4, 72),
        "max_dist": number("max_dist", 160, 0, 2000),
    }


def remark_text(part, device, key, point_remarks=None):
    if key == PART_REMARK:
        library_remark = "" if part.get("kind") == "cabinet" else device.get("remark")
        return str(part.get("remark") or "").strip() or str(library_remark or "").strip()
    if point_remarks is None:
        point_remarks = decode_point_remarks(part.get("pin_remarks"))
    if key in point_remarks:
        return point_remarks[key].strip()
    for connector in device.get("connectors") or ():
        for pin in connector.get("pins") or ():
            if point_remark_key(connector.get("id"), pin.get("id")) == key:
                return str(pin.get("remark") or "").strip()
    return ""


def remark_offsets(element):
    offsets = element.get(REMARKS)
    return offsets if isinstance(offsets, dict) else {}


class DeviceRemarkItem(QGraphicsSimpleTextItem):
    """A movable text label whose center stays within range of its owner."""

    def __init__(self, owner, key, anchor, text, offset, style, *, dark):
        super().__init__(owner)
        self.owner = owner
        self.key = key
        self.anchor = anchor
        self._max_dist = style["max_dist"]
        self._drag_start = None
        self.setZValue(2)
        self._ink = QColor(style["color"])
        self.refresh_ink(dark)
        self._apply_style(text, style)
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        try:
            delta = QPointF(*map(float, offset))
            if not all(map(math.isfinite, (delta.x(), delta.y()))):
                raise ValueError
        except (TypeError, ValueError):
            delta = QPointF(self.boundingRect().width() / 2 + 12,
                            -owner.shape().boundingRect().height() / 2 - 18
                            if key == PART_REMARK else -16)
        self.setPos(anchor + delta - self.transformOriginPoint())

    def _apply_style(self, text, style):
        self.setText(drawing_languages.display(self.owner.scene_ref, "schematic", text))
        font = QFont()
        if style["family"]:
            font.setFamily(style["family"])
        font.setPointSizeF(style["size"])
        self.setFont(font)
        self.setTransformOriginPoint(self.boundingRect().center())
        self.setRotation(-self.owner.rotation())

    def refresh_ink(self, dark):
        color = QColor(self._ink)
        if dark and color.name() == "#000000":
            color.setRgb(255, 255, 255, color.alpha())
        self.setBrush(color)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange:
            delta = value + self.transformOriginPoint() - self.anchor
            distance = math.hypot(delta.x(), delta.y())
            if distance > self._max_dist:
                return self.anchor + delta * (self._max_dist / distance) - self.transformOriginPoint()
        return super().itemChange(change, value)

    def mousePressEvent(self, event):
        scene = self.owner.scene_ref
        if (event.button() == Qt.MouseButton.LeftButton and scene is not None and not scene.read_only
                and self.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable):
            self._drag_start = self.pos()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        scene = self.owner.scene_ref
        start, self._drag_start = self._drag_start, None
        if start is None or scene is None or scene.read_only or self.pos() == start:
            return
        delta = self.pos() + self.transformOriginPoint() - self.anchor
        offsets = remark_offsets(self.owner.element)
        if self.key in offsets:
            offsets[self.key] = [delta.x(), delta.y()]
            scene.device_remark_changed.emit()
