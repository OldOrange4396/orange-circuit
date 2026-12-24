"""图形化符号与点位编辑器。

用户可以在画布上手工绘制元件图形（矩形 / 椭圆 / 直线 / 文字 / 图片），
引脚点位由插头与引脚定义自动生成（可在画布上拖动微调），最后序列化成 JSON
存到 devices.symbol / connectors.symbol 字段。
"""
import base64
import json
import math
import os
import re
import uuid
import zlib

from PySide6.QtCore import QBuffer, QByteArray, QEvent, QMimeData, QLineF, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QIcon, QImage, QPainter,
                           QPainterPath, QPen, QKeySequence, QPixmap, QShortcut, QTransform)
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QGroupBox, QGraphicsEllipseItem, QGraphicsItem,
                               QGraphicsLineItem, QGraphicsPathItem, QGraphicsPixmapItem,
                               QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem,
                               QGraphicsView, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox,
                               QPlainTextEdit, QPushButton, QRubberBand,
                               QSplitter, QTabBar, QToolBar, QToolButton, QVBoxLayout, QWidget,
                               QDoubleSpinBox, QComboBox, QSizePolicy, QSlider,
                               QGridLayout, QScrollArea, QFrame, QStyle, QStyleOptionToolButton)

from .canvas import DEFAULT_SYMBOL_TEXT_COLOR, color_to_str, pick_color_alpha
from .gallery import record_import, type_of_name
from .gallery_ui import pick_gallery_files
from .import_progress import run_import
from .layout_state import remember_splitter
from .text_format import TextFormatButtons, apply_text_format, text_format
from .symbol_text import draw_centered_text, text_block
from . import drawing_icons, i18n, theme


SYMBOL_GRAPHICS_MIME = "application/x-orangecircuit-symbol-graphics"

PIN_GRID = 10.0        # 引脚网格吸附 = 图纸背景网格间距
PIN_MIN_SPACING = 10.0  # 引脚最小间距 = 图纸背景网格间距
SHAPE_GRID = 5.0       # 图形拖动/缩放吸附 = 编辑器背景网格间距
                       # （拖动按网格步进，避免缩放偏小时"拖一点方框飞很快"）
DEFAULT_PIN_COLOR = "#d32f2f"   # 点位默认颜色（与图纸渲染 _paint_pin_markers 一致）
# 属性面板默认调色板（黑、白 + 红橙黄绿青蓝紫粉），图形化网格显示，不写文字/编号
COMMON_COLORS = [
    ("黑", "#000000"), ("白", "#ffffff"), ("红", "#c62828"), ("橙", "#f9a825"),
    ("黄", "#ffff00"), ("绿", "#2e7d32"), ("青", "#0097a7"), ("蓝", "#1565c0"),
    ("紫", "#6a1b9a"), ("粉", "#ec407a"),
]
COLOR_COLS = 5                      # 调色板每行色块数（10 色 → 5×2 网格）


def _alpha_pixmap(path):
    """读取图片并强制保留透明通道：透明底 PNG/GIF/WEBP 等在编辑器与图纸上仍是透明。"""
    img = QImage(path)
    if not img.isNull():
        if img.format() != QImage.Format.Format_ARGB32:
            img = img.convertToFormat(QImage.Format.Format_ARGB32)
        return QPixmap.fromImage(img)
    return QPixmap(path)


def _custom_colors():
    """读取用户自定义追加的默认色（QSettings 持久化，跨工程保留）。"""
    from PySide6.QtCore import QSettings
    raw = QSettings("LaoJuZhiTu", "SymbolEditor").value("custom_colors", "")
    out = []
    for item in str(raw or "").split(","):
        c = QColor(item.strip())
        if item.strip() and c.isValid():
            out.append(c.name())
    return out


def _add_custom_color(hexv):
    """把颜色追加到自定义默认色（已存在则跳过）。"""
    from PySide6.QtCore import QSettings
    c = QColor(hexv)
    if not c.isValid():
        return
    cols = _custom_colors()
    if c.name() in cols or c.name() in [h for _n, h in COMMON_COLORS]:
        return
    cols.append(c.name())
    QSettings("LaoJuZhiTu", "SymbolEditor").setValue("custom_colors", ",".join(cols))


def _fill_brush(fill, stroke="#212121"):
    """填充画刷：有颜色 → 实心（可带透明度）；空 → 完全透明（镂空）。"""
    if fill:
        return QBrush(_ink(fill))
    return QBrush(Qt.BrushStyle.NoBrush)


def _ink(color):
    """编辑器图形颜色：跟随图纸底色自动适配（黑底时黑↔白、彩色提亮）。"""
    from .canvas import INK
    return INK(color)


def _clamped_pos(item, value):
    """限制 item 移动后的位置：包围盒整体钳制在场景范围内，防止拖出画布。
    包围盒用 mapRectToScene 取真实场景范围（带旋转的图形也正确）。"""
    scene = item.scene()
    if scene is None:
        return value
    rect = scene.sceneRect()
    if rect.isEmpty():
        return value
    dx = value.x() - item.pos().x()
    dy = value.y() - item.pos().y()
    br = item.mapRectToScene(item.boundingRect()).translated(dx, dy)
    fix_x = fix_y = 0.0
    if br.width() < rect.width():
        if br.left() < rect.left():
            fix_x = rect.left() - br.left()
        elif br.right() > rect.right():
            fix_x = rect.right() - br.right()
    if br.height() < rect.height():
        if br.top() < rect.top():
            fix_y = rect.top() - br.top()
        elif br.bottom() > rect.bottom():
            fix_y = rect.bottom() - br.bottom()
    if fix_x or fix_y:
        return QPointF(value.x() + fix_x, value.y() + fix_y)
    return value


def _grid_coordinate(value, grid, lower, upper):
    """把坐标限制到范围内的整格，避免边界钳制后离开网格。"""
    first = math.ceil(lower / grid)
    last = math.floor(upper / grid)
    tick = round(value / grid)
    return grid * (max(first, min(last, tick)) if first <= last else tick)


class _SymbolSpinBox(QDoubleSpinBox):
    def wheelEvent(self, event):
        event.ignore()


class _SymbolSlider(QSlider):
    def wheelEvent(self, event):
        event.ignore()


class _PinLabelText(QGraphicsSimpleTextItem):
    """点位序号文字：可直接拖动调整位置，偏移随符号保存，图纸渲染同步生效。

    lr_x 和 lr_y 是文字中心相对点位的偏移。
    """

    def __init__(self, text, parent):
        super().__init__(text, parent)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setToolTip(i18n.tr("序号：拖动可调整位置（相对点位保存，图纸同步生效）"))
        self._dragging = False

    def mouseMoveEvent(self, event):
        self._dragging = True
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._dragging = False
        super().mouseReleaseEvent(event)
        if self.scene() is not None:
            self.scene().update()

    def itemChange(self, change, value):
        if getattr(self, "_positioning_label", False) or (
                self.scene() is not None and getattr(self.scene(), "_group_moving", False)):
            return super().itemChange(change, value)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            center = self.boundingRect().center()
            target = value + center
            value = QPointF(round(target.x()), round(target.y())) - center
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)


class _PinDot(QGraphicsEllipseItem):
    """引脚热点：一个小圆点 + 序号标签，可拖动、可删除；按插头分色。"""

    RADIUS = 4

    def __init__(self, pin_id, label, x, y):
        super().__init__(-self.RADIUS, -self.RADIUS, self.RADIUS * 2, self.RADIUS * 2)
        self.pin_id = pin_id          # int 或 str
        self.label = label or str(pin_id)
        self.model = ""               # 所属插头型号（分插头布置用）
        self.show_label = True        # 引脚序号显隐：删除序号 = 隐藏（不删引脚）
        self._radius = float(self.RADIUS)
        self._label_custom = False    # 序号位置是否被用户手动调整过
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setBrush(QBrush(_ink(DEFAULT_PIN_COLOR)))
        self.setPen(QPen(_ink("#212121"), 1.2))
        self._color = DEFAULT_PIN_COLOR   # 点位颜色：编辑器与图纸渲染保持一致
        self.setPos(x, y)
        self.setZValue(10.0)   # 引脚永远在矩形/椭圆等形状之上，不被遮挡
        self.text_item = _PinLabelText(self.label, self)
        f = QFont()
        f.setPointSizeF(7.5)
        self.text_item.setFont(f)
        self.text_item.setBrush(QBrush(_ink(DEFAULT_SYMBOL_TEXT_COLOR)))
        # 默认序号在圆点正上方，位置可在画布上拖动或右侧面板输入数值微调
        self.set_label_offset(0, -self.RADIUS - 2 - self.text_item.boundingRect().height() / 2,
                              custom=False)

    def set_radius(self, radius):
        """调整点位圆点半径（符号级设置，图纸渲染同步）。"""
        r = max(1.0, min(10.0, float(radius)))
        if abs(r - self._radius) < 0.01:
            return
        self.prepareGeometryChange()
        self._radius = r
        self.setRect(-r, -r, r * 2, r * 2)
        if not self._label_custom:
            self.set_label_offset(0, -r - 2 - self.text_item.boundingRect().height() / 2,
                                  custom=False)

    def radius(self):
        return self._radius

    def label_offset(self):
        """返回序号中心相对点位的偏移。"""
        center = self.text_item.pos() + self.text_item.boundingRect().center()
        return round(center.x(), 2), round(center.y(), 2)

    def set_label_offset(self, lx, ly, custom=True):
        """按中心偏移摆放序号文字。"""
        self._label_custom = bool(custom)
        self.text_item._positioning_label = True
        try:
            self.text_item.setPos(QPointF(float(lx), float(ly)) - self.text_item.boundingRect().center())
        finally:
            self.text_item._positioning_label = False

    def set_show_label(self, show):
        """显示/隐藏引脚序号（图形化编辑器里删除序号即隐藏，图纸同步不显示）。

        重新显示时按引脚名字自动生成文字，保持原序号位置不变。
        """
        self.show_label = bool(show)
        if self.show_label:
            self.set_label(self.label)
            self.text_item.setVisible(True)
        else:
            self.text_item.setVisible(False)
            self.text_item.setSelected(False)
        self.update()

    def set_label(self, label):
        """更新引脚序号文字：设备库改号后，画布上的点位编号实时跟随。"""
        self.label = str(label or "") or str(self.pin_id)
        if self.show_label:
            x, y = self.label_offset()
            self.text_item.setText(self.label)
            self.set_label_offset(x, y, custom=self._label_custom)
        self.update()

    def set_group(self, model, color):
        """设置所属插头与分组颜色。"""
        self.model = model or ""
        self.set_color(color)

    def set_color(self, color):
        """设置点位颜色（编辑器显示与图纸渲染共用此颜色）。"""
        self._color = str(color or DEFAULT_PIN_COLOR)
        self.setBrush(QBrush(_ink(self._color)))
        if self.model:
            self.setToolTip(i18n.trf("插头: {model}\n引脚: {label}",
                                     model=self.model, label=self.label))

    def shape(self):
        # 让点击范围包含标签（序号被删除后只保留圆点）
        path = QPainterPath()
        rect = self.rect()
        if self.show_label:
            text_rect = self.text_item.boundingRect().translated(self.text_item.pos())
            rect = rect.united(text_rect)
        path.addRect(rect.adjusted(-2, -2, 2, 2))
        return path

    def itemChange(self, change, value):
        if self.scene() is not None and getattr(self.scene(), "_group_moving", False):
            return super().itemChange(change, value)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = self.grid_position(value)
            for it in self.scene().items():
                if it is not self and isinstance(it, _PinDot):
                    if math.hypot(it.x() - value.x(), it.y() - value.y()) < PIN_MIN_SPACING - 0.1:
                        return self.pos()
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)

    def grid_position(self, value):
        area = self.scene().sceneRect()
        rect = self.boundingRect()
        return QPointF(
            _grid_coordinate(value.x(), PIN_GRID, area.left() - rect.left(),
                             area.right() - rect.right()),
            _grid_coordinate(value.y(), PIN_GRID, area.top() - rect.top(),
                             area.bottom() - rect.bottom()))

    def to_dict(self):
        lr_x, lr_y = self.label_offset()
        return {"pin_id": self.pin_id, "x": round(self.pos().x(), 2),
                "y": round(self.pos().y(), 2), "label": self.label,
                "color": self._color, "lr_x": lr_x, "lr_y": lr_y, "lr_anchor": "center",
                "show_label": bool(self.show_label)}


def _rot_dict(item):
    """保存图形旋转、镜像和变换参考点。"""
    transform = item.transform()
    flags = {key: True for key, scale in (
        ("mirror_x", transform.m11()), ("mirror_y", transform.m22())) if scale < 0}
    if abs(item.rotation()) < 0.05 and not flags:
        return {}
    return {"rotation": round(item.rotation(), 1),
            "px": round(item.pos().x(), 2), "py": round(item.pos().y(), 2), **flags}


def _label_scope_for(text):
    """说明文字的作用范围。

    含当前引脚字段或 {point_remark} 的说明按点位逐个显示（scope=pin）；
    其它（含 {pin:引脚ID} 这种显式引用）属于整个元件，只显示一次（scope=part）。
    """
    return "pin" if re.search(
        r"\{(?:pin|pin_def|pin_desc|pin_remark|point_remark)\}", text or "") else "part"


class _DragMixin:
    """自定义绝对式拖动（接管 Qt 内置 ItemIsMovable 拖动）。

    根因：Qt 内置拖动会把位移经 item 的 sceneTransform 逆映射重新换算，
    图形一旦带旋转（rotation != 0），按住点离图形原点越远，位移失真越大，
    表现为"鼠标动一点、图形飘得很远"。点位从不旋转且按住点恰在原点
    （圆心）上，所以点位拖动一直正常。

    修复：mouseMove 里直接 setPos(按下时起始 pos + 场景位移)，
    全程不做任何变换映射——任意旋转角度、任意按住点都严格 1:1 跟手；
    网格吸附与画布边界钳制仍由各 item 的 itemChange 统一完成。
    """

    def _drag_peers(self):
        """一起移动的多选集合（含自己）：所有选中的可移动项（含点位）。"""
        scene = self.scene()
        if scene is None:
            return [self]
        peers = [it for it in scene.selectedItems()
                 if it.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable]
        return peers or [self]

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            scene = self.scene()
            self._drag_moved = False
            self._drag_ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            self._drag_was_selected = self.isSelected()
            if not self._drag_was_selected and scene is not None:
                if not self._drag_ctrl:
                    scene.clearSelection()
                self.setSelected(True)
            self._drag_start_scene = QPointF(event.scenePos())
            self._drag_start_pos = [(it, QPointF(it.pos())) for it in self._drag_peers()]
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if getattr(self, "_drag_start_pos", None) is not None:
            self._drag_moved = True
            delta = event.scenePos() - self._drag_start_scene
            for it, start in self._drag_start_pos:
                it.setPos(start + delta)   # 吸附/钳制由各 item 的 itemChange 完成
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if getattr(self, "_drag_start_pos", None) is not None:
            # Ctrl+点击（未拖动）= 从多选中取消自己（与 Qt 默认交互一致）
            if self._drag_ctrl and self._drag_was_selected and not self._drag_moved:
                self.setSelected(False)
            self._drag_start_pos = None
            if self.scene() is not None:
                self.scene().update()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _ResizeMixin(_DragMixin):
    """拖拽手柄调大小：选中后画出角部/端点手柄，直接拖动即可改尺寸（网格吸附）。

    子类需实现：
    - _resize_handles() -> [(key, 局部坐标), ...]
    - _apply_resize(key, 局部吸附坐标)
    """

    HANDLE = 9.0

    def _init_resize(self):
        self.setAcceptHoverEvents(True)
        self._resizing_key = None
        self._resize_base = None

    def _begin_resize(self, key):
        """开始缩放：记录初始几何（Shift 等比缩放用）。"""
        self._resize_base = self._base_geometry(key)

    def _base_geometry(self, key):
        """缩放前的几何快照；子类覆盖（矩形/椭圆返回 rect，直线返回 line）。"""
        return None

    def _shift_adjust(self, key, p):
        """按住 Shift 时按初始矩形宽高比等比缩放（固定左上角）。"""
        base = self._resize_base
        if not isinstance(base, QRectF):
            return p
        w0, h0 = base.width(), base.height()
        if w0 <= 0 or h0 <= 0:
            return p
        w = max(4.0, p.x() - base.left())
        h = max(4.0, p.y() - base.top())
        s = max(w / w0, h / h0)
        return QPointF(base.left() + w0 * s, base.top() + h0 * s)

    def _snap(self, v):
        return round(v / SHAPE_GRID) * SHAPE_GRID

    def _handle_at(self, pos):
        for key, pt in self._resize_handles():
            if (abs(pos.x() - pt.x()) <= self.HANDLE / 2 + 2
                    and abs(pos.y() - pt.y()) <= self.HANDLE / 2 + 2):
                return key
        return None

    def paint(self, painter, option, widget=None):
        super().paint(painter, option, widget)
        if self.isSelected():
            painter.setPen(QPen(QColor("#1e88e5"), 1))
            painter.setBrush(QBrush(QColor("#1e88e5")))
            for _key, pt in self._resize_handles():
                painter.drawRect(QRectF(pt.x() - self.HANDLE / 2, pt.y() - self.HANDLE / 2,
                                        self.HANDLE, self.HANDLE))

    def hoverMoveEvent(self, event):
        self.setCursor(Qt.CursorShape.SizeFDiagCursor if self._handle_at(event.pos())
                       else Qt.CursorShape.ArrowCursor)
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            key = self._handle_at(event.pos())
            if key is not None:
                self._resizing_key = key
                self._begin_resize(key)
                self.setSelected(True)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resizing_key is not None:
            lp = self.mapFromScene(event.scenePos())
            p = QPointF(self._snap(lp.x()), self._snap(lp.y()))
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                p = self._shift_adjust(self._resizing_key, p)
            self._apply_resize(self._resizing_key, p)
            self.prepareGeometryChange()
            if self.scene():
                self.scene().mark_dirty()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._resizing_key is not None:
            self._resizing_key = None
            self._resize_base = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def boundingRect(self):
        # 手柄画在几何框边上，需外扩包围盒，避免拖动时留下残影
        return super().boundingRect().adjusted(-self.HANDLE, -self.HANDLE,
                                               self.HANDLE, self.HANDLE)


class _RectItem(_ResizeMixin, QGraphicsRectItem):
    def __init__(self, x, y, w, h, stroke="#212121", fill=""):
        super().__init__(x, y, w, h)
        self._init_resize()
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setBrush(_fill_brush(fill, stroke))
        self.setPen(QPen(_ink(stroke), 1.4))
        self._stroke = stroke
        self._fill = fill

    def _base_geometry(self, key):
        return QRectF(self.rect())

    def _resize_handles(self):
        r = self.rect()
        return [("br", r.bottomRight())]

    def _apply_resize(self, key, p):
        r = self.rect()
        self.setRect(r.left(), r.top(),
                     max(4.0, p.x() - r.left()), max(4.0, p.y() - r.top()))

    def itemChange(self, change, value):
        if self.scene() is not None and getattr(self.scene(), "_group_moving", False):
            return super().itemChange(change, value)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            # 网格吸附：拖动按 5px 步进（与背景网格一致），缩放偏小时也易于控制
            value = QPointF(round(value.x() / SHAPE_GRID) * SHAPE_GRID,
                            round(value.y() / SHAPE_GRID) * SHAPE_GRID)
            value = _clamped_pos(self, value)   # 防止拖出画布范围
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)

    def to_dict(self):
        r = self.rect()
        d = {"type": "rect", "x": round(self.pos().x() + r.x(), 2),
             "y": round(self.pos().y() + r.y(), 2), "w": round(r.width(), 2),
             "h": round(r.height(), 2), "stroke": self._stroke, "fill": self._fill}
        d.update(_rot_dict(self))
        return d


class _DxfItem(_RectItem):
    """一个完整的 DXF 图形项，内部保留矢量曲线和真实文字。"""
    def __init__(self, data):
        from .dxf_symbol import DEFAULT_DXF_LINE_WIDTH, decode_path
        self._data = json.loads(json.dumps(data))
        for key in ("rotation", "px", "py", "mirror_x", "mirror_y"):
            self._data.pop(key, None)
        self._path = decode_path(data["commands"])
        self._fills = [decode_path(commands) for commands in data.get("fills", [])]
        self.line_width = float(data.get("line_width", DEFAULT_DXF_LINE_WIDTH))
        super().__init__(data.get("x", 0), data.get("y", 0), data["w"], data["h"],
                         data.get("stroke", "#212121"))

    def paint(self, painter, option, widget=None):
        from .dxf_symbol import paint_dxf
        r = self.rect()
        data = dict(self._data, x=r.x(), y=r.y(), w=r.width(), h=r.height(),
                    line_width=self.line_width)
        data.update(_rot_dict(self))
        paint_dxf(painter, data, _ink(self._stroke), self._path, self._fills,
                  text_color=_ink(data.get("text_color") or DEFAULT_SYMBOL_TEXT_COLOR))
        if self.isSelected():
            painter.setPen(QPen(QColor("#1e88e5"), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(r)
            painter.setBrush(QColor("#1e88e5"))
            painter.drawRect(QRectF(r.bottomRight() - QPointF(self.HANDLE/2, self.HANDLE/2),
                                    QSize(self.HANDLE, self.HANDLE)))

    def to_dict(self):
        r = self.rect()
        data = dict(self._data, x=self.pos().x()+r.x(), y=self.pos().y()+r.y(),
                    w=r.width(), h=r.height(), stroke=self._stroke, line_width=self.line_width)
        data.update(_rot_dict(self))
        return data

    def mouseDoubleClickEvent(self, event):
        if self._data.get("manual"):
            from .manual_dxf import edit_drawing
            from .dxf_symbol import decode_path
            event.accept()
            data = edit_drawing(event.widget(), state=self._data["manual"])
            if data:
                r = self.rect()
                # 以原图比例为准，单条水平线/垂直线增加图元后也保持可见。
                scale = max(r.width(), r.height()) / max(self._data["source_w"], self._data["source_h"])
                rect = QRectF(0, 0, data["source_w"]*scale, data["source_h"]*scale)
                rect.moveCenter(r.center())
                self.setRect(rect)
                self._data.update(data)
                self._path = decode_path(data["commands"])
                self._fills = [decode_path(c) for c in data["fills"]]
                self.update()
                self.scene().mark_dirty()
            return
        from .dxf_symbol import text_font
        r = self.rect()
        p = QPointF((event.pos().x()-r.x())*self._data["source_w"]/r.width(),
                    (event.pos().y()-r.y())*self._data["source_h"]/r.height())
        for text in reversed(self._data.get("texts", [])):
            inverse, valid = QTransform(*text["matrix"]).inverted()
            if valid and QFontMetricsF(text_font(text)).boundingRect(
                    text["text"]).contains(inverse.map(p)):
                value, ok = QInputDialog.getText(event.widget(), "修改 DXF 文字", "文字：",
                                                text=text["text"])
                if ok:
                    text["text"] = value
                    self.update()
                    if self.scene(): self.scene().mark_dirty()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)


class _EllipseItem(_ResizeMixin, QGraphicsEllipseItem):
    def __init__(self, cx, cy, rx, ry, stroke="#212121", fill=""):
        super().__init__(cx - rx, cy - ry, rx * 2, ry * 2)
        self._init_resize()
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setBrush(_fill_brush(fill, stroke))
        self.setPen(QPen(_ink(stroke), 1.4))
        self._stroke = stroke
        self._fill = fill
        self._cx, self._cy = cx, cy

    def _base_geometry(self, key):
        return QRectF(self.rect())

    def _resize_handles(self):
        r = self.rect()
        return [("br", r.bottomRight())]

    def _apply_resize(self, key, p):
        r = self.rect()
        self.setRect(r.left(), r.top(),
                     max(4.0, p.x() - r.left()), max(4.0, p.y() - r.top()))

    def itemChange(self, change, value):
        if self.scene() is not None and getattr(self.scene(), "_group_moving", False):
            return super().itemChange(change, value)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = QPointF(round(value.x() / SHAPE_GRID) * SHAPE_GRID,
                            round(value.y() / SHAPE_GRID) * SHAPE_GRID)
            value = _clamped_pos(self, value)   # 防止拖出画布范围
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)

    def to_dict(self):
        r = self.rect()
        d = {"type": "ellipse", "cx": round(self.pos().x() + r.center().x(), 2),
             "cy": round(self.pos().y() + r.center().y(), 2),
             "rx": round(r.width() / 2, 2), "ry": round(r.height() / 2, 2),
             "stroke": self._stroke, "fill": self._fill}
        d.update(_rot_dict(self))
        return d


class _LineItem(_ResizeMixin, QGraphicsLineItem):
    def __init__(self, x1, y1, x2, y2, stroke="#212121"):
        super().__init__(x1, y1, x2, y2)
        self._init_resize()
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setPen(QPen(_ink(stroke), 1.6))
        self._stroke = stroke

    def _resize_handles(self):
        ln = self.line()
        return [("p1", ln.p1()), ("p2", ln.p2())]

    def _base_geometry(self, key):
        return QLineF(self.line())

    def _shift_adjust(self, key, p):
        """按住 Shift：沿原方向缩放任一端点（保持直线角度）。"""
        base = self._resize_base
        if not isinstance(base, QLineF):
            return p
        anchor = base.p2() if key == "p1" else base.p1()
        moving = base.p1() if key == "p1" else base.p2()
        dx, dy = moving.x() - anchor.x(), moving.y() - anchor.y()
        length = math.hypot(dx, dy)
        if length < 0.01:
            return p
        ux, uy = dx / length, dy / length
        proj = (p.x() - anchor.x()) * ux + (p.y() - anchor.y()) * uy
        proj = max(4.0, proj)
        return QPointF(anchor.x() + ux * proj, anchor.y() + uy * proj)

    def _apply_resize(self, key, p):
        ln = self.line()
        if key == "p1":
            self.setLine(QLineF(p, ln.p2()))
        else:
            self.setLine(QLineF(ln.p1(), p))

    def itemChange(self, change, value):
        if self.scene() is not None and getattr(self.scene(), "_group_moving", False):
            return super().itemChange(change, value)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = QPointF(round(value.x() / SHAPE_GRID) * SHAPE_GRID,
                            round(value.y() / SHAPE_GRID) * SHAPE_GRID)
            value = _clamped_pos(self, value)   # 防止拖出画布范围
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)

    def to_dict(self):
        ln = self.line()
        p = self.pos()
        d = {"type": "line", "x1": round(p.x() + ln.x1(), 2),
             "y1": round(p.y() + ln.y1(), 2), "x2": round(p.x() + ln.x2(), 2),
             "y2": round(p.y() + ln.y2(), 2), "stroke": self._stroke}
        d.update(_rot_dict(self))
        return d


class _TextItem(_DragMixin, QGraphicsSimpleTextItem):
    def __init__(self, text, x, y, stroke=DEFAULT_SYMBOL_TEXT_COLOR, size=9, *, formatting=None):
        super().__init__(text)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setBrush(QBrush(_ink(stroke)))
        f = QFont()
        f.setPointSizeF(size)
        self.setFont(f)
        self.setPos(x, y)
        self._stroke = stroke
        self._size = size
        self._text = text
        self.set_formatting(formatting)

    def boundingRect(self):
        return text_block(self.font(), self.text())[0]

    def shape(self):
        path = QPainterPath()
        path.addRect(self.boundingRect())
        return path

    def contains(self, point):
        return self.boundingRect().contains(point)

    def paint(self, painter, option, widget=None):
        painter.setFont(self.font())
        painter.setPen(QPen(self.brush().color()))
        draw_centered_text(painter, QPointF(), self.text())
        if self.isSelected():
            painter.setPen(QPen(QColor("#78909c"), 0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.boundingRect())

    def center_legacy_position(self):
        bounds = self.boundingRect()
        center = self.mapToParent(QPointF(bounds.width() / 2, bounds.height() / 2))
        scene = self.scene()
        moving = getattr(scene, "_group_moving", False)
        if scene is not None:
            scene._group_moving = True
        try:
            self.setPos(center)
        finally:
            if scene is not None:
                scene._group_moving = moving

    def set_formatting(self, formatting):
        self.formatting = text_format(formatting)
        self.setFont(apply_text_format(self.font(), self.formatting))

    def itemChange(self, change, value):
        if self.scene() is not None and getattr(self.scene(), "_group_moving", False):
            return super().itemChange(change, value)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = QPointF(round(value.x() / SHAPE_GRID) * SHAPE_GRID,
                            round(value.y() / SHAPE_GRID) * SHAPE_GRID)
            value = _clamped_pos(self, value)   # 防止拖出画布范围
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)

    def to_dict(self):
        d = {"type": "text", "text": self._text, "x": round(self.pos().x(), 2),
             "y": round(self.pos().y(), 2), "stroke": self._stroke, "size": self._size,
             "anchor": "center"}
        d.update({key: value for key, value in self.formatting.items() if value})
        d.update(_rot_dict(self))
        return d


class _PinLabelItem(_TextItem):
    """说明文字（模板点位编辑专用）：预览占位符替换结果，保存后适配所有引脚/零部件。

    - 位置可拖动、字号/颜色/角度可在右侧面板修改、双击可编辑文字内容；
    - template_text 保存模板原文（可含 {pin} {name} {plug} {count} 占位符），
      画布上显示的是预览替换结果，与图纸渲染规则一致；
    - scope="pin"：每个引脚显示各自替换结果；scope="part"：每个零部件实例只显示一次；
    - 序列化时存入模板 labels（rotation/scope 一并保存），不作为普通图形。
    """

    def __init__(self, preview_text, x, y, stroke=DEFAULT_SYMBOL_TEXT_COLOR, size=7.5,
                 rotation=0.0, scope="pin", *, formatting=None, legacy_anchor=False):
        super().__init__(preview_text or "1", x, y, stroke, size, formatting=formatting)
        self.template_text = preview_text or "{pin}"
        self._scope = "part" if scope == "part" else "pin"
        self._legacy_anchor = legacy_anchor
        self.setRotation(float(rotation or 0))
        self.setToolTip(i18n.tr(
            "说明文字：双击改内容（支持 {name}零部件名称 {element}元件名称 "
            "{remark}元件备注 {plug}插头型号 {pin}引脚序号 {pin:引脚ID}指定引脚 "
            "{pin_def}引脚类型 {pin_desc}引脚定义 {pin_remark}引脚备注；"
            "不含定义时即普通文字）；\n"
            "位置拖动、字号/颜色/角度在右侧面板修改；保存后按占位符适配"))

    def _editor_dialog(self):
        """向上找到承载编辑器的 SymbolEditorDialog（用于复用同一套说明对话框）。"""
        w = self.scene().views()[0].parent() if self.scene() and self.scene().views() else None
        while w is not None and not hasattr(w, "_label_preview"):
            w = w.parent()
        return w

    def _apply_preview(self):
        """向上找到对话框用 _label_preview 替换占位符；找不到则显示原文。

        预览替换结果为空时（如 {part}/{remark} 这类只有图纸/项目元件才有的值），
        仍显示模板原文：否则说明在编辑器里会变成空串而“看不见”，
        但保存后在图纸上又能正常显示。
        """
        w = self._editor_dialog()
        text = w._label_preview(self.template_text) if w is not None \
            else self.template_text
        self.setText(text if str(text).strip() else self.template_text)
        if self._legacy_anchor:
            self._legacy_anchor = False
            self.center_legacy_position()

    def mouseDoubleClickEvent(self, event):
        editor = self._editor_dialog()
        if editor is not None:
            editor._edit_label(self)
            event.accept()
            return
        dlg = _LabelDialog(None, None, True, self.template_text, formatting=self.formatting)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            event.accept()
            return
        text = dlg.text().strip()
        if text:
            self.template_text = text
            self.set_formatting(dlg.format_buttons.values())
            # 文字改完后按新内容重算作用范围：{pin:引脚ID} 属元件级，只显示一次
            self._scope = _label_scope_for(text)
            self._apply_preview()
            if self.scene():
                self.scene().mark_dirty()
        event.accept()

    def to_dict(self):
        d = super().to_dict()
        d["text"] = self.template_text          # 存模板原文（占位符），不是预览
        d["rotation"] = round(self.rotation(), 1)
        d["scope"] = self._scope
        return d


class _XrefNoteItem(QGraphicsItem):
    """画布上的交叉引用说明框：可拖动排布位置，双击回到右侧输入框编辑。

    位置以“相对符号原点”的局部坐标保存为 xref_note_x / xref_note_y，
    与原理图页面元素使用同一组字段名（xref_note / xref_note_hidden），
    因此图纸端可直接读取，不需要另建一套数据。
    """

    SNAP = 5.0   # 拖动吸附步长（与图纸说明框一致）

    def __init__(self, text, on_moved=None, on_edit=None):
        super().__init__()
        self._text = str(text or "")
        self._on_moved = on_moved
        self._on_edit = on_edit
        self._restoring = True
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setZValue(20.0)   # 说明框浮在图形与点位之上
        self.setToolTip(i18n.tr("交叉引用说明：拖动可排布位置；双击可编辑文字"))
        self._restoring = False

    def text(self):
        return self._text

    def set_text(self, text):
        text = str(text or "")
        if text == self._text:
            return
        self.prepareGeometryChange()
        self._text = text
        self.update()

    def _font(self):
        f = QFont()
        f.setPointSizeF(7.5)
        return f

    def boundingRect(self):
        fm = QFontMetricsF(self._font())
        lines = self._text.split("\n") or [""]
        w = max((fm.horizontalAdvance(line) for line in lines), default=0) + 10
        h = fm.height() * len(lines) + 6
        return QRectF(0, 0, max(w, 30), h)

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.boundingRect()
        color = QColor("#d32f2f" if self.isSelected() else "#1565c0")
        painter.setPen(QPen(color, 1.0, Qt.PenStyle.DashLine))
        painter.setBrush(QBrush(QColor(255, 255, 255, 235)))
        painter.drawRoundedRect(rect, 3, 3)
        painter.setPen(QPen(_ink("#1565c0")))
        painter.setFont(self._font())
        painter.drawText(rect.adjusted(5, 3, -5, -3),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                         self._text)

    def itemChange(self, change, value):
        if self.scene() is not None and getattr(self.scene(), "_group_moving", False):
            return super().itemChange(change, value)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = QPointF(round(value.x() / self.SNAP) * self.SNAP,
                            round(value.y() / self.SNAP) * self.SNAP)
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            if not self._restoring and self._on_moved is not None:
                self._on_moved(self)
        return super().itemChange(change, value)

    def mouseDoubleClickEvent(self, event):
        if self._on_edit is not None:
            self._on_edit(self)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _PixmapItem(_DragMixin, QGraphicsPixmapItem):
    """图片图形项：可拖动，选中后可通过右下角手柄拖拽调整尺寸。"""

    HANDLE = 9.0   # 右下角缩放手柄边长

    def __init__(self, pixmap, path="", x=0, y=0, w=None, h=None):
        super().__init__(pixmap)
        self._path = path
        self._orig_pm = pixmap          # 保留原图，供量化面板改宽高时重新缩放
        # 缩放到目标尺寸（可选）
        pm = pixmap
        if w and h and pm.width() and pm.height():
            pm = pm.scaled(int(w), int(h), Qt.AspectRatioMode.IgnoreAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
            self.setPixmap(pm)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self._resizing = False
        self.setPos(x, y)
        self._x, self._y = x, y

    def set_size(self, w, h):
        """按面板输入的宽高重新缩放图片（基于原图）。"""
        w = max(8.0, float(w))
        h = max(8.0, float(h))
        pm = self._orig_pm
        if pm.isNull():
            return
        pm = pm.scaled(int(w), int(h), Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
        self.setPixmap(pm)

    def _in_handle(self, pos):
        r = self.boundingRect()
        return (pos.x() >= r.right() - self.HANDLE
                and pos.y() >= r.bottom() - self.HANDLE)

    def paint(self, painter, option, widget=None):
        super().paint(painter, option, widget)
        if self.isSelected():
            r = self.boundingRect()
            painter.setPen(QPen(QColor("#1e88e5"), 1))
            painter.setBrush(QBrush(QColor("#1e88e5")))
            painter.drawRect(r.right() - self.HANDLE, r.bottom() - self.HANDLE,
                             self.HANDLE, self.HANDLE)

    def hoverMoveEvent(self, event):
        if self._in_handle(event.pos()):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        else:
            self.unsetCursor()
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._in_handle(event.pos()):
            self._resizing = True
            self.setSelected(True)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resizing:
            size = self.mapFromScene(event.scenePos()) - self.offset()
            self.set_size(size.x(), size.y())
            if self.scene():
                self.scene().mark_dirty()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._resizing:
            self._resizing = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def itemChange(self, change, value):
        if self.scene() is not None and getattr(self.scene(), "_group_moving", False):
            return super().itemChange(change, value)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = _clamped_pos(self, value)   # 防止拖出画布范围
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)

    def content_rect(self):
        # boundingRect 会包含 Qt 选中边框，不能把边框的额外半像素保存为图片尺寸。
        return QRectF(self.offset(), self.pixmap().deviceIndependentSize())

    def to_dict(self):
        r = self.content_rect()
        d = {"type": "image",
             "path": self._path,
             "x": round(self.pos().x() + r.x(), 2),
             "y": round(self.pos().y() + r.y(), 2),
             "w": round(r.width(), 2),
             "h": round(r.height(), 2)}
        d.update(_rot_dict(self))
        return d


def _shape_item_from_dict(s):
    t = s.get("type")
    if t == "dxf":
        it = _DxfItem(s)
    elif t == "rect":
        it = _RectItem(s["x"], s["y"], s["w"], s["h"],
                       s.get("stroke", "#212121"), s.get("fill", ""))
    elif t == "ellipse":
        it = _EllipseItem(s["cx"], s["cy"], s["rx"], s["ry"],
                          s.get("stroke", "#212121"), s.get("fill", ""))
    elif t == "line":
        it = _LineItem(s["x1"], s["y1"], s["x2"], s["y2"], s.get("stroke", "#212121"))
    elif t == "text":
        it = _TextItem(s["text"], s["x"], s["y"], s.get("stroke") or DEFAULT_SYMBOL_TEXT_COLOR,
                       s.get("size", 9), formatting=s)
    elif t == "image":
        path = s.get("path", "")
        pm = _alpha_pixmap(path) if path else QPixmap()
        if pm.isNull():
            QMessageBox.warning(
                None, i18n.tr("图片丢失"),
                i18n.trf("载入符号时找不到图片文件：\n{path}\n"
                         "（该图形项将被跳过）", path=path))
            return None
        it = _PixmapItem(pm, path=path,
                         x=s.get("x", 0), y=s.get("y", 0),
                         w=s.get("w"), h=s.get("h"))
    else:
        return None
    rot = float(s.get("rotation", 0) or 0)
    it.setRotation(rot)
    mx, my = bool(s.get("mirror_x")), bool(s.get("mirror_y"))
    if mx or my:
        it.setTransform(QTransform.fromScale(-1 if mx else 1, -1 if my else 1))
    # 恢复变换的参考点，并将序列化的绝对坐标换回局部坐标。
    if mx or my or (abs(rot) >= 0.05 and (s.get("px") or s.get("py"))):
        px, py = float(s.get("px") or 0), float(s.get("py") or 0)
        if isinstance(it, (_RectItem, _EllipseItem)):
            it.setRect(it.rect().translated(-px, -py))
        elif isinstance(it, _LineItem):
            it.setLine(it.line().translated(-px, -py))
        elif isinstance(it, _PixmapItem):
            it.setOffset(it.pos() - QPointF(px, py))
        it.setPos(px, py)
    if isinstance(it, _TextItem) and s.get("anchor") != "center":
        it.center_legacy_position()
    return it


def _item_to_shape_dict(item):
    if isinstance(item, (_RectItem, _EllipseItem, _LineItem, _TextItem, _PixmapItem)):
        return item.to_dict()
    return None


class _FrameItem(QGraphicsRectItem):
    """虚线框（符号占位范围）：固定以原点为中心，右下角手柄可拖拽调大小。

    虚线框中心必须与图纸图元原点一致（图纸永远把符号画在以原点为中心的
    w×h 框内）。因此这里不再允许整体拖动，避免虚线框被拖走后
    编辑器显示的点位位置与图纸不一致。
    """

    HANDLE = 9.0

    def __init__(self, x, y, w, h):
        super().__init__(x, y, w, h)
        self.setAcceptHoverEvents(True)
        self._resizing = False
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, False)

    def _in_handle(self, pos):
        r = self.rect()
        return (abs(pos.x() - r.right()) <= self.HANDLE / 2 + 2
                and abs(pos.y() - r.bottom()) <= self.HANDLE / 2 + 2)

    def paint(self, painter, option, widget=None):
        super().paint(painter, option, widget)
        # 手柄常显：虚线框不可选中，用户需要随时看到可拖拽的角点
        painter.setPen(QPen(QColor("#1e88e5"), 1))
        painter.setBrush(QBrush(QColor("#1e88e5")))
        r = self.rect()
        painter.drawRect(QRectF(r.right() - self.HANDLE / 2, r.bottom() - self.HANDLE / 2,
                                self.HANDLE, self.HANDLE))

    def boundingRect(self):
        return super().boundingRect().adjusted(-self.HANDLE, -self.HANDLE,
                                               self.HANDLE, self.HANDLE)

    def hoverMoveEvent(self, event):
        if self._in_handle(event.pos()):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._in_handle(event.pos()):
            self._resizing = True
            event.accept()
            return
        event.ignore()   # 框内/框线不拦截点击（绘图/选择照常）

    def mouseMoveEvent(self, event):
        if self._resizing:
            # 中心固定：手柄拖到的局部坐标对称成新宽高，5px 网格吸附
            sp = self.mapFromScene(event.scenePos())
            new_w = max(20.0, round(sp.x() * 2 / SHAPE_GRID) * SHAPE_GRID)
            new_h = max(20.0, round(sp.y() * 2 / SHAPE_GRID) * SHAPE_GRID)
            self.prepareGeometryChange()
            self.setRect(-new_w / 2, -new_h / 2, new_w, new_h)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._resizing:
            self._resizing = False
            r = self.rect()
            # 通知对话框同步右侧宽高输入框（输入框联动会重建虚线框）
            w = self.scene().views()[0].parent() if self.scene() and self.scene().views() else None
            while w is not None and not hasattr(w, "_on_frame_resized"):
                w = w.parent()
            if w is not None:
                w._on_frame_resized(r.width(), r.height())
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _SymbolScene(QGraphicsScene):
    """符号画布：绘制图形，引脚点位由插头引脚自动生成并可拖动。"""

    shape_drawn = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        # PySide 的 selectedItems() / 事件派发可能改变 Python 图元的所有权。
        # 显式持有所有根图元，避免框选/拖动临时列表释放时回收仍在场景中的对象。
        self._retained_items = {}
        self._dirty = False
        self.mode = "select"
        self._start = None
        self._cursor_ghost = None
        # 直线（两点模式）：第一次点击定起点、第二次点击生成；Esc 丢弃
        self._l2_start = None
        self._l2_hover = None
        self.frame_item = None    # 虚线框：符号在图纸上的占位范围（w×h，可整体拖动）
        self._frame_pos = (0.0, 0.0)   # 虚线框中心场景坐标（编辑/保存时持久化）
        # 当前插头的真实引脚（pin_id 列表 + 标签），新增热点优先补未放置的真实引脚
        self.real_pin_ids = []
        self.real_pin_labels = {}
        self.pin_radius = float(_PinDot.RADIUS)   # 端子点大小（半径，可在右侧面板调整）
        # 交叉引用说明：文字 + 位置（相对符号原点）+ 隐藏，字段名与原理图元素一致
        self.xref_item = None
        self.xref_text = ""
        self.xref_pos = QPointF(0.0, 0.0)
        self.xref_hidden = False
        self.xref_changed = None        # 回调：说明框被拖动 → 同步右侧位置输入框
        self.xref_edit_request = None   # 回调：双击说明框 → 聚焦文字输入框
        self._xref_loading = False      # 程序内部 setPos 时屏蔽回调
        # 交叉引用说明编辑入口已移到原理图；符号编辑器里不再显示说明框（数据仍保留）
        self.show_xref_item = False

    def addItem(self, item):
        """新加入的点位统一套用当前符号的端子点大小。"""
        super().addItem(item)
        self._retained_items[item] = item
        if isinstance(item, _PinDot):
            item.set_radius(self.pin_radius)

    def removeItem(self, item):
        super().removeItem(item)
        self._retained_items.pop(item, None)

    def clear(self):
        try:
            super().clear()
        finally:
            self._retained_items.clear()

    def mark_dirty(self):
        self._dirty = True
        if self.views():
            # 视图的直接父级可能是 Splitter 等容器，向上找到带 _sync_pin_list 的对话框
            w = self.views()[0].parent()
            while w is not None and not hasattr(w, "_sync_pin_list"):
                w = w.parent()
            if w is not None:
                w._sync_pin_list()
                if hasattr(w, "_record_history"):
                    w._record_history()

    def drawForeground(self, painter, rect):
        """两点直线的橡皮筋预览与水平/竖直引导虚线。"""
        super().drawForeground(painter, rect)
        grabbed = self.mouseGrabberItem()
        moving = getattr(grabbed, "_drag_start_pos", None)
        if moving and getattr(grabbed, "_drag_moved", False):
            self._draw_text_centers(painter, (item for item, _start in moving))
        if isinstance(grabbed, _PinLabelText) and grabbed._dragging:
            self._draw_text_centers(painter, (grabbed,))
        for view in self.views():
            if getattr(view, "_group_start", None) and view._group_moved:
                self._draw_text_centers(painter, (item for item, _pos, _bounds in view._group_start))
        if self.mode == "line2" and self._l2_start is not None and self._l2_hover is not None:
            s, e = self._l2_start, self._l2_hover
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            guide = QPen(QColor("#90caf9"), 0.8, Qt.PenStyle.DashLine)
            painter.setPen(guide)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if abs(e.y() - s.y()) < 0.5:
                painter.drawLine(QPointF(rect.left(), s.y()), QPointF(rect.right(), s.y()))
            elif abs(e.x() - s.x()) < 0.5:
                painter.drawLine(QPointF(s.x(), rect.top()), QPointF(s.x(), rect.bottom()))
            painter.setPen(QPen(QColor("#1565c0"), 1.2, Qt.PenStyle.DashLine))
            painter.drawLine(s, e)
            painter.setPen(QPen(QColor("#1565c0"), 1.0))
            painter.drawEllipse(s, 2.5, 2.5)
            painter.drawEllipse(e, 2.5, 2.5)

    @staticmethod
    def _draw_text_centers(painter, items):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#f57c00"))
        radius = 2.0  # 与端子点大小 2 使用相同的画布半径
        for item in items:
            if isinstance(item, (_TextItem, _PinLabelText)):
                painter.drawEllipse(item.mapToScene(item.boundingRect().center()), radius, radius)
        painter.restore()

    # ---------- 状态 ----------
    def set_mode(self, mode):
        self.mode = mode
        for v in self.views():
            if mode in ("rect", "ellipse", "line2"):
                v.viewport().setCursor(Qt.CursorShape.CrossCursor)
            else:
                v.viewport().unsetCursor()
        self._start = None
        self._l2_start = None
        self._l2_hover = None
        if self._cursor_ghost is not None:
            self.removeItem(self._cursor_ghost)
            self._cursor_ghost = None
        self.update()

    def set_frame_size(self, w, h):
        """显示/更新虚线框（符号在图纸上的占位范围，大小 w×h）。

        虚线框中心恒为原点：图纸图元永远把符号画在以原点为中心的 w×h 框内，
        两者保持一致，编辑器里的点位位置与图纸完全相同。
        """
        if self.frame_item is not None:
            self.removeItem(self.frame_item)
            self.frame_item = None
        self._frame_pos = (0.0, 0.0)
        frame = _FrameItem(-float(w) / 2, -float(h) / 2, float(w), float(h))
        frame.setPen(QPen(QColor("#90a4ae"), 1.0, Qt.PenStyle.DashLine))
        frame.setBrush(Qt.BrushStyle.NoBrush)
        frame.setZValue(-10.0)     # 虚线框永远垫底，不遮挡图形与引脚
        frame.setPos(0.0, 0.0)
        frame.setToolTip(i18n.trf(
            "符号占位范围 {w:.0f}×{h:.0f}px\n"
            "虚线框中心与图纸原点一致；拖右下角蓝色手柄可调大小；"
            "右侧面板输入框亦可修改",
            w=float(w), h=float(h)))
        self.addItem(frame)
        self.frame_item = frame
        self.update()

    def frame_pos(self):
        """虚线框中心场景坐标：恒为原点（与图纸图元原点一致）。"""
        return 0.0, 0.0

    # ---------- 事件 ----------
    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.scenePos()
        if self.mode == "select":
            super().mousePressEvent(event)
            return
        if self.mode == "rect":
            self._start = pos
            self._cursor_ghost = _RectItem(pos.x(), pos.y(), 1, 1)
            self.addItem(self._cursor_ghost)
        elif self.mode == "ellipse":
            self._start = pos
            self._cursor_ghost = _EllipseItem(pos.x(), pos.y(), 0.5, 0.5)
            self.addItem(self._cursor_ghost)
        elif self.mode == "line2":
            # 直线两点模式：第一次点击定起点，第二次点击立即生成
            snapped = self._l2_snap(pos, self._l2_start)
            if self._l2_start is None:
                self._l2_start = snapped
                self._l2_hover = snapped
            else:
                start, end = self._l2_start, snapped
                self._l2_start = None
                self._l2_hover = None
                if (abs(end.x() - start.x()) > 0.5 or abs(end.y() - start.y()) > 0.5):
                    self.addItem(_LineItem(start.x(), start.y(), end.x(), end.y()))
                    self.mark_dirty()
            self.update()
        event.accept()

    def _l2_snap(self, pos, start=None):
        """直线模式吸附：靠近水平/竖直方向时对齐（阈值 6px）。"""
        if start is None:
            return pos
        dx, dy = pos.x() - start.x(), pos.y() - start.y()
        if abs(dy) <= 6.0:
            return QPointF(pos.x(), start.y())
        if abs(dx) <= 6.0:
            return QPointF(start.x(), pos.y())
        return pos

    def mouseMoveEvent(self, event):
        if self._cursor_ghost is not None and self._start is not None:
            pos = event.scenePos()
            if isinstance(self._cursor_ghost, _RectItem):
                x1, y1 = self._start.x(), self._start.y()
                x2, y2 = pos.x(), pos.y()
                self._cursor_ghost.setRect(min(x1, x2), min(y1, y2),
                                            abs(x2 - x1) or 1, abs(y2 - y1) or 1)
            elif isinstance(self._cursor_ghost, _EllipseItem):
                cx = (self._start.x() + pos.x()) / 2
                cy = (self._start.y() + pos.y()) / 2
                rx = abs(pos.x() - self._start.x()) / 2 or 0.5
                ry = abs(pos.y() - self._start.y()) / 2 or 0.5
                self._cursor_ghost.setRect(cx - rx, cy - ry, rx * 2, ry * 2)
        elif self.mode == "line2" and self._l2_start is not None:
            self._l2_hover = self._l2_snap(event.scenePos(), self._l2_start)
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.mode == "line2":
            # 两点直线不靠拖动生成：按下-抬起不做事（生成发生在第二次按下）
            super().mouseReleaseEvent(event)
            return
        if self._cursor_ghost is not None:
            # 最小尺寸阈值：单击（未拖动）不生成图形，必须拖出一定尺寸才算数
            too_small = False
            if isinstance(self._cursor_ghost, _RectItem):
                r = self._cursor_ghost.rect()
                too_small = r.width() < 4 and r.height() < 4
            elif isinstance(self._cursor_ghost, _EllipseItem):
                r = self._cursor_ghost.rect()
                too_small = r.width() < 4 and r.height() < 4
            if too_small:
                self.removeItem(self._cursor_ghost)
                self._cursor_ghost = None
                self._start = None
                event.accept()
                return
            self._cursor_ghost.setPos(0, 0)          # 相对坐标系已绝对；置 pos 到原点
            self._cursor_ghost.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
            self._cursor_ghost.setSelected(True)
            self._cursor_ghost = None
            self._start = None
            self.mark_dirty()
            self.shape_drawn.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            if self.mode == "line2" and self._l2_start is not None:
                self._l2_start = None
                self._l2_hover = None
                self.update()
                event.accept()
                return
            self.set_mode("select")
            event.accept()
            return
        if event.key() == Qt.Key.Key_Delete:
            sel = self.selectedItems()
            if sel:
                done = False
                # 说明框删除 = 隐藏（数据仍保留，可随时重新显示）
                if self.xref_item is not None and self.xref_item.isSelected():
                    self.set_xref_hidden(True)
                    if self.xref_changed is not None:
                        self.xref_changed()
                    done = True
                for it in list(sel):
                    if isinstance(it, _XrefNoteItem):
                        continue
                    if isinstance(it, _PinDot):
                        # 点位图形不可删除（由插头/引脚定义生成）
                        continue
                    if isinstance(it, _PinLabelText):
                        # 删除引脚序号 = 隐藏序号（引脚本身保留）
                        owner = it.parentItem()
                        if isinstance(owner, _PinDot) and owner.show_label:
                            owner.set_show_label(False)
                            done = True
                        continue
                    self.removeItem(it)
                    done = True
                if done:
                    self.mark_dirty()
                    event.accept()
                    return
        super().keyPressEvent(event)

    # ---------- 交叉引用说明 ----------
    def _rebuild_xref_item(self):
        """按当前文字/位置/显隐重建画布上的说明框（空文字或隐藏则不建）。"""
        if self.xref_item is not None:
            self.removeItem(self.xref_item)
            self.xref_item = None
        if not self.show_xref_item or not self.xref_text or self.xref_hidden:
            return
        item = _XrefNoteItem(self.xref_text,
                             on_moved=self._on_xref_item_moved,
                             on_edit=self._on_xref_item_edit)
        self._xref_loading = True
        try:
            item.setPos(self.xref_pos)
        finally:
            self._xref_loading = False
        self.addItem(item)
        self.xref_item = item

    def _on_xref_item_moved(self, item):
        """画布上拖动说明框 → 记录位置并通知右侧输入框同步。"""
        if self._xref_loading:
            return
        self.xref_pos = item.pos()
        if self.xref_changed is not None:
            self.xref_changed()
        self.mark_dirty()

    def _on_xref_item_edit(self, item):
        if self.xref_edit_request is not None:
            self.xref_edit_request()

    def set_xref_state(self, text, x=None, y=None, hidden=False):
        """整体设置说明文字/位置/显隐（载入符号时调用）。"""
        self.xref_text = str(text or "")
        self.xref_hidden = bool(hidden)
        if x is not None and y is not None:
            self.xref_pos = QPointF(float(x), float(y))
        self._rebuild_xref_item()

    def set_xref_text(self, text):
        text = str(text or "")
        if text == self.xref_text:
            return
        self.xref_text = text
        if self.xref_item is not None and not self.xref_hidden:
            self.xref_item.set_text(text)
        else:
            self._rebuild_xref_item()

    def set_xref_hidden(self, hidden):
        hidden = bool(hidden)
        if hidden == self.xref_hidden:
            return
        self.xref_hidden = hidden
        self._rebuild_xref_item()

    def set_xref_pos(self, x, y):
        pos = QPointF(float(x), float(y))
        if pos == self.xref_pos:
            return
        self.xref_pos = pos
        if self.xref_item is not None:
            self._xref_loading = True
            try:
                self.xref_item.setPos(pos)
            finally:
                self._xref_loading = False

    def xref_state(self):
        """当前说明数据（字段名与原理图元素一致，旧数据缺字段时为空）。"""
        pos = self.xref_item.pos() if self.xref_item is not None else self.xref_pos
        return {"xref_note": self.xref_text,
                "xref_note_x": round(pos.x(), 2),
                "xref_note_y": round(pos.y(), 2),
                "xref_note_hidden": bool(self.xref_hidden)}

    # ---------- 序列化 ----------
    def serialize(self, w, h):
        shapes, pins, labels = [], [], []
        for it in self.items():
            if isinstance(it, _PinLabelItem):
                labels.append(it.to_dict())
                continue
            d = _item_to_shape_dict(it)
            if d:
                shapes.append(d)
            elif isinstance(it, _PinDot):
                pins.append(it.to_dict())
        # 坐标即“相对符号原点”的坐标：虚线框中心固定在原点，
        # 因此 frame_x/frame_y 恒写 0，图纸端无需再按虚线框平移（所见即所得）。
        out = {"w": w, "h": h, "shapes": shapes, "pins": pins,
               "pin_radius": float(self.pin_radius)}
        out["labels"] = labels        # 模板点位：引脚说明文字（可能为空列表）
        out["frame_x"] = 0.0
        out["frame_y"] = 0.0
        # 交叉引用说明：与原理图元素共用同一组字段名；无文字时不写，保持旧数据干净
        _xref = self.xref_state()
        if _xref["xref_note"]:
            out.update(_xref)
        return out

    def load_from(self, symbol):
        """清除当前画布，载入已有 symbol JSON。

        统一把坐标换算成“相对符号原点”：旧数据里若存了漂移的虚线框中心，
        加载时按该中心平移一次（纯点位符号不平移，点位本身就是连接点），
        随后虚线框固定到原点，保存时 frame 归零 —— 编辑器与图纸完全一致。
        """
        self.clear()
        self.frame_item = None   # clear() 会连带清掉虚线框，置空等待重建
        self._frame_pos = (0.0, 0.0)
        self.xref_item = None    # clear() 已移除画布上的说明框
        self.xref_text = ""
        self.xref_pos = QPointF(0.0, 0.0)
        self.xref_hidden = False
        if not symbol:
            self.pin_radius = float(_PinDot.RADIUS)
            return
        # 兼容旧数据：按原虚线框中心平移，使图元原点 = 虚线框中心
        from .canvas import normalize_symbol_origin
        symbol = normalize_symbol_origin(symbol)
        try:
            self.pin_radius = max(1, min(10, round(
                float(symbol.get("pin_radius") or _PinDot.RADIUS))))
        except (TypeError, ValueError):
            self.pin_radius = float(_PinDot.RADIUS)
        # 先加图形，再加引脚
        for s in symbol.get("shapes", []):
            it = _shape_item_from_dict(s)
            if it is not None:
                self.addItem(it)
        for p in symbol.get("pins", []):
            it = _PinDot(p.get("pin_id") or len([x for x in self.items()
                                                  if isinstance(x, _PinDot)]) + 1,
                         p.get("label") or "", p.get("x", 0), p.get("y", 0))
            if p.get("color"):
                it.set_color(p.get("color"))   # 点位颜色：编辑器与图纸渲染一致
            if "lr_x" in p or "lr_y" in p:
                # 序号偏移（旧数据无此字段时保持默认：序号在圆点上方）
                lr_x = p.get("lr_x")
                lr_y = p.get("lr_y")
                center_y = -9.0 if lr_y is None else float(lr_y)
                if p.get("lr_anchor") != "center":
                    center_y -= it.text_item.boundingRect().height() / 2
                it.set_label_offset(0.0 if lr_x is None else float(lr_x), center_y)
            if p.get("show_label") is False:
                it.set_show_label(False)      # 序号已在编辑器里删除（隐藏）
            self.addItem(it)
        # 说明文字（模板点位编辑）：含 rotation/scope，text 为模板原文（可含占位符）
        # 旧版默认标题 "{name}·{plug}" 自动升级为 "{name}-{plug}-{pin}"
        from .canvas import normalize_label_template
        for l in symbol.get("labels") or []:
            # 优先用模板原文 text（图纸渲染用的就是它）；旧数据里的 preview
            # 只是某一时刻的预览结果，拿它当原文会让编辑器显示与图纸不一致。
            it = _PinLabelItem(normalize_label_template(
                                   l.get("text") or l.get("preview") or "{pin}"),
                               l.get("x", 0), l.get("y", 0),
                               l.get("stroke") or DEFAULT_SYMBOL_TEXT_COLOR, l.get("size", 7.5),
                               l.get("rotation", 0), l.get("scope", "pin"), formatting=l,
                               legacy_anchor=l.get("anchor") != "center")
            self.addItem(it)
        # 交叉引用说明：旧符号没有该字段时按空处理（不建说明框、不报错）
        _w = float(symbol.get("w", 140) or 140)
        _h = float(symbol.get("h", 90) or 90)
        _x = symbol.get("xref_note_x")
        _y = symbol.get("xref_note_y")
        if _x is None or _y is None:
            # 默认排在虚线框右上方外侧，用户可在画布上自由拖动
            _x, _y = _w / 2 + 10, -_h / 2
        self.set_xref_state(symbol.get("xref_note") or "", float(_x), float(_y),
                            bool(symbol.get("xref_note_hidden")))


class _SymbolView(QGraphicsView):
    def __init__(self, scene):
        super().__init__(scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 画布底色跟随程序底色（与图纸一致的深色 / 白色）
        self.apply_paper_theme()
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        # 全视口重绘：避免拖动图形时旧像素残留（残影）
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self._panning = False
        self._pan_start = QPointF()
        self._band_start = None
        self._band_base = []
        self._band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        self._group_start = None
        self._group_press = None
        self._group_toggle = None
        self._group_moved = False
        self._pin_picker = None
        self._pin_pick_closed = None

    def apply_paper_theme(self):
        key = theme.current()
        paper = theme.canvas(key)["paper"] if key == "lightgray" else (
            "#232323" if theme.is_dark(key) else "#ffffff")
        self.setBackgroundBrush(QBrush(QColor(paper)))

    def begin_pin_pick(self, callback, on_close=None):
        self.cancel_selection_gesture()
        self._pin_picker = callback
        self._pin_pick_closed = on_close
        QApplication.instance().installEventFilter(self)
        self._pin_pick_tracking = self.viewport().hasMouseTracking()
        self.viewport().setMouseTracking(True)
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        self.window().activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.viewport().update()

    def finish_pin_pick(self, pin=None, *, closing=False):
        callback, self._pin_picker = self._pin_picker, None
        on_close, self._pin_pick_closed = self._pin_pick_closed, None
        QApplication.instance().removeEventFilter(self)
        self.viewport().setMouseTracking(self._pin_pick_tracking)
        self.viewport().unsetCursor()
        self.viewport().update()
        if closing:
            if on_close is not None:
                on_close()
        elif callback is not None:
            callback(pin)

    def eventFilter(self, watched, event):
        if (self._pin_picker is not None and isinstance(watched, QWidget)
                and watched.window() is self.window()):
            kind = event.type()
            if kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) \
                    and event.key() == Qt.Key.Key_Escape:
                event.accept()
                if kind == QEvent.Type.KeyPress:
                    self.finish_pin_pick()
                return True
            if kind == QEvent.Type.Hide and watched is self:
                self.finish_pin_pick(closing=True)
            if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                        QEvent.Type.MouseButtonDblClick, QEvent.Type.ContextMenu) \
                    and watched is not self.viewport() and not watched.property("symbolPinPickClose"):
                return True
        return super().eventFilter(watched, event)

    def _pickable_pin_at(self, position):
        return next((item for item in self.items(position.toPoint())
                     if isinstance(item, _PinDot) and item.pin_id is not None), None)

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        if self._pin_picker is None:
            return
        border = self.viewport().rect().adjusted(8, 8, -8, -8)
        painter.save()
        painter.resetTransform()
        color = QColor("#e53935")
        painter.setPen(QPen(color, 2, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(border)
        painter.setPen(color)
        painter.setFont(self.font())
        painter.drawText(border.adjusted(4, 6, -4, -4),
                         Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter
                         | Qt.TextFlag.TextWordWrap, i18n.tr("选中需要标注的点位"))
        painter.restore()

    def _selection_roots(self):
        selected = set(self.scene().selectedItems())
        roots = []
        for item in selected:
            if not item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable:
                continue
            parent = item.parentItem()
            while parent is not None and parent not in selected:
                parent = parent.parentItem()
            if parent is None:
                roots.append(item)
        return roots

    def cancel_selection_gesture(self):
        self._band.hide()
        self._band_start = None
        self._band_base = []
        self._group_start = None
        self._group_toggle = None

    def select_all(self):
        self.cancel_selection_gesture()
        scene = self.scene()
        scene.set_mode("select")
        parent = self.parentWidget()
        while parent is not None and not hasattr(parent, "_switch_tool"):
            parent = parent.parentWidget()
        if parent is not None:
            parent._switch_tool("select", parent._tool_btns[0])
        scene.clearSelection()
        for item in scene.items():
            if item.parentItem() is None and item.isVisible() and item.isEnabled() and (
                    item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsSelectable):
                item.setSelected(True)

    def event(self, event):
        if event.type() == QEvent.Type.ShortcutOverride and (
                self._pin_picker is not None or event.matches(QKeySequence.StandardKey.Copy)
                or event.matches(QKeySequence.StandardKey.Paste)):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if self._pin_picker is not None:
            if event.key() == Qt.Key.Key_Escape:
                self.finish_pin_pick()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Copy) or event.matches(QKeySequence.StandardKey.Paste):
            owner = self._history_owner()
            if owner is not None:
                owner._paste_graphics() if event.matches(QKeySequence.StandardKey.Paste) else owner._copy_graphics()
                event.accept()
                return
        if event.matches(QKeySequence.StandardKey.Undo) or event.matches(QKeySequence.StandardKey.Redo):
            owner = self._history_owner()
            if owner is not None:
                owner._redo() if event.matches(QKeySequence.StandardKey.Redo) else owner._undo()
                event.accept()
                return
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self.select_all()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            owner = self._history_owner()
            if owner is not None:
                owner._on_escape()
                event.accept()
                return
            self.cancel_selection_gesture()
        super().keyPressEvent(event)

    def _select_band(self, pos):
        rect = QRect(self._band_start, pos).normalized()
        self._band.setGeometry(rect)
        touching = pos.x() < self._band_start.x()
        color = "#2e7d32" if touching else "#1565c0"
        self._band.setStyleSheet("border:1px %s %s;background:rgba(%s,35);" % (
            "dashed" if touching else "solid", color, "46,125,50" if touching else "21,101,192"))
        path = QPainterPath()
        path.addPolygon(self.mapToScene(rect))
        selected = set(self._band_base)
        for item in self.scene().items():
            if not item.isVisible() or not item.isEnabled() or not (
                    item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsSelectable):
                continue
            shape = item.sceneTransform().map(item.shape())
            if (path.intersects(shape) if touching else path.contains(shape)):
                selected.add(item)
        # 点位与序号一起被框住时，只选中点位父项，避免序号移动两次。
        for item in list(selected):
            parent = item.parentItem()
            while parent is not None:
                if parent in selected:
                    selected.discard(item)
                    break
                parent = parent.parentItem()
        scene = self.scene()
        blocked = scene.blockSignals(True)
        changed = False
        try:
            for item in scene.items():
                if item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsSelectable:
                    chosen = item in selected
                    changed |= item.isSelected() != chosen
                    item.setSelected(chosen)
        finally:
            scene.blockSignals(blocked)
        if changed and not blocked:
            scene.selectionChanged.emit()

    def _move_group(self, pos):
        scene = self.scene()
        delta = self.mapToScene(pos) - self._group_press
        grid = PIN_GRID if any(isinstance(it, _PinDot) for it, _, _ in self._group_start) else SHAPE_GRID
        bounds = QRectF()
        for _, _, box in self._group_start:
            bounds = bounds.united(box)
        area = scene.sceneRect()
        delta = QPointF(
            _grid_coordinate(delta.x(), grid, area.left() - bounds.left(),
                             area.right() - bounds.right()),
            _grid_coordinate(delta.y(), grid, area.top() - bounds.top(),
                             area.bottom() - bounds.bottom()))
        moving = {it for it, _, _ in self._group_start}
        occupied = [it.pos() for it in scene.items() if isinstance(it, _PinDot) and it not in moving]
        pin_targets = {}
        for item, start, _ in self._group_start:
            if isinstance(item, _PinDot):
                point = item.grid_position(start + delta) if not delta.isNull() else start
                if any(math.hypot(point.x() - other.x(), point.y() - other.y()) < PIN_MIN_SPACING - 0.1
                       for other in occupied):
                    return
                pin_targets[item] = point
                occupied.append(point)
        scene._group_moving = True
        changed = False
        try:
            for item, start, _ in self._group_start:
                displacement = delta
                if item.parentItem() is not None:
                    parent = item.parentItem()
                    displacement = parent.mapFromScene(delta)-parent.mapFromScene(QPointF())
                value = pin_targets.get(item, start + displacement)
                changed |= item.pos() != value
                item.setPos(value)
        finally:
            scene._group_moving = False
        self._group_moved |= changed
        if changed:
            scene.mark_dirty()

    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)
        rect = rect.intersected(self.sceneRect())
        if rect.isEmpty():
            return
        from .canvas import DARK_CANVAS
        painter.save()
        pen = QPen(QColor("#383838" if DARK_CANVAS else "#edf0f3"))
        pen.setCosmetic(True)
        painter.setPen(pen)
        grid = int(PIN_GRID)
        for x in range(math.ceil(rect.left() / grid) * grid, math.floor(rect.right()) + 1, grid):
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        for y in range(math.ceil(rect.top() / grid) * grid, math.floor(rect.bottom()) + 1, grid):
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        painter.restore()

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        # 缩放范围限制：过度缩小会导致拖动一点就在画布上移动很大范围
        # （下限 0.5：拖动手感最多偏快 2 倍，且配合 5px 网格吸附保持可控）
        cur = self.transform().m11()
        if (factor > 1 and cur >= 8.0) or (factor < 1 and cur <= 0.5):
            event.accept()
            return
        self.scale(factor, factor)

    def _history_owner(self):
        parent = self.parentWidget()
        while parent is not None and not hasattr(parent, "_begin_history_transaction"):
            parent = parent.parentWidget()
        return parent

    def mousePressEvent(self, event):
        if self._pin_picker is not None:
            event.accept()
            return
        owner = self._history_owner()
        if owner is not None and event.button() == Qt.MouseButton.LeftButton:
            owner._begin_history_transaction()
        self._handle_mouse_press(event)

    def _handle_mouse_press(self, event):
        if event.button() == Qt.MouseButton.MiddleButton or \
                (event.button() == Qt.MouseButton.RightButton
                 and self.scene().mode == "select"):
            self._panning = True
            self._pan_start = event.position()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self.scene().mode == "select":
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            point = event.position().toPoint()
            hits = self.items(point)
            for item in hits:
                if isinstance(item, _FrameItem) and item._in_handle(item.mapFromScene(self.mapToScene(point))):
                    super().mousePressEvent(event)
                    return
            hit = next((item for item in hits if item.isEnabled() and
                        item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsSelectable), None)
            extend = bool(event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier))
            if hit is None:
                self._band_start = point
                self._band_base = list(self.scene().selectedItems()) if extend else []
                self._select_band(point)
                self._band.show()
                event.accept()
                return
            parent = hit.parentItem()
            if parent is not None and parent.isSelected():
                hit = parent
            was_selected = hit.isSelected()
            if not was_selected and extend:
                hit.setSelected(True)
            peers = self._selection_roots()
            if hit.isSelected() and len(peers)>1:
                self._group_press = self.mapToScene(point)
                self._group_start = [(it, QPointF(it.pos()), it.sceneBoundingRect()) for it in peers]
                self._group_toggle = hit if extend and was_selected else None
                self._group_moved = False
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pin_picker is not None:
            cursor = (Qt.CursorShape.PointingHandCursor if self._pickable_pin_at(event.position())
                      else Qt.CursorShape.ArrowCursor)
            self.viewport().setCursor(cursor)
            event.accept()
            return
        if self._panning:
            delta = event.position() - self._pan_start
            self._pan_start = event.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        if self._band_start is not None:
            self._select_band(event.position().toPoint())
            event.accept()
            return
        if self._group_start is not None:
            self._move_group(event.position().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pin_picker is not None:
            if event.button() == Qt.MouseButton.LeftButton:
                pin = self._pickable_pin_at(event.position())
                if pin is not None:
                    self.finish_pin_pick(pin)
            event.accept()
            return
        try:
            self._handle_mouse_release(event)
        finally:
            owner = self._history_owner()
            if owner is not None and event.button() == Qt.MouseButton.LeftButton:
                owner._end_history_transaction()

    def mouseDoubleClickEvent(self, event):
        if self._pin_picker is not None:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _handle_mouse_release(self, event):
        if self._panning:
            self._panning = False
            self.viewport().unsetCursor()
            event.accept()
            return
        if self._band_start is not None:
            self._select_band(event.position().toPoint())
            self._band.hide()
            self._band_start = None
            self._band_base = []
            event.accept()
            return
        if self._group_start is not None:
            if self._group_toggle is not None and not self._group_moved:
                self._group_toggle.setSelected(False)
            self._group_start = None
            self._group_toggle = None
            self.scene().update()
            event.accept()
            return
        super().mouseReleaseEvent(event)


def _editor_icon(kind):
    """图形化点位编辑器工具栏图标（18×18 矢量绘制，风格与主工具栏一致）。"""
    if kind == "gallery":
        return theme.gallery_icon(18)
    if kind in ("undo", "redo", "copy", "paste"):
        return drawing_icons.tool_icon(kind)
    if kind in ("mirror_h", "mirror_v"):
        return drawing_icons.mirror_icon(kind)
    pm = QPixmap(18, 18)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    col = QColor(theme.tool_icon_color())
    pen = QPen(col, 1.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if kind == "select":
        # 箭头光标
        path = QPainterPath()
        path.moveTo(4.5, 2.5)
        path.lineTo(4.5, 14.5)
        path.lineTo(7.6, 11.6)
        path.lineTo(9.8, 16.0)
        path.lineTo(12.0, 14.9)
        path.lineTo(9.7, 10.7)
        path.lineTo(13.8, 10.4)
        path.closeSubpath()
        p.setBrush(QBrush(col))
        p.drawPath(path)
    elif kind == "rect":
        p.drawRect(QRectF(3, 4.5, 12, 9))
    elif kind == "ellipse":
        p.drawEllipse(QRectF(3, 3, 12, 12))
    elif kind == "line2":
        # 两点直线：实线上带两个端点圆点 + 中点小方点（表示“点两下”）
        p.setPen(QPen(col, 1.6))
        p.drawLine(QPointF(4.2, 13.8), QPointF(13.8, 4.2))
        p.setPen(QPen(col, 1.0))
        p.setBrush(QBrush(col))
        p.drawEllipse(QPointF(4.2, 13.8), 1.9, 1.9)
        p.drawEllipse(QPointF(13.8, 4.2), 1.9, 1.9)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(8.1, 8.1, 1.8, 1.8))
    elif kind == "label":
        # 说明：字母 A（Add label），比气泡更直观
        f = QFont()
        f.setPointSizeF(11.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QPen(col, 1.4))
        p.drawText(QRectF(1, 0, 16, 18), Qt.AlignmentFlag.AlignCenter, "A")
    elif kind == "rotate":
        # 顺时针旋转箭头
        p.drawArc(QRectF(3, 3, 12, 12), 60 * 16, 270 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(col))
        tri = QPainterPath()
        tri.moveTo(11.8, 1.0)
        tri.lineTo(16.6, 4.0)
        tri.lineTo(11.2, 7.0)
        tri.closeSubpath()
        p.drawPath(tri)
    elif kind == "pencil":
        p.drawPolygon([QPointF(2, 16), QPointF(4, 10), QPointF(12, 2),
                       QPointF(16, 6), QPointF(8, 14)])
        p.drawLine(QPointF(4, 10), QPointF(8, 14))
        p.drawLine(QPointF(6, 12), QPointF(14, 4))
        p.setBrush(QBrush(col))
        p.drawPolygon([QPointF(2, 16), QPointF(3, 13), QPointF(5, 15)])
    elif kind == "png":
        # 图片：外框 + 山 + 太阳
        p.drawRect(QRectF(2.5, 3.5, 13, 11))
        p.drawPolyline([QPointF(3.5, 13), QPointF(7.5, 8.0), QPointF(10.5, 11.5),
                        QPointF(12.5, 9.2), QPointF(14.5, 13)])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(col))
        p.drawEllipse(QPointF(6.2, 6.3), 1.4, 1.4)
    elif kind == "zoom_in":
        p.drawEllipse(QPointF(7.5, 7.5), 4.4, 4.4)
        p.drawLine(QPointF(10.8, 10.8), QPointF(15.2, 15.2))
        p.drawLine(QPointF(5.2, 7.5), QPointF(9.8, 7.5))
        p.drawLine(QPointF(7.5, 5.2), QPointF(7.5, 9.8))
    elif kind == "zoom_out":
        p.drawEllipse(QPointF(7.5, 7.5), 4.4, 4.4)
        p.drawLine(QPointF(10.8, 10.8), QPointF(15.2, 15.2))
        p.drawLine(QPointF(5.2, 7.5), QPointF(9.8, 7.5))
    elif kind == "fit":
        # 自适应：四角括线 + 向右下小箭头
        for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
            cx = 9 + sx * 6.2
            cy = 9 + sy * 6.2
            p.drawLine(QPointF(cx, cy), QPointF(cx - sx * 4.2, cy))
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy - sy * 4.2))
        p.drawLine(QPointF(7.5, 7.5), QPointF(10.5, 10.5))
    elif kind == "delete":
        # 删除：垃圾桶
        p.drawLine(QPointF(2.8, 5.2), QPointF(15.2, 5.2))
        p.drawLine(QPointF(6.5, 5.0), QPointF(6.8, 2.6))
        p.drawLine(QPointF(6.8, 2.6), QPointF(11.2, 2.6))
        p.drawLine(QPointF(11.2, 2.6), QPointF(11.5, 5.0))
        p.drawPolyline([QPointF(4.4, 5.4), QPointF(5.2, 15.4), QPointF(12.8, 15.4),
                        QPointF(13.6, 5.4)])
        p.drawLine(QPointF(7.4, 8.0), QPointF(7.4, 12.8))
        p.drawLine(QPointF(10.6, 8.0), QPointF(10.6, 12.8))
    elif kind == "apply":
        # 统一图形：一个图形复制到多个点位（图形、三角箭头、点位分行排布，互不重叠）
        p.translate(0, 1.5)
        p.drawRect(QRectF(1.5, 1.5, 5.5, 4.5))
        p.drawLine(QPointF(9.0, 3.75), QPointF(15.2, 3.75))
        p.drawLine(QPointF(12.6, 1.6), QPointF(15.2, 3.75))
        p.drawLine(QPointF(12.6, 5.9), QPointF(15.2, 3.75))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(col))
        for x in (3.0, 9.0, 15.0):
            p.drawEllipse(QPointF(x, 13.0), 1.6, 1.6)
    p.end()
    return theme.icon_from_pixmap(pm)


class _LabelDialog(QDialog):
    """说明文字输入框：占位符按钮 + 实时预览（不引用定义时就是普通文字）。"""

    pin_pick_requested = Signal(str)
    PIN_FIELDS = {"pin", "pin_def", "pin_desc", "pin_remark", "point_remark"}
    PLACEHOLDERS = [("name", "零部件名称（设备库）"), ("element", "元件名称（元件列表）"),
                    ("remark", "元件备注（元件列表）"),
                    ("plug", "零件端插头型号"),
                    ("wire_plug", "线束端插头型号"), ("plug_no", "插头序号"),
                    ("pin", "引脚序号"),
                    ("pin_def", "引脚类型（设备库）"), ("pin_desc", "引脚定义（设备库）"),
                    ("pin_remark", "引脚备注（设备库）")]
    # 端子排用 {pin} 显示自动序号和可选后缀。
    TERMINAL_PLACEHOLDERS = [("name", "零部件名称（设备库）"),
                             ("element", "元件名称（元件列表）"),
                             ("remark", "元件备注（元件列表）"),
                             ("pin", "引脚序号"),
                             ("pin_def", "引脚类型（设备库）"),
                             ("pin_desc", "引脚定义（设备库）"),
                             ("pin_remark", "引脚备注（设备库）")]

    def __init__(self, parent, preview, allow_placeholders=True, initial="",
                 placeholders=None, pick_pin=False, *, formatting=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr("添加说明"))
        self.setMinimumWidth(420)
        self._preview = preview
        self._placeholders = list(placeholders or self.PLACEHOLDERS)
        self.pick_pin = pick_pin
        self.pin_position = None
        v = QVBoxLayout(self)
        self.ed_text = QLineEdit(initial)
        self.ed_text.setPlaceholderText(
            i18n.tr("输入文字；或点下面的定义插入占位符"))
        v.addWidget(self.ed_text)
        self.format_buttons = TextFormatButtons(formatting, self, preview=self.ed_text)
        v.addWidget(self.format_buttons)
        # {pin} 用法提示（放在原“当前元件备注”的位置）
        pin_hint = QLabel(i18n.tr(
            "点击引脚字段按钮后，在图形上选择对应点位，字段会绑定到该引脚。"
            if pick_pin else
            "提示：{pin} 按当前引脚显示；{pin:引脚ID} 只显示指定引脚"
            "（例如 {pin:1000055}，整元件只显示一次）。"))
        pin_hint.setWordWrap(True)
        pin_hint.setStyleSheet("color:palette(mid);")
        v.addWidget(pin_hint)
        if allow_placeholders:
            hint = QLabel(i18n.tr("可引用的定义（插入后在图纸上按对应含义替换）："))
            hint.setStyleSheet("color:palette(mid);")
            v.addWidget(hint)
            grid = QGridLayout()
            for i, (key, cn) in enumerate(self._placeholders):
                token = f"{{{key}:ID}}" if pick_pin and key in self.PIN_FIELDS else f"{{{key}}}"
                b = QPushButton(f"{i18n.tr(cn)}  {token}")
                b.setAutoDefault(False)
                b.clicked.connect(lambda _=False, k=key: self._insert(k))
                grid.addWidget(b, i // 2, i % 2)
            v.addLayout(grid)
        self.lbl_preview = QLabel("")
        self.lbl_preview.setWordWrap(True)
        theme.set_text_tone(self.lbl_preview, "info")
        v.addWidget(self.lbl_preview)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)
        self.ed_text.textChanged.connect(self._refresh_preview)
        self._refresh_preview()

    def _insert(self, key):
        if self.pick_pin and key in self.PIN_FIELDS:
            self.pin_pick_requested.emit(key)
            return
        self.ed_text.insert("{" + key + "}")
        self.ed_text.setFocus()

    def _refresh_preview(self):
        raw = self.ed_text.text()
        text = raw
        if self._preview is not None:
            try:
                text = self._preview(raw)
            except Exception:
                text = raw
        self.lbl_preview.setText(
            i18n.trf("预览：{text}", text=text or i18n.tr("（空）")))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and event.isAutoRepeat():
            event.accept()
            return
        super().keyPressEvent(event)

    def text(self):
        return self.ed_text.text()


class _SplitIconButton(QToolButton):
    def paintEvent(self, event):
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        control = QStyle.ComplexControl.CC_ToolButton
        style = self.style()
        menu = style.subControlRect(control, option, QStyle.SubControl.SC_ToolButtonMenu, self)
        main = self.rect()
        if not menu.isEmpty():
            if menu.center().x() < main.center().x():
                main.setLeft(menu.right() + 1)
            else:
                main.setRight(menu.left() - 1)
        icon = self.icon()
        option.icon = QIcon()
        painter = QPainter(self)
        painter.save()
        style.drawComplexControl(control, option, painter, self)
        painter.restore()
        size = self.iconSize()
        rect = QRect(main.x() + (main.width() - size.width()) // 2,
                     main.y() + (main.height() - size.height()) // 2,
                     size.width(), size.height())
        icon.paint(painter, rect, Qt.AlignmentFlag.AlignCenter,
                   QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled)
        painter.end()


class SymbolEditorDialog(QDialog):
    """图形化符号与点位编辑器（用于设备库中的每个型号）。

    多插头设备：每个插头一张独立画布（页签切换），保存到 connector 级符号；
    无插头设备：单画布，保存到 device 级符号。
    """

    save_requested = Signal()
    reset_requested = Signal()

    def __init__(self, symbol_json=None, default_w=140, default_h=90, parent=None,
                 connectors=None, connector_symbols=None, device_info=None,
                 pins=None, pin_symbols=None, template_mode=False, base_label="",
                 pin_groups=None, pin_group_label="插头（上下层）:", pin_meta=None,
                 live_pins=None, live_pin_pos=None, embedded=False):
        super().__init__(parent)
        self._clipboard_id = uuid.uuid4().hex
        self._last_paste_id = None
        self._paste_count = 0
        self._history = {}
        self._history_loading = True
        self._history_transaction = False
        self._embedded = embedded
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        else:
            self.setWindowTitle(i18n.tr("图形化符号与点位编辑器"))
            self.resize(1100, 700)

        # 多插头模式：每个插头独立画布
        self._connectors = list(connectors or [])
        self._connector_symbols = dict(connector_symbols or {})
        self._device_info = dict(device_info or {})
        # 编辑器形态只由符号变体决定（元件类型仅用于设备库分类）
        from .db import resolve_variant, supports_point_remarks
        self._variant = resolve_variant(
            self._device_info.get("category", "other"),
            self._device_info.get("symbol_variant", "auto"))
        self._supports_point_remarks = supports_point_remarks(self._device_info)
        self._multi = bool(self._connectors)
        # 单点位模式（控制器/电控柜等引脚级零部件）：每个引脚独立画布，输出单点位图形
        self._pin_mode = bool(pins)
        self._pin_defs = [(pid, label) for pid, label in (pins or [])]
        self._pin_symbols = dict(pin_symbols or {})
        # 设备库当前引脚集合 [(pin_id, 序号)]：符号 JSON 只是保存时的快照，
        # 库内新增/改号/删除引脚后必须用它校正画布（否则打开编辑器仍是旧图）。
        self._live_pins_known = live_pins is not None
        self._live_pin_labels = dict(live_pins or {})
        if self._pin_defs:
            self._live_pin_labels.update(dict(self._pin_defs))
        self._live_pin_pos = dict(live_pin_pos or {})
        # 端子排：按插头分组（上下层只是插头选项），每组内每个引脚仍是独立画布
        self._pin_groups = [(str(m or ""), [(pid, lb) for pid, lb in grp])
                            for m, grp in (pin_groups or [])]
        self._pin_group_label = pin_group_label or "插头（上下层）:"
        self._visible_keys = []
        self._pin_label_by_id = dict(self._pin_defs)
        # 引脚类型、定义和备注（按引脚 ID 查找）
        self._pin_meta = dict(pin_meta or {})
        _first_pid = (self._pin_defs[0][0] if self._pin_defs
                      else next(iter(self._pin_meta), None))
        self._preview_pin_meta = self._pin_meta_of(_first_pid)
        # 模板点位模式（柜子/端子排/控制器）：只编辑一个基准点位 + 引脚说明，
        # 其余点位复用该基准图形并适配各自序号
        self._template_mode = bool(template_mode)
        self._base_label = base_label or "1"
        # 模板点位：可切换预览插头（同一模板图形对全部插头的点位统一生效）
        self._preview_plugs = list(self._device_info.get("plugs") or [])
        self._tab_keys = []      # "conn:{id}" 或 ["device"]
        self._tab_data = {}      # key -> symbol dict
        self._cur_key = None
        self._default_w = float(default_w)
        self._default_h = float(default_h)
        self.scene = _SymbolScene(self)
        self.view = _SymbolView(self.scene)
        self.view.setSceneRect(-400, -300, 800, 600)
        self.scene.setSceneRect(-400, -300, 800, 600)
        # 画布由 _SymbolView 按点位网格绘制。

        self._tool = QToolBar()
        self._tool.setMovable(False)

        def _tool_btn(kind, tip, checkable=False, split_menu=False):
            """工具栏图标按钮：添加内容/旋转等统一用图标，说明放在悬停提示里。"""
            b = _SplitIconButton() if split_menu else QToolButton()
            b.setIcon(_editor_icon(kind))
            b.setIconSize(QSize(18, 18))
            b.setFixedSize(30, 28)
            b.setAutoRaise(True)
            b.setToolTip(tip)
            b.setCheckable(checkable)
            b.setProperty("tool_kind", kind)
            return b

        b_select = _tool_btn("select", i18n.tr("选择（Esc）"), True)
        b_select.setChecked(True)
        b_select.clicked.connect(lambda: self._switch_tool("select", b_select))
        self.scene.shape_drawn.connect(lambda: self._switch_tool("select", b_select))

        b_rect = _tool_btn("rect", i18n.tr("矩形：在画布拖出方框"), True)
        b_rect.clicked.connect(lambda: self._switch_tool("rect", b_rect))

        b_ellipse = _tool_btn("ellipse", i18n.tr("椭圆：在画布拖出椭圆"), True)
        b_ellipse.clicked.connect(lambda: self._switch_tool("ellipse", b_ellipse))

        b_line2 = _tool_btn("line2", i18n.tr(
            "直线：第一次点击定起点，第二次点击生成；靠近水平/竖直自动吸附；Esc 取消"), True)
        b_line2.clicked.connect(lambda: self._switch_tool("line2", b_line2))

        # 说明：普通文字 + 可选占位符定义（按设备类型给出可用的占位符）
        b_label = _tool_btn(
            "label", i18n.tr(
                "说明：文字/说明（可引用定义：{name}零部件名称 {element}元件名称 "
                "{remark}元件备注 {plug}零件端插头型号 "
                "{wire_plug}线束端插头型号 {plug_no}插头序号 {pin}引脚序号）\n"
                "不含定义时就是普通文字"))
        b_label.clicked.connect(self._add_label)

        # 导入图形：与其它绘图工具同一排的图标按钮，支持多种格式
        b_draw = _tool_btn("pencil", i18n.tr("绘图（保存到 DXF / 手动绘制，双击可修改当前副本）"))
        b_draw.clicked.connect(self._draw_graphic)
        b_import = _tool_btn(
            "png", i18n.tr("导入图形：支持 PNG/JPG/BMP/GIF/WEBP/SVG 图片与 DXF 线条"))
        b_import.clicked.connect(lambda: self._import_graphic())
        b_import_gallery = _tool_btn(
            "gallery", i18n.tr("从图库导入图形（与本地导入同一条链路）"))
        b_import_gallery.clicked.connect(self._import_graphic_from_gallery)

        b_rot = _tool_btn("rotate", i18n.tr("旋转 90°：把选中的图形/说明绕自身中心旋转"))
        b_rot.clicked.connect(self._rotate_selected)
        b_mirror_h = _tool_btn("mirror_h", i18n.tr("水平镜像：左右翻转所选图形"))
        b_mirror_v = _tool_btn("mirror_v", i18n.tr("垂直镜像：上下翻转所选图形"))
        b_mirror_h.clicked.connect(lambda: self._mirror_selected(True))
        b_mirror_v.clicked.connect(lambda: self._mirror_selected(False))
        self.b_undo = _tool_btn("undo", i18n.tr("撤销（Ctrl+Z）"))
        self.b_redo = _tool_btn("redo", i18n.tr("重做（Ctrl+Y / Ctrl+Shift+Z）"))
        self.b_undo.clicked.connect(self._undo)
        self.b_redo.clicked.connect(self._redo)
        self.b_undo.setEnabled(False)
        self.b_redo.setEnabled(False)
        self.b_copy = _tool_btn("copy", i18n.tr("复制所选图形（Ctrl+C）"))
        self.b_paste = _tool_btn("paste", i18n.tr("粘贴图形到当前画布（Ctrl+V）"))
        self.b_copy.clicked.connect(self._copy_graphics)
        self.b_paste.clicked.connect(self._paste_graphics)
        self.b_copy.setEnabled(False)
        self.b_paste.setEnabled(False)

        # 统一图形仅在每个引脚独立编辑时可用。
        b_apply = None
        if self._pin_mode:
            b_apply = _tool_btn(
                "apply", i18n.tr("统一图形：可统一当前、指定或全部插头"), split_menu=True)
            # 带下拉菜单的按钮需要更宽的点击区，否则右侧小三角会压到图标上
            b_apply.setFixedSize(46, 28)
            apply_menu = QMenu(b_apply)
            apply_menu.addAction(i18n.tr("统一当前插头"),
                                 lambda: self._apply_to_group_pins("plug"))
            if len(self._pin_group_list()) > 1:
                target_menu = apply_menu.addMenu(i18n.tr("统一指定插头"))
                target_menu.aboutToShow.connect(lambda: self._populate_unify_targets(target_menu))
            apply_menu.addAction(i18n.tr("统一全部插头"),
                                 lambda: self._apply_to_group_pins("all"))
            b_apply.setMenu(apply_menu)
            b_apply.setPopupMode(
                QToolButton.ToolButtonPopupMode.MenuButtonPopup)
            b_apply.clicked.connect(lambda: self._apply_to_group_pins("plug"))

        b_del = _tool_btn(
            "delete", i18n.tr("删除所选（Del）：图形/说明直接删除；引脚序号隐藏（引脚保留）"))
        b_del.setShortcut(QKeySequence(Qt.Key.Key_Delete))
        b_del.clicked.connect(self._delete_selected)

        # 引脚由插头与引脚定义自动生成，不再提供“引脚热点”工具
        self._tool_btns = [b_select, b_draw, b_rect, b_ellipse, b_line2, b_label,
                           b_import, b_import_gallery, b_rot, b_mirror_h, b_mirror_v,
                           self.b_undo, self.b_redo, self.b_copy, self.b_paste]
        if b_apply is not None:
            self._tool_btns.append(b_apply)
        self._tool_btns.append(b_del)
        for b in self._tool_btns:
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # 点图标不抢画布焦点
            self._tool.addWidget(b)
        self._tool.addSeparator()
        # 视图缩放：放大 / 缩小 / 自适应 / 删除统一用图标并居中
        b_zoom_in = _tool_btn("zoom_in", i18n.tr("放大"))
        b_zoom_in.clicked.connect(lambda: self.view.scale(1.2, 1.2))
        b_zoom_out = _tool_btn("zoom_out", i18n.tr("缩小"))
        b_zoom_out.clicked.connect(lambda: self.view.scale(1 / 1.2, 1 / 1.2))
        b_fit = _tool_btn(
            "fit", i18n.tr("适应大小：一键回到自适应大小，完整显示虚线框与符号"))
        b_fit.clicked.connect(self._fit_view)
        for b in (b_zoom_in, b_zoom_out, b_fit):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._tool.addWidget(b)
        self._tool.addSeparator()

        # 只在编辑器范围内处理 Esc，设备库窗口继续拦截自己的 Esc。
        self._esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._esc_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._esc_shortcut.activated.connect(self._on_escape)

        # 右侧面板：量化属性 + 引脚列表 + 画布尺寸
        # 量化属性面板：选中矩形/椭圆/直线/文字/图片/引脚后可直接输入数值修正
        self.prop_box = QGroupBox(i18n.tr("图形属性"))
        self.prop_form = QFormLayout(self.prop_box)
        self.prop_form.setContentsMargins(10, 10, 10, 10)
        self.prop_form.setHorizontalSpacing(10)
        self.prop_form.setVerticalSpacing(8)
        self.prop_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._prop_spins = {}      # 字段名 -> QDoubleSpinBox
        self._prop_sliders = {}    # 字段名 -> QSlider（数字右侧拖动调节）
        self._prop_labels = {}     # 字段名 -> QLabel
        self._alpha_sliders = {}   # 颜色字段 -> 透明度滑条
        self._swatch_btns = {}     # 颜色字段 -> 当前颜色色块按钮
        self._prop_item = None     # 当前绑定 item
        self._prop_loading = False
        self._prop_kind = ""       # 当前面板表单类型（""=未初始化）

        # 点位列表：单点位模式（每个引脚一张画布）改为左侧书签式列表，
        # 右侧列表只在多插头（整插头画布）时使用
        self.pin_list = QListWidget()
        # 右侧点位列表只读：单击在画布上选中对应引脚，不在这里改标签
        self.pin_list.itemClicked.connect(self._select_pin_from_list)
        self.pin_list_label = QLabel(i18n.tr(
            "引脚点位（由插头引脚生成，只读；点击可在画布上选中对应引脚）:"))
        self.pin_list_label.setWordWrap(True)

        self.w_spin = _SymbolSpinBox()
        self.w_spin.setRange(20, 800)
        self.w_spin.setSingleStep(0.1)
        self.w_spin.setValue(default_w)
        self.w_spin.setFixedWidth(74)

        self.h_spin = _SymbolSpinBox()
        self.h_spin.setRange(20, 800)
        self.h_spin.setSingleStep(0.1)
        self.h_spin.setValue(default_h)
        self.h_spin.setFixedWidth(74)
        # 虚线框（符号占位范围）大小随输入实时更新
        self.w_spin.valueChanged.connect(self._on_frame_size_changed)
        self.h_spin.valueChanged.connect(self._on_frame_size_changed)

        # 端子点大小：点位圆点半径，符号保存后图纸渲染同步
        self.pin_r_slider = _SymbolSlider(Qt.Orientation.Horizontal)
        self.pin_r_slider.setRange(1, 10)
        self.pin_r_slider.setSingleStep(1)
        self.pin_r_slider.setPageStep(1)
        self.pin_r_slider.setToolTip(i18n.tr("端子点大小：1～10，图纸渲染同步"))
        self.pin_r_slider.setValue(int(self.scene.pin_radius))
        self.pin_r_value = QLabel(str(int(self.scene.pin_radius)))
        self.pin_r_value.setFixedWidth(24)
        self.pin_r_value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.pin_r_slider.valueChanged.connect(self._on_pin_radius_changed)
        pin_size_row = QWidget()
        pin_size_layout = QHBoxLayout(pin_size_row)
        pin_size_layout.setContentsMargins(0, 0, 0, 0)
        pin_size_layout.addWidget(self.pin_r_slider, 1)
        pin_size_layout.addWidget(self.pin_r_value)

        right = QWidget()
        right.setObjectName("propPanel")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(4, 10, 4, 12)
        rv.setSpacing(10)
        rv.addWidget(self.prop_box)
        # 尺寸设置并入同一分组，避免零散两行散落在属性面板下方
        box_size = QGroupBox(i18n.tr("符号尺寸"))
        sform = QFormLayout(box_size)
        sform.setContentsMargins(10, 10, 10, 10)
        sform.setHorizontalSpacing(10)
        sform.setVerticalSpacing(8)
        sform.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        size_row = QWidget()
        srow = QHBoxLayout(size_row)
        srow.setContentsMargins(0, 0, 0, 0)
        srow.setSpacing(6)
        srow.addWidget(self.w_spin)
        srow.addWidget(QLabel("×"))
        srow.addWidget(self.h_spin)
        srow.addStretch(1)
        sform.addRow(i18n.tr("虚线框大小:"), size_row)
        sform.addRow(i18n.tr("端子点大小:"), pin_size_row)
        rv.addWidget(box_size)

        # 交叉引用说明入口已移到原理图（右键已放置元件 → 交叉引用说明…）。
        # 这里不再提供输入控件；旧符号里的 xref_note* 字段仍随画布载入并原样保存，
        # 保证历史数据不丢失、原理图端仍可读取显示。
        self._xref_loading = False
        self.xref_edit = None
        self.xref_show = None
        self.xref_x = None
        self.xref_y = None

        # 预览插头：柜子/端子排等模板点位下，同一模板对全部插头点位统一生效；
        # 切换这里只是改变 {plug}/{count} 与 {pin} 的预览上下文，便于核对各插头效果
        if self._template_mode and len(self._preview_plugs) > 1:
            box_prev = QGroupBox(i18n.tr("模板预览"))
            pform = QFormLayout(box_prev)
            pform.setContentsMargins(10, 10, 10, 10)
            pform.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            self.preview_combo = QComboBox()
            self.preview_combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            self.preview_combo.setMinimumContentsLength(12)
            for p in self._preview_plugs:
                self.preview_combo.addItem(i18n.trf(
                    "{model}（{count} 针）",
                    model=p.get('model') or i18n.tr("（未命名插头）"),
                    count=p.get('count', 0)))
            self.preview_combo.currentIndexChanged.connect(self._on_preview_plug_changed)
            pform.addRow(i18n.tr("预览插头:"), self.preview_combo)
            rv.addWidget(box_prev)
        rv.addWidget(self.pin_list_label)
        self.pin_list.setMinimumHeight(160)
        rv.addWidget(self.pin_list, 1)

        # 右侧面板可滚动：图形较多/窗口较矮时不会把底部按钮挤没
        right_scroll = QScrollArea()
        right_scroll.setObjectName("propScroll")
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setWidget(right)
        right_scroll.setMinimumWidth(320)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 单点位模式：点位（引脚）在编辑器左侧像书签一样从上到下排列，
        # 点击书签切换当前编辑的点位；插头分组在上方用页签切换
        self.pin_bookmarks = None
        if self._pin_mode:
            self.pin_bookmarks = QListWidget()
            self.pin_bookmarks.setObjectName("symbolPinBookmarks")
            self.pin_bookmarks.setMaximumWidth(150)
            self.pin_bookmarks.setToolTip(
                i18n.tr("点位书签：点击切换引脚；双击改标签"))
            self.pin_bookmarks.currentItemChanged.connect(self._on_pin_bookmark_changed)
            self.pin_bookmarks.itemDoubleClicked.connect(self._edit_bookmark_pin)
            # 右侧点位列表在单点位模式下不再显示（点位已移到左侧）
            self.pin_list_label.setVisible(False)
            self.pin_list.setVisible(False)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(6)               # 拖动手柄更明显，整页布局可自由调整
        splitter.setChildrenCollapsible(False)
        self._view_index = 0
        if self.pin_bookmarks is not None:
            splitter.addWidget(self.pin_bookmarks)
            self._view_index = 1
        splitter.addWidget(self.view)
        splitter.addWidget(right_scroll)
        if self.pin_bookmarks is not None:
            splitter.setStretchFactor(0, 0)       # 左侧点位书签固定宽度
            splitter.setStretchFactor(1, 4)       # 画布
            splitter.setStretchFactor(2, 1)       # 右侧属性面板
            splitter.setSizes([150, 570, 350])
        else:
            splitter.setStretchFactor(0, 4)
            splitter.setStretchFactor(1, 1)
            splitter.setSizes([850, 350])
        key = "pin_split" if self.pin_bookmarks is not None else "symbol_split"
        remember_splitter(splitter, "symbol_editor/" + key)

        btns = QDialogButtonBox()
        self.buttons = btns
        self._save_shortcut = QShortcut(QKeySequence.StandardKey.Save, self)
        self._save_shortcut.setAutoRepeat(False)
        self._save_shortcut.activated.connect(self.request_save)
        if embedded:
            save = btns.addButton(i18n.tr("保存符号"), QDialogButtonBox.ButtonRole.AcceptRole)
            reset = btns.addButton(i18n.tr("撤销未保存修改"), QDialogButtonBox.ButtonRole.ResetRole)
            save.clicked.connect(self.request_save)
            reset.clicked.connect(self.reset_requested.emit)
            for button in (save, reset):
                button.setAutoDefault(False)
        else:
            btns.setStandardButtons(QDialogButtonBox.StandardButton.Ok
                                    | QDialogButtonBox.StandardButton.Cancel)
            btns.button(QDialogButtonBox.StandardButton.Cancel).setProperty("symbolPinPickClose", True)
            btns.accepted.connect(self.request_save)
            btns.rejected.connect(self.reject)

        # 插头页签：每个插头一张独立画布
        self.tab_bar = QTabBar()
        self.tab_bar.setObjectName("symbolConnectorTabs")
        self.tab_bar.currentChanged.connect(self._on_tab_changed)

        root = QVBoxLayout(self)
        if embedded:
            root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self._tool)
        if self._multi or self._pin_mode:
            root.addWidget(self.tab_bar)
        root.addWidget(splitter, 1)
        if not embedded:
            root.addWidget(btns)

        # 初始化页签数据
        if self._pin_mode:
            # 每个引脚一张独立画布；插头（分组）用顶部页签切换，点位用左侧书签切换
            for pid, label in self._pin_defs:
                key = f"pin:{pid}"
                self._tab_keys.append(key)
                sym = (self._pin_symbols.get(pid) or self._pin_symbols.get(str(pid))
                       or self._default_pin_symbol(pid, label))
                self._tab_data[key] = sym
            groups = self._pin_groups or [("", self._pin_defs)]
            if len(groups) > 1:
                self.tab_bar.blockSignals(True)
                for index, (_model, _group) in enumerate(groups):
                    plug = self._preview_plugs[index] if index < len(self._preview_plugs) else {}
                    self.tab_bar.addTab(str(plug.get("plug_no") or index + 1))
                self.tab_bar.blockSignals(False)
            else:
                self.tab_bar.setVisible(False)
        elif self._multi:
            self.tab_bar.blockSignals(True)
            for i, c in enumerate(self._connectors):
                key = f"conn:{c.get('id')}"
                plug_no = str(c.get("plug_no") or i + 1)
                self._tab_keys.append(key)
                self.tab_bar.addTab(plug_no)
                sym = self._connector_symbols.get(c.get("id"))
                if not sym:
                    sym = self._auto_symbol_for_connector(c)
                self._tab_data[key] = sym
            self.tab_bar.blockSignals(False)
        else:
            self._tab_keys = ["device"]
            self._tab_data["device"] = decode_symbol(symbol_json) or {}
        # 量化属性面板：选中变化 / 图形移动时同步数值
        self.scene.selectionChanged.connect(self._refresh_prop_panel)
        # 画布选中引脚 → 右侧点位列表同步选中并滚动可见
        self.scene.selectionChanged.connect(self._sync_pin_selection)
        self.scene.selectionChanged.connect(self._update_clipboard_buttons)
        QApplication.clipboard().dataChanged.connect(self._update_clipboard_buttons)
        if self._pin_mode:
            self._show_pin_group(0)
        else:
            self._load_tab(self._tab_keys[0])
        self._sync_pin_list()
        self._history_loading = False
        self._seed_history()
        self._update_clipboard_buttons()
        # 自适应缩放延后到对话框显示之后：构造时视口尚未布局，
        # fitInView 会得到极端缩放，导致拖动一点就在画布上移动很大范围
        QTimer.singleShot(0, self._fit_view)

    # ---------- 视图缩放与虚线框 ----------
    def showEvent(self, event):
        super().showEvent(event)
        # 显示后再自适应一次：构造期视口尚未布局，fitInView 会得到极端缩放，
        # 导致拖动一点就在画布上移动很大范围
        QTimer.singleShot(0, self._fit_view)

    def _on_frame_size_changed(self, *_):
        """虚线框大小输入变化 → 立即更新画布中的虚线框。"""
        self.scene.set_frame_size(self.w_spin.value(), self.h_spin.value())
        self.scene.mark_dirty()

    def _on_pin_radius_changed(self, value):
        """端子点大小变化 → 画布上所有点位圆点同步缩放（保存后图纸一致）。"""
        self.pin_r_value.setText(str(int(value)))
        self.scene.pin_radius = float(value)
        for it in self.scene.items():
            if isinstance(it, _PinDot):
                it.set_radius(value)
        self.scene.mark_dirty()

    # ---------- 交叉引用说明（与原理图共用 xref_note* 字段） ----------
    def _on_xref_controls_changed(self, *_):
        """右侧说明文字/显隐/位置输入变化 → 同步画布上的说明框。"""
        if self._xref_loading or self.scene is None or self.xref_edit is None:
            return
        self.scene.set_xref_text(self.xref_edit.toPlainText())
        self.scene.set_xref_hidden(not self.xref_show.isChecked())
        self.scene.set_xref_pos(self.xref_x.value(), self.xref_y.value())
        self.scene.mark_dirty()

    def _sync_xref_controls(self):
        """画布拖动说明框后，把最新文字/位置/显隐回填到右侧控件。"""
        if self.scene is None or self.xref_edit is None:
            return
        st = self.scene.xref_state()
        self._xref_loading = True
        try:
            if self.xref_edit.toPlainText() != st["xref_note"]:
                self.xref_edit.setPlainText(st["xref_note"])
            self.xref_show.setChecked(not st["xref_note_hidden"])
            self.xref_x.setValue(st["xref_note_x"])
            self.xref_y.setValue(st["xref_note_y"])
        finally:
            self._xref_loading = False

    def _focus_xref_edit(self):
        if self.xref_edit is None:
            return
        self.xref_edit.setFocus()
        self.xref_edit.selectAll()

    def _on_frame_resized(self, w, h):
        """虚线框手柄拖拽结束：同步右侧宽高输入框并重建虚线框。"""
        self.w_spin.blockSignals(True)
        self.h_spin.blockSignals(True)
        self.w_spin.setValue(w)
        self.h_spin.setValue(h)
        self.w_spin.blockSignals(False)
        self.h_spin.blockSignals(False)
        self.scene.set_frame_size(w, h)
        self.scene.mark_dirty()

    def _rotate_selected(self):
        """选中内容绕符号中心整体顺时针旋转 90°。

        图形仍按各自包围盒中心旋转（保持旋转后的位置不跳）；
        点位（_PinDot）与点位序号一起绕虚线框中心旋转，坐标与序号偏移同步
        变换，pin_id / label 绑定不变——这样“插头里的点位”不会再被遗漏。
        """
        px, py = self.scene.frame_pos()
        for it in self.scene.selectedItems():
            if isinstance(it, _PinLabelText):
                continue   # 序号文字跟随所属点位一起处理，不单独转字形
            if isinstance(it, _PinDot):
                p = it.pos()
                dx, dy = p.x() - px, p.y() - py
                it.setPos(QPointF(px - dy, py + dx))
                lx, ly = it.label_offset()
                it.set_label_offset(-ly, lx)
                continue
            c = it.boundingRect().center()
            before = it.mapToScene(c)
            it.setRotation((it.rotation() + 90.0) % 360.0)
            after = it.mapToScene(c)
            it.setPos(it.pos() + before - after)
        self.scene.mark_dirty()
        self._refresh_prop_panel()

    def _mirror_selected(self, horizontal):
        items = [item for item in self.scene.selectedItems()
                 if isinstance(item, (_RectItem, _EllipseItem, _LineItem, _PixmapItem))]
        if not items:
            return
        self._begin_history_transaction()
        self.scene._group_moving = True
        try:
            for item in items:
                center = item.boundingRect().center()
                before = item.mapToScene(center)
                transform = item.transform()
                sx = transform.m11() * (-1 if horizontal else 1)
                sy = transform.m22() * (1 if horizontal else -1)
                item.setTransform(QTransform.fromScale(sx, sy))
                item.setPos(item.pos() + before - item.mapToScene(center))
        finally:
            self.scene._group_moving = False
            self._end_history_transaction()
        self.scene.mark_dirty()
        self._refresh_prop_panel()

    def apply_ui_theme(self):
        self.view.apply_paper_theme()
        for item in self.scene.items():
            if isinstance(item, _TextItem):
                item.setBrush(QBrush(_ink(item._stroke)))
            elif isinstance(item, _PinLabelText):
                item.setBrush(QBrush(_ink(DEFAULT_SYMBOL_TEXT_COLOR)))
        for button in self.findChildren(QToolButton):
            kind = button.property("tool_kind")
            if kind:
                button.setIcon(_editor_icon(kind))

    def _fit_view(self):
        """一键自适应：完整显示虚线框（符号占位范围）与全部图形/引脚。"""
        frame = self.scene.frame_item
        if frame is not None:
            rect = frame.sceneBoundingRect().adjusted(-30, -30, 30, 30)
        else:
            w = self.w_spin.value()
            h = self.h_spin.value()
            fx, fy = self.scene.frame_pos()
            rect = QRectF(fx - w / 2 - 30, fy - h / 2 - 30, w + 60, h + 60)
        # 若图形/引脚超出虚线框，则包含它们
        items_rect = self.scene.itemsBoundingRect()
        if not items_rect.isNull():
            rect = rect.united(items_rect.adjusted(-15, -15, 15, 15))
        self.view.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)

    # ---------- 量化属性面板 ----------
    _PROP_FIELDS = {
        "dxf": [("x", "X"), ("y", "Y"), ("w", "宽"), ("h", "高"),
                ("rotation", "角度"), ("line_width", "DXF 线宽")],
        "rect": [("x", "X"), ("y", "Y"), ("w", "宽"), ("h", "高"), ("rotation", "角度")],
        "ellipse": [("cx", "圆心X"), ("cy", "圆心Y"), ("rx", "半径X"), ("ry", "半径Y"),
                    ("rotation", "角度")],
        "line": [("x1", "X1"), ("y1", "Y1"), ("x2", "X2"), ("y2", "Y2"),
                 ("rotation", "角度")],
        "text": [("x", "X"), ("y", "Y"), ("size", "字号"), ("rotation", "角度")],
        "image": [("x", "X"), ("y", "Y"), ("w", "宽"), ("h", "高"), ("rotation", "角度")],
        "pin": [("x", "X"), ("y", "Y"), ("lr_x", "序号X"), ("lr_y", "序号Y")],
    }

    def _selected_prop_item(self):
        sel = [it for it in self.scene.selectedItems()
               if isinstance(it, (_RectItem, _EllipseItem, _LineItem, _TextItem,
                                  _PixmapItem, _PinDot))]
        if len(sel) == 1:
            return sel[0]
        # 选中序号文字时，按所属点位显示属性（可直接输入序号X/Y 微调位置）
        texts = [it for it in self.scene.selectedItems() if isinstance(it, _PinLabelText)]
        if len(texts) == 1 and isinstance(texts[0].parentItem(), _PinDot):
            return texts[0].parentItem()
        return None

    def _prop_item_type(self, item):
        if isinstance(item, _DxfItem):
            return "dxf"
        if isinstance(item, _RectItem):
            return "rect"
        if isinstance(item, _EllipseItem):
            return "ellipse"
        if isinstance(item, _LineItem):
            return "line"
        if isinstance(item, _TextItem):
            return "text"
        if isinstance(item, _PixmapItem):
            return "image"
        if isinstance(item, _PinDot):
            return "pin"
        return None

    def _prop_values(self, item, kind):
        if kind == "dxf":
            r = item.rect()
            return {"x": item.pos().x()+r.x(), "y": item.pos().y()+r.y(),
                    "w": r.width(), "h": r.height(), "line_width": item.line_width}
        if kind == "rect":
            r = item.rect()
            return {"x": item.pos().x() + r.x(), "y": item.pos().y() + r.y(),
                    "w": r.width(), "h": r.height()}
        if kind == "ellipse":
            r = item.rect()
            return {"cx": item.pos().x() + r.center().x(), "cy": item.pos().y() + r.center().y(),
                    "rx": r.width() / 2, "ry": r.height() / 2}
        if kind == "line":
            ln = item.line()
            return {"x1": item.pos().x() + ln.x1(), "y1": item.pos().y() + ln.y1(),
                    "x2": item.pos().x() + ln.x2(), "y2": item.pos().y() + ln.y2()}
        if kind == "text":
            return {"x": item.pos().x(), "y": item.pos().y(), "size": item._size}
        if kind == "image":
            r = item.content_rect()
            return {"x": item.pos().x() + r.x(), "y": item.pos().y() + r.y(),
                    "w": r.width(), "h": r.height()}
        if kind == "pin":
            lr_x, lr_y = item.label_offset()
            return {"x": item.pos().x(), "y": item.pos().y(),
                    "lr_x": lr_x, "lr_y": lr_y}
        return {}

    def _apply_prop(self, kind, field, value):
        """把面板输入的数值写回选中图形（双向绑定）。"""
        # 面板刷新期间（_refresh_prop_panel 里 setValue）禁止反写：
        # 拖动图形时每次 setPos 都会 mark_dirty → _sync_pin_list → _refresh_prop_panel
        # 刷新面板数值，若这里再反写，就会把刚拖出的位移烘进图形几何坐标并把 pos 归零，
        # 下一次移动又按"按下起点 + 全量位移"再设一次 pos → 位移被重复累加，
        # 表现就是"鼠标只移了一点、图形飘出去很远"。多选时面板无单一项（item=None）
        # 不反写，所以多选拖动反而正常。
        if self._prop_loading:
            return
        item = self._prop_item
        if item is None or self._prop_item_type(item) != kind:
            return
        if field == "rotation":
            # 旋转：绕 item 自身参考点（与图纸渲染 pivot 一致）
            item.setRotation(value)
            self.scene.mark_dirty()
            return
        if kind == "dxf":
            if field == "line_width":
                item.line_width = max(0.05, value)
                item.update()
            else:
                v = self._prop_values(item, kind)
                v[field] = value
                item.setRect(v["x"]-item.pos().x(), v["y"]-item.pos().y(),
                             max(1, v["w"]), max(1, v["h"]))
        elif kind == "rect":
            v = self._prop_values(item, "rect")
            v[field] = value
            if abs(item.rotation()) >= 0.05:
                # 旋转中的图形保持参考点（pos）不动，坐标转局部后再设
                item.setRect(v["x"] - item.pos().x(), v["y"] - item.pos().y(),
                             max(1.0, v["w"]), max(1.0, v["h"]))
            else:
                item.setPos(0, 0)
                item.setRect(v["x"], v["y"], max(1.0, v["w"]), max(1.0, v["h"]))
        elif kind == "ellipse":
            v = self._prop_values(item, "ellipse")
            v[field] = value
            ox = 0.0 if abs(item.rotation()) < 0.05 else item.pos().x()
            oy = 0.0 if abs(item.rotation()) < 0.05 else item.pos().y()
            if abs(item.rotation()) < 0.05:
                item.setPos(0, 0)
            item.setRect(v["cx"] - ox - max(0.5, v["rx"]),
                         v["cy"] - oy - max(0.5, v["ry"]),
                         max(1.0, v["rx"]) * 2, max(1.0, v["ry"]) * 2)
        elif kind == "line":
            v = self._prop_values(item, "line")
            v[field] = value
            ox = 0.0 if abs(item.rotation()) < 0.05 else item.pos().x()
            oy = 0.0 if abs(item.rotation()) < 0.05 else item.pos().y()
            if abs(item.rotation()) < 0.05:
                item.setPos(0, 0)
            item.setLine(v["x1"] - ox, v["y1"] - oy, v["x2"] - ox, v["y2"] - oy)
        elif kind == "text":
            if field == "size":
                item._size = max(1.0, value)
                f = item.font()
                f.setPointSizeF(item._size)
                item.setFont(f)
            else:
                pos = QPointF(item.pos())
                (pos.setX if field == "x" else pos.setY)(value)
                self.scene._group_moving = True
                try:
                    item.setPos(_clamped_pos(item, pos))
                finally:
                    self.scene._group_moving = False
        elif kind == "image":
            if field in ("x", "y"):
                p = item.pos()
                item.setPos(value if field == "x" else p.x(),
                            value if field == "y" else p.y())
            else:
                v = self._prop_values(item, "image")
                v[field] = value
                item.set_size(max(4.0, v["w"]), max(4.0, v["h"]))
        elif kind == "pin":
            if field in ("lr_x", "lr_y"):
                lr_x, lr_y = item.label_offset()
                if field == "lr_x":
                    lr_x = value
                else:
                    lr_y = value
                item.set_label_offset(lr_x, lr_y)
            else:
                p = item.pos()
                item.setPos(value if field == "x" else p.x(),
                            value if field == "y" else p.y())
        self.scene.mark_dirty()

    def _refresh_prop_panel(self):
        """选中项变化或图形被拖动时，把当前数值刷新到面板。"""
        if self._prop_loading:
            return
        item = self._selected_prop_item()
        prev_item = self._prop_item
        self._prop_item = item
        kind = self._prop_item_type(item) if item is not None else None
        fields = self._PROP_FIELDS.get(kind, [])
        # 重建表单（类型变化或换选其它同类图形时字段/颜色不同）
        if getattr(self, "_prop_kind", None) != kind or prev_item is not item:
            self._prop_kind = kind
            while self.prop_form.rowCount():
                self.prop_form.removeRow(0)
            self._prop_spins.clear()
            self._prop_sliders.clear()
            self._prop_labels.clear()
            self._alpha_sliders.clear()
            self._swatch_btns.clear()
            if kind is None:
                from .canvas import DARK_CANVAS
                hint = QLabel(i18n.tr("未选中图形：单击画布中的图形即可编辑"))
                hint.setWordWrap(True)
                hint.setStyleSheet(
                    "color:%s;background:transparent;padding:6px 2px;"
                    % ("#9aa4b2" if DARK_CANVAS else "#757575"))
                self.prop_form.addRow(hint)
            else:
                names = {"dxf": "DXF 图形（双击文字可修改）", "rect": "矩形", "ellipse": "椭圆", "line": "直线",
                         "text": "文字", "image": "图片", "pin": "引脚"}
                title = QLabel(i18n.trf("类型：{kind}", kind=i18n.tr(names[kind])))
                title.setWordWrap(True)
                self.prop_form.addRow(title)
                for fkey, flabel in fields:
                    sp = _SymbolSpinBox()
                    sp.setRange(-2000, 2000)
                    sp.setDecimals(1)
                    sp.setKeyboardTracking(False)
                    factor = self._prop_slider_step(kind, fkey)
                    sp.setSingleStep(PIN_GRID if kind == "pin" and fkey in ("x", "y") else 0.1)
                    if fkey == "line_width":
                        sp.setRange(0.05, 10)
                        sp.setDecimals(2)
                    sp.valueChanged.connect(
                        lambda val, k=kind, f=fkey: self._apply_prop(k, f, val))
                    # 数字右侧滑条：拖动即可调节（位置/尺寸/角度/字号）
                    sl = _SymbolSlider(Qt.Orientation.Horizontal)
                    lo, hi = self._prop_slider_range(kind, fkey)
                    sl.setRange(lo, hi)
                    sl.setSingleStep(1)
                    sl.setToolTip(i18n.tr("拖动滑条调节数值"))
                    sl.valueChanged.connect(
                        lambda val, s=sp, step=factor: s.setValue(val * step))
                    self._prop_spins[fkey] = sp
                    self._prop_sliders[fkey] = sl
                    holder = QWidget()
                    h = QHBoxLayout(holder)
                    h.setContentsMargins(0, 0, 0, 0)
                    sp.setFixedWidth(78)
                    h.addWidget(sp)
                    h.addWidget(sl, 1)
                    label = QLabel(i18n.tr(flabel))
                    label.setWordWrap(True)
                    self.prop_form.addRow(label, holder)
                if kind == "text":
                    self._prop_text_format = TextFormatButtons(item.formatting)
                    self._prop_text_format.changed.connect(self._apply_text_format)
                    label = QLabel(i18n.tr("文字格式"))
                    label.setWordWrap(True)
                    self.prop_form.addRow(label, self._prop_text_format)
                # 颜色编辑：整行宽度放色块（标题行 + 色块网格），不再挤在半栏里
                if kind in ("rect", "ellipse", "line", "text", "dxf"):
                    self.prop_form.addRow(self._section_label(i18n.tr("线条色")))
                    self.prop_form.addRow(self._color_row("stroke", item))
                    if kind in ("rect", "ellipse"):
                        self.prop_form.addRow(self._section_label(i18n.tr("填充色")))
                        self.prop_form.addRow(self._color_row("fill", item))
                # 点位颜色：编辑器显示与图纸渲染保持一致
                if kind == "pin":
                    self.prop_form.addRow(self._section_label(i18n.tr("点位色")))
                    self.prop_form.addRow(self._color_row("pin", item))
        # 刷新数值
        self._prop_loading = True
        if item is not None:
            if kind == "text":
                self._prop_text_format.set_values(item.formatting)
            vals = self._prop_values(item, kind)
            if "rotation" in self._prop_spins:
                vals["rotation"] = item.rotation()
            for fkey, _flabel in fields:
                if fkey in self._prop_spins and fkey in vals:
                    val = float(vals[fkey])
                    self._prop_spins[fkey].setValue(val)
                    if fkey in self._prop_sliders:
                        factor = self._prop_slider_step(kind, fkey)
                        self._sync_slider(self._prop_sliders[fkey], val / factor)
        self._prop_loading = False

    def _apply_text_format(self):
        item = self._prop_item
        if isinstance(item, _TextItem):
            item.set_formatting(self._prop_text_format.values())
            self.scene.mark_dirty()

    @staticmethod
    def _sync_slider(slider, value):
        """数字 → 滑条：屏蔽信号，避免反向触发写回。"""
        slider.blockSignals(True)
        slider.setValue(int(round(float(value))))
        slider.blockSignals(False)

    @staticmethod
    def _prop_slider_step(kind, fkey):
        if fkey == "line_width":
            return 0.05
        if kind == "pin" and fkey in ("x", "y"):
            return PIN_GRID
        return 1

    @staticmethod
    def _prop_slider_range(kind, fkey):
        """属性面板滑条范围：位置 ±600、尺寸 1..400、字号 1..60、角度 0..360。"""
        if fkey == "line_width":
            return 1, 200
        if kind == "pin" and fkey in ("x", "y"):
            return -60, 60
        if fkey == "rotation":
            return 0, 360
        if fkey == "size":
            return 1, 60
        if fkey in ("w", "h", "rx", "ry"):
            return 1, 400
        return -600, 600

    def _swatch_pixmap(self, hexv, size=18):
        """色块图标：棋盘格底 + 颜色叠加（透明处显示棋盘格）。"""
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        cell = max(3, size // 3)
        for yy in range(0, size, cell):
            for xx in range(0, size, cell):
                light = ((xx // cell) + (yy // cell)) % 2 == 0
                p.fillRect(xx, yy, cell, cell,
                           QColor("#ffffff") if light else QColor("#c8c8c8"))
        c = QColor(hexv) if hexv else QColor(0, 0, 0, 0)
        if c.isValid() and c.alpha() > 0:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(c))
            p.drawRect(0, 0, size, size)
        p.end()
        return pm

    def _color_btn(self, hexv, field, tip=""):
        """一个调色板色块按钮：点击立即应用，悬停显示名称（保留当前透明度）。"""
        b = QToolButton()
        b.setFixedSize(20, 20)
        b.setIconSize(QSize(18, 18))
        b.setIcon(QIcon(self._swatch_pixmap(hexv)))
        b.setToolTip(tip or (hexv or i18n.tr("透明")))
        b.setStyleSheet(
            "QToolButton{border:1px solid #9e9e9e;border-radius:3px;"
            "background:transparent;}"
            "QToolButton:hover{border:2px solid #d32f2f;}")
        b.clicked.connect(
            lambda _=False, c=hexv: self._apply_color(field, c, keep_alpha=True))
        return b

    def _section_label(self, text):
        """属性面板小节标题：小号加粗 + 上方细分隔线，替代原来拥挤的行内标签。"""
        from .canvas import DARK_CANVAS
        col = "#9aa4b2" if DARK_CANVAS else "#64748b"
        line = "#4a4a4a" if DARK_CANVAS else "#dde3ea"
        lb = QLabel(text)
        lb.setStyleSheet(
            f"QLabel{{color:{col};font-size:11px;font-weight:600;background:transparent;"
            f"padding:6px 0 3px 0;border-top:1px solid {line};}}")
        return lb

    def _color_row(self, field, item):
        """颜色行：图形化网格调色板（黑/白/红橙黄绿青蓝紫粉 + 自定义色）。

        field: "stroke" / "fill" / "pin"。色块只显示颜色、不写文字或编号；
        线条色与填充色额外提供透明度调节（0% 完全透明）。点击“+”可取色并加入默认颜色。
        """
        cur = self._current_color(field, item)
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        b_cur = QToolButton()
        b_cur.setFixedSize(20, 20)
        b_cur.setIconSize(QSize(18, 18))
        b_cur.setIcon(QIcon(self._swatch_pixmap(cur)))
        b_cur.setToolTip(i18n.tr("当前颜色（点击打开取色器）"))
        b_cur.setStyleSheet(
            "QToolButton{border:2px solid #616161;border-radius:3px;"
            "background:transparent;}")
        b_cur.clicked.connect(
            lambda _=False: self._pick_prop_color(field)
            if field != "pin" else self._pick_pin_color())
        self._swatch_btns[field] = b_cur
        top.addWidget(b_cur)
        b_add = QToolButton()
        b_add.setFixedSize(20, 20)
        b_add.setText("+")
        b_add.setToolTip(i18n.tr("自定义颜色：取色后加入默认颜色"))
        b_add.setStyleSheet(
            "QToolButton{border:1px solid #9e9e9e;border-radius:3px;"
            "background:transparent;font-weight:bold;}")
        b_add.clicked.connect(lambda _=False, f=field: self._pick_custom_color(f))
        top.addWidget(b_add)
        top.addStretch(1)
        v.addLayout(top)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        cells = [(h, n) for n, h in COMMON_COLORS]
        for h in _custom_colors():
            cells.append((h, i18n.tr("自定义颜色")))
        for i, (hexv, tip) in enumerate(cells):
            grid.addWidget(self._color_btn(hexv, field, tip),
                           i // COLOR_COLS, i % COLOR_COLS)
        v.addLayout(grid)
        # 透明度：线条色与填充色都支持（点位色在取色器里已带透明度）
        if field in ("stroke", "fill"):
            v.addWidget(self._alpha_row(field, item))
        return box

    def _alpha_row(self, field, item):
        """透明度行：0% = 完全透明（镂空），100% = 不透明。"""
        cur = QColor(self._current_color(field, item))
        if field == "fill" and not getattr(item, "_fill", ""):
            pct = 0
        else:
            pct = round(cur.alpha() / 255 * 100) if cur.isValid() else 100
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        lb = QLabel(i18n.tr("透明度"))
        h.addWidget(lb)
        sl = _SymbolSlider(Qt.Orientation.Horizontal)
        sl.setRange(0, 100)
        sl.setValue(pct)
        sl.setToolTip(i18n.tr("透明度：0% 完全透明，100% 不透明"))
        pct_lb = QLabel(f"{pct}%")
        pct_lb.setFixedWidth(38)
        pct_lb.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(sl, 1)
        h.addWidget(pct_lb)
        sl.valueChanged.connect(
            lambda v, f=field, l=pct_lb: self._apply_color_alpha(f, v, l))
        self._alpha_sliders[field] = sl
        return row

    @staticmethod
    def _current_color(field, item):
        if field == "pin":
            return getattr(item, "_color", DEFAULT_PIN_COLOR) or DEFAULT_PIN_COLOR
        if field == "fill":
            return getattr(item, "_fill", "") or ""
        return getattr(item, "_stroke", "#212121") or "#212121"

    def _apply_color(self, field, hexv, keep_alpha=False):
        """应用颜色：常用色块 / 自定义色 / 取色器共用。

        keep_alpha=True（点色块换颜色）时保留当前透明度，透明度只由滑条控制；
        取色器本身带透明度通道，按取色结果为准。
        """
        if field == "pin":
            self._apply_pin_color(hexv)
            return
        item = self._prop_item
        if item is None:
            return
        c = QColor(hexv)
        if not c.isValid():
            return
        if keep_alpha:
            old = QColor(self._current_color(field, item))
            if old.isValid() and (field != "fill" or getattr(item, "_fill", "")):
                c.setAlpha(old.alpha())
        if field == "stroke":
            item._stroke = color_to_str(c)
            if isinstance(item, _LineItem):
                item.setPen(QPen(c, 1.6))
            elif isinstance(item, (_RectItem, _EllipseItem)):
                item.setPen(QPen(c, 1.4))
                if not getattr(item, "_fill", ""):
                    item.setBrush(_fill_brush("", item._stroke))
            else:
                item.setBrush(QBrush(c))
        else:
            item._fill = color_to_str(c)
            item.setBrush(QBrush(c))
        self.scene.mark_dirty()
        self._prop_kind = None       # 强制重建颜色行，刷新当前色块
        self._refresh_prop_panel()

    def _apply_color_alpha(self, field, pct, label=None):
        """透明度滑条：只改当前颜色的透明通道（不重建面板，保证拖动顺滑）。"""
        item = self._prop_item
        if item is None:
            return
        try:
            pct = max(0, min(100, int(pct)))
        except (TypeError, ValueError):
            return
        base = self._current_color(field, item)
        c = QColor(base) if base else QColor("#ffffff")
        if not c.isValid():
            c = QColor("#ffffff")
        c.setAlpha(round(pct / 100 * 255))
        col = color_to_str(c)
        if field == "stroke":
            item._stroke = col
            if isinstance(item, _LineItem):
                item.setPen(QPen(c, 1.6))
            elif isinstance(item, (_RectItem, _EllipseItem)):
                item.setPen(QPen(c, 1.4))
            else:
                item.setBrush(QBrush(c))
        elif field == "fill":
            item._fill = col
            item.setBrush(QBrush(c))
        if label is not None:
            label.setText(f"{pct}%")
        btn = self._swatch_btns.get(field)
        if btn is not None:
            btn.setIcon(QIcon(self._swatch_pixmap(col)))
        self.scene.mark_dirty()

    def _pick_custom_color(self, field):
        """取色并把结果加入默认颜色（自定义色跨工程保留）。"""
        item = self._prop_item
        if item is None:
            return
        cur = QColor(self._current_color(field, item) or "#ffffff")
        c = pick_color_alpha(self, color_to_str(cur), "自定义颜色")
        if not c.isValid():
            return
        _add_custom_color(color_to_str(c))
        self._apply_color(field, color_to_str(c))

    def _apply_pin_color(self, hexv):
        item = self._prop_item
        if not isinstance(item, _PinDot):
            return
        c = QColor(hexv)
        if not c.isValid():
            return
        item.set_color(color_to_str(c))
        self.scene.mark_dirty()
        self._prop_kind = None
        self._refresh_prop_panel()

    def _pick_prop_color(self, field):
        """属性面板取色：修改选中图形的线条/填充颜色（立即生效）。"""
        item = self._prop_item
        if item is None:
            return
        cur = QColor(self._current_color(field, item) or "#ffffff")
        c = pick_color_alpha(self, color_to_str(cur), "选择颜色")
        if not c.isValid():
            return
        self._apply_color(field, color_to_str(c))

    def _pick_pin_color(self):
        """属性面板取色：修改选中引脚点位的颜色（编辑器与图纸渲染一致）。"""
        item = self._prop_item
        if not isinstance(item, _PinDot):
            return
        c = pick_color_alpha(self, color_to_str(QColor(item._color)), "选择点位颜色")
        if not c.isValid():
            return
        self._apply_pin_color(color_to_str(c))

    # ---------- 页签管理 ----------
    def _default_pin_symbol(self, pid, label):
        """单点位默认符号：小方块，引脚在顶缘中点。"""
        return {"w": 44, "h": 36,
                "shapes": [{"type": "rect", "x": -22, "y": -18, "w": 44, "h": 36,
                            "stroke": "#212121", "fill": ""}],
                "pins": [{"pin_id": pid, "x": 0, "y": -18, "label": label or str(pid)}]}

    def _auto_symbol_for_connector(self, conn):
        """某插头无自定义符号时，用与画布一致的自动布局生成占位符号。"""
        try:
            from .canvas import compute_pin_layout
            pseudo = {"category": self._device_info.get("category", "other"),
                      "symbol_variant": self._device_info.get("symbol_variant", "auto"),
                      "symbol": None,
                      "connectors": [conn]}
            w, h, pts = compute_pin_layout(pseudo, connector_id=conn.get("id"))
            pins = [{"pin_id": pid, "x": pt.x(), "y": pt.y(), "label": label}
                    for label, _m, pt, pid in pts if pid is not None]
            return {"w": w, "h": h, "shapes": [], "pins": pins}
        except Exception:
            return {"w": self._default_w, "h": self._default_h, "shapes": [], "pins": []}

    def _collect_current(self):
        return self.scene.serialize(self.w_spin.value(), self.h_spin.value())

    def _copyable_items(self):
        return [item for item in self.scene.selectedItems()
                if item.parentItem() is None and isinstance(item, (
                    _RectItem, _EllipseItem, _LineItem, _TextItem, _PixmapItem))]

    def _update_clipboard_buttons(self):
        self.b_copy.setEnabled(bool(self._copyable_items()))
        self.b_paste.setEnabled(self.has_graphics_clipboard())

    @staticmethod
    def has_graphics_clipboard():
        mime = QApplication.clipboard().mimeData()
        return mime is not None and mime.hasFormat(SYMBOL_GRAPHICS_MIME)

    def _copy_graphics(self):
        items = self._copyable_items()
        if not items:
            return
        entries = []
        bounds = QRectF()
        for item in items:
            data = item.to_dict()
            if isinstance(item, _PixmapItem):
                raw = QByteArray()
                buffer = QBuffer(raw)
                buffer.open(QBuffer.OpenModeFlag.WriteOnly)
                if not item._orig_pm.toImage().save(buffer, "PNG"):
                    buffer.close()
                    continue
                buffer.close()
                data["clipboard_png"] = base64.b64encode(bytes(raw)).decode("ascii")
            entries.append({"kind": "label" if isinstance(item, _PinLabelItem) else "shape",
                            "data": data})
            bounds = bounds.united(item.sceneBoundingRect())
        if not entries:
            return
        payload = {"version": 1, "id": uuid.uuid4().hex, "source": self._clipboard_id,
                   "source_tab": self._cur_key,
                   "bounds": [bounds.x(), bounds.y(), bounds.width(), bounds.height()],
                   "items": entries}
        mime = QMimeData()
        mime.setData(SYMBOL_GRAPHICS_MIME, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        QApplication.clipboard().setMimeData(mime)

    def _paste_graphics(self):
        mime = QApplication.clipboard().mimeData()
        if mime is None or not mime.hasFormat(SYMBOL_GRAPHICS_MIME):
            return
        try:
            payload = json.loads(bytes(mime.data(SYMBOL_GRAPHICS_MIME)))
            if payload.get("version") != 1 or not isinstance(payload.get("items"), list):
                return
            bounds = QRectF(*payload["bounds"])
            count = self._paste_count if payload.get("id") == self._last_paste_id else 0
            same_canvas = (payload.get("source") == self._clipboard_id
                           and payload.get("source_tab", self._cur_key) == self._cur_key)
            step = count + int(same_canvas)
            dx = dy = step*SHAPE_GRID*2
            area = self.scene.sceneRect()
            target = bounds.translated(dx, dy)
            if target.width()<area.width():
                dx += max(0, area.left()-target.left())-max(0, target.right()-area.right())
            if target.height()<area.height():
                dy += max(0, area.top()-target.top())-max(0, target.bottom()-area.bottom())
            prepared = []
            for entry in payload["items"]:
                data = dict(entry["data"])
                if data.get("type") not in ("rect", "ellipse", "line", "text", "image", "dxf"):
                    continue
                for key in ("x", "cx", "x1", "x2", "px"):
                    if key in data: data[key] = float(data[key])+dx
                for key in ("y", "cy", "y1", "y2", "py"):
                    if key in data: data[key] = float(data[key])+dy
                if data.get("type") == "image" and data.get("clipboard_png"):
                    from .gallery import record_import_bytes
                    raw = base64.b64decode(data.pop("clipboard_png"), validate=True)
                    if QImage.fromData(raw).isNull():
                        raise ValueError("剪贴板中的图片无法读取。")
                    name = (os.path.splitext(os.path.basename(data.get("path") or "图片"))[0]
                            + ".png")
                    saved, _duplicate = record_import_bytes(name, raw, "图形化点位编辑器 · 复制粘贴")
                    if saved is None:
                        raise OSError("无法保存粘贴的图片，请检查图库目录。")
                    data["path"] = saved["path"]
                if entry.get("kind") == "label":
                    item = _PinLabelItem(data.get("text", ""), data.get("x",0), data.get("y",0),
                                         data.get("stroke") or DEFAULT_SYMBOL_TEXT_COLOR, data.get("size",7.5),
                                         data.get("rotation",0), data.get("scope","pin"),
                                         formatting=data, legacy_anchor=data.get("anchor") != "center")
                else:
                    item = _shape_item_from_dict(data)
                if item is not None:
                    prepared.append(item)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            QMessageBox.warning(self, i18n.tr("粘贴图形"), str(exc))
            return
        if not prepared:
            return
        self._end_history_transaction()
        self.view.cancel_selection_gesture()
        self._switch_tool("select", self._tool_btns[0])
        self._begin_history_transaction()
        try:
            self.scene.clearSelection()
            for item in prepared:
                self.scene.addItem(item)
                if isinstance(item, _PinLabelItem): item._apply_preview()
                item.setSelected(True)
            self.scene.mark_dirty()
        finally:
            self._end_history_transaction()
        self._last_paste_id = payload.get("id")
        self._paste_count = count+1
        self._fit_view()
        self.view.setFocus(Qt.FocusReason.OtherFocusReason)

    def _history_snapshot(self):
        raw = json.dumps(self._collect_current(), ensure_ascii=False,
                         sort_keys=True, separators=(",", ":")).encode("utf-8")
        return zlib.compress(raw, 1)

    def _seed_history(self):
        if self._cur_key is None:
            return
        state = self._history.setdefault(self._cur_key, {"undo": [], "redo": []})
        state["current"] = self._history_snapshot()
        self._update_history_buttons()

    def _record_history(self):
        if self._history_loading or self._history_transaction or self._cur_key is None:
            return
        snapshot = self._history_snapshot()
        state = self._history.setdefault(self._cur_key, {"undo": [], "redo": []})
        previous = state.get("current")
        if previous is not None and previous != snapshot:
            state["undo"].append(previous)
            del state["undo"][:-50]
            state["redo"].clear()
        state["current"] = snapshot
        self._update_history_buttons()

    def _update_history_buttons(self):
        state = self._history.get(self._cur_key, {})
        self.b_undo.setEnabled(bool(state.get("undo")))
        self.b_redo.setEnabled(bool(state.get("redo")))

    def _begin_history_transaction(self):
        if not self._history_loading:
            self._record_history()
            self._history_transaction = True

    def _end_history_transaction(self):
        if self._history_transaction:
            self._history_transaction = False
            self._record_history()

    def _restore_history(self, source, destination):
        self._end_history_transaction()
        state = self._history.get(self._cur_key)
        if not state or not state[source]:
            return
        state[destination].append(state["current"])
        target = state[source].pop()
        self.view.cancel_selection_gesture()
        self._switch_tool("select", self._tool_btns[0])
        self._history_loading = True
        try:
            self._tab_data[self._cur_key] = json.loads(zlib.decompress(target))
            self._load_tab_contents(self._cur_key)
            self.scene._dirty = True
        finally:
            self._history_loading = False
        # 载入时 Qt 的同层图元顺序可能改变，以实际载入状态作为下一次修改的基准。
        state["current"] = self._history_snapshot()
        self._update_history_buttons()

    def _undo(self):
        self._restore_history("undo", "redo")

    def _redo(self):
        self._restore_history("redo", "undo")

    def _load_tab(self, key):
        self._end_history_transaction()
        if key != self._cur_key:
            self._last_paste_id = None
        was_loading = self._history_loading
        self._history_loading = True
        self.view.cancel_selection_gesture()
        try:
            self._load_tab_contents(key)
        finally:
            self._history_loading = was_loading
        if not was_loading:
            self._seed_history()

    def _load_tab_contents(self, key):
        """载入某个插头的独立画布内容。"""
        was_dirty = self.scene._dirty
        self._cur_key = key
        data = self._tab_data.get(key) or {}
        self.scene.load_from(data)
        # 先屏蔽信号再赋宽高：避免 w 生效时 h 还是上一个页签的值，被同步到同组其它点位
        self.w_spin.blockSignals(True)
        self.h_spin.blockSignals(True)
        self.w_spin.setValue(float(data.get("w", self._default_w)))
        self.h_spin.setValue(float(data.get("h", self._default_h)))
        self.w_spin.blockSignals(False)
        self.h_spin.blockSignals(False)
        # 端子点大小随符号载入：同步右侧滑条（不触发重复应用）
        self.pin_r_slider.blockSignals(True)
        self.pin_r_slider.setValue(int(self.scene.pin_radius))
        self.pin_r_value.setText(str(int(self.scene.pin_radius)))
        self.pin_r_slider.blockSignals(False)
        # load_from 会清掉虚线框：按当前尺寸重建
        self.scene.set_frame_size(self.w_spin.value(), self.h_spin.value())
        # 全新符号无说明数据：说明框默认排在虚线框右上方外侧（可自由拖动）
        if not data.get("xref_note") and data.get("xref_note_x") is None:
            self.scene.set_xref_pos(self.w_spin.value() / 2 + 10,
                                    -self.h_spin.value() / 2)
        # 交叉引用说明随当前画布载入（旧数据无该字段时为空）
        self._sync_xref_controls()
        # 柜子/控制器：每个插头一个画布，占位符预览上下文随插头切换
        if self._template_mode and self._multi and key.startswith("conn:"):
            cid = int(key.split(":", 1)[1])
            for c in self._connectors:
                if c.get("id") == cid:
                    self._device_info["plug"] = c.get("model", "")
                    self._device_info["wire_plug"] = c.get("model_wire", "")
                    self._device_info["plug_no"] = c.get("plug_no", "")
                    _cp = c.get("pins", []) or []
                    self._device_info["count"] = len(_cp)
                    self._preview_pin_meta = ("", "", "")
                    if _cp:
                        _fp = _cp[0]
                        self._base_label = str(
                            _fp.get("number") or _fp.get("name") or self._base_label)
                        self._preview_pin_meta = self._pin_meta_of(_fp.get("id"))
                    break
        # 单点位模式：画布上只保留当前引脚的一个热点
        if self._pin_mode and key.startswith("pin:"):
            pid_raw = key.split(":", 1)[1]
            pid = int(pid_raw) if pid_raw.isdigit() else pid_raw
            label = self._pin_label_by_id.get(pid, self._pin_label_by_id.get(pid_raw, str(pid)))
            for it in [i for i in list(self.scene.items()) if isinstance(i, _PinDot)]:
                if it.pin_id != pid:
                    self.scene.removeItem(it)
            if not any(isinstance(i, _PinDot) and i.pin_id == pid for i in self.scene.items()):
                self.scene.addItem(_PinDot(pid, label, 0, -18))
            else:
                # 库内改号后符号快照的 label 是旧值：画布点位编号实时跟随
                for it in self.scene.items():
                    if isinstance(it, _PinDot) and it.pin_id == pid:
                        it.set_label(label)
            self.scene.real_pin_ids = [pid]
            self.scene.real_pin_labels = {pid: label}
            # 占位符预览上下文：引脚序号取当前点位，端子序号取分组（第 1 个端子预览）
            self._base_label = str(label)
            self._preview_pin_meta = self._pin_meta_of(pid)
            if self._device_info.get("category") == "terminal":
                # 端子排说明里的“端子序号”取分组序号，避免预览为空
                _term = str(self._device_info.get("term") or "1")
                self._device_info["term"] = _term
                self._device_info["plug_no"] = _term
            for i in self.scene.items():
                if isinstance(i, _PinLabelItem):
                    i._apply_preview()
            self._sync_pin_list()
            self.scene._dirty = was_dirty
            return
        # 当前插头的真实引脚
        self.scene.real_pin_ids = []
        self.scene.real_pin_labels = {}
        conn = None
        if self._multi and not self._template_mode and key.startswith("conn:"):
            cid = int(key.split(":", 1)[1])
            for c in self._connectors:
                if c.get("id") == cid:
                    conn = c
                    self._device_info["plug"] = c.get("model", "")
                    self._device_info["wire_plug"] = c.get("model_wire", "")
                    self._device_info["plug_no"] = c.get("plug_no", "")
                    self._preview_pin_meta = ("", "", "")
                    for p in c.get("pins", []):
                        pid = p.get("id")
                        if pid is None:
                            continue
                        if not self.scene.real_pin_ids:
                            self._preview_pin_meta = self._pin_meta_of(pid)
                        self.scene.real_pin_ids.append(pid)
                        self.scene.real_pin_labels[pid] = (
                            p.get("number") or p.get("name") or str(pid))
                    break
        # 引脚由插头与引脚定义生成：符号中缺失的真实引脚按自动布局位置补齐
        self._ensure_real_pins(conn)
        # 设备库引脚已增删/改号：用当前数据校正画布（编号实时、缺失补齐、已删移除）
        self._sync_live_pins(conn)
        # 说明文字只按用户配置显示（不再自动补 {pin} 或“名称-插头-针脚”标题），
        # 并按占位符规则刷新预览（与图纸渲染一致）
        for i in self.scene.items():
            if isinstance(i, _PinLabelItem):
                i._apply_preview()
        self._sync_pin_list()
        self.scene._dirty = was_dirty

    def _ensure_real_pins(self, conn, live_pos=None):
        """把插头定义了但画布上还没有的引脚，按自动布局位置补到画布上。"""
        existing = {it.pin_id for it in self.scene.items() if isinstance(it, _PinDot)}
        missing = [rid for rid in self.scene.real_pin_ids if rid not in existing]
        if not missing:
            return
        auto_pos = {}
        if conn is not None:
            try:
                sym = self._auto_symbol_for_connector(conn)
                auto_pos = {p["pin_id"]: (p["x"], p["y"]) for p in sym.get("pins", [])}
            except Exception:
                auto_pos = {}
        # 无自动布局参考时沿符号左缘向下排布
        base_y = -float(self._default_h) / 2 + 10
        for rid in missing:
            pos = (live_pos or {}).get(rid) or auto_pos.get(rid)
            if pos:
                x, y = float(pos[0]), float(pos[1])
            else:
                x, y = (-float(self._default_w) / 2 - 10, base_y)
                base_y += 20
            dot = _PinDot(rid, self.scene.real_pin_labels.get(rid) or str(rid), x, y)
            self.scene.addItem(dot)
        self.scene.mark_dirty()

    def _live_map_for(self, conn):
        """当前页签应对应的“库内最新引脚编号” {pin_id: label}（有序）。"""
        if conn is not None:
            out = {}
            for p in (conn.get("pins") or []):
                pid = p.get("id")
                if pid is None:
                    continue
                out[pid] = str(p.get("number") or p.get("name") or pid)
            return out
        return dict(self._live_pin_labels)

    def _sync_live_pins(self, conn=None):
        """用设备库当前引脚集合校正画布，避免符号快照的旧点位/旧编号残留。

        根因：devices.symbol / connectors.symbol 里的 pins 是保存时的快照
        （含 label），库内新增引脚或改针脚号不会回写快照；编辑器若直接载入
        快照就会一直显示旧图。这里以库内数据为准：改号实时覆盖、缺失补齐、
        已删除的引脚从其画布移除（模板基准点 BASE 等字符串 id 不动）。
        """
        live = self._live_map_for(conn)
        if not live and conn is None and not self._live_pins_known:
            return
        self.scene.real_pin_ids = list(live)
        self.scene.real_pin_labels = dict(live)
        changed = False
        for it in [i for i in list(self.scene.items())
                   if isinstance(i, _PinDot) and isinstance(i.pin_id, int)
                   and i.pin_id not in live]:
            self.scene.removeItem(it)
            changed = True
        for it in self.scene.items():
            if isinstance(it, _PinDot) and it.pin_id in live:
                if str(it.label) != str(live[it.pin_id]):
                    it.set_label(live[it.pin_id])
                    changed = True
        existing = {it.pin_id for it in self.scene.items() if isinstance(it, _PinDot)}
        missing = [pid for pid in live if pid not in existing]
        if missing:
            self._ensure_real_pins(conn, self._live_pin_pos)
            changed = True
        if changed:
            self.scene.mark_dirty()

    # ---------- 单点位模式：顶部插头页签 + 左侧点位书签 ----------
    def _pin_group_list(self):
        """当前设备的插头分组：[(model, [(pin_id, label), ...]), ...]。"""
        return self._pin_groups or [("", list(self._pin_defs))]

    def _current_pin_group(self):
        groups = self._pin_group_list()
        idx = self.tab_bar.currentIndex() if len(groups) > 1 else 0
        if not (0 <= idx < len(groups)):
            idx = 0
        return groups[idx][1]

    def _show_pin_group(self, gi):
        """切换插头分组：重建左侧点位书签，并载入该组第一个点位。"""
        groups = self._pin_group_list()
        if not (0 <= gi < len(groups)):
            gi = 0
        _model, grp = groups[gi]
        # 预览上下文：{plug}=插头型号；端子排的 {term}=自动端子序号（分组标号前缀）
        plug = self._preview_plugs[gi] if gi < len(self._preview_plugs) else {}
        self._device_info["plug"] = plug.get("model", _model or "")
        self._device_info["wire_plug"] = plug.get("model_wire", "")
        self._device_info["plug_no"] = str(plug.get("plug_no") or gi + 1)
        if self._device_info.get("category") == "terminal" or self._variant == "terminal":
            _first = grp[0][1] if grp else ""
            _m = re.match(r"(\d+(?:-\d+)?)", str(_first))
            self._device_info["term"] = _m.group(1) if _m else "1"
            # 端子排的“端子序号”与插头序号同义：预览里统一显示该端子序号
            self._device_info["plug_no"] = self._device_info["term"]
        self._visible_keys = [f"pin:{pid}" for pid, _lb in grp
                              if f"pin:{pid}" in self._tab_data]
        if self.pin_bookmarks is not None:
            self.pin_bookmarks.blockSignals(True)
            self.pin_bookmarks.clear()
            metrics = self.pin_bookmarks.fontMetrics()
            for pid, lb in grp:
                key = f"pin:{pid}"
                if key not in self._tab_data:
                    continue
                text = lb or str(pid)
                li = QListWidgetItem(text)
                li.setSizeHint(QSize(metrics.horizontalAdvance(text) + 16, metrics.height() + 12))
                li.setData(Qt.ItemDataRole.UserRole, key)
                li.setToolTip(i18n.trf("引脚 {pid}：点击编辑该点位图形；双击改标签",
                                       pid=pid))
                self.pin_bookmarks.addItem(li)
            if self._visible_keys:
                self.pin_bookmarks.setCurrentRow(0)
            self.pin_bookmarks.blockSignals(False)
        if self._visible_keys:
            self._load_tab(self._visible_keys[0])

    def _on_pin_bookmark_changed(self, cur, _prev=None):
        if cur is None:
            return
        key = cur.data(Qt.ItemDataRole.UserRole)
        if not key or key == self._cur_key:
            return
        self._stash_current()
        self._load_tab(key)

    def _edit_bookmark_pin(self, item):
        """左侧书签双击：改该引脚的标签。"""
        key = item.data(Qt.ItemDataRole.UserRole) or ""
        if not key.startswith("pin:"):
            return
        raw = key.split(":", 1)[1]
        pid = int(raw) if raw.isdigit() else raw
        self._rename_pin(pid)

    def _stash_current(self):
        """切换时只暂存当前画布。"""
        if self._cur_key is not None:
            self._tab_data[self._cur_key] = self._collect_current()

    def restore_draft(self, selected_key):
        """刷新引脚定义后回到仍然存在的画布，并保留待保存状态。"""
        if selected_key in self._tab_keys and selected_key != self._cur_key:
            if self._pin_mode:
                for group_index, (_model, pins) in enumerate(self._pin_group_list()):
                    keys = [f"pin:{pin_id}" for pin_id, _label in pins]
                    if selected_key in keys:
                        self.tab_bar.setCurrentIndex(group_index)
                        self.pin_bookmarks.setCurrentRow(keys.index(selected_key))
                        break
            elif self._multi:
                self.tab_bar.setCurrentIndex(self._tab_keys.index(selected_key))
        self.scene.mark_dirty()

    def _on_tab_changed(self, idx):
        # 先暂存当前画布，再载入目标插头
        self._stash_current()
        if self._pin_mode:
            # 单点位模式：顶部页签 = 插头分组，切组后载入该组首个点位书签
            self._show_pin_group(idx)
            return
        if 0 <= idx < len(self._tab_keys):
            self._load_tab(self._tab_keys[idx])

    # ---------- 工具切换 ----------
    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            self._copy_graphics()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            self._paste_graphics()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Undo):
            self._undo()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Redo):
            self._redo()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self._on_escape()
            event.accept()
            return
        super().keyPressEvent(event)

    def _on_escape(self):
        """Esc：直线模式先丢弃起点，否则回选择态；不关闭对话框。"""
        if self.view._pin_picker is not None:
            self.view.finish_pin_pick()
            return
        self.view.cancel_selection_gesture()
        if self.scene.mode == "line2" and self.scene._l2_start is not None:
            self.scene._l2_start = None
            self.scene._l2_hover = None
            self.scene.update()
            return
        self._switch_tool("select", self._tool_btns[0])

    def _switch_tool(self, mode, me):
        # 保证 select 永远 checked（点击已 checked 的按钮只是退出其他模式，会回到 select）
        if me is not None and not me.isChecked():
            me.blockSignals(True)
            me.setChecked(True)
            me.blockSignals(False)
        for b in self._tool_btns:
            if b is not me and b.isCheckable():
                b.blockSignals(True)
                b.setChecked(False)
                b.blockSignals(False)
        self.scene.set_mode(mode)

    def _delete_selected(self):
        """删除所选：图形/说明直接删除；引脚序号隐藏；点位图形不可删除。"""
        done = False
        for it in list(self.scene.selectedItems()):
            if isinstance(it, _PinDot):
                # 点位图形由插头/引脚定义生成，不允许删除
                continue
            if isinstance(it, _PinLabelText):
                owner = it.parentItem()
                if isinstance(owner, _PinDot) and owner.show_label:
                    owner.set_show_label(False)
                    done = True
                continue
            self.scene.removeItem(it)
            done = True
        if done:
            self.scene.mark_dirty()
            self._switch_tool("select", self._tool_btns[0])

    def _label_dialog(self, initial="", formatting=None):
        """按符号变体列出可选说明字段。"""
        ph = _LabelDialog.TERMINAL_PLACEHOLDERS \
            if self._device_info.get("category") == "terminal" \
            else _LabelDialog.PLACEHOLDERS
        if self._supports_point_remarks:
            ph = [*ph[:3], ("point_remark", "点位备注（元件列表）"), *ph[3:]]
        pick_pin = not self._pin_mode and self._variant in ("simple", "split")
        dialog = _LabelDialog(self, self._label_preview, True, initial, placeholders=ph,
                              pick_pin=pick_pin, formatting=formatting)
        dialog.pin_pick_requested.connect(lambda field: self._pick_label_pin(dialog, field))
        return dialog

    def _pick_label_pin(self, dialog, field):
        if not any(isinstance(item, _PinDot) and item.pin_id is not None
                   for item in self.scene.items()):
            QMessageBox.information(dialog, i18n.tr("添加说明"),
                                    i18n.tr("当前画布还没有引脚点位。"))
            return
        cursor = dialog.ed_text.cursorPosition()
        selection = (dialog.ed_text.selectionStart(), dialog.ed_text.selectionLength())
        dialog.hide()

        def finish(pin):
            dialog.open()
            dialog.ed_text.setFocus(Qt.FocusReason.OtherFocusReason)
            if selection[0] >= 0:
                dialog.ed_text.setSelection(*selection)
            else:
                dialog.ed_text.setCursorPosition(cursor)
            if pin is not None:
                dialog.ed_text.insert(f"{{{field}:{pin.pin_id}}}")
                if dialog.pin_position is None:
                    dialog.pin_position = pin.scenePos() + QPointF(7, -3)

        self.view.begin_pin_pick(finish, on_close=dialog.reject)

    def _add_label(self):
        self._edit_label()

    def _edit_label(self, item=None):
        initial = item.template_text if item is not None else ""
        if item is None and (self._pin_mode or self._variant not in ("simple", "split")):
            initial = "{pin}"
        dialog = self._label_dialog(initial, item.formatting if item is not None else None)

        def finish(result):
            text = dialog.text().strip()
            if result == QDialog.DialogCode.Accepted and text:
                target = item
                if target is None:
                    pos = dialog.pin_position or self.scene.sceneRect().center()
                    target = _PinLabelItem(text, pos.x(), pos.y())
                    self.scene.addItem(target)
                    target.setSelected(True)
                target.template_text = text
                target.set_formatting(dialog.format_buttons.values())
                target._scope = _label_scope_for(text)
                target._apply_preview()
                self.scene.mark_dirty()
            dialog.deleteLater()

        dialog.finished.connect(finish)
        dialog.open()

    def _populate_unify_targets(self, menu):
        menu.clear()
        current = self.tab_bar.currentIndex()
        for index, (_model, pins) in enumerate(self._pin_group_list()):
            if index != current and any(f"pin:{pid}" in self._tab_data for pid, _label in pins):
                menu.addAction(self.tab_bar.tabText(index), lambda _checked=False, i=index:
                               self._apply_to_group_pins(target_group=i))

    def _apply_to_group_pins(self, scope="plug", *, target_group=None):
        """把当前点位的全部内容应用到当前、指定或全部插头的目标引脚。

        不只同步图形（shapes）与画布尺寸，说明文字（新增/删除）和点位属性
        （位置、颜色、序号偏移、序号显隐）也一起同步；各引脚自己的 pin_id 与引脚名保留，
        否则图上会出现“当前图形改了、说明和删除没改”的不一致。
        """
        if not (self._pin_mode and self._cur_key and self._cur_key.startswith("pin:")):
            return
        groups = self._pin_group_list()
        if target_group is not None:
            targets = groups[target_group][1]
            scope_text = i18n.trf("插头 {plug}", plug=self.tab_bar.tabText(target_group))
        elif scope == "all":
            targets = [pair for _m, grp in groups for pair in grp]
            scope_text = i18n.trf("全部 {n} 个插头", n=len(groups))
        else:
            targets = list(self._current_pin_group())
            scope_text = i18n.tr("当前插头")
        others = [k for k in (f"pin:{pid}" for pid, _lb in targets)
                  if k != self._cur_key and k in self._tab_data]
        if not others:
            QMessageBox.information(self, i18n.tr("统一图形"),
                                    i18n.tr("没有其他点位可统一。"))
            return
        if QMessageBox.question(
                self, i18n.tr("统一图形"),
                i18n.trf("将把当前点位的图形、说明与点位属性覆盖到{scope}的 "
                         "{n} 个引脚。\n此操作会替换这些引脚已有的图形与说明，是否继续？",
                         scope=scope_text, n=len(others)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        cur = self._collect_current()
        self._tab_data[self._cur_key] = cur
        cur_pins = [p for p in (cur.get("pins") or []) if isinstance(p, dict)]
        cur_base = cur_pins[0] if cur_pins else {}
        sync_fields = ("x", "y", "color", "lr_x", "lr_y", "lr_anchor", "show_label")
        for pid, lb in targets:
            key = f"pin:{pid}"
            if key == self._cur_key or key not in self._tab_data:
                continue
            d = dict(self._tab_data.get(key) or {})
            d["shapes"] = json.loads(json.dumps(cur.get("shapes", [])))
            d["w"] = cur.get("w")
            d["h"] = cur.get("h")
            # 虚线框中心也随统一图形同步（坐标是绝对值，原点必须一致）
            d["frame_x"] = cur.get("frame_x", 0.0)
            d["frame_y"] = cur.get("frame_y", 0.0)
            # 说明文字整份同步（包含用户删除后不再存在的说明）
            if "labels" in cur:
                d["labels"] = json.loads(json.dumps(cur.get("labels") or []))
            # 点位属性同步；pin_id / 引脚名保持该引脚自己的值
            pins = [dict(p) for p in (d.get("pins") or []) if isinstance(p, dict)]
            if not pins:
                pins = [{"pin_id": pid, "label": lb}]
            for p in pins:
                p["pin_id"] = pid
                p.setdefault("label", lb)
                for fld in sync_fields:
                    if fld in cur_base:
                        p[fld] = cur_base[fld]
            d["pins"] = pins
            if "pin_radius" in cur:
                d["pin_radius"] = cur["pin_radius"]
            self._tab_data[key] = d
        self.scene.mark_dirty()
        # 统一后把视图重新居中，避免图形偏在画布一角
        self._fit_view()
        if self._embedded:
            self.request_save()

    def _pin_meta_of(self, pid):
        """取某引脚的雷丁、定义和备注，兼容整数和字符串引脚 ID。"""
        meta = self._pin_meta.get(pid) or self._pin_meta.get(str(pid)) or {}
        return tuple(str(meta.get(key) or "") for key in ("definition", "description", "remark"))

    def _label_preview(self, raw):
        """占位符预览：与图纸渲染共用 fill_label_placeholders，保证所见即所得。"""
        from .canvas import fill_label_placeholders, normalize_label_template
        info = self._device_info or {}
        return fill_label_placeholders(normalize_label_template(raw),
                                       pin_label=self._base_label,
                                       part_name=info.get("name", ""),
                                       plug=info.get("plug", ""),
                                       wire_plug=info.get("wire_plug", ""),
                                       plug_no=info.get("plug_no", ""),
                                       term=info.get("term", ""),
                                       part=info.get("part", ""),
                                       element=(info.get("element") or info.get("part")
                                                or info.get("name", "")),
                                       pin_def=self._preview_pin_meta[0],
                                       pin_desc=self._preview_pin_meta[1],
                                       pin_remark=self._preview_pin_meta[2],
                                       point_remark=(i18n.tr("点位备注")
                                                     if self._supports_point_remarks else ""),
                                       point_remark_for=(lambda _pid: i18n.tr("点位备注"))
                                       if self._supports_point_remarks else None,
                                       remark=info.get("remark", ""),
                                       pin_map=self._preview_pin_map(),
                                       pin_meta_for=self._pin_meta_of,
                                       count=info.get("count"),
                                       preserve_pin_label=info.get("category") == "terminal")

    def _preview_pin_map(self):
        """编辑器预览用的 引脚ID → 引脚序号（{pin:引脚ID} 显式引用）。"""
        pmap = dict(self._live_pin_labels or {})
        for pid, lb in (self._pin_label_by_id or {}).items():
            pmap[pid] = lb          # 编辑器里改过名的引脚优先
        for item in self.scene.items():
            if isinstance(item, _PinDot) and item.pin_id is not None:
                pmap[item.pin_id] = item.label
        return pmap

    def _on_preview_plug_changed(self, idx):
        """切换预览插头：模板图形不变（所有插头统一生效），
        只刷新 {plug} / {count} / {pin} 的预览上下文，便于核对各插头效果。"""
        if not (0 <= idx < len(self._preview_plugs)):
            return
        p = self._preview_plugs[idx] or {}
        self._device_info["plug"] = p.get("model", "")
        self._device_info["wire_plug"] = p.get("model_wire", "")
        self._device_info["plug_no"] = p.get("plug_no", "")
        self._device_info["count"] = p.get("count")
        if p.get("label"):
            self._base_label = str(p.get("label"))
        keys = ("pin_def", "pin_desc", "pin_remark")
        if any(key in p for key in keys):
            self._preview_pin_meta = tuple(str(p.get(key) or "") for key in keys)
        for i in self.scene.items():
            if isinstance(i, _PinLabelItem):
                i._apply_preview()

    def _import_graphic(self, path=None):
        """导入图形：按扩展名自动分流图片与 DXF，一个按钮支持多种格式。"""
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, i18n.tr("导入图形"), "",
                i18n.tr("图形文件 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg *.dxf);;"
                        "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg);;"
                        "DXF 线条 (*.dxf);;所有文件 (*.*)"))
        if not path:
            return
        self._switch_tool("select", self._tool_btns[0])
        ext = os.path.splitext(path)[1].lower()
        if ext == ".dxf":
            self._import_dxf_path(path)
        else:
            self._import_image(path)

    def _import_graphic_from_gallery(self):
        self._switch_tool("select", self._tool_btns[0])
        paths = pick_gallery_files(self, multi=False, types=("image", "dxf"),
                                   title="从图库导入图形")
        if not paths:
            return
        if type_of_name(paths[0]) not in ("image", "dxf"):
            QMessageBox.information(
                self, i18n.tr("从图库导入"), i18n.tr("请选择图片或 DXF 类型的图库条目。"))
            return
        self._import_graphic(paths[0])

    def _import_image(self, path):
        def load():
            record_import(path, "图形化点位编辑器 · 导入图形")
            img = QImage(path)
            if not img.isNull():
                return img.convertToFormat(QImage.Format.Format_ARGB32)
            # SVG 等矢量格式：用 QtSvg 渲染成位图（未安装插件时给出提示）
            try:
                from PySide6.QtSvg import QSvgRenderer
                renderer = QSvgRenderer(path)
                if renderer.isValid():
                    img = QImage(320, 240, QImage.Format.Format_ARGB32)
                    img.fill(Qt.GlobalColor.transparent)
                    p = QPainter(img)
                    renderer.render(p)
                    p.end()
                    return img
            except Exception:
                pass
            return QImage()

        pm = QPixmap.fromImage(run_import(self, "导入图形", "正在读取图片…", load))
        if pm.isNull():
            QMessageBox.warning(self, i18n.tr("导入图形"),
                                i18n.tr("无法读取该文件。"))
            return
        # 缩放到合适尺寸：以画布较小的边为基准，保持长宽比
        target_w = self.w_spin.value()
        target_h = self.h_spin.value()
        # 最大一边占画布 70%
        max_side = max(target_w, target_h) * 0.7
        ratio = min(max_side / pm.width(), max_side / pm.height()) if pm.width() and pm.height() else 1
        w = pm.width() * ratio
        h = pm.height() * ratio
        cx = self.scene.sceneRect().center().x() - w / 2
        cy = self.scene.sceneRect().center().y() - h / 2
        it = _PixmapItem(pm, path=path, x=cx, y=cy, w=w, h=h)
        self.scene.addItem(it)
        it.setSelected(True)
        self.scene.mark_dirty()

    def _import_dxf(self, path=None):
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, i18n.tr("导入 DXF"), "",
                i18n.tr("DXF 文件 (*.dxf);;所有文件 (*.*)"))
        if path:
            self._import_dxf_path(path)

    def _import_dxf_path(self, path):
        from .dxf_symbol import read_dxf

        def load():
            record_import(path, "图形化点位编辑器 · 导入 DXF")
            return read_dxf(path)

        try:
            data = run_import(self, "导入 DXF", "正在读取 DXF 图形…", load)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导入 DXF"),
                                i18n.trf("读取失败：{err}", err=exc))
            return
        self._place_dxf(data)

    def _draw_graphic(self):
        from .manual_dxf import edit_drawing
        data = edit_drawing(self)
        if data:
            self._place_dxf(data)

    def _place_dxf(self, data):
        scale = min(self.w_spin.value()*0.7/data["source_w"],
                    self.h_spin.value()*0.7/data["source_h"])
        data.update(w=data["source_w"]*scale, h=data["source_h"]*scale)
        data.update(x=-data["w"]/2, y=-data["h"]/2)
        self.scene.clearSelection()
        item = _DxfItem(data)
        self.scene.addItem(item)
        item.setSelected(True)
        self.scene.mark_dirty()
        self._fit_view()

    # ---------- 引脚列表同步 ----------
    def _sync_pin_list(self):
        self.pin_list.clear()
        dots = [it for it in self.scene.items() if isinstance(it, _PinDot)]
        for it in sorted(dots, key=lambda d: str(d.pin_id)):
            li = QListWidgetItem(f"pin {it.pin_id}: {it.label}  @ "
                                 f"({it.pos().x():.1f}, {it.pos().y():.1f})")
            li.setData(Qt.ItemDataRole.UserRole, it.pin_id)
            self.pin_list.addItem(li)
        # 引脚被拖动时同步刷新量化属性面板
        if hasattr(self, "prop_box"):
            self._refresh_prop_panel()
        # 列表重建后恢复画布当前选中引脚在列表中的高亮
        self._sync_pin_selection()

    def _sync_pin_selection(self, *_):
        """画布选中引脚 → 右侧列表同步选中并滚动可见（与点击列表项双向联动）。"""
        if not hasattr(self, "pin_list"):
            return
        dots = [it for it in self.scene.selectedItems() if isinstance(it, _PinDot)]
        if not dots:
            self.pin_list.clearSelection()
            self.pin_list.setCurrentItem(None)
            return
        if len(dots) != 1:
            return
        pid = dots[0].pin_id
        for i in range(self.pin_list.count()):
            li = self.pin_list.item(i)
            if li.data(Qt.ItemDataRole.UserRole) == pid:
                if self.pin_list.currentItem() is not li:
                    self.pin_list.setCurrentItem(li)
                self.pin_list.scrollToItem(li)
                break

    def _select_pin_from_list(self, item):
        """右侧点位列表只读：单击列表项，在画布上选中对应引脚。"""
        if item is None:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        self.scene.clearSelection()
        for it in self.scene.items():
            if isinstance(it, _PinDot) and it.pin_id == pid:
                it.setSelected(True)
                self.view.ensureVisible(it)
                break

    def _rename_pin(self, pin_id):
        """改某个引脚的标签（单点位模式的左侧书签双击）。"""
        pin_it = None
        for it in self.scene.items():
            if isinstance(it, _PinDot) and it.pin_id == pin_id:
                pin_it = it
                break
        if pin_it is None:
            return
        label, ok = QInputDialog.getText(
            self, i18n.tr("编辑引脚"),
            i18n.trf("pin_id = {pid}\n引脚标签:", pid=pin_id), text=pin_it.label)
        if ok and label.strip():
            lr_x, lr_y = pin_it.label_offset()
            pin_it.label = label.strip()
            pin_it.text_item.setText(pin_it.label)
            pin_it.set_label_offset(lr_x, lr_y)   # 改文字后保持序号位置不变
            self._pin_label_by_id[pin_id] = pin_it.label
            for i in range(self.pin_bookmarks.count()) if self.pin_bookmarks else []:
                li = self.pin_bookmarks.item(i)
                if li.data(Qt.ItemDataRole.UserRole) == f"pin:{pin_id}":
                    li.setText(pin_it.label)
            self.scene.mark_dirty()
            self._sync_pin_list()

    def request_save(self):
        # 至少要有一个引脚（否则 DeviceItem 无法连线）
        pins = [it for it in self.scene.items() if isinstance(it, _PinDot)]
        if not pins:
            # 允许保存，但提醒
            ret = QMessageBox.question(
                self, i18n.tr("确认"),
                i18n.tr("当前符号还没有任何引脚点位。\n\n"
                        "这样创建的元器件在原理图上没有可以连线的针脚。\n是否仍要保存？"))
            if ret != QMessageBox.StandardButton.Yes:
                return
        if self._embedded:
            self.save_requested.emit()
        else:
            self.accept()

    def has_unsaved_changes(self):
        return self.scene._dirty

    def mark_saved(self):
        self.scene._dirty = False

    # ---------- 结果 ----------
    def result_dict(self):
        """返回结构化结果：单点位 → {"pin_symbols": {pin_id: symbol dict}}；
        多插头 → {"connectors": {tab_key: symbol dict}}；单画布 → symbol dict。"""
        self._stash_current()
        if self._template_mode and self._multi:
            # 柜子/控制器：图形（shapes/尺寸）全插头共用，点位与说明按插头分别保存
            base = None
            per = {}
            for k in self._tab_keys:
                d = self._tab_data.get(k) or {}
                if base is None:
                    # frame_x/frame_y = 虚线框中心（shapes/pins/labels 是绝对坐标），
                    # 图纸端 normalize_symbol_origin() 依赖它平移
                    base = {"w": d.get("w", self._default_w),
                            "h": d.get("h", self._default_h),
                            "shapes": d.get("shapes", []),
                            "pins": d.get("pins", []),
                            "labels": d.get("labels", []),
                            "frame_x": d.get("frame_x", 0.0),
                            "frame_y": d.get("frame_y", 0.0),
                            "pin_radius": d.get("pin_radius",
                                                self.scene.pin_radius)}
                    # 交叉引用说明同样随符号保存（字段名与图纸元素一致）
                    for _k in ("xref_note", "xref_note_x", "xref_note_y",
                               "xref_note_hidden"):
                        if d.get(_k) is not None:
                            base[_k] = d.get(_k)
                per[k.split(":", 1)[1]] = {"pins": d.get("pins", []),
                                           "labels": d.get("labels", []),
                                           "xref_note": d.get("xref_note", ""),
                                           "xref_note_x": d.get("xref_note_x"),
                                           "xref_note_y": d.get("xref_note_y"),
                                           "xref_note_hidden": d.get(
                                               "xref_note_hidden", False)}
            return {"pin_template": base, "pin_template_plugs": per}
        if self._pin_mode:
            return {"pin_symbols": {k.split(":", 1)[1]: v
                                    for k, v in self._tab_data.items() if v is not None}}
        if self._multi:
            return {"connectors": {k: self._tab_data.get(k) for k in self._tab_keys}}
        return self._tab_data.get("device") or {"w": self._default_w,
                                                "h": self._default_h,
                                                "shapes": [], "pins": []}

    def result_json(self):
        return json.dumps(self.result_dict(), ensure_ascii=False)


def decode_symbol(text):
    """把 devices.symbol 的 JSON 文本反序列化成 dict，兼容 None / '{}' / 旧格式 / 已解码 dict。"""
    if not text:
        return None
    if isinstance(text, dict):
        return text
    try:
        obj = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    return obj
