"""设备库管理对话框与元件选择对话框。"""
import csv
import gzip
import hashlib
import io
import json
import math
import os
import re
import sqlite3
from pathlib import Path, PureWindowsPath

from collections import OrderedDict
from weakref import WeakKeyDictionary

from PySide6.QtCore import (QBuffer, QByteArray, QEvent, QIODevice, QItemSelectionModel, QPoint, QPointF, QRectF, QSettings, QSignalBlocker, QSize,
                            Qt, QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QFont, QIcon, QImage, QImageReader, QKeySequence, QPainter,
                           QPainterPath, QPen, QPixmap, QPolygonF, QTransform, QUndoCommand, QUndoStack)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QInputDialog, QLabel, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
                               QSlider, QSpinBox, QSplitter, QStackedWidget, QStyle, QStyledItemDelegate,
                               QStyleOptionButton, QStylePainter, QTableWidget, QTableWidgetItem,
                               QTabWidget, QTextBrowser, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget, QLineEdit)

from .db import (Database, CATEGORIES, CATEGORY_NAMES, SYMBOL_VARIANTS,
                 has_fixed_terminal_connector, resolve_variant, terminal_pin_label)
from .docx_preview import DocxViewerDialog, WordPreviewJob, render_docx_html
from .branch_tree import SIDEBAR_INDENT, BranchTree, iter_tree_items
from .canvas import compute_pin_layout, default_pin_template
from .cabinet_3d import Cabinet3DView, draw_scene
from .gallery import gallery, record_import, record_import_bytes, type_of_name
from .screen_capture import make_capture_button, run_screen_capture, style_capture_button
from .gallery_ui import pick_gallery_files
from .project_device_sync import confirm_called_device_sync, make_device_library_pages
from .project_filenames import project_filename, project_import_location
from .import_progress import ExportProgress, ImportProgress, LayoutLoadProgress, run_import
from .preview_render import PreviewRender
from .export_target import check_export_target, export_error_message
from .layout_state import remember_header, remember_splitter
from .symbol_editor import SymbolEditorDialog, decode_symbol
from . import category_icons, category_presentation, drawing_icons, i18n, theme

# 柜内布局图以“保留文件名前缀 + 原文件名”的形式存进附件表，
# 这样导出/导入设备库时布局图会跟附件一起往返，无需额外的数据结构。
LAYOUT_ATT_PREFIX = "__cabinet_layout__"
# STP 解析后的网格同样存附件（三维里生成实体用），不在附件列表中显示
STP_MESH_PREFIX = "__stp_mesh__"
# 手动绘制的布局轮廓（向量几何，用于下次「手动绘制」继续编辑）
LAYOUT_GEOM_PREFIX = "__layout_geom__"
_INTERNAL_ATTACHMENT_PREFIXES = (LAYOUT_ATT_PREFIX, STP_MESH_PREFIX, LAYOUT_GEOM_PREFIX,
                                 Database.GALLERY_LAYOUT_PREFIX, Database.GALLERY_CONNECTOR_PREFIX)
# 布局图来源：图片（可改尺寸）/ DXF / STP（尺寸以文件为准）
LAYOUT_SRC_DXF = "__dxf__"
LAYOUT_SRC_STP = "__stp__"
LAYOUT_SRC_MANUAL = "__manual__"
# 本地手绘轮廓的保存限制，与在线上传无关。
ATTACHMENT_LIMIT_MB = 5
GZIP_MAGIC = b"\x1f\x8b"


def _mb_text(num_bytes):
    num_bytes = float(num_bytes or 0)
    if num_bytes < 1048576.0:
        return "%.1fKB" % (num_bytes / 1024.0)
    return "%.1fMB" % (num_bytes / 1048576.0)


def _gzip_if_smaller(data):
    """文本类附件（STP 网格 / 手绘轮廓 JSON）用 gzip 存；压不小就原样返回。"""
    raw = bytes(data or b"")
    try:
        packed = gzip.compress(raw, 6, mtime=0)
    except (OSError, TypeError):
        return raw
    return packed if len(packed) < len(raw) else raw


def _attachment_bytes(blob):
    """读取附件内容，兼容 gzip 压缩过的网格 / 轮廓附件。"""
    raw = (blob.encode("utf-8", "ignore") if isinstance(blob, str)
           else bytes(blob or b""))
    if raw[:2] == GZIP_MAGIC:
        try:
            return gzip.decompress(raw)
        except (OSError, EOFError):
            return raw
    return raw

# 新建零部件时“来源库”的上次选择（global / project），重启后仍沿用
NEW_DEVICE_SCOPE_KEY = "devlib/new_device_scope"


def _devlib_settings():
    """全局设置对象：显式指定与主程序相同的 org/app，避免依赖启动顺序。"""
    return QSettings("OrangeCircuit", "OrangeCircuit")


def last_device_scope(default="global"):
    """读取上一次新建时选择的设备库；非法值/未设置时返回 default。"""
    try:
        val = str(_devlib_settings().value(NEW_DEVICE_SCOPE_KEY, "") or "").strip().lower()
    except (TypeError, ValueError):
        return default
    return val if val in ("global", "project") else default


def remember_device_scope(scope):
    """记住本次选择的设备库（按 data 值存，不按显示文本存）。"""
    val = "project" if str(scope) == "project" else "global"
    settings = _devlib_settings()
    settings.setValue(NEW_DEVICE_SCOPE_KEY, val)
    settings.sync()
    return val


def _image_filter():
    """图片选择过滤器：按 Qt 实际支持的格式动态生成（PNG/JPG/BMP/GIF/WEBP/TIFF/SVG…）。"""
    exts = []
    for fmt in QImageReader.supportedImageFormats():
        e = bytes(fmt).decode("ascii", "ignore")
        if e and e not in exts:
            exts.append(e)
    for e in ("svg", "svgz"):
        if e not in exts:
            exts.append(e)
    pats = " ".join(f"*.{e}" for e in exts)
    return i18n.trf("图片 ({pats});;所有文件 (*.*)", pats=pats)


def _polish_table(table):
    """插头 / 引脚 / 符号表格统一外观：网格线、交替行、隐藏行号、行高适中、表头左对齐。"""
    table.setAlternatingRowColors(True)
    table.setShowGrid(True)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(28)
    table.horizontalHeader().setHighlightSections(False)
    table.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)


class _TableTextDelegate(QStyledItemDelegate):
    """输入法组字时，保留正在编辑的表格单元格。"""

    def eventFilter(self, editor, event):
        if isinstance(editor, QLineEdit):
            if event.type() == QEvent.Type.InputMethod:
                editor._ime_composing = bool(event.preeditString())
            elif (getattr(editor, "_ime_composing", False)
                  and event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                  and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab,
                                      Qt.Key.Key_Backtab, Qt.Key.Key_Escape)):
                # 输入法优先处理候选按键；组字未结束时，表格不能据此关闭编辑器。
                event.accept()
                return True
        return super().eventFilter(editor, event)


class _PinAddButton(QPushButton):
    def __init__(self, text):
        super().__init__(text)
        self.popup_menu = QMenu(self)

    def sizeHint(self):
        size = super().sizeHint()
        size.setWidth(size.width() + theme.TOOL_BUTTON_ARROW_WIDTH)
        return size

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, _event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        arrow_width = theme.TOOL_BUTTON_ARROW_WIDTH
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButtonBevel, option)
        option.rect = option.rect.adjusted(0, 0, -arrow_width, 0)
        painter.drawControl(QStyle.ControlElement.CE_PushButtonLabel, option)
        theme.paint_tool_button_arrow(painter, self)
        painter.end()

    def _show_options(self):
        self.popup_menu.popup(self.mapToGlobal(
            QPoint(self.width() - theme.TOOL_BUTTON_ARROW_WIDTH, self.height())))

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and event.position().x() >= self.width() - theme.TOOL_BUTTON_ARROW_WIDTH):
            self._show_options()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Down:
            self._show_options()
            event.accept()
            return
        super().keyPressEvent(event)


class _CellTable(QTableWidget):
    clear_requested = Signal()

    def event(self, event):
        if (event.type() == QEvent.Type.ShortcutOverride
                and self.state() != QAbstractItemView.State.EditingState
                and event.key() == Qt.Key.Key_Delete):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if (self.state() != QAbstractItemView.State.EditingState
                and event.key() == Qt.Key.Key_Delete):
            self.clear_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _PinTable(_CellTable):
    paste_requested = Signal(int, int, object)

    def __init__(self, rows, columns):
        super().__init__(rows, columns)
        self.undo_stack = QUndoStack(self)

    def event(self, event):
        if (event.type() == QEvent.Type.ShortcutOverride
                and self.state() != QAbstractItemView.State.EditingState
                and (event.matches(QKeySequence.StandardKey.Copy)
                     or event.matches(QKeySequence.StandardKey.Paste)
                     or event.matches(QKeySequence.StandardKey.Undo)
                     or event.matches(QKeySequence.StandardKey.Redo))):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if self.state() == QAbstractItemView.State.EditingState:
            super().keyPressEvent(event)
        elif event.matches(QKeySequence.StandardKey.Undo):
            self.undo_stack.undo()
            event.accept()
        elif event.matches(QKeySequence.StandardKey.Redo):
            self.undo_stack.redo()
            event.accept()
        elif event.matches(QKeySequence.StandardKey.Copy):
            selected = {(index.row(), index.column()): index.data() or ""
                        for index in self.selectedIndexes()}
            if selected:
                rows, columns = zip(*selected)
                output = io.StringIO(newline="")
                writer = csv.writer(output, delimiter="\t")
                writer.writerows(
                    [selected.get((row, col), "") for col in range(min(columns), max(columns) + 1)]
                    for row in range(min(rows), max(rows) + 1))
                QApplication.clipboard().setText(output.getvalue())
            event.accept()
        elif event.matches(QKeySequence.StandardKey.Paste):
            row, col = self.currentRow(), self.currentColumn()
            for selection in self.selectedRanges():
                if (selection.topRow() <= row <= selection.bottomRow()
                        and selection.leftColumn() <= col <= selection.rightColumn()):
                    row, col = selection.topRow(), selection.leftColumn()
                    break
            text = QApplication.clipboard().text()
            if row >= 0 and col >= 0 and text:
                cells = list(csv.reader(io.StringIO(text, newline=""), delimiter="\t"))
                self.paste_requested.emit(row, col, cells)
            event.accept()
        else:
            super().keyPressEvent(event)


_PIN_SAVED_TEXT = Qt.ItemDataRole.UserRole + 1


class _PinCellEdit(QUndoCommand):
    def __init__(self, apply, before, after):
        super().__init__()
        self._apply = apply
        self._before = before
        self._after = after

    def redo(self):
        self._apply(self._after)

    def undo(self):
        self._apply(self._before)


class _ConnectorEditDelegate(_TableTextDelegate):
    """柜子插头输入暂停后提交，复用表格的保存及同步流程。"""

    def __init__(self, dialog):
        super().__init__(dialog.conn_table)
        self._dialog = dialog

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        if isinstance(editor, QLineEdit) and self._dialog.cb_cat.currentData() == "cabinet":
            timer = QTimer(editor)
            timer.setSingleShot(True)
            timer.setInterval(300)
            editor._connector_commit = (timer, str(index.data(Qt.ItemDataRole.EditRole) or ""))
            editor.textEdited.connect(lambda _text: timer.start())
            timer.timeout.connect(lambda: self.commitData.emit(editor))
        return editor

    def eventFilter(self, editor, event):
        pending = getattr(editor, "_connector_commit", None)
        if pending is not None:
            timer, original = pending
            if event.type() == QEvent.Type.InputMethod:
                if event.preeditString():
                    timer.stop()
                elif getattr(editor, "_ime_composing", False):
                    timer.start()
            elif (event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape
                  and not getattr(editor, "_ime_composing", False)):
                timer.stop()
                editor.setText(original)
                self.commitData.emit(editor)
        return super().eventFilter(editor, event)


def _load_image_data(data, *, auto_transform=False):
    return QPixmap.fromImage(_decode_image_data(data, auto_transform=auto_transform))


def _decode_image_data(data, *, auto_transform=False):
    """解码位图和 SVG，返回可跨线程传递的 QImage。"""
    if not data:
        return QImage()
    if auto_transform:
        buffer = QBuffer()
        buffer.setData(QByteArray(data))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(buffer)
        reader.setAutoTransform(True)
        image = reader.read()
    else:
        image = QImage.fromData(data)
    if not image.isNull():
        return image
    try:
        from PySide6.QtSvg import QSvgRenderer
    except Exception:
        return QImage()
    renderer = QSvgRenderer(QByteArray(data))
    if not renderer.isValid():
        return QImage()
    size = renderer.defaultSize()
    if not size.isValid() or size.isEmpty():
        size = QSize(800, 600)
    image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    renderer.render(p)
    p.end()
    return image


DEFAULT_CONNECTOR_DXF_LINE_WIDTH = 8.0


def _render_dxf_preview(path, line_width=DEFAULT_CONNECTOR_DXF_LINE_WIDTH):
    """把插头 DXF 图示渲染成高分辨率预览图，供当前插头保存和缩放查看。"""
    from .gallery import dxf_geometry

    segments, fills = dxf_geometry(path, fill=True)
    if not segments and not fills:
        return QImage()
    points = [(x, y) for x1, y1, x2, y2 in segments for x, y in ((x1, y1), (x2, y2))]
    points.extend(point for fill in fills for ring in fill for point in ring)
    xs, ys = zip(*points)
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max(max_x - min_x, 1e-9)
    span_y = max(max_y - min_y, 1e-9)

    width, height = 1600, 1100
    margin = 56.0
    scale = min((width - margin * 2) / span_x,
                (height - margin * 2) / span_y)
    draw_w = span_x * scale
    draw_h = span_y * scale
    offset_x = (width - draw_w) / 2.0
    offset_y = (height - draw_h) / 2.0

    def normalized(x, y):
        return [round((offset_x + (x - min_x) * scale) / width, 6),
                round((offset_y + (max_y - y) * scale) / height, 6)]

    outline = [normalized(x1, y1) + normalized(x2, y2) for x1, y1, x2, y2 in segments]
    filled = [[[normalized(x, y) for x, y in ring] for ring in fill] for fill in fills]
    return _draw_connector_dxf(outline, width, height, line_width, fills=filled)


def _draw_connector_dxf(outline, width, height, line_width, *, fills=()):
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    ink = QColor("#263238")
    boundaries = []
    for fill in fills:
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.OddEvenFill)
        for ring in fill:
            path.addPolygon(QPolygonF([QPointF(x * width, y * height) for x, y in ring]))
            path.closeSubpath()
            boundaries.extend(a + b for a, b in zip(ring, ring[1:] + ring[:1]) if a != b)
        painter.fillPath(path, ink)
    pen = QPen(ink, line_width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    for x1, y1, x2, y2 in outline:
        painter.drawLine(QPointF(x1 * width, y1 * height),
                         QPointF(x2 * width, y2 * height))
    painter.end()
    # 线束 DXF 导出仍读取完整轮廓；线宽调整只重绘普通描边。
    image.setText("oc_dxf_outline", json.dumps(outline + boundaries, separators=(",", ":")))
    if fills:
        image.setText("oc_dxf_fills", json.dumps(fills, separators=(",", ":")))
        image.setText("oc_dxf_stroke_count", str(len(outline)))
    image.setText("oc_dxf_line_width", str(line_width))
    return image


def _connector_dxf_paths(image):
    def valid_coordinates(row, length):
        return (isinstance(row, list) and len(row) == length
                and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in row))

    outline = json.loads(image.text("oc_dxf_outline") or "[]")
    if not isinstance(outline, list) or not all(valid_coordinates(row, 4) for row in outline):
        return [], []
    fills = json.loads(image.text("oc_dxf_fills") or "[]")
    if not fills:
        return outline, []
    count = int(image.text("oc_dxf_stroke_count") or len(outline))
    if (0 <= count <= len(outline) and isinstance(fills, list)
            and all(isinstance(fill, list) and fill
                    and all(isinstance(ring, list) and len(ring) >= 3
                            and all(valid_coordinates(point, 2) for point in ring)
                            for ring in fill)
                    for fill in fills)):
        return outline[:count], fills
    return outline, []


class _ZoomPanImage(QWidget):
    pan_buttons = Qt.MouseButton.LeftButton
    """可滚轮缩放 / 左键拖动平移的图片视图（线束端插头图示）。

    - 鼠标滚轮以指针位置为中心缩放；
    - 按住左键拖动平移；
    - 双击恢复自适应显示；
    - 无图时居中显示占位文字。
    """

    MIN_SCALE = 0.05
    MAX_SCALE = 20.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pm = QPixmap()
        self._base = QPixmap()
        self._rot = 0.0
        self._text = ""
        self._scale = 1.0
        self._offset = QPointF(0.0, 0.0)
        self._press_pos = None
        self._press_off = QPointF(0.0, 0.0)
        self.setMinimumSize(220, 130)
        self.setStyleSheet("border:1px solid #bdbdbd; background:#fafafa;")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(i18n.tr("鼠标滚轮缩放；按住左键拖动平移；双击恢复自适应"))

    # ---------- 数据 ----------
    def set_pixmap(self, pm):
        self._base = QPixmap(pm) if pm is not None else QPixmap()
        self._apply_rotation()

    def set_rotation(self, deg):
        """C3：旋转角度实时预览（不重建图片，只做显示变换）。"""
        self._rot = float(deg or 0.0)
        self._apply_rotation()

    def _apply_rotation(self):
        if self._base.isNull():
            self._pm = QPixmap()
        elif abs(self._rot % 360.0) < 0.05:
            self._pm = QPixmap(self._base)
        else:
            self._pm = self._base.transformed(
                QTransform().rotate(self._rot), Qt.TransformationMode.SmoothTransformation)
        self.update()

    def pixmap(self):
        return self._pm

    def set_text(self, text):
        self._text = str(text or "")
        self.update()

    def fit_to_view(self):
        """按图片自身尺寸自适应当前控件大小。"""
        if self._pm.isNull():
            self._scale = 1.0
            self._offset = QPointF(0.0, 0.0)
            return
        w = max(1, self.width() - 8)
        h = max(1, self.height() - 8)
        self._scale = min(w / float(self._pm.width()), h / float(self._pm.height()))
        self._scale = min(self.MAX_SCALE, max(self.MIN_SCALE, self._scale))
        self._offset = QPointF(0.0, 0.0)
        self.update()

    def set_display_size(self, w, h):
        """按指定显示宽高缩放（宽/高输入框），图片仍居中。"""
        if self._pm.isNull():
            return
        sc = min(max(1.0, float(w)) / self._pm.width(),
                 max(1.0, float(h)) / self._pm.height())
        self._scale = min(self.MAX_SCALE, max(self.MIN_SCALE, sc))
        self._offset = QPointF(0.0, 0.0)
        self.update()

    def display_size(self):
        if self._pm.isNull():
            return QSize(0, 0)
        return QSize(int(round(self._pm.width() * self._scale)),
                     int(round(self._pm.height() * self._scale)))

    # ---------- 绘制 ----------
    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#fafafa"))
        if self._pm.isNull():
            p.setPen(QPen(QColor("#757575")))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)
            p.end()
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w = self._pm.width() * self._scale
        h = self._pm.height() * self._scale
        cx = self.width() / 2.0 + self._offset.x()
        cy = self.height() / 2.0 + self._offset.y()
        p.drawPixmap(QRectF(cx - w / 2.0, cy - h / 2.0, w, h),
                     self._pm, QRectF(self._pm.rect()))
        p.end()

    # ---------- 缩放 / 平移 ----------
    def zoom_factor(self):
        return self._scale

    def set_zoom_factor(self, factor, position=None):
        scale = min(self.MAX_SCALE, max(self.MIN_SCALE, factor))
        if position is not None:
            ratio = scale / self._scale
            relative = position - QPointF(self.width() / 2, self.height() / 2)
            self._offset = relative * (1.0 - ratio) + self._offset * ratio
        self._scale = scale
        self.update()

    def wheelEvent(self, event):
        if self._pm.isNull():
            super().wheelEvent(event)
            return
        step = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        self.set_zoom_factor(self._scale * step, event.position())
        event.accept()

    def mousePressEvent(self, event):
        if event.button() & self.pan_buttons and not self._pm.isNull():
            self._press_pos = event.position()
            self._pan_button = event.button()
            self._press_off = QPointF(self._offset)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_pos is not None and (event.buttons() & self._pan_button):
            d = event.position() - self._press_pos
            self._offset = QPointF(self._press_off.x() + d.x(),
                                   self._press_off.y() + d.y())
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._press_pos is not None and event.button() == self._pan_button:
            self._press_pos = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if not self._pm.isNull():
            self.fit_to_view()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def resizeEvent(self, event):
        old = event.oldSize()
        super().resizeEvent(event)
        if not self._pm.isNull() and (not old.isValid() or old.width() <= 0):
            self.fit_to_view()


class _PreviewFrame(QFrame):
    """B3：二维 / 三维预览的带边框容器，左上角标注标题。"""

    def __init__(self, title, content, parent=None):
        super().__init__(parent)
        self.setObjectName("layoutPreviewFrame")
        self.setStyleSheet(
            "QFrame#layoutPreviewFrame{border:1px solid #90a4ae; background:#ffffff;}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QWidget()
        head.setStyleSheet("background:#eceff1; border:none;")
        row = QHBoxLayout(head)
        row.setContentsMargins(6, 2, 6, 2)
        row.setSpacing(10)
        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet(
            "background:transparent; color:#37474f; font-weight:bold;")
        row.addWidget(self.lbl_title)
        row.addStretch(1)
        self.head_row = row
        lay.addWidget(head)
        lay.addWidget(content, 1)

    def add_legend(self, items):
        """标题栏右侧加图例：[(文字, 颜色), ...]。"""
        for text, color in items:
            lab = QLabel('<span style="color:%s;">■</span>&nbsp;%s'
                         % (color, text))
            lab.setStyleSheet("background:transparent; color:#546e7a;")
            self.head_row.addWidget(lab)


class _Layout3DView(Cabinet3DView):
    """B3：布局页三维预览；无内容时显示占位文字（未导入布局图）。"""

    # 关闭再打开时复用默认视角。模型被释放后，其画面也随之释放。
    _initial_frames = WeakKeyDictionary()
    _interactive_scenes = WeakKeyDictionary()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._initial_camera = tuple(vars(self.cam).values())
        self._frame_key = None
        self._frame_pixmap = None
        self._step_renderer = PreviewRender(self)
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(120)
        self._settle_timer.timeout.connect(self.update)
        self.placeholder = ""
        self.view_controls = self.add_axial_controls()

    def set_placeholder(self, text):
        self.placeholder = str(text or "")
        self.update()

    def paintEvent(self, event):
        if self.scene.quads or self.scene.patches:
            painter = QPainter(self)
            if getattr(self.scene, "step_preview", None):
                image = self._step_frame()
                if image is None:
                    painter.fillRect(self.rect(), QColor(247, 249, 250))
                else:
                    painter.drawImage(0, 0, image)
            else:
                painter.drawPixmap(0, 0, self._preview_frame())
            painter.end()
        else:
            super().paintEvent(event)
            if self.placeholder:
                painter = QPainter(self)
                painter.setPen(QPen(QColor("#90a4ae")))
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                                 self.placeholder)
                painter.end()

    def _step_frame(self):
        camera = tuple(vars(self.cam).values())
        width, height, dpr = self.width(), self.height(), self.devicePixelRatioF()
        group = (self.scene, width, height, dpr)
        initial = camera == self._initial_camera
        key = (width, height, dpr, camera)
        cached = self._initial_frames.get(self.scene) if initial else None
        if cached is not None and cached[0] == key:
            return cached[1]
        image = self._step_renderer.frame(
            group, camera, _render_step_preview, self.scene.step_preview, self.scene.bounds,
            vars(self.cam).copy(), width, height, dpr)
        if initial and image is not None and self._step_renderer.completed == (group, camera):
            self._initial_frames[self.scene] = (key, image)
        return image

    def _preview_frame(self):
        camera = tuple(vars(self.cam).values())
        width, height = self.width(), self.height()
        dpr = self.devicePixelRatioF()
        options = (self.cut, self.show_labels, self.highlight, self.hl_color)
        moving = self._drag_mode is not None or self._settle_timer.isActive()
        scene = self._interactive_scenes.get(self.scene, self.scene) if moving else self.scene
        fast = moving and scene is not self.scene
        key = (width, height, dpr, camera, options, fast)
        if self._frame_key == (self.scene, key):
            return self._frame_pixmap
        initial = camera == self._initial_camera and not fast
        cached = self._initial_frames.get(self.scene) if initial else None
        if cached is not None and cached[0] == key:
            pixmap = cached[1]
        else:
            pixmap = QPixmap(math.ceil(width * dpr), math.ceil(height * dpr))
            pixmap.setDevicePixelRatio(dpr)
            painter = QPainter(pixmap)
            draw_scene(painter, scene, self.cam, width, height,
                       cut=self.cut, labels=self.show_labels,
                       highlight=self.highlight, hl_color=self.hl_color)
            painter.end()
            if initial:
                self._initial_frames[self.scene] = (key, pixmap)
        self._frame_key = (self.scene, key)
        self._frame_pixmap = pixmap
        return pixmap

    def mouseReleaseEvent(self, event):
        if self._drag_mode is not None:
            self._settle_timer.start()
        super().mouseReleaseEvent(event)
        self.update()

    def wheelEvent(self, event):
        self._settle_timer.start()
        super().wheelEvent(event)


def _render_step_preview(preview, bounds, camera_state, width, height, dpr):
    """Use the same depth-tested surface rendering as the STP face picker."""
    from .cabinet_3d import Camera, _basis
    from .step_face_dialog import draw_step_raster, raster_step_surfaces

    faces, surfaces = preview
    camera = Camera()
    vars(camera).update(camera_state)
    target = tuple((bounds[i] + bounds[i + 3]) * 0.5 for i in range(3))
    radius = max(1.0, math.dist(bounds[:3], bounds[3:]) * 0.5)
    eye, fwd, right, up, dist = _basis(camera, target, radius)
    scale = max(120.0, min(width, height) * 1.25) / max(1.0, dist)
    buffer, palette = raster_step_surfaces(
        len(faces), surfaces, eye, tuple(-v for v in fwd), right, up,
        scale, max(1, width), max(1, height))
    roles = {"install": (191, 215, 197), "bottom": (184, 213, 237)}
    for index, face in enumerate(faces):
        role = face["role"]
        if role in roles:
            palette[index] = roles[role]
    image = QImage(math.ceil(width * dpr), math.ceil(height * dpr), QImage.Format.Format_RGB32)
    image.setDevicePixelRatio(dpr)
    painter = QPainter(image)
    draw_step_raster(painter, QRectF(0, 0, width, height), buffer, palette)
    painter.end()
    return image


def _interactive_stp_scene(scene):
    """聚类合并相近顶点，仅用于拖动预览，保留完整场景的缩放范围。"""
    if len(scene.quads) <= 2400:
        return scene
    import numpy as np
    from .cabinet_3d import Scene, _quad_normal

    points = np.asarray([face["pts"] for face in scene.quads], dtype=float)
    points = points.reshape(-1, 3)
    vertices, inverse = np.unique(points, axis=0, return_inverse=True)
    inverse = inverse.reshape(-1, 3)
    cell = max(float(np.ptp(vertices, axis=0).max()) / 120, 0.01)
    while True:
        _, reps, groups = np.unique(np.floor(vertices / cell), axis=0,
                                    return_index=True, return_inverse=True)
        triangles = groups[inverse]
        a, b, c = triangles.T
        valid = np.flatnonzero((a != b) & (a != c) & (b != c))
        _, distinct = np.unique(np.sort(triangles[valid], axis=1),
                                axis=0, return_index=True)
        kept = valid[np.sort(distinct)]
        if len(kept) <= 2400:
            break
        cell *= 1.5
    if not len(kept):
        return scene
    fast = Scene()
    fast.bounds = scene.bounds
    for i, pts in zip(kept, vertices[reps[triangles[kept]]].tolist()):
        face = scene.quads[int(i)]
        fast.add_quad([tuple(p) for p in pts], face["color"], _quad_normal(pts),
                      face["face"], mesh=face["mesh"])
    return fast


def _term_seq_value(conn):
    """端子排“端子序号”的显示值：与图纸 _terminal_seq 规则一致（型号优先，否则插头序号）。

    允许序号包含空格，原样返回，不做 strip / 重排。
    """
    import re as _re
    model = str(conn.get("model") or "")
    if _re.fullmatch(r"\s*\d+(?:\s*-\s*\d+)?\s*", model):
        return model
    return str(conn.get("plug_no") or model or "1")


def _device_text(d):
    category = d["category"]
    label = category_presentation.label(category, CATEGORY_NAMES.get(category, category))
    text = f"[{label}] {d['name']}"
    if d["part_number"]:
        text += f"   ({d['part_number']})"
    return text


def _populate_category_combo(combo, current_key=None):
    """按模块级 CATEGORIES 重建元件类型下拉（含用户自定义类型）。"""
    blocked = combo.blockSignals(True)
    combo.clear()
    for key, label in CATEGORIES:
        category_icons.add_combo_item(combo, key, label)
    if current_key is not None:
        combo.setCurrentIndex(max(0, combo.findData(current_key)))
    combo.blockSignals(blocked)


class _SubcategoryDelegate(QStyledItemDelegate):
    """下拉列表按层级缩进，选中后仍在输入框中显示完整路径。"""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        depth = index.data(Qt.ItemDataRole.UserRole + 1)
        if depth is not None:
            option.text = "\u2003" * depth + str(index.data(Qt.ItemDataRole.UserRole + 2))

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setHeight(size.height() + 4)
        return size


def _populate_subcategory_combo(combo, db, parent_key, current_label=""):
    """按父类型重建子类型下拉；首项为“（无子类型）”。"""
    blocked = combo.blockSignals(True)
    combo.setProperty("localizedCategoryLabels", True)
    combo.clear()
    combo.addItem(i18n.tr("（无子类型）"), "")
    current_label = str(current_label or "").strip()
    paths = set(db.list_subcategories(parent_key)) if parent_key else set()
    if current_label:
        paths.add(current_label)
    for path in sorted(paths, key=lambda path: path.split("/")):
        combo.addItem(category_presentation.display_path(parent_key, path), path)
        i = combo.count() - 1
        combo.setItemData(i, path.count("/"), Qt.ItemDataRole.UserRole + 1)
        combo.setItemData(i, category_presentation.subcategory_label(parent_key, path),
                          Qt.ItemDataRole.UserRole + 2)
    combo.setCurrentIndex(max(0, combo.findData(current_label)))
    combo.blockSignals(blocked)


def _prompt_new_subcategory(parent, db, category, parent_path, *, scope="project"):
    if not category:
        return None
    title = i18n.tr("新建子类型")
    name, ok = QInputDialog.getText(parent, title, i18n.tr("子类型名称："))
    if not ok or not name.strip():
        return None
    try:
        return db.add_subcategory(category, name, parent_path, scope=scope, language=i18n.lang())
    except (ValueError, sqlite3.DatabaseError) as exc:
        QMessageBox.warning(parent, title, str(exc))
        return None


def device_type_catalog(db):
    return {key: (label, db.list_subcategories(key)) for key, label in db.list_categories()}


def _fill_category_nodes(tree, root, devices, select_id, bold, catalog, *, show_empty,
                         category=None, keep_empty_fixed=True):
    """按元件类型分组添加设备节点到 root（None = 树顶层），返回命中的设备节点。

    子类型可多层嵌套；无子类型的设备直接挂父类型。
    """
    select_item = None
    groups = {}
    for device in devices:
        groups.setdefault(device["category"], []).append(device)
    labels = dict(CATEGORIES)
    labels.update((key, label) for key, (label, _paths) in catalog.items())
    for key in groups:
        labels.setdefault(key, key)
    for key, label in labels.items():
        if category is not None and key != category:
            continue
        devs = groups.get(key, [])
        if (not devs and (not show_empty or key not in catalog)
                and not (keep_empty_fixed and category_presentation.fixed_category(key))):
            continue
        if category is not None:
            node = tree.invisibleRootItem()
        else:
            node = QTreeWidgetItem([i18n.trf("{label}（{n}）",
                                             label=category_presentation.label(key, label), n=len(devs))])
            node.setData(0, Qt.ItemDataRole.UserRole,
                         {"type": "category", "category": key, "subcategory": ""})
            category_icons.set_item_icon(node, key, label=label)
            node.setFont(0, bold)
        def add_device(parent_node, d):
            nonlocal select_item
            text = d["name"] + (f"   ({d['part_number']})" if d["part_number"] else "")
            child = QTreeWidgetItem([text])
            child.setData(0, Qt.ItemDataRole.UserRole, d["id"])
            child.setToolTip(0, _device_text(d))
            parent_node.addChild(child)
            if d["id"] == select_id:
                select_item = child

        sub_nodes = {"": node}
        sub_counts = {}
        def ensure_path(path):
            if path not in sub_nodes:
                parent_path, _, name = path.rpartition("/")
                parent = ensure_path(parent_path)
                child = QTreeWidgetItem([name])
                child.setData(0, Qt.ItemDataRole.UserRole,
                              {"type": "category", "category": key, "subcategory": path})
                category_icons.set_item_icon(child, folder=True)
                child.setFont(0, bold)
                parent.addChild(child)
                sub_nodes[path] = child
            return sub_nodes[path]

        device_paths = []
        for device in devs:
            path = str(device.get("subcategory") or "").strip()
            device_paths.append((device, path))
            while path:
                sub_counts[path] = sub_counts.get(path, 0) + 1
                path = path.rpartition("/")[0]
        for path in catalog.get(key, ("", ()))[1]:
            if show_empty or path in sub_counts:
                ensure_path(path)
        for device, path in device_paths:
            add_device(ensure_path(path), device)
        for path, child in sub_nodes.items():
            if not path:
                continue
            child.setText(0, i18n.trf("{label}（{n}）",
                                    label=category_presentation.subcategory_label(key, path),
                                    n=sub_counts.get(path, 0)))
        if category is not None:
            continue
        if root is None:
            tree.addTopLevelItem(node)
        else:
            root.addChild(node)
    return select_item


def _rename_category(parent, db, key, path):
    if category_presentation.fixed_category(key, path):
        return None
    source = path.split("/")[-1] if path else dict(db.list_categories()).get(key, key)
    label = category_presentation.label(key, source, path=path)
    text, accepted = QInputDialog.getText(
        parent, i18n.tr("重命名类型"), i18n.tr("类型名称："), text=label)
    if not accepted or text.strip() == label:
        return None
    names = category_presentation.names_for(key, source, path=path)
    try:
        if not path:
            # 主类型名称可以按界面语言分别编辑，保留类型标识和对外库的原始分类。
            if not text.strip():
                raise ValueError(i18n.tr("设备类型名称不能为空。"))
            if any(other != key and category_presentation.label(other, raw) == text.strip()
                   for other, raw in db.list_categories()):
                raise ValueError(i18n.tr("已存在同名设备类型。"))
        renamed = db.rename_subcategory(key, path, text) if path else ""
    except (ValueError, sqlite3.DatabaseError) as exc:
        QMessageBox.warning(parent, i18n.tr("重命名类型"), str(exc))
        return None
    names[i18n.lang()] = text.strip()
    category_presentation.save_names({(key, renamed): names})
    return renamed


def _delete_category(parent, db, key, path, *, prepare=None):
    if category_presentation.category_deletion_protected(key, path):
        return False
    title = i18n.tr("删除子类型" if path else "删除类型")
    name = path or dict(db.list_categories()).get(key, key)
    message = ("删除子类型“{name}”？该子类型下的设备和子分类将上移一级。"
               if path else "删除类型“{name}”及其子类型？")
    if QMessageBox.question(parent, title, i18n.trf(message, name=name)) != QMessageBox.StandardButton.Yes:
        return False
    if prepare is not None and not prepare():
        return False
    try:
        if path:
            db.delete_subcategory(key, path)
        else:
            db.delete_category(key)
    except (ValueError, sqlite3.DatabaseError) as exc:
        QMessageBox.warning(parent, title, str(exc))
        return False
    return True


def mark_synced_conflicts(tree, conflicts):
    if not conflicts:
        return
    color = QColor("#cf5365" if theme.is_dark(theme.current()) else "#8b2635")
    for item in iter_tree_items(tree):
        did = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(did, int) and did in conflicts:
            item.setForeground(0, QBrush(color))
            item.setToolTip(0, i18n.tr("从项目同步的同名零部件"))


def make_device_usage_filter():
    combo = QComboBox()
    combo.addItem(i18n.tr("全部零部件"))
    combo.addItem(i18n.tr("已应用在项目中"), True)
    combo.addItem(i18n.tr("未应用在项目中"), False)
    combo.setAccessibleName(i18n.tr("项目应用状态筛选"))
    return combo


def fill_device_tree(tree, devices, select_id=None, scope=None, *, expand=False, catalog=None,
                     category=None, hide_empty=False):
    """填充设备树。

    scope=None：通用设备库 / 项目设备库 两个根节点（兼容旧布局）；
    scope='global'/'project'：只显示指定库，按类型直接分组。
    scope='called'：显示传入的项目调用零部件，省略空分类。
    category 指定时：合并两库中该类型的内容，直接显示其子类型和设备。
    select_id 命中时选中该设备并展开它所在的路径。
    """
    # 列宽跟随完整名称，列表较窄时通过横向滚动查看，不截成省略号。
    tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    tree.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    tree.setTextElideMode(Qt.TextElideMode.ElideNone)
    tree.header().setStretchLastSection(False)
    tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    tree.header().setResizeContentsPrecision(-1)
    tree.clear()
    bold = tree.font()
    bold.setBold(True)
    catalog = catalog or {}

    def reveal(item):
        if item is not None:
            parent = item.parent()
            while parent is not None:
                parent.setExpanded(True)
                parent = parent.parent()
            tree.setCurrentItem(item)

    if category is not None or scope in ("global", "project", "called"):
        scoped = (devices if category is not None or scope == "called" else
                  [d for d in devices if d.get("scope", "project") == scope])
        reveal(_fill_category_nodes(tree, None, scoped, select_id, bold, catalog,
                                    show_empty=scope == "global" and not hide_empty,
                                    category=category, keep_empty_fixed=scope != "called" and not hide_empty))
        if expand:
            tree.expandAll()
        return
    select_item = None
    for scope_key, scope_label in (("global", "通用设备库"), ("project", "项目设备库")):
        scoped = [d for d in devices if d.get("scope", "project") == scope_key]
        if not scoped and not catalog:
            continue
        root = QTreeWidgetItem([i18n.trf("{label}（{n}）",
                                         label=i18n.tr(scope_label), n=len(scoped))])
        root.setFlags(root.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        root.setData(0, Qt.ItemDataRole.UserRole, {"type": "scope", "scope": scope_key})
        category_icons.set_item_icon(root, folder=True)
        root.setFont(0, bold)
        tree.addTopLevelItem(root)
        hit = _fill_category_nodes(tree, root, scoped, select_id, bold, catalog,
                                   show_empty=scope_key == "global")
        if hit is not None:
            select_item = hit
    reveal(select_item)
    if expand:
        tree.expandAll()


class _CategoryRowDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        # 固定按字体、图标和上下留白计算，避免树重建时受样式表缓存影响。
        height = max(option.fontMetrics.height(), self.parent().iconSize().height()) + 6
        size.setHeight(height)
        return size


class CategoryManagerDialog(QDialog):
    """集中管理设备类型和子类型。"""

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.modified = False
        self.setWindowTitle(i18n.tr("类型管理"))
        self.resize(380, 500)
        v = QVBoxLayout(self)
        hint = QLabel(i18n.tr(
            "子类型支持多层嵌套。选中任意类型或子类型，点击「新建子类型」即可添加下一级。"))
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.tree = BranchTree()
        self.tree.setHeaderHidden(True)
        self.tree.setIconSize(QSize(16, 16))
        self.tree.setItemDelegate(_CategoryRowDelegate(self.tree))
        self.tree.setUniformRowHeights(True)
        move_buttons = QHBoxLayout()
        move_buttons.addStretch()
        self.b_up = QPushButton(i18n.tr("上移"))
        self.b_down = QPushButton(i18n.tr("下移"))
        languages = QPushButton(i18n.tr("多语言设置…"))
        languages.clicked.connect(self._open_languages)
        move_buttons.addWidget(languages)
        move_buttons.addWidget(self.b_up)
        move_buttons.addWidget(self.b_down)
        v.addLayout(move_buttons)
        v.addWidget(self.tree, 1)
        btns = QHBoxLayout()
        new_type = QPushButton(i18n.tr("新建类型…"))
        self.b_new = QPushButton(i18n.tr("新建子类型…"))
        self.b_rename = QPushButton(i18n.tr("重命名…"))
        self.b_del = QPushButton(i18n.tr("删除"))
        self.b_close = QPushButton(i18n.tr("关闭"))
        for b in (new_type, self.b_new, self.b_rename, self.b_del):
            btns.addWidget(b)
        btns.addStretch(1)
        btns.addWidget(self.b_close)
        v.addLayout(btns)
        new_type.clicked.connect(self._new_type)
        self.b_up.clicked.connect(lambda: self._move_type(-1))
        self.b_down.clicked.connect(lambda: self._move_type(1))
        self.b_new.clicked.connect(self._new)
        self.b_rename.clicked.connect(self._rename)
        self.b_del.clicked.connect(self._delete)
        self.b_close.clicked.connect(self.accept)
        self.tree.itemSelectionChanged.connect(self._sync_buttons)
        self._reload()

    def _reload(self):
        expanded = set()
        for item in iter_tree_items(self.tree):
            if item.isExpanded():
                data = item.data(0, Qt.ItemDataRole.UserRole)
                expanded.add((data["parent"], data["sub"]))
        self.tree.clear()
        # 仅指定字重，字体和字号始终继承当前界面样式，首次构建和刷新一致。
        bold = QFont()
        bold.setBold(True)
        for key, label in self.db.list_categories():
            subs = self.db.list_subcategories(key)
            node = QTreeWidgetItem([i18n.trf("{label}（{n}）",
                                             label=category_presentation.label(key, label),
                                             n=len(subs))])
            node.setFont(0, bold)
            node.setData(0, Qt.ItemDataRole.UserRole, {"parent": key, "sub": None})
            category_icons.set_item_icon(node, key, label=label)
            self.tree.addTopLevelItem(node)
            nodes = {"": node}
            for path in subs:
                parent_path = path.rpartition("/")[0]
                child = QTreeWidgetItem([category_presentation.subcategory_label(key, path)])
                child.setData(0, Qt.ItemDataRole.UserRole, {"parent": key, "sub": path})
                category_icons.set_item_icon(child, folder=True)
                nodes.get(parent_path, node).addChild(child)
                nodes[path] = child
            for path, item in nodes.items():
                if (key, path or None) in expanded:
                    item.setExpanded(True)
        self._sync_buttons()

    def _selection(self):
        selected = self.tree.selectedItems()
        it = selected[0] if selected else None
        data = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        return data if isinstance(data, dict) else None

    def _sync_buttons(self, *_):
        data = self._selection()
        self.b_new.setEnabled(bool(data))
        editable = bool(data and not category_presentation.fixed_category(data["parent"], data["sub"]))
        self.b_rename.setEnabled(editable)
        self.b_del.setEnabled(bool(data and not category_presentation.category_deletion_protected(
            data["parent"], data["sub"])))
        row = self.tree.indexOfTopLevelItem(self.tree.currentItem()) if data else -1
        self.b_up.setEnabled(row > 0)
        self.b_down.setEnabled(0 <= row < self.tree.topLevelItemCount() - 1)

    def _move_type(self, direction):
        data = self._selection()
        if not data or data["sub"] is not None:
            return
        key = data["parent"]
        try:
            moved = self.db.move_category(key, direction)
        except sqlite3.DatabaseError as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        if moved:
            self.modified = True
            self._reload()
            self.select_type(key)

    def select_type(self, parent_key, sub=None):
        for i in range(self.tree.topLevelItemCount()):
            node = self.tree.topLevelItem(i)
            data = node.data(0, Qt.ItemDataRole.UserRole)
            if not isinstance(data, dict) or data.get("parent") != parent_key:
                continue
            pending = [node]
            while pending:
                item = pending.pop()
                if item.data(0, Qt.ItemDataRole.UserRole).get("sub") == sub:
                    parent = item.parent()
                    while parent is not None:
                        parent.setExpanded(True)
                        parent = parent.parent()
                    self.tree.setCurrentItem(item)
                    self.tree.scrollToItem(item)
                    return
                pending.extend(item.child(j) for j in range(item.childCount()))

    def _new_type(self):
        text, ok = QInputDialog.getText(self, i18n.tr("新建设备类型"), i18n.tr("类型名称："))
        if not ok or not text.strip():
            return
        try:
            key, _ = self.db.add_custom_category(text, scope="global", language=i18n.lang())
        except (sqlite3.DatabaseError, ValueError) as exc:
            QMessageBox.warning(self, i18n.tr("新建设备类型"), str(exc))
            return
        self.modified = True
        self._reload()
        self.select_type(key)

    def _open_languages(self):
        owner = self.parentWidget()
        while owner is not None and not hasattr(owner, "open_category_language_settings"):
            owner = owner.parentWidget()
        if owner is not None:
            current = self._selection()
            if owner.open_category_language_settings(dialog_parent=self):
                self._reload()
                if current:
                    self.select_type(current["parent"], current["sub"])

    def _new(self):
        data = self._selection()
        if not data:
            return
        label = _prompt_new_subcategory(self, self.db, data["parent"], data.get("sub") or "")
        if label is None:
            return
        self.modified = True
        self._reload()
        self.select_type(data["parent"], label)

    def _rename(self):
        data = self._selection()
        if not data:
            return
        key, path = data["parent"], data["sub"] or ""
        renamed_path = _rename_category(self, self.db, key, path)
        if renamed_path is None:
            return
        self.modified = True
        self._reload()
        self.select_type(key, renamed_path or None)

    def _delete(self):
        data = self._selection()
        if not data:
            return
        key, path = data["parent"], data["sub"]
        if not _delete_category(self, self.db, key, path):
            return
        self.modified = True
        self._reload()
        if path:
            self.select_type(key, path.rpartition("/")[0] or None)


class NewDeviceDialog(QDialog):
    """新建零部件（设备库）：点击“添加至设备库”后才真正入库。

    项目设备库和通用设备库独立命名。
    """

    def __init__(self, db, parent=None, category="other", *, subcategory="", scope=None):
        super().__init__(parent)
        self.db = db
        self.created_device_id = None
        self.setWindowTitle(i18n.tr("新建零部件"))
        self.setMinimumWidth(680)

        outer = QVBoxLayout(self)
        body = QHBoxLayout()

        # 左侧：设备信息表单
        left = QWidget()
        form = QFormLayout(left)
        form.setContentsMargins(0, 0, 0, 0)
        self.cb_cat = QComboBox()
        _populate_category_combo(self.cb_cat, category)
        cat_row = QHBoxLayout()
        cat_row.addWidget(self.cb_cat, 1)
        self.cb_subcat = QComboBox()
        self.cb_subcat.setItemDelegate(_SubcategoryDelegate(self.cb_subcat))
        self.b_new_subcat = QPushButton(i18n.tr("新建子类型…"))
        sub_row = QHBoxLayout()
        sub_row.addWidget(self.cb_subcat, 1)
        sub_row.addWidget(self.b_new_subcat)
        self._subcat_parent = None
        self.cb_variant = QComboBox()
        for key, label in SYMBOL_VARIANTS:
            self.cb_variant.addItem(label, key)
        # 用户手动选过符号变体后，切换类型不再覆盖变体（先选变体、再选类型的场景）
        self._variant_touched = False
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText(i18n.tr("名称，如：中间继电器"))
        self.ed_part = QLineEdit()
        self.ed_part.setPlaceholderText(i18n.tr("物料型号（可选）"))
        # 保存到哪个设备库：用标签页直接选择，选择会被记住。
        self.scope_tabs = QTabWidget()
        self.scope_tabs.tabBar().setDrawBase(False)
        self.scope_tabs.tabBar().setUsesScrollButtons(False)
        self.scope_tabs.tabBar().setExpanding(True)
        self.scope_tabs.tabBar().setElideMode(Qt.TextElideMode.ElideRight)
        for key, title, hint in (
                ("global", "通用设备库", "跨项目共享"),
                ("project", "项目设备库", "仅当前工程")):
            page = QWidget()
            page_lay = QVBoxLayout(page)
            page_lay.setContentsMargins(10, 8, 10, 8)
            label = QLabel(i18n.tr(hint))
            label.setProperty("muted", True)
            page_lay.addWidget(label)
            page_lay.addStretch(1)
            page.setProperty("device_scope", key)
            self.scope_tabs.addTab(page, i18n.tr(title))
        self.lbl_term_hint = QLabel(i18n.tr(
            "端子排固定 1 个端子序号；端子序号里配几个引脚就有几个点位"
            "（引脚名决定点位标号，如 A/B → 1A、1B）"))
        self.lbl_term_hint.setStyleSheet("color:palette(mid);")
        self.lbl_term_hint.setWordWrap(True)
        self.ed_remark = QPlainTextEdit()
        self.ed_remark.setFixedHeight(60)
        form.addRow(i18n.tr("类型:"), cat_row)
        form.addRow(i18n.tr("子类型:"), sub_row)
        form.addRow(i18n.tr("符号变体:"), self.cb_variant)
        form.addRow(i18n.tr("名称:"), self.ed_name)
        form.addRow(i18n.tr("物料型号:"), self.ed_part)
        form.addRow(i18n.tr("保存到:"), self.scope_tabs)
        form.addRow(self.lbl_term_hint)
        form.addRow(i18n.tr("备注:"), self.ed_remark)
        body.addWidget(left, 1)
        outer.addLayout(body)

        btns = QHBoxLayout()
        self.b_add = QPushButton(i18n.tr("添加至设备库"))
        self.b_add.setDefault(True)
        self.b_cancel = QPushButton(i18n.tr("取消"))
        btns.addStretch(1)
        btns.addWidget(self.b_add)
        btns.addWidget(self.b_cancel)
        outer.addLayout(btns)

        # 从设备库右键进入时以所在库为准；其他入口沿用上次选择。
        initial_scope = scope or last_device_scope("global")
        self.scope_tabs.setCurrentIndex(0 if initial_scope == "global" else 1)

        self.b_add.clicked.connect(self._on_add)
        self.b_cancel.clicked.connect(self.reject)
        self.b_new_subcat.clicked.connect(self._new_subcategory)
        self.cb_cat.currentIndexChanged.connect(self._sync_pairs)
        self.cb_variant.activated.connect(self._on_variant_activated)
        # 用户改下拉即记住；accept/添加时再写一次保底
        self.scope_tabs.currentChanged.connect(self._on_scope_changed)
        self._sync_pairs(subcategory=subcategory)

    def _scope(self):
        """当前来源库：global=通用设备库，project=项目设备库。"""
        page = self.scope_tabs.currentWidget()
        return str(page.property("device_scope") if page is not None else "global")

    def _on_scope_changed(self, *_):
        """切换来源库即记住选择，下次新建沿用。"""
        remember_device_scope(self._scope())

    def _on_variant_activated(self, *_):
        """用户手动选择过符号变体，之后切换类型不再覆盖它。"""
        self._variant_touched = True

    def _sync_pairs(self, *_, subcategory=None):
        cat = self.cb_cat.currentData()
        self.b_new_subcat.setEnabled(bool(cat))
        self.lbl_term_hint.setVisible(cat == "terminal")
        # 父类型变化时子类型回到“（无子类型）”，避免跨父子类型串名
        if subcategory is None:
            subcategory = "" if self._subcat_parent != cat else (self.cb_subcat.currentData() or "")
        self._subcat_parent = cat
        _populate_subcategory_combo(self.cb_subcat, self.db, cat, subcategory)
        # 未手动选过变体时，按类别给出默认符号变体；选过则保持用户的选择
        if self._variant_touched:
            return
        idx = self.cb_variant.findData(resolve_variant(cat, ""))
        if idx >= 0:
            self.cb_variant.setCurrentIndex(idx)

    types_changed = Signal()

    def _new_subcategory(self):
        cat = self.cb_cat.currentData()
        path = _prompt_new_subcategory(self, self.db, cat, self.cb_subcat.currentData() or "")
        if path is None:
            return
        _populate_subcategory_combo(self.cb_subcat, self.db, cat, path)
        self.types_changed.emit()

    def _on_add(self):
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, i18n.tr("名称不能为空"),
                                i18n.tr("请填写零部件名称。"))
            return
        scope = self._scope()
        remember_device_scope(scope)
        cat = self.cb_cat.currentData()
        sub = self.cb_subcat.currentData() or ""
        if not cat:
            QMessageBox.warning(self, i18n.tr("新建设备类型"),
                                i18n.tr("请先在类型管理中新建类型。"))
            return
        if cat == "terminal":
            self.created_device_id = self.db.create_terminal_device(
                name, self.ed_part.text().strip(), scope=scope, subcategory=sub)
            if self.ed_remark.toPlainText().strip():
                self.db.update_device(self.created_device_id,
                                      remark=self.ed_remark.toPlainText())
        else:
            self.created_device_id = self.db.create_device(
                cat, name, self.ed_part.text().strip(),
                self.ed_remark.toPlainText(), scope=scope,
                symbol_variant=self.cb_variant.currentData(), subcategory=sub,
                initialize_pins=True)
        self.accept()


class _AttachmentList(QListWidget):
    files_dropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.files_dropped.emit(paths)
        else:
            event.ignore()


class _AttachmentPreview(QWidget):
    _TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".log", ".json", ".xml", ".ini", ".yaml", ".yml"}
    _PDF_RENDER_SCALE = 2

    def __init__(self, parent=None, *, read_only=False):
        super().__init__(parent)
        self._read_only = read_only
        self._kind = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        controls = QHBoxLayout()
        self.page = QSpinBox()
        self.rotation = QSpinBox()
        self.rotation.setRange(-180, 360)
        self.rotation.setSuffix("°")
        self.zoom = QSpinBox()
        self.zoom.setRange(10, 800)
        self.zoom.setSuffix("%")
        for title, control in (("页码", self.page), ("角度", self.rotation), ("缩放", self.zoom)):
            label = QLabel(i18n.tr(title))
            label.setBuddy(control)
            controls.addWidget(label)
            controls.addWidget(control)
            control.setKeyboardTracking(False)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.stack = QStackedWidget()
        self.image = _ZoomPanImage()
        if read_only:
            self.image.pan_buttons |= Qt.MouseButton.RightButton | Qt.MouseButton.MiddleButton
        self.image.installEventFilter(self)
        self.stack.addWidget(self.image)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.viewport().installEventFilter(self)
        self.stack.addWidget(self.text)
        self.rich = QTextBrowser()
        self.rich.setOpenExternalLinks(False)
        self.rich.viewport().installEventFilter(self)
        self.stack.addWidget(self.rich)
        layout.addWidget(self.stack, 1)
        self.pdf = None
        self._docx_data = None
        self._docx_job = None
        self._pdf_drag_position = None
        self._last_rendered_page = None
        self._pdf_render_factor = self._PDF_RENDER_SCALE
        self.page.valueChanged.connect(self._show_page)
        self.rotation.valueChanged.connect(self._apply_rotation)
        self.zoom.valueChanged.connect(self._apply_zoom)
        self.show_file()

    def show_file(self, name=None, data=b""):
        self._kind = None
        self._docx_data = None
        self._last_rendered_page = None
        if self.pdf is not None:
            self._end_pdf_drag()
            self.pdf.document().close()
            self._pdf_buffer.close()
            self._pdf_buffer.setData(QByteArray())
        self.text.clear()
        self.image.set_pixmap(None)
        self.image.set_rotation(0)
        self.stack.setCurrentWidget(self.image)
        with QSignalBlocker(self.rotation), QSignalBlocker(self.zoom), QSignalBlocker(self.page):
            self.rotation.setValue(0)
            self.zoom.setValue(100)
            self.page.setRange(1, 1)
            self.page.setSuffix("")
        self.page.setEnabled(False)
        self.rotation.setEnabled(False)
        self.zoom.setEnabled(False)
        if not name:
            self.image.set_text(i18n.tr("点击左侧附件查看预览。"))
            return

        extension = os.path.splitext(name)[1].lower()
        if extension == ".pdf":
            if self._show_pdf(data):
                return
        elif extension == ".docx":
            self._docx_data = data
            self.image.set_text(i18n.tr("正在用 Word 生成预览…"))
            if self._docx_job is None:
                self._start_docx_preview()
            return
        elif extension in self._TEXT_EXTENSIONS:
            sample = data[:256 * 1024]
            try:
                content = sample.decode("utf-8-sig")
            except UnicodeDecodeError:
                content = sample.decode("gb18030", errors="replace")
            if len(sample) < len(data):
                content += "\n\n" + i18n.tr("仅显示文件开头。" if self._read_only else "仅显示文件开头。双击左侧附件可查看全文。")
            self.text.setPlainText(content)
            self._show_text_preview()
            return
        else:
            pixmap = _load_image_data(data, auto_transform=True)
            if not pixmap.isNull():
                self._kind = "image"
                self.image.set_pixmap(pixmap)
                self.image.fit_to_view()
                self.zoom.setValue(round(self.image.zoom_factor() * 100))
                self.zoom.setEnabled(True)
                self.rotation.setEnabled(True)
                return
        self.image.set_text(i18n.tr("无法预览此文件。" if self._read_only else "无法预览此文件。双击左侧附件可打开。"))

    def _start_docx_preview(self):
        self._docx_job = WordPreviewJob(self._docx_data)
        self._docx_job.completed.connect(self._finish_docx_preview)
        self._docx_job.start()

    def _finish_docx_preview(self, pdf_data, error):
        job, self._docx_job = self._docx_job, None
        if self._docx_data is None:
            return
        if job.data != self._docx_data:
            self._start_docx_preview()
            return
        if pdf_data and self._show_pdf(pdf_data):
            return
        # 第 4 级兜底：无 Word/WPS/LibreOffice 或转换失败时，直接用内置纯 Python 解析器预览 DOCX
        banner = i18n.tr({
            "timeout": "文档转换超时，已使用内置阅读器预览。双击附件可打开原文档。",
            "unavailable": "未找到可用的文档转换器，已使用内置阅读器预览。双击附件可打开原文档。",
        }.get(error, "文档转换失败，已使用内置阅读器预览。双击附件可打开原文档。"))
        html = render_docx_html(self._docx_data, banner=banner)
        if html:
            self._kind = "rich"
            self.rich.setHtml(html)
            self.zoom.setEnabled(False)
            self.stack.setCurrentWidget(self.rich)
            return
        message = {
            "unavailable": "未找到可用的文档转换器，内置阅读器也无法解析此文档。双击附件可打开。",
            "timeout": "文档预览超时。双击附件可打开。",
        }.get(error, "无法生成此文档的预览。双击附件可打开。")
        self.image.set_text(i18n.tr(message))

    def _show_text_preview(self):
        self._kind = "text"
        self.zoom.setEnabled(True)
        self._apply_zoom(self.zoom.value())
        self.stack.setCurrentWidget(self.text)

    def _show_pdf(self, data):
        from PySide6.QtPdf import QPdfDocument
        from PySide6.QtPdfWidgets import QPdfView

        if self.pdf is None:
            self.pdf = QPdfView(self)
            self._pdf_buffer = QBuffer(self.pdf)
            self.pdf.setDocument(QPdfDocument(self.pdf))
            self.pdf.setPageMode(QPdfView.PageMode.MultiPage)
            self.pdf.viewport().installEventFilter(self)
            self.pdf.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
            self.pdf.viewport().setToolTip(i18n.tr("按住左键拖动文档，Ctrl + 滚轮缩放。"))
            self.pdf.pageNavigator().currentPageChanged.connect(self._sync_page_number)
            self.stack.addWidget(self.pdf)
        self._pdf_buffer.setData(QByteArray(data))
        self._pdf_buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        document = self.pdf.document()
        document.load(self._pdf_buffer)
        if document.status() != QPdfDocument.Status.Ready or not document.pageCount():
            return False
        self._kind = "pdf"
        self.page.setRange(1, document.pageCount())
        self.page.setSuffix(f" / {document.pageCount()}")
        self.page.setEnabled(True)
        self.rotation.setEnabled(True)
        self.zoom.setEnabled(True)
        self.stack.setCurrentWidget(self.pdf)
        page_width = document.pagePointSize(0).width()
        margins = self.pdf.documentMargins()
        available = self.pdf.viewport().width() - margins.left() - margins.right() - 20
        initial_zoom = round(100 * max(1, available) / max(1, page_width))
        self.zoom.setValue(initial_zoom)
        self._apply_zoom(self.zoom.value())
        self._show_page(1)
        return True

    def _sync_page_number(self, index):
        if self._kind == "pdf" and not self.rotation.value():
            with QSignalBlocker(self.page):
                self.page.setValue(index + 1)

    def _show_page(self, page_number):
        if self._kind != "pdf":
            return
        index = page_number - 1
        if not self.rotation.value():
            self.stack.setCurrentWidget(self.pdf)
            self.pdf.pageNavigator().jump(index, QPointF())
            return
        if self._last_rendered_page != index:
            document = self.pdf.document()
            points = document.pagePointSize(index)
            self._pdf_render_factor = min(
                self._PDF_RENDER_SCALE, 2400 / max(1, points.width(), points.height()))
            size = (points * self._pdf_render_factor).toSize()
            self.image.set_pixmap(QPixmap.fromImage(document.render(index, size)))
            self.image.fit_to_view()
            self._last_rendered_page = index
        self.stack.setCurrentWidget(self.image)
        self.image.set_rotation(self.rotation.value())
        self._apply_zoom(self.zoom.value())

    def _apply_rotation(self, angle):
        if self._kind == "image":
            self.image.set_rotation(angle)
        elif self._kind == "pdf":
            self._show_page(self.page.value())

    def _apply_zoom(self, percent, position=None):
        factor = percent / 100
        if self._kind == "pdf":
            self.pdf.setZoomMode(self.pdf.ZoomMode.Custom)
            self.pdf.setZoomFactor(factor)
            if self.rotation.value():
                self.image.set_zoom_factor(factor / self._pdf_render_factor, position)
        elif self._kind == "image":
            self.image.set_zoom_factor(factor, position)
        elif self._kind == "text":
            font = self.font()
            font.setPointSizeF(max(1, font.pointSizeF() * factor))
            self.text.setFont(font)

    def _end_pdf_drag(self):
        self._pdf_drag_position = None
        self.pdf.viewport().setCursor(Qt.CursorShape.OpenHandCursor)

    def _pan_pdf(self, event):
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._pdf_drag_position = event.position().toPoint()
            self.pdf.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        elif kind == QEvent.Type.MouseMove and self._pdf_drag_position is not None:
            if not event.buttons() & Qt.MouseButton.LeftButton:
                self._end_pdf_drag()
                return False
            position = event.position().toPoint()
            delta = position - self._pdf_drag_position
            self._pdf_drag_position = position
            horizontal = self.pdf.horizontalScrollBar()
            vertical = self.pdf.verticalScrollBar()
            horizontal.setValue(horizontal.value() - delta.x())
            vertical.setValue(vertical.value() - delta.y())
        elif kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if self._pdf_drag_position is None:
                return False
            self._end_pdf_drag()
        elif kind == QEvent.Type.UngrabMouse and self._pdf_drag_position is not None:
            self._end_pdf_drag()
            return False
        else:
            return False
        event.accept()
        return True

    def eventFilter(self, watched, event):
        if self._kind == "pdf" and self.pdf is not None and watched is self.pdf.viewport():
            if self._pan_pdf(event):
                return True
        if (event.type() == QEvent.Type.MouseButtonDblClick
                and watched is self.image and self._kind in ("image", "pdf")):
            self.image.fit_to_view()
            scale = self.image.zoom_factor()
            if self._kind == "pdf":
                scale *= self._pdf_render_factor
            self.zoom.setValue(round(scale * 100))
            event.accept()
            return True
        if event.type() == QEvent.Type.Wheel and self._kind:
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier or watched is self.image:
                delta = event.angleDelta().y()
                if delta:
                    factor = 1.15 if delta > 0 else 1 / 1.15
                    # 图片视图以鼠标位置为锚点，PDF 原向视图由 Qt 负责页面布局。
                    with QSignalBlocker(self.zoom):
                        self.zoom.setValue(round(self.zoom.value() * factor))
                    self._apply_zoom(self.zoom.value(), event.position() if watched is self.image else None)
                event.accept()
                return True
        return super().eventFilter(watched, event)


class DeviceLibraryDialog(QDialog):
    """设备库编辑器：设备信息 / 多插头与引脚 / 附件（手册）。"""

    _stp_preview_scenes = OrderedDict()

    library_changed = Signal()
    called_devices_synced = Signal()
    connector_image_changed = Signal()

    def __init__(self, db, parent=None, *, device_id=None):
        super().__init__(parent)
        self.db = db
        self.current_id = None
        self._loading = False
        self._fixed_terminal_connector = False
        self._layout_preview_dirty = True
        self.setWindowTitle(i18n.tr("设备库管理"))
        self.resize(1020, 660)

        # 左侧：搜索 + 两个库并排（选项卡）的设备树
        left = QWidget()
        lv = QVBoxLayout(left)
        self.search = QLineEdit()
        self.search.setPlaceholderText(i18n.tr("搜索名称 / 物料型号"))
        self.usage_filter = make_device_usage_filter()
        self._filtered_used_device_ids = set()
        self.lib_tabs = QTabWidget()
        self.lib_tabs.setObjectName("deviceLibrarySidebar")
        _lib_bar = self.lib_tabs.tabBar()
        _lib_bar.setDrawBase(False)
        _lib_bar.setUsesScrollButtons(False)
        _lib_bar.setExpanding(True)
        _lib_bar.setElideMode(Qt.TextElideMode.ElideRight)
        self.trees = {}
        self.labels = {"global": "通用设备库", "project": "项目设备库"}
        for scope in ("global", "project", "called"):
            tree = BranchTree()
            tree.setHeaderHidden(True)
            tree.use_sidebar_style(compact_device_leaves=True)
            tree.setIndentation(SIDEBAR_INDENT)
            tree.installEventFilter(self)
            tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            tree.customContextMenuRequested.connect(
                lambda pos, tree=tree: self._device_tree_menu(tree, pos))
            tree.itemSelectionChanged.connect(self._on_select_device)
            self.trees[scope] = tree
        self.scope_pages, self.called_panel = make_device_library_pages(
            self.trees, self._sync_called_devices, "devlib/project_called_split")
        project_page = self.scope_pages["project"]
        project_page.setStretchFactor(0, 1)
        project_page.setStretchFactor(1, 1)
        for scope in ("global", "project"):
            self.lib_tabs.addTab(self.scope_pages[scope], i18n.tr(self.labels[scope]))
        self.tree = self.trees["project"]
        btns = QHBoxLayout()
        self.b_new, self.b_new_tree_subcat, self.b_copy, self.b_del, self.b_rename = (
            QToolButton() for _ in range(5))
        self._library_icons = (
            (self.b_new, "attachment_add", "新建零部件"),
            (self.b_new_tree_subcat, "folder_add", "新建子类型"),
            (self.b_copy, "copy", "复制"),
            (self.b_del, "delete", "删除"),
            (self.b_rename, "rename", "重命名"),
        )
        for button, icon, label in self._library_icons:
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setIcon(drawing_icons.tool_icon(icon))
            button.setIconSize(QSize(20, 20))
            button.setFixedSize(30, 30)
            button.setToolTip(i18n.tr(label))
            button.setAccessibleName(i18n.tr(label))
            btns.addWidget(button)
        lv.addWidget(self.search)
        options = QHBoxLayout()
        options.setSpacing(4)
        options.addWidget(self.usage_filter, 1)
        manage_types = QPushButton(i18n.tr("类型管理…"))
        manage_types.clicked.connect(self._open_category_manager)
        options.addWidget(manage_types)
        lv.addLayout(options)
        lv.addWidget(self.lib_tabs, 1)
        lv.addLayout(btns)

        # 右侧：选项卡
        tabs = QTabWidget()

        # -- 基本信息 --
        w1 = QWidget()
        form = QFormLayout(w1)
        self.cb_cat = QComboBox()
        _populate_category_combo(self.cb_cat)
        cat_row = QHBoxLayout()
        cat_row.addWidget(self.cb_cat, 1)
        self.cb_subcat = QComboBox()
        self.cb_subcat.setItemDelegate(_SubcategoryDelegate(self.cb_subcat))
        self.b_new_subcat = QPushButton(i18n.tr("新建子类型…"))
        sub_row = QHBoxLayout()
        sub_row.addWidget(self.cb_subcat, 1)
        sub_row.addWidget(self.b_new_subcat)
        self.cb_variant = QComboBox()
        for key, label in SYMBOL_VARIANTS:
            self.cb_variant.addItem(label, key)
        self.ed_name = QLineEdit()
        self.ed_part = QLineEdit()
        self.ed_remark = QPlainTextEdit()
        self.ed_remark.setFixedHeight(64)
        form.addRow(i18n.tr("元件类型:"), cat_row)
        form.addRow(i18n.tr("子类型:"), sub_row)
        form.addRow(i18n.tr("符号变体:"), self.cb_variant)
        form.addRow(i18n.tr("名称:"), self.ed_name)
        form.addRow(i18n.tr("物料型号:"), self.ed_part)
        form.addRow(i18n.tr("备注:"), self.ed_remark)
        hint = QLabel(i18n.tr("修改后自动保存（无需手动点击保存）"))
        hint.setStyleSheet("color:palette(mid);")
        form.addRow(hint)

        # -- 插头与引脚 --
        w2 = QWidget()
        self._connector_tab = w2
        self._connector_preview_dirty = True
        h2 = QHBoxLayout(w2)
        self.gb_conn = QGroupBox(i18n.tr("插头（可创建多个）"))
        v1 = QVBoxLayout(self.gb_conn)
        self.lbl_connector_usage = QLabel(i18n.tr(
            "继电器、开关等无插件元件无需填写插头型号。"
            "插头序号填写功能名称（如线圈、常开触点），无需上传线束端插头图示（仅用于线束图）。"))
        self.lbl_connector_usage.setWordWrap(True)
        v1.addWidget(self.lbl_connector_usage)
        self.conn_table = _CellTable(0, 3)
        self.conn_table.setItemDelegate(_ConnectorEditDelegate(self))
        self.conn_table.setHorizontalHeaderLabels(
            [i18n.tr("插头序号"), i18n.tr("零件端插头型号"), i18n.tr("线束端插头型号")])
        self.conn_table.horizontalHeader().setStretchLastSection(True)
        _polish_table(self.conn_table)
        self.conn_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.conn_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        cbtns = QHBoxLayout()
        self.b_add_conn = QPushButton(i18n.tr("添加插头"))
        self.b_del_conn = QPushButton(i18n.tr("删除插头"))
        cbtns.addWidget(self.b_add_conn)
        cbtns.addWidget(self.b_del_conn)
        cbtns.addStretch(1)
        self.b_conn_up, self.b_conn_down = self._order_buttons(cbtns, self._move_connector)
        v1.addWidget(self.conn_table, 1)
        v1.addLayout(cbtns)
        # 线束端插头图示：随插头保存，选中插头时在此页显示（滚轮缩放 / 左键拖动）
        self.conn_image_group = QGroupBox(i18n.tr("线束端插头图示（仅用于线束图）"))
        image_layout = QVBoxLayout(self.conn_image_group)
        self.lbl_conn_img = _ZoomPanImage()
        self.lbl_conn_img.set_text(i18n.tr("（未导入插头图片）"))
        ibtns = QHBoxLayout()
        self.b_conn_img = QPushButton(i18n.tr("导入图片…"))
        self.b_conn_img.setToolTip(i18n.tr("把图片导入到当前选中的插头"))
        self.b_conn_img_gallery = QPushButton(i18n.tr("从图库导入…"))
        self.b_conn_img_gallery.setIcon(theme.gallery_icon())
        self.b_conn_img_gallery.setToolTip(i18n.tr("从本地图库选择线束端插头图示"))
        self.b_conn_img_dxf = QPushButton(i18n.tr("导入 DXF…"))
        self.b_conn_img_dxf.setToolTip(i18n.tr("把 DXF 图示导入到当前选中的插头"))
        self.b_conn_img_capture = make_capture_button(
            self, self._capture_conn_img,
            tooltip="框选屏幕区域，直接作为当前插头的线束端图示",
            icon_only=False, icon_size=16,
        )
        self.b_conn_img_clear = QPushButton(i18n.tr("清除图片"))
        ibtns.addWidget(self.b_conn_img_gallery)
        ibtns.addWidget(self.b_conn_img)
        ibtns.addWidget(self.b_conn_img_capture)
        ibtns.addWidget(self.b_conn_img_dxf)
        ibtns.addWidget(self.b_conn_img_clear)
        ibtns.addStretch(1)
        self.slider_conn_dxf_width = QSlider(Qt.Orientation.Horizontal)
        self.slider_conn_dxf_width.setRange(10, 300)
        self.slider_conn_dxf_width.setSingleStep(1)
        self.slider_conn_dxf_width.setPageStep(10)
        self.slider_conn_dxf_width.setFixedWidth(130)
        self.slider_conn_dxf_width.setTracking(False)
        self.slider_conn_dxf_width.setEnabled(False)
        self.slider_conn_dxf_width.setToolTip(i18n.tr("导入带轮廓的 DXF 后可调整线宽"))
        self.sp_conn_dxf_width = QDoubleSpinBox()
        self.sp_conn_dxf_width.setRange(self.slider_conn_dxf_width.minimum() / 10,
                                       self.slider_conn_dxf_width.maximum() / 10)
        self.sp_conn_dxf_width.setDecimals(1)
        self.sp_conn_dxf_width.setSingleStep(0.1)
        self.sp_conn_dxf_width.setSuffix(" px")
        self.sp_conn_dxf_width.setKeyboardTracking(False)
        self.sp_conn_dxf_width.setAccessibleName(i18n.tr("DXF 线宽"))
        self.sp_conn_dxf_width.setEnabled(False)
        self.sp_conn_dxf_width.valueChanged.connect(
            lambda value: self.slider_conn_dxf_width.setValue(round(value * 10)))
        self.slider_conn_dxf_width.sliderMoved.connect(self._show_conn_dxf_width)
        self.slider_conn_dxf_width.valueChanged.connect(self._edit_conn_dxf_width)
        width_row = QHBoxLayout()
        width_row.addWidget(QLabel(i18n.tr("DXF 线宽")))
        width_row.addWidget(self.slider_conn_dxf_width)
        width_row.addWidget(self.sp_conn_dxf_width)
        width_row.addStretch(1)
        image_layout.addWidget(self.lbl_conn_img, 1)
        image_layout.addLayout(ibtns)
        image_layout.addLayout(width_row)
        self.pin_definition_group = QGroupBox(i18n.tr("引脚定义"))
        v2 = QVBoxLayout(self.pin_definition_group)
        self.lbl_terminal_pin_rule = QLabel(i18n.tr(
            "引脚栏留空时，说明中的 {pin} 显示自动端子序号（如 3）。"
            "输入文字或空格时，会原样接在序号后面（如填“ A”显示为“3 A”）。"
            "同一端子的多个引脚仍按表格顺序分别放置。"))
        self.lbl_terminal_pin_rule.setWordWrap(True)
        v2.addWidget(self.lbl_terminal_pin_rule)
        self.pin_table = _PinTable(0, len(self.PIN_FIELDS))
        self._pin_undo_connector = None
        self.pin_table.setItemDelegate(_TableTextDelegate(self.pin_table))
        self.pin_table.setHorizontalHeaderLabels(
            [i18n.tr(label) for label in self.PIN_TABLE_HEADERS[:-1]])
        pin_header = self.pin_table.horizontalHeader()
        pin_header.setStretchLastSection(False)
        pin_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((76, 120, 150, 180)):
            pin_header.resizeSection(column, width)
        self.pin_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.pin_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        _polish_table(self.pin_table)
        # 引脚可多选（Ctrl / Shift），便于一次删除多个引脚
        self.pin_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.pin_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        pbtns = QHBoxLayout()
        self.b_add_pin = _PinAddButton(i18n.tr("添加引脚"))
        self.b_add_pin.clicked.connect(self._add_pin)
        self.b_add_pin.popup_menu.addAction(i18n.tr("添加多个引脚…"), self._add_multiple_pins)
        self.b_del_pin = QPushButton(i18n.tr("删除引脚"))
        self.b_del_pin.setToolTip(i18n.tr("可按住 Ctrl / Shift 多选引脚后一次删除"))
        self.b_exp_pins = QPushButton(i18n.tr("导出引脚表格…"))
        self.b_exp_pins.setToolTip(i18n.tr(
            "把当前插头 / 端子序号的引脚导出为 Excel 或 CSV（引脚序号、"
            "引脚类型、引脚定义、备注、排序位置），便于批量编辑"))
        self.b_imp_pins = QPushButton(i18n.tr("导入引脚表格…"))
        self.b_imp_pins.setToolTip(i18n.tr(
            "用 Excel / CSV 表格替换当前选中的插头的全部引脚。"))
        pbtns.addWidget(self.b_add_pin)
        pbtns.addWidget(self.b_del_pin)
        pbtns.addStretch(1)
        pbtns.addWidget(self.b_exp_pins)
        pbtns.addWidget(self.b_imp_pins)
        self.b_pin_up, self.b_pin_down = self._order_buttons(pbtns, self._move_pins)
        v2.addWidget(self.pin_table, 1)
        v2.addLayout(pbtns)
        self.conn_preview_split = QSplitter(Qt.Orientation.Vertical)
        self.conn_preview_split.addWidget(self.gb_conn)
        self.conn_preview_split.addWidget(self.conn_image_group)
        self.conn_preview_split.setSizes([240, 300])
        self.conn_pins_split = QSplitter(Qt.Orientation.Horizontal)
        self.conn_pins_split.addWidget(self.conn_preview_split)
        self.conn_pins_split.addWidget(self.pin_definition_group)
        self.conn_pins_split.setStretchFactor(1, 1)
        self.conn_pins_split.setSizes([390, 540])
        for splitter in (self.conn_preview_split, self.conn_pins_split):
            splitter.setChildrenCollapsible(False)
            splitter.setHandleWidth(7)
        h2.addWidget(self.conn_pins_split)

        # -- 附件 --
        w3 = QWidget()
        attachment_layout = QHBoxLayout(w3)
        attachment_split = QSplitter(Qt.Orientation.Horizontal, w3)
        attachment_split.setChildrenCollapsible(False)
        attachment_layout.addWidget(attachment_split)
        attachment_panel = QWidget()
        v3 = QVBoxLayout(attachment_panel)
        v3.setContentsMargins(0, 0, 0, 0)
        self.att_list = _AttachmentList()
        self.att_list.files_dropped.connect(self._add_attachment_files)
        abtns = QHBoxLayout()
        abtns.setContentsMargins(8, 3, 8, 6)
        abtns.setSpacing(8)
        self.b_add_att, self.b_exp_att, self.b_rename_att, self.b_del_att = (
            QToolButton() for _ in range(4))
        self._attachment_icons = (
            (self.b_add_att, "attachment_add", "添加附件（手册）"),
            (self.b_exp_att, "attachment_export", "导出选中"),
            (self.b_rename_att, "rename", "重命名附件"),
            (self.b_del_att, "delete", "删除"),
        )
        self.b_capture_att = make_capture_button(
            self, self._capture_att,
            tooltip="框选屏幕区域，直接作为当前器件的附件图片保存",
            icon_only=True, icon_size=20, fixed_size=(34, 34),
        )
        abtns.addWidget(self.b_capture_att)
        for button, icon, label in self._attachment_icons:
            button.setIcon(drawing_icons.tool_icon(icon))
            button.setIconSize(QSize(20, 20))
            button.setFixedSize(34, 34)
            button.setToolTip(i18n.tr(label))
            button.setAccessibleName(i18n.tr(label))
            abtns.addWidget(button)
        self._style_attachment_buttons()
        abtns.addStretch(1)
        v3.addWidget(QLabel(i18n.tr("将文件拖到下方列表即可添加附件。")))
        v3.addWidget(self.att_list, 1)
        v3.addLayout(abtns)
        self.att_preview = _AttachmentPreview()
        attachment_split.addWidget(attachment_panel)
        attachment_split.addWidget(self.att_preview)
        attachment_split.setStretchFactor(0, 0)
        attachment_split.setStretchFactor(1, 1)
        attachment_split.setSizes([240, 680])
        remember_splitter(attachment_split, "devlib/attachment_split")
        self.b_rename_att.setEnabled(False)
        self.att_list.currentItemChanged.connect(self._preview_attachment)

        # -- 柜内布局图 --
        w5 = QWidget()
        v5 = QVBoxLayout(w5)
        self.layout_load_progress = LayoutLoadProgress(w5)
        v5.addWidget(self.layout_load_progress)
        self.lbl_layout_img = _ZoomPanImage()
        self.lbl_layout_img.set_text(i18n.tr("（未导入柜内布局图）"))
        lbtns = QHBoxLayout()
        self.b_layout_img = QPushButton(i18n.tr("导入图片…"))
        self.b_layout_draw = QPushButton(i18n.tr("手动绘制…"))
        self.b_layout_dxf = QPushButton(i18n.tr("导入 DXF…"))
        self.b_layout_stp = QPushButton(i18n.tr("导入 STP…"))
        self.b_layout_gallery = QPushButton(i18n.tr("从图库导入…"))
        self.b_layout_gallery.setIcon(theme.gallery_icon())
        self.b_layout_gallery.setToolTip(i18n.tr(
            "从本地图库选择图片 / DXF / STP，走与本地导入完全相同的处理链路"))
        self.b_layout_capture = make_capture_button(
            self, self._capture_layout_img,
            tooltip="框选屏幕区域，直接作为当前器件的柜内布局图",
            icon_only=False, icon_size=16,
        )
        self.b_layout_clear = QPushButton(i18n.tr("清除"))
        lbtns.addWidget(self.b_layout_img)
        lbtns.addWidget(self.b_layout_capture)
        lbtns.addWidget(self.b_layout_draw)
        lbtns.addWidget(self.b_layout_dxf)
        lbtns.addWidget(self.b_layout_stp)
        lbtns.addWidget(self.b_layout_gallery)
        lbtns.addWidget(self.b_layout_clear)
        lbtns.addStretch(1)
        v5.addWidget(QLabel(i18n.tr(
            "柜内布局图仅用于零部件在电控柜的布局使用，原理图、线束图、开孔图不受影响。")))
        size_form = QHBoxLayout()
        self.lbl_layout_w = QLabel(i18n.tr("布局图宽:"))
        self.sp_layout_w = QDoubleSpinBox()
        self.sp_layout_w.setRange(0, 5000)
        self.sp_layout_w.setDecimals(1)
        self.sp_layout_w.setSuffix(" mm")
        self.sp_layout_wh_note = QLabel(i18n.tr("高:"))
        self.sp_layout_h = QDoubleSpinBox()
        self.sp_layout_h.setRange(0, 5000)
        self.sp_layout_h.setDecimals(1)
        self.sp_layout_h.setSuffix(" mm")
        self.lbl_layout_d = QLabel(i18n.tr("深度:"))
        self.sp_layout_d = QDoubleSpinBox()
        self.sp_layout_d.setRange(0, 2000)
        self.sp_layout_d.setDecimals(1)
        self.sp_layout_d.setSuffix(" mm")
        self.lbl_layout_rot = QLabel(i18n.tr("旋转角度:"))
        self.sp_layout_rot = QDoubleSpinBox()
        self.sp_layout_rot.setRange(-360.0, 360.0)
        self.sp_layout_rot.setDecimals(1)
        self.sp_layout_rot.setSuffix(" °")
        self.sp_layout_rot.setToolTip(
            i18n.tr("布局图在安装板上的旋转角度（度），逆时针为正"))
        for wgt in (self.lbl_layout_w, self.sp_layout_w,
                    self.sp_layout_wh_note, self.sp_layout_h,
                    self.lbl_layout_d, self.sp_layout_d,
                    self.lbl_layout_rot, self.sp_layout_rot):
            size_form.addWidget(wgt)
        size_form.addStretch(1)
        v5.addLayout(size_form)
        v5.addWidget(QLabel(i18n.tr(
            "仅图片可修改宽高；DXF、手绘图按实际尺寸显示，可设置深度生成三维外形。"
            "STP 宽、高、深度由模型决定；所有来源均可修改旋转角度。")))
        # B1：左侧二维布局图 + 右侧常驻三维预览（导入 STP / 图片 / DXF 都显示）
        # B3：两块预览各加边框，左上角标注「二维预览图 / 三维预览图」。
        self.layout_split = QSplitter(Qt.Orientation.Horizontal)
        self.lbl_layout_img.setStyleSheet("border:none; background:#fafafa;")
        self.panel_layout_2d = _PreviewFrame(
            i18n.tr("二维预览图"), self.lbl_layout_img)
        self.layout_3d = _Layout3DView()
        self.layout_3d.setMinimumSize(180, 160)
        self.layout_3d.setToolTip(i18n.tr(
            "三维预览：左键拖动旋转、中键 / 右键拖动平移、滚轮缩放"))
        self.layout_3d.set_placeholder(
            i18n.tr("（未导入柜内布局图，暂无三维预览）"))
        self.panel_layout_3d = _PreviewFrame(
            i18n.tr("三维预览图"), self.layout_3d)
        # B3：三维里用颜色区分安装面（贴安装板的一面）与底面
        self.panel_layout_3d.add_legend(
            [(i18n.tr("安装面"), "#81c784"), (i18n.tr("底面"), "#64b5f6")])
        self.layout_split.addWidget(self.panel_layout_2d)
        self.layout_split.addWidget(self.panel_layout_3d)
        self.layout_split.setStretchFactor(0, 3)
        self.layout_split.setStretchFactor(1, 2)
        self.layout_split.setSizes([520, 320])
        v5.addWidget(self.layout_split, 1)
        v5.addLayout(lbtns)

        # -- 符号与点位 --
        self._symbol_tab = QWidget()
        v4 = QVBoxLayout(self._symbol_tab)
        self._symbol_hint = QLabel()
        self._symbol_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._symbol_hint.setWordWrap(True)
        v4.addWidget(self._symbol_hint, 1)
        self._symbol_footer = QHBoxLayout()
        self.b_sym_auto = QPushButton(i18n.tr("恢复自动布局"))
        self.b_sym_auto.setAutoDefault(False)
        self._symbol_footer.addWidget(self.b_sym_auto)
        self._symbol_footer.addStretch(1)
        v4.addLayout(self._symbol_footer)
        self._symbol_editor = None
        self._connector_symbols_dirty = False

        tabs.addTab(w1, i18n.tr("基本信息"))
        tabs.addTab(w2, i18n.tr("插头与引脚"))
        tabs.addTab(self._symbol_tab, i18n.tr("符号与点位"))
        tabs.addTab(w5, i18n.tr("柜内布局图"))
        tabs.addTab(w3, i18n.tr("附件"))
        layout_tip = QLabel(i18n.tr("柜内布局图涉及三维预览，打开时可能略有延迟"))
        layout_tip.setContentsMargins(8, 0, 4, 0)
        tabs.setCornerWidget(layout_tip, Qt.Corner.TopRightCorner)
        self._layout_tab = w5
        self.tab_pins_index = 1
        self._detail_tabs = tabs
        self._detail_page = QWidget()
        detail_layout = QVBoxLayout(self._detail_page)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        self.called_lock_label = QLabel(i18n.tr("此零部件为只读。同步到本机通用设备库后即可编辑。"))
        self.called_lock_label.setWordWrap(True)
        detail_layout.addWidget(self.called_lock_label)
        detail_layout.addWidget(tabs, 1)
        self._detail_stack = QStackedWidget()
        self._empty_detail = QWidget()
        self._detail_stack.addWidget(self._empty_detail)
        self._detail_stack.addWidget(self._detail_page)

        self.split = QSplitter()
        self.split.addWidget(left)
        self.split.addWidget(self._detail_stack)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 3)
        root = QVBoxLayout(self)
        root.addWidget(self.split, 1)
        bottom = QHBoxLayout()
        self.b_save = QPushButton(i18n.tr("保存工程到文件…"))
        self.b_save.setEnabled(db.path is None)
        bottom.addWidget(self.b_save)
        bottom.addStretch(1)
        self.b_close = QPushButton(i18n.tr("关闭"))
        self.b_close.setProperty("symbolPinPickClose", True)
        bottom.addWidget(self.b_close)
        root.addLayout(bottom)

        # 信号
        self.search.textChanged.connect(lambda *_: self.refresh_list())
        self.usage_filter.currentIndexChanged.connect(
            lambda *_: self.refresh_list(preserve_expansion=True))
        self.b_new.clicked.connect(self._new_device)
        self.b_new_tree_subcat.clicked.connect(self._new_tree_subcategory)
        self.b_copy.clicked.connect(self._copy_device)
        self.b_del.clicked.connect(self._del_device)
        self.b_rename.clicked.connect(self._rename_device)
        self.lib_tabs.currentChanged.connect(self._on_tab_changed)
        self.cb_cat.currentIndexChanged.connect(self._on_cat_changed)
        self.cb_subcat.currentIndexChanged.connect(self._autosave_now)
        self.cb_variant.currentIndexChanged.connect(self._autosave_now)
        self.b_new_subcat.clicked.connect(self._new_subcategory)
        self.ed_name.textChanged.connect(self._schedule_autosave)
        self.ed_part.textChanged.connect(self._schedule_autosave)
        self.ed_remark.textChanged.connect(self._schedule_autosave)
        self.ed_name.editingFinished.connect(self._on_name_finished)
        self.ed_part.editingFinished.connect(self._on_name_finished)
        self.conn_table.cellChanged.connect(self._conn_cell_changed)
        self.conn_table.clear_requested.connect(self._clear_connector_cells)
        self.conn_table.selectionModel().currentRowChanged.connect(self._on_connector_row_changed)
        self.b_add_conn.clicked.connect(self._add_conn)
        self.b_del_conn.clicked.connect(self._del_conn)
        self.pin_table.cellChanged.connect(self._pin_cell_changed)
        self.pin_table.paste_requested.connect(self._paste_pin_cells)
        self.pin_table.clear_requested.connect(self._clear_pin_cells)
        self.pin_table.itemSelectionChanged.connect(self._refresh_pin_order_buttons)
        self.b_del_pin.clicked.connect(self._del_pin)
        self.b_exp_pins.clicked.connect(self._export_pins_table)
        self.b_imp_pins.clicked.connect(self._import_pins_table)
        self.b_add_att.clicked.connect(self._add_att)
        self.b_exp_att.clicked.connect(self._exp_att)
        self.b_rename_att.clicked.connect(self._rename_att)
        self.b_del_att.clicked.connect(self._del_att)
        self.att_list.itemDoubleClicked.connect(self._open_att)
        self.b_conn_img.clicked.connect(lambda: self._import_conn_img())
        self.b_conn_img_gallery.clicked.connect(self._import_conn_img_from_gallery)
        self.b_conn_img_dxf.clicked.connect(lambda: self._import_conn_img_dxf())
        self.b_conn_img_clear.clicked.connect(self._clear_conn_img)
        self.b_layout_img.clicked.connect(lambda: self._import_layout_img())
        self.b_layout_draw.clicked.connect(self._draw_layout)
        self.b_layout_dxf.clicked.connect(lambda: self._import_layout_dxf())
        self.b_layout_stp.clicked.connect(lambda: self._import_layout_stp())
        self.b_layout_gallery.clicked.connect(self._import_layout_from_gallery)
        self.b_layout_clear.clicked.connect(self._clear_layout_img)
        self.sp_layout_w.valueChanged.connect(self._layout_size_changed)
        self.sp_layout_h.valueChanged.connect(self._layout_size_changed)
        self.sp_layout_d.valueChanged.connect(self._layout_size_changed)
        self.sp_layout_rot.valueChanged.connect(self._layout_size_changed)
        self._detail_tabs.currentChanged.connect(self._ensure_symbol_editor)
        self._detail_tabs.currentChanged.connect(self._ensure_connector_preview)
        self._detail_tabs.currentChanged.connect(self._ensure_layout_preview)
        self.b_sym_auto.clicked.connect(self._sym_auto)
        self.b_save.clicked.connect(self._request_save)
        self.b_close.clicked.connect(self._close)

        # 基本信息自动保存（停止输入后写库，切换设备时立即写库）
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(450)
        self._save_timer.timeout.connect(self._flush_autosave)
        self._connector_refresh_timer = QTimer(self)
        self._connector_refresh_timer.setSingleShot(True)
        self._connector_refresh_timer.setInterval(220)
        self._connector_refresh_timer.timeout.connect(self.library_changed.emit)
        self.library_changed.connect(self._connector_refresh_timer.stop)

        self._restore_layout()
        self.refresh_list(device_id)
        # C3：对话框里的按钮默认不允许“回车触发”（否则改完旋转角度按回车
        # 可能命中“新建”等默认按钮，变成新建零部件）。
        for _btn in self.findChildren(QPushButton):
            _btn.setAutoDefault(False)
            _btn.setDefault(False)

    def eventFilter(self, watched, event):
        # 切换到另一台设备后，焦点还在设备树。符号页打开时仍可直接粘贴。
        if (event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and watched in self.trees.values()
                and self.tree is not self.trees["called"]
                and event.matches(QKeySequence.StandardKey.Paste)
                and self._detail_tabs.currentWidget() is self._symbol_tab
                and SymbolEditorDialog.has_graphics_clipboard()):
            if event.type() == QEvent.Type.KeyPress:
                self._ensure_symbol_editor()
                if self._symbol_editor is None:
                    return super().eventFilter(watched, event)
                self._symbol_editor._paste_graphics()
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        # Esc 不关闭设备库，回车不触发默认按钮。
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            return
        super().keyPressEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self._ensure_layout_preview()

    def hideEvent(self, event):
        if self._connector_refresh_timer.isActive():
            self._connector_refresh_timer.stop()
            self.library_changed.emit()
        self.layout_load_progress.cancel()
        super().hideEvent(event)

    save_requested = Signal()

    def _request_save(self):
        self.save_requested.emit()

    def open_device(self, device_id):
        """按 id 定位并加载某台设备（供设备库面板双击直接进入配置）。"""
        with QSignalBlocker(self.search):
            self.search.clear()
        self.refresh_list(device_id)

    def refresh_if_device_removed(self):
        if self.current_id is not None and self.db.get_device_full(self.current_id) is None:
            self.current_id = None
            self.refresh_list(preserve_expansion=True)

    def refresh_project_usage(self):
        if (self.usage_filter.currentData() is not None
                and self.db.used_project_device_ids() != self._filtered_used_device_ids):
            self.refresh_list(preserve_expansion=True)

    def refresh_called_device_labels(self):
        called = self.db.called_device_ids()
        usage = self.usage_filter.currentData()
        current = self._called_label_state(
            d for d in self.db.list_devices(self.search.text(), scope="project", summary=True)
            if d["id"] in called and (usage is None
                                     or (d["id"] in self._filtered_used_device_ids) == usage))
        if current == self._called_labels:
            return
        self._refresh_device_trees(self.current_id, preserve_expansion=True)
        if self.current_id in called:
            self._load_detail()

    @staticmethod
    def _called_label_state(devices):
        return {d["id"]: (d["name"], d["part_number"]) for d in devices}

    # ---------- 列表 ----------
    def _on_tab_changed(self, index):
        page = self.lib_tabs.widget(index)
        if page is None or self._loading:
            return
        tree = self.trees["global"] if page is self.scope_pages["global"] else next(
            (self.trees[scope] for scope in ("project", "called")
             if self._selected_tree_data(self.trees[scope]) is not None), self.trees["project"])
        did = self._selected_tree_data(tree)
        did = did if isinstance(did, int) else None
        if did != self.current_id and not self._prepare_device_switch():
            with QSignalBlocker(self.lib_tabs):
                self.lib_tabs.setCurrentWidget(self._tab_for_tree(self.tree))
            return
        self.tree = tree
        self._sync_device_actions()
        if did != self.current_id:
            self.current_id = did
            if did is None:
                self._clear_detail()
            else:
                self._load_detail()

    def refresh_list(self, select_id=None, *, switch_confirmed=False, preserve_expansion=False):
        if (select_id is not None and select_id != self.current_id
                and not switch_confirmed and not self._prepare_device_switch()):
            select_id = None
        cur = select_id if select_id is not None else self.current_id
        self._refresh_device_trees(cur, preserve_expansion=preserve_expansion)
        did = self._selected_tree_data()
        did = did if isinstance(did, int) else cur
        # 搜索和类型树刷新不应丢弃当前设备的画布修改。
        if (did is not None and did == self.current_id and self._symbol_editor is not None
                and self._symbol_editor.has_unsaved_changes()
                and self.db.get_device_full(did) is not None):
            return
        self.current_id = did
        if did is None:
            self._clear_detail()
        else:
            self._load_detail()

    def _tab_for_tree(self, tree):
        return self.scope_pages["global" if tree is self.trees["global"] else "project"]

    def _sync_called_devices(self):
        if not self._prepare_device_switch():
            return
        if confirm_called_device_sync(self, self.db):
            self.refresh_list(preserve_expansion=True)
            self.called_devices_synced.emit()

    def _refresh_device_trees(self, cur, *, preserve_expansion=False):
        """重建设备树并定位当前设备，保留右侧详情。"""
        self._loading = True
        query = self.search.text().strip()
        catalog = device_type_catalog(self.db) if not query else None
        called = self.db.called_device_ids()
        conflicts = self.db.synced_conflict_ids()
        groups = {scope: [] for scope in self.trees}
        usage = self.usage_filter.currentData()
        filter_usage = usage is not None
        self._filtered_used_device_ids = self.db.used_project_device_ids() if filter_usage else set()
        for device in self.db.list_devices(query):
            if filter_usage and (device["id"] in self._filtered_used_device_ids) != usage:
                continue
            scope = "called" if device["id"] in called else device.get("scope", "project")
            groups[scope].append(device)
        self._called_labels = self._called_label_state(groups["called"])
        for scope, tree in self.trees.items():
            if preserve_expansion:
                expanded = {key for item, key in self._device_folders(tree) if item.isExpanded()}
            scoped = groups[scope]
            fill_device_tree(tree, scoped, cur, scope=scope,
                             expand=bool(query) and not preserve_expansion,
                             catalog=None if scope == "called" else catalog,
                             hide_empty=filter_usage)
            if preserve_expansion:
                for item, key in self._device_folders(tree):
                    item.setExpanded(key in expanded)
            if scope == "called":
                self.called_panel.set_sync_available(bool(called))
                for item in iter_tree_items(tree):
                    did = item.data(0, Qt.ItemDataRole.UserRole)
                    if isinstance(did, int) and self.db.called_device_is_read_only(did):
                        item.setToolTip(0, i18n.tr("尚未同步，零部件定义为只读"))
                continue
            if scope == "global":
                mark_synced_conflicts(tree, conflicts)
            self.lib_tabs.setTabText(self.lib_tabs.indexOf(self.scope_pages[scope]),
                i18n.trf("{label}（{n}）", label=i18n.tr(self.labels[scope]), n=len(scoped)))
        if isinstance(cur, int):
            self.tree = self.trees["called" if cur in called else self.db.device_scope(cur)]
            self.lib_tabs.setCurrentWidget(self._tab_for_tree(self.tree))
        elif self.lib_tabs.currentWidget() is self.scope_pages["global"]:
            self.tree = self.trees["global"]
        elif self.tree is self.trees["global"]:
            self.tree = self.trees["project"]
        self._loading = False
        self._sync_device_actions()

    @staticmethod
    def _device_folders(tree):
        for item in iter_tree_items(tree):
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(data, dict) and data.get("type") == "category":
                yield item, (data["category"], data.get("subcategory") or "")

    def _on_select_device(self):
        if self._loading:
            return
        tree = self.sender()
        if not isinstance(tree, QTreeWidget):
            tree = self.tree
        if self._tab_for_tree(tree) is not self.lib_tabs.currentWidget():
            return
        did = self._selected_tree_data(tree)
        if tree is not self.tree:
            if isinstance(did, int) and did != self.current_id and not self._prepare_device_switch():
                with QSignalBlocker(tree):
                    tree.clearSelection()
                return
            with QSignalBlocker(self.tree):
                self.tree.clearSelection()
            self.tree = tree
            if isinstance(did, int):
                self.current_id = did
                self._load_detail()
        if isinstance(did, int) and did != self.current_id:
            if self._prepare_device_switch():
                self.current_id = did
                self._load_detail()
            else:
                self._restore_device_selection()
        self._sync_device_actions()

    def _restore_device_selection(self):
        with QSignalBlocker(self.tree):
            for item in iter_tree_items(self.tree):
                if item.data(0, Qt.ItemDataRole.UserRole) == self.current_id:
                    self.tree.setCurrentItem(item)
                    self.tree.scrollToItem(item)
                    return
            self.tree.clearSelection()

    def _selected_tree_data(self, tree=None):
        selected = (self.tree if tree is None else tree).selectedItems()
        return selected[0].data(0, Qt.ItemDataRole.UserRole) if selected else None

    def _device_tree_menu(self, tree, pos):
        item = tree.itemAt(pos)
        if item is None:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not (isinstance(data, int) or isinstance(data, dict) and data.get("type") == "category"):
            return
        if not item.isSelected():
            tree.setCurrentItem(item)
        if not item.isSelected():
            return  # 切换设备时取消了未保存修改提示
        menu = QMenu(self)
        edit = None
        eplan = None
        if isinstance(data, dict) and tree is not self.trees["called"]:
            eplan = menu.addAction(i18n.tr("导入 EPLAN 设备…"))
            menu.addSeparator()
        if tree is self.trees["called"] and isinstance(data, int):
            edit_target = self.db.called_device_library_target(data)
            edit = menu.addAction(i18n.tr("修改零部件…"))
            edit.setEnabled(edit_target is not None)
            menu.addSeparator()
        actions = {}
        for button, _, label in self._library_icons:
            action = menu.addAction(i18n.tr(label))
            action.setEnabled(button.isEnabled())
            actions[action] = button
        selected = menu.exec(tree.viewport().mapToGlobal(pos))
        if eplan is not None and selected is eplan:
            from .eplan_dialog import import_eplan
            scope = "global" if tree is self.trees["global"] else "project"
            first = import_eplan(self, scope, data["category"], data.get("subcategory") or "")
            if first is not None:
                self.refresh_list(first, preserve_expansion=True)
                self.library_changed.emit()
        elif edit is not None and selected is edit:
            self.open_device(edit_target)
        elif selected in actions:
            actions[selected].click()

    def _sync_device_actions(self):
        data = self._selected_tree_data()
        is_device = isinstance(data, int)
        is_category = isinstance(data, dict) and data.get("type") == "category"
        self.b_new.setEnabled(data is None or is_device or is_category)
        self.b_new_tree_subcat.setEnabled(is_category)
        editable = is_device or (is_category and not category_presentation.fixed_category(
            data["category"], data.get("subcategory")))
        self.b_copy.setEnabled(is_device or is_category)
        self.b_del.setEnabled(is_device or (is_category and not category_presentation.category_deletion_protected(
            data["category"], data.get("subcategory"))))
        self.b_rename.setEnabled(editable)
        if self.tree is self.trees["called"]:
            self.b_new.setEnabled(False)
            self.b_new_tree_subcat.setEnabled(False)
            self.b_del.setEnabled(False)
            self.b_rename.setEnabled(False)

    def _selected_category(self):
        data = self._selected_tree_data()
        if isinstance(data, dict) and data.get("type") == "category":
            return data["category"], data.get("subcategory") or ""
        return None

    def _refresh_folder_selection(self, scope, category, path):
        _populate_category_combo(self.cb_cat, self.cb_cat.currentData())
        with QSignalBlocker(self.search):
            self.search.clear()
        self.refresh_list()
        tree = self.trees[scope]
        with QSignalBlocker(self.lib_tabs):
            self.lib_tabs.setCurrentWidget(self._tab_for_tree(tree))
        self.tree = tree
        for item in iter_tree_items(tree):
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(data, dict) and (data.get("category"), data.get("subcategory")) == (category, path):
                parent = item
                while parent is not None:
                    parent.setExpanded(True)
                    parent = parent.parent()
                tree.setCurrentItem(item)
                tree.scrollToItem(item)
                break
        self._sync_device_actions()

    def _rename_device(self):
        if self.tree is self.trees["called"]:
            return
        folder = self._selected_category()
        if folder:
            scope = "global" if self.tree is self.trees["global"] else "project"
            if not self._prepare_device_switch():
                return
            category, path = folder
            renamed = _rename_category(self, self.db, category, path)
            if renamed is not None:
                if self._symbol_editor is not None:
                    self._symbol_editor.mark_saved()
                self._refresh_folder_selection(scope, category, renamed)
                self.library_changed.emit()
            return
        if self._selected_tree_data() != self.current_id or self.current_id is None:
            return
        name, ok = QInputDialog.getText(
            self, i18n.tr("重命名"), i18n.tr("请输入新设备名称："), text=self.ed_name.text())
        if not ok:
            return
        if not name.strip():
            QMessageBox.warning(self, i18n.tr("重命名"), i18n.tr("名称不能为空。"))
            return
        name = name.strip()
        scope = self.db.device_scope(self.current_id)
        if self.db.device_name_in_scope(name, scope, exclude_id=self.current_id):
            QMessageBox.warning(self, i18n.tr("名称重复"),
                                i18n.trf("名称“{name}”已存在，请换一个名称。", name=name))
            return
        if name == self.ed_name.text() or not self._prepare_device_switch():
            return
        self.ed_name.setText(name)
        self._on_name_finished()

    def _refresh_category_icons(self):
        for tree in self.trees.values():
            category_icons.refresh_tree(tree)
        category_icons.refresh_combo(self.cb_cat)

    def _style_attachment_buttons(self):
        """统一附件栏图标按钮的边框/背景/悬停态，与截图按钮保持一致。"""
        colors = theme.palette(theme.current())
        bg = colors.get("btn_bg", "#eef1f5")
        border = colors.get("border", "#c8cfd8")
        hover = colors.get("btn_hover", "#e2ecf8")
        pressed = colors.get("btn_pressed") or hover
        css = (
            f"QToolButton{{padding:0;border:1px solid {border};border-radius:4px;background:{bg};}}"
            f"QToolButton:hover{{background:{hover};}}"
            f"QToolButton:pressed{{background:{pressed};}}"
            f"QToolButton:disabled{{opacity:0.45;}}"
        )
        for button, _icon, _label in self._attachment_icons:
            button.setStyleSheet(css)

    def apply_ui_theme(self, _key=None):
        self.called_panel.refresh_icon()
        self._refresh_category_icons()
        for button, icon, _label in self._attachment_icons + self._library_icons:
            button.setIcon(drawing_icons.tool_icon(icon))
        self._style_attachment_buttons()
        for button in (self.b_conn_img_gallery, self.b_layout_gallery):
            button.setIcon(theme.gallery_icon())
        for button in (self.b_conn_img_capture, self.b_capture_att, self.b_layout_capture):
            style_capture_button(button)
        for button in (self.b_conn_up, self.b_conn_down, self.b_pin_up, self.b_pin_down):
            theme.style_toolbar_button(button)
        if self._symbol_editor is not None:
            self._symbol_editor.apply_ui_theme()

    def _clear_detail(self):
        self._loading = True
        self.current_id = None
        self._save_timer.stop()
        self._detail_stack.setCurrentWidget(self._empty_detail)
        self._fixed_terminal_connector = False
        self.ed_name.clear()
        self.ed_part.clear()
        self.ed_remark.clear()
        self.cb_variant.setCurrentIndex(0)
        self.conn_table.setRowCount(0)
        self.pin_table.setRowCount(0)
        self.att_list.clear()
        self._refresh_conn_img()
        self._apply_term_terms(None)
        self.sp_layout_w.setValue(0)
        self.sp_layout_h.setValue(0)
        self.sp_layout_d.setValue(0)
        self.sp_layout_rot.setValue(0)
        self._apply_layout_lock(None)
        self._loading = False
        self._invalidate_layout_preview()
        self._reload_symbol_table()

    def _apply_term_terms(self, category):
        """端子排用“端子序号 / 引脚”术语，其他设备仍用“插头 / 针脚”。"""
        is_term = category == "terminal"
        self.lbl_terminal_pin_rule.setVisible(is_term)
        self.lbl_connector_usage.setVisible(bool(category) and not is_term)
        self.gb_conn.setTitle(i18n.tr(
            "端子序号（每片端子一个）" if is_term else "插头 / 接线分组"))
        # 端子排只需要终端子序号：端子型号与线束端型号两列隐藏
        self.conn_table.setHorizontalHeaderLabels(
            [i18n.tr("端子序号"), "", ""] if is_term
            else [i18n.tr("插头序号"), i18n.tr("零件端插头型号"),
                  i18n.tr("线束端插头型号")])
        self.conn_table.setColumnHidden(1, is_term)
        self.conn_table.setColumnHidden(2, is_term)
        self.b_add_conn.setText(i18n.tr("添加端子序号" if is_term else "添加插头"))
        self.b_del_conn.setText(i18n.tr("删除端子序号" if is_term else "删除插头"))
        self.b_imp_pins.setToolTip(i18n.tr(
            "用 Excel / CSV 表格替换当前选中的端子的全部引脚。引脚栏可空，空格会保留。"
            if is_term else
            "用 Excel / CSV 表格替换当前选中的插头的全部引脚。"))
        self.pin_table.setHorizontalHeaderLabels(
            [i18n.tr("引脚" if is_term else "引脚序号"),
             *(i18n.tr(label) for label in self.PIN_TABLE_HEADERS[1:-1])])
        self.b_conn_img.setText(i18n.tr("导入端子说明图…" if is_term
                                        else "导入图片…"))
        self._detail_tabs.setTabText(
            self.tab_pins_index,
            i18n.tr("端子序号与引脚" if is_term else "插头与引脚"))
        if hasattr(self, "lbl_layout_w"):
            # 端子排：布局图宽 = 单节宽度，数量在柜内布局里按项目调整
            self.lbl_layout_w.setText(i18n.tr("单节宽度:" if is_term else "布局图宽:"))
            self.sp_layout_h.setToolTip(i18n.tr(
                "单节高度；端子排总长 = 数量 × 单节宽度" if is_term else ""))

    # ---------- 详情 ----------
    def _load_detail(self, *, layout_image=None):
        if self._detail_tabs.currentWidget() is self._layout_tab and self.isVisible():
            self.layout_load_progress.show_start()
        dev = self.db.get_device_full(self.current_id)
        if dev is None:
            self._clear_detail()
            return
        self._apply_term_terms(dev.get("category"))
        self._loading = True
        # B3：没导入布局图时宽 / 高 / 深一律显示 0，不残留设备默认值。
        # 端子排例外：这里的宽度是「单节宽度」（零件自身尺寸），与布局图无关。
        source = self._layout_source(dev)
        has_layout = source is not None
        if has_layout or dev.get("category") == "terminal":
            self.sp_layout_w.setValue(float(dev.get("layout_w") or 0))
            self.sp_layout_h.setValue(float(dev.get("layout_h") or 0))
            self.sp_layout_d.setValue(float(dev.get("layout_d") or 0))
        else:
            self.sp_layout_w.setValue(0)
            self.sp_layout_h.setValue(0)
            self.sp_layout_d.setValue(0)
        self.sp_layout_rot.setValue(float(dev.get("layout_rot") or 0))
        self._apply_layout_lock(source)
        self.cb_cat.setCurrentIndex(max(0, self.cb_cat.findData(dev["category"])))
        _populate_subcategory_combo(self.cb_subcat, self.db, dev["category"],
                                    dev.get("subcategory") or "")
        sv = dev.get("symbol_variant") or ""
        idx = self.cb_variant.findData(sv)
        if idx < 0:
            # 旧数据/旧工程里的 auto：显示解析后的具体变体（保存后即落为手动值）
            idx = self.cb_variant.findData(
                resolve_variant(dev.get("category"), sv))
        self.cb_variant.setCurrentIndex(max(0, idx))
        self.ed_name.setText(dev["name"])
        self.ed_part.setText(dev["part_number"])
        self.ed_remark.setPlainText(dev["remark"])
        self._load_connectors(dev)
        self.att_list.clear()
        for a in dev["attachments"]:
            # 柜内布局图存在附件表里，但不在附件列表中出现
            if str(a.get("filename") or "").startswith(_INTERNAL_ATTACHMENT_PREFIXES):
                continue
            self._append_attachment_item(a["id"], a["filename"])
        self._loading = False
        self._invalidate_layout_preview(layout_image=layout_image, device=dev)
        self._reload_symbol_table()
        locked = self.tree is self.trees["called"]
        if locked:
            self.called_lock_label.setText(i18n.tr(
                "请在通用设备库中修改此零部件。" if self.db.called_device_library_target(self.current_id)
                else "此零部件为只读。同步到本机通用设备库后即可编辑。"))
        self.called_lock_label.setVisible(locked)
        for index in range(self._detail_tabs.count()):
            self._detail_tabs.widget(index).setEnabled(not locked)
        self._detail_stack.setCurrentWidget(self._detail_page)

    def _load_connectors(self, dev=None, *, selected_id=None):
        was_loading = self._loading
        self._loading = True
        dev = dev or self.db.get_device_full(self.current_id)
        cat = dev.get("category")
        variant = resolve_variant(cat, dev.get("symbol_variant") or "")
        is_term = cat == "terminal"
        self._fixed_terminal_connector = has_fixed_terminal_connector(dev)
        blocker = QSignalBlocker(self.conn_table)
        self.conn_table.setRowCount(0)
        selected_row = 0
        for conn in dev["connectors"]:
            row = self.conn_table.rowCount()
            if conn["id"] == selected_id:
                selected_row = row
            self.conn_table.insertRow(row)
            if is_term:
                values = (dev["name"] if self._fixed_terminal_connector else _term_seq_value(conn),
                          "", "")
            else:
                values = (conn.get("plug_no") or "", conn["model"],
                          conn.get("model_wire") or "")
            for col, val in enumerate(values):
                it = QTableWidgetItem(val)
                if self._fixed_terminal_connector:
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                it.setData(Qt.ItemDataRole.UserRole, conn["id"])
                self.conn_table.setItem(row, col, it)
        if self.conn_table.rowCount():
            self.conn_table.setCurrentCell(selected_row, 0)
        # 单体符号与端子排只允许 1 个插头（分离符号可多插头），已有 1 个时禁用“添加”
        limited = is_term or variant == "simple"
        self.b_add_conn.setEnabled(not (limited and self.conn_table.rowCount() >= 1))
        self.b_del_conn.setEnabled(not self._fixed_terminal_connector)
        self.b_del_conn.setToolTip(i18n.tr("端子序号随零部件名称更新，不能单独删除。")
                                   if self._fixed_terminal_connector else "")
        self.b_add_conn.setToolTip(
            i18n.tr("端子排只能有 1 个端子序号；多层请在引脚名里区分") if is_term
            else i18n.tr("单体符号只能有 1 个插头；如需多个请把符号变体改为分离符号或多页分布")
            if variant == "simple" else "")
        # 多插头 + 单体符号：插头行亮浅红色，提示需要删除后重新创建
        warn = (not is_term) and variant == "simple" and self.conn_table.rowCount() > 1
        if warn:
            bg = QBrush(QColor("#ffcdd2"))
            for r in range(self.conn_table.rowCount()):
                for c in range(self.conn_table.columnCount()):
                    cell = self.conn_table.item(r, c)
                    if cell is not None:
                        cell.setBackground(bg)
        self.conn_table.setToolTip(
            i18n.tr("该符号变体只能有 1 个插头；标红的插头需要删除后重新创建")
            if warn else "")
        blocker.unblock()
        self._loading = was_loading
        self._load_pins(dev)

    def _current_conn_id(self):
        row = self.conn_table.currentRow()
        if row < 0:
            return None
        it = self.conn_table.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _on_connector_row_changed(self, *_):
        if not self._loading:
            self._load_pins()

    def _load_pins(self, dev=None):
        was_loading = self._loading
        self._loading = True
        blocker = QSignalBlocker(self.pin_table)
        self.pin_table.setRowCount(0)
        cid = self._current_conn_id()
        if cid != self._pin_undo_connector:
            self.pin_table.undo_stack.clear()
            self._pin_undo_connector = cid
        if cid is not None:
            pins = (self.db.get_connector_pins(self.current_id, cid) if dev is None else
                    next((conn["pins"] for conn in dev["connectors"] if conn["id"] == cid), []))
            self.pin_table.setRowCount(len(pins))
            for row, pin in enumerate(pins):
                self._fill_pin_row(row, pin)
        blocker.unblock()
        self._loading = was_loading
        self._refresh_conn_img()
        self._refresh_connector_order_buttons()
        self._refresh_pin_order_buttons()

    def _fill_pin_row(self, row, pin):
        for col, field in enumerate(self.PIN_FIELDS):
            value = pin.get(field, "")
            cell = QTableWidgetItem(value)
            cell.setData(_PIN_SAVED_TEXT, value)
            if col == 0:
                cell.setData(Qt.ItemDataRole.UserRole, pin["id"])
            self.pin_table.setItem(row, col, cell)

    @staticmethod
    def _order_buttons(layout, move):
        buttons = []
        for arrow, label, step in (("↑", "上移", -1), ("↓", "下移", 1)):
            button = QToolButton()
            button.setText(arrow)
            button.setToolTip(i18n.tr(label))
            button.setAccessibleName(i18n.tr(label))
            button.setEnabled(False)
            theme.style_toolbar_button(button)
            button.setFixedWidth(theme.TOOL_BUTTON_WIDTH)
            button.clicked.connect(lambda _checked=False, step=step: move(step))
            layout.addWidget(button)
            buttons.append(button)
        return buttons

    def _refresh_connector_order_buttons(self):
        row = self.conn_table.currentRow()
        movable = not self._fixed_terminal_connector and self._current_conn_id() is not None
        self.b_conn_up.setEnabled(movable and row > 0)
        self.b_conn_down.setEnabled(movable and row < self.conn_table.rowCount() - 1)

    def _selected_pin_rows(self):
        return sorted({index.row() for index in self.pin_table.selectedIndexes()})

    def _refresh_pin_order_buttons(self):
        rows = self._selected_pin_rows()
        self.b_pin_up.setEnabled(bool(rows) and rows[0] > 0)
        self.b_pin_down.setEnabled(bool(rows) and rows[-1] < self.pin_table.rowCount() - 1)

    # ---------- 插头说明图 ----------
    def _refresh_connector_titles(self):
        row = self.conn_table.currentRow()
        item = self.conn_table.item(row, 0) if row >= 0 else None
        number = item.text().strip() if item is not None else ""
        prefix = f"{number} " if number else ""
        self.conn_image_group.setTitle(prefix + i18n.tr("线束端插头图示（仅用于线束图）"))
        self.pin_definition_group.setTitle(prefix + i18n.tr("引脚定义"))

    def _refresh_conn_img(self, image=None):
        """显示当前插头图示和保存的 DXF 线宽。"""
        if not hasattr(self, "lbl_conn_img"):
            return
        self._refresh_connector_titles()
        if image is None and self._detail_tabs.currentWidget() is not self._connector_tab:
            self._connector_preview_dirty = True
            return
        self._connector_preview_dirty = False
        if image is None:
            cid = self._current_conn_id()
            data = self.db.get_connector_image(cid) if cid is not None else None
            image = _decode_image_data(data)
        pm = QPixmap.fromImage(image)
        self._conn_dxf_outline = []
        self._conn_dxf_fills = []
        width = DEFAULT_CONNECTOR_DXF_LINE_WIDTH
        try:
            outline, fills = _connector_dxf_paths(image)
            saved_width = float(image.text("oc_dxf_line_width") or "2.2")
            if outline and math.isfinite(saved_width):
                self._conn_dxf_outline = outline
                self._conn_dxf_fills = fills
                self._conn_dxf_size = (image.width(), image.height())
                width = saved_width
        except (ValueError, TypeError):
            pass
        slider = self.slider_conn_dxf_width
        slider.blockSignals(True)
        slider.setValue(round(width * 10))
        slider.setEnabled(bool(self._conn_dxf_outline))
        slider.blockSignals(False)
        self.sp_conn_dxf_width.setEnabled(slider.isEnabled())
        self._show_conn_dxf_width(slider.value())
        self.lbl_conn_img.set_pixmap(pm)
        if pm.isNull():
            self.lbl_conn_img.set_text(i18n.tr("（未导入插头图片）"))
            return
        self.lbl_conn_img.set_text("")
        self.lbl_conn_img.fit_to_view()

    def _ensure_connector_preview(self, *_):
        if (self._connector_preview_dirty
                and self._detail_tabs.currentWidget() is self._connector_tab):
            self._refresh_conn_img()

    def _import_conn_img(self, path=None):
        cid = self._current_conn_id()
        is_term = self.cb_cat.currentData() == "terminal"
        label = i18n.tr("端子说明图" if is_term else "插头图片")
        if cid is None:
            QMessageBox.information(
                self, i18n.trf("导入{label}", label=label),
                i18n.tr("请先在上方插头列表中选择一个插头。"))
            return
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, i18n.trf("选择{label}", label=label), project_import_location(self.db),
                _image_filter() + ";;DXF 文件 (*.dxf)")
        if not path:
            return
        if type_of_name(path) == "dxf":
            self._import_conn_img_dxf(path)
            return
        title = i18n.trf("导入{label}", label=label)

        def load():
            data = Path(path).read_bytes()
            image = _decode_image_data(data)
            if image.isNull():
                raise ValueError(i18n.tr("无法读取该文件。"))
            record_import(path, "设备库 · 插头图示")
            return data, image

        with ImportProgress(self, title) as progress:
            try:
                data, image = progress.run("正在读取插头图片…", load)
            except (OSError, ValueError) as exc:
                progress.hide()
                QMessageBox.warning(self, title, str(exc))
                return
            self.db.set_connector_image(cid, data)
            self._set_connector_gallery_source(cid, path, data)
            self.connector_image_changed.emit()
            self._refresh_conn_img(image)

    def _capture_conn_img(self):
        cid = self._current_conn_id()
        is_term = self.cb_cat.currentData() == "terminal"
        label = i18n.tr("端子说明图" if is_term else "插头图片")
        if cid is None:
            QMessageBox.information(
                self, i18n.trf("截取{label}", label=label),
                i18n.tr("请先在上方插头列表中选择一个插头。"))
            return

        def _apply(image, png_bytes, _fname):
            if self._current_conn_id() != cid:
                return
            self.db.set_connector_image(cid, png_bytes)
            self.db.set_connector_gallery_source(cid, None)
            self.connector_image_changed.emit()
            self._refresh_conn_img(image)

        run_screen_capture(self, _apply)

    def _import_conn_img_from_gallery(self):
        if self._current_conn_id() is None:
            QMessageBox.information(
                self, i18n.tr("从图库导入"), i18n.tr("请先选择要导入到的插头。"))
            return
        paths = pick_gallery_files(self, multi=False, types=("image", "dxf"),
                                   title=i18n.tr("从图库导入线束端插头图示"))
        if not paths:
            return
        if type_of_name(paths[0]) not in ("image", "dxf"):
            QMessageBox.information(self, i18n.tr("从图库导入"),
                                    i18n.tr("请选择图片或 DXF 类型的图库条目。"))
            return
        self._import_conn_img(paths[0])

    def _import_conn_img_dxf(self, path=None):
        """把 DXF 图示渲染后保存到当前选中的插头。"""
        cid = self._current_conn_id()
        if cid is None:
            QMessageBox.information(
                self, i18n.tr("导入 DXF"),
                i18n.tr("请先在上方插头列表中选择一个插头。"))
            return
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, i18n.tr("选择 DXF 文件"), project_import_location(self.db),
                i18n.tr("DXF 文件 (*.dxf);;所有文件 (*.*)"))
        if not path:
            return
        try:
            import ezdxf  # noqa: F401
        except ImportError:
            QMessageBox.warning(
                self, i18n.tr("导入 DXF"),
                i18n.tr("导入 DXF 需要 ezdxf 库。\n请在命令行运行：\n    pip install ezdxf"))
            return
        from .gallery import _encode_png

        def load():
            image = _render_dxf_preview(path)
            png = _encode_png(image) if not image.isNull() else None
            original = Path(path).read_bytes() if png else None
            if original:
                record_import(path, "设备库 · 插头图示 DXF")
            return image, png, original

        try:
            image, png, original = run_import(self, "导入 DXF", "正在生成插头 DXF 图示…", load)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导入 DXF"), str(exc))
            return
        if not png:
            QMessageBox.warning(
                self, i18n.tr("导入 DXF"),
                i18n.tr("无法读取该 DXF，文件中没有可用的线条。"))
            return
        self.db.set_connector_image(cid, png)
        self._set_connector_gallery_source(cid, path, original)
        self.connector_image_changed.emit()
        self._refresh_conn_img(image)

    def _show_conn_dxf_width(self, value):
        with QSignalBlocker(self.sp_conn_dxf_width):
            self.sp_conn_dxf_width.setValue(value / 10)

    def _edit_conn_dxf_width(self, value):
        cid = self._current_conn_id()
        if cid is None or not self._conn_dxf_outline:
            return
        self._show_conn_dxf_width(value)
        width, height = self._conn_dxf_size
        result = _draw_connector_dxf(self._conn_dxf_outline, width, height, value / 10,
                                     fills=self._conn_dxf_fills)
        if not self._save_conn_dxf_image(cid, result):
            self._refresh_conn_img()

    def _save_conn_dxf_image(self, cid, image):
        buffer = QBuffer()
        if not buffer.open(QBuffer.OpenModeFlag.WriteOnly) or not image.save(buffer, "PNG"):
            QMessageBox.warning(
                self, i18n.tr("导入 DXF"),
                i18n.tr("无法生成 DXF 预览图。"))
            return False
        self.db.set_connector_image(cid, bytes(buffer.data()))
        self.connector_image_changed.emit()
        self._refresh_conn_img()
        return True

    def _set_connector_gallery_source(self, cid, path=None, data=None):
        prefix = f"{Database.GALLERY_CONNECTOR_PREFIX}{cid}__"
        self.db.set_device_gallery_source(self.current_id, prefix, os.path.basename(path) if path else "", data)

    def _clear_conn_img(self):
        cid = self._current_conn_id()
        if cid is None:
            return
        self.db.set_connector_image(cid, None)
        self._set_connector_gallery_source(cid)
        self.connector_image_changed.emit()
        self._refresh_conn_img()

    # ---------- 设备操作 ----------
    def _on_cat_changed(self, *_):
        """切换父类型：重建子类型下拉（回到“无子类型”），再自动保存。"""
        if not self._loading:
            _populate_subcategory_combo(self.cb_subcat, self.db,
                                        self.cb_cat.currentData(), "")
        self._autosave_now()

    def _open_category_manager(self):
        """打开类型管理；关闭后重读当前设备（子类型可能被重命名/删除）。"""
        data = self._selected_tree_data()
        manager = CategoryManagerDialog(self.db, self)
        if isinstance(data, dict):
            manager.select_type(data["category"], data.get("subcategory") or None)
        manager.exec()
        if not manager.modified:
            return
        self._refresh_types()

    def _new_subcategory(self):
        cat = self.cb_cat.currentData()
        path = _prompt_new_subcategory(self, self.db, cat, self.cb_subcat.currentData() or "")
        if path is None:
            return
        _populate_subcategory_combo(self.cb_subcat, self.db, cat, path)
        if self.current_id is not None:
            self._save_timer.stop()
            self._flush_autosave(preserve_draft=True)
        else:
            self.library_changed.emit()
        self.refresh_list()

    def refresh_category_presentation(self, *, preserve_expansion=False):
        path = self.cb_subcat.currentData() or ""
        _populate_category_combo(self.cb_cat, self.cb_cat.currentData())
        _populate_subcategory_combo(self.cb_subcat, self.db, self.cb_cat.currentData(), path)
        self.refresh_list(preserve_expansion=preserve_expansion)

    def _refresh_types(self, *, preserve_expansion=False):
        self.refresh_category_presentation(preserve_expansion=preserve_expansion)
        self.library_changed.emit()

    def _new_tree_subcategory(self):
        selected = self._selected_category()
        if selected is None:
            return
        category, parent_path = selected
        scope = "global" if self.tree is self.trees["global"] else "project"
        path = _prompt_new_subcategory(self, self.db, category, parent_path, scope=scope)
        if path is not None:
            self._refresh_folder_selection(scope, category, path)
            self.library_changed.emit()

    def _new_device(self):
        """按当前选中的类型、文件夹或设备预选新建位置。"""
        if not self.b_new.isEnabled():
            return
        selected = self._selected_tree_data()
        if isinstance(selected, int):
            selected = self.db.get_device_full(selected)
        selected = selected or {}
        scope = "global" if self.tree is self.trees["global"] else "project"
        dlg = NewDeviceDialog(self.db, self, category=selected.get("category", "other"),
                              subcategory=selected.get("subcategory") or "", scope=scope)
        dlg.types_changed.connect(lambda: self._refresh_types(preserve_expansion=True))
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.created_device_id is None:
            return
        self.refresh_list(dlg.created_device_id, preserve_expansion=True)
        self.library_changed.emit()

    def _copy_device(self):
        folder = self._selected_category()
        scope = "global" if self.tree is self.trees["global"] else "project"
        try:
            if folder:
                category, path = folder
                if path:
                    copied = self.db.copy_subcategory(category, path, scope)
                    self._refresh_folder_selection(scope, category, copied)
                else:
                    copied = self.db.copy_category(category, scope)
                    self._refresh_folder_selection(scope, copied, "")
            else:
                device_id = self._selected_tree_data()
                if not isinstance(device_id, int) or not self._prepare_device_switch():
                    return
                full = self.db.get_device_full(device_id)
                if full is None:
                    return
                name = self.db.unique_copy_name(full["name"], scope)
                new_id = self.db.copy_device(device_id, name=name)
                if new_id is None:
                    return
                with QSignalBlocker(self.search):
                    self.search.clear()
                self.refresh_list(new_id, switch_confirmed=True)
        except (sqlite3.DatabaseError, ValueError) as exc:
            QMessageBox.warning(self, i18n.tr("复制"), str(exc))
            return
        self.library_changed.emit()

    def _del_device(self):
        if self.tree is self.trees["called"]:
            return
        folder = self._selected_category()
        if folder:
            scope = "global" if self.tree is self.trees["global"] else "project"
            category, path = folder
            if not _delete_category(self, self.db, category, path,
                                    prepare=self._prepare_device_switch):
                return
            if self._symbol_editor is not None:
                self._symbol_editor.mark_saved()
            self._refresh_folder_selection(scope, category, path.rpartition("/")[0])
            self.library_changed.emit()
            return
        if self.current_id is None or self._selected_tree_data() != self.current_id:
            return
        device_id = self.current_id
        try:
            self.db.check_devices_deletable([device_id])
        except (ValueError, sqlite3.DatabaseError) as exc:
            QMessageBox.warning(self, i18n.tr("删除设备"), str(exc))
            return
        r = QMessageBox.question(
            self, i18n.tr("删除设备"),
            i18n.tr("确定删除该设备？其插头、引脚、附件将一并删除。"))
        if r != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.delete_device(device_id)
        except (ValueError, sqlite3.DatabaseError) as exc:
            QMessageBox.warning(self, i18n.tr("删除设备"), str(exc))
            return
        self.current_id = None
        self.refresh_list(preserve_expansion=True)
        self.library_changed.emit()

    # ---------- 基本信息自动保存 ----------
    def _schedule_autosave(self, *_):
        if (self._loading or self.current_id is None
                or self.tree is self.trees["called"]):
            return
        self._save_timer.start()

    def _autosave_now(self, *_):
        if (self._loading or self.current_id is None
                or self.db.called_device_is_read_only(self.current_id)):
            return
        self._save_timer.stop()
        self._flush_autosave()
        # 切换元件类型/符号变体后立即刷新插头区：端子排术语、可添加数量限制
        # 都已变化，不必删除插头再重新添加
        if self.current_id is not None:
            self._apply_term_terms(self.cb_cat.currentData())
            self._load_connectors()

    def _on_name_finished(self):
        if (self._loading or self.current_id is None
                or self.db.called_device_is_read_only(self.current_id)):
            return
        self._save_timer.stop()
        self._flush_autosave(interactive=True)

    def _flush_autosave(self, interactive=False, *, preserve_draft=False):
        """把基本信息写入设备库。"""
        if (self._loading or self.current_id is None
                or self.tree is self.trees["called"]):
            return
        name = self.ed_name.text().strip() or "未命名设备"
        # B3：没有布局图时输入框显示 0，保存时不要把库里已有的布局尺寸冲掉
        # （端子排的「单节宽度」属于零件尺寸，始终保存）。
        layout_kw = {}
        category = self.cb_cat.currentData()
        subcategory = self.cb_subcat.currentData() or ""
        if self._layout_att_id() is not None or category == "terminal":
            layout_kw = self._layout_edit_values()
        self.db.update_device(self.current_id,
                              category=category,
                              subcategory=subcategory,
                              symbol_variant=self.cb_variant.currentData(),
                              name=name,
                              part_number=self.ed_part.text().strip(),
                              remark=self.ed_remark.toPlainText(),
                              **layout_kw)
        if layout_kw:
            self.db.sync_device_layout(self.current_id, dimensions_only=True)
        item = self.tree.currentItem()
        parent = item.parent() if item and self._selected_tree_data() == self.current_id else None
        group = (parent.data(0, Qt.ItemDataRole.UserRole) or {}) if parent else {}
        if (group.get("category"), group.get("subcategory", "")) != (category, subcategory):
            self._refresh_device_trees(self.current_id)
        else:
            self._refresh_current_item_text(name)
        if self._fixed_terminal_connector and self.conn_table.rowCount():
            with QSignalBlocker(self.conn_table):
                self.conn_table.item(0, 0).setText(name)
            self._refresh_connector_titles()
        self._reload_symbol_table(preserve_draft=preserve_draft)
        self.library_changed.emit()

    def _layout_size_changed(self, *_):
        """柜内布局图宽高 / 旋转角度变化后立即写库（数字输入不会触发 textChanged）。"""
        if self._loading or self.current_id is None:
            return
        self.db.update_device(self.current_id, **self._layout_edit_values())
        self.db.sync_device_layout(self.current_id, dimensions_only=True)
        # C3：旋转角度实时预览（改值立即看到旋转后的布局图）
        if self._detail_tabs.currentWidget() is self._layout_tab:
            self.lbl_layout_img.set_rotation(self.sp_layout_rot.value())
            if self._layout_preview_dirty:
                self._ensure_layout_preview()
            else:
                self._refresh_layout_3d()
        else:
            self._layout_preview_dirty = True
        self.library_changed.emit()

    def _refresh_current_item_text(self, name):
        item = self.tree.currentItem()
        if item is None or item.data(0, Qt.ItemDataRole.UserRole) != self.current_id:
            return
        part_number = self.ed_part.text().strip()
        item.setText(0, name + (f"   ({part_number})" if part_number else ""))

    def _close(self):
        self.accept()

    def done(self, result):
        if not self._prepare_device_switch():
            return
        if self._symbol_editor is not None and self._symbol_editor.has_unsaved_changes():
            self._reload_symbol_table()  # 关闭时舍弃画布修改
        self._save_layout()
        super().done(result)

    def _prepare_device_switch(self):
        """处理当前符号的未保存修改，取消时保留画布。"""
        editor = self._symbol_editor
        if editor is not None and editor.has_unsaved_changes():
            if self._connector_symbols_dirty:
                self._reload_symbol_table(preserve_draft=True)
                editor = self._symbol_editor
            choice = QMessageBox.question(
                self, i18n.tr("保存符号"),
                i18n.tr("图形化点位编辑器有未保存的修改，是否保存？"),
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Save)
            if choice == QMessageBox.StandardButton.Save:
                editor.request_save()
                if editor.has_unsaved_changes():
                    return False
            elif choice != QMessageBox.StandardButton.Discard:
                return False
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._flush_autosave()
        return True

    # ---------- 窗口布局持久化 ----------
    def _save_layout(self):
        """记住窗口尺寸、左右分栏位置与表格列宽，下次打开时恢复。"""
        s = QSettings()
        s.setValue("devlib/geometry", self.saveGeometry())

    def _restore_layout(self):
        s = QSettings()
        geo = s.value("devlib/geometry")
        if isinstance(geo, QByteArray):
            self.restoreGeometry(geo)
        for key, splitter in (("split", self.split),
                              ("conn_preview_split", self.conn_preview_split),
                              ("conn_pins_split", self.conn_pins_split),
                              ("cabinet_layout_split", self.layout_split)):
            remember_splitter(splitter, "devlib/" + key)
        remember_header(self.conn_table.horizontalHeader(), "devlib/conn_header")
        remember_header(self.pin_table.horizontalHeader(), "devlib/pin_header_v3")

    # ---------- 插头操作 ----------
    def _conn_cell_changed(self, row, col):
        item = self.conn_table.item(row, col)
        if item is not None:
            self._save_connector_cells([(item, item.text())])

    def _clear_connector_cells(self):
        table = self.conn_table
        self._save_connector_cells([(item, "") for item in table.selectedItems()
                                    if item.text() and not table.isColumnHidden(item.column())])

    def _save_connector_cells(self, changes):
        if self._loading or self.current_id is None or self._fixed_terminal_connector:
            return
        edits = {}
        cells = []
        is_terminal = self.cb_cat.currentData() == "terminal"
        for item, value in changes:
            cid = item.data(Qt.ItemDataRole.UserRole)
            if cid is None or not (item.flags() & Qt.ItemFlag.ItemIsEditable):
                continue
            column = item.column()
            fields = edits.setdefault(cid, {})
            fields[("plug_no", "model", "model_wire")[column]] = value
            if is_terminal and column == 0:
                # 可编辑的端子序号同时保存在型号和插头序号中。
                fields["model"] = value
            cells.append((item, value))
        if not edits:
            return
        self.db.update_connectors(edits)
        with QSignalBlocker(self.conn_table):
            for item, value in cells:
                if item.text() != value:
                    item.setText(value)
        if any(item.column() == 0 and item.row() == self.conn_table.currentRow() for item, _ in cells):
            self._refresh_connector_titles()
        self._schedule_connector_refresh()

    def _add_conn(self):
        if self.current_id is None or self._fixed_terminal_connector:
            return
        n = self.conn_table.rowCount() + 1
        is_term = self.cb_cat.currentData() == "terminal"
        variant = resolve_variant(self.cb_cat.currentData(),
                                  self.cb_variant.currentData())
        if self.conn_table.rowCount() >= 1 and variant == "simple" and not is_term:
            QMessageBox.warning(
                self, i18n.tr("无法添加"),
                i18n.tr("单体符号只能有 1 个插头；如需多个插头，请先在“基本信息”里把"
                        "符号变体改为“分离符号”或“多页分布”。"))
            return
        try:
            cid = self.db.add_connector(self.current_id, f"端子{n}" if is_term else str(n))
        except ValueError as exc:
            QMessageBox.warning(self, i18n.tr("无法添加"), str(exc))
            return
        self._load_connectors(selected_id=cid)
        self._reload_symbol_table(preserve_draft=True)
        self.library_changed.emit()

    def _del_conn(self):
        if self._fixed_terminal_connector:
            return
        cid = self._current_conn_id()
        if cid is None:
            return
        self.db.delete_connector(cid)
        self._load_connectors()
        self._reload_symbol_table(preserve_draft=True)
        self.library_changed.emit()

    def _move_connector(self, step):
        cid = self._current_conn_id()
        if self.current_id is None or cid is None or self._fixed_terminal_connector:
            return
        if self.db.move_connector(self.current_id, cid, step):
            self._load_connectors(selected_id=cid)
            self._reload_symbol_table(preserve_draft=True)
            self.library_changed.emit()

    # ---------- 引脚操作 ----------
    def _move_pins(self, step):
        cid = self._current_conn_id()
        if cid is None:
            return
        table = self.pin_table
        ids = [table.item(row, 0).data(Qt.ItemDataRole.UserRole) for row in range(table.rowCount())]
        selected = [(ids[index.row()], index.column()) for index in table.selectedIndexes()]
        order = self.db.move_pins(cid, {pid for pid, _ in selected}, step)
        if not order:
            return
        if set(ids) != set(order):
            self.pin_table.undo_stack.clear()
            self._load_pins()
            self._schedule_connector_refresh()
            return
        destinations = {pid: row for row, pid in enumerate(order)}
        changed = [(row, pid) for row, pid in enumerate(ids) if pid != order[row]]
        with QSignalBlocker(table):
            table.clearSelection()
            moved = {pid: [table.takeItem(row, col) for col in range(table.columnCount())]
                     for row, pid in changed}
            for pid, items in moved.items():
                for col, item in enumerate(items):
                    table.setItem(destinations[pid], col, item)
            model = table.selectionModel()
            row, col = min((destinations[pid], col) for pid, col in selected)
            model.setCurrentIndex(table.model().index(row, col), QItemSelectionModel.SelectionFlag.NoUpdate)
            for pid, col in selected:
                model.select(table.model().index(destinations[pid], col),
                             QItemSelectionModel.SelectionFlag.Select)
            table.scrollToItem(table.item(row, col))
        self._refresh_pin_order_buttons()
        self._schedule_connector_refresh()

    def _pin_cell_changed(self, row, col):
        if self._loading:
            return
        self._edit_pin_cells([(row, col, self.pin_table.item(row, col).text())])

    def _paste_pin_cells(self, row, col, cells):
        if (row + len(cells) > self.pin_table.rowCount()
                or any(col + len(values) > self.pin_table.columnCount() for values in cells)):
            QMessageBox.information(self, i18n.tr("粘贴"), i18n.tr("粘贴范围超出引脚表格。"))
            return
        self._edit_pin_cells((r, c, value) for r, values in enumerate(cells, row)
                             for c, value in enumerate(values, col))

    def _clear_pin_cells(self):
        self._edit_pin_cells((index.row(), index.column(), "")
                             for index in self.pin_table.selectedIndexes())

    def _edit_pin_cells(self, changes):
        before, after = {}, {}
        for row, col, value in changes:
            pin_id = self.pin_table.item(row, 0).data(Qt.ItemDataRole.UserRole)
            saved = self.pin_table.item(row, col).data(_PIN_SAVED_TEXT)
            if value != saved:
                key = (pin_id, col)
                before[key], after[key] = saved, value
        if after:
            self.pin_table.undo_stack.push(_PinCellEdit(self._apply_pin_cell_edits, before, after))

    def _apply_pin_cell_edits(self, changes):
        table = self.pin_table
        rows = {table.item(row, 0).data(Qt.ItemDataRole.UserRole): row
                for row in range(table.rowCount())}
        edits = {}
        for (pin_id, col), value in changes.items():
            edits.setdefault(pin_id, {})[self.PIN_FIELDS[col]] = value
        self.db.update_pins(edits)
        with QSignalBlocker(table):
            for (pin_id, col), value in changes.items():
                cell = table.item(rows[pin_id], col)
                cell.setData(_PIN_SAVED_TEXT, value)
                cell.setText(value)
        self._schedule_connector_refresh()

    def _schedule_connector_refresh(self):
        """先保存单元格，再合并原理图刷新；符号页按需加载最新数据。"""
        self._connector_symbols_dirty = True
        self._connector_refresh_timer.start()

    def _add_pin(self):
        self._append_pin_rows(1)

    def _add_multiple_pins(self):
        if self._current_conn_id() is None:
            return
        count, accepted = QInputDialog.getInt(
            self, i18n.tr("添加多个引脚…"), i18n.tr("要添加的引脚数量:"), 10, 1, 10000)
        if accepted:
            self._append_pin_rows(count)

    def _append_pin_rows(self, count):
        cid = self._current_conn_id()
        if cid is None:
            return
        first = self.pin_table.rowCount()
        is_term = self.cb_cat.currentData() == "terminal"
        labels = ["" if is_term else str(row + 1) for row in range(first, first + count)]
        pin_ids = self.db.add_pins(cid, labels)
        with QSignalBlocker(self.pin_table):
            self.pin_table.setRowCount(first + len(pin_ids))
            for row, (pin_id, label) in enumerate(zip(pin_ids, labels), first):
                self._fill_pin_row(row, {"id": pin_id, "number": label})
            self.pin_table.setCurrentCell(first + len(pin_ids) - 1, 0,
                                          QItemSelectionModel.SelectionFlag.ClearAndSelect)
        self._refresh_pin_order_buttons()
        self._schedule_connector_refresh()

    def _del_pin(self):
        """删除引脚：支持 Ctrl / Shift 多选后一次删除多个。"""
        rows = self._selected_pin_rows()
        if not rows:
            row = self.pin_table.currentRow()
            rows = [row] if row >= 0 else []
        pids = []
        for row in rows:
            it = self.pin_table.item(row, 0)
            pid = it.data(Qt.ItemDataRole.UserRole) if it else None
            if pid is not None:
                pids.append(pid)
        if not pids:
            return
        if len(pids) > 1:
            reply = QMessageBox.question(
                self, i18n.tr("删除引脚"),
                i18n.trf("确定要删除所选的 {n} 个引脚吗？此操作不可恢复。",
                         n=len(pids)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                return
        for pid in pids:
            self.db.delete_pin(pid)
        self.pin_table.undo_stack.clear()
        self._load_pins()
        self._reload_symbol_table(preserve_draft=True)
        self.library_changed.emit()

    # ---------- 引脚表格导出 / 导入 ----------
    PIN_FIELDS = ("number", "definition", "description", "remark")
    PIN_TABLE_HEADERS = ("引脚序号", "引脚类型", "引脚定义", "备注", "排序位置")
    _PIN_HEADER_ALIASES = {
        "number": ("引脚序号", "针脚号", "引脚编号", "引脚号", "引脚", "编号", "number", "pin"),
        "definition": ("引脚类型", "引脚雷丁", "类型", "定义", "definition", "type", "rating", "pin rating"),
        "description": ("说明", "描述", "description", "desc"),
        "remark": ("备注", "remark", "remarks", "note"),
        "position": ("排序位置", "位置", "序号", "position", "sort order", "order"),
    }

    def _current_conn_and_pins(self):
        """当前选中插头（或端子序号）及其引脚列表。"""
        cid = self._current_conn_id()
        if cid is None or self.current_id is None:
            return None, []
        full = self.db.get_device_full(self.current_id)
        for conn in (full or {}).get("connectors", []):
            if conn.get("id") == cid:
                return conn, list(conn.get("pins") or [])
        return None, []

    def _default_pin_file(self, ext):
        dev_name = self.ed_name.text().strip() or i18n.tr("设备")
        row = self.conn_table.currentRow()
        label = ""
        if row >= 0:
            it = self.conn_table.item(row, 0)
            label = it.text().strip() if it else ""
        stem = "%s_%s_引脚表" % (dev_name, label or i18n.tr("插头"))
        stem = re.sub(r'[\\/:*?"<>|]', "_", stem)
        base = (os.path.dirname(self.db.path)
                if getattr(self.db, "path", None) else os.path.expanduser("~"))
        return os.path.join(base, project_filename(self.db, stem + ext))

    @staticmethod
    def _write_pin_xlsx(path, rows):
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "引脚"
        ws.append(list(DeviceLibraryDialog.PIN_TABLE_HEADERS))
        for row in rows:
            ws.append(list(row))
        wb.save(path)

    @staticmethod
    def _write_pin_csv(path, rows):
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(DeviceLibraryDialog.PIN_TABLE_HEADERS)
            writer.writerows(rows)

    @staticmethod
    def _read_pin_table(path, *, terminal=False):
        """读取引脚表格；支持 xlsx / csv，按表头识别列，缺表头时按固定列序。"""
        if path.lower().endswith(".csv"):
            with open(path, "r", encoding="utf-8-sig", newline="") as f:
                raw = list(csv.reader(f))
        else:
            from openpyxl import load_workbook
            wb = load_workbook(path, read_only=True, data_only=True)
            try:
                ws = wb.active
                raw = [[("" if c is None else str(c)) for c in row]
                       for row in ws.iter_rows(values_only=True)]
            finally:
                wb.close()
        raw = [r for r in raw if any(str(c) if terminal else str(c).strip() for c in r)]
        if not raw:
            return []
        header = [str(c).strip().lower() for c in raw[0]]
        mapping = {}
        for field, aliases in DeviceLibraryDialog._PIN_HEADER_ALIASES.items():
            for idx, head in enumerate(header):
                if head in aliases:
                    mapping[field] = idx
                    break
        if "引脚定义" in header:
            field = "description" if "definition" in mapping or (
                "remark" in mapping and "description" not in mapping) else "definition"
            mapping.setdefault(field, header.index("引脚定义"))
        if "number" not in mapping:
            # 没有可识别的表头：按固定列序解析（首行也视为数据）
            offset = int(max(len(row) for row in raw) >= 5)
            mapping = {"number": 0, "definition": 1 + offset,
                       "description": 2 + offset, "position": 3 + offset}
            data = raw
        else:
            data = raw[1:]
        out = []
        for row_index, row in enumerate(data):
            def cell(field):
                idx = mapping.get(field)
                if idx is None or idx >= len(row):
                    return ""
                value = str(row[idx] if row[idx] is not None else "")
                return value if terminal and field == "number" else value.strip()

            number = cell("number")
            if not number and not terminal:
                continue
            try:
                position = int(float(cell("position") or (row_index if terminal else 0)))
            except ValueError:
                position = row_index if terminal else 0
            out.append({"number": number,
                        "definition": cell("definition"),
                        "description": cell("description"),
                        "position": position})
            if "remark" in mapping:
                out[-1]["remark"] = cell("remark")
        return out

    def _export_pins_table(self):
        conn, pins = self._current_conn_and_pins()
        if conn is None:
            QMessageBox.information(
                self, i18n.tr("导出引脚表格"),
                i18n.tr("请先选择要导出的插头 / 端子序号。"))
            return
        path, _flt = QFileDialog.getSaveFileName(
            self, i18n.tr("导出引脚表格"), self._default_pin_file(".xlsx"),
            i18n.tr("Excel 工作簿 (*.xlsx);;CSV 文件 (*.csv)"))
        if not path:
            return
        if not path.lower().endswith((".xlsx", ".csv")):
            path += ".xlsx"
        rows = [(p.get("number", ""),
                 p.get("definition", ""), p.get("description", ""), p.get("remark", ""),
                 int(p.get("sort_order") or 0)) for p in pins]
        try:
            check_export_target(path)
            with ExportProgress(self, "导出引脚表格") as progress:
                write = self._write_pin_csv if path.lower().endswith(".csv") else self._write_pin_xlsx
                progress.stage(30, "正在写入引脚表格…")
                progress.write(lambda: write(path, rows))
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出引脚表格"),
                                export_error_message(exc, path))
            return
        QMessageBox.information(
            self, i18n.tr("导出引脚表格"),
            i18n.trf("已导出 {n} 个引脚：\n{path}", n=len(rows), path=path))

    def _import_pins_table(self):
        conn, _ = self._current_conn_and_pins()
        if conn is None:
            QMessageBox.information(
                self, i18n.tr("导入引脚表格"),
                i18n.tr("请先选择要导入到的插头 / 端子序号。"))
            return
        default = next((path for path in (self._default_pin_file(".xlsx"), self._default_pin_file(".csv"))
                        if os.path.isfile(path)), project_import_location(self.db))
        path, _flt = QFileDialog.getOpenFileName(
            self, i18n.tr("导入引脚表格"), default,
            i18n.tr("引脚表格 (*.xlsx *.csv);;Excel 工作簿 (*.xlsx);;"
                    "CSV 文件 (*.csv)"))
        if not path:
            return
        terminal = self.cb_cat.currentData() == "terminal"
        try:
            rows = self._read_pin_table(path, terminal=terminal)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导入引脚表格"),
                                i18n.trf("读取失败：{err}", err=exc))
            return
        if not rows:
            QMessageBox.information(
                self, i18n.tr("导入引脚表格"),
                i18n.tr("表格里没有可导入的引脚。" if terminal
                        else "表格里没有可导入的引脚（引脚序号不能为空）。"))
            return

        identity = "position" if terminal else "number"
        counts = {}
        for item in rows:
            key = item[identity]
            counts[key] = counts.get(key, 0) + 1
        dup_in_file = [n for n, c in counts.items() if c > 1]
        overwrite = False
        if dup_in_file:
            box = QMessageBox(self)
            box.setWindowTitle(i18n.tr("导入引脚表格"))
            box.setText(i18n.trf("表格内重复排序位置：{names}" if terminal
                                 else "表格内重复引脚序号：{names}",
                                 names="、".join(map(str, dup_in_file[:10]))))
            box.setInformativeText(i18n.tr(
                "请选择重复排序位置的处理方式（其余引脚正常导入）。" if terminal
                else "请选择重复引脚序号的处理方式（其余引脚正常导入）。"))
            btn_over = box.addButton(i18n.tr("覆盖同位置引脚" if terminal else "覆盖同名引脚"),
                                     QMessageBox.ButtonRole.AcceptRole)
            btn_skip = box.addButton(i18n.tr("跳过重复行"),
                                     QMessageBox.ButtonRole.ActionRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            clicked = box.clickedButton()
            if clicked not in (btn_over, btn_skip):
                return
            overwrite = clicked is btn_over

        pins = {}
        for item in rows:
            key = item[identity]
            if overwrite or key not in pins:
                pins[key] = item
        ordered = sorted(pins.values(), key=lambda item: item["position"])
        try:
            self.db.replace_pins(conn["id"], ordered, terminal=terminal)
        except (sqlite3.Error, OverflowError) as exc:
            QMessageBox.warning(self, i18n.tr("导入引脚表格"),
                                i18n.trf("保存引脚失败：{err}", err=exc))
            return
        self.pin_table.undo_stack.clear()
        self._load_pins()
        self._reload_symbol_table(preserve_draft=True)
        self.library_changed.emit()
        QMessageBox.information(
            self, i18n.tr("导入引脚表格"),
            i18n.trf("已用表格中的 {n} 个引脚替换当前引脚定义。",
                     n=len(ordered)))

    # ---------- 符号与点位 ----------
    def _sym_auto(self):
        """清除自定义图形符号（含各插头的独立符号），恢复自动布局。"""
        if self.current_id is None:
            return
        self.db.update_device_symbol(self.current_id, None)
        connectors = self.db.get_device_full(self.current_id).get("connectors", [])
        self.db.set_connector_symbols(self.current_id, {c["id"]: None for c in connectors})
        self._reload_symbol_table()
        self.library_changed.emit()

    def _auto_symbol_for_connector(self, dev, conn):
        """某插头无自定义符号时，用与画布一致的自动布局生成占位符号。"""
        pseudo = {"category": dev.get("category", "other"),
                  "symbol_variant": dev.get("symbol_variant", "auto"),
                  "symbol": None,
                  "connectors": [conn]}
        w, h, pts = compute_pin_layout(pseudo, connector_id=conn.get("id"))
        pins = [{"pin_id": pid, "x": pt.x(), "y": pt.y(), "label": label}
                for label, _m, pt, pid in pts if pid is not None]
        return {"w": w, "h": h, "shapes": [], "pins": pins}

    def _load_terminal_template(self, dev):
        """读取端子排模板端子图形（devices.symbol.terminal_template）。"""
        raw = decode_symbol(dev.get("symbol"))
        if isinstance(raw, dict) and isinstance(raw.get("terminal_template"), dict):
            t = raw["terminal_template"]
            if isinstance(t.get("shapes"), list):
                return t
        return None

    def _load_pin_template(self, dev):
        """读取引脚模板图形（devices.symbol.pin_template，柜子/控制器共用）。"""
        raw = decode_symbol(dev.get("symbol"))
        if isinstance(raw, dict) and isinstance(raw.get("pin_template"), dict):
            t = raw["pin_template"]
            if isinstance(t.get("shapes"), list):
                return t
        return None

    def _default_pin_template(self):
        """默认引脚模板：一个小方块 + 基准引脚（顶缘中点）+ {pin} 说明。

        端子排与柜子/控制器共用；顶/底层通过不同插头区分，说明文字支持占位符。
        """
        return default_pin_template()

    def _ensure_symbol_editor(self, *_):
        if self.current_id is None or self._detail_tabs.currentWidget() is not self._symbol_tab:
            return
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._flush_autosave()
        if self._connector_symbols_dirty:
            self._reload_symbol_table(preserve_draft=True)
            return
        if self._symbol_editor is None:
            self._build_symbol_editor()

    def _mount_symbol_editor(self, editor, save):
        self._symbol_editor = editor

        def save_changes():
            save(editor.result_dict())
            editor.mark_saved()

        editor.save_requested.connect(save_changes)
        editor.reset_requested.connect(self._reload_symbol_table)
        self._symbol_hint.hide()
        self._symbol_tab.layout().insertWidget(1, editor, 1)
        self._symbol_footer.addWidget(editor.buttons)
        editor.buttons.show()
        editor.show()

    def _build_symbol_editor(self, draft=None):
        """在符号页显示图形化符号编辑器。

        编辑器形态只由符号变体决定（元件类型仅用于设备库分类）：
        terminal / multipage → 每个引脚一张独立画布（端子排、控制器式）；
        split → 有插头时每个插头一张独立画布，无插头时整设备单画布；
        simple → 整设备单画布。
        """
        device_id = self.current_id
        dev = self.db.get_device_full(device_id) if device_id is not None else None
        self.b_sym_auto.setEnabled(dev is not None)
        self._symbol_hint.setText(i18n.tr("请选择零部件。"))
        self._symbol_hint.show()
        if dev is None:
            return
        draft = draft or {}
        cat = dev.get("category", "other")
        variant = resolve_variant(cat, dev.get("symbol_variant") or "")
        is_term = cat == "terminal" or variant == "terminal"
        # 引脚类型、定义和备注供图形化编辑器预览说明文字
        pin_meta = {}
        for c in dev.get("connectors") or []:
            for p in c.get("pins", []) or []:
                if isinstance(p, dict) and p.get("id") is not None:
                    pin_meta[p["id"]] = {key: p.get(key, "")
                                         for key in ("definition", "description", "remark")}
        # 库内最新引脚集合：符号 JSON 只是保存时的快照（含旧 label），
        # 新增/改号/删除引脚后必须把实时数据交给编辑器校正画布
        live_pins = []
        for c in dev.get("connectors") or []:
            for p in c.get("pins", []) or []:
                pid = p.get("id")
                if pid is None:
                    continue
                live_pins.append((pid, str(p.get("number") or p.get("name") or pid)))
        live_pin_pos = {}
        try:
            _aw, _ah, _apts = compute_pin_layout(dev)
            live_pin_pos = {pid: (pt.x(), pt.y())
                            for _lb, _m, pt, pid in _apts if pid is not None}
        except Exception:
            live_pin_pos = {}
        # ---- 逐引脚变体（端子排 / 多页分布）：每个引脚一张独立画布 ----
        if is_term or variant == "multipage":
            pin_defs = []
            pin_groups = []
            conns = dev.get("connectors") or []
            multi_layer = len(conns) > 1
            for j, c in enumerate(conns, start=1):
                grp = []
                for p in c.get("pins", []):
                    pid = p.get("id")
                    if pid is None:
                        continue
                    lb = p.get("number") or p.get("name") or str(pid)
                    if is_term:
                        # 端子标号 = 自动生成的端子序号 + 引脚名（与元件列表/图纸一致），
                        # 编辑器里以第 1 个端子为预览；多层级端子显示 1-2 形式
                        lb = terminal_pin_label(f"1-{j}" if multi_layer else "1", p)
                    pin_defs.append((pid, lb))
                    grp.append((pid, lb))
                if grp:
                    pin_groups.append((c.get("model", ""), grp))
            if not pin_defs:
                self._symbol_hint.setText(i18n.tr("请先在“插头与引脚”页为该设备定义引脚。"))
                return
            raw_sym = decode_symbol(dev.get("symbol")) or {}
            dev_info = {"category": cat,
                        "symbol_variant": dev.get("symbol_variant", "auto"),
                        "variant": variant,
                        "name": dev.get("name", ""),
                        "remark": dev.get("remark", ""),
                        "part": "",
                        "term": "1" if is_term else "",
                        "model": dev.get("part_number", ""),
                        "plugs": [{"model": c.get("model", ""),
                                   "model_wire": c.get("model_wire", ""),
                                   "plug_no": c.get("plug_no", ""),
                                   "count": len(c.get("pins", []) or []),
                                   "pin_def": (c.get("pins") or [{}])[0].get("definition", ""),
                                   "pin_desc": (c.get("pins") or [{}])[0].get("description", ""),
                                   "pin_remark": (c.get("pins") or [{}])[0].get("remark", "")}
                                  for c in conns if c.get("pins")]}
            base_tmpl = (raw_sym.get("pin_template")
                         or raw_sym.get("terminal_template")
                         or self._default_pin_template())
            old_syms = (raw_sym.get("pin_symbols")
                        if isinstance(raw_sym.get("pin_symbols"), dict) else {})
            old_syms = {str(pid): sym for symbols in (old_syms, draft.get("pin_symbols", {}))
                        for pid, sym in symbols.items()}
            first_pid = pin_defs[0][0]
            pin_symbols = {}
            for pid, label in pin_defs:
                ps = old_syms.get(str(pid))
                if isinstance(ps, dict) and isinstance(ps.get("shapes"), list):
                    pin_symbols[pid] = ps
                    continue
                if not is_term:
                    seeded = self.db.inherited_pin_symbol(old_syms, first_pid, pid, label)
                    if seeded is not None:
                        pin_symbols[pid] = seeded
                        continue
                # 首次编辑：用当前模板为该引脚生成独立副本，保持原图外观
                seeded = dict(base_tmpl)
                _bp = (base_tmpl.get("pins") or [{}])[0]
                seeded["pins"] = [{"pin_id": pid,
                                   "x": float(_bp.get("x", 0) or 0),
                                   "y": float(_bp.get("y", 0) or 0),
                                   "label": label,
                                   "color": _bp.get("color", ""),
                                   "lr_x": _bp.get("lr_x", 0),
                                   "lr_y": _bp.get("lr_y", -9)}]
                pin_symbols[pid] = seeded
            dlg = SymbolEditorDialog(
                None, 44, 36, self._symbol_tab, pins=pin_defs, pin_symbols=pin_symbols,
                pin_groups=pin_groups, device_info=dev_info, pin_meta=pin_meta,
                live_pins=live_pins, live_pin_pos=live_pin_pos,
                pin_group_label=i18n.tr("端子序号（分组）:" if is_term
                                        else "插头（分组）:"), embedded=True)

            def save_pin_symbols(saved):
                syms = (saved or {}).get("pin_symbols")
                if isinstance(syms, dict) and syms:
                    new_sym = dict(raw_sym)
                    new_sym["pin_symbols"] = syms
                    for key in ("pin_template", "terminal_template", "pin_template_plugs"):
                        new_sym.pop(key, None)
                    self.db.update_device_symbol(device_id, new_sym)
                self.library_changed.emit()

            self._mount_symbol_editor(dlg, save_pin_symbols)
            return
        conns = dev.get("connectors") or []
        # ---- 分离符号：每个插头一张独立画布 ----
        if variant == "split" and conns:
            conn_syms = {}
            for c in conns:
                sym = draft.get("connectors", {}).get(f"conn:{c['id']}")
                if sym is None:
                    sym = self.db.get_connector_symbol(c["id"])
                if not sym:
                    sym = self._auto_symbol_for_connector(dev, c)
                live_ids = {str(pin["id"]) for pin in c["pins"]}
                sym = {**sym, "pins": [pin for pin in (sym.get("pins") or [])
                                       if isinstance(pin, dict) and str(pin.get("pin_id")) in live_ids]}
                conn_syms[c["id"]] = sym
            dlg = SymbolEditorDialog(
                None, 140, 90, self._symbol_tab, connectors=conns, connector_symbols=conn_syms,
                pin_meta=pin_meta, live_pins=live_pins, live_pin_pos=live_pin_pos,
                device_info={"category": dev.get("category", "other"),
                             "symbol_variant": dev.get("symbol_variant", "auto"),
                             "name": dev.get("name", ""),
                             "remark": dev.get("remark", "")}, embedded=True)

            def save_connector_symbols(result):
                saved = (result or {}).get("connectors", {})
                self.db.set_connector_symbols(device_id, {
                    c["id"]: saved.get(f"conn:{c['id']}") for c in conns})
                self.library_changed.emit()

            self._mount_symbol_editor(dlg, save_connector_symbols)
            return
        # 单体符号使用整设备画布，旧设备可用保留插头的图形作为初始值。
        cur_sym = draft if "shapes" in draft else decode_symbol(dev.get("symbol"))
        if not cur_sym and variant == "simple" and len(conns) == 1:
            cur_sym = self.db.get_connector_symbol(conns[0]["id"])
        if not cur_sym:
            # 用当前 connectors.pins 先构造一个占位 symbol，让用户能看到引脚
            auto_w, auto_h, auto_pins = compute_pin_layout(dev)
            pins_arr = []
            for label, _, pt, pid in auto_pins:
                pins_arr.append({"pin_id": pid, "x": pt.x(), "y": pt.y(), "label": label})
            cur_sym = {"w": auto_w, "h": auto_h, "shapes": [], "pins": pins_arr}
        w = float(cur_sym.get("w", 140))
        h = float(cur_sym.get("h", 90))
        dlg = SymbolEditorDialog(cur_sym, w, h, self._symbol_tab, pin_meta=pin_meta,
                                 live_pins=live_pins, live_pin_pos=live_pin_pos,
                                 device_info={"category": dev.get("category", "other"),
                                              "symbol_variant": dev.get("symbol_variant", "auto"),
                                              "name": dev.get("name", ""),
                                              "remark": dev.get("remark", "")}, embedded=True)

        def save_device_symbol(symbol):
            self.db.update_device_symbol(device_id, symbol)
            self.library_changed.emit()

        self._mount_symbol_editor(dlg, save_device_symbol)

    def _reload_symbol_table(self, *, preserve_draft=False):
        """重建编辑器，更新引脚定义时带上同一设备的未保存画布。"""
        self._connector_symbols_dirty = False
        editor = self._symbol_editor
        draft = None
        selected_key = None
        if editor is not None:
            if preserve_draft and editor.has_unsaved_changes():
                draft = editor.result_dict()
                selected_key = editor._cur_key
            self._symbol_editor = None
            self._symbol_tab.layout().removeWidget(editor)
            self._symbol_footer.removeWidget(editor.buttons)
            editor.buttons.hide()
            editor.buttons.deleteLater()
            editor.hide()
            editor.deleteLater()
        if draft is not None:
            self._build_symbol_editor(draft)
            if self._symbol_editor is not None:
                self._symbol_editor.restore_draft(selected_key)
        else:
            self._ensure_symbol_editor()

    # ---------- 附件操作 ----------
    def _preview_attachment(self, item, _previous):
        self.b_rename_att.setEnabled(item is not None)
        if item is None:
            self.att_preview.show_file()
            return
        name, data = self.db.get_attachment(item.data(Qt.ItemDataRole.UserRole))
        self.att_preview.show_file(name, data)

    def _append_attachment_item(self, attachment_id, name):
        item = QListWidgetItem(name)
        item.setData(Qt.ItemDataRole.UserRole, attachment_id)
        self.att_list.addItem(item)
        return item

    def _add_att(self):
        if self.current_id is None:
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, i18n.tr("选择附件（手册 PDF 等）"), project_import_location(self.db))
        self._add_attachment_files(paths)

    def _add_attachment_files(self, paths):
        device_id = self.current_id
        if device_id is None or not paths:
            return
        errors = []
        last_item = None
        with ImportProgress(self, "添加附件") as progress:
            for index, path in enumerate(paths, 1):
                name = os.path.basename(path)
                if name.casefold().startswith(_INTERNAL_ATTACHMENT_PREFIXES):
                    errors.append(f"{name}: {i18n.tr('此文件名由程序保留。')}")
                    continue
                try:
                    data = progress.run(i18n.trf("正在读取附件（{index}/{total}）：{file}",
                                                 index=index, total=len(paths), file=name),
                                        Path(path).read_bytes)
                    attachment_id = self.db.add_attachment(device_id, name, data)
                except (OSError, sqlite3.DatabaseError) as exc:
                    errors.append(f"{name}: {exc}")
                    continue
                last_item = self._append_attachment_item(attachment_id, name)
        if last_item is not None:
            self.att_list.setCurrentItem(last_item)
            self.library_changed.emit()
        if errors:
            QMessageBox.warning(self, i18n.tr("部分附件未能添加"), "\n".join(errors))

    def _capture_att(self):
        device_id = self.current_id
        if device_id is None:
            return

        def _apply(_image, png_bytes, fname):
            if self.current_id != device_id:
                return
            try:
                attachment_id = self.db.add_attachment(device_id, fname, png_bytes)
            except (OSError, sqlite3.DatabaseError) as exc:
                QMessageBox.warning(self, i18n.tr("保存截图失败"), str(exc))
                return
            item = self._append_attachment_item(attachment_id, fname)
            self.att_list.setCurrentItem(item)
            self.library_changed.emit()

        run_screen_capture(self, _apply)

    def _rename_att(self):
        item = self.att_list.currentItem()
        if item is None:
            return
        attachment_id = item.data(Qt.ItemDataRole.UserRole)
        old_name = item.text()
        title = i18n.tr("重命名附件")
        name, ok = QInputDialog.getText(
            self, title, i18n.tr("新文件名（可省略原扩展名）："), text=old_name)
        if not ok:
            return
        name = name.strip()
        if (not name or name.endswith(".") or any(ch in '\\/:*?"<>|' or ord(ch) < 32 for ch in name)
                or PureWindowsPath(name).is_reserved()
                or name.casefold().startswith(_INTERNAL_ATTACHMENT_PREFIXES)):
            QMessageBox.warning(self, title, i18n.tr("请输入有效的附件文件名。"))
            return
        old_extension = os.path.splitext(old_name)[1]
        if not os.path.splitext(name)[1]:
            name += old_extension
        if name == old_name:
            return
        try:
            if not self.db.rename_attachment(attachment_id, name):
                return
        except sqlite3.DatabaseError as exc:
            QMessageBox.warning(self, title, str(exc))
            return
        item.setText(name)
        if os.path.splitext(name)[1].casefold() != old_extension.casefold():
            self._preview_attachment(item, None)
        self.library_changed.emit()

    def _exp_att(self):
        item = self.att_list.currentItem()
        if item is None:
            return
        aid = item.data(Qt.ItemDataRole.UserRole)
        fn, blob = self.db.get_attachment(aid)
        if fn is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("导出附件"), project_filename(self.db, fn))
        if path:
            try:
                check_export_target(path)
                with ExportProgress(self, "导出附件") as progress:
                    progress.stage(30, "正在保存附件…")
                    progress.write(lambda: Path(path).write_bytes(blob))
            except OSError as exc:
                QMessageBox.warning(self, i18n.tr("导出附件"), export_error_message(exc, path))

    def _open_att(self, item):
        """双击附件：导出到系统临时目录后用系统默认程序打开。"""
        aid = item.data(Qt.ItemDataRole.UserRole)
        fn, blob = self.db.get_attachment(aid)
        if fn is None:
            return
        import os
        import tempfile
        safe = fn.replace("/", "_").replace("\\", "_").replace(":", "_")
        path = os.path.join(tempfile.gettempdir(), f"oc_att_{safe}")
        try:
            with open(path, "wb") as f:
                f.write(blob)
            if hasattr(os, "startfile"):
                os.startfile(path)
            else:
                import subprocess
                import sys
                subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", path])
        except OSError as exc:
            if fn.lower().endswith(".docx"):
                DocxViewerDialog(fn, blob, self).exec()
                return
            QMessageBox.warning(self, i18n.tr("打开附件"),
                                i18n.trf("无法打开附件：{err}", err=exc))

    def _del_att(self):
        item = self.att_list.currentItem()
        if item is None:
            return
        self.db.delete_attachment(item.data(Qt.ItemDataRole.UserRole))
        self.att_list.takeItem(self.att_list.row(item))
        self.library_changed.emit()

    # ---------- 柜内布局图 ----------
    def _invalidate_layout_preview(self, *, layout_image=None, device=None):
        self._layout_preview_dirty = True
        self._ensure_layout_preview(layout_image=layout_image, device=device)

    def _ensure_layout_preview(self, *_, layout_image=None, device=None):
        progress = self.layout_load_progress
        if self._detail_tabs.currentWidget() is not self._layout_tab:
            progress.cancel()
            return
        if not self._layout_preview_dirty:
            return
        aid = (self.db.device_attachment_id(self.current_id, LAYOUT_ATT_PREFIX)
               if self.current_id is not None else None)
        if aid is None and not self.db.device_attachment_id(self.current_id, STP_MESH_PREFIX):
            progress.cancel()
            self._show_layout_image()
            self._refresh_layout_3d()
            self._finish_layout_preview()
            return
        progress.start((85, lambda: self._layout_preview_job(aid, layout_image, device),
                        self._apply_loaded_layout),
                       (100, self._finish_layout_preview))

    def _layout_preview_job(self, aid, image, device):
        from .layout_projection import stp_image_from_data
        from .step_io import loads_mesh

        self.layout_load_progress.report(10)
        device = device or self.db.get_device_full(self.current_id) or {}
        width, height, depth, rotation = (float(device.get(key) or 0) for key in
                                         ("layout_w", "layout_h", "layout_d", "layout_rot"))
        mesh_id = self.db.device_attachment_id(self.current_id, STP_MESH_PREFIX)
        _, blob = self.db.get_attachment(mesh_id) if mesh_id is not None else (None, None)
        _, preview = self.db.get_attachment(aid) if image is None and aid else (None, None)
        key = (hashlib.sha256(blob).digest(), width, height, depth, rotation) if blob else None
        cached = self._stp_preview_scenes.get(key)
        build_preview = type(self)._build_layout_preview
        self.layout_load_progress.report(25)

        def prepare(report):
            mesh = None
            if blob and cached is None:
                try:
                    mesh = loads_mesh(blob)
                except (ValueError, TypeError):
                    pass
            report(35)
            outline = image
            if outline is None and blob:
                outline = stp_image_from_data(blob, preview, width, height, mesh=mesh)
            if outline is None:
                outline = _decode_image_data(preview)
            report(65)
            if cached is not None:
                return outline, key, cached, None
            if width > 0 and height > 0 and mesh and mesh.get("faces") and mesh.get("verts"):
                scene, interactive = build_preview(mesh, width, height, max(0.0, depth), rotation)
                return outline, key, scene, interactive
            return outline, None, None, None

        return prepare

    def _apply_loaded_layout(self, result):
        image, key, scene, interactive = result
        self._show_layout_image(image)
        if scene is None:
            self._refresh_layout_3d()
        else:
            if key in self._stp_preview_scenes:
                self._stp_preview_scenes.move_to_end(key)
            else:
                self._cache_layout_preview(key, scene, interactive)
            self.layout_3d.set_scene(scene)

    def _finish_layout_preview(self):
        self.lbl_layout_img.repaint()
        self.layout_3d.repaint()
        self._layout_preview_dirty = False

    def _layout_att_id(self):
        """当前设备的柜内布局图附件 id（没有则返回 None）。"""
        if self.current_id is None:
            return None
        dev = self.db.get_device_full(self.current_id)
        for a in (dev or {}).get("attachments") or []:
            if str(a.get("filename") or "").startswith(LAYOUT_ATT_PREFIX):
                return a.get("id")
        return None

    def _show_layout_image(self, image=None):
        """把当前设备的柜内布局图显示到“柜内布局图”页。"""
        self.lbl_layout_img.set_pixmap(QPixmap())
        self.lbl_layout_img.set_text(i18n.tr("（未导入柜内布局图）"))
        if image is None:
            return
        pm = QPixmap.fromImage(image)
        if pm.isNull():
            self.lbl_layout_img.set_text(i18n.tr("（该图片格式无法显示）"))
            return
        self.lbl_layout_img.set_pixmap(pm)
        self.lbl_layout_img.set_rotation(self.sp_layout_rot.value())

    def _refresh_layout_3d(self):
        """B1/B2：右侧常驻三维预览。

        - 导入 STP：直接显示导入时由 STP 实体面生成的真实三角网格；
        - 图片 / DXF / 手动绘制：这些来源本身没有三维信息，按布局轮廓 +
          深度拉伸（与 STP 的真实几何走不同分支）。
        """
        from .cabinet_3d import Scene, _device_outline, loads_mesh
        dev = (self.db.get_device_full(self.current_id)
               if self.current_id is not None else None) or {}
        # B3：只有真正导入过布局图（图片 / DXF / STP / 手动绘制）才画三维，
        # 否则显示空框占位，不拿设备默认宽高凑一个灰盒子。
        if self.current_id is None or (self._layout_att_id() is None
                                       and not self.db.device_attachment_id(self.current_id, STP_MESH_PREFIX)):
            self.layout_3d.set_scene(Scene())
            return
        iw = float(dev.get("layout_w") or 0)
        ih = float(dev.get("layout_h") or 0)
        dep = float(dev.get("layout_d") or 0)
        if iw <= 0 or ih <= 0:
            self.layout_3d.set_scene(Scene())
            return
        # 未填写深度时与柜内布局的示意厚度一致，不改写实际尺寸。
        if dep <= 0 and self._layout_source(dev) == LAYOUT_SRC_MANUAL:
            dep = 10.0
        dep = max(0.0, dep)
        rotation = float(dev.get("layout_rot") or 0)
        mesh = None
        cache_key = None
        aid = self.db.device_attachment_id(self.current_id, STP_MESH_PREFIX)
        if aid is not None:
            _fn, blob = self.db.get_attachment(aid)
            if blob:
                cache_key = (hashlib.sha256(blob).digest(), iw, ih, dep, rotation)
                cached = self._stp_preview_scenes.get(cache_key)
                if cached is not None:
                    self._stp_preview_scenes.move_to_end(cache_key)
                    self.layout_3d.set_scene(cached)
                    return
                try:
                    mesh = loads_mesh(blob)
                except (ValueError, TypeError):
                    mesh = None
        poly = None
        if not (mesh and mesh.get("faces") and mesh.get("verts")):
            poly = _device_outline(self.db, self.current_id, iw, ih)
        scene, interactive = self._build_layout_preview(mesh, iw, ih, dep, rotation, poly)
        if cache_key is not None and mesh and mesh.get("faces") and mesh.get("verts"):
            self._cache_layout_preview(cache_key, scene, interactive)
        self.layout_3d.set_scene(scene)

    def _cache_layout_preview(self, key, scene, interactive):
        if interactive is not None:
            _Layout3DView._interactive_scenes[scene] = interactive
        # 附件内容或摆放角度变化后生成新场景，最近的四个场景可跨窗口复用。
        self._stp_preview_scenes[key] = scene
        self._stp_preview_scenes.move_to_end(key)
        if len(self._stp_preview_scenes) > 4:
            self._stp_preview_scenes.popitem(last=False)

    @staticmethod
    def _build_layout_preview(mesh, iw, ih, dep, rotation, poly=None):
        from .cabinet_3d import (COL_PANEL, COL_PART, Scene, _quad_normal,
                                 box_quads, part_preview_point)

        col_install = (0x81, 0xc7, 0x84)
        col_bottom = (0x64, 0xb5, 0xf6)
        margin = 8.0
        scene = Scene()
        interactive = None
        has_mesh = bool(mesh and mesh.get("faces") and mesh.get("verts"))
        if has_mesh:
            # A1-3 / B1：STP 的三维就是导入时保存的那一份网格，原样渲染：
            # 不缩放、不抽稀、不重构，也不添加安装板衬托 / 封底 / 补底等
            # 文件里没有的几何（图 2 那个“多出来的底座”就是这里的衬托板）。
            verts = mesh["verts"]
            # 归一化中心按顶点实际包围盒算（旧网格的 size 字段只有最大值，
            # 起点不为 0 时会把模型画偏）。
            us = [float(v[0]) for v in verts]
            vs = [float(v[1]) for v in verts]
            ws = [float(v[2]) for v in verts]
            u0, u1 = min(us), max(us)
            v0, v1 = min(vs), max(vs)
            w0, w1 = min(ws), max(ws)
            ox = (u0 + u1) / 2.0
            oy = (v0 + v1) / 2.0
            oz = (w0 + w1) / 2.0
            # 网格坐标 (u, v, w) = (面内 X, 向上, 离安装面深度)；
            # 与开孔图背板上的零件共用坐标转换，深度朝柜内（世界 -Y）。
            # A5：安装面取用户选中的那个平面（mesh["w_install"]），
            # 不是包围盒最外端——否则安装面背后的细弹簧丝会被染成绿色，
            # 布局页也会把整件零件按细线端点顶出去（锚点吸附到细线上）。
            w_inst = float(mesh.get("w_install") or 0.0)
            w_face = min(max(w0 + w_inst, w0), w1)
            tol_w = max(0.4, (w1 - w0) * 0.02)
            tol_v = max(0.4, (v1 - v0) * 0.02)
            for tri in mesh["faces"]:
                try:
                    pts = [part_preview_point(verts[int(i)][0] - ox,
                                               verts[int(i)][1] - oy,
                                               verts[int(i)][2] - oz) for i in tri]
                except (IndexError, TypeError, ValueError):
                    continue
                avg_w = sum(verts[int(i)][2] for i in tri) / float(len(tri))
                avg_v = sum(verts[int(i)][1] for i in tri) / float(len(tri))
                if abs(avg_w - w_face) <= tol_w:
                    color = col_install       # 贴安装板的一面：绿
                elif avg_v <= v0 + tol_v:
                    color = col_bottom        # 底面：蓝
                else:
                    color = COL_PART
                scene.add_quad(pts, color, _quad_normal(pts), "stp",
                               mesh="stp")
            hx = (u1 - u0) / 2.0
            hy = (w1 - w0) / 2.0
            hz = (v1 - v0) / 2.0
            scene.bounds = (-hx, -hy, -hz, hx, hy, hz)
        else:
            for quad in box_quads(-iw / 2.0 - margin, 0.0, -margin,
                                  iw / 2.0 + margin, 3.0, ih + margin):
                scene.add_quad(quad, COL_PANEL, _quad_normal(quad), "panel")
            if not poly or len(poly) < 3:
                poly = [(0.0, 0.0), (iw, 0.0), (iw, ih), (0.0, ih)]
            front = [part_preview_point(x - iw / 2.0, y, dep) for x, y in poly]
            back = [part_preview_point(x - iw / 2.0, y, 0.0) for x, y in poly]
            # B3：贴安装板的背面 = 安装面（绿），最下面那条边拉出的面 = 底面（蓝）
            scene.add_quad(list(reversed(back)), col_install, None, "mesh",
                           mesh="dev")
            scene.add_quad(front, COL_PART, None, "mesh", mesh="dev")
            base_z = min(y for _x, y in poly)
            count = len(poly)
            for i in range(count):
                j = (i + 1) % count
                quad = [back[i], back[j], front[j], front[i]]
                is_bottom = (abs(back[i][2] - base_z) < 0.5
                             and abs(back[j][2] - base_z) < 0.5)
                scene.add_quad(quad, col_bottom if is_bottom else COL_PART,
                               _quad_normal(quad), "mesh", mesh="dev")
        angle = math.radians(rotation)
        center_z = 0 if mesh else ih/2
        ca, sa = math.cos(angle), math.sin(angle)
        for quad in scene.quads:
            if quad.get("face") == "panel":
                continue
            pts = []
            for x, y, z in quad["pts"]:
                pts.append((x*ca-(z-center_z)*sa, y, center_z+x*sa+(z-center_z)*ca))
            quad["pts"] = pts
            quad["normal"] = _quad_normal(pts)
        points = [point for quad in scene.quads for point in quad["pts"]]
        if points:
            scene.bounds = tuple(min(p[i] for p in points) for i in range(3)) + tuple(
                max(p[i] for p in points) for i in range(3))
        if has_mesh:
            records = mesh.get("exterior_faces") or ()
            if records:
                from .step_face_dialog import prepare_step_surfaces

                def rotate_stp_point(x, y, z):
                    return (x * ca - z * sa, y, x * sa + z * ca)

                faces = []
                for face in records:
                    loops = [
                        [rotate_stp_point(*part_preview_point(u - ox, v - oy, w - oz))
                         for u, v, w in loop]
                        for loop in (face["outer"], *face["holes"])
                    ]
                    u, v, w = face["normal"]
                    normal = rotate_stp_point(u, -w, v)
                    faces.append({"poly": loops[0], "holes": loops[1:], "normal": normal,
                                  "surface": "PLANE" if face.get("plane", True) else "CURVED",
                                  "role": face.get("role", "")})
                scene.step_preview = faces, prepare_step_surfaces(faces, range(len(faces)))
            else:
                interactive = _interactive_stp_scene(scene)
        return scene, interactive if interactive is not scene else None

    def _clear_layout_att(self):
        self.db.set_device_gallery_source(self.current_id, Database.GALLERY_LAYOUT_PREFIX)
        aid = self._layout_att_id()
        if aid is not None:
            self.db.delete_attachment(aid)

    def _import_layout_img(self, path=None):
        """导入柜内布局图：支持各种图片格式，一台设备只保留一张。"""
        if self.current_id is None:
            return
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, i18n.tr("选择柜内布局图"), project_import_location(self.db), _image_filter())
        if not path:
            return
        def load():
            blob = Path(path).read_bytes()
            image = _decode_image_data(blob)
            if image.isNull():
                raise ValueError(i18n.tr("无法读取该文件。"))
            record_import(path, "柜内布局图 · 导入图片")
            return blob, image

        with ImportProgress(self, "导入柜内布局图") as progress:
            try:
                blob, image = progress.run("正在读取布局图片…", load)
            except (OSError, ValueError) as exc:
                progress.hide()
                QMessageBox.warning(self, i18n.tr("导入柜内布局图"), str(exc))
                return
            self._clear_layout_att()
            for prefix in (STP_MESH_PREFIX, LAYOUT_GEOM_PREFIX):
                aid = self.db.device_attachment_id(self.current_id, prefix)
                if aid is not None:
                    self.db.delete_attachment(aid)
            self.db.add_attachment(
                self.current_id, LAYOUT_ATT_PREFIX + os.path.basename(path), blob)
            self.db.sync_device_layout(self.current_id)
            self._load_detail(layout_image=image)
            self._apply_layout_lock("")
            self.library_changed.emit()

    def _capture_layout_img(self):
        """截取屏幕区域直接保存为当前器件的柜内布局图。"""
        device_id = self.current_id
        if device_id is None:
            return

        def _apply(image, png_bytes, fname):
            if self.current_id != device_id:
                return
            self._clear_layout_att()
            for prefix in (STP_MESH_PREFIX, LAYOUT_GEOM_PREFIX):
                aid = self.db.device_attachment_id(device_id, prefix)
                if aid is not None:
                    self.db.delete_attachment(aid)
            self.db.add_attachment(device_id, LAYOUT_ATT_PREFIX + fname, png_bytes)
            self.db.sync_device_layout(self.current_id)
            self._load_detail(layout_image=image)
            self._apply_layout_lock("")
            self.library_changed.emit()

        run_screen_capture(self, _apply)

    def _clear_layout_img(self):
        if self.current_id is None:
            return
        self.layout_load_progress.cancel()
        self.db.sync_device_layout(self.current_id, clear=True)
        self._stp_preview_scenes.clear()
        self._load_detail()
        self.library_changed.emit()

    # ---------- 柜内布局图：手动绘制 / DXF / STP ----------
    def _layout_source(self, dev=None):
        """识别图片、DXF、STP、手绘来源；没有布局图时返回 None。"""
        if dev is None and self.current_id is not None:
            dev = self.db.get_device_full(self.current_id)
        for att in (dev or {}).get("attachments") or []:
            name = str(att.get("filename") or "")
            if not name.startswith(LAYOUT_ATT_PREFIX):
                continue
            rest = name[len(LAYOUT_ATT_PREFIX):]
            if rest.startswith(LAYOUT_SRC_DXF):
                return LAYOUT_SRC_DXF
            if rest.startswith(LAYOUT_SRC_STP):
                return LAYOUT_SRC_STP
            if rest.startswith(LAYOUT_SRC_MANUAL) or any(
                    str(item.get("filename") or "").startswith(LAYOUT_GEOM_PREFIX)
                    for item in (dev or {}).get("attachments") or []):
                return LAYOUT_SRC_MANUAL
            return ""
        if any(str(a.get("filename") or "").startswith(STP_MESH_PREFIX)
               for a in (dev or {}).get("attachments") or []):
            return LAYOUT_SRC_STP
        return None

    def _apply_layout_lock(self, source):
        """仅图片可改宽高；STP 的深度也锁定，所有来源允许旋转。"""
        can_size = source == ""
        can_depth = source is not None and source != LAYOUT_SRC_STP
        for widget in (self.sp_layout_w, self.sp_layout_h, self.lbl_layout_w,
                       self.sp_layout_wh_note):
            widget.setEnabled(can_size)
        for widget in (self.sp_layout_d, self.lbl_layout_d):
            widget.setEnabled(can_depth)
        self.sp_layout_rot.setEnabled(True)
        tip = i18n.tr("仅导入图片时可修改宽高；DXF、STP、手绘图使用实际尺寸")
        self.sp_layout_w.setToolTip("" if can_size else tip)
        self.sp_layout_h.setToolTip("" if can_size else tip)
        self.sp_layout_d.setToolTip(i18n.tr("深度来自 STP 模型，不可修改")
                                   if source == LAYOUT_SRC_STP else "")

    def _layout_edit_values(self):
        source = self._layout_source()
        values = {"layout_rot": self.sp_layout_rot.value()}
        if source == "":
            values.update(layout_w=self.sp_layout_w.value(), layout_h=self.sp_layout_h.value())
        if source is not None and source != LAYOUT_SRC_STP:
            values["layout_d"] = self.sp_layout_d.value()
        return values

    @staticmethod
    def _layout_png_bytes(polys, width_mm, height_mm):
        """把二维轮廓光栅化为透明 PNG（最长边不超过 2400px）。"""
        w = max(1.0, float(width_mm))
        h = max(1.0, float(height_mm))
        scale = min(4.0, 2400.0 / max(w, h))
        img = QImage(max(8, int(w * scale) + 2), max(8, int(h * scale) + 2),
                     QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0))
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.scale(scale, scale)
        painter.setPen(QPen(QColor("#263238"), 0.6))
        painter.setBrush(QBrush(QColor(236, 239, 241, 180)))
        for poly in polys or []:
            if len(poly) < 3:
                continue
            painter.drawPolygon(QPolygonF(
                [QPointF(float(x), h - float(y)) for x, y in poly]))
        painter.end()
        from .layout_projection import LAYOUT_VECTOR_TAG
        if width_mm > 0 and height_mm > 0:
            lines = [[x1 / width_mm, 1 - y1 / height_mm, x2 / width_mm, 1 - y2 / height_mm]
                     for poly in polys or [] if len(poly) >= 3
                     for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1])]
            img.setText(LAYOUT_VECTOR_TAG, json.dumps(lines, separators=(",", ":")))
        buf = QBuffer()
        buf.open(QBuffer.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        return bytes(buf.data())

    def _store_layout(self, source, file_name, polys, width, height,
                      depth, *, mesh_bytes=b"", geom=None, layout_png=None, layout_image=None,
                      gallery_source=None):
        """保存布局图（PNG）+ 尺寸 + 深度；STP 另存网格附件。

        geom 为手动绘制的向量几何（轮廓 + 标注），下次「手动绘制」继续编辑。
        网格与轮廓用 gzip 存（读回时自动解压），STP 网格及同步副本不限制大小。
        """
        if self.current_id is None:
            return
        geom_bytes = (_gzip_if_smaller(
            json.dumps(geom, ensure_ascii=False).encode("utf-8")) if geom else b"")
        limit = ATTACHMENT_LIMIT_MB * 1024 * 1024
        for label, blob in (("手绘轮廓", geom_bytes),):
            if blob and len(blob) > limit:
                QMessageBox.warning(
                    self, i18n.tr("柜内布局图"),
                    i18n.trf("该零部件的{name}为 {size}，压缩后仍超过 {limit}MB 上限，"
                             "请精简模型或轮廓后再保存。",
                             name=label, size=_mb_text(len(blob)),
                             limit=ATTACHMENT_LIMIT_MB))
                return
        png = layout_png if layout_png is not None else self._layout_png_bytes(polys, width, height)
        if source == LAYOUT_SRC_MANUAL:
            layout_image = _decode_image_data(png)
            if layout_image.isNull():
                QMessageBox.warning(self, "柜内布局图", "无法生成手绘布局图，原图已保留。")
                return False
        self.layout_load_progress.cancel()
        self._clear_layout_att()
        old_mesh = self.db.device_attachment_id(self.current_id, STP_MESH_PREFIX)
        if old_mesh is not None:
            self.db.delete_attachment(old_mesh)
        old_geom = self.db.device_attachment_id(self.current_id, LAYOUT_GEOM_PREFIX)
        if old_geom is not None:
            self.db.delete_attachment(old_geom)
        self.db.add_attachment(
            self.current_id,
            LAYOUT_ATT_PREFIX + source + os.path.basename(file_name or "layout.png"),
            png)
        if gallery_source:
            gallery_name = os.path.splitext(file_name)[0] + ".stp" if source == LAYOUT_SRC_STP else file_name
            self.db.set_device_gallery_source(self.current_id, Database.GALLERY_LAYOUT_PREFIX,
                                              gallery_name, gallery_source)
        if mesh_bytes:
            self.db.add_attachment(self.current_id, STP_MESH_PREFIX + "mesh.json",
                                   mesh_bytes)
        if geom_bytes:
            self.db.add_attachment(self.current_id, LAYOUT_GEOM_PREFIX + "geom.json",
                                   geom_bytes)
        self.db.update_device(self.current_id, layout_w=float(width),
                              layout_h=float(height), layout_d=float(depth),
                              layout_rot=self.sp_layout_rot.value())
        self.db.sync_device_layout(self.current_id)
        self._load_detail(layout_image=layout_image)
        if source == LAYOUT_SRC_MANUAL:
            self._show_layout_image(layout_image)
        self._apply_layout_lock(self._layout_source())
        self.library_changed.emit()
        return True

    def _load_layout_geom(self):
        """取手动绘制保存的向量几何（轮廓 + 标注），没有则返回 None。"""
        if self.current_id is None:
            return None
        aid = self.db.device_attachment_id(self.current_id, LAYOUT_GEOM_PREFIX)
        if aid is None:
            return None
        _fn, blob = self.db.get_attachment(aid)
        try:
            blob = _attachment_bytes(blob).decode("utf-8", "ignore")
            data = json.loads(blob or "{}")
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _draw_layout(self):
        """C1：手动绘制——载入已有轮廓继续编辑，确认后替换原来那份。"""
        if self.current_id is None:
            return
        from .custom_hole_dialog import CustomHoleDialog
        dev = self.db.get_device_full(self.current_id) or {}
        geom = self._load_layout_geom() or {}
        polys = geom.get("polys") or []
        points = polys[0] if polys else None
        dims = geom.get("dims") or []
        dlg = CustomHoleDialog(None, self, name=dev.get("name") or "柜内布局",
                               points=points, dims=dims,
                               save_template=False, title=i18n.tr("手动绘制柜内布局图"),
                               name_label="零部件名称", outline_target="3d")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        pts = [list(p) for p in dlg.result_points]
        self._store_layout(LAYOUT_SRC_MANUAL, "layout.png", [pts],
                           dlg.result_w, dlg.result_h,
                           self.sp_layout_d.value(),
                           geom={"polys": [pts], "dims": dlg.result_dims})

    def _import_layout_dxf(self, path=None):
        """C2：导入 DXF，尺寸取文件实际尺寸（不可修改）。"""
        if self.current_id is None:
            return
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, i18n.tr("选择 DXF 文件"), project_import_location(self.db), "DXF (*.dxf)")
        if not path:
            return
        try:
            prepared = run_import(self, "导入 DXF", "正在解析布局 DXF 并生成二维预览…",
                                  lambda: self._prepare_layout_dxf(path))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, i18n.tr("导入 DXF"),
                                i18n.trf("无法解析该 DXF：{err}", err=exc))
            return
        if prepared is None:
            QMessageBox.warning(self, i18n.tr("导入 DXF"),
                                i18n.tr("该 DXF 里没有可用的闭合轮廓。"))
            return
        width, height, png, original = prepared
        depth = self.sp_layout_d.value() or max(5.0, min(width, height) * 0.2)
        self._store_layout(LAYOUT_SRC_DXF, os.path.basename(path), [],
                           width, height, depth, layout_png=png, gallery_source=original)

    @staticmethod
    def _prepare_layout_dxf(path):
        from .hole_panel import dxf_to_holes
        original = Path(path).read_bytes()
        holes = dxf_to_holes(original.decode("utf-8", errors="ignore"))
        polys = []
        for hole in holes:
            kind = hole.get("kind")
            x, y = float(hole.get("x") or 0), float(hole.get("y") or 0)
            w, h = float(hole.get("w") or 0), float(hole.get("h") or 0)
            pts = hole.get("points") or []
            if pts:
                polys.append([(x + float(p[0]), y + float(p[1])) for p in pts])
            elif kind == "circle" and w > 0:
                cx, cy, r = x + w / 2.0, y + h / 2.0, w / 2.0
                polys.append([(cx + r * math.cos(t), cy + r * math.sin(t))
                              for t in [i * math.tau / 48 for i in range(48)]])
            elif w > 0 and h > 0:
                polys.append([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
        if not polys:
            return None
        xs = [p[0] for poly in polys for p in poly]
        ys = [p[1] for poly in polys for p in poly]
        minx, miny = min(xs), min(ys)
        polys = [[(px - minx, py - miny) for px, py in poly] for poly in polys]
        width = max(xs) - minx
        height = max(ys) - miny
        record_import(path, "柜内布局图 · 导入 DXF")
        return width, height, DeviceLibraryDialog._layout_png_bytes(polys, width, height), original

    def _import_layout_stp(self, path=None):
        """C2：导入 STP——先预览并选底面，再按其方向投影（尺寸不可修改）。"""
        if self.current_id is None:
            return
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, i18n.tr("选择 STP 文件"), project_import_location(self.db), "STP/STEP (*.stp *.step)")
        if not path:
            return
        try:
            from .step_face_dialog import StepFaceDialog, prepare_face_preview
            from .step_io import parse_step_bytes

            def read_model():
                data = Path(path).read_bytes()
                faces = parse_step_bytes(data, exterior_only=True)
                return (faces, prepare_face_preview(faces),
                        (hashlib.sha256(data).hexdigest(), len(data)), data)

            faces, prepared, step_source, original_step = run_import(
                self, "导入 STP", "正在读取 STEP 模型并准备选面预览…", read_model)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导入 STP"),
                                i18n.trf("无法解析该 STP：{err}", err=exc))
            return
        dlg = StepFaceDialog(faces, self, file_name=os.path.basename(path), prepared=prepared)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.basis is None:
            return
        from .step_io import mesh_step_bytes, pack_model
        from .layout_projection import mesh_layout_image
        from .gallery import _encode_png

        build_geometry = dlg.geometry_builder()
        simplified = dlg.simplify_model.isChecked()
        in_gallery = gallery().existing_file(path) is not None
        rotation = self.sp_layout_rot.value()

        def prepare():
            (width, height, depth), mesh = build_geometry()
            image = mesh_layout_image(mesh, width, height)
            png = _encode_png(image)
            if png is None:
                raise ValueError("无法生成该视图的可见线图。")
            step_data = (original_step if in_gallery else
                         mesh_step_bytes(mesh, simplified=simplified, original=original_step))
            try:
                from .cabinet_native_step import capture_step_solid
                # 本软件写出的开放面片没有实体，不必再让内核缝合数万张面。
                surface_only = (b"'OrangeCircuit','OrangeCircuit'" in original_step[:512]
                                and b"SHELL_BASED_SURFACE_MODEL" in original_step
                                and b"BREP" not in original_step)
                cad_solid = None if surface_only else capture_step_solid(original_step)
            except (ImportError, OSError, ValueError, RuntimeError):
                cad_solid = None
            if cad_solid:
                mesh["cad_solid"] = cad_solid
            mesh_bytes, packed_source = pack_model(mesh, step_data)
            key = (hashlib.sha256(mesh_bytes).digest(), width, height, depth, rotation)
            preview = DeviceLibraryDialog._build_layout_preview(mesh, width, height, depth, rotation)
            return (width, height, depth), mesh_bytes, png, step_data, packed_source, image, key, preview

        with ImportProgress(self, "导入 STP") as progress:
            try:
                (width, height, depth), mesh_bytes, png, step_data, packed_source, image, key, preview = progress.run(
                    "正在生成三维模型和二维轮廓…", prepare)
            except Exception as exc:
                progress.hide()
                QMessageBox.warning(self, i18n.tr("导入 STP"), str(exc))
                return
            self._cache_layout_preview(key, *preview)
            if not self._store_layout(LAYOUT_SRC_STP, os.path.basename(path), [], width, height,
                                      depth, mesh_bytes=mesh_bytes, layout_png=png, layout_image=image,
                                      gallery_source=packed_source):
                return
            if in_gallery:
                return
            name = os.path.splitext(os.path.basename(path))[0] + ".stp"
            source = ("柜内布局图 · 原始模型" if step_data is original_step else
                      "柜内布局图 · 精简外形" if simplified
                      else "柜内布局图 · 详细外形")
            item, _duplicate = progress.run("正在保存模型到图库…", lambda: record_import_bytes(
                name, step_data, source, step_source=step_source))
        if item is None:
            QMessageBox.warning(
                self, i18n.tr("图库"),
                i18n.tr("模型已导入零部件，但保存外形模型到图库失败，请检查图库路径和写入权限。"))

    def _import_layout_from_gallery(self):
        """从本地图库导入柜内布局图：按扩展名分流到与本地导入相同的处理函数。"""
        if self.current_id is None:
            return
        paths = pick_gallery_files(self, multi=False, types=("image", "dxf", "stp"),
                                   title="从图库导入柜内布局图")
        if not paths:
            return
        path = paths[0]
        key = type_of_name(path)
        if key == "dxf":
            self._import_layout_dxf(path)
        elif key == "stp":
            self._import_layout_stp(path)
        elif key == "image":
            self._import_layout_img(path)
        else:
            QMessageBox.information(
                self, i18n.tr("从图库导入"),
                i18n.tr("柜内布局图只接受图片、DXF 或 STP 类型的图库条目。"))
