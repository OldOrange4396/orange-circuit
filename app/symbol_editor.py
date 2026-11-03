"""图形化符号与点位编辑器。

用户可以在画布上手工绘制元件图形（矩形 / 椭圆 / 直线 / 文字 / 图片），
引脚点位由插头与引脚定义自动生成（可在画布上拖动微调），最后序列化成 JSON
存到 devices.symbol / connectors.symbol 字段。
"""
import json
import math
import os
import re
import uuid

from PySide6.QtCore import QLineF, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QIcon, QImage, QPainter, QPainterPath,
                           QPen, QKeySequence, QPixmap, QShortcut)
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox,
                               QGraphicsEllipseItem, QGraphicsItem,
                               QGraphicsLineItem, QGraphicsPathItem, QGraphicsPixmapItem,
                               QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem,
                               QGraphicsView, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton,
                               QSplitter, QTabBar, QToolBar, QToolButton, QVBoxLayout, QWidget,
                               QColorDialog, QDoubleSpinBox, QComboBox, QSizePolicy, QSlider,
                               QGridLayout, QScrollArea, QFrame)

from .canvas import color_to_str, pick_color_alpha
from . import i18n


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


class _PinLabelText(QGraphicsSimpleTextItem):
    """点位序号文字：可直接拖动调整位置，偏移随符号保存，图纸渲染同步生效。

    偏移语义与图纸一致：lr_x = 文字中心相对点位的横向偏移，
    lr_y = 文字底边相对点位的纵向偏移（默认在圆点上方）。
    """

    def __init__(self, text, parent):
        super().__init__(text, parent)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setToolTip(i18n.tr("序号：拖动可调整位置（相对点位保存，图纸同步生效）"))

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            # 1px 步进：便于把序号拖到精确位置
            value = QPointF(round(value.x()), round(value.y()))
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)


class _PinDot(QGraphicsEllipseItem):
    """引脚热点：一个小圆点 + 序号标签，可拖动、可删除；按插头分色。"""

    RADIUS = 7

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
        self._no_grid_snap = False        # 属性面板精确输入时跳过网格吸附（上下键 ±1 生效）
        self.setPos(x, y)
        self.setZValue(10.0)   # 引脚永远在矩形/椭圆等形状之上，不被遮挡
        self.text_item = _PinLabelText(self.label, self)
        f = QFont()
        f.setPointSizeF(7.5)
        self.text_item.setFont(f)
        self.text_item.setBrush(QBrush(_ink("#37474f")))
        # 默认序号在圆点正上方，位置可在画布上拖动或右侧面板输入数值微调
        self.set_label_offset(0, -self.RADIUS - 2, custom=False)

    def set_radius(self, radius):
        """调整点位圆点半径（符号级设置，图纸渲染同步）。"""
        r = max(2.0, min(20.0, float(radius)))
        if abs(r - self._radius) < 0.01:
            return
        self.prepareGeometryChange()
        self._radius = r
        self.setRect(-r, -r, r * 2, r * 2)
        if not self._label_custom:
            self.set_label_offset(0, -r - 2, custom=False)

    def radius(self):
        return self._radius

    def label_offset(self):
        """返回序号偏移 (lr_x, lr_y)：中心横坐标、底边纵坐标（相对点位）。"""
        r = self.text_item.boundingRect()
        return (round(self.text_item.pos().x() + r.width() / 2.0, 2),
                round(self.text_item.pos().y() + r.height(), 2))

    def set_label_offset(self, lx, ly, custom=True):
        """按中心/底边偏移摆放序号文字（与图纸渲染规则一致）。"""
        self._label_custom = bool(custom)
        r = self.text_item.boundingRect()
        self.text_item.setPos(float(lx) - r.width() / 2.0, float(ly) - r.height())

    def set_show_label(self, show):
        """显示/隐藏引脚序号（图形化编辑器里删除序号即隐藏，图纸同步不显示）。

        重新显示时按引脚名字自动生成文字，保持原序号位置不变。
        """
        self.show_label = bool(show)
        if self.show_label:
            self.text_item.setText(self.label or str(self.pin_id))
            self.text_item.setVisible(True)
        else:
            self.text_item.setVisible(False)
            self.text_item.setSelected(False)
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
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            if self._no_grid_snap:
                # 属性面板精确输入：按实际数值定位（上下键 ±1 不被网格回吸）
                value = QPointF(round(value.x(), 1), round(value.y(), 1))
            else:
                # 网格吸附：引脚位置对齐 10px 网格（=图纸背景网格）
                nx = round(value.x() / PIN_GRID) * PIN_GRID
                ny = round(value.y() / PIN_GRID) * PIN_GRID
                # 最小间距约束：与其他引脚热点距离不足一个网格时保持原位
                for it in self.scene().items():
                    if it is not self and isinstance(it, _PinDot):
                        if math.hypot(it.pos().x() - nx, it.pos().y() - ny) < PIN_MIN_SPACING - 0.1:
                            return self.pos()
                value = QPointF(nx, ny)
            # 防止拖出画布范围
            value = _clamped_pos(self, value)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)

    def to_dict(self):
        lr_x, lr_y = self.label_offset()
        return {"pin_id": self.pin_id, "x": round(self.pos().x(), 2),
                "y": round(self.pos().y(), 2), "label": self.label,
                "color": self._color, "lr_x": lr_x, "lr_y": lr_y,
                "show_label": bool(self.show_label)}


def _rot_dict(item):
    """图形旋转序列化：rotation + 参考点（item pos，QGraphicsItem 旋转中心）。
    无旋转时不写字段，保持旧数据干净。"""
    if abs(item.rotation()) < 0.05:
        return {}
    return {"rotation": round(item.rotation(), 1),
            "px": round(item.pos().x(), 2), "py": round(item.pos().y(), 2)}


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
    def __init__(self, text, x, y, stroke="#212121", size=9):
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

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = QPointF(round(value.x() / SHAPE_GRID) * SHAPE_GRID,
                            round(value.y() / SHAPE_GRID) * SHAPE_GRID)
            value = _clamped_pos(self, value)   # 防止拖出画布范围
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)

    def to_dict(self):
        d = {"type": "text", "text": self._text, "x": round(self.pos().x(), 2),
             "y": round(self.pos().y(), 2), "stroke": self._stroke, "size": self._size}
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

    def __init__(self, preview_text, x, y, stroke="#37474f", size=7.5,
                 rotation=0.0, scope="pin"):
        super().__init__(preview_text or "1", x, y, stroke, size)
        self.template_text = preview_text or "{pin}"
        self._scope = "part" if scope == "part" else "pin"
        self.setRotation(float(rotation or 0))
        self.setToolTip(i18n.tr(
            "说明文字：双击改内容（支持 {name}零部件名称 {element}元件名称 "
            "{plug}插头型号 {pin}引脚序号 {term}端子序号 "
            "{pin_def}引脚定义 {pin_desc}引脚说明；"
            "不含定义时即普通文字）；\n"
            "位置拖动、字号/颜色/角度在右侧面板修改；保存后按占位符适配"))

    def _editor_dialog(self):
        """向上找到承载编辑器的 SymbolEditorDialog（用于复用同一套说明对话框）。"""
        w = self.scene().views()[0].parent() if self.scene() and self.scene().views() else None
        while w is not None and not hasattr(w, "_label_preview"):
            w = w.parent()
        return w

    def _apply_preview(self):
        """向上找到对话框用 _label_preview 替换占位符；找不到则显示原文。"""
        w = self._editor_dialog()
        self.setText(w._label_preview(self.template_text)
                     if w is not None else self.template_text)

    def mouseDoubleClickEvent(self, event):
        editor = self._editor_dialog()
        dlg = editor._label_dialog(self.template_text) if editor is not None \
            else _LabelDialog(None, None, True, self.template_text)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            event.accept()
            return
        text = dlg.text().strip()
        if text:
            self.template_text = text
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
            sp = event.scenePos()
            self.set_size(max(8.0, sp.x() - self.pos().x()),
                          max(8.0, sp.y() - self.pos().y()))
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
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            value = _clamped_pos(self, value)   # 防止拖出画布范围
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            self.scene().mark_dirty()
        return super().itemChange(change, value)

    def to_dict(self):
        r = self.boundingRect()
        d = {"type": "image",
             "path": self._path,
             "x": round(self.pos().x() + r.x(), 2),
             "y": round(self.pos().y() + r.y(), 2),
             "w": round(r.width(), 2),
             "h": round(r.height(), 2)}
        d.update(_rot_dict(self))
        return d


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

    def __init__(self, parent=None):
        super().__init__(parent)
        self._dirty = False
        self.mode = "select"
        self._start = None
        self._cursor_ghost = None
        self.frame_item = None    # 虚线框：符号在图纸上的占位范围（w×h，可整体拖动）
        self._frame_pos = (0.0, 0.0)   # 虚线框中心场景坐标（编辑/保存时持久化）
        # 当前插头的真实引脚（pin_id 列表 + 标签），新增热点优先补未放置的真实引脚
        self.real_pin_ids = []
        self.real_pin_labels = {}
        self.pin_radius = float(_PinDot.RADIUS)   # 端子点大小（半径，可在右侧面板调整）

    def addItem(self, item):
        """新加入的点位统一套用当前符号的端子点大小。"""
        super().addItem(item)
        if isinstance(item, _PinDot):
            item.set_radius(self.pin_radius)

    def mark_dirty(self):
        self._dirty = True
        if self.views():
            # 视图的直接父级可能是 Splitter 等容器，向上找到带 _sync_pin_list 的对话框
            w = self.views()[0].parent()
            while w is not None and not hasattr(w, "_sync_pin_list"):
                w = w.parent()
            if w is not None:
                w._sync_pin_list()

    # ---------- 状态 ----------
    def set_mode(self, mode):
        self.mode = mode
        for v in self.views():
            if mode in ("rect", "ellipse", "line"):
                v.viewport().setCursor(Qt.CursorShape.CrossCursor)
            else:
                v.viewport().unsetCursor()
        self._start = None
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
        elif self.mode == "line":
            self._start = pos
            self._cursor_ghost = _LineItem(pos.x(), pos.y(), pos.x(), pos.y())
            self.addItem(self._cursor_ghost)
        event.accept()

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
            elif isinstance(self._cursor_ghost, _LineItem):
                self._cursor_ghost.setLine(self._start.x(), self._start.y(),
                                           pos.x(), pos.y())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._cursor_ghost is not None:
            # 最小尺寸阈值：单击（未拖动）不生成图形，必须拖出一定尺寸才算数
            too_small = False
            if isinstance(self._cursor_ghost, _RectItem):
                r = self._cursor_ghost.rect()
                too_small = r.width() < 4 and r.height() < 4
            elif isinstance(self._cursor_ghost, _EllipseItem):
                r = self._cursor_ghost.rect()
                too_small = r.width() < 4 and r.height() < 4
            elif isinstance(self._cursor_ghost, _LineItem):
                ln = self._cursor_ghost.line()
                too_small = math.hypot(ln.dx(), ln.dy()) < 4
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
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.set_mode("select")
            event.accept()
            return
        if event.key() == Qt.Key.Key_Delete:
            sel = self.selectedItems()
            if sel:
                done = False
                for it in list(sel):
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
        if not symbol:
            self.pin_radius = float(_PinDot.RADIUS)
            return
        # 兼容旧数据：按原虚线框中心平移，使图元原点 = 虚线框中心
        from .canvas import normalize_symbol_origin
        symbol = normalize_symbol_origin(symbol)
        try:
            self.pin_radius = max(2.0, min(20.0,
                                           float(symbol.get("pin_radius")
                                                 or _PinDot.RADIUS)))
        except (TypeError, ValueError):
            self.pin_radius = float(_PinDot.RADIUS)
        # 先加图形，再加引脚
        for s in symbol.get("shapes", []):
            t = s.get("type")
            if t == "rect":
                it = _RectItem(s["x"], s["y"], s["w"], s["h"],
                               s.get("stroke", "#212121"), s.get("fill", ""))
            elif t == "ellipse":
                it = _EllipseItem(s["cx"], s["cy"], s["rx"], s["ry"],
                                  s.get("stroke", "#212121"), s.get("fill", ""))
            elif t == "line":
                it = _LineItem(s["x1"], s["y1"], s["x2"], s["y2"], s.get("stroke", "#212121"))
            elif t == "text":
                it = _TextItem(s["text"], s["x"], s["y"], s.get("stroke", "#212121"),
                               s.get("size", 9))
            elif t == "image":
                path = s.get("path", "")
                pm = _alpha_pixmap(path) if path else QPixmap()
                if pm.isNull():
                    QMessageBox.warning(
                        None, i18n.tr("图片丢失"),
                        i18n.trf("载入符号时找不到图片文件：\n{path}\n"
                                 "（该图形项将被跳过）", path=path))
                    continue
                it = _PixmapItem(pm, path=path,
                                 x=s.get("x", 0), y=s.get("y", 0),
                                 w=s.get("w"), h=s.get("h"))
            else:
                continue
            rot = float(s.get("rotation", 0) or 0)
            it.setRotation(rot)
            # 旋转图形恢复参考点：item pos = (px,py)，局部坐标反向平移保持绝对位置不变
            if abs(rot) >= 0.05 and (s.get("px") or s.get("py")):
                px, py = float(s.get("px") or 0), float(s.get("py") or 0)
                if isinstance(it, (_RectItem, _EllipseItem)):
                    it.setRect(it.rect().translated(-px, -py))
                elif isinstance(it, _LineItem):
                    it.setLine(it.line().translated(-px, -py))
                it.setPos(px, py)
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
                it.set_label_offset(0.0 if lr_x is None else float(lr_x),
                                    -9.0 if lr_y is None else float(lr_y))
            if p.get("show_label") is False:
                it.set_show_label(False)      # 序号已在编辑器里删除（隐藏）
            self.addItem(it)
        # 说明文字（模板点位编辑）：含 rotation/scope，text 为模板原文（可含占位符）
        # 旧版默认标题 "{name}·{plug}" 自动升级为 "{name}-{plug}-{pin}"
        from .canvas import normalize_label_template
        for l in symbol.get("labels") or []:
            it = _PinLabelItem(normalize_label_template(l.get("preview", "") or l.get("text", "{pin}")),
                               l.get("x", 0), l.get("y", 0),
                               l.get("stroke", "#37474f"), l.get("size", 7.5),
                               l.get("rotation", 0), l.get("scope", "pin"))
            self.addItem(it)


class _SymbolView(QGraphicsView):
    def __init__(self, scene):
        super().__init__(scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 画布底色跟随程序底色（与图纸一致的深色 / 白色）
        from .canvas import DARK_CANVAS
        self.setBackgroundBrush(QBrush(QColor("#232323" if DARK_CANVAS else "#ffffff")))
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        # 全视口重绘：避免拖动图形时旧像素残留（残影）
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self._panning = False
        self._pan_start = QPointF()

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        # 缩放范围限制：过度缩小会导致拖动一点就在画布上移动很大范围
        # （下限 0.5：拖动手感最多偏快 2 倍，且配合 5px 网格吸附保持可控）
        cur = self.transform().m11()
        if (factor > 1 and cur >= 8.0) or (factor < 1 and cur <= 0.5):
            event.accept()
            return
        self.scale(factor, factor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton or \
                (event.button() == Qt.MouseButton.RightButton
                 and self.scene().mode == "select"):
            self._panning = True
            self._pan_start = event.position()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._panning:
            delta = event.position() - self._pan_start
            self._pan_start = event.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._panning:
            self._panning = False
            self.viewport().unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)


def _editor_icon(kind):
    """图形化点位编辑器工具栏图标（18×18 矢量绘制，风格与主工具栏一致）。"""
    pm = QPixmap(18, 18)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    col = _ink("#37474f")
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
    elif kind == "line":
        p.drawLine(QPointF(3.6, 14.4), QPointF(14.4, 3.6))
        p.setBrush(QBrush(col))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(3.6, 14.4), 1.7, 1.7)
        p.drawEllipse(QPointF(14.4, 3.6), 1.7, 1.7)
    elif kind == "label":
        # 说明：字母 A（Add label），比气泡更直观
        f = QFont()
        f.setPointSizeF(11.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QPen(col, 1.4))
        p.drawText(QRectF(1, 0, 16, 18), Qt.AlignmentFlag.AlignCenter, "A")
    elif kind == "number":
        # 序号：红色点位圆点 + “1”
        p.setPen(QPen(_ink("#212121"), 1.0))
        p.setBrush(QBrush(_ink(DEFAULT_PIN_COLOR)))
        p.drawEllipse(QPointF(5.6, 6.2), 3.4, 3.4)
        f = QFont()
        f.setPointSizeF(7)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QPen(col))
        p.drawText(QRectF(8.5, 4.5, 8, 11),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "1")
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
        p.drawRect(QRectF(1.5, 1.5, 5.5, 4.5))
        p.drawLine(QPointF(9.0, 3.75), QPointF(15.2, 3.75))
        p.drawLine(QPointF(12.6, 1.6), QPointF(15.2, 3.75))
        p.drawLine(QPointF(12.6, 5.9), QPointF(15.2, 3.75))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(col))
        for x in (3.0, 9.0, 15.0):
            p.drawEllipse(QPointF(x, 13.0), 1.6, 1.6)
    p.end()
    return QIcon(pm)


class _LabelDialog(QDialog):
    """说明文字输入框：占位符按钮 + 实时预览（不引用定义时就是普通文字）。"""

    PLACEHOLDERS = [("name", "零部件名称（设备库）"), ("element", "元件名称（元件列表）"),
                    ("plug", "零件端插头型号"),
                    ("wire_plug", "线束端插头型号"), ("plug_no", "插头序号"),
                    ("pin", "引脚序号"), ("term", "端子序号"),
                    ("pin_def", "引脚定义（设备库）"), ("pin_desc", "引脚说明（设备库）")]
    # 端子排：没有插头型号 / 线束端型号，说明里只用端子序号与引脚序号
    TERMINAL_PLACEHOLDERS = [("name", "零部件名称（设备库）"),
                             ("element", "元件名称（元件列表）"),
                             ("term", "端子序号"), ("pin", "引脚序号"),
                             ("pin_def", "引脚定义（设备库）"),
                             ("pin_desc", "引脚说明（设备库）")]

    def __init__(self, parent, preview, allow_placeholders=True, initial="",
                 placeholders=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr("添加说明"))
        self.setMinimumWidth(420)
        self._preview = preview
        self._placeholders = list(placeholders or self.PLACEHOLDERS)
        v = QVBoxLayout(self)
        self.ed_text = QLineEdit(initial)
        self.ed_text.setPlaceholderText(
            i18n.tr("输入文字；或点下面的定义插入占位符"))
        v.addWidget(self.ed_text)
        if allow_placeholders:
            hint = QLabel(i18n.tr("可引用的定义（插入后在图纸上按对应含义替换）："))
            hint.setStyleSheet("color:#757575;")
            v.addWidget(hint)
            grid = QGridLayout()
            for i, (key, cn) in enumerate(self._placeholders):
                b = QPushButton(f"{i18n.tr(cn)}  {{{key}}}")
                b.setAutoDefault(False)
                b.clicked.connect(lambda _=False, k=key: self._insert(k))
                grid.addWidget(b, i // 2, i % 2)
            v.addLayout(grid)
        self.lbl_preview = QLabel("")
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setStyleSheet("color:#1565c0;")
        v.addWidget(self.lbl_preview)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)
        self.ed_text.textChanged.connect(self._refresh_preview)
        self._refresh_preview()

    def _insert(self, key):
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

    def text(self):
        return self.ed_text.text()


class SymbolEditorDialog(QDialog):
    """图形化符号与点位编辑器（用于设备库中的每个型号）。

    多插头设备：每个插头一张独立画布（页签切换），保存到 connector 级符号；
    无插头设备：单画布，保存到 device 级符号。
    """

    def __init__(self, symbol_json=None, default_w=140, default_h=90, parent=None,
                 connectors=None, connector_symbols=None, device_info=None,
                 pins=None, pin_symbols=None, template_mode=False, base_label="",
                 pin_groups=None, pin_group_label="插头（上下层）:", pin_meta=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr("图形化符号与点位编辑器"))
        self.resize(1100, 700)

        # 多插头模式：每个插头独立画布
        self._connectors = list(connectors or [])
        self._connector_symbols = dict(connector_symbols or {})
        self._device_info = dict(device_info or {})
        # 编辑器形态只由符号变体决定（元件类型仅用于设备库分类）
        from .db import resolve_variant
        self._variant = resolve_variant(
            self._device_info.get("category", "other"),
            self._device_info.get("symbol_variant", "auto"))
        self._multi = bool(self._connectors)
        # 单点位模式（控制器/电控柜等引脚级零部件）：每个引脚独立画布，输出单点位图形
        self._pin_mode = bool(pins)
        self._pin_defs = [(pid, label) for pid, label in (pins or [])]
        self._pin_symbols = dict(pin_symbols or {})
        # 端子排：按插头分组（上下层只是插头选项），每组内每个引脚仍是独立画布
        self._pin_groups = [(str(m or ""), [(pid, lb) for pid, lb in grp])
                            for m, grp in (pin_groups or [])]
        self._pin_group_label = pin_group_label or "插头（上下层）:"
        self._visible_keys = []
        self._pin_label_by_id = dict(self._pin_defs)
        # 引脚定义/说明（设备库“插头与引脚”页）：{pin_id: {"definition","description"}}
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
        # 同一插头（插头分组）内所有点位共用同一虚线框：柜子/控制器的插头是
        # 一个整体图形，各针脚只是框内的不同点位。若每个点位分别存一套框尺寸，
        # 编辑器里各点位书签的框大小就会不同，图纸只放其中一个点位时也对不上。
        # 端子排每个引脚是独立端子、各自一套图形，不做统一。
        self._plug_shared_frame = bool(self._pin_mode) and not (
            self._variant == "terminal"
            or self._device_info.get("category") == "terminal")

        self.scene = _SymbolScene(self)
        self.view = _SymbolView(self.scene)
        self.view.setSceneRect(-400, -300, 800, 600)
        self.scene.setSceneRect(-400, -300, 800, 600)
        # Grid 由 scene 统一画（GRID=5px），QGraphicsView 本身没有 setGridSize 运行时方法

        self._tool = QToolBar()
        self._tool.setMovable(False)

        def _tool_btn(kind, tip, checkable=False):
            """工具栏图标按钮：添加内容/旋转等统一用图标，说明放在悬停提示里。"""
            b = QToolButton()
            b.setIcon(_editor_icon(kind))
            b.setIconSize(QSize(18, 18))
            b.setFixedSize(30, 28)
            b.setAutoRaise(True)
            b.setToolTip(tip)
            b.setCheckable(checkable)
            return b

        b_select = _tool_btn("select", i18n.tr("选择（Esc）"), True)
        b_select.setChecked(True)
        b_select.clicked.connect(lambda: self._switch_tool("select", b_select))

        b_rect = _tool_btn("rect", i18n.tr("矩形：在画布拖出方框"), True)
        b_rect.clicked.connect(lambda: self._switch_tool("rect", b_rect))

        b_ellipse = _tool_btn("ellipse", i18n.tr("椭圆：在画布拖出椭圆"), True)
        b_ellipse.clicked.connect(lambda: self._switch_tool("ellipse", b_ellipse))

        b_line = _tool_btn("line", i18n.tr("直线：在画布拖出直线"), True)
        b_line.clicked.connect(lambda: self._switch_tool("line", b_line))

        # 说明：普通文字 + 可选占位符定义（按设备类型给出可用的占位符）
        b_label = _tool_btn(
            "label", i18n.tr(
                "说明：文字/说明（可引用定义：{name}零部件名称 {element}元件名称 "
                "{plug}零件端插头型号 "
                "{wire_plug}线束端插头型号 {plug_no}插头序号 {pin}引脚序号 "
                "{term}端子序号；端子排只提供端子序号与引脚序号）\n"
                "不含定义时就是普通文字"))
        b_label.clicked.connect(self._add_label)

        # 序号：把选中引脚的序号加回来（按引脚名字自动生成；删除序号即隐藏）
        b_number = _tool_btn(
            "number", i18n.tr("序号：显示选中引脚的序号（按引脚名字自动生成）"))
        b_number.clicked.connect(self._add_pin_number)

        # 导入图形：与其它绘图工具同一排的图标按钮，支持多种格式
        b_import = _tool_btn(
            "png", i18n.tr("导入图形：支持 PNG/JPG/BMP/GIF/WEBP/SVG 图片与 DXF 线条"))
        b_import.clicked.connect(self._import_graphic)

        b_rot = _tool_btn("rotate", i18n.tr("旋转 90°：把选中的图形/说明绕自身中心旋转"))
        b_rot.clicked.connect(self._rotate_selected)

        # 统一图形：仅单点位模式（每个引脚一张画布）可用；可选统一当前插头或全部插头
        b_apply = None
        if self._pin_mode:
            b_apply = _tool_btn(
                "apply", i18n.tr("统一图形：可统一当前插头或全部插头"))
            # 带下拉菜单的按钮需要更宽的点击区，否则右侧小三角会压到图标上
            b_apply.setFixedSize(46, 28)
            b_apply.setIconSize(QSize(17, 17))
            apply_menu = QMenu(b_apply)
            apply_menu.addAction(i18n.tr("统一当前插头"),
                                 lambda: self._apply_to_group_pins("plug"))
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
        self._tool_btns = [b_select, b_rect, b_ellipse, b_line, b_label, b_number,
                           b_import, b_rot]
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

        # Esc：无论焦点在画布、输入框还是按钮上，都只回到选择模式，不关闭窗口
        self._esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._esc_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._esc_shortcut.activated.connect(
            lambda: self._switch_tool("select", self._tool_btns[0]))

        # 右侧面板：量化属性 + 引脚列表 + 画布尺寸
        # 量化属性面板：选中矩形/椭圆/直线/文字/图片/引脚后可直接输入数值修正
        self.prop_box = QGroupBox(i18n.tr("图形属性"))
        self.prop_form = QFormLayout(self.prop_box)
        self.prop_form.setContentsMargins(10, 10, 10, 10)
        self.prop_form.setHorizontalSpacing(10)
        self.prop_form.setVerticalSpacing(8)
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
        self.pin_list.itemDoubleClicked.connect(self._edit_pin)
        self.pin_list_label = QLabel(i18n.tr(
            "引脚点位（由插头引脚生成，画布上可拖动，双击改标签）:"))

        self.w_spin = QDoubleSpinBox()
        self.w_spin.setRange(20, 800)
        self.w_spin.setSingleStep(5)
        self.w_spin.setValue(default_w)
        self.w_spin.setFixedWidth(78)

        self.h_spin = QDoubleSpinBox()
        self.h_spin.setRange(20, 800)
        self.h_spin.setSingleStep(5)
        self.h_spin.setValue(default_h)
        self.h_spin.setFixedWidth(78)
        # 虚线框（符号占位范围）大小随输入实时更新
        self.w_spin.valueChanged.connect(self._on_frame_size_changed)
        self.h_spin.valueChanged.connect(self._on_frame_size_changed)

        # 端子点大小：点位圆点半径，符号保存后图纸渲染同步
        self.pin_r_spin = QDoubleSpinBox()
        self.pin_r_spin.setRange(2, 20)
        self.pin_r_spin.setDecimals(0)
        self.pin_r_spin.setSingleStep(1)
        self.pin_r_spin.setToolTip(i18n.tr("端子点大小：画布上点位圆点的半径（图纸渲染同步）"))
        self.pin_r_spin.setValue(self.scene.pin_radius)
        self.pin_r_spin.valueChanged.connect(self._on_pin_radius_changed)

        right = QWidget()
        right.setObjectName("propPanel")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(12, 10, 12, 12)    # 与画布一样留出边距，控件不再贴边
        rv.setSpacing(10)
        rv.addWidget(self.prop_box)
        # 尺寸设置并入同一分组，避免零散两行散落在属性面板下方
        box_size = QGroupBox(i18n.tr("符号尺寸"))
        sform = QFormLayout(box_size)
        sform.setContentsMargins(10, 10, 10, 10)
        sform.setHorizontalSpacing(10)
        sform.setVerticalSpacing(8)
        size_row = QWidget()
        srow = QHBoxLayout(size_row)
        srow.setContentsMargins(0, 0, 0, 0)
        srow.setSpacing(6)
        srow.addWidget(self.w_spin)
        srow.addWidget(QLabel("×"))
        srow.addWidget(self.h_spin)
        srow.addStretch(1)
        sform.addRow(i18n.tr("虚线框大小:"), size_row)
        sform.addRow(i18n.tr("端子点大小:"), self.pin_r_spin)
        rv.addWidget(box_size)
        # 预览插头：柜子/端子排等模板点位下，同一模板对全部插头点位统一生效；
        # 切换这里只是改变 {plug}/{count} 与 {pin} 的预览上下文，便于核对各插头效果
        if self._template_mode and len(self._preview_plugs) > 1:
            box_prev = QGroupBox(i18n.tr("模板预览"))
            pform = QFormLayout(box_prev)
            pform.setContentsMargins(10, 10, 10, 10)
            self.preview_combo = QComboBox()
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
        # 深色皮肤下画布是深色，右侧面板同步用深色底，避免“半黑半白”
        from .canvas import DARK_CANVAS
        panel_bg = "#2b2b2b" if DARK_CANVAS else "#f7f8fa"
        panel_fg = "#e6e6e6" if DARK_CANVAS else "#1f2a37"
        right.setStyleSheet(
            f"QWidget#propPanel{{background:{panel_bg};}}"
            f"QWidget#propPanel QLabel{{color:{panel_fg};background:transparent;}}")

        # 单点位模式：点位（引脚）在编辑器左侧像书签一样从上到下排列，
        # 点击书签切换当前编辑的点位；插头分组在上方用页签切换
        self.pin_bookmarks = None
        if self._pin_mode:
            self.pin_bookmarks = QListWidget()
            self.pin_bookmarks.setMaximumWidth(150)
            self.pin_bookmarks.setToolTip(
                i18n.tr("点位书签：点击切换引脚；双击改标签"))
            from . import canvas as _canvas
            if _canvas.DARK_CANVAS:
                self.pin_bookmarks.setStyleSheet(
                    "QListWidget{border:1px solid #4a4a4a;border-radius:4px;"
                    "background:#232323;color:#e0e0e0;}"
                    "QListWidget::item{padding:6px 6px;border-bottom:1px solid #3a3a3a;}"
                    "QListWidget::item:selected{background:#4a2a2a;color:#ff8a80;"
                    "border-left:3px solid #d32f2f;}")
            else:
                self.pin_bookmarks.setStyleSheet(
                    "QListWidget{border:1px solid #c8c8c8;border-radius:4px;background:#fafafa;}"
                    "QListWidget::item{padding:6px 6px;border-bottom:1px solid #e0e0e0;}"
                    "QListWidget::item:selected{background:#ffe0e0;color:#b71c1c;"
                    "border-left:3px solid #d32f2f;}")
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

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)

        # 插头页签：每个插头一张独立画布
        self.tab_bar = QTabBar()
        self.tab_bar.currentChanged.connect(self._on_tab_changed)

        root = QVBoxLayout(self)
        root.addWidget(self._tool)
        if self._multi or self._pin_mode:
            root.addWidget(self.tab_bar)
        root.addWidget(splitter, 1)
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
                for m, grp in groups:
                    self.tab_bar.addTab(i18n.trf(
                        "{model}（{count} 针）",
                        model=m or i18n.tr("（未命名插头）"), count=len(grp)))
                self.tab_bar.blockSignals(False)
            else:
                self.tab_bar.setVisible(False)
        elif self._multi:
            self.tab_bar.blockSignals(True)
            for i, c in enumerate(self._connectors):
                key = f"conn:{c.get('id')}"
                model = c.get("model") or str(i + 1)
                self._tab_keys.append(key)
                self.tab_bar.addTab(model)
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
        if self._pin_mode:
            self._show_pin_group(0)
        else:
            self._load_tab(self._tab_keys[0])
        self._sync_pin_list()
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
        """虚线框大小输入变化 → 立即更新画布中的虚线框（同插头点位同步）。"""
        self.scene.set_frame_size(self.w_spin.value(), self.h_spin.value())
        self._sync_plug_cell()

    def _on_pin_radius_changed(self, value):
        """端子点大小变化 → 画布上所有点位圆点同步缩放（保存后图纸一致）。"""
        self.scene.pin_radius = float(value)
        for it in self.scene.items():
            if isinstance(it, _PinDot):
                it.set_radius(value)
        self.scene.mark_dirty()
        self._sync_plug_cell()

    def _on_frame_resized(self, w, h):
        """虚线框手柄拖拽结束：同步右侧宽高输入框并重建虚线框（同插头点位同步）。"""
        self.w_spin.blockSignals(True)
        self.h_spin.blockSignals(True)
        self.w_spin.setValue(w)
        self.h_spin.setValue(h)
        self.w_spin.blockSignals(False)
        self.h_spin.blockSignals(False)
        self.scene.set_frame_size(w, h)
        self._sync_plug_cell()

    def _rotate_selected(self):
        """选中图形绕各自包围盒中心旋转 90°。

        只改 rotation 与 pos（内部几何不动），序列化/恢复（_rot_dict + px,py）
        与图纸渲染（_paint_symbol_shapes 的 rotation/px/py）完全一致。
        """
        for it in self.scene.selectedItems():
            if isinstance(it, (_PinDot, _PinLabelText)):
                continue   # 点位序号是文字，只调位置不旋转
            c = it.boundingRect().center()
            before = it.mapToScene(c)
            it.setRotation((it.rotation() + 90.0) % 360.0)
            after = it.mapToScene(c)
            it.setPos(it.pos() + before - after)
        self.scene.mark_dirty()
        self._refresh_prop_panel()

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
            r = item.boundingRect()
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
        if kind == "rect":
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
                p = item.pos()
                item.setPos(value if field == "x" else p.x(),
                            value if field == "y" else p.y())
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
                # 序号位置：按 1px 步进微调，不改点位本身位置
                lr_x, lr_y = item.label_offset()
                if field == "lr_x":
                    lr_x = round(value)
                else:
                    lr_y = round(value)
                item.set_label_offset(lr_x, lr_y)
            else:
                # 属性面板精确输入：不再按网格回吸，保证上下键每次 ±1 真正生效
                p = item.pos()
                item._no_grid_snap = True
                try:
                    item.setPos(float(value) if field == "x" else p.x(),
                                float(value) if field == "y" else p.y())
                finally:
                    item._no_grid_snap = False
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
                names = {"rect": "矩形", "ellipse": "椭圆", "line": "直线",
                         "text": "文字", "image": "图片", "pin": "引脚"}
                self.prop_form.addRow(QLabel(i18n.trf(
                    "类型：{kind}", kind=i18n.tr(names[kind]))))
                for fkey, flabel in fields:
                    sp = QDoubleSpinBox()
                    sp.setRange(-2000, 2000)
                    sp.setDecimals(1)
                    sp.setSingleStep(1.0)
                    sp.valueChanged.connect(
                        lambda val, k=kind, f=fkey: self._apply_prop(k, f, val))
                    # 数字右侧滑条：拖动即可调节（位置/尺寸/角度/字号）
                    sl = QSlider(Qt.Orientation.Horizontal)
                    lo, hi = self._prop_slider_range(kind, fkey)
                    sl.setRange(lo, hi)
                    sl.setToolTip(i18n.tr("拖动滑条调节数值"))
                    sl.valueChanged.connect(lambda val, s=sp: s.setValue(float(val)))
                    sp.valueChanged.connect(
                        lambda val, s=sl: self._sync_slider(s, val))
                    self._prop_spins[fkey] = sp
                    self._prop_sliders[fkey] = sl
                    holder = QWidget()
                    h = QHBoxLayout(holder)
                    h.setContentsMargins(0, 0, 0, 0)
                    sp.setFixedWidth(78)
                    h.addWidget(sp)
                    h.addWidget(sl, 1)
                    self.prop_form.addRow(i18n.tr(flabel), holder)
                # 颜色编辑：整行宽度放色块（标题行 + 色块网格），不再挤在半栏里
                if kind in ("rect", "ellipse", "line", "text"):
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
            vals = self._prop_values(item, kind)
            if "rotation" in self._prop_spins:
                vals["rotation"] = item.rotation()
            for fkey, _flabel in fields:
                if fkey in self._prop_spins and fkey in vals:
                    val = float(vals[fkey])
                    self._prop_spins[fkey].setValue(val)
                    if fkey in self._prop_sliders:
                        self._sync_slider(self._prop_sliders[fkey], val)
        self._prop_loading = False

    @staticmethod
    def _sync_slider(slider, value):
        """数字 → 滑条：屏蔽信号，避免反向触发写回。"""
        slider.blockSignals(True)
        slider.setValue(int(round(float(value))))
        slider.blockSignals(False)

    @staticmethod
    def _prop_slider_range(kind, fkey):
        """属性面板滑条范围：位置 ±600、尺寸 1..400、字号 1..60、角度 0..360。"""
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
        sl = QSlider(Qt.Orientation.Horizontal)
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

    def _group_of_pin(self, pid):
        """返回该引脚所属插头分组：[(pin_id, label), ...]；找不到返回 None。"""
        for _m, grp in self._pin_group_list():
            for p, _lb in grp:
                if p == pid:
                    return grp
        return None

    def _plug_cell_of(self, grp):
        """同一插头的共用“单元”：{"w","h","shapes","pin"}；组内无数据时返回 None。

        与端子排一致：同一插头的每个点位在图纸上都是一个外形完全相同的小单元，
        只有引脚号不同。判定规则与图纸渲染共用 unified_pin_cell，保证所见即所得。
        """
        from .canvas import unified_pin_cell
        cell = unified_pin_cell(self._tab_data_to_symbols(grp),
                                [pid for pid, _lb in grp or []],
                                self._default_w, self._default_h)
        if not cell:
            return None
        w, h, shapes, pin = cell
        rep = None
        for pid, _lb in grp or []:
            rep = self._tab_data.get(f"pin:{pid}")
            if isinstance(rep, dict):
                break
        return {"w": w, "h": h, "shapes": shapes, "pin": pin,
                "pin_radius": (rep or {}).get("pin_radius")}

    def _tab_data_to_symbols(self, grp):
        """把各点位的 _tab_data 按 pin_id 映射成 {pin_id: symbol}。"""
        return {pid: self._tab_data.get(f"pin:{pid}") for pid, _lb in grp or []}

    _PIN_SHARED_FIELDS = ("x", "y", "color", "lr_x", "lr_y", "show_label")

    def _apply_plug_cell(self, pid, cell):
        """把共用单元写到该插头的某个点位（保留它自己的 pin_id 与引脚号）。"""
        if not cell:
            return
        d = self._tab_data.get(f"pin:{pid}")
        if not isinstance(d, dict):
            return
        d["w"], d["h"] = cell["w"], cell["h"]
        d["shapes"] = [dict(s) for s in cell["shapes"]]
        d["frame_x"] = d["frame_y"] = 0.0
        if cell.get("pin_radius") is not None:
            d["pin_radius"] = float(cell["pin_radius"])
        pins = [p for p in (d.get("pins") or []) if isinstance(p, dict)]
        own = next((p for p in pins if p.get("pin_id") == pid), None)
        if own is None:
            own = {"pin_id": pid, "label": ""
                   } if not pins else dict(pins[0])
            own["pin_id"] = pid
            pins = [own]
        for fld in self._PIN_SHARED_FIELDS:
            if fld in cell.get("pin", {}):
                own[fld] = cell["pin"][fld]
        d["pins"] = pins

    def _cell_from_current(self):
        """按当前画布取共用单元（当前点位就是本插头的标准单元）。"""
        cur = self._collect_current()
        pins = [p for p in (cur.get("pins") or []) if isinstance(p, dict)]
        return {"w": float(cur.get("w") or self.w_spin.value()),
                "h": float(cur.get("h") or self.h_spin.value()),
                "shapes": [dict(s) for s in (cur.get("shapes") or [])],
                "pin": dict(pins[0]) if pins else {},
                "pin_radius": float(cur.get("pin_radius") or self.scene.pin_radius)}

    def _sync_plug_cell(self, cell=None):
        """把当前点位的图形、说明与点位位置同步到同一插头其它点位。

        编辑器每个针脚一张画布、只画一个点位（与端子排一致）；若各针脚各自保存
        不同的框尺寸/点位位置，图纸上同一插头就会出现大小不一的框和错位的点，
        所以整插头只保留一套单元：任一书签的编辑结果对整个插头生效。
        """
        if not self._plug_shared_frame or not self._cur_key:
            return
        key = str(self._cur_key)
        if not key.startswith("pin:"):
            return
        raw = key.split(":", 1)[1]
        pid = int(raw) if raw.isdigit() else raw
        grp = self._group_of_pin(pid)
        if not grp:
            return
        cell = cell or self._cell_from_current()
        for p, _lb in grp:
            if p == pid:
                self._tab_data[f"pin:{p}"] = self._collect_current()
            self._apply_plug_cell(p, cell)

    def _load_tab(self, key):
        """载入某个插头的独立画布内容。"""
        self._cur_key = key
        data = self._tab_data.get(key) or {}
        if self._plug_shared_frame and key.startswith("pin:"):
            # 同一插头整组只保留一套“单元”（框尺寸/图形/点位位置）：
            # 任何点位书签都显示与图纸完全相同的图形和一个点位
            raw_pid = key.split(":", 1)[1]
            pid_v = int(raw_pid) if raw_pid.isdigit() else raw_pid
            cell = self._plug_cell_of(self._group_of_pin(pid_v) or [])
            if cell:
                self._tab_data[key] = dict(data)
                self._apply_plug_cell(pid_v, cell)
                data = self._tab_data[key]
        self.scene.load_from(data)
        # 先屏蔽信号再赋宽高：避免 w 生效时 h 还是上一个页签的值，被同步到同组其它点位
        self.w_spin.blockSignals(True)
        self.h_spin.blockSignals(True)
        self.w_spin.setValue(float(data.get("w", self._default_w)))
        self.h_spin.setValue(float(data.get("h", self._default_h)))
        self.w_spin.blockSignals(False)
        self.h_spin.blockSignals(False)
        # 端子点大小随符号载入：同步右侧输入框（不触发重复应用）
        self.pin_r_spin.blockSignals(True)
        self.pin_r_spin.setValue(float(self.scene.pin_radius))
        self.pin_r_spin.blockSignals(False)
        # load_from 会清掉虚线框：按当前尺寸重建
        self.scene.set_frame_size(self.w_spin.value(), self.h_spin.value())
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
                    self._preview_pin_meta = ("", "")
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
                    self._preview_pin_meta = ("", "")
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
        # 说明文字只按用户配置显示（不再自动补 {pin} 或“名称-插头-针脚”标题），
        # 并按占位符规则刷新预览（与图纸渲染一致）
        for i in self.scene.items():
            if isinstance(i, _PinLabelItem):
                i._apply_preview()
        self._sync_pin_list()

    def _ensure_real_pins(self, conn):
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
            x, y = auto_pos.get(rid, (-float(self._default_w) / 2 - 10, base_y))
            base_y += 20
            dot = _PinDot(rid, self.scene.real_pin_labels.get(rid) or str(rid), x, y)
            self.scene.addItem(dot)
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
        self._device_info["plug"] = _model or ""
        for p in self._preview_plugs:
            if p.get("model") == (_model or ""):
                self._device_info["wire_plug"] = p.get("model_wire", "")
                self._device_info["plug_no"] = p.get("plug_no", "")
                break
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
            for pid, lb in grp:
                key = f"pin:{pid}"
                if key not in self._tab_data:
                    continue
                li = QListWidgetItem(lb or str(pid))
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

    def _sync_shared_shapes(self):
        """柜子/控制器：各插头共用一套图形，切页或保存前把当前页图形同步到其它页。"""
        if not (self._template_mode and self._multi and self._cur_key):
            return
        cur = self._collect_current()
        self._tab_data[self._cur_key] = cur
        for k in self._tab_keys:
            if k == self._cur_key:
                continue
            d = self._tab_data.get(k)
            if isinstance(d, dict):
                # 图形与虚线框位置都是各插头共用的，必须一起同步，
                # 否则其它页签的坐标（绝对坐标）会相对自己的虚线框中心错位
                d["shapes"] = cur.get("shapes", [])
                d["w"] = cur.get("w")
                d["h"] = cur.get("h")
                d["frame_x"] = cur.get("frame_x", 0.0)
                d["frame_y"] = cur.get("frame_y", 0.0)

    def _stash_current(self):
        """把当前画布内容暂存回 _tab_data（切页/切点位前必须调用，避免丢编辑）。"""
        if self._cur_key is None:
            return
        if self._template_mode and self._multi:
            self._sync_shared_shapes()
            return
        if self._plug_shared_frame:
            # 同一插头整组共用一套图形与点位位置：当前书签的编辑结果对整插头生效
            self._sync_plug_cell()
        else:
            self._tab_data[self._cur_key] = self._collect_current()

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
        # Esc 只回选择模式，不关闭对话框；只有右下角“取消”才退出
        if event.key() == Qt.Key.Key_Escape:
            self._switch_tool("select", self._tool_btns[0])
            event.accept()
            return
        super().keyPressEvent(event)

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

    def _label_dialog(self, initial=""):
        """按设备类型构造说明对话框：端子排只给端子序号/引脚序号等可用定义。"""
        ph = _LabelDialog.TERMINAL_PLACEHOLDERS \
            if self._device_info.get("category") == "terminal" \
            else _LabelDialog.PLACEHOLDERS
        return _LabelDialog(self, self._label_preview, True, initial, placeholders=ph)

    def _add_label(self):
        """添加说明：所有设备类型统一支持占位符定义。

        引用了 {pin} 的说明按引脚逐个显示；没有 {pin} 的说明每个零部件实例只显示一次
        （如“{name}-{plug} {count}点”）；不含任何定义时就是普通文字。
        """
        dlg = self._label_dialog("{pin}")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        text = dlg.text().strip()
        if not text:
            return
        cx = self.scene.sceneRect().center().x()
        cy = self.scene.sceneRect().center().y()
        scope = "pin" if re.search(r"\{pin\}|\{pin_def\}|\{pin_desc\}", text) else "part"
        it = _PinLabelItem(text, cx, cy, scope=scope)
        self.scene.addItem(it)
        it._apply_preview()
        it.setSelected(True)
        self.scene.mark_dirty()

    def _add_pin_number(self):
        """添加序号：把选中引脚的序号显示出来（文字按引脚名字自动生成）。"""
        dots = [it for it in self.scene.selectedItems() if isinstance(it, _PinDot)]
        if len(dots) != 1:
            dots = [it for it in self.scene.items() if isinstance(it, _PinDot)]
        if not dots:
            QMessageBox.information(self, i18n.tr("添加序号"),
                                    i18n.tr("当前画布还没有引脚点位。"))
            return
        if len(dots) > 1:
            QMessageBox.information(
                self, i18n.tr("添加序号"),
                i18n.tr("请先在画布中选中一个引脚点位，再点“序号”。"))
            return
        dot = dots[0]
        dot.set_show_label(True)
        dot.setSelected(True)
        self.scene.mark_dirty()
        self._sync_pin_list()

    def _apply_to_group_pins(self, scope="plug"):
        """统一图形：把当前点位的全部内容应用到当前插头 / 全部插头的其它引脚。

        不只同步图形（shapes）与画布尺寸，说明文字（新增/删除）和点位属性
        （颜色、序号偏移、序号显隐）也一起同步；各引脚自己的 pin_id 与引脚名保留，
        否则图上会出现“当前图形改了、说明和删除没改”的不一致。
        """
        if not (self._pin_mode and self._cur_key and self._cur_key.startswith("pin:")):
            return
        groups = self._pin_group_list()
        if scope == "all":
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
                i18n.trf("将把当前点位的图形、说明与点位属性覆盖到{scope}的其余 "
                         "{n} 个引脚。\n此操作会替换这些引脚已有的图形与说明，是否继续？",
                         scope=scope_text, n=len(others)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        cur = self._collect_current()
        self._tab_data[self._cur_key] = cur
        cur_pins = [p for p in (cur.get("pins") or []) if isinstance(p, dict)]
        cur_base = cur_pins[0] if cur_pins else {}
        n = 0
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
            pins = [p for p in (d.get("pins") or []) if isinstance(p, dict)]
            if not pins:
                pins = [{"pin_id": pid, "label": lb}]
            # 点位位置（x/y）与颜色/序号一起同步：柜子/控制器的插头是整体图形，
            # 只同步图形而不同步点位坐标，切到其它插头后点位仍停在旧位置，
            # 必须再点一下书签/画布才被整插头共用单元纠正回来。
            sync_fields = ("color", "lr_x", "lr_y", "show_label")
            if self._plug_shared_frame:
                sync_fields = ("x", "y") + sync_fields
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
            n += 1
        self.scene.mark_dirty()
        # 统一后把视图重新居中，避免图形偏在画布一角
        self._fit_view()

    def _pin_meta_of(self, pid):
        """取某引脚的（引脚定义, 引脚说明）；兼容 int / str 键，未知返回空。"""
        if pid is None:
            return "", ""
        m = self._pin_meta.get(pid)
        if m is None:
            m = self._pin_meta.get(str(pid))
        if not isinstance(m, dict):
            return "", ""
        return (str(m.get("definition") or ""), str(m.get("description") or ""))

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
                                       count=info.get("count"))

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
        if "pin_def" in p or "pin_desc" in p:
            self._preview_pin_meta = (str(p.get("pin_def") or ""),
                                      str(p.get("pin_desc") or ""))
        for i in self.scene.items():
            if isinstance(i, _PinLabelItem):
                i._apply_preview()

    def _import_graphic(self):
        """导入图形：按扩展名自动分流图片与 DXF，一个按钮支持多种格式。"""
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.tr("导入图形"), "",
            i18n.tr("图形文件 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg *.dxf);;"
                    "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg);;"
                    "DXF 线条 (*.dxf);;所有文件 (*.*)"))
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        if ext == ".dxf":
            self._import_dxf_path(path)
        else:
            self._import_image(path)

    def _import_image(self, path):
        pm = _alpha_pixmap(path)
        if pm.isNull():
            # SVG 等矢量格式：用 QtSvg 渲染成位图（未安装插件时给出提示）
            try:
                from PySide6.QtSvg import QSvgRenderer
                from PySide6.QtGui import QImage
                renderer = QSvgRenderer(path)
                if renderer.isValid():
                    img = QImage(320, 240, QImage.Format.Format_ARGB32)
                    img.fill(Qt.GlobalColor.transparent)
                    p = QPainter(img)
                    renderer.render(p)
                    p.end()
                    pm = QPixmap.fromImage(img)
            except Exception:
                pm = QPixmap()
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

    def _import_dxf(self):
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.tr("导入 DXF"), "",
            i18n.tr("DXF 文件 (*.dxf);;所有文件 (*.*)"))
        if path:
            self._import_dxf_path(path)

    def _import_dxf_path(self, path):
        try:
            import ezdxf  # noqa: F401
        except ImportError:
            QMessageBox.warning(
                self, i18n.tr("缺少库"),
                i18n.tr("导入 DXF 需要 ezdxf 库。\n请在命令行运行：\n    pip install ezdxf"))
            return
        try:
            doc = ezdxf.readfile(path)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导入 DXF"),
                                i18n.trf("读取失败：{err}", err=exc))
            return
        msp = doc.modelspace()
        for e in msp.query("LINE"):
            try:
                x1, y1 = float(e.dxf.start.x), float(e.dxf.start.y)
                x2, y2 = float(e.dxf.end.x), float(e.dxf.end.y)
            except Exception:
                continue
            it = _LineItem(x1, -y1, x2, -y2, "#212121")   # y 轴翻转
            self.scene.addItem(it)
        self.scene.mark_dirty()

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

    def _edit_pin(self, item):
        self._rename_pin(item.data(Qt.ItemDataRole.UserRole))

    def _rename_pin(self, pin_id):
        """改某个引脚的标签（右侧列表与左侧书签共用）。"""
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

    def _on_ok(self):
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
        self.accept()

    # ---------- 结果 ----------
    def result_dict(self):
        """返回结构化结果：单点位 → {"pin_symbols": {pin_id: symbol dict}}；
        多插头 → {"connectors": {tab_key: symbol dict}}；单画布 → symbol dict。"""
        if self._cur_key is not None:
            if self._template_mode and self._multi:
                self._sync_shared_shapes()
            else:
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
                per[k.split(":", 1)[1]] = {"pins": d.get("pins", []),
                                           "labels": d.get("labels", [])}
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
