"""线束图窗口：左侧柜外零部件 / 柜子插头，右侧画布拖入插头卡片并绘制线束。

所有布局状态（图框尺寸、已放置卡片的图片块/表格块位置与大小、线束标注、
当前选中线号）都保存在工程 settings 表的 harness_state（JSON）里，关闭窗口再打开时恢复。
"""
import json
import math
import uuid

from PySide6.QtCore import (QEvent, QMarginsF, QMimeData, QPoint, QPointF, QRect, QRectF,
                            QSettings, QSizeF, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QDrag, QFont, QFontMetricsF, QIcon, QPageSize,
                          QPainter, QPainterPath, QPdfWriter, QPen, QPixmap)
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QFrame, QGraphicsProxyWidget,
                               QGraphicsScene, QGraphicsView, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMenu, QMessageBox,
                               QPushButton, QSpinBox, QSplitter, QTableWidget,
                               QTableWidgetItem, QToolButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from . import harness_config
from . import i18n
from .canvas import wire_color_name
from .db import plug_display_name

MIME_HARNESS = "application/x-harness-connector"
STATE_KEY = "harness_state"
DOC_VERSION = 2
FRAME_MAX = 20000
USED_COLOR = "#2e7d32"
UNUSED_COLOR = "#c62828"

FRAME_MARGIN = 40
FRAME_INSET = 12
HANDLE = 12
COMPACT_W = 300        # 表格宽度低于该值时转为紧凑模式（只显示引脚号）
SCALE_MIN = 0.5
SCALE_MAX = 3.0
DESK_COLOR = "#dfe3e8"       # 画布外围（纸张之外）的灰底
PAGE_COLOR = "#ffffff"       # 图纸纸张白底
GRID_STEP = 20               # 网格间距（px，合 5 mm）
GRID_MAJOR = 5               # 每 5 格一条主线
GRID_MINOR_COLOR = "#eceff3"
GRID_MAJOR_COLOR = "#cfd6de"
BUNDLE_COLOR = "#000000"
HIGHLIGHT_COLOR = "#c62828"
ANNOT_WIDTHS = [0.5, 0.75, 1.0, 1.5, 2.5, 4.0]
DEFAULT_ANNOT_COLOR = "白色"
DEFAULT_ANNOT_WIDTH = 0.75


def _pin_label(pin):
    return str(pin.get("number") or pin.get("name") or pin.get("id") or "")


def _fmt_width(value):
    try:
        return f"{float(value):g} px"
    except (TypeError, ValueError):
        return "—"


def _fmt_text(value):
    s = str(value or "").strip()
    return s if s else "—"


def _fmt_length(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ""
    return f"{v:g}" if v > 0 else ""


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


def _wire_color_options():
    """线号标注可选颜色名称：与设置中的“线号标注”页共用同一份列表。"""
    try:
        from .main_window import load_wire_color_texts
        items = load_wire_color_texts()
        if items:
            return items
    except Exception:
        pass
    return ["白色", "黑色", "红色", "黄色", "绿色", "蓝色", "橙色"]


def _remember_wire_color(name):
    """在线束标注里新增的颜色名称同步写回设置。"""
    try:
        from .main_window import add_wire_color_text
        add_wire_color_text(name)
    except Exception:
        pass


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


class _HarnessTree(QTreeWidget):
    """可按插头节点拖出的树；拖拽载荷为 part_id + connector_id。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)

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
        self._press_pos = QPoint()
        self._drag_moved = False
        self._resizing = False
        self._rsz_start = QPoint()
        self._rsz_size = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def _handle_rect(self):
        return QRect(self.width() - HANDLE, self.height() - HANDLE, HANDLE, HANDLE)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.raise_()
            if self.resizable and self._handle_rect().contains(event.position().toPoint()):
                self._resizing = True
                self._rsz_start = event.globalPosition().toPoint()
                self._rsz_size = (self.width(), self.height())
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
                event.accept()
                return
            self._press_global = event.globalPosition().toPoint()
            self._press_pos = self.pos()
            self._drag_moved = False
            canvas = self.card.canvas if self.card is not None else None
            if canvas is not None:
                canvas.select_card(
                    self.card,
                    bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resizing and self._rsz_size is not None:
            delta = event.globalPosition().toPoint() - self._rsz_start
            w = max(self.min_size[0], self._rsz_size[0] + delta.x())
            h = max(self.min_size[1], self._rsz_size[1] + delta.y())
            self.resize(w, h)
            event.accept()
            return
        if self._press_global is None:
            if self.resizable and self._handle_rect().contains(event.position().toPoint()):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            else:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            super().mouseMoveEvent(event)
            return
        delta = event.globalPosition().toPoint() - self._press_global
        # 只移动当前块：图片与表格各自独立拖动
        dx, dy = self._clamp_delta(delta.x(), delta.y())
        self.move(self._press_pos + QPoint(dx, dy))
        if self.card is not None and self.card.canvas is not None:
            # 相对另一块超过“图片与表格最大距离”时夹回上限
            self.card.canvas.clamp_pair(self)
        if abs(delta.x()) > 1 or abs(delta.y()) > 1:
            self._drag_moved = True
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._resizing:
            self._resizing = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if self.on_resized is not None:
                self.on_resized(self)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._press_global is not None:
            self._press_global = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if self._drag_moved and self.on_moved is not None:
                self.on_moved(self)
            self._drag_moved = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.selected:
            p = QPainter(self)
            p.setPen(QPen(QColor("#1565c0"), 2.0, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(self.rect().adjusted(1, 1, -1, -1))
            p.end()
        if not self.resizable:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor("#000000"), 1.0))
        x, y = self.width() - 3, self.height() - 3
        for off in (0, 5):
            p.drawLine(QPointF(x - 8 + off, y), QPointF(x, y - 8 + off))
        p.end()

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
        """单块移动的位移夹取：保证块本身留在纸张范围内。"""
        bounds = self._block_bounds()
        if bounds.isNull():
            return dx, dy
        min_dx = bounds.left() - self._press_pos.x()
        max_dx = bounds.right() - self.width() - self._press_pos.x()
        min_dy = bounds.top() - self._press_pos.y()
        max_dy = bounds.bottom() - self.height() - self._press_pos.y()
        if min_dx > max_dx:
            min_dx = max_dx = 0
        if min_dy > max_dy:
            min_dy = max_dy = 0
        return max(min_dx, min(max_dx, dx)), max(min_dy, min(max_dy, dy))

    def _clamp_bounds(self, pos):
        parent = self.parentWidget()
        if parent is None:
            return pos
        max_x = max(0, parent.width() - self.width())
        max_y = max(0, parent.height() - self.height())
        return QPoint(max(0, min(pos.x(), max_x)), max(0, min(pos.y(), max_y)))


class _PanImage(QWidget):
    """插头图示：鼠标滚轮缩放、右键拖动平移（左键留给外层块整体拖动）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self.zoom = 1.0
        self.offset = QPointF(0, 0)
        self._panning = False
        self._pan_start = None
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("QWidget{background:#ffffff;}")
        self.setToolTip(i18n.tr("滚轮缩放图示，按住右键拖动平移"))

    def set_pixmap(self, pm):
        self._pixmap = QPixmap(pm) if pm is not None else QPixmap()
        self.zoom = 1.0
        self.offset = QPointF(0, 0)
        self.update()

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

    def wheelEvent(self, event):
        if self._pixmap.isNull():
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        self.zoom = max(0.2, min(8.0,
                                 self.zoom * (1.15 if delta > 0 else 1 / 1.15)))
        self.update()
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
            event.accept()
            return
        event.ignore()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton and self._panning:
            self._panning = False
            self._pan_start = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        event.ignore()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#ffffff"))
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if not self._pixmap.isNull():
            area = QRectF(self.rect())
            base = self._pixmap.size().scaled(self.size(),
                                              Qt.AspectRatioMode.KeepAspectRatio)
            w = base.width() * self.zoom
            h = base.height() * self.zoom
            x = area.center().x() - w / 2.0 + self.offset.x()
            y = area.center().y() - h / 2.0 + self.offset.y()
            p.drawPixmap(QRectF(x, y, w, h), self._pixmap, QRectF(self._pixmap.rect()))
        p.end()


class _CenterMark(QWidget):
    """图片块中心的线束连接点标记。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(16, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = QPointF(self.width() / 2.0, self.height() / 2.0)
        p.setPen(QPen(QColor("#000000"), 1.2))
        p.setBrush(QColor(255, 255, 255, 230))
        p.drawEllipse(c, 5.0, 5.0)
        p.setBrush(QColor("#000000"))
        p.drawEllipse(c, 2.0, 2.0)
        p.end()


class _CardImage(_DragBlock):
    """插头图示块（白底黑框）；图示可滚轮缩放、右键平移，块可拉伸。"""

    def __init__(self, w, h, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("QWidget{background:#ffffff;border:1px solid #000000;}")
        self.min_size = (90, 60)
        self.has_image = False       # 是否真的导入了插头图示（无图时画 X 占位）
        self.pan = _PanImage(self)
        self.center_mark = _CenterMark(self)
        self.set_missing()
        self.resize(max(self.min_size[0], int(w)), max(self.min_size[1], int(h)))
        self.center_mark.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.pan.setGeometry(5, 5, max(10, self.width() - 10),
                             max(10, self.height() - 10))
        self.center_mark.move(self.width() // 2 - 8, self.height() // 2 - 8)
        self.center_mark.raise_()

    def set_image(self, data):
        pm = QPixmap()
        if data and pm.loadFromData(bytes(data)):
            self.has_image = True
            self.pan.set_pixmap(pm)
            return
        self.has_image = False
        # 没有导入插头图示 → 画叉占位，界面上一眼可辨
        self.pan.set_pixmap(self._placeholder(i18n.tr("（未导入插头图示）"), cross=True))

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


class _CardTable(_DragBlock):
    """引脚线号表块：标题行 + 表头行 + 数据行；列数可配，行数按列数与点位数自动换算。

    宽度较窄（或整体缩放到一定程度）时自动转紧凑模式：只显示引脚号；
    标题栏可折叠，折叠后只保留标题，点箭头再展开。
    """

    remove_requested = Signal()
    fold_requested = Signal()

    # 每个引脚固定四列字段（列数设置决定“字段组”的个数，组内始终是这四列）
    HEADERS = ("序号", "线号", "线径", "颜色")
    FIELD_COUNT = 4
    DEFAULT_COL_WIDTHS = (46, 64, 44, 56)
    COL_WIDTH_KEY = "harness/table_col_widths"
    TITLE_H = 26

    def __init__(self, width, cols, height=0, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("QWidget{background:#ffffff;border:1px solid #000000;}")
        # 列数完全由设置决定：C 列按列均衡分配 N 个引脚（任意 1..N）
        self._cols = max(1, int(cols))
        self._needed_h = 60
        self._title = ""
        self._rows = []
        self._compact = False
        self._folded = False
        self._rebuilding = False
        self.min_size = (160, 50)
        # 卡片顶部标题栏：元件名称 · 零件名称 · 插头型号（过长中间省略）
        self.title_label = QLabel(self)
        self.title_label.setStyleSheet(
            "QLabel{background:#ffffff;color:#000000;border:none;"
            "padding-left:4px;font-weight:bold;}")
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.table = QTableWidget(0, self.FIELD_COUNT, self)
        self.table.setFrameShape(QFrame.Shape.NoFrame)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setVisible(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setWordWrap(False)
        self.table.setShowGrid(True)
        self.table.setGridStyle(Qt.PenStyle.SolidLine)
        # 表格只用于展示，鼠标事件交给外层块处理（拖动/缩放）
        self.table.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # 表格全部显示，不出现滚动条
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self._col_widths = self._load_col_widths()
        self.table.horizontalHeader().sectionResized.connect(self._on_section_resized)
        self.table.verticalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        self.table.setStyleSheet(
            "QTableWidget{background:#ffffff;color:#000000;border:none;"
            "gridline-color:#000000;selection-background-color:#ffffff;"
            "selection-color:#000000;}"
            "QTableWidget::item{color:#000000;padding:1px 3px;}"
            "QHeaderView::section{background:#f3f5f9;color:#000000;"
            "border:1px solid #000000;}")
        self.btn_fold = QToolButton(self)
        self.btn_fold.setText("▾")
        self.btn_fold.setToolTip(i18n.tr("折叠/展开引脚表"))
        self.btn_fold.setFixedSize(18, 18)
        self.btn_fold.setStyleSheet(
            "QToolButton{background:#ffffff;color:#000000;border:1px solid #000000;}")
        self.btn_fold.clicked.connect(self.fold_requested.emit)
        self.btn_close = QToolButton(self)
        self.btn_close.setText("×")
        self.btn_close.setToolTip(i18n.tr("从线束图中移除"))
        self.btn_close.setFixedSize(18, 18)
        self.btn_close.setStyleSheet(
            "QToolButton{background:#ffffff;color:#000000;border:1px solid #000000;}")
        self.btn_close.clicked.connect(self.remove_requested.emit)
        self.resize(max(self.min_size[0], int(width)),
                    int(height) if height > 0 else self._needed_h)
        self._rebuild()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_children()
        self._elide_title()

    def _layout_children(self):
        self.title_label.setGeometry(5, 2, max(10, self.width() - 52), 22)
        self.table.setGeometry(3, self.TITLE_H, max(10, self.width() - 6),
                               max(10, self.height() - self.TITLE_H - 3))
        self.btn_close.move(max(0, self.width() - 24), 4)
        self.btn_fold.move(max(0, self.width() - 44), 4)
        self.btn_close.raise_()
        self.btn_fold.raise_()
        self.title_label.raise_()

    def _elide_title(self):
        """标题过长时中间省略，完整文本进 tooltip。"""
        fm = self.title_label.fontMetrics()
        self.title_label.setText(
            fm.elidedText(self._title, Qt.TextElideMode.ElideMiddle,
                          max(10, self.title_label.width())))
        self.title_label.setToolTip(self._title)

    def update_data(self, title, rows):
        """标题栏 = 元件名称 · 零件名称 · 插头型号；rows 每行 5 项。"""
        self._title = str(title or "").strip() or i18n.tr("插头")
        self._rows = [list(r) for r in (rows or [])]
        self._elide_title()
        self._rebuild()

    def set_columns(self, cols):
        """设置里的“表格列数”变更后，已放置的插头表格跟着重排。"""
        cols = max(1, int(cols))
        if cols == self._cols:
            return
        self._cols = cols
        self._rebuild()

    def set_missing(self):
        self._title = i18n.tr("（该零部件或插头已删除）")
        self._rows = []
        self._elide_title()
        self._rebuild()

    def set_compact(self, compact):
        """保留接口：新表格固定四列字段，不再做紧凑折叠。"""
        self._compact = bool(compact)

    def set_folded(self, folded):
        """折叠/展开：折叠时隐藏表格，仅保留标题条。"""
        folded = bool(folded)
        if folded == self._folded:
            return
        self._folded = folded
        self.table.setVisible(not folded)
        self.btn_fold.setText("▸" if folded else "▾")
        if folded:
            self.resize(self.width(), self.TITLE_H + 4)
        else:
            self.resize(self.width(), max(self.TITLE_H + 24, self._needed_h))
        self._layout_children()

    def is_folded(self):
        return self._folded

    def set_group_width(self, width):
        """整体缩放时由卡片调用：只改宽度，高度由行数 / 折叠状态决定。"""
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
        # 引脚很少而列数很多时，实际用不满 cols 列（否则最后列会出现负数）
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
        """按 序号/线号/线径/颜色 生成单元格；颜色列带小色块。"""
        values = [str(row[0] if len(row) > 0 else "").strip() or "—",
                  str(row[1] if len(row) > 1 else "").strip() or "—",
                  self._width_text(row),
                  str(row[3] if len(row) > 3 else "").strip() or "—"]
        item = QTableWidgetItem(values[field])
        item.setForeground(QColor("#000000"))
        item.setToolTip(" · ".join(v for v in values if v and v != "—"))
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if field == 3 and len(row) > 4 and row[4]:
            raw = row[4]
            color = QColor(str(raw))
            if color.isValid():
                pm = QPixmap(10, 10)
                pm.fill(color)
                item.setIcon(QIcon(pm))
        return item

    # ---------- 列宽记忆（QSettings） ----------
    @classmethod
    def _load_col_widths(cls):
        try:
            raw = QSettings().value(cls.COL_WIDTH_KEY, "")
            vals = json.loads(raw) if isinstance(raw, str) and raw else []
            widths = [int(v) for v in vals][:cls.FIELD_COUNT]
        except (TypeError, ValueError, json.JSONDecodeError):
            widths = []
        if len(widths) != cls.FIELD_COUNT or any(w <= 0 for w in widths):
            widths = list(cls.DEFAULT_COL_WIDTHS)
        return widths

    def _apply_col_widths(self):
        if not self._col_widths:
            return
        groups = max(1, self.table.columnCount() // self.FIELD_COUNT)
        for g in range(groups):
            for f in range(self.FIELD_COUNT):
                self.table.setColumnWidth(g * self.FIELD_COUNT + f,
                                          self._col_widths[f])

    def _on_section_resized(self, index, _old, new):
        if self._rebuilding or index >= self.FIELD_COUNT:
            return          # 只记第一组四列的宽度，其它组保持同一口径
        self._col_widths[index] = max(10, int(new))
        try:
            QSettings().setValue(self.COL_WIDTH_KEY, json.dumps(self._col_widths))
        except Exception:
            pass

    def _rebuild(self):
        self._rebuilding = True
        try:
            t = self.table
            rows = self._rows
            t.clearSpans()
            t.clearContents()
            counts = self.column_counts(len(rows), self._cols)
            groups = len(counts)
            data_rows = max(counts) if counts else 0
            t.setColumnCount(groups * self.FIELD_COUNT)
            t.setRowCount(max(1, data_rows))
            for r in range(t.rowCount()):
                t.setRowHeight(r, 22)
            headers = []
            for _g in range(groups):
                headers.extend(self.HEADERS)
            t.setHorizontalHeaderLabels(headers)
            # 列优先填充：第 c 组内的连续引脚按列分配
            start = 0
            for c, cnt in enumerate(counts):
                for r in range(cnt):
                    row = rows[start + r]
                    for f in range(self.FIELD_COUNT):
                        t.setItem(r, c * self.FIELD_COUNT + f,
                                  self._field_item(row, f))
                start += cnt
            self._apply_col_widths()
            # 标题栏 26 + 表头 22 + 每个引脚行 22 + 边框留白
            self._needed_h = self.TITLE_H + 24 + 22 * max(1, data_rows) + 6
        finally:
            self._rebuilding = False
        self.min_size = (160, self.TITLE_H + 24 if self._folded else self._needed_h)
        if not self._folded and self.height() < self._needed_h:
            self.resize(self.width(), self._needed_h)
        self._layout_children()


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
        # 图片与表格的相对位置（按 scale=1 的偏移保存），缩放时同步跟随
        self.base_dx = (table_block.x() - image_block.x()) / self.scale
        self.base_dy = (table_block.y() - image_block.y()) / self.scale
        self._sig = None      # 上一次同步的原理图数据，用于提示“需要更新”

    def apply_info(self, info):
        """把原理图数据刷到卡片；返回是否与上次不同（用于同步提示）。"""
        if info is None:
            changed = self._sig is not None
            self._sig = None
            self.image.set_missing()
            self.table.set_missing()
            return changed
        changed = self._sig != info
        self._sig = info
        title, image_bytes, rows = info
        self.image.set_image(image_bytes)
        self.table.update_data(title, rows)
        return changed

    def update_offsets(self):
        """表格被单独拖动后，重新记录两块相对位置。"""
        self.base_dx = (self.table.x() - self.image.x()) / max(1e-6, self.scale)
        self.base_dy = (self.table.y() - self.image.y()) / max(1e-6, self.scale)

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
        self.table.set_group_width(int(round(self.base_tw * scale)))
        self.table.move(int(round(self.image.x() + self.base_dx * scale)),
                        int(round(self.image.y() + self.base_dy * scale)))
        if self.canvas is not None:
            self.canvas.sync_card_links()

    def on_image_resized(self):
        """拖图片块手柄 → 以宽度比例换算整体缩放。"""
        self.set_scale(self.image.width() / max(1.0, self.base_iw))

    def set_folded(self, folded):
        self.table.set_folded(folded)
        if self.canvas is not None:
            self.canvas.sync_card_links()



class _BundleDialog(QDialog):
    """线束标注：线号 / 颜色（文字）/ 线径 / 长度；可删除已有标注。"""

    def __init__(self, wires, bundle=None, default_wire="", parent=None, points=None):
        super().__init__(parent)
        self.delete_requested = False
        bundle = bundle or {}
        self.setWindowTitle(i18n.tr("线束标注" if bundle else "线束信息"))
        form = QFormLayout(self)
        self.cb_wire = QComboBox()
        self.cb_wire.setEditable(True)
        self.cb_wire.addItems(list(wires))
        cur_wire = str(bundle.get("wire") or default_wire or "").strip()
        self.cb_wire.setCurrentText(cur_wire)
        form.addRow("主标注线号", self.cb_wire)

        # 电缆是容器：勾选走在这条电缆里的原理图线
        self.lst_members = QListWidget()
        self.lst_members.setMaximumHeight(140)
        members = set()
        for name in bundle.get("wires") or []:
            s = str(name or "").strip()
            if s:
                members.add(s)
        if not members and cur_wire:
            members.add(cur_wire)
        for name in wires:
            it = QListWidgetItem(name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if name in members
                             else Qt.CheckState.Unchecked)
            self.lst_members.addItem(it)
        form.addRow("电缆包含线号", self.lst_members)

        self.cb_color = QComboBox()
        self.cb_color.setEditable(True)
        self.cb_color.addItems(_wire_color_options())
        cur_color = str(bundle.get("annot_color") or "").strip() or DEFAULT_ANNOT_COLOR
        if self.cb_color.findText(cur_color) < 0:
            self.cb_color.addItem(cur_color)
        self.cb_color.setCurrentText(cur_color)
        form.addRow("颜色（文字）", self.cb_color)

        self.cb_width = QComboBox()
        self.cb_width.setEditable(True)
        for w in ANNOT_WIDTHS:
            self.cb_width.addItem(f"{w:g}", w)
        try:
            cur_width = float(bundle.get("annot_width") or DEFAULT_ANNOT_WIDTH)
        except (TypeError, ValueError):
            cur_width = DEFAULT_ANNOT_WIDTH
        idx = self.cb_width.findData(cur_width)
        if idx < 0:
            self.cb_width.addItem(f"{cur_width:g}", cur_width)
            idx = self.cb_width.count() - 1
        self.cb_width.setCurrentIndex(idx)
        form.addRow("线径 (mm²)", self.cb_width)

        self.sp_len = QDoubleSpinBox()
        self.sp_len.setRange(0.0, 100000.0)
        self.sp_len.setDecimals(1)
        self.sp_len.setSuffix(" mm")
        self.sp_len.setSpecialValueText(i18n.tr("未填"))
        try:
            self.sp_len.setValue(float(bundle.get("length") or 0))
        except (TypeError, ValueError):
            self.sp_len.setValue(0.0)
        self.sp_len.setToolTip(i18n.tr("一整根电缆（整束）的总长度，不是单根导线长度"))
        form.addRow("电缆长度（整束）", self.sp_len)

        self._measure_px = 0.0
        if isinstance(points, (list, tuple)) and len(points) >= 2:
            for i in range(len(points) - 1):
                try:
                    self._measure_px += math.hypot(float(points[i + 1][0]) - float(points[i][0]),
                                                   float(points[i + 1][1]) - float(points[i][1]))
                except (TypeError, ValueError, IndexError):
                    continue
        if self._measure_px > 0:
            self.btn_measure = QPushButton(i18n.tr("按画布测量"))
            self.btn_measure.setToolTip(
                i18n.tr("按折线在画布上的长度换算（1 mm = 4 px）"))
            self.btn_measure.clicked.connect(self._measure)
            form.addRow("", self.btn_measure)

        if bundle:
            self.btn_delete = QPushButton(i18n.tr("删除该标注"))
            self.btn_delete.setToolTip(i18n.tr("清除该线束的线号、颜色与线径标注"))
            self.btn_delete.clicked.connect(self._mark_delete)
            form.addRow(self.btn_delete)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.resize(420, 460)

    def _mark_delete(self):
        self.delete_requested = True
        self.accept()

    def _measure(self):
        self.sp_len.setValue(self._measure_px / harness_config.PX_PER_MM)

    def wire(self):
        return self.cb_wire.currentText().strip()

    def members(self):
        out = []
        for i in range(self.lst_members.count()):
            it = self.lst_members.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(it.text().strip())
        if not out and self.wire():
            out.append(self.wire())
        return out

    def color(self):
        return self.cb_color.currentText().strip()

    def width(self):
        try:
            return float(self.cb_width.currentText().strip())
        except (TypeError, ValueError):
            return DEFAULT_ANNOT_WIDTH

    def length(self):
        return float(self.sp_len.value())


class _HarnessView(QGraphicsView):
    """线束图视图：用场景代理整块画布，支持右键拖动平移与滚轮缩放（0.2–4 倍）。"""

    ZOOM_MIN = 0.2
    ZOOM_MAX = 4.0
    ZOOM_STEP = 1.15

    def __init__(self, canvas, parent=None):
        super().__init__(parent)
        self.canvas = canvas
        self.zoom = 1.0
        self._pan_from = None
        self._pan_moved = False
        self._suppress_menu = False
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
    def eventFilter(self, obj, event):
        # 视口先截获滚轮，避免被画布内的图示块吞掉
        if obj is self.viewport() and event.type() == QEvent.Type.Wheel:
            self._zoom_by(event)
            return True
        return super().eventFilter(obj, event)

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

    # ---------- 右键平移 ----------
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self._pan_from = event.position().toPoint()
            self._pan_moved = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pan_from is not None \
                and event.buttons() & Qt.MouseButton.RightButton:
            cur = event.position().toPoint()
            delta = cur - self._pan_from
            if abs(delta.x()) > 4 or abs(delta.y()) > 4:
                self._pan_moved = True
            hbar = self.horizontalScrollBar()
            vbar = self.verticalScrollBar()
            hbar.setValue(hbar.value() - delta.x())
            vbar.setValue(vbar.value() - delta.y())
            self._pan_from = cur
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton \
                and self._pan_from is not None:
            self._pan_from = None
            # 拖动平移后不再弹出线束右键菜单
            self._suppress_menu = self._pan_moved
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        if self._suppress_menu:
            self._suppress_menu = False
            event.accept()
            return
        super().contextMenuEvent(event)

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
        pos = self.mapToScene(event.position().toPoint()).toPoint()
        self.canvas.connector_dropped.emit(part_id, connector_id, pos)
        event.acceptProposedAction()


class _HarnessCanvas(QWidget):
    """右侧放置区：图框、插头卡片拖放、折线线束绘制与标注。"""

    connector_dropped = Signal(int, int, QPoint)
    line_done = Signal(list, list)
    segment_picked = Signal(int, int)      # (电缆索引, 分段索引)
    bundle_edit_requested = Signal(int)
    bundles_changed = Signal()
    selection_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.frame_w = harness_config.num("frame_w")
        self.frame_h = harness_config.num("frame_h")
        self.bundles = []
        self.selected_wire = ""
        self.selected_wires = set()
        self.interaction = "none"     # none / draw / length
        self._points = []
        self._cursor = None
        self._snap_pt = None
        self._image_blocks = []
        self._cards = []
        self._selected_cards = []
        self._content_w = 0
        self._content_h = 0
        self.view_zoom = 1.0          # 由视图滚轮缩放同步，用于按屏幕像素换算吸附容差
        self._snap_kind = None        # center / edge / cable / grid，用于吸附视觉反馈
        self.grid_visible = bool(harness_config.num("grid_on"))
        self.grid_step = harness_config.mm_to_px(harness_config.num("grid_step")) or GRID_STEP
        self._update_min_size()

    def set_grid_visible(self, flag):
        self.grid_visible = bool(flag)
        self.update()

    def set_grid_step(self, step_px):
        """网格间距（像素）：设置变更后立即生效。"""
        try:
            step = int(step_px)
        except (TypeError, ValueError):
            return
        self.grid_step = max(2, step)
        self.update()

    def clamp_card_into_frame(self, card):
        """把整张卡片（图片 + 表格）夹进纸张内，保证落点/还原后一定可见。"""
        rect = self.frame_rect().adjusted(FRAME_INSET + 2, FRAME_INSET + 2,
                                          -FRAME_INSET - 2, -FRAME_INSET - 2)
        blocks = [b for b in (card.image, card.table) if b is not None]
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

    def _paper_bounds(self):
        """可放置图元的纸张内框（块坐标与画布一致）。"""
        return self.frame_rect().adjusted(FRAME_INSET + 2, FRAME_INSET + 2,
                                          -FRAME_INSET - 2, -FRAME_INSET - 2).toRect()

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
        """按输入尺寸生成图框（不按窗口缩放，窗口不够大时出现滚动条）。"""
        fw = max(200, int(self.frame_w))
        fh = max(200, int(self.frame_h))
        x = max(FRAME_MARGIN, (self.width() - fw) / 2.0)
        y = FRAME_MARGIN
        return QRectF(x, y, fw, fh)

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

    def unregister_card(self, card):
        if card in self._selected_cards:
            self._selected_cards.remove(card)
            self.selection_changed.emit()
        if card in self._cards:
            self._cards.remove(card)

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
    def select_card(self, card, additive=False):
        """单击选中卡片；Ctrl+单击追加 / 取消。已选卡片再点击保持多选。"""
        if card is None:
            return
        if additive:
            if card in self._selected_cards:
                self._selected_cards.remove(card)
            else:
                self._selected_cards.append(card)
        elif card not in self._selected_cards:
            self._selected_cards = [card]
        self._apply_selection()
        self.selection_changed.emit()

    def clear_selection(self):
        if not self._selected_cards:
            return
        self._selected_cards = []
        self._apply_selection()
        self.selection_changed.emit()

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

    def move_blocks(self, origins, dx, dy):
        """按拖动起点整体平移：所有块共用同一位移并限制在画布内，相对位置不变。"""
        if not origins:
            return
        # 块的实际父容器就是画布；边界用纸张内框，保证不会拖出图纸
        bounds = self._paper_bounds()
        min_dx = max(bounds.left() - origin.x() for _b, origin in origins)
        max_dx = min(bounds.right() - b.width() - origin.x() for b, origin in origins)
        min_dy = max(bounds.top() - origin.y() for _b, origin in origins)
        max_dy = min(bounds.bottom() - b.height() - origin.y() for b, origin in origins)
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
        self.sync_card_links()

    def selected_scale(self):
        return self._selected_cards[0].scale if self._selected_cards else None

    def clamp_pair(self, moved):
        """图片 / 表格相对距离超过“图片与表格最大距离”时把刚拖的块夹回上限。"""
        card = moved.card
        if card is None:
            return
        other = card.table if moved is card.image else card.image
        if other is None:
            return
        try:
            limit = max(40, int(harness_config.num("pair_limit")))
            mc = QPointF(moved.geometry().center())
            oc = QPointF(other.geometry().center())
        except (RuntimeError, TypeError, ValueError):
            return
        dx, dy = mc.x() - oc.x(), mc.y() - oc.y()
        dist = math.hypot(dx, dy)
        if dist <= limit or dist < 0.01:
            return
        ux, uy = dx / dist, dy / dist
        target = QPointF(oc.x() + ux * limit, oc.y() + uy * limit)
        pos = QPoint(int(target.x() - moved.width() / 2),
                     int(target.y() - moved.height() / 2))
        bounds = self._paper_bounds()
        if not bounds.isNull():
            pos = QPoint(max(bounds.left(), min(pos.x(), bounds.right() - moved.width())),
                         max(bounds.top(), min(pos.y(), bounds.bottom() - moved.height())))
        moved.move(pos)
        card.update_offsets()

    # ---------- 连线端点吸附（插头图片中心最高优先，其次边缘） ----------
    def _connect_near(self, pos, tol=None):
        """吸附到插头图片：中心优先（容差 ≥24px），其次图片内最近边。"""
        tol = self._center_tol() if tol is None else tol
        # 先在所有卡片里找最近中心，中心吸附优先级最高
        best = None
        for card in self._cards:
            try:
                if not card.image.isVisible():
                    continue
                rect = QRectF(card.image.geometry())
            except RuntimeError:
                continue
            d = math.hypot(pos.x() - rect.center().x(), pos.y() - rect.center().y())
            if d <= tol and (best is None or d < best[0]):
                best = (d, card, rect)
        if best is not None:
            return QPointF(best[2].center()), self._anchor_of(best[1], 0.5, 0.5)
        for card in self._cards:
            try:
                if not card.image.isVisible():
                    continue
                rect = QRectF(card.image.geometry())
            except RuntimeError:
                continue
            if rect.contains(pos):
                rx = max(0.0, min(1.0, (pos.x() - rect.left()) / max(1.0, rect.width())))
                ry = max(0.0, min(1.0, (pos.y() - rect.top()) / max(1.0, rect.height())))
                # 最近的边：把相对坐标压到 0 / 1
                left, right = rx, 1.0 - rx
                top, bottom = ry, 1.0 - ry
                m = min(left, right, top, bottom)
                if m == left:
                    rx = 0.0
                elif m == right:
                    rx = 1.0
                elif m == top:
                    ry = 0.0
                else:
                    ry = 1.0
                return (QPointF(rect.left() + rx * rect.width(),
                                rect.top() + ry * rect.height()),
                        self._anchor_of(card, rx, ry))
        return None, None

    @staticmethod
    def _anchor_of(card, rx=0.5, ry=0.5):
        return {"part_id": card.part_id, "connector_id": card.connector_id,
                "rx": float(rx), "ry": float(ry)}

    def _anchor_at(self, pos, tol=2.5):
        """已落点 → 锚点：落在图片矩形内 / 边上时记录相对位置。"""
        for card in self._cards:
            try:
                if not card.image.isVisible():
                    continue
                rect = QRectF(card.image.geometry())
            except RuntimeError:
                continue
            if (rect.adjusted(-tol, -tol, tol, tol).contains(pos)
                    or math.hypot(pos.x() - rect.center().x(),
                                  pos.y() - rect.center().y()) <= tol):
                # 靠近中心 → 精确记为 0.5/0.5；贴边 → 记为 0 / 1，缩放后仍贴边
                if math.hypot(pos.x() - rect.center().x(),
                              pos.y() - rect.center().y()) <= tol:
                    return self._anchor_of(card, 0.5, 0.5)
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
                return self._anchor_of(card, rx, ry)
        return None

    def anchor_point(self, anchor):
        """锚点 → 当前画布坐标；卡片已删除返回 None。"""
        if not isinstance(anchor, dict):
            return None
        card = self.card_for(anchor.get("part_id"), anchor.get("connector_id"))
        if card is None:
            return None
        try:
            if not card.image.isVisible():
                return None
            rect = QRectF(card.image.geometry())
            rx = max(0.0, min(1.0, float(anchor.get("rx", 0.5))))
            ry = max(0.0, min(1.0, float(anchor.get("ry", 0.5))))
            return QPointF(rect.left() + rx * rect.width(),
                           rect.top() + ry * rect.height())
        except (RuntimeError, TypeError, ValueError):
            return None

    def sync_card_links(self):
        """卡片移动 / 缩放 / 折叠后更新所有带锚点的线束端点。"""
        changed = False
        for bundle in self.bundles:
            pts = bundle.get("points") or []
            if len(pts) < 2:
                continue
            for key, idx in (("anchor_start", 0), ("anchor_end", -1)):
                pt = self.anchor_point(bundle.get(key))
                if pt is None:
                    continue
                if abs(pts[idx][0] - pt.x()) > 0.5 or abs(pts[idx][1] - pt.y()) > 0.5:
                    pts[idx] = [pt.x(), pt.y()]
                    changed = True
        if changed:
            self.update()

    # ---------- 线束 ----------
    def set_bundles(self, bundles):
        self.bundles = []
        for b in bundles or []:
            if not isinstance(b, dict):
                continue
            pts = b.get("points") or []
            if isinstance(pts, list) and len(pts) >= 2:
                self.bundles.append(b)
        self.update()

    def add_bundle(self, bundle):
        self.bundles.append(bundle)
        self.update()

    def set_selected_wire(self, name):
        self.set_selected_wires([name] if name else [])

    def set_selected_wires(self, names):
        self.selected_wires = {str(n) for n in (names or []) if str(n or "").strip()}
        # 排序保证回显/保存稳定（右侧树按线号排序）
        self.selected_wire = sorted(self.selected_wires)[0] if self.selected_wires else ""
        self.update()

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
        self.interaction = mode if mode in ("draw", "length") else "none"
        self._points = []
        self._cursor = None
        self._snap_pt = None
        self.setCursor(Qt.CursorShape.CrossCursor if self.interaction != "none"
                       else Qt.CursorShape.ArrowCursor)
        if self.interaction != "none":
            self.setFocus()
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

    def _bundle_at(self, pos, tol=14.0):
        best = None
        for i, b in enumerate(self.bundles):
            res = _nearest_on_polyline(b.get("points") or [], pos)
            if res is None:
                continue
            pt, _seg = res
            d = math.hypot(pt.x() - pos.x(), pt.y() - pos.y())
            if d <= tol and (best is None or d < best[0]):
                best = (d, i, pt)
        return best

    def _finish_line(self):
        pts = []
        for p in self._points:
            if pts and abs(pts[-1][0] - p[0]) < 2 and abs(pts[-1][1] - p[1]) < 2:
                continue
            pts.append([float(p[0]), float(p[1])])
        self._points = []
        self._cursor = None
        self._snap_pt = None
        self.update()
        if len(pts) >= 2:
            anchors = [self._anchor_at(QPointF(pts[0][0], pts[0][1])),
                       self._anchor_at(QPointF(pts[-1][0], pts[-1][1]))]
            self.line_done.emit(pts, anchors)

    # ---------- 绘制捕捉 ----------
    def _grid_snap(self, pos):
        step = max(4, int(self.grid_step))
        bounds = self._paper_bounds()
        x = round(pos.x() / step) * step
        y = round(pos.y() / step) * step
        x = max(bounds.left(), min(bounds.right(), x))
        y = max(bounds.top(), min(bounds.bottom(), y))
        return QPointF(x, y)

    def _cable_point_near(self, pos, tol=10.0):
        """已画电缆的端点 / 折点，用于把两次绘制精确接上。"""
        best = None
        for b in self.bundles:
            for pt in b.get("points") or []:
                try:
                    d = math.hypot(pt[0] - pos.x(), pt[1] - pos.y())
                except (TypeError, ValueError, IndexError):
                    continue
                if d <= tol and (best is None or d < best[0]):
                    best = (d, QPointF(float(pt[0]), float(pt[1])))
        return best[1] if best else None

    def _snap_draw_point(self, pos):
        """落点捕捉优先级：插头图片中心 → 图片边缘 → 已有电缆端点/折点 → 网格。"""
        self._snap_kind = None
        pt, _anchor = self._connect_near(pos)
        if pt is not None:
            self._snap_kind = "center" if (_anchor and float(_anchor.get("rx", 0)) == 0.5
                                           and float(_anchor.get("ry", 0)) == 0.5) \
                else "edge"
            return QPointF(pt)
        pt = self._cable_point_near(pos)
        if pt is not None:
            self._snap_kind = "cable"
            return pt
        self._snap_kind = "grid"
        return self._grid_snap(pos)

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
                    if join == "append":
                        a["points"] = [list(p) for p in pa] + [list(p) for p in pb[1:]]
                        if b.get("anchor_end"):
                            a["anchor_end"] = dict(b["anchor_end"])
                    else:
                        a["points"] = [list(p) for p in pb[:-1]] + [list(p) for p in pa]
                        if b.get("anchor_start"):
                            a["anchor_start"] = dict(b["anchor_start"])
                    a.pop("seg_lengths", None)
                    a.pop("break_fracs", None)
                    del self.bundles[j]
                    changed = merged = True
                    break
                if changed:
                    break
        if merged:
            for b in self.bundles:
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
        cuts = [f for f in fracs if 0.0 < f < 1.0]
        bounds = [0.0] + cuts + [1.0]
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
        """校正 seg_lengths 数量与分段数一致；返回是否有改动。"""
        n = len(self.break_fracs(bundle)) + 1
        lens = list(bundle.get("seg_lengths") or [])
        if len(lens) != n:
            lens = [None] * n
            bundle["seg_lengths"] = lens
            return True
        bundle["seg_lengths"] = lens
        return False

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


    # ---------- 绘制 ----------
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 线束图是独立图纸：只有外围灰底 + 纸张白底，不渲染任何原理图内容
        p.fillRect(self.rect(), QColor(DESK_COLOR))
        paper = self.frame_rect()
        p.fillRect(paper, QColor(PAGE_COLOR))
        if self.grid_visible:
            self._paint_grid(p)
        self._paint_frame(p)
        self._paint_bundles(p)
        self._paint_preview(p)
        if self._snap_pt is not None:
            # 吸附视觉反馈：中心吸附画高亮环 + 实心点，其它吸附画方框
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            if self._snap_kind == "center":
                p.setPen(QPen(QColor("#1565c0"), 2.0))
                p.setBrush(QColor(21, 101, 192, 60))
                p.drawEllipse(self._snap_pt, 10.0, 10.0)
                p.setBrush(QColor("#0d47a1"))
                p.drawEllipse(self._snap_pt, 4.0, 4.0)
            else:
                p.setPen(QPen(QColor("#1565c0"), 2.0))
                p.setBrush(QColor(33, 150, 243, 70))
                p.drawRect(QRectF(self._snap_pt.x() - 6, self._snap_pt.y() - 6, 12, 12))
        p.end()

    def _paint_grid(self, p):
        """纸张内框网格：按设置的间距画细线，每 5 格一条主线。"""
        rect = self.frame_rect().adjusted(FRAME_INSET + 2, FRAME_INSET + 2,
                                          -FRAME_INSET - 2, -FRAME_INSET - 2)
        step = max(4, int(self.grid_step))
        if rect.width() < step or rect.height() < step:
            return
        p.save()
        p.setClipRect(rect)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        x = rect.left()
        i = 0
        while x <= rect.right():
            p.setPen(QPen(QColor(GRID_MAJOR_COLOR if i % GRID_MAJOR == 0
                                 else GRID_MINOR_COLOR), 1.0))
            p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += step
            i += 1
        y = rect.top()
        i = 0
        while y <= rect.bottom():
            p.setPen(QPen(QColor(GRID_MAJOR_COLOR if i % GRID_MAJOR == 0
                                 else GRID_MINOR_COLOR), 1.0))
            p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += step
            i += 1
        p.restore()

    def _paint_frame(self, p):
        rect = self.frame_rect()
        if rect.width() < 8 or rect.height() < 8:
            return
        fw, fh = int(self.frame_w), int(self.frame_h)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setPen(QPen(QColor("#000000"), 2.0))
        p.drawRect(rect)
        inner = rect.adjusted(FRAME_INSET, FRAME_INSET, -FRAME_INSET, -FRAME_INSET)
        p.setPen(QPen(QColor("#000000"), 1.0))
        p.drawRect(inner)
        f = QFont()
        f.setPointSizeF(8.0)
        p.setFont(f)
        p.setPen(QColor("#000000"))
        # 图框尺寸：内部按像素，显示单位为 mm
        p.drawText(QRectF(inner.left() + 4, inner.bottom() - 18,
                          inner.width() - 8, 16),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   f"{fw / harness_config.PX_PER_MM:g}×"
                   f"{fh / harness_config.PX_PER_MM:g} mm")
        # 右下角标题栏：内容可在设置中修改
        tb_w = min(inner.width() - 8, max(280.0, inner.width() * 0.45))
        tb_h = min(inner.height() - 8, 92.0)
        tb = QRectF(inner.right() - tb_w, inner.bottom() - tb_h, tb_w, tb_h)
        p.drawRect(tb)
        p.drawLine(QPointF(tb.left(), tb.top() + 28), QPointF(tb.right(), tb.top() + 28))
        p.drawLine(QPointF(tb.left(), tb.bottom() - 28),
                   QPointF(tb.right(), tb.bottom() - 28))
        p.drawLine(QPointF(tb.left(), tb.top() + 28 + (tb.height() - 56) / 2.0),
                   QPointF(tb.right(), tb.top() + 28 + (tb.height() - 56) / 2.0))
        p.drawLine(QPointF(tb.left() + tb.width() * 0.55, tb.bottom() - 28),
                   QPointF(tb.left() + tb.width() * 0.55, tb.bottom()))
        fb = QFont()
        fb.setPointSizeF(9.0)
        fb.setBold(True)
        p.setFont(fb)
        p.drawText(tb.adjusted(6, 2, -6, -tb.height() + 28),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   harness_config.text("frame_project"))
        fs = QFont()
        fs.setPointSizeF(7.5)
        p.setFont(fs)
        mid_y = tb.top() + 28
        p.drawText(QRectF(tb.left() + 6, mid_y + 2, tb.width() - 12, 22),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   i18n.tr("图号: ") + harness_config.text("frame_no"))
        line_y = mid_y + (tb.height() - 56) / 2.0
        p.drawText(QRectF(tb.left() + 6, line_y + 2, tb.width() - 12, 20),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   i18n.tr("设计: ") + harness_config.text("frame_designer"))
        by = tb.bottom() - 28
        p.drawText(QRectF(tb.left() + 6, by + 2, tb.width() * 0.55 - 8, 22),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   i18n.tr("审核: ") + harness_config.text("frame_checker"))
        p.drawText(QRectF(tb.left() + tb.width() * 0.55 + 6, by + 2,
                          tb.width() * 0.45 - 10, 22),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   i18n.tr("日期: ") + harness_config.text("frame_date"))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    def _paint_bundles(self, p):
        f = QFont()
        f.setPointSizeF(7.2)
        p.setFont(f)
        fm = QFontMetricsF(f)
        matched = False
        for bundle in self.bundles:
            pts = bundle.get("points") or []
            if len(pts) < 2:
                continue
            hit = self.bundle_wires(bundle) & self.selected_wires
            highlighted = bool(hit)
            matched = matched or highlighted
            auto = bool(bundle.get("auto"))
            if highlighted:
                pen = QPen(QColor(HIGHLIGHT_COLOR), 4.0)
            elif auto:
                # 自动生成的电缆用蓝色虚线，与手画电缆（黑色实线）区分
                pen = QPen(QColor("#1565c0"), 1.4, Qt.PenStyle.DashLine)
            else:
                pen = QPen(QColor(BUNDLE_COLOR), 1.6)
            segments = self.bundle_segments(bundle)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            for sub, _mid, _length in segments:
                for i in range(len(sub) - 1):
                    p.drawLine(QPointF(sub[i][0], sub[i][1]),
                               QPointF(sub[i + 1][0], sub[i + 1][1]))
            # 中断点：空心圆 + 斜杠，提示电缆在此断开
            for bp in self.break_points(bundle):
                p.setPen(QPen(QColor("#000000"), 1.2))
                p.setBrush(QColor("#ffffff"))
                p.drawEllipse(bp, 4.0, 4.0)
                p.drawLine(QPointF(bp.x() - 3.0, bp.y() + 3.0),
                           QPointF(bp.x() + 3.0, bp.y() - 3.0))
            # 连接点：端点锚定到插头图片中心 / 边缘 → 画实心点
            for key, end in (("anchor_start", pts[0]), ("anchor_end", pts[-1])):
                ep = self.anchor_point(bundle.get(key))
                if ep is None:
                    ep = QPointF(end[0], end[1])
                    if not any(math.hypot(ep.x() - c.x(), ep.y() - c.y()) < 2.0
                               for c in self.card_centers()):
                        continue
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#000000"))
                p.drawEllipse(ep, 3.0, 3.0)
            # 线号/线色标注放在第一段中点，长度标注逐段绘制
            anchors = [mid for _sub, mid, _l in segments if mid is not None]
            self._paint_annotation(p, bundle, fm, anchors[0] if anchors else None)
            for sub, mid, length in segments:
                if mid is None:
                    continue
                self._paint_segment_length(p, mid, length, fm)
            if highlighted:
                self._paint_selected_note(p, bundle, fm, sorted(hit))
        if self.selected_wires and not matched:
            p.setPen(QPen(QColor(HIGHLIGHT_COLOR), 1.0))
            p.setBrush(QColor(255, 255, 255, 210))
            text = i18n.tr("选中的线尚未加入任何电缆：请在电缆标注里勾选这些线号")
            w = min(self.width() - 24, fm.horizontalAdvance(text) + 16)
            p.drawRect(QRectF(12, 30, w, 22))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawText(QRectF(20, 30, w - 16, 22),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    def _paint_segment_length(self, p, mid, length, fm):
        """分段长度：已标注显示数值，未标注显示红色“—”（提示需要输入）。"""
        if length is not None:
            text = f"{length:g} mm"
            color = QColor("#000000")
        else:
            text = "—"
            color = QColor(HIGHLIGHT_COLOR)
        tw = fm.horizontalAdvance(text) + 8
        th = fm.height() + 2
        box = QRectF(mid.x() + 6.0, mid.y() - th - 2.0, tw, th)
        p.setPen(QPen(color, 1.0))
        p.setBrush(QColor("#ffffff"))
        p.drawRect(box)
        p.setBrush(Qt.BrushStyle.NoBrush)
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
        p.setPen(QPen(QColor(HIGHLIGHT_COLOR), 1.0))
        p.setBrush(QColor("#ffffff"))
        p.drawRect(box)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawText(box.adjusted(5, 0, -5, 0),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    def _paint_annotation(self, p, bundle, fm, mid=None):
        des = str(bundle.get("wire") or "").strip()
        color = str(bundle.get("annot_color") or "").strip()
        width = bundle.get("annot_width")
        if not (des or color or width):
            return
        if mid is None:
            mid = self.bundle_midpoint(bundle)
        if mid is None:
            return
        if color:
            lines = [des or i18n.tr("（无线号）"), color]
        else:
            lines = [des] if des else []
        if width not in (None, ""):
            try:
                lines.append(f"{float(width):g}")
            except (TypeError, ValueError):
                lines.append(str(width))
        lines = [ln for ln in lines if ln]
        if not lines:
            return
        p.setPen(QPen(QColor("#000000"), 1.3))
        p.drawLine(QPointF(mid.x() - 4.0, mid.y() + 4.0),
                   QPointF(mid.x() + 4.0, mid.y() - 4.0))
        th = fm.height()
        tw = max(fm.horizontalAdvance(t) for t in lines)
        left = mid.x() + 7.0
        top = mid.y() - th * len(lines) / 2.0
        p.setPen(QColor("#000000"))
        for i, t in enumerate(lines):
            p.drawText(QRectF(left, top + th * i, tw + 4.0, th),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, t)

    def _paint_preview(self, p):
        if not self._points:
            if self._snap_pt is None:
                return
        if len(self._points) >= 2:
            p.setPen(QPen(QColor("#000000"), 1.2))
            for i in range(len(self._points) - 1):
                p.drawLine(QPointF(self._points[i][0], self._points[i][1]),
                           QPointF(self._points[i + 1][0], self._points[i + 1][1]))
        if self._points and self._cursor is not None:
            p.setPen(QPen(QColor("#000000"), 1.2, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(self._points[-1][0], self._points[-1][1]),
                       QPointF(self._cursor.x(), self._cursor.y()))
        if self._points:
            p.setPen(QPen(QColor("#000000"), 2.0))
            p.drawEllipse(QPointF(self._points[0][0], self._points[0][1]), 3, 3)

    # ---------- 鼠标 / 键盘 ----------
    def mousePressEvent(self, event):
        if self.interaction == "draw":
            if event.button() == Qt.MouseButton.LeftButton:
                pos = self._snap_pt if self._snap_pt is not None \
                    else self._snap_draw_point(event.position())
                self._points.append([pos.x(), pos.y()])
                self._cursor = event.position()
                self.setFocus()
                self.update()
                event.accept()
                return
            if event.button() == Qt.MouseButton.RightButton and self._points:
                self._finish_line()
                event.accept()
                return
        elif self.interaction == "length":
            if event.button() == Qt.MouseButton.LeftButton:
                found = self._segment_at(event.position())
                if found is not None:
                    bi, si, _pt = found
                    self.segment_picked.emit(bi, si)
                event.accept()
                return
        elif event.button() == Qt.MouseButton.LeftButton:
            # 空白处左键：取消卡片选中
            self.clear_selection()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self.interaction == "draw" and event.button() == Qt.MouseButton.LeftButton \
                and self._points:
            self._finish_line()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if self.interaction == "draw":
            # 捕捉：插头图片边缘/中心 → 已有电缆端点/折点 → 网格
            pt = self._snap_draw_point(event.position())
            self._snap_pt = pt
            self._cursor = QPointF(pt)
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._cursor is not None or self._snap_pt is not None:
            self._cursor = None
            self._snap_pt = None
            self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event):
        if self.interaction == "draw" and self._points:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._finish_line()
                event.accept()
                return
            if event.key() == Qt.Key.Key_Escape:
                self._points = []
                self._cursor = None
                self._snap_pt = None
                self.update()
                event.accept()
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        found = self._segment_at(QPointF(event.pos()))
        if found is None:
            return
        bi, si, _pt = found
        if bi < 0 or bi >= len(self.bundles):
            return
        menu = QMenu(self)
        act_edit = menu.addAction(i18n.tr("编辑电缆标注…"))
        act_clear_seg = menu.addAction(i18n.tr("清除该段长度"))
        act_clear = menu.addAction(i18n.tr("清除电缆标注"))
        act_del = menu.addAction(i18n.tr("删除该电缆"))
        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        b = self.bundles[bi]
        if chosen == act_edit:
            self.bundle_edit_requested.emit(bi)
        elif chosen == act_clear_seg:
            lens = list(b.get("seg_lengths") or [])
            if 0 <= si < len(lens):
                lens[si] = None
                b["seg_lengths"] = lens
                self.update()
                self.bundles_changed.emit()
        elif chosen == act_clear:
            b["wire"] = ""
            b.pop("annot_color", None)
            b.pop("annot_width", None)
            self.update()
            self.bundles_changed.emit()
        elif chosen == act_del:
            del self.bundles[bi]
            self.update()
            self.bundles_changed.emit()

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


class HarnessWindow(QMainWindow):
    """线束图独立窗口：左树列出柜外零部件与柜子插头，拖到右侧生成卡片。"""

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle(i18n.tr("线束图"))
        self.resize(1400, 900)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._wire_map = {}
        self._tag_map = {}
        self._cards = []
        self._pending_cards = []
        self._selected_wire = ""
        self._draw_btn = None
        self._loading = True
        self._tree_quiet = False
        self._doc = {"version": DOC_VERSION, "active": "", "harnesses": []}
        self._active_id = ""
        # 最近一次“设置”里的图框值，避免仅调网格时重置自定义图框
        self._frame_cfg_seen = (harness_config.num("frame_w"),
                                harness_config.num("frame_h"))

        self._build_ui()
        self._doc = self._load_doc()
        self._active_id = self._doc["active"]
        entry = self._active_harness() or self._doc["harnesses"][0]
        self._selected_wire = entry["selected_wire"]
        self.canvas.set_selected_wires(entry.get("selected_wires") or [])
        self._pending_cards = entry["cards"]
        self.canvas.set_frame_size(entry["frame_w"], entry["frame_h"])
        self.sp_frame_w.blockSignals(True)
        self.sp_frame_h.blockSignals(True)
        self.sp_frame_w.setValue(round(harness_config.px_to_mm(entry["frame_w"])))
        self.sp_frame_h.setValue(round(harness_config.px_to_mm(entry["frame_h"])))
        self.sp_frame_w.blockSignals(False)
        self.sp_frame_h.blockSignals(False)
        self.canvas.set_bundles(entry["bundles"])
        self._populate_harness_combo()
        self.refresh()
        self._loading = False
        self._update_hint()
        # 线束模式自动刷新工程数据，无需手动点“刷新”
        self._timer = QTimer(self)
        self._timer.setInterval(4000)
        self._timer.timeout.connect(self._auto_refresh)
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
        bar.addWidget(QLabel("图框"))
        self.sp_frame_w = QSpinBox()
        self.sp_frame_w.setRange(50, FRAME_MAX)
        self.sp_frame_w.setSingleStep(1)
        self.sp_frame_w.setSuffix(" mm")
        self.sp_frame_w.setToolTip("直接输入图框宽度（mm），自动生成图框")
        bar.addWidget(self.sp_frame_w)
        bar.addWidget(QLabel("×"))
        self.sp_frame_h = QSpinBox()
        self.sp_frame_h.setRange(50, FRAME_MAX)
        self.sp_frame_h.setSingleStep(1)
        self.sp_frame_h.setSuffix(" mm")
        self.sp_frame_h.setToolTip("直接输入图框高度（mm），自动生成图框")
        bar.addWidget(self.sp_frame_h)
        self.btn_draw = QToolButton()
        self.btn_draw.setText("电缆绘制")
        self.btn_draw.setCheckable(True)
        self.btn_draw.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_draw.setIcon(self._cable_icon())
        self.btn_draw.setToolTip("电缆绘制：左键依次落点，双击 / 右键 / Enter 完成；端点捕捉网格与插头")
        bar.addWidget(self.btn_draw)
        self.btn_length = QPushButton("输入线束长度")
        self.btn_length.setCheckable(True)
        self.btn_length.setToolTip("点击对应电缆分段，输入该段长度 mm")
        bar.addWidget(self.btn_length)
        self.cb_grid = QCheckBox("网格")
        self.cb_grid.setChecked(bool(harness_config.num("grid_on")))
        self.cb_grid.setToolTip("显示/隐藏图纸网格（间距可在“设置…”里调整）")
        bar.addWidget(self.cb_grid)
        self.btn_settings = QPushButton("设置…")
        self.btn_settings.setToolTip("打开线束图设置（表格列数、图框尺寸、网格等）")
        bar.addWidget(self.btn_settings)
        self.btn_export_pdf = QPushButton("导出 PDF")
        self.btn_export_pdf.setToolTip("按当前图框尺寸导出 PDF（只有纸张范围）")
        bar.addWidget(self.btn_export_pdf)
        self.btn_export_dxf = QPushButton("导出 DXF")
        self.btn_export_dxf.setToolTip("导出可在 CAD 中打开的 DXF（电缆线/插头/长度标注）")
        bar.addWidget(self.btn_export_dxf)
        bar.addStretch(1)
        self.lbl_hint = QLabel("")
        bar.addWidget(self.lbl_hint)
        outer.addLayout(bar)

        split = QSplitter(Qt.Orientation.Horizontal, central)
        outer.addWidget(split, 1)

        left = QWidget(split)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(4, 4, 6, 4)
        nav = QHBoxLayout()
        nav.addWidget(QLabel("线束图"))
        self.cb_harness = QComboBox()
        self.cb_harness.setToolTip("切换线束图；各线束的卡片、线束与图框尺寸独立保存")
        nav.addWidget(self.cb_harness, 1)
        self.btn_new_harness = QPushButton("新建线束")
        self.btn_new_harness.setToolTip("新增一份线束图并切换到该线束")
        nav.addWidget(self.btn_new_harness)
        lv.addLayout(nav)
        tip = QLabel("柜外零部件 / 柜子插头\n拖动插头到右侧图中")
        tip.setWordWrap(True)
        lv.addWidget(tip)
        self.tree = _HarnessTree(left)
        lv.addWidget(self.tree, 1)
        split.addWidget(left)

        middle = QWidget(split)
        mv = QVBoxLayout(middle)
        mv.setContentsMargins(0, 0, 6, 0)
        # 画布不能先挂到普通父控件上，否则 QGraphicsScene.addWidget 无法嵌入，
        # 视图里只会看到一片空白（图框/网格/插头都画不出来）
        self.canvas = _HarnessCanvas()
        self.view = _HarnessView(self.canvas, middle)
        # 视图底色与画布外围一致，避免纸张右侧出现另一种灰色块
        self.view.setBackgroundBrush(QColor(DESK_COLOR))
        mv.addWidget(self.view, 1)
        split.addWidget(middle)

        right = QWidget(split)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 4, 4, 4)
        rv.addWidget(QLabel("原理图的线（选中即高亮所在电缆）"))
        self.ed_wire_filter = QLineEdit()
        self.ed_wire_filter.setPlaceholderText("搜索线号 / 插头 / 引脚")
        rv.addWidget(self.ed_wire_filter)
        self.lst_wires = QTreeWidget(right)
        self.lst_wires.setHeaderHidden(True)
        self.lst_wires.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        rv.addWidget(self.lst_wires, 1)
        row = QHBoxLayout()
        self.lbl_wire_info = QLabel("")
        self.lbl_wire_info.setWordWrap(True)
        row.addWidget(self.lbl_wire_info, 1)
        self.btn_wire_refresh = QPushButton("刷新列表")
        self.btn_wire_refresh.setToolTip("重新读取原理图连线（在原理图连线后点此刷新）")
        row.addWidget(self.btn_wire_refresh)
        rv.addLayout(row)
        self.btn_wire_refresh.clicked.connect(self._on_wire_refresh)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setSizes([250, 880, 270])

        self.canvas.connector_dropped.connect(self._add_card)
        self.canvas.line_done.connect(self._on_line_done)
        self.canvas.segment_picked.connect(self._on_segment_picked)
        self.canvas.bundle_edit_requested.connect(self._edit_bundle)
        self.canvas.bundles_changed.connect(self._on_bundles_changed)
        self.btn_export_pdf.clicked.connect(self._export_pdf)
        self.btn_export_dxf.clicked.connect(self._export_dxf)
        self.btn_settings.clicked.connect(self._open_settings)
        self.cb_grid.toggled.connect(self.canvas.set_grid_visible)
        self.btn_draw.toggled.connect(self._on_draw_toggled)
        self.btn_length.toggled.connect(self._on_length_toggled)
        self.sp_frame_w.valueChanged.connect(self._on_frame_changed)
        self.sp_frame_h.valueChanged.connect(self._on_frame_changed)
        self.lst_wires.itemSelectionChanged.connect(self._on_wire_selection)
        self.ed_wire_filter.textChanged.connect(self._filter_wire_tree)
        self.cb_harness.currentIndexChanged.connect(self._on_harness_changed)
        self.btn_new_harness.clicked.connect(self._on_new_harness)

    # ---------- 数据 ----------
    def _build_wire_map(self):
        """(part_id, connector_id, pin_key) → {designation, width, color}。"""
        out = {}
        try:
            pages = self.db.list_pages()
        except Exception:
            return out
        for page in pages:
            el_by_uid = {}
            for el in page.get("elements") or []:
                uid = el.get("uid")
                if uid:
                    el_by_uid[uid] = el
            for w in page.get("wires") or []:
                for side in ("a", "b"):
                    ref = w.get(side) or {}
                    el = el_by_uid.get(ref.get("el"))
                    if el is None:
                        continue
                    info = {
                        "designation": w.get("wire_designation") or "",
                        "width": w.get("line_width"),
                        "color": w.get("color") or "",
                    }
                    key = (el.get("part_id"), el.get("connector_id"), ref.get("pin"))
                    prev = out.get(key)
                    if prev is None or not prev.get("designation"):
                        out[key] = info
                    # 整件放置的元素 connector_id 为空，而线束卡片按插头分组：
                    # 再登记一个“不限插头”的兜底键，保证表格能取到线号。
                    out.setdefault((el.get("part_id"), None, ref.get("pin")), info)
        return out

    def _connector_entries(self):
        """返回 [(part_id, part_name, connector_id, part, connector)]。"""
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
            for conn in self._connectors_of_part(p, dev):
                out.append((part["id"], name, conn.get("id"), part, conn))
        if mode != "none":
            for cab in self.db.list_cabinets():
                if none_id is not None and cab["id"] == none_id:
                    continue
                body = next((p for p in parts
                             if p.get("kind") == "cabinet"
                             and p.get("link_cabinet_id") == cab["id"]), None)
                if body is None:
                    continue
                part, dev = self.db.get_part_context(body["id"])
                if not part or not dev:
                    continue
                name = cab.get("name") or part.get("name") or ""
                for conn in self._connectors_of_part(body, dev):
                    out.append((body["id"], name, conn.get("id"), part, conn))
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

    def _pin_wire(self, part_id, connector_id, pin):
        if pin is None:
            return {}
        return (self._wire_map.get((part_id, connector_id, pin))
                or self._wire_map.get((part_id, None, pin)) or {})

    def _auto_wire_for_anchors(self, anchors):
        """按两端锚点推导线号：优先用原理图里两插头之间的线，其次单端唯一线。"""
        anchors = [a if isinstance(a, dict) else None for a in (anchors or [])]
        if len(anchors) != 2:
            return ""
        keys, pins = [], []
        for a in anchors:
            if a is None:
                keys.append(None)
                pins.append(None)
            else:
                keys.append((a.get("part_id"), a.get("connector_id")))
                pins.append(a.get("pin"))

        # 任一端已经不在图上的插头（端点离开）→ 无法推断，清空而不是沿用另一端
        if keys[0] is None or keys[1] is None:
            return ""
        valid = {(c.part_id, c.connector_id) for c in self._cards}
        for k in keys:
            if k is not None and tuple(k) not in valid:
                return ""

        if keys[0] and keys[1]:
            pair = {tuple(keys[0]), tuple(keys[1])}
            hits = []
            for c in self._schematic_connections():
                if {tuple(c["a"]), tuple(c["b"])} != pair:
                    continue
                if pins[0] is not None or pins[1] is not None:
                    forward = (pins[0] == c["pin_a"] and pins[1] == c["pin_b"])
                    reverse = (pins[0] == c["pin_b"] and pins[1] == c["pin_a"])
                    if not (forward or reverse):
                        continue
                hits.append(c["designation"])
            if len(set(hits)) == 1:
                return hits[0]
            if hits and pins[0] is None and pins[1] is None:
                return hits[0]
        for key, pin in zip(keys, pins):
            if key is None:
                continue
            w = self._pin_wire(key[0], key[1], pin)
            if w.get("designation"):
                return str(w["designation"])
            if pin is None:
                names = set()
                for (pid, cid, _p), info in self._wire_map.items():
                    if (pid, cid) == tuple(key) and info.get("designation"):
                        names.add(str(info["designation"]))
                if len(names) == 1:
                    return next(iter(names))
        return ""

    def _sync_auto_wires(self):
        """未手改的电缆按锚点自动同步线号；端点失效（插头删除）则清空。"""
        changed = False
        for b in self.canvas.bundles:
            if b.get("wire_manual"):
                continue
            auto = self._auto_wire_for_anchors(
                [b.get("anchor_start"), b.get("anchor_end")])
            old = str(b.get("wire") or "")
            if auto and auto != old:
                b["wire"] = auto
                b["wires"] = [auto]
                changed = True
            elif not auto and old and not b.get("auto"):
                # 端点离开插头 → 清空自动线号（自动生成的电缆保留原线号）
                b["wire"] = ""
                b["wires"] = []
                changed = True
        if changed:
            self.canvas.update()

    def _auto_cables_from_schematic(self):
        """拖入插头后，按原理图已连接的线自动生成电缆（落点=两插头中心）。"""
        conns = self._schematic_connections()
        if not conns:
            return 0
        groups = {}
        for c in conns:
            pair = frozenset((tuple(c["a"]), tuple(c["b"])))
            groups.setdefault(pair, []).append(c)
        existing = set()
        for b in self.canvas.bundles:
            keys = set()
            for k in ("anchor_start", "anchor_end"):
                a = b.get(k) or {}
                keys.add((a.get("part_id"), a.get("connector_id")))
            for name in _HarnessCanvas.bundle_wires(b):
                existing.add((frozenset(keys), str(name)))
        added = 0
        for pair, items in groups.items():
            cards = {k: self.canvas.card_for(*k) for k in pair}
            if any(c is None for c in cards.values()):
                continue
            n = len(items)
            for idx, c in enumerate(items):
                if (pair, str(c["designation"])) in existing:
                    continue
                ca, cb = cards[tuple(c["a"])], cards[tuple(c["b"])]
                ra, rb = QRectF(ca.image.geometry()), QRectF(cb.image.geometry())
                pa, pb = QPointF(ra.center()), QPointF(rb.center())
                dx, dy = pb.x() - pa.x(), pb.y() - pa.y()
                ln = math.hypot(dx, dy)
                off = (idx - (n - 1) / 2.0) * 16.0
                perp = QPointF(-dy / ln * off, dx / ln * off) if ln > 0.1 \
                    else QPointF(off, 0)
                pa += perp
                pb += perp

                def _anc(card, rect, pt, pin):
                    return {"part_id": card.part_id, "connector_id": card.connector_id,
                            "rx": max(0.0, min(1.0, (pt.x() - rect.left())
                                              / max(1.0, rect.width()))),
                            "ry": max(0.0, min(1.0, (pt.y() - rect.top())
                                              / max(1.0, rect.height()))),
                            "pin": pin}

                fracs = sorted({float(v) for v in (c.get("breaks") or [])
                                if isinstance(v, (int, float))})
                bundle = {
                    "uid": uuid.uuid4().hex,
                    "points": [[pa.x(), pa.y()], [pb.x(), pb.y()]],
                    "wire": str(c["designation"]),
                    "wires": [str(c["designation"])],
                    "wire_manual": False,
                    "auto": True,
                    "break_fracs": fracs,
                    "seg_lengths": [None] * (len(fracs) + 1),
                    "annot_color": DEFAULT_ANNOT_COLOR,
                    "annot_width": DEFAULT_ANNOT_WIDTH,
                    "anchor_start": _anc(ca, ra, pa, c.get("pin_a")),
                    "anchor_end": _anc(cb, rb, pb, c.get("pin_b")),
                }
                self.canvas.ensure_bundle_segments(bundle)
                self.canvas.add_bundle(bundle)
                existing.add((pair, str(c["designation"])))
                added += 1
        if added:
            self.canvas.sync_card_links()
            self.canvas.update()
            self._update_content_extent()
            if not self._loading:
                self._save_state()
            self.statusBar().showMessage(
                i18n.trf("已按原理图自动生成 {n} 条电缆", n=added), 4000)
        return added

    def _connector_info(self, part_id, connector_id):
        """读取卡片数据：标题（元件·零件·型号）、图示、四字段引脚行。"""
        part, dev = self.db.get_part_context(part_id)
        if not part or not dev:
            return None
        for conn in dev.get("connectors") or []:
            if conn.get("id") == connector_id:
                part_name = (part.get("name") or dev.get("name") or "")
                if part.get("kind") == "cabinet" and part.get("link_cabinet_id"):
                    cab = self.db.get_cabinet(part["link_cabinet_id"])
                    if cab:
                        part_name = cab.get("name") or part_name
                tag = (self._tag_map.get((part_id, connector_id))
                       or self._tag_map.get((part_id, None)) or "")
                element_name = str(tag or part_name or "").strip() or "—"
                # 零件名称：设备/零部件名称；与元件同名或为空时按“插头”
                part_kind = str(dev.get("name") or "").strip()
                if not part_kind or part_kind == element_name:
                    part_kind = i18n.tr("插头")
                # 插头型号：优先“线束端插头型号”，其次设备型号，
                # 插头名（如“插头1”）只作为最后的序号回退，不充当型号
                model = str(conn.get("model_wire") or "").strip()
                raw_model = str(conn.get("model") or "").strip()
                if not model and raw_model and not raw_model.startswith(i18n.tr("插头")):
                    model = raw_model
                if not model:
                    model = str(dev.get("part_number") or "").strip()
                if not model:
                    model = str(conn.get("plug_no") or "").strip()
                title = " · ".join([element_name, part_kind, model or "—"])
                try:
                    image = self.db.get_connector_image(connector_id)
                except Exception:
                    image = None
                rows = []
                for pin in conn.get("pins") or []:
                    key = (part_id, connector_id, pin.get("id"))
                    w = self._wire_map.get(key) or {}
                    if not w.get("designation"):
                        alt = self._wire_map.get((part_id, None, pin.get("id")))
                        if alt:
                            w = {**w, **{k: v for k, v in alt.items() if v}}
                    width = w.get("width")
                    width_text = "—"
                    if width not in (None, ""):
                        try:
                            width_text = f"{float(width):g}"
                        except (TypeError, ValueError):
                            width_text = str(width)
                    color_name = wire_color_name(w.get("color")) if w.get("color") else ""
                    rows.append([
                        _pin_label(pin) or "—",
                        str(w.get("designation") or "").strip() or "—",
                        width_text,
                        color_name or "—",
                        w.get("color") or "",
                    ])
                return title, image, rows
        return None

    def _all_wire_designations(self):
        names = set()
        try:
            for page in self.db.list_pages():
                for w in page.get("wires") or []:
                    d = str(w.get("wire_designation") or "").strip()
                    if d:
                        names.add(d)
        except Exception:
            pass
        for b in self.canvas.bundles:
            names |= _HarnessCanvas.bundle_wires(b)
        return sorted(names)

    def _next_wire_name(self):
        """自动生成下一个线号（W1、W2…）。"""
        import re
        max_num = 0
        for name in self._all_wire_designations():
            m = re.match(r"W(\d+)$", name)
            if m:
                max_num = max(max_num, int(m.group(1)))
        return f"W{max_num + 1}"

    def _break_fracs_map(self):
        """线号 → 原理图上该线的中断点比例（沿折线 0~1）。"""
        out = {}
        try:
            for page in self.db.list_pages():
                for w in page.get("wires") or []:
                    des = str(w.get("wire_designation") or "").strip()
                    if not des:
                        continue
                    fr = []
                    for v in w.get("break_fracs") or []:
                        try:
                            f = float(v)
                        except (TypeError, ValueError):
                            continue
                        if 0.02 < f < 0.98:
                            fr.append(round(f, 3))
                    if fr:
                        out[des] = sorted(set((out.get(des) or []) + fr))
        except Exception:
            pass
        return out

    def _break_fracs_for_wires(self, wires):
        """一条电缆的线号里，取中断点最多的那根线作为分段依据。"""
        mapping = self._break_fracs_map()
        best = []
        for des in wires or []:
            fr = mapping.get(str(des).strip()) or []
            if len(fr) > len(best):
                best = list(fr)
        return best

    def _sync_bundle_segments(self):
        """原理图新增中断点 → 电缆分段重算；被拆开的段长度清空（要求重新输入）。"""
        mapping = self._break_fracs_map()
        changed = False
        cleared = False
        for bundle in self.canvas.bundles:
            fr = []
            for des in self.canvas.bundle_wires(bundle):
                cand = mapping.get(des) or []
                if len(cand) > len(fr):
                    fr = list(cand)
            old = self.canvas.break_fracs(bundle)
            same = len(fr) == len(old) and all(
                abs(a - b) < 0.01 for a, b in zip(fr, old))
            if not same:
                bundle["break_fracs"] = list(fr)
                old_lens = list(bundle.get("seg_lengths") or [])
                bundle["seg_lengths"] = [None] * (len(fr) + 1)
                cleared = cleared or any(v is not None for v in old_lens)
                changed = True
            elif self.canvas.ensure_bundle_segments(bundle):
                changed = True
        if changed:
            self.canvas.update()
            if cleared and not self._loading:
                self.statusBar().showMessage(
                    i18n.tr("原理图新增中断点，受影响分段的长度已清空，请重新输入"), 5000)


    # ---------- 持久化 ----------
    def _clean_cards(self, raw_cards):
        """清洗卡片规格：位置/尺寸/图示缩放平移，字段与旧版一致。"""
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
            for key in ("image_w", "image_h", "table_w", "table_h", "table_cols"):
                val = _safe_int(c.get(key))
                if val:
                    spec[key] = val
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
            spec["table_folded"] = bool(c.get("table_folded"))
            cards.append(spec)
        return cards

    @staticmethod
    def _clean_anchor(raw):
        """清洗连线端点锚点（插头图片内的相对坐标，不涉及引脚）。"""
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
        anchor = {"part_id": pid, "connector_id": cid, "rx": rx, "ry": ry}
        pin = _safe_int(raw.get("pin"))
        if pin is not None:
            anchor["pin"] = pin
        return anchor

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
                    fracs.append(round(f, 3))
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
            if len(lens) != len(clean) + 1:
                if not lens and length > 0:
                    # 旧数据整束长度 → 第一段长度
                    lens = [length] + [None] * len(clean)
                else:
                    lens = [None] * (len(clean) + 1)
            item = {"uid": str(b.get("uid") or uuid.uuid4().hex),
                    "points": pts,
                    "wire": str(b.get("wire") or ""),
                    "wires": [str(n).strip() for n in (b.get("wires") or [])
                              if str(n or "").strip()],
                    "wire_manual": bool(b.get("wire_manual")),
                    "auto": bool(b.get("auto")),
                    "break_fracs": clean,
                    "seg_lengths": lens,
                    "annot_color": str(b.get("annot_color") or ""),
                    "annot_width": b.get("annot_width")}
            for key in ("anchor_start", "anchor_end"):
                anchor = self._clean_anchor(b.get(key))
                if anchor is not None:
                    item[key] = anchor
            bundles.append(item)
        return bundles

    def _clean_harness(self, raw, index):
        """清洗单条线束条目；缺字段时回退到默认值。"""
        raw = raw if isinstance(raw, dict) else {}
        item = {"id": str(raw.get("id") or uuid.uuid4().hex),
                "name": str(raw.get("name") or f"线束 {index + 1}"),
                "frame_w": harness_config.num("frame_w"),
                "frame_h": harness_config.num("frame_h"),
                "cards": [], "bundles": [], "selected_wire": "",
                "selected_wires": []}
        try:
            fw = int(raw.get("frame_w") or item["frame_w"])
            fh = int(raw.get("frame_h") or item["frame_h"])
            if 200 <= fw <= FRAME_MAX and 200 <= fh <= FRAME_MAX:
                item["frame_w"], item["frame_h"] = fw, fh
        except (TypeError, ValueError):
            pass
        item["cards"] = self._clean_cards(raw.get("cards"))
        item["bundles"] = self._clean_bundles(raw.get("bundles"))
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
        if data.get("version") == DOC_VERSION \
                and isinstance(data.get("harnesses"), list):
            raw_items = data["harnesses"]
        elif any(k in data for k in ("frame_w", "cards", "bundles", "selected_wire")):
            raw_items = [data]      # 旧格式：顶层就是单份线束状态
        doc = {"version": DOC_VERSION, "active": "", "harnesses": []}
        for i, raw in enumerate(raw_items or []):
            if isinstance(raw, dict):
                doc["harnesses"].append(self._clean_harness(raw, i))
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

    def _save_active_into_doc(self):
        """把运行时卡片/线束/图框/选中线号写回当前线束条目。"""
        entry = self._active_harness()
        if entry is None:
            return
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
            "table_cols": c.table._cols,
            "image_zoom": c.image.view_state()[0],
            "image_pan": c.image.view_state()[1],
            "scale": c.scale,
            "table_folded": c.table.is_folded(),
        } for c in self._cards]
        entry["bundles"] = [dict(b) for b in self.canvas.bundles]
        entry["selected_wires"] = sorted(self.canvas.selected_wires)
        entry["selected_wire"] = entry["selected_wires"][0] \
            if entry["selected_wires"] else ""

    def _save_state(self):
        if getattr(self, "_loading", False) or self.db is None:
            return
        self._save_active_into_doc()
        self._doc["version"] = DOC_VERSION
        self._doc["active"] = self._active_id
        try:
            self.db.set_setting(STATE_KEY,
                                json.dumps(self._doc, ensure_ascii=False))
        except Exception:
            pass

    # ---------- 多线束导航 ----------
    def _populate_harness_combo(self):
        self.cb_harness.blockSignals(True)
        self.cb_harness.clear()
        for h in self._doc.get("harnesses") or []:
            self.cb_harness.addItem(str(h.get("name") or "线束"), h.get("id"))
        idx = self.cb_harness.findData(self._active_id)
        if idx >= 0:
            self.cb_harness.setCurrentIndex(idx)
        self.cb_harness.blockSignals(False)

    def _on_harness_changed(self, index):
        if index < 0:
            return
        hid = self.cb_harness.itemData(index)
        if hid and str(hid) != self._active_id:
            self._activate_harness(str(hid))

    def _next_harness_name(self):
        return f"线束 {len(self._doc.get('harnesses') or []) + 1}"

    def _new_harness(self, name=None):
        entry = self._clean_harness(
            {"name": str(name or "").strip() or self._next_harness_name()},
            len(self._doc.get("harnesses") or []))
        self._doc.setdefault("harnesses", []).append(entry)
        self._activate_harness(entry["id"])
        return entry

    def _on_new_harness(self):
        name, ok = QInputDialog.getText(self, i18n.tr("新建线束"), i18n.tr("线束名称："),
                                        text=self._next_harness_name())
        if not ok:
            return
        self._new_harness(str(name).strip() or self._next_harness_name())

    def _clear_cards(self):
        for card in list(self._cards):
            self._remove_card(card)
        self._cards = []
        self._pending_cards = []

    def _activate_harness(self, hid):
        entry = next((h for h in self._doc.get("harnesses") or []
                      if h.get("id") == hid), None)
        if entry is None:
            return
        if self._active_harness() is not None:
            self._save_active_into_doc()
        self._active_id = entry["id"]
        self._doc["active"] = self._active_id
        # 切换期间禁止落盘，避免 _clear_cards 触发的保存把目标条目清空
        was_loading = self._loading
        self._loading = True
        try:
            self._clear_cards()
            self.canvas.set_frame_size(entry["frame_w"], entry["frame_h"])
            self.sp_frame_w.blockSignals(True)
            self.sp_frame_h.blockSignals(True)
            self.sp_frame_w.setValue(round(harness_config.px_to_mm(entry["frame_w"])))
            self.sp_frame_h.setValue(round(harness_config.px_to_mm(entry["frame_h"])))
            self.sp_frame_w.blockSignals(False)
            self.sp_frame_h.blockSignals(False)
            self.canvas.set_bundles(entry["bundles"])
            self._selected_wire = str(entry.get("selected_wire") or "")
            self.canvas.set_selected_wires(entry.get("selected_wires") or [])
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
        self.refresh()

    def refresh(self):
        """刷新工程数据（线号映射、树、线号列表）；原理图已删除的卡片同步移除。"""
        self._wire_map = self._build_wire_map()
        self._tag_map = self._build_tag_map()
        changed = False
        self._tree_quiet = True
        try:
            self._restore_pending_cards()
            for card in list(self._cards):
                info = self._connector_info(card.part_id, card.connector_id)
                if info is None:
                    # 原理图已删除该零部件/插头 → 线束图同步删除卡片
                    self._remove_card(card)
                else:
                    # 列数始终跟设置走（设置改了这里会重排已放置的表格）
                    card.table.set_columns(harness_config.num("table_cols"))
                    changed = card.apply_info(info) or changed
        finally:
            self._tree_quiet = False
        # 卡片尺寸/位置可能因重排变化，连线端点跟着重新锚定
        self.canvas.sync_card_links()
        self._sync_bundle_segments()
        self._sync_auto_wires()
        self._populate_tree()
        self._populate_wire_list()
        self.canvas.update()
        self._update_content_extent()
        self._update_hint()
        if changed and not self._loading:
            self.statusBar().showMessage(
                i18n.tr("线束图已同步原理图修改（插头 / 引脚 / 线号）"), 4000)

    def _used_connector_keys(self):
        """当前卡片 + 所有线束条目中出现过的 (part_id, connector_id)。"""
        used = set()
        for card in self._cards:
            used.add((card.part_id, card.connector_id))
        for h in self._doc.get("harnesses") or []:
            for c in h.get("cards") or []:
                pid = _safe_int(c.get("part_id"))
                cid = _safe_int(c.get("connector_id"))
                if pid is not None and cid is not None:
                    used.add((pid, cid))
        return used

    @staticmethod
    def _tint_tree_item(item, used_ok, text):
        """按“已放入线束图”绿 / “未放入”红着色并追加提示。"""
        color = QColor(USED_COLOR if used_ok else UNUSED_COLOR)
        for col in range(max(1, item.columnCount())):
            item.setForeground(col, color)
        item.setToolTip(0, f"{text}\n" + (i18n.tr("已放入线束图") if used_ok
                                          else i18n.tr("未放入线束图")))

    def _populate_tree(self):
        self.tree.clear()
        entries = self._connector_entries()
        used = self._used_connector_keys()
        mode = self.db.get_project_mode()
        outside = QTreeWidgetItem([i18n.tr("柜外零部件")])
        cabinet = QTreeWidgetItem([i18n.tr("柜子插头")])
        none_id = self.db.get_none_cabinet_id()
        cab_ids = set()
        for cab in self.db.list_cabinets():
            if none_id is None or cab["id"] != none_id:
                cab_ids.add(cab["id"])
        cab_parts = {p["id"] for p in self.db.list_project_parts()
                     if p.get("kind") == "cabinet"
                     and p.get("link_cabinet_id") in cab_ids}
        groups = {}
        part_keys = {}
        for part_id, part_name, connector_id, _part, conn in entries:
            target = cabinet if part_id in cab_parts else outside
            gk = (id(target), part_id)
            node = groups.get(gk)
            if node is None:
                node = QTreeWidgetItem(target, [part_name or i18n.tr("未命名")])
                node.setExpanded(True)
                groups[gk] = node
                part_keys[gk] = []
            part_keys[gk].append((part_id, connector_id))
            plug = plug_display_name(conn.get("model"), conn.get("plug_no")) \
                or i18n.tr("插头")
            female = conn.get("model_wire") or ""
            label = f"{plug}（{female}）" if female else str(plug)
            item = QTreeWidgetItem(node, [label])
            item.setData(0, Qt.ItemDataRole.UserRole, {
                "type": "connector",
                "part_id": part_id,
                "connector_id": connector_id,
                "label": f"{part_name} {label}",
            })
            self._tint_tree_item(item, (part_id, connector_id) in used,
                                 f"{part_name} {label}")
            # 插头节点下挂引脚：只有插头节点可拖入，引脚仅供展开查看
            for pin in conn.get("pins") or []:
                pin_item = QTreeWidgetItem(item, [_pin_label(pin) or i18n.tr("引脚")])
                pin_item.setData(0, Qt.ItemDataRole.UserRole, {"type": "pin"})
        # 零部件行：所有插头都已放入线束图才显示绿色
        for gk, node in groups.items():
            keys = part_keys.get(gk) or []
            if not keys:
                continue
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
        roots = [outside]
        if mode != "none":
            roots.append(cabinet)
        for root in roots:
            self.tree.addTopLevelItem(root)
            root.setExpanded(True)
            # 注意：必须先插入到树里再展开，否则子项仍保持折叠
            for i in range(root.childCount()):
                root.child(i).setExpanded(True)
        if outside.childCount() == 0:
            ph = QTreeWidgetItem(outside, [i18n.tr("（无柜外零部件）")])
            ph.setDisabled(True)
        if mode != "none" and cabinet.childCount() == 0:
            ph = QTreeWidgetItem(cabinet, [i18n.tr("（无柜子插头）")])
            ph.setDisabled(True)

    # ---------- 线号列表 ----------
    def _wire_rows(self):
        """原理图里所有已连接的线：按起点插头分组，记录两端插头-引脚与线色/线径。"""
        rows = []
        try:
            pages = self.db.list_pages()
        except Exception:
            return rows
        names = {}
        for part_id, part_name, cid, _part, conn in self._connector_entries():
            plug = plug_display_name(conn.get("model"), conn.get("plug_no")) \
                or i18n.tr("插头")
            tag = (self._tag_map.get((part_id, cid))
                   or self._tag_map.get((part_id, None)) or part_name)
            names[(part_id, cid)] = f"{tag}·{plug}"
            names.setdefault((part_id, None), f"{tag}·{plug}")
            for pin in conn.get("pins") or []:
                names.setdefault(("pin", part_id, cid, pin.get("id")),
                                 _pin_label(pin))

        def end_label(ref, el):
            if not ref or el is None:
                return "—"
            pid, cid = el.get("part_id"), el.get("connector_id")
            base = names.get((pid, cid)) or names.get((pid, None)) or "—"
            pin = names.get(("pin", pid, cid, ref.get("pin"))) \
                or str(ref.get("pin") or "?")
            return f"{base}:{pin}"

        for page in pages:
            by_uid = {}
            for el in page.get("elements") or []:
                by_uid[el.get("uid")] = el
            for w in page.get("wires") or []:
                a, b = w.get("a") or {}, w.get("b") or {}
                if not a or not b:
                    continue
                start = end_label(a, by_uid.get(a.get("el")))
                end = end_label(b, by_uid.get(b.get("el")))
                des = str(w.get("wire_designation") or "").strip()
                color = wire_color_name(w.get("color")) if w.get("color") else ""
                try:
                    width = f"{float(w.get('line_width')):g}"
                except (TypeError, ValueError):
                    width = ""
                meta = " / ".join(v for v in (color, width) if v)
                rows.append({
                    "name": des,
                    "group": start.split(":")[0],
                    "text": f"{des or i18n.tr('（未标注）')}   {start} → {end}"
                            + (f"   {meta}" if meta else ""),
                    "tip": f"{des or '—'}\n{start} → {end}\n{meta}",
                })
        rows.sort(key=lambda r: (r["group"], r["name"]))
        return rows

    def _populate_wire_list(self):
        self.lst_wires.blockSignals(True)
        self.lst_wires.clear()
        rows = self._wire_rows()
        cable_wires = set()
        for b in self.canvas.bundles:
            cable_wires |= _HarnessCanvas.bundle_wires(b)
        groups = {}
        for row in rows:
            root = groups.get(row["group"])
            if root is None:
                root = QTreeWidgetItem(self.lst_wires, [row["group"]])
                root.setExpanded(True)
                groups[row["group"]] = root
            text = row["text"] + ("    (已入电缆)" if row["name"] in cable_wires else "")
            item = QTreeWidgetItem(root, [text])
            item.setData(0, Qt.ItemDataRole.UserRole, row["name"])
            item.setToolTip(0, row["tip"])
        self.lst_wires.blockSignals(False)
        if not rows:
            ph = QTreeWidgetItem(self.lst_wires, [i18n.tr("（原理图中暂无已连接的线）")])
            ph.setFlags(Qt.ItemFlag.NoItemFlags)
            self.lbl_wire_info.setText(i18n.tr(
                "还没有可用的线：请先在原理图里把两根导线连起来，"
                "再点右侧“刷新列表”；选中线号即可在线束图里高亮对应电缆。"))
            self.lbl_wire_info.setStyleSheet("color:#c62828;")
        else:
            self.lbl_wire_info.setStyleSheet("")
        self._filter_wire_tree(self.ed_wire_filter.text())
        self._refresh_wire_selection()

    def _on_wire_refresh(self):
        """重新读取原理图连线与中断点，并刷新右侧列表 / 电缆分段。"""
        self.refresh()
        self.statusBar().showMessage(i18n.tr("已刷新原理图连线与电缆分段"), 4000)

    def _filter_wire_tree(self, text):
        text = str(text or "").strip().lower()
        for i in range(self.lst_wires.topLevelItemCount()):
            root = self.lst_wires.topLevelItem(i)
            visible = False
            for j in range(root.childCount()):
                child = root.child(j)
                hide = bool(text) and text not in child.text(0).lower()
                child.setHidden(hide)
                visible = visible or not hide
            root.setHidden(bool(text) and not visible)

    def _wire_items(self):
        for i in range(self.lst_wires.topLevelItemCount()):
            root = self.lst_wires.topLevelItem(i)
            for j in range(root.childCount()):
                yield root.child(j)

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
        for item in self.lst_wires.selectedItems():
            name = item.data(0, Qt.ItemDataRole.UserRole)
            if name:
                names.append(str(name))
        self.canvas.set_selected_wires(names)
        self._selected_wire = self.canvas.selected_wire
        self._save_state()
        if not names:
            self.lbl_wire_info.setText("")
            return
        mid = self.canvas.first_bundle_with_wires(names)
        if mid is not None:
            cables = sum(1 for b in self.canvas.bundles
                         if _HarnessCanvas.bundle_wires(b) & set(names))
            self.lbl_wire_info.setText(
                i18n.trf("已定位 {n} 根线，命中 {c} 条电缆", n=len(names), c=cables))
            self.view.centerOn(mid)
        else:
            self.lbl_wire_info.setText(
                i18n.tr("选中的线尚未加入任何电缆：请在电缆标注里勾选线号"))

    # ---------- 卡片 ----------
    def _make_card(self, part_id, connector_id, info, image_pos, table_pos,
                   spec=None):
        spec = spec or {}
        iw = spec.get("image_w") or harness_config.num("image_w")
        ih = spec.get("image_h") or harness_config.num("image_h")
        tw = spec.get("table_w") or harness_config.num("table_w")
        th = spec.get("table_h") or 0
        # 列数始终取设置里的“表格列数”，已放置的表格随设置重排
        cols = harness_config.num("table_cols")
        image = _CardImage(iw, ih, self.canvas)
        table = _CardTable(tw, cols, th, self.canvas)
        card = _HarnessCard(part_id, connector_id, image, table, self.canvas,
                            spec.get("scale", 1.0))
        table.remove_requested.connect(lambda c=card: self._remove_card(c))
        table.fold_requested.connect(lambda c=card: self._toggle_fold(c))
        image.on_moved = self._on_card_moved
        table.on_moved = self._on_card_moved
        image.on_resized = lambda _b, c=card: self._on_image_resized(c)
        table.on_resized = lambda _b, c=card: self._on_table_resized(c)
        card.apply_info(info)
        image.apply_view(spec.get("image_zoom", 1.0), spec.get("image_pan", [0, 0]))
        image.move(image_pos)
        table.move(table_pos)
        image.show()
        table.show()
        if spec.get("table_folded"):
            card.table.set_folded(True)
        card.update_offsets()
        self.canvas.register_image_block(image)
        self.canvas.register_card(card)
        self._cards.append(card)
        return card

    def _toggle_fold(self, card):
        card.set_folded(not card.table.is_folded())
        self._on_card_moved(card.table)

    def _on_image_resized(self, card):
        """拖动图片块右下角手柄 → 换算为整体缩放，引脚表同比跟随。"""
        card.on_image_resized()
        self._on_card_moved(card.image)

    def _on_table_resized(self, card):
        """拖动表格手柄改宽 → 更新缩放基准，之后整体缩放不再跳回旧宽度。"""
        card.base_tw = max(1.0, card.table.width() / max(1e-6, card.scale))
        card.update_offsets()
        self._on_card_moved(card.table)

    # ---------- 导出 ----------
    def _frame_pixmap(self):
        """按图框区域抓取画布（1:1 像素，不受视图缩放影响）。"""
        rect = self.canvas.frame_rect().toRect()
        return self.canvas.grab(rect)

    def _export_pdf(self):
        pm = self._frame_pixmap()
        if pm.isNull():
            QMessageBox.warning(self, i18n.tr("导出 PDF"), i18n.tr("图框为空，无法导出"))
            return
        path, _f = QFileDialog.getSaveFileName(
            self, i18n.tr("导出 PDF"), "线束图.pdf", "PDF (*.pdf)")
        if not path:
            return
        try:
            writer = QPdfWriter(path)
            writer.setPageSize(QPageSize(
                QSizeF(self.canvas.frame_w / harness_config.PX_PER_MM,
                       self.canvas.frame_h / harness_config.PX_PER_MM),
                QPageSize.Unit.Millimeter))
            writer.setPageMargins(QMarginsF(0, 0, 0, 0))
            writer.setResolution(300)
            p = QPainter(writer)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.drawPixmap(QRectF(0, 0, writer.width(), writer.height()),
                         pm, QRectF(pm.rect()))
            p.end()
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出 PDF"),
                                i18n.trf("导出失败：{e}", e=exc))
            return
        self.statusBar().showMessage(i18n.trf("已导出 PDF：{p}", p=path), 5000)

    # ---------- 导出 DXF ----------
    @staticmethod
    def _dxf_entity(out, kind, layer, coords, extra=None):
        """写一个 LINE / TEXT 实体（坐标 y 取负，便于 CAD 打开方向正确）。"""
        if kind == "LINE":
            x1, y1, x2, y2 = coords
            out.extend(["0", "LINE", "8", layer,
                        "10", f"{x1:.3f}", "20", f"{-y1:.3f}", "30", "0.0",
                        "11", f"{x2:.3f}", "21", f"{-y2:.3f}", "31", "0.0"])
        elif kind == "TEXT":
            x, y, height, value = coords
            out.extend(["0", "TEXT", "8", layer,
                        "10", f"{x:.3f}", "20", f"{-y:.3f}", "30", "0.0",
                        "40", f"{max(0.5, float(height)):.3f}", "1", str(value or "—")])

    def _dxf_layer_table(self):
        layers = (("FRAME", 7), ("CONNECTOR", 5), ("CABLE", 1), ("LENGTH", 3))
        out = ["0", "SECTION", "2", "TABLES",
               "0", "TABLE", "2", "LAYER", "70", str(len(layers))]
        for name, color in layers:
            out.extend(["0", "LAYER", "2", name, "70", "0", "62", str(color),
                        "6", "CONTINUOUS"])
        out.extend(["0", "ENDTAB", "0", "ENDSEC"])
        return out

    def _export_dxf(self):
        """把线束图导出为可在 CAD 打开的 DXF（电缆线 / 插头位置 / 分段长度标注）。"""
        path, _f = QFileDialog.getSaveFileName(
            self, i18n.tr("导出 DXF"), "线束图.dxf", "DXF (*.dxf)")
        if not path:
            return
        if not path.lower().endswith(".dxf"):
            path += ".dxf"
        out = ["0", "SECTION", "2", "HEADER",
               "9", "$ACADVER", "1", "AC1009",
               "9", "$DWGCODEPAGE", "3", "ANSI_936",
               "0", "ENDSEC"]
        out.extend(self._dxf_layer_table())
        out.extend(["0", "SECTION", "2", "BLOCKS", "0", "ENDSEC"])
        out.extend(["0", "SECTION", "2", "ENTITIES"])
        frame = self.canvas.frame_rect()
        inner = frame.adjusted(FRAME_INSET, FRAME_INSET, -FRAME_INSET, -FRAME_INSET)
        for r in (frame, inner):
            self._dxf_entity(out, "LINE", "FRAME",
                             (r.left(), r.top(), r.right(), r.top()))
            self._dxf_entity(out, "LINE", "FRAME",
                             (r.right(), r.top(), r.right(), r.bottom()))
            self._dxf_entity(out, "LINE", "FRAME",
                             (r.right(), r.bottom(), r.left(), r.bottom()))
            self._dxf_entity(out, "LINE", "FRAME",
                             (r.left(), r.bottom(), r.left(), r.top()))
        # 插头：有图 → 外框 + 标题；无图 → 两条对角线叉号（真实实体）
        for card in self._cards:
            rect = card.image.geometry()
            if card.image.has_image:
                self._dxf_entity(out, "LINE", "CONNECTOR",
                                 (rect.left(), rect.top(), rect.right(), rect.top()))
                self._dxf_entity(out, "LINE", "CONNECTOR",
                                 (rect.right(), rect.top(), rect.right(), rect.bottom()))
                self._dxf_entity(out, "LINE", "CONNECTOR",
                                 (rect.right(), rect.bottom(),
                                  rect.left(), rect.bottom()))
                self._dxf_entity(out, "LINE", "CONNECTOR",
                                 (rect.left(), rect.bottom(), rect.left(), rect.top()))
            else:
                self._dxf_entity(out, "LINE", "CONNECTOR",
                                 (rect.left(), rect.top(), rect.right(), rect.bottom()))
                self._dxf_entity(out, "LINE", "CONNECTOR",
                                 (rect.right(), rect.top(), rect.left(), rect.bottom()))
            self._dxf_entity(out, "TEXT", "CONNECTOR",
                             (rect.left() + 3, rect.top() + 14, 6,
                              str(getattr(card.table, "_title", "") or "")))
            # 引脚表位置也给一个外框，便于在 CAD 里对应
            trect = card.table.geometry()
            self._dxf_entity(out, "LINE", "CONNECTOR",
                             (trect.left(), trect.top(), trect.right(), trect.top()))
            self._dxf_entity(out, "LINE", "CONNECTOR",
                             (trect.right(), trect.top(), trect.right(), trect.bottom()))
            self._dxf_entity(out, "LINE", "CONNECTOR",
                             (trect.right(), trect.bottom(),
                              trect.left(), trect.bottom()))
            self._dxf_entity(out, "LINE", "CONNECTOR",
                             (trect.left(), trect.bottom(), trect.left(), trect.top()))
        # 电缆：每段折线逐条写成 LINE；分段长度逐段写 TEXT（未标段输出“—”）
        for bundle in self.canvas.bundles:
            for sub, mid, length in self.canvas.bundle_segments(bundle):
                for p, q in zip(sub, sub[1:]):
                    self._dxf_entity(out, "LINE", "CABLE",
                                     (p[0], p[1], q[0], q[1]))
                if mid is not None:
                    label = f"{length:g} mm" if length is not None else "—"
                    self._dxf_entity(out, "TEXT", "LENGTH",
                                     (mid.x() + 4, mid.y() - 4, 5, label))
            des = str(bundle.get("wire") or "").strip()
            first = self.canvas.bundle_segments(bundle)
            if des and first and first[0][1] is not None:
                self._dxf_entity(out, "TEXT", "CABLE",
                                 (first[0][1].x() + 4, first[0][1].y() + 14, 5, des))
        out.extend(["0", "ENDSEC", "0", "EOF"])
        try:
            with open(path, "w", encoding="gbk", errors="replace") as f:
                f.write("\n".join(out))
        except OSError as exc:
            QMessageBox.warning(self, i18n.tr("导出 DXF"),
                                i18n.trf("写入失败：{e}", e=exc))
            return
        lines = sum(1 for i in range(0, len(out) - 1)
                    if out[i] == "0" and out[i + 1] in ("LINE", "TEXT"))
        self.statusBar().showMessage(i18n.trf(
            "已导出 DXF（{n} 个实体）：{p}", n=lines, p=path), 6000)

    # ---------- 设置 ----------
    def _open_settings(self):
        win = self.parentWidget()
        while win is not None and not hasattr(win, "open_harness_settings"):
            win = win.parentWidget()
        if win is None:
            QMessageBox.information(self, i18n.tr("线束图设置"),
                                    i18n.tr("请在主窗口的“设置”里调整线束图参数"))
            return
        win.open_harness_settings()
        self.apply_harness_settings()

    def apply_harness_settings(self):
        """设置变更后立即反映到已打开的线束图。"""
        flag = bool(harness_config.num("grid_on"))
        self.cb_grid.blockSignals(True)
        self.cb_grid.setChecked(flag)
        self.cb_grid.blockSignals(False)
        self.canvas.set_grid_visible(flag)
        self.canvas.set_grid_step(
            harness_config.mm_to_px(harness_config.num("grid_step")))
        cols = harness_config.num("table_cols")
        for card in self._cards:
            card.table.set_columns(cols)
        # 图框尺寸只在设置里改过时才覆盖，避免调整网格时重置用户自定义图框
        cfg_frame = (harness_config.num("frame_w"), harness_config.num("frame_h"))
        if cfg_frame != self._frame_cfg_seen:
            self._frame_cfg_seen = cfg_frame
            self.canvas.set_frame_size(cfg_frame[0], cfg_frame[1])
            for sp, value in ((self.sp_frame_w, harness_config.px_to_mm(cfg_frame[0])),
                              (self.sp_frame_h, harness_config.px_to_mm(cfg_frame[1]))):
                sp.blockSignals(True)
                sp.setValue(value)
                sp.blockSignals(False)
        self.canvas.sync_card_links()
        self.view.sync_canvas()
        self._update_content_extent()
        self._update_hint()
        if not self._loading:
            self._save_state()

    def _cable_icon(self):
        """电缆绘制图标：蓝色折线 + 端点，明显区别于原理图的直线工具。"""
        pm = QPixmap(24, 24)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor("#1565c0"), 2.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        path = QPainterPath(QPointF(4.0, 18.0))
        path.lineTo(9.0, 7.0)
        path.lineTo(15.0, 17.0)
        path.lineTo(20.0, 5.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0d47a1"))
        for pt in (QPointF(4.0, 18.0), QPointF(20.0, 5.0)):
            p.drawEllipse(pt, 2.2, 2.2)
        p.end()
        return QIcon(pm)


    def _add_card(self, part_id, connector_id, pos):
        for card in self._cards:
            if card.part_id == part_id and card.connector_id == connector_id:
                card.image.raise_()
                card.table.raise_()
                return
        info = self._connector_info(part_id, connector_id)
        iw = harness_config.num("image_w")
        ih = harness_config.num("image_h")
        gap = harness_config.num("pair_gap")
        x = max(0, pos.x() - iw // 2)
        y = max(0, pos.y() - ih // 2)
        card = self._make_card(part_id, connector_id, info,
                               QPoint(x, y), QPoint(x, y + ih + gap))
        if card is not None:
            # 落点越界时夹进纸张内，避免“已放置但看不见”
            self.canvas.clamp_card_into_frame(card)
            # 拖入插头即可：按原理图已连接的线自动生成电缆
            self._auto_cables_from_schematic()
        self._update_content_extent()
        self._update_hint()
        if not self._tree_quiet:
            self._populate_tree()      # 拖入后插头行立即变绿
        if not self._loading:
            self._save_state()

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
            card = self._make_card(part_id, connector_id, info, ipos, tpos, spec)
            if card is not None:
                self.canvas.clamp_card_into_frame(card)

    def _remove_card(self, card):
        if card not in self._cards:
            return
        self._cards.remove(card)
        self.canvas.unregister_image_block(card.image)
        for block in (card.image, card.table):
            block.setParent(None)
            block.deleteLater()
        self._update_content_extent()
        self._update_hint()
        if not self._tree_quiet:
            self._populate_tree()      # 删除后插头行立即变红
        if not self._loading:
            self._save_state()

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

    def _update_content_extent(self):
        w, h = int(self.canvas.frame_w) + 2 * FRAME_MARGIN, \
            int(self.canvas.frame_h) + 2 * FRAME_MARGIN
        for card in self._cards:
            w = max(w, card.image.x() + card.image.width(),
                    card.table.x() + card.table.width())
            h = max(h, card.image.y() + card.image.height(),
                    card.table.y() + card.table.height())
        for b in self.canvas.bundles:
            for pt in b.get("points") or []:
                try:
                    w = max(w, int(pt[0]))
                    h = max(h, int(pt[1]))
                except (TypeError, ValueError, IndexError):
                    continue
        self.canvas.set_content_size(min(w + 60, FRAME_MAX),
                                      min(h + 60, FRAME_MAX))
        self.view.sync_canvas()

    # ---------- 线束 ----------
    def _uncheck_tools(self, keep=None):
        for btn in (self.btn_draw, self.btn_length):
            if btn is not keep:
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.blockSignals(False)

    def _on_draw_toggled(self, checked):
        if checked:
            self._uncheck_tools(self.btn_draw)
            self.canvas.set_interaction("draw")
        elif self.canvas.interaction == "draw":
            self.canvas.set_interaction("none")
        self._update_hint()

    def _on_length_toggled(self, checked):
        if checked:
            self._uncheck_tools(self.btn_length)
            self.canvas.set_interaction("length")
        elif self.canvas.interaction == "length":
            self.canvas.set_interaction("none")
        self._update_hint()

    def _on_line_done(self, points, anchors=None):
        anchors = anchors or [None, None]
        # 吸附到插头时自动带出该引脚在原理图里的线号
        auto_wire = self._auto_wire_for_anchors(anchors)
        dlg = _BundleDialog(self._all_wire_designations(),
                            default_wire=auto_wire or self._next_wire_name(),
                            parent=self, points=points)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        cluster = self._cluster_bundle(points)
        fracs = self._break_fracs_for_wires(dlg.members())
        bundle = {
            "uid": uuid.uuid4().hex,
            "points": [[float(x), float(y)] for x, y in points],
            "wire": dlg.wire(),
            "wires": dlg.members(),
            "wire_manual": not (auto_wire and dlg.wire() == auto_wire),
            "break_fracs": fracs,
            "seg_lengths": [dlg.length() or None] + [None] * len(fracs),
            "annot_color": dlg.color(),
            "annot_width": dlg.width(),
        }
        if anchors[0]:
            bundle["anchor_start"] = anchors[0]
        if anchors[-1]:
            bundle["anchor_end"] = anchors[-1]
        self.canvas.add_bundle(bundle)
        self.canvas.sync_card_links()
        self._remember_bundle_color(bundle)
        if cluster:
            # 线束端连接图示中心后，与同中心的其它线束自动合并为一个线束簇
            pass
        self.canvas.merge_continuous_bundles()
        self._update_content_extent()
        self._populate_wire_list()
        self._update_hint()
        if not self._loading:
            self._save_state()

    def _remember_bundle_color(self, bundle):
        name = str(bundle.get("annot_color") or "").strip()
        if name:
            _remember_wire_color(name)

    def _cluster_bundle(self, points):
        """线束两端落在图示中心时视为已连接（返回命中的中心点列表）。"""
        centers = self.canvas.card_centers()
        out = []
        for p in (points[0], points[-1]):
            for c in centers:
                if math.hypot(p[0] - c.x(), p[1] - c.y()) < 2.0:
                    out.append(c)
        return out

    def _on_bundle_picked(self, index):
        if not (0 <= index < len(self.canvas.bundles)):
            return
        bundle = self.canvas.bundles[index]
        dlg = _BundleDialog(self._all_wire_designations(), bundle=bundle,
                            parent=self, points=bundle.get("points"))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if dlg.delete_requested:
            bundle["wire"] = ""
            bundle["wires"] = []
            bundle.pop("annot_color", None)
            bundle.pop("annot_width", None)
        else:
            bundle["wire"] = dlg.wire()
            bundle["wires"] = dlg.members()
            # 用户在编辑框里改过线号 → 标记手工值，后续不再被自动同步覆盖
            bundle["wire_manual"] = True
            bundle["annot_color"] = dlg.color()
            bundle["annot_width"] = dlg.width()
            if dlg.length():
                lens = list(bundle.get("seg_lengths") or [])
                if lens:
                    lens[0] = dlg.length()
                else:
                    lens = [dlg.length()]
                bundle["seg_lengths"] = lens
            self._remember_bundle_color(bundle)
        self.canvas.update()
        self._populate_wire_list()
        self._save_state()

    def _on_segment_picked(self, bi, si):
        """“输入线束长度”点击某一段：只给该段赋值。"""
        if not (0 <= bi < len(self.canvas.bundles)):
            return
        bundle = self.canvas.bundles[bi]
        segs = self.canvas.bundle_segments(bundle)
        if not (0 <= si < len(segs)):
            return
        lens = list(bundle.get("seg_lengths") or [])
        if len(lens) != len(segs):
            lens = [None] * len(segs)
        cur = lens[si] if lens[si] is not None else 0.0
        value, ok = QInputDialog.getDouble(
            self, i18n.tr("分段长度"),
            i18n.trf("第 {n} 段长度（mm）：", n=si + 1),
            float(cur), 0.0, 1e7, 2)
        if not ok:
            return
        lens[si] = value if value > 0 else None
        bundle["seg_lengths"] = lens
        self.canvas.update()
        self._update_hint()
        self._save_state()
        if lens[si] is None:
            self.statusBar().showMessage(
                i18n.trf("第 {n} 段长度已清空，请重新输入", n=si + 1), 4000)
        else:
            self.statusBar().showMessage(
                i18n.trf("第 {n} 段长度：{v:g} mm", n=si + 1, v=lens[si]), 4000)

    def _edit_bundle(self, index):
        self._on_bundle_picked(index)

    def _on_bundles_changed(self):
        self._update_content_extent()
        self._populate_wire_list()
        self._update_hint()
        self._save_state()

    # ---------- 图框 / 提示 ----------
    def _on_frame_changed(self, _value=None):
        self.canvas.set_frame_size(
            harness_config.mm_to_px(self.sp_frame_w.value()),
            harness_config.mm_to_px(self.sp_frame_h.value()))
        self._update_content_extent()
        self.view.sync_canvas()
        self._update_hint()
        if not self._loading:
            self._save_state()

    def _update_hint(self):
        if self.canvas.interaction == "draw":
            self.lbl_hint.setText(i18n.tr(
                "电缆绘制：左键落点（吸附网格 / 已有电缆端点 / 插头边缘），"
                "双击 / 右键 / Enter 完成"))
        elif self.canvas.interaction == "length":
            self.lbl_hint.setText(i18n.tr("分段长度：点击某一段电缆后输入该段 mm"))
        else:
            unset = sum(1 for b in self.canvas.bundles
                        for _sub, _mid, length in self.canvas.bundle_segments(b)
                        if length is None)
            text = i18n.trf("已放置 {n} 个插头 · {m} 条电缆",
                            n=len(self._cards), m=len(self.canvas.bundles))
            if unset:
                text += i18n.trf(" · {k} 段未标长度", k=unset)
            self.lbl_hint.setText(text)

    def closeEvent(self, event):
        self._save_state()
        super().closeEvent(event)
