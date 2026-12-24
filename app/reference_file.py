"""Read-only reference files, separate from project documents."""
import math
from pathlib import Path


from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QGraphicsScene, QGraphicsView,
    QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton,
    QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import i18n
from .device_dialog import _AttachmentPreview


REFERENCE_FILTER = (
    "参考文件 (*.ocdb *.dwg *.dxf *.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg *.tif *.tiff "
    "*.pdf *.docx *.xlsx *.xlsm *.txt *.md *.csv);;"
    "电气工程 (*.ocdb);;CAD 图纸 (*.dwg *.dxf);;文档 (*.pdf *.docx *.xlsx *.xlsm *.txt *.md *.csv);;"
    "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg *.tif *.tiff);;所有文件 (*)"
)


class _CadLoadSignals(QObject):
    loaded = Signal(object)
    failed = Signal(str)
    progress = Signal(int)


def _read_dwg_vectors(path):
    """Prepare styled vector geometry from the converted DWG model space."""
    from ezdxf.addons.drawing import recorder
    from ezdxf.addons.drawing.config import TextPolicy
    from ezdxf.npshapes import to_qpainter_path
    from .gallery import record_dxf

    player = record_dxf(path, text_policy=TextPolicy.FILLING)
    flip_y = QTransform.fromScale(1, -1)
    batches = []
    for record, properties in player.recordings():
        path = QPainterPath()
        filled = False
        if isinstance(record, recorder.PointsRecord):
            points = list(record.points.vertices())
            if len(points) < 2:
                continue
            path.moveTo(points[0].x, -points[0].y)
            for point in points[1:]:
                path.lineTo(point.x, -point.y)
            filled = len(points) > 2
            if filled:
                path.closeSubpath()
        elif isinstance(record, recorder.SolidLinesRecord):
            vertices = iter(record.lines.vertices())
            for a, b in zip(vertices, vertices):
                if all(map(math.isfinite, (a.x, a.y, b.x, b.y))):
                    path.moveTo(a.x, -a.y)
                    path.lineTo(b.x, -b.y)
        elif isinstance(record, recorder.PathRecord) and len(record.path):
            path = flip_y.map(to_qpainter_path([record.path]))
        elif isinstance(record, recorder.FilledPathsRecord):
            paths = [path for path in record.paths if len(path)]
            if paths:
                path = flip_y.map(to_qpainter_path(paths))
                filled = True
        if path.isEmpty():
            continue
        style = (properties.color, None if filled else properties.lineweight)
        if (not filled and batches and batches[-1][1:] == style
                and batches[-1][0].elementCount() + path.elementCount() <= 8192):
            batches[-1][0].addPath(path)
        else:
            batches.append((path, *style))
    return player.background, batches


def _cad_color(value):
    color = QColor(value[:7])
    if len(value) == 9:
        color.setAlpha(int(value[7:], 16))
    return color


class _CadLoadJob(QRunnable):
    def __init__(self, path):
        super().__init__()
        self.path = path
        self.signals = _CadLoadSignals()

    def run(self):
        try:
            if self.path.suffix.lower() == ".dwg":
                from .dwg_preview import render_dwg

                def read_converted(path):
                    self.signals.progress.emit(35)
                    return _read_dwg_vectors(path)

                self.signals.loaded.emit(render_dwg(self.path, read_converted))
                return
            from .gallery import dxf_segments

            segments = dxf_segments(str(self.path), strict=True)
            self.signals.progress.emit(65)
            paths = []
            batch = QPainterPath()
            for x1, y1, x2, y2 in segments:
                if not all(map(math.isfinite, (x1, y1, x2, y2))):
                    continue
                batch.moveTo(x1, -y1)
                batch.lineTo(x2, -y2)
                if batch.elementCount() >= 8192:
                    paths.append((batch, "#263238", 0.85))
                    batch = QPainterPath()
            if not batch.isEmpty():
                paths.append((batch, "#263238", 0.85))
            self.signals.loaded.emit((None, paths))
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class _CadView(QGraphicsView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(QColor("#ffffff"))
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self._pan_pos = None

    def mousePressEvent(self, event):
        if event.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            visible = self.mapToScene(self.viewport().rect()).boundingRect()
            center = visible.center()
            self.setSceneRect(self.sceneRect().united(visible.adjusted(
                -visible.width(), -visible.height(), visible.width(), visible.height())))
            self.centerOn(center)
            self._pan_button = event.button()
            self._pan_pos = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pan_pos is not None and event.buttons() & self._pan_button:
            pos = event.position().toPoint()
            delta = pos - self._pan_pos
            self._pan_pos = pos
            for bar, offset in ((self.horizontalScrollBar(), delta.x()),
                                (self.verticalScrollBar(), delta.y())):
                bar.setValue(bar.value() - offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pan_pos is not None and event.button() == self._pan_button:
            self._pan_pos = None
            self.viewport().unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def fit_drawing(self):
        bounds = self.scene().sceneRect()
        if not bounds.isEmpty():
            self.setSceneRect(bounds)
            self.fitInView(bounds, Qt.AspectRatioMode.KeepAspectRatio)

    def wheelEvent(self, event):
        step = event.angleDelta().y()
        if not step:
            super().wheelEvent(event)
            return
        factor = 1.2 ** (step / 120)
        scale = self.transform().m11() * factor
        if 1e-12 < scale < 1e9:
            self.scale(factor, factor)
        event.accept()


class _CadPreview(QWidget):
    def __init__(self, path, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        self.status = QLabel(i18n.tr("正在读取 CAD 图纸…"))
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setFormat("%p%")
        self.progress.setTextVisible(True)
        self.progress.setValue(0)
        self._draw_timer = QTimer(self)
        self._draw_timer.timeout.connect(self._draw_batch)
        layout.addWidget(self.progress)
        self.fit = QPushButton(i18n.tr("适应窗口"))
        self.fit.hide()
        layout.addWidget(self.fit, alignment=Qt.AlignmentFlag.AlignLeft)
        self.view = _CadView(self)
        layout.addWidget(self.view, 1)
        self.fit.clicked.connect(self.view.fit_drawing)
        job = _CadLoadJob(path)
        job.signals.loaded.connect(self._loaded)
        job.signals.failed.connect(self._failed)
        job.signals.progress.connect(self.progress.setValue)
        QThreadPool.globalInstance().start(job)

    def _failed(self, message):
        self.progress.hide()
        self.status.setText(i18n.tr("无法生成参考文件预览。") + "\n" + message)

    def _loaded(self, drawing):
        background, paths = drawing
        if not paths:
            self.progress.hide()
            self.status.setText(i18n.tr("此图纸没有可预览的二维线条。"))
            return
        if background is not None:
            self.view.setBackgroundBrush(_cad_color(background))
        self._cad_background = background
        self._draw_paths = paths
        self._draw_offset = 0
        self.progress.setValue(80)
        self._draw_timer.start(1)

    def _draw_batch(self):
        scene = self.view.scene()
        end = min(self._draw_offset + 128, len(self._draw_paths))
        for path, rgb, weight in self._draw_paths[self._draw_offset:end]:
            color = _cad_color(rgb)
            if weight is None:
                scene.addPath(path, QPen(Qt.PenStyle.NoPen), QBrush(color))
                continue
            width = weight
            if self._cad_background is not None:
                width = 0.0 if weight <= 0.01 else weight * self.view.logicalDpiX() / 25.4
            pen = QPen(color, width)
            pen.setCosmetic(True)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            scene.addPath(path, pen)
        self._draw_offset = end
        self.progress.setValue(80 + 19 * end // len(self._draw_paths))
        if end < len(self._draw_paths):
            return
        self._draw_timer.stop()
        self._draw_paths = []
        bounds = scene.itemsBoundingRect()
        margin = max(bounds.width(), bounds.height(), 1e-9) * 0.025
        scene.setSceneRect(bounds.adjusted(-margin, -margin, margin, margin))
        self.status.hide()
        self.fit.show()
        self.view.fit_drawing()
        self.progress.setValue(100)
        self.progress.hide()


class _WorkbookPreview(QWidget):
    ROWS = 200
    COLUMNS = 32

    def __init__(self, path, parent=None):
        super().__init__(parent)
        from openpyxl import load_workbook

        self._stream = path.open("rb")
        try:
            self.book = load_workbook(self._stream, read_only=True, data_only=True, keep_links=False)
        except Exception:
            self._stream.close()
            raise
        outer = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.sheet = QComboBox()
        self.sheet.addItems([sheet.title for sheet in self.book.worksheets])
        self.row_page = QSpinBox()
        self.column_page = QSpinBox()
        for title, widget in (("工作表", self.sheet), ("行页", self.row_page),
                              ("列页", self.column_page)):
            label = QLabel(i18n.tr(title))
            label.setBuddy(widget)
            controls.addWidget(label)
            controls.addWidget(widget)
        controls.addStretch(1)
        outer.addLayout(controls)
        self.table = QTableWidget()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        outer.addWidget(self.table)
        self.sheet.currentIndexChanged.connect(self._select_sheet)
        self.row_page.valueChanged.connect(self._populate)
        self.column_page.valueChanged.connect(self._populate)
        self._select_sheet()

    def release_workbook(self):
        self.book.close()
        self._stream.close()

    def _select_sheet(self):
        sheet = self.book.worksheets[self.sheet.currentIndex()]
        if sheet.max_row is None or sheet.max_column is None:
            sheet.calculate_dimension(force=True)
        for control, size, step in ((self.row_page, sheet.max_row, self.ROWS),
                                    (self.column_page, sheet.max_column, self.COLUMNS)):
            control.blockSignals(True)
            control.setRange(1, max(1, ((size or 1) + step - 1) // step))
            control.setValue(1)
            control.blockSignals(False)
        self._populate()

    def _populate(self):
        from openpyxl.utils import get_column_letter

        sheet = self.book.worksheets[self.sheet.currentIndex()]
        first_row = (self.row_page.value() - 1) * self.ROWS + 1
        first_col = (self.column_page.value() - 1) * self.COLUMNS + 1
        last_row = min(first_row + self.ROWS - 1, sheet.max_row or 1)
        last_col = min(first_col + self.COLUMNS - 1, sheet.max_column or 1)
        self.table.clear()
        self.table.setRowCount(last_row - first_row + 1)
        self.table.setColumnCount(last_col - first_col + 1)
        self.table.setVerticalHeaderLabels([str(i) for i in range(first_row, last_row + 1)])
        self.table.setHorizontalHeaderLabels(
            [get_column_letter(i) for i in range(first_col, last_col + 1)])
        for row, values in enumerate(sheet.iter_rows(
                min_row=first_row, max_row=last_row, min_col=first_col,
                max_col=last_col, values_only=True)):
            for column, value in enumerate(values):
                if value is not None:
                    self.table.setItem(row, column, QTableWidgetItem(str(value)))


class ReferenceFileDialog(QDialog):
    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.path = Path(path)
        self.setWindowTitle(i18n.tr("参考文件") + " · " + self.path.name)
        self.resize(930, 660)
        layout = QVBoxLayout(self)
        try:
            preview = self._load_preview()
        except Exception as exc:
            preview = QLabel(i18n.tr("无法生成参考文件预览。") + "\n" + str(exc))
            preview.setWordWrap(True)
        layout.addWidget(preview, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        open_button = buttons.addButton(i18n.tr("用外部程序打开"),
                                        QDialogButtonBox.ButtonRole.ActionRole)
        open_button.clicked.connect(self._open_externally)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
        if isinstance(preview, _WorkbookPreview):
            self.finished.connect(lambda _result: preview.release_workbook())

    def _load_preview(self):
        suffix = self.path.suffix.lower()
        if suffix in (".xlsx", ".xlsm"):
            return _WorkbookPreview(self.path, self)
        if suffix in (".dxf", ".dwg"):
            return _CadPreview(self.path, self)
        name, content = self.path.name, self.path.read_bytes()
        preview = _AttachmentPreview(self, read_only=True)
        preview.show_file(name, content)
        return preview

    def _open_externally(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path))):
            QMessageBox.information(self, i18n.tr("参考文件"),
                                    i18n.tr("无法打开文件，请检查系统是否已关联对应程序。"))
