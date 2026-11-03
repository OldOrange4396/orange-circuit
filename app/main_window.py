"""主窗口：EPLAN 风格布局 —— 左上图纸导航树、左下当前页元件列表、中央画布、右侧设备库。"""
import math
import os
import re
import time

from PySide6.QtCore import (QBuffer, QByteArray, QEvent, QMarginsF, QMimeData, QPoint, QRectF,
                            QSettings, QSize, QSizeF, Qt, QPointF, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QBrush, QColor, QCursor, QDesktopServices, QDrag, QFont,
                           QFontMetrics, QIcon,
                           QImage, QKeySequence, QLinearGradient, QPageSize, QPainter,
                           QPainterPath, QPalette, QPdfWriter, QPen, QPixmap, QTransform)
from PySide6.QtWidgets import (QAbstractItemView, QAbstractSpinBox, QApplication, QCheckBox,
                               QColorDialog, QComboBox, QDialog,
                               QDialogButtonBox, QDockWidget, QFileDialog, QFontComboBox,
                               QFormLayout, QFrame, QGridLayout,
                               QGroupBox, QGraphicsItem, QGraphicsScene, QGraphicsTextItem,
                               QGraphicsView, QHBoxLayout, QHeaderView, QInputDialog,
                               QKeySequenceEdit,
                               QMainWindow, QMenu, QMessageBox, QPushButton, QRadioButton,
                               QSpinBox, QSlider, QSplitter, QStackedWidget, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QToolBar, QTabWidget,
                               QTableWidget, QTableWidgetItem, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QLineEdit,
                               QLabel, QListWidget, QListWidgetItem, QDoubleSpinBox,
                               QSizePolicy, QPlainTextEdit)

from . import harness_config
from . import i18n
from .canvas import (SchematicScene, SchematicView, CrossBlockItem, DeviceItem, ImageItem,
                     ShapeItem, TextNoteItem, WireItem, color_to_str, css_background,
                     pick_color_alpha, wire_bundles)
from .db import (Database, MOUNT_NAMES, WIRE_DEFAULTS, WIRE_LINE_WIDTHS,
                 WIRE_LINE_TYPES, PIN_LEVEL_CATEGORIES, frame_size_px)
from .device_dialog import DeviceLibraryDialog, NewDeviceDialog
from .harness_window import HarnessWindow
from .library_panel import LibraryPanel
from .logo import logo_icon, logo_pixmap
from .project_parts import (CabinetDialog, CabinetManagerDialog, DividerDialog, PartDialog,
                            TerminalPartDialog, load_project_mode, save_project_mode)
from .shared_library import DEFAULT_SHARE_URL, SharedLibraryDialog, normalize_url, saved_share_url


class _CrossModeButton(QToolButton):
    """跨接模式按钮：一个图标里包含 Ø 与底部小三角两部分。

    点图标主体（Ø 区域）= 切换跨接模式（再点退出）；
    点右侧小三角 = 弹出“跨接点 / 跨接块”菜单选择子模式。
    """

    ARROW_W = 12  # 右侧小三角的点击区宽度（按钮坐标，32 宽时覆盖最右 12px）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cross_menu = None
        self.setCheckable(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.setIconSize(QSize(20, 20))
        self.setFixedSize(32, 28)
        self.setToolTip("跨接：点击切换跨接模式；点右侧小三角选择跨接点 / 跨接块")

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton and self.cross_menu is not None
                and event.position().x() >= self.width() - self.ARROW_W):
            # 右侧小三角：在按钮下方弹出子模式菜单（不切换当前模式）
            self.cross_menu.exec(self.mapToGlobal(QPoint(self.width() - self.ARROW_W,
                                                         self.height())))
            event.accept()
            return
        super().mousePressEvent(event)


class _MenuModeButton(QToolButton):
    """带子模式菜单的模式按钮（通用版）。

    点图标主体 = 切换该模式（再点退出）；点右侧小三角 = 弹出子模式菜单。
    """

    ARROW_W = _CrossModeButton.ARROW_W

    def __init__(self, parent=None):
        super().__init__(parent)
        self.menu = None
        self.setCheckable(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.setIconSize(QSize(20, 20))
        self.setFixedSize(32, 28)

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton and self.menu is not None
                and event.position().x() >= self.width() - self.ARROW_W):
            self.menu.exec(self.mapToGlobal(QPoint(self.width() - self.ARROW_W,
                                                  self.height())))
            event.accept()
            return
        super().mousePressEvent(event)


class _ReorderToolBar(QToolBar):
    """条目级可拖动排序的工具栏。

    原生 QToolBar 只能整条移动位置；这里给每个控件/分隔符分配稳定 `tb_key`，
    按住条目拖动超过阈值后按 actionGeometry 计算插入点，重排后再持久化顺序。
    """

    order_changed = Signal()
    DRAG_THRESHOLD = 10
    # 条目拖动排序开关：默认关闭，避免误触进入“移动图标”导致其它操作失效
    allow_item_drag = False

    def __init__(self, title, parent=None):
        super().__init__(title, parent)
        self._press_pos = None
        self._press_action = None
        self._dragging = False
        self._sep_count = 0
        self.default_order = []

    # ---------- 构建时登记 ----------
    def addWidget(self, widget):
        act = super().addWidget(widget)
        if act is not None:
            widget.installEventFilter(self)
            self._remember_defaults()
        return act

    def addSeparator(self):
        act = super().addSeparator()
        if act is not None:
            act.setProperty("tb_key", f"sep_{self._sep_count}")
            self._sep_count += 1
            self._remember_defaults()
        return act

    def set_widget_key(self, widget, key):
        act = self._action_for_widget(widget)
        if act is not None:
            act.setProperty("tb_key", key)
        self._remember_defaults()

    def _remember_defaults(self):
        self.default_order = [a.property("tb_key") for a in self.actions()
                              if a.property("tb_key")]

    def _action_for_widget(self, widget):
        for a in self.actions():
            if hasattr(a, "defaultWidget") and a.defaultWidget() is widget:
                return a
        return None

    # ---------- 顺序持久化 ----------
    def order_keys(self):
        return [a.property("tb_key") for a in self.actions() if a.property("tb_key")]

    def apply_order(self, keys):
        """按保存的 key 顺序重排；未知/缺失项忽略，保证工具栏始终完整。

        旧配置里没有的新条目（如新版本新增的按钮）按其默认顺序插到前一个已存在
        条目之后，而不是统一追加到末尾，保证新按钮出现在预期位置。
        """
        keys = [str(k) for k in (keys or [])]
        if not keys:
            return
        for idx, k in enumerate(self.default_order):
            if k in keys:
                continue
            insert_at = 0
            for prev in reversed(self.default_order[:idx]):
                if prev in keys:
                    insert_at = keys.index(prev) + 1
                    break
            keys.insert(insert_at, k)
        by_key = {}
        for a in self.actions():
            k = a.property("tb_key")
            if k:
                by_key[str(k)] = a
        ordered = [by_key[k] for k in keys if k in by_key]
        self._reorder_all(ordered, [a for a in by_key.values() if a not in ordered])

    def reset_order(self):
        self.apply_order(self.default_order)

    def move_keys_to_end(self, keys):
        """把指定条目固定到工具栏最右侧（不改变其它条目的相对顺序）。"""
        keys = {str(k) for k in (keys or [])}
        cur = self.order_keys()
        keep = [k for k in cur if k not in keys]
        tail = [k for k in cur if k in keys]
        if len(tail) == 0 or keep + tail == cur:
            return
        self.apply_order(keep + tail)

    def _reorder_all(self, ordered, rest):
        if not ordered:
            return
        for a in list(ordered) + list(rest):
            self.removeAction(a)
        for a in list(ordered) + list(rest):
            self.addAction(a)
            w = a.defaultWidget() if hasattr(a, "defaultWidget") else None
            if w is not None:
                w.show()

    # ---------- 拖动排序 ----------
    def eventFilter(self, obj, event):
        if not self.allow_item_drag:
            return super().eventFilter(obj, event)
        t = event.type()
        if t == QEvent.Type.MouseButtonPress \
                and event.button() == Qt.MouseButton.LeftButton:
            act = self._action_for_widget(obj)
            if act is not None:
                self._press_pos = event.globalPosition().toPoint()
                self._press_action = act
                self._dragging = False
                if isinstance(obj, QComboBox):
                    # 下拉框按下就弹列表会抢走鼠标：先拦住并抓取鼠标，
                    # 松开且没拖动时再手动弹出列表
                    obj.grabMouse()
                    event.accept()
                    return True
            return False
        if t == QEvent.Type.MouseMove and self._press_action is not None:
            if not self._dragging and self._press_pos is not None:
                moved = (event.globalPosition().toPoint() - self._press_pos).manhattanLength()
                if moved >= self.DRAG_THRESHOLD:
                    self._dragging = True
                    QApplication.setOverrideCursor(Qt.CursorShape.DragMoveCursor)
            if self._dragging:
                self._reorder_to(event.globalPosition().toPoint())
                event.accept()
                return True
            return False
        if t == QEvent.Type.MouseButtonRelease and self._press_action is not None:
            dragged = self._dragging
            was_combo = isinstance(obj, QComboBox)
            if was_combo:
                obj.releaseMouse()
            self._press_pos = None
            self._press_action = None
            self._dragging = False
            if dragged:
                QApplication.restoreOverrideCursor()
                self.order_changed.emit()
                event.accept()
                return True
            if was_combo:
                obj.showPopup()
                event.accept()
                return True
            return False
        return super().eventFilter(obj, event)

    def _reorder_to(self, global_pos):
        act = self._press_action
        if act is None:
            return
        pos = self.mapFromGlobal(global_pos)
        cur = self.actions()
        target = None
        for a in cur:
            if a is act:
                continue
            r = self.actionGeometry(a)
            if r.width() <= 0:
                continue
            if pos.x() < r.center().x():
                target = a
                break
        if target is None:
            if cur and cur[-1] is act:
                return
        elif cur.index(target) == cur.index(act) + 1:
            return
        self.removeAction(act)
        if target is not None:
            self.insertAction(target, act)
        else:
            self.addAction(act)
        w = act.defaultWidget() if hasattr(act, "defaultWidget") else None
        if w is not None:
            w.show()


FILE_FILTER = "电气工程 (*.ocdb);;所有文件 (*.*)"
PDF_FILTER = "PDF 文件 (*.pdf)"


def _pymupdf():
    """可选依赖：PyMuPDF 用于给导出的 PDF 零部件清单加内部跳转链接。

    未安装时导出仍可用，只是清单页无法点击跳转。
    """
    try:
        import pymupdf
        return pymupdf
    except Exception:
        try:
            import fitz
            return fitz
        except Exception:
            return None

DXF_FILTER = "DXF 文件 (*.dxf)"

# 默认调色板（黑/白 + 红橙黄绿青蓝紫粉）：图形化网格显示，不写文字或颜色编号
BASIC_COLORS = [
    ("黑", "#000000"), ("白", "#ffffff"), ("红", "#c62828"), ("橙", "#f9a825"),
    ("黄", "#ffff00"), ("绿", "#2e7d32"), ("青", "#0097a7"), ("蓝", "#1565c0"),
    ("紫", "#6a1b9a"), ("粉", "#ec407a"),
]
PALETTE_COLS = 5        # 调色板网格列数（10 色 → 5×2）

# 线号标注的线径候选（mm²）：默认 0.75，可在标注对话框里直接输入其它值
ANNOT_WIDTHS = [0.5, 0.75, 1.0, 1.5, 2.5, 4.0]

WIRE_COLOR_KEY = "ui/wire_color_names"


def load_wire_color_texts():
    """线号标注可选的导线颜色名称（设置页与标注对话框共用，QSettings 持久化）。"""
    s = QSettings()
    raw = s.value(WIRE_COLOR_KEY, None)
    if raw in (None, ""):
        return [name for name, _hex in BASIC_COLORS]
    if isinstance(raw, str):
        items = [x.strip() for x in raw.split("|") if x.strip()]
    else:
        items = [str(x).strip() for x in raw if str(x).strip()]
    return items or [name for name, _hex in BASIC_COLORS]


def save_wire_color_texts(items):
    """保存导线颜色名称列表（去重、去空、保持输入顺序）。"""
    out = []
    for it in items or []:
        t = str(it).strip()
        if t and t not in out:
            out.append(t)
    if not out:
        out = [name for name, _hex in BASIC_COLORS]
    QSettings().setValue(WIRE_COLOR_KEY, "|".join(out))
    return out


def add_wire_color_text(name):
    """把一个新颜色名称加入可选列表（已存在则忽略）。"""
    t = str(name or "").strip()
    items = load_wire_color_texts()
    if t and t not in items:
        items.append(t)
        save_wire_color_texts(items)
    return load_wire_color_texts()


def _swatch_icon(hexv, size=22):
    """纯色块图标（不含文字/编号）。"""
    pm = QPixmap(size, size)
    pm.fill(QColor(hexv))
    return QIcon(pm)


def pick_color_grid(parent, current="#212121", title="选择颜色"):
    """图形化网格调色板：默认 10 色 + 自定义色，另有透明度滑条。

    点色块即按当前透明度选择，返回存储字符串（#RRGGBB 或 #AARRGGBB）或 None。
    """
    from . import symbol_editor as _se
    colors = [h for _n, h in BASIC_COLORS] + _se._custom_colors()
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    v = QVBoxLayout(dlg)
    grid = QGridLayout()
    grid.setSpacing(4)
    picked = {"v": None}
    start = QColor(current or "#212121")
    alpha = {"v": start.alpha() if start.isValid() else 255}

    # 透明度预览（底色叠加在白色纸面上，接近图纸实际观感）
    preview = QLabel()
    preview.setFixedSize(26, 22)
    preview.setToolTip("当前透明度预览")

    def _preview():
        c = QColor(start)
        if not c.isValid():
            c = QColor("#212121")
        c.setAlpha(alpha["v"])
        bg = QColor("#ffffff")
        mix = QColor(
            int(c.red() * c.alpha() / 255 + bg.red() * (255 - c.alpha()) / 255),
            int(c.green() * c.alpha() / 255 + bg.green() * (255 - c.alpha()) / 255),
            int(c.blue() * c.alpha() / 255 + bg.blue() * (255 - c.alpha()) / 255))
        preview.setStyleSheet(
            f"QLabel{{background:{mix.name()};border:1px solid #9e9e9e;border-radius:3px;}}")

    def _choose(hexv):
        c = QColor(hexv)
        if not c.isValid():
            c = QColor("#212121")
        c.setAlpha(alpha["v"])
        picked["v"] = color_to_str(c)
        dlg.accept()

    for i, hexv in enumerate(colors):
        b = QToolButton()
        b.setFixedSize(26, 26)
        b.setIconSize(QSize(22, 22))
        b.setIcon(_swatch_icon(hexv, 22))
        b.setToolTip("")
        b.setStyleSheet(
            "QToolButton{border:1px solid #9e9e9e;border-radius:3px;}"
            "QToolButton:hover{border:2px solid #d32f2f;}")
        b.clicked.connect(lambda _=False, c=hexv: _choose(c))
        grid.addWidget(b, i // PALETTE_COLS, i % PALETTE_COLS)
    v.addLayout(grid)
    # 透明度滑条：0=完全透明 255=不透明
    arow = QHBoxLayout()
    arow.addWidget(QLabel("透明度"))
    sl = QSlider(Qt.Orientation.Horizontal)
    sl.setRange(0, 255)
    sl.setValue(alpha["v"])
    lbl_a = QLabel(str(alpha["v"]))
    lbl_a.setFixedWidth(30)

    def _alpha_changed(val):
        alpha["v"] = int(val)
        lbl_a.setText(str(int(val)))
        _preview()

    sl.valueChanged.connect(_alpha_changed)
    arow.addWidget(sl, 1)
    arow.addWidget(lbl_a)
    arow.addWidget(preview)
    v.addLayout(arow)
    _preview()
    row = QHBoxLayout()
    b_custom = QPushButton("自定义…")
    b_cancel = QPushButton("取消")

    def _custom():
        c = pick_color_alpha(dlg, color_to_str(start), "自定义颜色")
        if c.isValid():
            _se._add_custom_color(color_to_str(c))
            picked["v"] = color_to_str(c)   # 自定义色自带透明度，不再叠加滑条
            dlg.accept()

    b_custom.clicked.connect(_custom)
    b_cancel.clicked.connect(dlg.reject)
    row.addWidget(b_custom)
    row.addStretch(1)
    row.addWidget(b_cancel)
    v.addLayout(row)
    dlg.exec()
    return picked["v"]


def _display_color(hexv):
    """基础色在当前底色下的显示色（与图纸渲染的自动适配保持一致）。"""
    from .canvas import INK
    try:
        return INK(hexv).name()
    except Exception:
        return hexv


# 线型 → Qt 画笔样式（线型下拉示意线使用）
_LINE_TYPE_PEN = {
    "solid": Qt.PenStyle.SolidLine,
    "dash": Qt.PenStyle.DashLine,
    "dot": Qt.PenStyle.DotLine,
    "dashdot": Qt.PenStyle.DashDotLine,
}


def _draw_line_sample(painter, rect, key, color):
    """在线型示意区域画一条该线型的短线。"""
    pen = QPen(QColor(color), 1.5)
    pen.setStyle(_LINE_TYPE_PEN.get(str(key or "solid"), Qt.PenStyle.SolidLine))
    painter.save()
    painter.setPen(pen)
    y = rect.center().y()
    painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
    painter.restore()


class _LineTypeDelegate(QStyledItemDelegate):
    """线型下拉列表：名称后面画出该线型的示意线。"""

    SAMPLE_W = 40

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        r = opt.rect
        fg = opt.palette.color(QPalette.ColorRole.Text)
        if opt.state & QStyle.StateFlag.State_Selected:
            fg = opt.palette.color(QPalette.ColorRole.HighlightedText)
        painter.save()
        painter.setPen(QPen(fg))
        painter.drawText(r.adjusted(6, 0, -(self.SAMPLE_W + 10), 0),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        painter.restore()
        sample = QRectF(r.right() - self.SAMPLE_W - 6, r.top(), self.SAMPLE_W, r.height())
        _draw_line_sample(painter, sample, index.data(Qt.ItemDataRole.UserRole), fg.name())


class _LineTypeCombo(QComboBox):
    """线型下拉：弹出列表与按钮文字后面都带线型示意线。"""

    SAMPLE_W = 34

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setItemDelegate(_LineTypeDelegate(self))

    def paintEvent(self, event):
        super().paintEvent(event)
        key = self.currentData()
        p = QPainter(self)
        r = QRectF(self.width() - self.SAMPLE_W - 22, 0,
                   self.SAMPLE_W, float(self.height()))
        _draw_line_sample(p, r, key,
                          self.palette().color(QPalette.ColorRole.WindowText).name())
        p.end()


class _WelcomeBackground(QWidget):
    """起始页背景：默认柔和渐变 + 装饰圆（可在设置里上传自定义背景图）。"""

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self._window = window

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        r = QRectF(self.rect())
        # 自定义背景图：等比放大裁切铺满；未设置时用默认渐变
        path = str(getattr(self._window, "_welcome_bg", "") or "")
        pm = QPixmap(path) if path and os.path.exists(path) else QPixmap()
        if not pm.isNull():
            scaled = pm.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                               Qt.TransformationMode.SmoothTransformation)
            src = QRectF(max(0.0, (scaled.width() - self.width()) / 2.0),
                         max(0.0, (scaled.height() - self.height()) / 2.0),
                         float(self.width()), float(self.height()))
            p.drawPixmap(r, scaled, src)
            p.end()
            return
        dark = getattr(self._window, "_dark", False)
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        if dark:
            g.setColorAt(0.0, QColor("#1a1f26"))
            g.setColorAt(1.0, QColor("#232c37"))
            ring1, ring2 = QColor(224, 97, 28, 46), QColor(46, 104, 180, 40)
        else:
            g.setColorAt(0.0, QColor("#fcfdff"))
            g.setColorAt(1.0, QColor("#e7eef8"))
            ring1, ring2 = QColor(224, 97, 28, 22), QColor(30, 90, 180, 18)
        p.fillRect(r, g)
        p.setPen(Qt.PenStyle.NoPen)
        d = min(r.width(), r.height()) * 0.6
        p.setBrush(ring1)
        p.drawEllipse(QPointF(r.left() + r.width() * 0.16, r.top() + r.height() * 0.16),
                      d / 2, d / 2)
        p.setBrush(ring2)
        p.drawEllipse(QPointF(r.right() - r.width() * 0.12, r.bottom() - r.height() * 0.14),
                      d / 2.6, d / 2.6)
        p.end()


class PdfExportDialog(QDialog):
    """导出 PDF 前选择页面：勾选列表（默认全选）+ 全选 / 全不选。"""

    def __init__(self, pages, current_page_id=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导出 PDF —— 选择页面")
        self.resize(440, 520)
        v = QVBoxLayout(self)
        v.addWidget(QLabel("勾选需要导出的页面（默认全选）："))
        self.listw = QListWidget()
        for p in pages or []:
            it = QListWidgetItem(p.get("name") or
                                 i18n.trf("页面 #{id}", id=p.get('id')))
            it.setToolTip(p.get("folder_name") or "")
            it.setData(Qt.ItemDataRole.UserRole, p.get("id"))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            self.listw.addItem(it)
        v.addWidget(self.listw, 1)
        row = QHBoxLayout()
        b_all = QPushButton("全选")
        b_none = QPushButton("全不选")
        b_all.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        b_none.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        row.addWidget(b_all)
        row.addWidget(b_none)
        row.addStretch(1)
        v.addLayout(row)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)

    def _set_all(self, state):
        for i in range(self.listw.count()):
            self.listw.item(i).setCheckState(state)

    def selected_page_ids(self):
        """勾选的页面 id（保持列表顺序）。"""
        out = []
        for i in range(self.listw.count()):
            it = self.listw.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(it.data(Qt.ItemDataRole.UserRole))
        return out

class CoverPage(QWidget):
    """项目封面：显示项目名称、图号、绘制/审核人员、绘制时间与图纸统计。

    “绘制时间 / 绘制人员 / 审核人员”沿用图框设置里的日期、设计、审核字段，
    双击图纸导航的「封面」节点即可编辑。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._info = {}
        self.setMinimumSize(420, 300)

    def set_info(self, info):
        self._info = dict(info or {})
        self.update()

    def _font(self, px, bold=False):
        f = QFont(self.font())
        f.setPixelSize(max(7, int(px)))
        f.setBold(bold)
        return f

    def paintEvent(self, event):
        info = self._info
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        # 背景（深色主题下用深灰，避免刺眼）
        dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        p.fillRect(self.rect(), QColor("#2b2b2b") if dark else QColor("#dfe3e8"))
        # 图纸：A3 横向比例，居中并留边
        ratio = 420.0 / 297.0
        margin = 18.0
        avail = QRectF(margin, margin, max(1.0, self.width() - 2 * margin),
                       max(1.0, self.height() - 2 * margin))
        w = min(avail.width(), avail.height() * ratio)
        h = w / ratio
        sheet = QRectF(avail.center().x() - w / 2.0, avail.center().y() - h / 2.0, w, h)
        p.fillRect(sheet, QColor("#ffffff"))
        p.setPen(QPen(QColor("#9aa4b1"), 1))
        p.drawRect(sheet)
        inset = max(5.0, h * 0.022)
        p.setPen(QPen(QColor("#1f2937"), max(1.0, h * 0.004)))
        p.drawRect(sheet.adjusted(inset, inset, -inset, -inset))

        ink = QColor("#1f2937")
        sub = QColor("#5b6675")
        line = QColor("#b6bec8")
        brand = QColor("#e8611a")
        left = sheet.left() + inset * 2.6
        right = sheet.right() - inset * 2.6
        width = max(1.0, right - left)

        def text(x, y, s, px, color=ink, bold=False, align=Qt.AlignmentFlag.AlignLeft):
            f = self._font(px, bold)
            p.setFont(f)
            p.setPen(QPen(color))
            fm = QFontMetrics(f)
            txt = fm.elidedText(str(s), Qt.TextElideMode.ElideRight, int(width))
            p.drawText(QRectF(x, y - px * 1.4, width, px * 2.0), int(align), txt)

        # 顶部标记
        text(left, sheet.top() + h * 0.10, "封面", h * 0.055, brand, True)
        text(left, sheet.top() + h * 0.15, "COVER SHEET · OrangeCircuit",
             h * 0.018, sub)
        p.setPen(QPen(line, max(1.0, h * 0.0025)))
        p.drawLine(QPointF(left, sheet.top() + h * 0.18),
                   QPointF(right, sheet.top() + h * 0.18))

        # 项目名称（主标题）
        project = str(info.get("project") or "未命名项目")
        f = self._font(h * 0.062, True)
        p.setFont(f)
        p.setPen(QPen(ink))
        fm = QFontMetrics(f)
        p.drawText(QRectF(left, sheet.top() + h * 0.215, width, h * 0.10),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                   fm.elidedText(project, Qt.TextElideMode.ElideRight, int(width)))
        text(left, sheet.top() + h * 0.332, "电气原理图设计 · 项目封面", h * 0.020, sub)

        # 主要信息（两列表格）
        rows = [
            ("图号", info.get("drawing_no") or "—"),
            ("绘制人员", info.get("designer") or "—"),
            ("绘制时间", info.get("date") or "—"),
            ("审核人员", info.get("checker") or "—"),
            ("图纸数量", "%s 页" % (info.get("pages", 0))),
            ("零部件数量", "%s 个" % (info.get("parts", 0))),
            ("图幅", info.get("frame") or "—"),
            ("工程文件", info.get("file") or "—"),
        ]
        top = sheet.top() + h * 0.365
        step = h * 0.052
        label_w = width * 0.26
        for i, (k, v) in enumerate(rows):
            y = top + step * i
            p.setPen(QPen(line, 1))
            p.drawLine(QPointF(left, y + step * 0.78),
                       QPointF(right, y + step * 0.78))
            f = self._font(h * 0.021, True)
            p.setFont(f)
            p.setPen(QPen(sub))
            p.drawText(QRectF(left, y, label_w, step * 0.78),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), k)
            f = self._font(h * 0.023)
            p.setFont(f)
            p.setPen(QPen(ink))
            fm = QFontMetrics(f)
            p.drawText(QRectF(left + label_w, y, width - label_w, step * 0.78),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       fm.elidedText(str(v), Qt.TextElideMode.ElideRight,
                                     int(width - label_w)))

        # 右下角标题栏（与图纸图框一致）
        tb_h = h * 0.085
        tb = QRectF(left, sheet.bottom() - inset - tb_h, width, tb_h)
        p.setPen(QPen(line, 1))
        p.drawRect(tb)
        p.drawLine(QPointF(left + width * 0.5, tb.top()),
                   QPointF(left + width * 0.5, tb.bottom()))
        cells = [("设计", info.get("designer") or "—"),
                 ("审核", info.get("checker") or "—"),
                 ("日期", info.get("date") or "—"),
                 ("图号", info.get("drawing_no") or "—")]
        cw = width / 4.0
        for i, (k, v) in enumerate(cells):
            cx = left + cw * i
            if i:
                p.drawLine(QPointF(cx, tb.top()), QPointF(cx, tb.bottom()))
            f = self._font(h * 0.014)
            p.setFont(f)
            p.setPen(QPen(sub))
            p.drawText(QRectF(cx + 4, tb.top(), cw - 8, tb.height() * 0.4),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), k)
            f = self._font(h * 0.019)
            p.setFont(f)
            p.setPen(QPen(ink))
            fm = QFontMetrics(f)
            p.drawText(QRectF(cx + 4, tb.top() + tb.height() * 0.38, cw - 8,
                              tb.height() * 0.58),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       fm.elidedText(str(v), Qt.TextElideMode.ElideRight, int(cw - 8)))

        text(left, sheet.bottom() - inset - tb_h - h * 0.050,
             "提示：双击图纸导航中的「封面」或右键选择「编辑封面信息…」可修改项目信息",
             h * 0.016, sub)


# 可配置快捷键的默认值（“选择模式”固定用 Esc，不在此列）
DEFAULT_SHORTCUTS = {
    "line": "F8",
    "cross": "F7",
    "find": "F9",
    "break_wire": "F6",
    "delete": "Delete",
    "rotate": "Ctrl+R",
    "zoom_in": "Ctrl++",
    "zoom_out": "Ctrl+-",
    "fit": "Ctrl+0",
}

# 程序底色=黑色时的深色皮肤（图纸也会同步切换为黑纸白线）
DARK_QSS = """
QWidget { background: #2b2b2b; color: #e0e0e0; }
QMainWindow, QDialog { background: #2b2b2b; }
QMenuBar { background: #2b2b2b; color: #e0e0e0; padding: 2px; }
QMenuBar::item { padding: 4px 10px; border-radius: 4px; }
QMenuBar::item:selected { background: #444444; }
QMenu { background: #2b2b2b; color: #e0e0e0; border: 1px solid #555555; padding: 4px; }
QMenu::item { padding: 5px 22px 5px 14px; border-radius: 4px; }
QMenu::item:selected { background: #4a4a4a; }
QMenu::separator { height: 1px; background: #555555; margin: 4px 8px; }
QToolBar { background: #2b2b2b; border: none;
           spacing: 4px; padding: 3px 6px; }
QToolBar::separator { background: #4a4a4a; width: 1px; margin: 4px 6px; }
QToolButton { border: 1px solid transparent; border-radius: 6px; padding: 2px; }
QToolButton:hover { background: #3a3d40; border-color: #555555; }
QToolButton:pressed { background: #333333; }
QToolButton:checked { background: #4a2a2a; border-color: #8d4a4a; }
QToolTip { background: #1f1f1f; color: #eeeeee; border: 1px solid #555555;
           padding: 4px 6px; border-radius: 4px; }
QStatusBar { background: #2b2b2b; color: #cfcfcf; border-top: 1px solid #3a3a3a; }
QStatusBar::item { border: none; }
QDockWidget { color: #e0e0e0; }
QDockWidget::title { background: #2b2b2b; padding: 6px; border-bottom: 1px solid #3a3a3a; }
QTreeWidget, QListWidget, QPlainTextEdit, QLineEdit, QComboBox,
QSpinBox, QDoubleSpinBox, QKeySequenceEdit {
    background: #1f1f1f; color: #e0e0e0; border: 1px solid #4a4a4a; border-radius: 6px;
    alternate-background-color: #262626;
    selection-background-color: #455a64; selection-color: #ffffff;
}
QComboBox { padding: 2px 6px; }
QTreeWidget::item, QListWidget::item { padding: 3px 2px; border-radius: 4px; }
QTreeWidget::item:selected, QListWidget::item:selected {
    background: #455a64; color: #ffffff;
}
QTreeWidget::item:hover, QListWidget::item:hover { background: #343a3d; }
QHeaderView::section { background: #333333; color: #dddddd; border: none;
                       border-bottom: 1px solid #484848; padding: 6px 8px; }
QTableWidget { background: #1f1f1f; alternate-background-color: #262626; color: #e0e0e0;
               border: 1px solid #4a4a4a; border-radius: 6px;
               gridline-color: #3a3a3a; selection-background-color: #455a64;
               selection-color: #ffffff; }
QTableWidget::item { padding: 4px 6px; }
QTableWidget::item:selected { background: #455a64; color: #ffffff; }
QTabWidget::pane { border: 1px solid #484848; border-radius: 8px; background: #2b2b2b; }
QTabBar::tab { background: transparent; color: #cfcfcf; padding: 6px 14px;
               margin-right: 2px; border-radius: 6px; }
QTabBar::tab:selected { background: #383838; color: #ffb27a; border: 1px solid #484848; }
QPushButton { background: #3c3f41; color: #e8e8e8; border: 1px solid #555555;
              border-radius: 6px; padding: 5px 14px; }
QPushButton:hover { background: #4a4d4f; border-color: #6a6a6a; }
QPushButton:pressed { background: #333333; }
QPushButton:disabled { color: #7f7f7f; background: #333333; border-color: #464646; }
QGroupBox { color: #e0e0e0; border: 1px solid #484848; border-radius: 8px;
            margin-top: 10px; padding-top: 10px; background: #2b2b2b; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; }
QCheckBox, QRadioButton { color: #e0e0e0; spacing: 6px; }
QLabel { color: #e0e0e0; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #5a5f63; min-height: 30px; border-radius: 5px; }
QScrollBar::handle:vertical:hover { background: #6f7478; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #5a5f63; min-width: 30px; border-radius: 5px; }
QSplitter::handle { background: #3a3a3a; }
QSplitter::handle:horizontal { width: 4px; }
QSplitter::handle:vertical { height: 4px; }
"""

# 浅色主题：与深色主题同一套视觉规范（圆角、留白、橙色强调）
LIGHT_QSS = """
QWidget { background: #f3f5f9; color: #1f2a37; }
QMainWindow, QDialog { background: #f3f5f9; }
QMenuBar { background: #ffffff; color: #1f2a37; padding: 2px; }
QMenuBar::item { padding: 4px 10px; border-radius: 4px; }
QMenuBar::item:selected { background: #eef3fb; }
QMenu { background: #ffffff; color: #1f2a37; border: 1px solid #dfe5ee; padding: 4px; }
QMenu::item { padding: 5px 22px 5px 14px; border-radius: 4px; }
QMenu::item:selected { background: #fff1e8; color: #b24610; }
QMenu::separator { height: 1px; background: #e8ecf3; margin: 4px 8px; }
QToolBar { background: #ffffff; border: none;
           spacing: 4px; padding: 3px 6px; }
QToolBar::separator { background: #e6eaf1; width: 1px; margin: 4px 6px; }
QToolButton { border: 1px solid transparent; border-radius: 6px; padding: 2px; }
QToolButton:hover { background: #eef3fb; border-color: #dbe4f0; }
QToolButton:pressed { background: #e3ebf7; }
QToolButton:checked { background: #fff0e6; border-color: #f4c3a1; }
QStatusBar { background: #ffffff; color: #4b5866; border-top: 1px solid #e2e7ef; }
QStatusBar::item { border: none; }
QToolTip { background: #1f2a37; color: #f7f9fc; border: 1px solid #1f2a37;
           padding: 4px 6px; border-radius: 4px; }
QDockWidget { color: #1f2a37; }
QDockWidget::title { background: #f3f5f9; padding: 6px; border-bottom: 1px solid #e6eaf1; }
QTreeWidget, QListWidget, QPlainTextEdit, QLineEdit, QComboBox,
QSpinBox, QDoubleSpinBox, QKeySequenceEdit {
    background: #ffffff; color: #1f2a37; border: 1px solid #dfe5ee; border-radius: 6px;
    selection-background-color: #e8f0fb; selection-color: #123a66;
}
QComboBox { padding: 2px 6px; }
QTreeWidget::item, QListWidget::item { padding: 3px 2px; border-radius: 4px; }
QTreeWidget::item:selected, QListWidget::item:selected { background: #e8f0fb; color: #123a66; }
QTreeWidget::item:hover, QListWidget::item:hover { background: #f4f8fd; }
QHeaderView::section { background: #f6f8fc; color: #5b6675; border: none;
                       border-bottom: 1px solid #e6eaf1; padding: 6px 8px; }
QTableWidget { background: #ffffff; alternate-background-color: #f7f9fc; color: #1f2a37;
               border: 1px solid #e2e7ef; border-radius: 6px;
               gridline-color: #edf1f6; selection-background-color: #e8f0fb;
               selection-color: #123a66; }
QTableWidget::item { padding: 4px 6px; }
QTableWidget::item:selected { background: #e8f0fb; color: #123a66; }
QTabWidget::pane { border: 1px solid #e2e7ef; border-radius: 8px; background: #ffffff; }
QTabBar::tab { background: transparent; color: #5b6675; padding: 6px 14px;
               margin-right: 2px; border-radius: 6px; }
QTabBar::tab:selected { background: #ffffff; color: #b24610; border: 1px solid #e2e7ef; }
QPushButton { background: #ffffff; color: #1f2a37; border: 1px solid #d8e0ec;
              border-radius: 6px; padding: 5px 14px; }
QPushButton:hover { background: #f4f8fd; border-color: #b9c8dd; }
QPushButton:pressed { background: #eaf1fa; }
QPushButton:disabled { color: #a7b1bf; background: #f5f7fa; border-color: #e7ebf1; }
QGroupBox { color: #1f2a37; border: 1px solid #e2e7ef; border-radius: 8px;
            margin-top: 10px; padding-top: 10px; background: #ffffff; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; }
QCheckBox, QRadioButton { color: #1f2a37; spacing: 6px; }
QLabel { color: #1f2a37; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #c9d3e0; min-height: 30px; border-radius: 5px; }
QScrollBar::handle:vertical:hover { background: #aebcd0; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #c9d3e0; min-width: 30px; border-radius: 5px; }
QSplitter::handle { background: #e6eaf1; }
QSplitter::handle:horizontal { width: 4px; }
QSplitter::handle:vertical { height: 4px; }
"""


class _PinChip(QLabel):
    """元件列表中的图形化点位：可拖到图纸，单击进入放置，双击定位/放置。"""

    def __init__(self, text, payload, placed, tooltip, activated, clicked=None, parent=None):
        super().__init__(text, parent)
        self._payload = payload
        self._activated = activated
        self._clicked = clicked
        self._press = None
        self.setToolTip(tooltip)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        # 点位方块：尽量小，宽度刚好放下 2 个字符（标号），所有点位靠列表左侧
        f = self.font()
        f.setPointSizeF(7)
        f.setBold(True)
        self.setFont(f)
        fm = self.fontMetrics()
        self.setFixedSize(max(18, fm.horizontalAdvance("MM") + 6), fm.height() + 5)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setContentsMargins(0, 0, 0, 0)
        from . import canvas as _canvas
        dark = bool(_canvas.DARK_CANVAS)
        if placed:
            bg, fg, bd = (("#1b3a20", "#81c784", "#43a047") if dark
                          else ("#e8f5e9", "#2e7d32", "#66bb6a"))
        else:
            bg, fg, bd = (("#3a1d1d", "#ef9a9a", "#e57373") if dark
                          else ("#ffebee", "#c62828", "#ef9a9a"))
        self._base_style = (f"QLabel{{background:{bg};color:{fg};"
                            f"border:1px solid {bd};border-radius:2px;padding:0 1px;}}")
        # 单击选中（等待放置）：紫色边框
        arm_bd = "#ce93d8" if dark else "#8e24aa"
        self._armed_style = (f"QLabel{{background:{bg};color:{fg};"
                             f"border:2px solid {arm_bd};border-radius:2px;padding:0 1px;}}")
        self.setStyleSheet(self._base_style)

    def set_armed(self, on):
        """单击选中态：紫色边框提示“已选中，等待在图纸中点击放置”。"""
        self.setStyleSheet(self._armed_style if on else self._base_style)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if (event.position().toPoint() - self._press).manhattanLength() < 6:
            return
        self._press = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        mime = QMimeData()
        mime.setData(SchematicView._PART_MIME, self._payload.encode())
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)

    def mouseReleaseEvent(self, event):
        pressed = self._press is not None
        self._press = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        # 单击（未拖动）：进入“紫色边框 + 图纸点击放置”模式
        if (pressed and event.button() == Qt.MouseButton.LeftButton
                and self._clicked is not None):
            self._clicked(self._payload, self)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        # 双击：取消单击的等待态，走原有的放置/定位
        self.set_armed(False)
        if self._activated is not None:
            self._activated(self._payload)
        super().mouseDoubleClickEvent(event)


class PinPointGrid(QWidget):
    """引脚点位的图形化网格（替代下拉树节点），每个点一个带标号的小方块。"""

    COLS = 4          # 每行 4 个，点位分行显示，避免挤成一团

    def __init__(self, points, activated, clicked=None, parent=None):
        super().__init__(parent)
        grid = QGridLayout(self)
        # 左侧从 0 开始：所有零部件的点位图形左边缘对齐，便于纵向比对
        grid.setContentsMargins(0, 2, 2, 4)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        cols = max(1, min(self.COLS, len(points)))
        for i, pt in enumerate(points):
            chip = _PinChip(pt["text"], pt["payload"], pt["placed"],
                            pt.get("tooltip", ""), activated, clicked, self)
            grid.addWidget(chip, i // cols, i % cols)
        for c in range(cols):
            grid.setColumnStretch(c, 0)
        grid.setColumnStretch(cols, 1)


class _PartsTree(QTreeWidget):
    """元件列表树：把点位网格行撑满整行并靠左。

    QTreeWidget 的 setFirstColumnSpanned 只影响绘制，itemWidget 仍按第一列宽度
    裁剪（点位方块只露出一部分）。这里在几何更新时把网格行宽度改成整个视口，
    并按“左侧距离设置 + 横向滚动偏移”定位，保证所有点位图标贴左对齐且能随滑条滚动。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._grid_rows = []
        # 点位图标与列表左边缘的距离（由设置窗口调节）
        self.left_margin = 10
        # 横向滚轮步长（像素）：比 Qt 默认的整行滚动慢，便于精确定位
        self._hstep = 16
        bar = self.horizontalScrollBar()
        bar.setSingleStep(8)
        bar.installEventFilter(self)      # 拦截滑条自身的滚轮事件

    def eventFilter(self, obj, ev):
        """横向滑条上的滚轮：按固定小步长滚动，降低默认速度。"""
        if obj is self.horizontalScrollBar() and ev.type() == QEvent.Type.Wheel:
            d = ev.angleDelta().y() or ev.angleDelta().x()
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - int(d / 120.0 * self._hstep))
            return True
        return super().eventFilter(obj, ev)

    def wheelEvent(self, ev):
        """Shift+滚轮 = 缓慢横向滚动（每格 16px）；其余保持原生纵向滚动。"""
        if ev.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            d = ev.angleDelta().y() or ev.angleDelta().x()
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - int(d / 120.0 * self._hstep))
            ev.accept()
            return
        super().wheelEvent(ev)

    def set_grid_rows(self, rows):
        """登记含点位网格的行（重建列表后调用），随后立即适配一次宽度。"""
        self._grid_rows = [r for r in rows if r is not None]
        self._fit_grid_rows()

    def clear(self):
        # 清空会销毁所有行，先丢掉登记，避免几何更新时访问已删除的 C++ 对象
        self._grid_rows = []
        super().clear()

    def _fit_grid_rows(self):
        vp = self.viewport()
        if vp is None:
            return
        w = vp.width()
        # 默认贴着左侧（距离可调），但仍随底部横向滑条一起滚动
        x = int(getattr(self, "left_margin", 10)) - self.horizontalScrollBar().value()
        alive = []
        for it in self._grid_rows:
            try:
                wid = self.itemWidget(it, 0)
                if wid is None:
                    continue
                r = self.visualItemRect(it)
            except RuntimeError:
                continue          # 该行已被销毁（列表重建中）
            alive.append(it)
            if not r.isValid() or r.height() <= 0:
                continue
            wid.setGeometry(x, r.y(), w,
                            max(r.height(), wid.sizeHint().height()))
        self._grid_rows = alive

    def updateGeometries(self):
        super().updateGeometries()
        self._fit_grid_rows()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        self._fit_grid_rows()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_grid_rows()


class ImageAssetDialog(QDialog):
    """图片素材配置：旋转 / 翻转 / 亮度 / 对比度，保存回素材库。"""

    def __init__(self, db, asset_id, parent=None):
        super().__init__(parent)
        self.db = db
        self.asset_id = asset_id
        self.setWindowTitle("图片素材配置")
        self.resize(780, 520)
        self._angle = 0
        self._flip_h = False
        self._flip_v = False
        name, blob = db.get_image_asset(asset_id)
        self._orig = QImage.fromData(blob) if blob else QImage()
        self._preview_src = self._orig
        if not self._orig.isNull():
            self._preview_src = self._orig.scaled(
                360, 360, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)

        root = QHBoxLayout(self)
        self.lbl_preview = QLabel()
        self.lbl_preview.setMinimumSize(420, 380)
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setStyleSheet(
            "background:#f7f8fa;border:1px solid #dbe4f0;border-radius:6px;color:#78828f;")
        root.addWidget(self.lbl_preview, 1)

        side = QVBoxLayout()
        root.addLayout(side)
        side.addWidget(QLabel(name or i18n.trf("图片{id}", id=asset_id)))
        row_rot = QHBoxLayout()
        b_rot = QPushButton("旋转 90°")
        b_rot.clicked.connect(self._rotate)
        b_flip_h = QPushButton("水平翻转")
        b_flip_h.clicked.connect(self._flip_horiz)
        row_rot.addWidget(b_rot)
        row_rot.addWidget(b_flip_h)
        side.addLayout(row_rot)
        b_flip_v = QPushButton("垂直翻转")
        b_flip_v.clicked.connect(self._flip_vert)
        side.addWidget(b_flip_v)

        self.sl_bright = QSlider(Qt.Orientation.Horizontal)
        self.sl_bright.setRange(-100, 100)
        self.sl_bright.setValue(0)
        self.lbl_bright = QLabel("0")
        self.sl_bright.valueChanged.connect(lambda v: self.lbl_bright.setText(str(v)))
        self.sl_bright.sliderReleased.connect(self._update_preview)
        bl = QHBoxLayout()
        bl.addWidget(QLabel("亮度"))
        bl.addWidget(self.sl_bright, 1)
        bl.addWidget(self.lbl_bright)
        side.addLayout(bl)

        self.sl_contrast = QSlider(Qt.Orientation.Horizontal)
        self.sl_contrast.setRange(-100, 100)
        self.sl_contrast.setValue(0)
        self.lbl_contrast = QLabel("0")
        self.sl_contrast.valueChanged.connect(lambda v: self.lbl_contrast.setText(str(v)))
        self.sl_contrast.sliderReleased.connect(self._update_preview)
        cl = QHBoxLayout()
        cl.addWidget(QLabel("对比度"))
        cl.addWidget(self.sl_contrast, 1)
        cl.addWidget(self.lbl_contrast)
        side.addLayout(cl)

        b_reset = QPushButton("重置")
        b_reset.clicked.connect(self._reset)
        side.addWidget(b_reset)
        side.addStretch(1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        side.addWidget(btns)
        self._update_preview()

    def _reset(self):
        self._angle = 0
        self._flip_h = self._flip_v = False
        for sl, lbl in ((self.sl_bright, self.lbl_bright),
                        (self.sl_contrast, self.lbl_contrast)):
            sl.blockSignals(True)
            sl.setValue(0)
            sl.blockSignals(False)
            lbl.setText("0")
        self._update_preview()

    def _rotate(self):
        self._angle = (self._angle + 90) % 360
        self._update_preview()

    def _flip_horiz(self):
        self._flip_h = not self._flip_h
        self._update_preview()

    def _flip_vert(self):
        self._flip_v = not self._flip_v
        self._update_preview()

    @staticmethod
    def _apply_effects(img, angle=0, flip_h=False, flip_v=False,
                       brightness=0, contrast=0):
        if img.isNull():
            return img
        out = img
        if angle:
            out = out.transformed(QTransform().rotate(angle),
                                  Qt.TransformationMode.SmoothTransformation)
        if flip_h or flip_v:
            out = out.mirrored(flip_h, flip_v)
        if not brightness and not contrast:
            return out
        out = out.convertToFormat(QImage.Format.Format_ARGB32)
        b = int(brightness * 2.55)
        c = (contrast + 100) / 100.0
        n = out.width() * out.height() * 4
        data = bytearray(bytes(out.bits()[:n]))
        for i in range(0, n, 4):
            for k in (0, 1, 2):
                v = int((data[i + k] - 128) * c + 128 + b)
                data[i + k] = 0 if v < 0 else (255 if v > 255 else v)
        return QImage(bytes(data), out.width(), out.height(),
                      QImage.Format.Format_ARGB32).copy()

    def _update_preview(self):
        img = self._apply_effects(
            self._preview_src, self._angle, self._flip_h, self._flip_v,
            self.sl_bright.value(), self.sl_contrast.value())
        if img.isNull():
            self.lbl_preview.setText("图片无法读取")
            return
        pm = QPixmap.fromImage(img).scaled(
            max(200, self.lbl_preview.width() - 12),
            max(200, self.lbl_preview.height() - 12),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        self.lbl_preview.setPixmap(pm)

    def _save(self):
        img = self._apply_effects(
            self._orig, self._angle, self._flip_h, self._flip_v,
            self.sl_bright.value(), self.sl_contrast.value())
        if img.isNull():
            QMessageBox.warning(self, "图片素材配置", "图片无法读取，未保存。")
            return
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QBuffer.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        buf.close()
        self.db.update_image_asset_data(self.asset_id, bytes(ba.data()))
        self.saved = True
        self.accept()


class _ArrowSpin(QWidget):
    """整数调节控件：左侧 QSpinBox + 右侧自绘上/下箭头，每次加减 1。

    原生 QSpinBox 上下箭头较小且深色主题下不易看清，这里隐藏原生箭头，
    改用两个自绘三角按钮（12×11），颜色取调色板文字色，深浅主题均可见。
    """

    BTN_W = 12
    BTN_H = 11

    class _ArrowButton(QToolButton):
        """自绘上/下三角的箭头按钮。"""

        def __init__(self, up=True, parent=None):
            super().__init__(parent)
            self._up = bool(up)
            self.setFixedSize(_ArrowSpin.BTN_W, _ArrowSpin.BTN_H)
            self.setAutoRaise(True)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip("加 1" if self._up else "减 1")

        def paintEvent(self, event):
            super().paintEvent(event)
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            # 深色主题下调色板文字色仍为黑色，这里按所在窗口主题改取亮色
            win = self.window()
            if (getattr(win, "_dark", False) or getattr(win, "_dark_theme", False)):
                col = QColor("#e0e0e0")
            else:
                col = self.palette().color(QPalette.ColorRole.WindowText)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            w, h = float(self.width()), float(self.height())
            if self._up:
                pts = [QPointF(w / 2, 3.0), QPointF(w / 2 - 3.2, h - 3.0),
                       QPointF(w / 2 + 3.2, h - 3.0)]
            else:
                pts = [QPointF(w / 2, h - 3.0), QPointF(w / 2 - 3.2, 3.0),
                       QPointF(w / 2 + 3.2, 3.0)]
            p.drawPolygon(pts)
            p.end()

    def __init__(self, value=0, minv=0, maxv=9999, suffix="", decimals=0,
                 parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        self._decimals = int(decimals or 0)
        if self._decimals:
            self.spin = QDoubleSpinBox()
            self.spin.setDecimals(self._decimals)
        else:
            self.spin = QSpinBox()
        # 用样式表把原生上下箭头宽度压成 0（右侧已有自绘三角按钮）。
        # 注意不能用 setButtonSymbols(NoButtons)：Qt 会把内部行编辑压成 1px，
        # 数值和单位会完全看不见。
        self.spin.setStyleSheet(
            "QSpinBox::up-button, QSpinBox::down-button,"
            "QDoubleSpinBox::up-button, QDoubleSpinBox::down-button"
            "{width:0px;height:0px;border:none;}")
        self.spin.setRange(minv, maxv if self._decimals else int(maxv))
        self.spin.setSingleStep(0.1 if self._decimals else 1)
        # 数字右对齐并留足宽度：长数值（如 1188 px）不会被截断到看不清
        self.spin.setAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)
        self.spin.setMinimumWidth(84)
        self.spin.setMinimumHeight(24)
        if suffix:
            self.spin.setSuffix(suffix)
        self.spin.setValue(value)
        lay.addWidget(self.spin, 1)
        col_btns = QVBoxLayout()
        col_btns.setContentsMargins(0, 0, 0, 0)
        col_btns.setSpacing(1)
        self.btn_up = self._ArrowButton(True)
        self.btn_down = self._ArrowButton(False)
        self.btn_up.clicked.connect(self.spin.stepUp)
        self.btn_down.clicked.connect(self.spin.stepDown)
        col_btns.addWidget(self.btn_up)
        col_btns.addWidget(self.btn_down)
        lay.addLayout(col_btns)

    def value(self):
        return self.spin.value()

    def setValue(self, v):
        self.spin.setValue(v)

    def setRange(self, a, b):
        self.spin.setRange(a, b if self._decimals else int(b))

    def setSuffix(self, s):
        self.spin.setSuffix(s)

    def setSingleStep(self, s):
        self.spin.setSingleStep(s if self._decimals else int(s))

    def lineEdit(self):
        return self.spin.lineEdit()


class SettingsDialog(QDialog):
    """设置窗口：程序底色、图纸显示（查找减淡 / 端子点颜色）+ 全部操作的快捷键。"""

    ITEMS = [
        ("line", "画线模式（正交折线）"),
        ("cross", "跨接模式（跨接点 / 跨接块）"),
        ("find", "查找模式"),
        ("break_wire", "打断当前线束（同画线模式 Enter）"),
        ("delete", "删除所选"),
        ("rotate", "右旋 90°"),
        ("zoom_in", "放大"),
        ("zoom_out", "缩小"),
        ("fit", "适应窗口"),
    ]

    def __init__(self, theme, shortcuts, find_dim_pct=70, pin_color="#d32f2f",
                 pin_connected="#2e7d32", icon_margin=10, tree_indent=10,
                 welcome_bg="", font_size=10, language="zh",
                 share_url="", share_auto_login=False, parent=None):
        super().__init__(parent)
        self._dark_theme = (theme == "dark")
        self.setWindowTitle("设置")
        self.resize(760, 560)
        self.setMinimumSize(680, 480)
        root = QHBoxLayout(self)
        self.nav = QListWidget()
        self.nav.setFixedWidth(210)
        self.nav.setSpacing(4)
        self.nav.setStyleSheet("QListWidget::item{padding:9px 12px;}")
        root.addWidget(self.nav)
        right = QVBoxLayout()
        root.addLayout(right, 1)
        self.pages = QStackedWidget()
        right.addWidget(self.pages, 1)
        self._page_layouts = {}
        for title in ("外观配色", "界面语言", "元件列表", "起始页", "窗口与布局",
                      "线号标注", "线束图", "共享设备库", "快捷键"):
            self.nav.addItem(i18n.tr(title))
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            self.pages.addWidget(page)
            self._page_layouts[title] = lay
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)
        self._welcome_bg = str(welcome_bg or "")
        la = self._page_layouts["外观配色"]
        lui = self._page_layouts["界面语言"]
        lp = self._page_layouts["元件列表"]
        lh = self._page_layouts["起始页"]
        lw = self._page_layouts["窗口与布局"]
        lan = self._page_layouts["线号标注"]
        lhar = self._page_layouts["线束图"]
        lsh = self._page_layouts["共享设备库"]
        lk = self._page_layouts["快捷键"]

        box_bg = QGroupBox("程序底色")
        row = QHBoxLayout(box_bg)
        self.rb_white = QRadioButton("白色")
        self.rb_black = QRadioButton("黑色")
        (self.rb_black if theme == "dark" else self.rb_white).setChecked(True)
        row.addWidget(self.rb_white)
        row.addSpacing(16)
        row.addWidget(self.rb_black)
        row.addStretch(1)
        la.addWidget(box_bg)

        # 图纸显示：查找减淡 + 端子点颜色（图纸底色跟随“程序底色”自动适配）
        box_draw = QGroupBox("图纸显示")
        dform = QFormLayout(box_draw)
        self.sp_find_dim = QSpinBox()
        self.sp_find_dim.setRange(0, 100)
        self.sp_find_dim.setSuffix(" %")
        self.sp_find_dim.setToolTip("查找模式下，未命中线束降低的透明度百分比")
        self.sp_find_dim.setValue(int(find_dim_pct))
        dform.addRow("查找时非命中线束降低透明度:", self.sp_find_dim)
        self.btn_pin_color = self._color_button(pin_color, "端子点默认颜色")
        self.btn_pin_conn = self._color_button(pin_connected, "端子点已连接颜色")
        dform.addRow("端子点默认颜色:", self.btn_pin_color)
        dform.addRow("端子点已连接颜色:", self.btn_pin_conn)
        la.addWidget(box_draw)
        la.addStretch(1)

        # 界面语言 + 全局字体大小（确定后立即生效）
        box_ui = QGroupBox("界面")
        uform = QFormLayout(box_ui)
        self.cb_lang = QComboBox()
        self.cb_lang.addItem("中文", "zh")
        self.cb_lang.addItem("English", "en")
        idx_lang = self.cb_lang.findData(str(language or "zh"))
        self.cb_lang.setCurrentIndex(idx_lang if idx_lang >= 0 else 0)
        uform.addRow("界面语言:", self.cb_lang)
        self.sp_font_size = QSpinBox()
        self.sp_font_size.setRange(8, 24)
        self.sp_font_size.setSuffix(" pt")
        self.sp_font_size.setValue(max(8, min(24, int(font_size or 10))))
        self.sp_font_size.setToolTip("整个程序界面使用的默认字号（重启后仍保持）")
        uform.addRow("全局字体大小:", self.sp_font_size)
        tip_ui = QLabel("切换语言后立即生效；元件名称、设备名称等手动输入内容保持原文。")
        tip_ui.setWordWrap(True)
        tip_ui.setStyleSheet("background:transparent;color:#8a94a3;font-size:11px;")
        lui.addWidget(box_ui)
        lui.addWidget(tip_ui)
        lui.addStretch(1)

        # 元件列表：点位图标左侧距离 + 层级缩进，均可调（像素）
        box_parts = QGroupBox("元件列表")
        pform = QFormLayout(box_parts)
        self.sp_icon_margin = QSpinBox()
        self.sp_icon_margin.setRange(0, 60)
        self.sp_icon_margin.setSuffix(" px")
        self.sp_icon_margin.setToolTip("元件列表中点位图标与列表左边缘的距离")
        self.sp_icon_margin.setValue(int(icon_margin))
        pform.addRow("点位图标左侧距离:", self.sp_icon_margin)
        self.sp_tree_indent = QSpinBox()
        self.sp_tree_indent.setRange(0, 60)
        self.sp_tree_indent.setSuffix(" px")
        self.sp_tree_indent.setToolTip("元件列表层级缩进：子节点相对父节点向右缩进的距离")
        self.sp_tree_indent.setValue(int(tree_indent))
        pform.addRow("层级缩进距离:", self.sp_tree_indent)
        lp.addWidget(box_parts)
        lp.addStretch(1)

        # 窗口：工具栏 / 侧边面板位置一键恢复初始布局
        box_win = QGroupBox("窗口")
        wv = QVBoxLayout(box_win)
        self.chk_reset_layout = QCheckBox("恢复工具栏与面板的初始位置")
        self.chk_reset_layout.setToolTip(
            "勾选后点击“确定”：工具栏回到顶部、设备库面板回到右侧、左右面板宽度恢复默认")
        wv.addWidget(self.chk_reset_layout)
        tip = QLabel("工具栏可直接拖动移动位置；勾选此项可在确定时一次性复位。")
        tip.setWordWrap(True)
        tip.setStyleSheet("background:transparent;color:#8a94a3;font-size:11px;")
        wv.addWidget(tip)
        lw.addWidget(box_win)
        lw.addStretch(1)

        # 起始页：背景图可自行上传（留空 = 使用默认渐变背景）
        box_home = QGroupBox("起始页")
        hform = QFormLayout(box_home)
        self.lbl_welcome_bg = QLabel(self._welcome_bg_name())
        self.lbl_welcome_bg.setWordWrap(True)
        bg_row = QWidget()
        hb = QHBoxLayout(bg_row)
        hb.setContentsMargins(0, 0, 0, 0)
        b_bg_pick = QPushButton("选择图片…")
        b_bg_pick.clicked.connect(self._pick_welcome_bg)
        b_bg_clear = QPushButton("恢复默认")
        b_bg_clear.clicked.connect(self._clear_welcome_bg)
        hb.addWidget(b_bg_pick)
        hb.addWidget(b_bg_clear)
        hb.addStretch(1)
        hform.addRow("背景图片:", bg_row)
        hform.addRow(self.lbl_welcome_bg)
        lh.addWidget(box_home)
        lh.addStretch(1)

        # 线号标注：可选颜色名称（表格每行一个，标注对话框下拉与此同步）
        box_colors = QGroupBox("导线颜色名称（线号标注下拉选项）")
        cv = QVBoxLayout(box_colors)
        self.tbl_wire_colors = QTableWidget(0, 1)
        self.tbl_wire_colors.setHorizontalHeaderLabels(["颜色名称"])
        self.tbl_wire_colors.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        self.tbl_wire_colors.verticalHeader().setVisible(False)
        self.tbl_wire_colors.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_wire_colors.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_wire_colors.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed)
        for name in load_wire_color_texts():
            self._append_wire_color_row(name)
        color_btns = QHBoxLayout()
        b_add_color = QPushButton("添加颜色")
        b_add_color.clicked.connect(self._add_wire_color_row)
        b_del_color = QPushButton("删除选中")
        b_del_color.clicked.connect(self._del_wire_color_row)
        color_btns.addWidget(b_add_color)
        color_btns.addWidget(b_del_color)
        color_btns.addStretch(1)
        tip_c = QLabel("每行一个颜色名称，双击可编辑；保存后线号标注对话框的颜色下拉立即同步。")
        tip_c.setWordWrap(True)
        tip_c.setStyleSheet("background:transparent;color:#8a94a3;font-size:11px;")
        cv.addWidget(self.tbl_wire_colors, 1)
        cv.addLayout(color_btns)
        cv.addWidget(tip_c)
        lan.addWidget(box_colors, 1)

        # 线束图：图片 / 表格默认尺寸、图片与表格距离、表格列数、默认图框尺寸
        box_har = QGroupBox("线束图默认参数")
        hf = QFormLayout(box_har)
        def _mm(px, min_mm, max_mm):
            """内部按像素保存，界面按 mm 显示（1 mm = 4 px）。"""
            return self._spin_mm(round(harness_config.px_to_mm(px), 1), min_mm, max_mm)

        self.sp_har_image_w = _mm(harness_config.num("image_w"), 10, 1000)
        self.sp_har_image_h = _mm(harness_config.num("image_h"), 10, 1000)
        self.sp_har_table_w = _mm(harness_config.num("table_w"), 10, 1000)
        self.sp_har_table_cols = self._spin(harness_config.num("table_cols"), 1, 64, " 列")
        self.sp_har_pair = _mm(harness_config.num("pair_limit"), 10, 500)
        self.sp_har_gap = _mm(harness_config.num("pair_gap"), 0, 100)
        self.sp_har_frame_w = _mm(harness_config.num("frame_w"), 50, 2000)
        self.sp_har_frame_h = _mm(harness_config.num("frame_h"), 50, 2000)
        self.cb_har_grid = QCheckBox("显示图纸网格")
        self.cb_har_grid.setChecked(bool(harness_config.num("grid_on")))
        self.sp_har_grid = self._spin(harness_config.num("grid_step"), 1, 100, " mm")
        hf.addRow("图片宽度:", self.sp_har_image_w)
        hf.addRow("图片高度:", self.sp_har_image_h)
        hf.addRow("表格宽度:", self.sp_har_table_w)
        hf.addRow("表格列数:", self.sp_har_table_cols)
        hf.addRow("图片与表格间距:", self.sp_har_gap)
        hf.addRow("图片与表格最大距离:", self.sp_har_pair)
        hf.addRow("默认图框宽度:", self.sp_har_frame_w)
        hf.addRow("默认图框高度:", self.sp_har_frame_h)
        hf.addRow("图纸网格:", self.cb_har_grid)
        hf.addRow("网格间距:", self.sp_har_grid)
        tip_h = QLabel("表格列数可填 1..N，引脚按列均衡分配；网格间距以 mm 计。")
        tip_h.setWordWrap(True)
        tip_h.setStyleSheet("background:transparent;color:#8a94a3;font-size:11px;")

        # 图框内容：线束图图框右下角标题栏文字
        box_frame = QGroupBox("图框内容")
        ff = QFormLayout(box_frame)
        self._har_texts = {}
        for key, label in (("frame_project", "项目名称"), ("frame_no", "图号"),
                           ("frame_designer", "设计"), ("frame_checker", "审核"),
                           ("frame_date", "日期")):
            ed = QLineEdit(harness_config.text(key))
            self._har_texts[key] = ed
            ff.addRow(label + ":", ed)

        hv = QVBoxLayout()
        hv.addWidget(box_har)
        hv.addWidget(tip_h)
        hv.addWidget(box_frame)
        hv.addStretch(1)
        lhar.addLayout(hv, 1)

        box_key = QGroupBox("快捷键（选中输入框后按下组合键）")
        form = QFormLayout(box_key)
        self._edits = {}
        for key, label in self.ITEMS:
            edit = QKeySequenceEdit(QKeySequence(shortcuts.get(key, "")))
            self._edits[key] = edit
            form.addRow(label, edit)
        lk.addWidget(box_key, 1)

        # 共享设备库：服务器地址 + 记住密码/自动登录
        box_share = QGroupBox("共享设备库服务器")
        sform = QFormLayout(box_share)
        self.ed_share_url = QLineEdit(normalize_url(share_url) or DEFAULT_SHARE_URL)
        self.ed_share_url.setPlaceholderText(DEFAULT_SHARE_URL)
        self.ed_share_url.setToolTip("客户端内「设备库 → 共享设备库（在线）…」使用该地址")
        sform.addRow("服务器地址:", self.ed_share_url)
        self.chk_share_auto = QCheckBox("登录后记住密码并自动登录")
        self.chk_share_auto.setChecked(bool(share_auto_login))
        sform.addRow("", self.chk_share_auto)
        lsh.addWidget(box_share)
        tip_s = QLabel("密码使用 Windows DPAPI 加密后保存在本机（仅当前 Windows 账户可解密），"
                       "退出登录时自动清除；非 Windows 系统不会保存密码。\n"
                       "该地址与旧版「共享服务器地址设置…」共用同一配置，已有地址会直接沿用。")
        tip_s.setWordWrap(True)
        tip_s.setStyleSheet("background:transparent;color:#8a94a3;font-size:11px;")
        lsh.addWidget(tip_s)
        lsh.addStretch(1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        right.addWidget(btns)

    def result_theme(self):
        return "dark" if self.rb_black.isChecked() else "light"

    def result_share_url(self):
        """共享设备库服务器地址（空则回退默认地址）。"""
        return normalize_url(self.ed_share_url.text()) or DEFAULT_SHARE_URL

    def result_share_auto_login(self):
        return bool(self.chk_share_auto.isChecked())

    def result_language(self):
        """界面语言：zh / en。"""
        return str(self.cb_lang.currentData() or "zh")

    def result_shortcuts(self):
        return {k: self._edits[k].keySequence().toString() for k in self._edits}

    def result_find_dim(self):
        """查找时非命中线束降低的透明度百分比（0-100）。"""
        return int(self.sp_find_dim.value())

    def result_pin_color(self):
        return color_to_str(QColor(getattr(self.btn_pin_color, "_color", "#000000")))

    def result_pin_connected(self):
        return color_to_str(QColor(getattr(self.btn_pin_conn, "_color", "#000000")))

    def result_icon_margin(self):
        """元件列表点位图标与左边缘的距离（像素）。"""
        return int(self.sp_icon_margin.value())

    def result_tree_indent(self):
        """元件列表层级缩进（像素）。"""
        return int(self.sp_tree_indent.value())

    def result_font_size(self):
        """全局字体大小（pt）。"""
        return int(self.sp_font_size.value())

    def result_welcome_bg(self):
        """起始页背景图片路径（空 = 默认渐变背景）。"""
        return self._welcome_bg

    def result_reset_layout(self):
        """是否需要恢复窗口初始布局（工具栏与面板位置复位）。"""
        return bool(self.chk_reset_layout.isChecked())

    def _welcome_bg_name(self):
        if self._welcome_bg and os.path.exists(self._welcome_bg):
            return os.path.basename(self._welcome_bg)
        return "（默认背景）"

    @staticmethod
    def _spin(value, minv, maxv, suffix=""):
        """创建整数调节控件（线束图默认参数用，步进固定为 1）。"""
        return _ArrowSpin(int(value), int(minv), int(maxv), suffix)

    @staticmethod
    def _spin_mm(value, minv, maxv):
        """毫米调节控件：显示 1 位小数，步进 0.1 mm。"""
        return _ArrowSpin(float(value), float(minv), float(maxv), " mm", decimals=1)

    def _append_wire_color_row(self, text=""):
        """在颜色表格末尾追加一行（文本可为空，随后可直接编辑）。"""
        row = self.tbl_wire_colors.rowCount()
        self.tbl_wire_colors.insertRow(row)
        self.tbl_wire_colors.setItem(row, 0, QTableWidgetItem(str(text or "")))

    def _add_wire_color_row(self):
        """添加一个可编辑的空颜色行并进入编辑状态。"""
        self._append_wire_color_row("")
        row = self.tbl_wire_colors.rowCount() - 1
        item = self.tbl_wire_colors.item(row, 0)
        self.tbl_wire_colors.setCurrentCell(row, 0)
        if item is not None:
            self.tbl_wire_colors.editItem(item)

    def _del_wire_color_row(self):
        """删除当前选中的颜色行。"""
        row = self.tbl_wire_colors.currentRow()
        if row >= 0:
            self.tbl_wire_colors.removeRow(row)

    def result_wire_colors(self):
        """线号标注可选颜色名称（读取表格第 0 列，过滤空值）。"""
        out = []
        for row in range(self.tbl_wire_colors.rowCount()):
            item = self.tbl_wire_colors.item(row, 0)
            text = item.text().strip() if item is not None else ""
            if text:
                out.append(text)
        return out

    def result_harness(self):
        """线束图默认参数（图片/表格尺寸、列数、图片表格距离、图框尺寸）。"""
        return {
            "image_w": harness_config.mm_to_px(self.sp_har_image_w.value()),
            "image_h": harness_config.mm_to_px(self.sp_har_image_h.value()),
            "table_w": harness_config.mm_to_px(self.sp_har_table_w.value()),
            "table_cols": int(self.sp_har_table_cols.value()),
            "pair_limit": harness_config.mm_to_px(self.sp_har_pair.value()),
            "pair_gap": harness_config.mm_to_px(self.sp_har_gap.value()),
            "frame_w": harness_config.mm_to_px(self.sp_har_frame_w.value()),
            "frame_h": harness_config.mm_to_px(self.sp_har_frame_h.value()),
            "grid_on": 1 if self.cb_har_grid.isChecked() else 0,
            "grid_step": int(self.sp_har_grid.value()),
        }

    def result_harness_texts(self):
        """线束图图框内容（标题栏文字）。"""
        return {k: ed.text() for k, ed in self._har_texts.items()}

    def _pick_welcome_bg(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择起始页背景图片", "",
            "图片文件 (*.png *.jpg *.jpeg *.bmp *.gif *.webp);;所有文件 (*.*)")
        if path:
            self._welcome_bg = path
            self.lbl_welcome_bg.setText(self._welcome_bg_name())

    def _clear_welcome_bg(self):
        self._welcome_bg = ""
        self.lbl_welcome_bg.setText(self._welcome_bg_name())

    def _color_button(self, color, title):
        """颜色选择按钮：按钮底色即当前颜色，点击打开取色框。"""
        b = QPushButton()
        b.setFixedSize(100, 26)
        b._title = title
        b.setToolTip(i18n.trf("{title}：点击选择颜色", title=i18n.tr(title)))
        b.clicked.connect(lambda: self._pick_color(b))
        self._set_btn_color(b, color)
        return b

    @staticmethod
    def _set_btn_color(btn, color):
        c = QColor(color)
        if not c.isValid():
            c = QColor("#000000")
        # 色块只显示颜色，不写颜色编号（带透明度时用 rgba 才能正确显示）
        btn._color = color_to_str(c)
        btn.setText("")
        btn.setStyleSheet(
            f"QPushButton{{background:{css_background(c)};"
            f"border:1px solid #888888;border-radius:3px;}}")

    def _pick_color(self, btn):
        cur = QColor(getattr(btn, "_color", "#000000"))
        c = pick_color_alpha(self, color_to_str(cur), i18n.trf(
            "选择{title}", title=i18n.tr(getattr(btn, "_title", "颜色"))))
        if c.isValid():
            self._set_btn_color(btn, c)


class PinSubsetDialog(QDialog):
    """多页面跨页布局：让用户选本实例在当前图纸上显示哪些引脚。"""

    def __init__(self, part, device, scene, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.trf("选择本页显示的引脚 —— {name}",
                                    name=part.get('name')))
        self.resize(480, 500)
        v = QVBoxLayout(self)
        v.addWidget(QLabel(
            "该零部件引脚较多，本页只需要一部分。\n"
            "勾选需要在当前图纸上显示并可连线的引脚；未勾选的在本页隐藏，可在其他图纸上单独放置。"))
        self.listw = QListWidget()
        # 让 device_item 实例化一次拿到全部引脚（不用放进 scene）
        from .canvas import DeviceItem
        it = DeviceItem(part, device, {"uid": "dummy", "x": 0, "y": 0, "tag": "X"}, scene_ref=scene)
        for pid, label in it.pin_subset_options():
            li = QListWidgetItem(f"pin {pid}  —  {label}")
            li.setData(Qt.ItemDataRole.UserRole, pid)
            li.setFlags(li.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            li.setCheckState(Qt.CheckState.Checked)
            self.listw.addItem(li)
        v.addWidget(self.listw, 1)
        row = QHBoxLayout()
        b_all = QPushButton("全选")
        b_all.clicked.connect(lambda: self._all(Qt.CheckState.Checked))
        b_none = QPushButton("取消全部")
        b_none.clicked.connect(lambda: self._all(Qt.CheckState.Unchecked))
        b_inv = QPushButton("反选")
        b_inv.clicked.connect(self._invert)
        row.addWidget(b_all); row.addWidget(b_none); row.addWidget(b_inv); row.addStretch(1)
        v.addLayout(row)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)

    def _all(self, state):
        for i in range(self.listw.count()):
            self.listw.item(i).setCheckState(state)

    def _invert(self):
        for i in range(self.listw.count()):
            it = self.listw.item(i)
            it.setCheckState(Qt.CheckState.Checked
                             if it.checkState() == Qt.CheckState.Unchecked
                             else Qt.CheckState.Unchecked)

    def result_pins(self):
        """返回勾选 pin_id 列表；若全选返回 None（表示不限制）。"""
        all_ids = [self.listw.item(i).data(Qt.ItemDataRole.UserRole)
                   for i in range(self.listw.count())]
        selected = [pid for pid in all_ids
                    for i in range(self.listw.count())
                    if self.listw.item(i).data(Qt.ItemDataRole.UserRole) == pid
                    and self.listw.item(i).checkState() == Qt.CheckState.Checked]
        if len(selected) == len(all_ids):
            return None          # 全选 = 不限制（省存储）
        return selected


class WirePropertiesDialog(QDialog):
    """导线属性：颜色 / 线宽 / 线型 / 线号。"""

    def __init__(self, wire, parent=None, annotate=False, lock_designation=False,
                 known_prefixes=None, default_number=1):
        super().__init__(parent)
        self.wire = wire
        self.annotate = bool(annotate)
        self.lock_designation = bool(lock_designation)
        self.delete_requested = False
        self.cb_prefix = None        # 标注时的前缀下拉（锁定线号时不用）
        self.sp_num = None           # 标注时的序号
        self.lbl_des_preview = None  # 线号预览
        self.setWindowTitle("线号标注" if self.annotate else "导线属性")
        self.setMinimumWidth(320)
        form = QFormLayout(self)

        if not self.annotate:
            # 默认调色板：图形化网格（黑/白 + 红橙黄绿青蓝紫粉），色块不写文字
            grid_basic = QGridLayout()
            grid_basic.setSpacing(4)
            for i, (label, hexv) in enumerate(BASIC_COLORS):
                b = QToolButton()
                b.setFixedSize(26, 26)
                b.setIconSize(QSize(22, 22))
                b.setIcon(_swatch_icon(_display_color(hexv), 22))
                b.setToolTip(label)
                b.clicked.connect(lambda _=False, c=hexv: self._set_color(c))
                grid_basic.addWidget(b, i // PALETTE_COLS, i % PALETTE_COLS)
            form.addRow("颜色", grid_basic)

            # 颜色（取色器按钮 + 预览）
            row_color = QHBoxLayout()
            self.btn_color = QPushButton()
            self.btn_color.setMinimumHeight(22)
            self.btn_color.clicked.connect(self._pick_color)
            self.color_code = QLineEdit(wire.get("color", "#212121"))
            self.color_code.setFixedWidth(80)
            self.color_code.editingFinished.connect(self._sync_preview)
            row_color.addWidget(self.btn_color)
            row_color.addWidget(self.color_code)
            row_color.addStretch(1)
            self._sync_preview()
            form.addRow("颜色", row_color)

            # 线宽
            self.cb_width = QComboBox()
            for w in WIRE_LINE_WIDTHS:
                self.cb_width.addItem(f"{w} px", w)
            cur_wire_w = wire.get("line_width", 1.6)
            # 容错：如果存的不在列表里，先追加
            existing = [self.cb_width.itemData(i) for i in range(self.cb_width.count())]
            if cur_wire_w not in existing:
                self.cb_width.addItem(f"{cur_wire_w} px", cur_wire_w)
            self.cb_width.setCurrentIndex(self.cb_width.findData(cur_wire_w))
            form.addRow("线宽", self.cb_width)

            # 线型
            self.cb_type = QComboBox()
            for key, label in WIRE_LINE_TYPES:
                self.cb_type.addItem(label, key)
            cur_type = wire.get("line_type", "solid")
            existing_keys = [self.cb_type.itemData(i) for i in range(self.cb_type.count())]
            if cur_type not in existing_keys:
                self.cb_type.addItem(cur_type, cur_type)
            self.cb_type.setCurrentIndex(self.cb_type.findData(cur_type))
            form.addRow("线型", self.cb_type)
        else:
            # 标注：颜色只用文字名称（不改导线真实颜色），线径单独记录
            self.cb_annot_color = QComboBox()
            self.cb_annot_color.setEditable(True)
            self.cb_annot_color.addItems(load_wire_color_texts())
            cur_name = str(wire.get("annot_color") or "").strip() or "白色"
            if self.cb_annot_color.findText(cur_name) < 0:
                self.cb_annot_color.addItem(cur_name)
            self.cb_annot_color.setCurrentText(cur_name)
            form.addRow("颜色（文字）", self.cb_annot_color)

            self.cb_annot_width = QComboBox()
            self.cb_annot_width.setEditable(True)
            for w in ANNOT_WIDTHS:
                self.cb_annot_width.addItem(f"{w:g}", w)
            try:
                cur_annot_w = float(wire.get("annot_width") or 0.75)
            except (TypeError, ValueError):
                cur_annot_w = 0.75
            idx = self.cb_annot_width.findData(cur_annot_w)
            if idx < 0:
                self.cb_annot_width.addItem(f"{cur_annot_w:g}", cur_annot_w)
                idx = self.cb_annot_width.count() - 1
            self.cb_annot_width.setCurrentIndex(idx)
            form.addRow("线径 (mm²)", self.cb_annot_width)

        # 线号/线名
        self.ed_design = QLineEdit(wire.get("wire_designation", ""))
        self.ed_design.setPlaceholderText("可选，如 W1 / L(+) / M1")
        if self.annotate and not self.lock_designation:
            # 手动标注：线号 = 前缀 + 序号，避免手输重复或错号
            des0 = str(wire.get("wire_designation") or "").strip()
            m = re.match(r"^(.+?)(\d+)$", des0)
            prefixes = sorted({str(p).strip() for p in (known_prefixes or [])
                               if str(p).strip()})
            self.cb_prefix = QComboBox()
            self.cb_prefix.setEditable(True)
            self.cb_prefix.addItems(prefixes)
            cur_prefix = m.group(1) if m else "W"
            if self.cb_prefix.findText(cur_prefix) < 0:
                self.cb_prefix.addItem(cur_prefix)
            self.cb_prefix.setCurrentText(cur_prefix)
            self.sp_num = QSpinBox()
            self.sp_num.setRange(1, 99999)
            try:
                num = int(m.group(2)) if m else int(default_number or 1)
            except (TypeError, ValueError):
                num = 1
            self.sp_num.setValue(max(1, num))
            self.lbl_des_preview = QLabel()
            row_des = QHBoxLayout()
            row_des.addWidget(self.cb_prefix)
            row_des.addWidget(self.sp_num)
            row_des.addWidget(self.lbl_des_preview)
            row_des.addStretch(1)
            form.addRow("线号 / 线名", row_des)
            self.cb_prefix.currentTextChanged.connect(self._update_des_preview)
            self.sp_num.valueChanged.connect(self._update_des_preview)
            self._update_des_preview()
        else:
            form.addRow("线号 / 线名", self.ed_design)
        if self.lock_designation:
            # 同一线束已有线号：线号整束共用，此处只允许改线径/颜色
            self.ed_design.setReadOnly(True)
            self.ed_design.setToolTip("同一条线已有线号，整束共用；此处只能修改线径/颜色")
            des = str(wire.get("wire_designation") or "").strip()
            hint = QLabel(i18n.trf(
                "该线束已有线号：{des}（不可修改线号，可单独修改线径）", des=des))
            hint.setWordWrap(True)
            form.addRow(hint)

        if self.annotate:
            self.btn_delete = QPushButton("删除该标注")
            self.btn_delete.setToolTip("清除该处线标的线号、颜色与线径标注")
            self.btn_delete.clicked.connect(self._mark_delete)
            form.addRow(self.btn_delete)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def _mark_delete(self):
        """点击“删除该标注”：标记删除意图并立即关闭对话框。"""
        self.delete_requested = True
        self.accept()

    def _update_des_preview(self):
        """前缀或序号变化时刷新线号预览。"""
        if self.lbl_des_preview is None:
            return
        self.lbl_des_preview.setText(
            i18n.trf("预览：{des}", des=self.designation_text()))

    def designation_text(self):
        """当前设置的线号：标注模式用“前缀 + 序号”，其余用文本输入框。"""
        if self.annotate and not self.lock_designation and self.cb_prefix is not None:
            prefix = self.cb_prefix.currentText().strip()
            return f"{prefix}{self.sp_num.value()}"
        return self.ed_design.text().strip()

    def _set_color(self, hexv):
        self.color_code.setText(hexv)
        self._sync_preview()

    def _pick_color(self):
        cur = self.color_code.text().strip() or "#212121"
        initial = QColor(cur)
        if not initial.isValid():
            initial = QColor("#212121")
        c = pick_color_alpha(self, color_to_str(initial), "选择导线颜色")
        if c.isValid():
            self.color_code.setText(color_to_str(c))
            self._sync_preview()

    def _sync_preview(self):
        cur = self.color_code.text().strip()
        c = QColor(cur)
        if c.isValid():
            self.btn_color.setStyleSheet(
                f"background-color: {css_background(c)}; color: white; border: 1px solid #888;"
            )
            self.btn_color.setText(cur)
        else:
            self.btn_color.setStyleSheet("")
            self.btn_color.setText("选择颜色")

    def apply_to(self, wire):
        """把对话框结果写回 wire dict。"""
        if self.annotate:
            wire["wire_designation"] = self.designation_text()
            cname = self.cb_annot_color.currentText().strip()
            if cname:
                wire["annot_color"] = cname
                add_wire_color_text(cname)
            try:
                wire["annot_width"] = float(self.cb_annot_width.currentText().strip())
            except (TypeError, ValueError):
                wire["annot_width"] = 0.75
            return wire
        c = QColor(self.color_code.text().strip())
        wire["color"] = c.name() if c.isValid() else WIRE_DEFAULTS["color"]
        wire["line_width"] = float(self.cb_width.currentData() or WIRE_DEFAULTS["line_width"])
        wire["line_type"] = self.cb_type.currentData() or WIRE_DEFAULTS["line_type"]
        wire["wire_designation"] = self.ed_design.text().strip()
        return wire


class AutoAnnotateDialog(QDialog):
    """自动线号标注：选择标注范围与线号前缀（前缀 + 数字序号）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("自动线号标注")
        self.setMinimumWidth(320)
        form = QFormLayout(self)
        self.cb_scope = QComboBox()
        self.cb_scope.addItem("当前页面", "page")
        self.cb_scope.addItem("当前柜子全部图纸", "cabinet")
        form.addRow("标注范围", self.cb_scope)
        self.ed_prefix = QLineEdit("W")
        self.ed_prefix.setMaxLength(8)
        self.ed_prefix.setPlaceholderText("前缀 + 数字，如 W12 / A3")
        form.addRow("线号前缀", self.ed_prefix)
        form.addRow(QLabel("按线束自动编号：已有同前缀线号按现有编号重排为连续序号；\n"
                           "未标注线束接在其后继续编号。"))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def scope(self):
        return self.cb_scope.currentData() or "page"

    def prefix(self):
        return self.ed_prefix.text().strip() or "W"


class TerminalPlaceDialog(QDialog):
    """端子排 / 电控柜端子放置：选择要放置的零部件。"""

    def __init__(self, parts, default_id=None, parent=None, title="端子排放置",
                 label="端子排", unit="个端子", hint=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(360)
        form = QFormLayout(self)
        self.cb_part = QComboBox()
        for p in parts or []:
            self.cb_part.addItem(
                f"{p.get('name') or label}（{int(p.get('count') or 0)} {unit}）",
                p.get("id"))
        if default_id is not None and self.cb_part.findData(default_id) >= 0:
            self.cb_part.setCurrentIndex(self.cb_part.findData(default_id))
        form.addRow(label, self.cb_part)
        form.addRow(QLabel(hint or ("按端子序号从大到小依次放置未使用的端子点位；\n"
                                    "每次点击图纸放置一个点位，Esc 退出放置模式。")))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def part_id(self):
        return self.cb_part.currentData()


class CrossRefDialog(QDialog):
    """跨接点命名：可从已有跨接点 / 跨接块点位中选择，也可手动输入新名称。"""

    def __init__(self, current="", known=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("跨接点")
        self.setMinimumWidth(380)
        form = QFormLayout(self)
        self.cb_name = QComboBox()
        self.cb_name.setEditable(True)
        self.cb_name.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        items = [str(n) for n in (known or []) if n]
        if current and str(current) not in items:
            items.insert(0, str(current))
        self.cb_name.addItems(items)
        self.cb_name.setCurrentText(str(current or ""))
        # 跨接名称区分大小写：自动补全不能把 ABC 匹配成 abc
        if self.cb_name.completer() is not None:
            self.cb_name.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseSensitive)
        self.cb_name.lineEdit().setPlaceholderText(
            "输入或选择跨接名称（同名跨接点自动跨页连通）")
        form.addRow("跨接名称:", self.cb_name)
        form.addRow(QLabel("可直接手动输入；也可选择已有跨接点。\n"
                           "跨接块点位名称为“跨接块名称.点名”，选中即与该点连通。\n"
                           "留空 = 取消该跨接点。"))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def result_name(self):
        return self.cb_name.currentText().strip()


class _BlockLabelText(QGraphicsTextItem):
    """跨接块文字位置编辑器中的可拖动标签（吸附 5px 网格，双击恢复默认）。"""

    STEP = 5.0

    def __init__(self, key, text):
        super().__init__(text)
        self.key = key
        self._center = QPointF(0.0, 0.0)
        self._half = QPointF(0.0, 0.0)
        self.offset = [0.0, 0.0]
        f = QFont()
        f.setPointSizeF(6.5)
        self.setFont(f)
        self.setDefaultTextColor(QColor("#d84315"))
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setToolTip(i18n.trf("{key}：拖动调整位置；双击恢复默认", key=key))

    def set_home(self, center, offset=None):
        """设置默认中心点与当前偏移（相对默认位置的 dx/dy）。"""
        off = [0.0, 0.0] if not offset else [float(offset[0]), float(offset[1])]
        self._center = QPointF(center)
        self._half = QPointF(self.boundingRect().width() / 2.0,
                             self.boundingRect().height() / 2.0)
        self.offset = off
        self.setPos(self._center + QPointF(off[0], off[1]) - self._half)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange:
            d = value + self._half - self._center
            d = QPointF(round(d.x() / self.STEP) * self.STEP,
                        round(d.y() / self.STEP) * self.STEP)
            self.offset = [d.x(), d.y()]
            return self._center - self._half + d
        return super().itemChange(change, value)

    def mouseDoubleClickEvent(self, event):
        self.set_home(self._center, [0.0, 0.0])
        event.accept()


class CrossBlockLabelDialog(QDialog):
    """跨接块文字位置图形化编辑器：拖动 P1..Pn 文字即可调整位置。"""

    def __init__(self, name="", points=2, w=100.0, h=60.0, spacing=40.0,
                 pin_refs=None, label_offsets=None, parent=None,
                 spec_text=None, hidden_labels=None):
        super().__init__(parent)
        self.setWindowTitle("调整跨接块文字位置")
        self.resize(700, 480)
        default_spec = i18n.trf("{n} 点 · 间距{spacing:.0f}",
                                n=max(1, int(points)), spacing=float(spacing))
        self._element = {
            "type": "cross_block", "uid": "preview", "name": str(name or "跨接块"),
            "points": max(1, int(points)), "w": float(w), "h": float(h),
            "spacing": float(spacing), "pin_refs": dict(pin_refs or {}),
            "spec_text": default_spec if spec_text is None else str(spec_text)}
        hidden = set(str(k) for k in (hidden_labels or []))
        v = QVBoxLayout(self)
        v.addWidget(QLabel("拖动全部文字调整位置（吸附 5px 网格）；双击文字恢复默认位置。"))
        self._block = CrossBlockItem(self._element)
        self._block._hide_labels = True    # 隐藏内置文字，只显示可拖动的标签
        self._block._hide_all_text = True  # 名称 / 说明 / 点位文字全部由句柄呈现
        self._scene = QGraphicsScene(self)
        self._scene.addItem(self._block)
        self._view = QGraphicsView(self._scene)
        self._view.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._view.setBackgroundBrush(QBrush(QColor("#fafafa")))
        self._view.setMinimumHeight(300)
        v.addWidget(self._view, 1)
        offs = label_offsets if isinstance(label_offsets, dict) else {}
        self._handles = []
        items = [("name", self._block.block_name, self._block.name_rect())]
        if self._element.get("spec_text"):
            items.append(("spec", self._element.get("spec_text"),
                          self._block.spec_rect()))
        for i in range(self._element["points"]):
            key = f"P{i + 1}"
            if key in hidden:
                continue
            items.append((key, self._block.label_text(i), self._block.label_rect(i)))
        for key, text, rect in items:
            hd = _BlockLabelText(key, text)
            hd.setParentItem(self._block)
            hd.set_home(rect.center(), offs.get(key))
            self._handles.append(hd)
        self._scene.setSceneRect(self._block.boundingRect().adjusted(-60, -60, 60, 80))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        b_reset = QPushButton("恢复默认")
        b_reset.clicked.connect(self._reset)
        btns.addButton(b_reset, QDialogButtonBox.ButtonRole.ResetRole)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)
        QTimer.singleShot(0, self._fit)

    def _fit(self):
        self._view.fitInView(self._scene.sceneRect(),
                             Qt.AspectRatioMode.KeepAspectRatio)

    def _reset(self):
        for hd in self._handles:
            hd.set_home(hd._center, [0.0, 0.0])
        self._view.viewport().update()

    def result_offsets(self):
        """返回 {P键: [dx, dy]}（仅保留非零偏移）。"""
        out = {}
        for hd in self._handles:
            dx, dy = hd.offset
            if abs(dx) >= 0.5 or abs(dy) >= 0.5:
                out[hd.key] = [round(dx, 1), round(dy, 1)]
        return out


class CrossBlockDialog(QDialog):
    """跨接块编辑：名称、点位数、尺寸、点距、背景颜色与每点跨接名称。

    - 不同图纸同名跨接块的对应序号点位（P1↔P1）自动连通；
    - 某个点填写了跨接名称后，该点按名称与所有同名跨接点/点位跨页连通。
    """

    def __init__(self, name="", points=2, w=100.0, h=60.0, spacing=40.0, pin_refs=None,
                 bg_color="", known_names=None, label_offsets=None, parent=None,
                 show_name=True, spec_text=None, pin_radius=3.5, pin_color="",
                 pin_connected="", hidden_labels=None):
        super().__init__(parent)
        self.setWindowTitle("编辑跨接块")
        self.setMinimumWidth(440)
        pin_refs = pin_refs or {}
        self._known_names = [str(n) for n in (known_names or []) if n]
        self._bg = str(bg_color or "")
        self._pin_color = str(pin_color or "")
        self._pin_connected = str(pin_connected or "")
        self._hidden = set(str(k) for k in (hidden_labels or []))
        self._label_offsets = {
            str(k): [float(v[0]), float(v[1])]
            for k, v in (label_offsets or {}).items()
            if isinstance(v, (list, tuple)) and len(v) >= 2}
        form = QFormLayout(self)
        self.ed_name = QLineEdit(name)
        self.ed_name.setPlaceholderText("如：X1（不同图纸同名跨接块互相连通）")
        self.ck_name = QCheckBox("在图中显示块名称")
        self.ck_name.setChecked(bool(show_name))
        self.sp_points = QSpinBox()
        self.sp_points.setRange(1, 24)
        self.sp_points.setValue(max(1, int(points)))
        self.sp_points.setSuffix(" 个")
        self.sp_w = QDoubleSpinBox()
        self.sp_w.setRange(60.0, 2000.0)
        self.sp_w.setDecimals(0)
        self.sp_w.setSuffix(" px")
        self.sp_w.setValue(float(w))
        self.sp_h = QDoubleSpinBox()
        self.sp_h.setRange(30.0, 2000.0)
        self.sp_h.setDecimals(0)
        self.sp_h.setSuffix(" px")
        self.sp_h.setValue(float(h))
        self.sp_spacing = QDoubleSpinBox()
        self.sp_spacing.setRange(10.0, 400.0)
        self.sp_spacing.setDecimals(0)
        self.sp_spacing.setSuffix(" px")
        self.sp_spacing.setValue(float(spacing))
        # 说明文字（可编辑、可删除）
        default_spec = i18n.trf("{n} 点 · 间距{spacing:.0f}",
                                n=max(1, int(points)), spacing=float(spacing))
        self.ck_spec = QCheckBox("显示说明文字")
        self.ck_spec.setChecked(spec_text is None or bool(str(spec_text)))
        self.ed_spec = QLineEdit(str(spec_text) if spec_text is not None else default_spec)
        self.ed_spec.setPlaceholderText("留空则隐藏说明文字")
        self.ck_spec.toggled.connect(self.ed_spec.setEnabled)
        self.ed_spec.setEnabled(self.ck_spec.isChecked())
        # 点位大小 / 连接前后颜色
        self.sp_pin_size = QDoubleSpinBox()
        self.sp_pin_size.setRange(1.5, 12.0)
        self.sp_pin_size.setDecimals(1)
        self.sp_pin_size.setSingleStep(0.5)
        self.sp_pin_size.setSuffix(" px")
        self.sp_pin_size.setValue(float(pin_radius or 3.5))
        self.btn_pin_color = QPushButton()
        self.btn_pin_color.setToolTip("跨接点未连接时的颜色（留默认则跟随“设置”）")
        self.btn_pin_color.clicked.connect(lambda: self._pick_pin_color(False))
        self.btn_pin_conn = QPushButton()
        self.btn_pin_conn.setToolTip("跨接点已连接时的颜色（留默认则跟随“设置”）")
        self.btn_pin_conn.clicked.connect(lambda: self._pick_pin_color(True))
        self._sync_pin_color_buttons()
        self.btn_bg = QPushButton()
        self.btn_bg.setToolTip("修改跨接块的背景颜色（默认半透明紫）")
        self.btn_bg.clicked.connect(self._pick_bg)
        self._sync_bg_btn()
        form.addRow("跨接块名称:", self.ed_name)
        form.addRow("", self.ck_name)
        form.addRow("跨接点位数:", self.sp_points)
        form.addRow("宽度:", self.sp_w)
        form.addRow("高度:", self.sp_h)
        form.addRow("点位间距:", self.sp_spacing)
        form.addRow("点位大小:", self.sp_pin_size)
        form.addRow("点位颜色（未连接）:", self.btn_pin_color)
        form.addRow("点位颜色（已连接）:", self.btn_pin_conn)
        form.addRow("背景颜色:", self.btn_bg)
        form.addRow("", self.ck_spec)
        form.addRow("说明文字:", self.ed_spec)
        # 文字位置图形化编辑（拖动 P1..Pn 标注的位置）
        self.btn_labels = QPushButton()
        self.btn_labels.setToolTip("图形化拖动 P1..Pn 文字位置")
        self.btn_labels.clicked.connect(self._edit_label_positions)
        self._sync_label_btn()
        form.addRow("文字位置:", self.btn_labels)
        # 每点跨接名称（随点位数动态增减；可从已有跨接点中选择或直接输入）
        self.lbl_pins = QLabel("每点跨接名称（留空 = 按序号对应同名块）：")
        form.addRow(self.lbl_pins)
        self.pin_rows = QWidget()
        self.pin_layout = QGridLayout(self.pin_rows)
        self.pin_layout.setContentsMargins(0, 0, 0, 0)
        self._pin_edits = []
        self.sp_points.valueChanged.connect(self._rebuild_pin_rows)
        self._rebuild_pin_rows(pin_refs)
        form.addRow(self.pin_rows)
        form.addRow(QLabel("说明：同名跨接块按 P1↔P1、P2↔P2 对应连通；"
                           "某点填写名称后改按名称跨页连通（与跨接点相同）。"))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def _pick_bg(self):
        c = pick_color_grid(self, self._bg or "#ffffff", "跨接块背景颜色")
        if c:
            self._bg = c
            self._sync_bg_btn()

    def _pick_pin_color(self, connected):
        cur = self._pin_connected if connected else self._pin_color
        default = "#2e7d32" if connected else "#d32f2f"
        c = pick_color_grid(self, cur or default,
                            "跨接点已连接颜色" if connected else "跨接点未连接颜色")
        if c:
            if connected:
                self._pin_connected = c
            else:
                self._pin_color = c
            self._sync_pin_color_buttons()

    def _sync_pin_color_buttons(self):
        """两个点位颜色按钮：未设置时显示“默认（跟随设置）”。"""
        for btn, val, txt in ((self.btn_pin_color, self._pin_color, "默认（跟随设置）"),
                              (self.btn_pin_conn, self._pin_connected, "默认（跟随设置）")):
            if val:
                btn.setText(val)
                btn.setStyleSheet(
                    f"QPushButton{{background:{css_background(QColor(val))};"
                    f"border:1px solid #555;border-radius:3px;padding:3px 10px;}}")
            else:
                btn.setText(txt)
                btn.setStyleSheet("")

    def _sync_label_btn(self):
        n = len(self._label_offsets)
        self.btn_labels.setText(
            i18n.trf("编辑文字位置…（已自定义 {n} 个）", n=n) if n
            else i18n.tr("编辑文字位置…"))

    def _edit_label_positions(self):
        """打开文字位置图形化编辑器（拖动 P1..Pn 标注）。"""
        dlg = CrossBlockLabelDialog(
            self.ed_name.text().strip() or "跨接块", self.sp_points.value(),
            self.sp_w.value(), self.sp_h.value(), self.sp_spacing.value(),
            self._collect_pin_refs(), self._label_offsets, self,
            spec_text=(self.ed_spec.text().strip() if self.ck_spec.isChecked() else ""),
            hidden_labels=self._collect_hidden())
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._label_offsets = dlg.result_offsets()
            self._sync_label_btn()

    def _sync_bg_btn(self):
        if self._bg:
            self.btn_bg.setText(self._bg)
            self.btn_bg.setStyleSheet(
                f"QPushButton{{background:{css_background(QColor(self._bg))};"
                f"border:1px solid #555;border-radius:3px;padding:3px 10px;}}")
        else:
            self.btn_bg.setText("默认（半透明紫）")
            self.btn_bg.setStyleSheet("")

    def _rebuild_pin_rows(self, pin_refs=None):
        """按当前点位数重建每点名称输入行（可编辑下拉 + 是否在图中显示）。"""
        pin_refs = pin_refs if isinstance(pin_refs, dict) else self._collect_pin_refs()
        hidden = self._hidden if not self._pin_edits else set(self._collect_hidden())
        # 清空旧行
        self._pin_edits = []
        while self.pin_layout.count():
            it = self.pin_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        for i in range(self.sp_points.value()):
            key = f"P{i + 1}"
            ed = QComboBox()
            ed.setEditable(True)
            ed.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            ed.addItems(self._known_names)
            ed.setCurrentText(str(pin_refs.get(key) or ""))
            # 跨接名称区分大小写（大写/小写是不同网络）
            if ed.completer() is not None:
                ed.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseSensitive)
            ed.lineEdit().setPlaceholderText(i18n.trf(
                "{key}（留空按序号对应；可选已有跨接点）", key=key))
            ck = QCheckBox("显示")
            ck.setChecked(key not in hidden)
            self.pin_layout.addWidget(QLabel(key), i, 0)
            self.pin_layout.addWidget(ed, i, 1)
            self.pin_layout.addWidget(ck, i, 2)
            self._pin_edits.append((key, ed, ck))
        self.pin_rows.updateGeometry()

    def _collect_pin_refs(self):
        refs = {}
        for key, ed, _ck in getattr(self, "_pin_edits", []):
            text = ed.currentText().strip()
            if text:
                refs[key] = text
        return refs

    def _collect_hidden(self):
        return [key for key, _ed, ck in getattr(self, "_pin_edits", [])
                if not ck.isChecked()]

    def result_values(self):
        """返回跨接块全部可编辑属性元组。"""
        name = self.ed_name.text().strip() or "跨接块"
        # 宽度不小于容纳全部点位所需的最小宽度
        min_w = CrossBlockItem.MARGIN * 2 + (self.sp_points.value() - 1) * self.sp_spacing.value()
        w = max(self.sp_w.value(), min_w)
        spec = self.ed_spec.text().strip() if self.ck_spec.isChecked() else ""
        return (name, self.sp_points.value(), w, self.sp_h.value(),
                self.sp_spacing.value(), self._collect_pin_refs(), self._bg,
                dict(self._label_offsets) or None,
                {"show_name": bool(self.ck_name.isChecked()),
                 "spec_text": spec,
                 "pin_radius": float(self.sp_pin_size.value()),
                 "pin_color": self._pin_color or None,
                 "pin_color_connected": self._pin_connected or None,
                 "hide_point_labels": self._collect_hidden() or None})


class TextNoteDialog(QDialog):
    """文字备注编辑：内容 / 字体 / 字号 / 颜色 / 旋转。"""

    def __init__(self, text="", font="", size=10.0, color="#212121", rotation=0.0,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("文字备注")
        self.setMinimumWidth(360)
        self._color = str(color or "#212121")
        form = QFormLayout(self)
        self.ed_text = QPlainTextEdit(str(text or ""))
        self.ed_text.setPlaceholderText("输入图纸备注内容（支持多行；留空则删除该备注）")
        self.ed_text.setMinimumHeight(90)
        self.cb_font = QFontComboBox()
        if font:
            self.cb_font.setCurrentFont(QFont(str(font)))
        self.sp_size = QDoubleSpinBox()
        self.sp_size.setRange(4.0, 120.0)
        self.sp_size.setDecimals(1)
        self.sp_size.setSuffix(" pt")
        self.sp_size.setValue(float(size or 10.0))
        self.btn_color = QPushButton()
        self.btn_color.setFixedWidth(90)
        self.btn_color.clicked.connect(self._pick_color)
        self._sync_color_btn()
        self.sp_rotation = QSpinBox()
        self.sp_rotation.setRange(0, 359)
        self.sp_rotation.setSuffix(" °")
        self.sp_rotation.setValue(int(round(float(rotation or 0))) % 360)
        form.addRow("内容:", self.ed_text)
        form.addRow("字体:", self.cb_font)
        form.addRow("字号:", self.sp_size)
        form.addRow("颜色:", self.btn_color)
        form.addRow("旋转:", self.sp_rotation)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def _pick_color(self):
        c = pick_color_alpha(self, color_to_str(QColor(self._color)), "文字颜色")
        if c.isValid():
            self._color = color_to_str(c)
            self._sync_color_btn()

    def _sync_color_btn(self):
        """颜色按钮显示纯色块（不写颜色编号）。"""
        self.btn_color.setText("")
        self.btn_color.setToolTip("点击选择文字颜色（支持透明度）")
        self.btn_color.setStyleSheet(
            f"QPushButton{{background:{css_background(QColor(self._color))};"
            "border:1px solid #616161;border-radius:3px;padding:0;}}")

    def result_values(self):
        """返回 (text, font, color, size, rotation)。"""
        return (self.ed_text.toPlainText().strip(),
                self.cb_font.currentFont().family(),
                self._color, self.sp_size.value(),
                float(self.sp_rotation.value()))


class WireNavTree(QTreeWidget):
    """左上“线束导航”：按线号前缀分组列出全部已标注线号，双击定位到导线。"""

    wire_activated = Signal(str)     # 双击子节点：线号

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setExpandsOnDoubleClick(False)
        self.itemDoubleClicked.connect(self._on_dbl)
        self.rebuild({})

    @staticmethod
    def _sort_key(des):
        """有线号数字时按数字升序，其余按文本。"""
        m = re.match(r"^(.+?)(\d+)$", str(des))
        if m:
            return (0, int(m.group(2)), str(des))
        return (1, 0, str(des))

    def rebuild(self, index):
        """index 形如 {线号: {"count": 导线根数, "pages": [页面名, ...]}}。"""
        self.clear()
        index = index or {}
        if not index:
            hint = QTreeWidgetItem([i18n.tr("暂无已标注的线号")])
            hint.setForeground(0, QBrush(QColor("#78909c")))
            self.addTopLevelItem(hint)
            return
        groups = {}
        for des, info in index.items():
            m = re.match(r"^(.+?)(\d+)$", str(des))
            prefix = m.group(1) if m else i18n.tr("其它")
            groups.setdefault(prefix, []).append((des, info or {}))
        for prefix in sorted(groups):
            rows = groups[prefix]
            rows.sort(key=lambda x: self._sort_key(x[0]))
            folder = QTreeWidgetItem([i18n.trf("{prefix}（{n}）", prefix=prefix, n=len(rows))])
            f = folder.font(0)
            f.setBold(True)
            folder.setFont(0, f)
            for des, info in rows:
                count = int(info.get("count") or 0)
                pages = info.get("pages") or []
                child = QTreeWidgetItem([i18n.trf("{des}    {count} 根 / {pages} 页",
                                                  des=des, count=count, pages=len(pages))])
                child.setData(0, Qt.ItemDataRole.UserRole, str(des))
                folder.addChild(child)
            folder.setExpanded(True)
            self.addTopLevelItem(folder)

    def _on_dbl(self, item, col):
        """双击线号子节点 → 通知主窗口定位；文件夹节点不响应。"""
        if item is None:
            return
        des = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(des, str) and des:
            self.wire_activated.emit(des)


class PageTree(QTreeWidget):
    """左上图纸导航：每个柜子一个图纸文件夹，文件夹内自动带"零部件说明"子文件夹与页面。"""

    page_selected = Signal(int)
    cabinet_requested = Signal()     # 右键柜子文件夹 → 打开柜子管理
    cross_ref_jump = Signal(int, str, str)   # 双击跨接点 → (page_id, name, wire_uid)
    cross_block_jump = Signal(int, str)      # 双击跨接块 → (page_id, name)
    cover_selected = Signal()                # 选中顶部“封面”节点
    cover_edit_requested = Signal()          # 右键 / 双击“封面” → 编辑项目信息

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.current_page_id = None
        self._loading = False
        self._cover_item = None       # 顶部“封面”节点（只存在于图纸导航）
        self.show_extras = True       # False：只显示页面导航（查找窗口用）
        self._cross_entries = []      # 跨接点汇总 [{name, page_id, page_name, wire_uid}]
        self._cross_blocks = []       # 跨接块汇总 [{name, page_id, page_name, uid, points}]
        self._find_page_ids = set()   # 查找命中的页面（导航节点显示为绿色）
        self._last_cross_sel = None   # 最近跳转的跨接点 (page_id, name, wire_uid)
        self._last_block_sel = None   # 最近跳转的跨接块 (page_id, name)
        self.setHeaderLabels([i18n.tr("图纸导航")])
        # 双击只用于定位（跨接点跳转），不再折叠/展开节点
        self.setExpandsOnDoubleClick(False)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.itemSelectionChanged.connect(self._on_sel)
        self.itemDoubleClicked.connect(self._on_dbl)
        self.reload()

    def set_db(self, db):
        self.db = db
        self.current_page_id = None
        self._find_page_ids = set()
        self.reload()

    def reload(self, select_page=None):
        self._loading = True
        self.clear()
        self._cover_item = None
        target = select_page if select_page is not None else self.current_page_id
        # 顶部固定“封面”节点：显示项目主要信息（绘制/审核人员、日期等）
        if self.show_extras:
            cover = QTreeWidgetItem([i18n.tr("封面")])
            cover.setData(0, Qt.ItemDataRole.UserRole, {"type": "cover"})
            f = cover.font(0)
            f.setBold(True)
            cover.setFont(0, f)
            cover.setToolTip(0, i18n.tr("项目封面：双击可编辑项目名称 / 图号 / 绘制人员 / 审核人员"))
            self.addTopLevelItem(cover)
            self._cover_item = cover
        # 只显示图纸文件夹：零部件文件夹（kind='part'）与“零部件说明”不进入图纸导航
        folders = [f for f in self.db.list_folders()
                   if f.get("kind") not in ("part", "parts_doc")]
        children = {}
        for f in folders:
            children.setdefault(f.get("parent_id"), []).append(f)
        for f in children.get(None, []):
            self.addTopLevelItem(self._folder_item(f, children, target))
        orphans = self.db.list_pages_in(None)
        if orphans:
            root = QTreeWidgetItem([i18n.tr("未分类")])
            root.setData(0, Qt.ItemDataRole.UserRole, {"type": "folder", "id": None,
                                                      "kind": "page"})
            self.addTopLevelItem(root)
            for p in orphans:
                root.addChild(self._page_item(p, target))
        self._rebuild_cross_refs()
        self._apply_find_pages()
        self.expandAll()
        self._loading = False
        want = self._find_page_item(target)
        if want is not None:
            # 目标页存在：静默选中（不能再触发 page_selected，否则会递归切页）
            self._loading = True
            self.setCurrentItem(want)
            self.current_page_id = target
            self._loading = False
        elif self.topLevelItemCount():
            for i in range(self.topLevelItemCount()):
                got = self._first_page_item(self.topLevelItem(i))
                if got:
                    self.setCurrentItem(got)
                    break

    def _folder_item(self, folder, children, target):
        text = folder["name"]
        item = QTreeWidgetItem([text])
        item.setData(0, Qt.ItemDataRole.UserRole,
                     {"type": "folder", "id": folder["id"], "kind": folder.get("kind")})
        if folder.get("kind") in ("cabinet", "parts_doc"):
            f = item.font(0)
            f.setBold(True)
            item.setFont(0, f)
        for p in self.db.list_pages_in(folder["id"]):
            item.addChild(self._page_item(p, target))
        for sub in children.get(folder["id"], []):
            item.addChild(self._folder_item(sub, children, target))
        return item

    def _page_item(self, page, target=None):
        """创建页面节点。选中的处理统一放在 reload() 末尾：
        此时节点还没挂到树上，setCurrentItem 会被 Qt 忽略。"""
        item = QTreeWidgetItem([page["name"]])
        item.setData(0, Qt.ItemDataRole.UserRole, {"type": "page", "id": page["id"]})
        return item

    def _find_page_item(self, page_id, parent=None):
        """按页面 id 找到树中的节点（递归，找不到返回 None）。"""
        if page_id is None:
            return None
        if parent is None:
            for i in range(self.topLevelItemCount()):
                got = self._find_page_item(page_id, self.topLevelItem(i))
                if got is not None:
                    return got
            return None
        d = parent.data(0, Qt.ItemDataRole.UserRole)
        if d and d.get("type") == "page" and d.get("id") == page_id:
            return parent
        for i in range(parent.childCount()):
            got = self._find_page_item(page_id, parent.child(i))
            if got is not None:
                return got
        return None

    def _first_page_item(self, item):
        for i in range(item.childCount()):
            ch = item.child(i)
            d = ch.data(0, Qt.ItemDataRole.UserRole)
            if d and d["type"] == "page":
                return ch
            got = self._first_page_item(ch)
            if got:
                return got
        return None

    def _on_sel(self):
        if self._loading:
            return
        item = self.currentItem()
        if item is None:
            return
        d = item.data(0, Qt.ItemDataRole.UserRole)
        if d and d["type"] == "cover":
            self.cover_selected.emit()
            return
        if d and d["type"] == "page":
            self.current_page_id = d["id"]
            self.page_selected.emit(d["id"])

    def select_cover(self):
        """选中顶部“封面”节点（不触发切页信号）。"""
        if self._cover_item is None:
            return
        self._loading = True
        self.setCurrentItem(self._cover_item)
        self._loading = False

    def _on_dbl(self, item, col):
        d = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if d and d.get("type") == "cover":
            self.cover_edit_requested.emit()
        elif d and d.get("type") == "crossref":
            self.cross_ref_jump.emit(d["page_id"], d["name"], d["wire_uid"])
        elif d and d.get("type") == "crossblock":
            self.cross_block_jump.emit(d["page_id"], d["name"])

    def set_cross_refs(self, entries):
        """更新跨接点列表（[{name, page_id, page_name, wire_uid}]）并重建节点。"""
        self._cross_entries = list(entries or [])
        self._rebuild_cross_refs()

    def set_cross_blocks(self, entries):
        """更新跨接块列表（[{name, page_id, page_name, uid, points}]）并重建节点。"""
        self._cross_blocks = list(entries or [])
        self._rebuild_cross_blocks()

    def clear_find_results(self):
        """清除查找的绿色页面标记。"""
        self._find_page_ids = set()
        self._apply_find_pages()

    def set_find_pages(self, page_ids):
        """查找命中所在的页面节点显示为绿色（图中有命中的线）。"""
        self._find_page_ids = {pid for pid in (page_ids or []) if pid is not None}
        self._apply_find_pages()

    def _apply_find_pages(self):
        """把命中页面节点染成绿色；未命中的恢复默认颜色。"""
        green = QColor("#2e7d32")

        def walk(item):
            d = item.data(0, Qt.ItemDataRole.UserRole)
            if d and d.get("type") == "page":
                hit = d.get("id") in self._find_page_ids
                if hit:
                    item.setForeground(0, QBrush(green))
                else:
                    # 清除前景色角色 → 恢复主题默认文字颜色
                    item.setData(0, Qt.ItemDataRole.ForegroundRole, None)
                f = item.font(0)
                f.setBold(bool(hit))
                item.setFont(0, f)
            for i in range(item.childCount()):
                walk(item.child(i))

        for i in range(self.topLevelItemCount()):
            walk(self.topLevelItem(i))

    def _rebuild_cross_refs(self):
        """在导航树顶部重建"跨接点"节点：同名分组，子项注明所在页面。"""
        if not self.show_extras:
            return
        # 移除旧节点
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            d = it.data(0, Qt.ItemDataRole.UserRole)
            if d and d.get("type") == "crossroot":
                self.takeTopLevelItem(i)
                break
        groups = {}
        order = []
        for e in self._cross_entries:
            if e["name"] not in groups:
                groups[e["name"]] = []
                order.append(e["name"])
            groups[e["name"]].append(e)
        root = QTreeWidgetItem([i18n.trf("跨接点（{n}组）", n=len(order))])
        root.setData(0, Qt.ItemDataRole.UserRole, {"type": "crossroot"})
        f = root.font(0)
        f.setBold(True)
        root.setFont(0, f)
        for name in order:
            es = groups[name]
            g = QTreeWidgetItem([i18n.trf("⟲{name}（{n}处）", name=name, n=len(es))])
            g.setData(0, Qt.ItemDataRole.UserRole, {"type": "crossgroup", "name": name})
            # 同一页面出现多次时才加 #序号 后缀
            page_counts = {}
            for e in es:
                page_counts[e["page_name"]] = page_counts.get(e["page_name"], 0) + 1
            seen = {}
            for e in es:
                pn = e["page_name"]
                seen[pn] = seen.get(pn, 0) + 1
                label = pn if page_counts[pn] == 1 else f"{pn} #{seen[pn]}"
                ch = QTreeWidgetItem([label])
                ch.setData(0, Qt.ItemDataRole.UserRole,
                           {"type": "crossref", "page_id": e["page_id"],
                            "name": name, "wire_uid": e["wire_uid"]})
                g.addChild(ch)
            g.setExpanded(True)          # 重建后保持分组展开，避免跳转后“缩回”
            root.addChild(g)
        self.addTopLevelItem(root)
        root.setExpanded(True)
        # 重建后恢复之前选中的跨接点节点
        if self._last_cross_sel is not None:
            self._select_cross_ref_item(self._last_cross_sel)

    def _rebuild_cross_blocks(self):
        """在导航树顶部重建"跨接块"节点：同名分组，子项列出各页面的块与跨接点。"""
        if not self.show_extras:
            return
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            d = it.data(0, Qt.ItemDataRole.UserRole)
            if d and d.get("type") == "blockroot":
                self.takeTopLevelItem(i)
                break
        groups = {}
        order = []
        for e in self._cross_blocks:
            if e["name"] not in groups:
                groups[e["name"]] = []
                order.append(e["name"])
            groups[e["name"]].append(e)
        root = QTreeWidgetItem([i18n.trf("跨接块（{n}组）", n=len(order))])
        root.setData(0, Qt.ItemDataRole.UserRole, {"type": "blockroot"})
        f = root.font(0)
        f.setBold(True)
        root.setFont(0, f)
        for name in order:
            es = groups[name]
            n_pts = max(e.get("points", 2) for e in es)
            g = QTreeWidgetItem([i18n.trf("▣{name}（{n}块 · {p}点）",
                                          name=name, n=len(es), p=n_pts)])
            g.setData(0, Qt.ItemDataRole.UserRole, {"type": "blockgroup", "name": name})
            for e in es:
                summary = e.get("summary") or f"P1..P{e.get('points', 2)}"
                ch = QTreeWidgetItem([summary])
                ch.setToolTip(0, e["page_name"])
                ch.setData(0, Qt.ItemDataRole.UserRole,
                           {"type": "crossblock", "page_id": e["page_id"], "name": name})
                g.addChild(ch)
            g.setExpanded(True)
            root.addChild(g)
        self.addTopLevelItem(root)
        root.setExpanded(True)
        if self._last_block_sel is not None:
            self._select_block_item(self._last_block_sel)

    def _select_block_item(self, key):
        """按 (page_id, name) 在树中选中对应跨接块节点。"""
        self._loading = True
        for i in range(self.topLevelItemCount()):
            root = self.topLevelItem(i)
            d = root.data(0, Qt.ItemDataRole.UserRole)
            if not (d and d.get("type") == "blockroot"):
                continue
            for gi in range(root.childCount()):
                g = root.child(gi)
                for ci in range(g.childCount()):
                    ch = g.child(ci)
                    cd = ch.data(0, Qt.ItemDataRole.UserRole)
                    if cd and cd.get("type") == "crossblock" \
                            and (cd["page_id"], cd["name"]) == key:
                        self.setCurrentItem(ch)
                        self.scrollToItem(ch)
                        break
        self._loading = False

    def select_cross_block(self, page_id, name):
        """外部（跳转后）选中跨接块节点并记住，重建时保持。"""
        self._last_block_sel = (page_id, name)
        self._select_block_item(self._last_block_sel)

    def _select_cross_ref_item(self, key):
        """按 (page_id, name, wire_uid) 在树中选中对应跨接点节点。"""
        self._loading = True
        for i in range(self.topLevelItemCount()):
            root = self.topLevelItem(i)
            d = root.data(0, Qt.ItemDataRole.UserRole)
            if not (d and d.get("type") == "crossroot"):
                continue
            for gi in range(root.childCount()):
                g = root.child(gi)
                for ci in range(g.childCount()):
                    ch = g.child(ci)
                    cd = ch.data(0, Qt.ItemDataRole.UserRole)
                    if cd and (cd["page_id"], cd["name"], cd.get("wire_uid")) == key:
                        self.setCurrentItem(ch)
                        self.scrollToItem(ch)
                        break
        self._loading = False

    def select_cross_ref(self, page_id, name, wire_uid):
        """外部（跳转后）选中跨接点节点并记住，重建时保持。"""
        self._last_cross_sel = (page_id, name, wire_uid)
        self._select_cross_ref_item(self._last_cross_sel)

    def first_page_id(self):
        for i in range(self.topLevelItemCount()):
            got = self._first_page_item(self.topLevelItem(i))
            if got:
                return got.data(0, Qt.ItemDataRole.UserRole)["id"]
        return None

    def _menu(self, pos):
        item = self.itemAt(pos)
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        menu = QMenu(self)

        def new_page():
            if data and data["type"] == "folder" and data.get("id") is not None:
                fid = data["id"]
            else:
                folders = [f for f in self.db.list_folders() if f.get("kind") == "cabinet"]
                fid = folders[0]["id"] if folders else None
            if fid is None:
                QMessageBox.information(self, "新建页面", "请先创建柜子（图纸会随柜子自动生成）。")
                return
            n = len(self.db.list_pages_in(fid)) + 1
            name, ok = QInputDialog.getText(
                self, "新建页面", "页面名称:", text=i18n.trf("图纸{n:02d}", n=n))
            if ok and name.strip():
                self.db.create_page(fid, name.strip())
                self.reload()

        if data is None or data["type"] == "folder":
            menu.addAction("新建页面…", new_page)

        if data and data["type"] == "cover":
            menu.addAction("编辑封面信息…", self.cover_edit_requested.emit)
            menu.exec(self.viewport().mapToGlobal(pos))
            return

        if data and data["type"] == "page":
            def rename_page():
                name, ok = QInputDialog.getText(self, "重命名页面", "名称:", text=item.text(0))
                if ok and name.strip():
                    self.db.rename_page(data["id"], name.strip())
                    self.reload(data["id"])
            def del_page():
                r = QMessageBox.question(
                    self, "删除页面", i18n.trf("确定删除页面 “{name}”？",
                                              name=item.text(0)))
                if r == QMessageBox.StandardButton.Yes:
                    self.db.delete_page(data["id"])
                    if self.current_page_id == data["id"]:
                        self.current_page_id = None
                    self.reload()
            menu.addSeparator()
            menu.addAction("重命名页面…", rename_page)
            menu.addAction("删除页面", del_page)
        elif data and data["type"] == "folder":
            if data.get("kind") == "cabinet":
                menu.addSeparator()
                menu.addAction("柜子属性 / 插件 / 定义…", self.cabinet_requested.emit)
            elif data.get("kind") == "page" and data.get("id") is not None:
                def rename_folder():
                    name, ok = QInputDialog.getText(self, "重命名文件夹", "名称:", text=item.text(0))
                    if ok and name.strip():
                        self.db.rename_folder(data["id"], name.strip())
                        self.reload()
                menu.addSeparator()
                menu.addAction("重命名文件夹…", rename_folder)
        menu.exec(self.viewport().mapToGlobal(pos))


class FindWindow(QDialog):
    """查找模式独立窗口：只保留图纸导航 + 图纸（与主窗口共享同一场景）。

    导航中包含命中导线的页面显示为绿色字体，图纸中命中的导线也画成绿色；
    关闭窗口会自动退出查找模式（由主窗口响应 closed 信号）。
    """

    closed = Signal()

    def __init__(self, db, scene, parent=None):
        super().__init__(parent)
        self.setWindowTitle("查找")
        self.setModal(False)
        if parent is not None:
            self.resize(max(720, int(parent.width() * 0.78)),
                        max(520, int(parent.height() * 0.82)))
        else:
            self.resize(1100, 720)
        self.page_tree = PageTree(db)
        self.page_tree.show_extras = False   # 只保留页面导航（不显示跨接点/跨接块汇总）
        self.page_tree.reload()
        self.view = SchematicView(scene)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.page_tree)
        split.addWidget(self.view)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([230, 760])
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)
        act_esc = QAction(self)
        act_esc.setShortcut(QKeySequence("Esc"))
        act_esc.triggered.connect(self.close)
        self.addAction(act_esc)

    def sync_page(self, page_id):
        """主窗口切页后同步左侧导航（保持查找结果与绿色页面标记）。"""
        self.page_tree.reload(page_id)

    def set_find(self, title, page_ids):
        """查找命中：只把页面节点染绿（不再单独列出查找结果）。"""
        self.page_tree.set_find_pages(page_ids)
        self.setWindowTitle(i18n.trf("查找：{title}", title=title))

    def closeEvent(self, event):
        self.closed.emit()
        super().closeEvent(event)


class FrameSettingsDialog(QDialog):
    """图框配置：直接输入图框宽高（mm）、行列数、标题栏尺寸、标题栏信息。"""

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("图框设置")
        self.setMinimumWidth(400)
        cfg = db.get_frame_settings()
        cur_w, cur_h = frame_size_px(cfg)
        form = QFormLayout(self)

        self.sp_w = QDoubleSpinBox()
        self.sp_w.setRange(20.0, 2000.0)
        self.sp_w.setDecimals(1)
        self.sp_w.setSuffix(" mm")
        self.sp_w.setValue(float(cur_w) / 4.0)
        self.sp_h = QDoubleSpinBox()
        self.sp_h.setRange(20.0, 2000.0)
        self.sp_h.setDecimals(1)
        self.sp_h.setSuffix(" mm")
        self.sp_h.setValue(float(cur_h) / 4.0)
        self.sp_cols = QSpinBox()
        self.sp_cols.setRange(1, 24)
        self.sp_cols.setValue(int(cfg["cols"]))
        self.sp_rows = QSpinBox()
        self.sp_rows.setRange(1, 26)
        self.sp_rows.setValue(int(cfg["rows"]))
        # 标题栏（图框右下角）尺寸（毫米）
        self.sp_tb_w = QDoubleSpinBox()
        self.sp_tb_w.setRange(30.0, 600.0)
        self.sp_tb_w.setDecimals(1)
        self.sp_tb_w.setSuffix(" mm")
        self.sp_tb_w.setValue(float(cfg.get("tb_w") or 470) / 4.0)
        self.sp_tb_h = QDoubleSpinBox()
        self.sp_tb_h.setRange(10.0, 400.0)
        self.sp_tb_h.setDecimals(1)
        self.sp_tb_h.setSuffix(" mm")
        self.sp_tb_h.setValue(float(cfg.get("tb_h") or 92) / 4.0)
        self.ed_project = QLineEdit(str(cfg.get("project", "")))
        self.ed_no = QLineEdit(str(cfg.get("drawing_no", "")))
        self.ed_designer = QLineEdit(str(cfg.get("designer", "")))
        self.ed_checker = QLineEdit(str(cfg.get("checker", "")))
        self.ed_date = QLineEdit(str(cfg.get("date", "")))

        form.addRow("图框宽度:", self.sp_w)
        form.addRow("图框高度:", self.sp_h)
        form.addRow("列数:", self.sp_cols)
        form.addRow("行数:", self.sp_rows)
        form.addRow("标题栏宽度:", self.sp_tb_w)
        form.addRow("标题栏高度:", self.sp_tb_h)
        form.addRow("项目名称:", self.ed_project)
        form.addRow("图号:", self.ed_no)
        form.addRow("设计:", self.ed_designer)
        form.addRow("审核:", self.ed_checker)
        form.addRow("日期:", self.ed_date)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def result_cfg(self):
        return {
            "size": "自定义",
            "custom_w": round(self.sp_w.value() * 4.0, 1),
            "custom_h": round(self.sp_h.value() * 4.0, 1),
            "tb_w": round(self.sp_tb_w.value() * 4.0, 1),
            "tb_h": round(self.sp_tb_h.value() * 4.0, 1),
            "cols": self.sp_cols.value(),
            "rows": self.sp_rows.value(),
            "project": self.ed_project.text().strip(),
            "drawing_no": self.ed_no.text().strip(),
            "designer": self.ed_designer.text().strip(),
            "checker": self.ed_checker.text().strip(),
            "date": self.ed_date.text().strip(),
        }


class MainWindow(QMainWindow):
    def __init__(self, demo=False):
        super().__init__()
        self.setWindowIcon(logo_icon())
        self.db = Database()          # 默认内存工程，另存后落盘
        self.current_page_id = None
        self.device_cache = {}
        self.part_cache = {}
        # 端子排放置队列（进入放置模式时构建，退出/切页后清空）
        self._terminal_place_state = None
        # 元件列表中被单击选中（紫色边框）的点位方块
        self._pin_arm_chip = None
        # 拖动元件时合并刷新，避免每移动一像素就重建元件列表
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(120)
        self._refresh_timer.timeout.connect(self.refresh_device_list)

        self.scene = SchematicScene(self, db=self.db)
        self.view = SchematicView(self.scene)
        self.page_tree = PageTree(self.db)
        # 起始页背景图（设置里可自行上传；空 = 使用默认渐变背景）
        self._welcome_bg = str(QSettings().value("ui/welcome_bg", "") or "")
        # 元件列表显示设置（设置窗口可调）：点位图标左侧距离 / 层级缩进
        self._parts_icon_margin = self._int_setting("ui/parts_icon_margin", 10, 0, 60)
        self._parts_indent = self._int_setting("ui/parts_indent", 10, 0, 60)
        # 全局字体大小（设置窗口可调，8-24 pt）
        self._font_size = self._int_setting("ui/font_size", 10, 8, 24)
        self.device_list = _PartsTree()
        self.device_list.left_margin = self._parts_icon_margin
        self.device_list.setIndentation(self._parts_indent)
        self.device_list.setHeaderLabels([i18n.tr("名称"), i18n.tr("零部件名称"),
                                         i18n.tr("型号"), i18n.tr("插头型号"),
                                         i18n.tr("说明")])
        self.device_list.setRootIsDecorated(True)
        self.device_list.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.device_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.device_list.setDragEnabled(True)
        self.device_list.setDragDropMode(QTreeWidget.DragDropMode.DragOnly)
        # Undo / Redo（自实现，轻量）
        self._undo_stack = []
        self._redo_stack = []
        self._max_undo = 50
        # 读档视图：非 None 时画布只读（{'archive': 行数据, 'page_id': 原图纸 id}）
        self._archive_view = None
        # 线束导航脏标记：线号变化后按需重建（页签显示时才刷新）
        self._wire_nav_dirty = False
        # 导线剪贴板：[{"points": [[x,y],...], "props": {...}}]
        self._wire_clipboard = []
        # 程序底色（白色 / 黑色）与快捷键均可通过“设置”修改并持久化
        self._dark = str(QSettings().value("ui/theme", "light")) == "dark"
        self.shortcuts = self._load_shortcuts()

        def _start_drag(_supported):
            item = self.device_list.currentItem()
            if not item:
                return
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if not data:
                return
            if data.get("type") == "part":
                # 零部件本身不允许拖入图纸：只能拖插头 / 端子引脚（点位）
                return
            elif data.get("type") == "connector":
                if data.get("group_only"):
                    return  # 引脚级类别：插头仅分组，需展开后拖单个引脚
                payload = f"conn:{data['part_id']}:{data['connector_id']}"
            elif data.get("type") == "pin":
                # 特殊零部件（控制器/柜子/端子排）：单个引脚点位拖放
                payload = f"pin:{data['part_id']}:{data['connector_id']}:{data['pin_id']}"
            else:
                return
            mime = QMimeData()
            mime.setData(SchematicView._PART_MIME, payload.encode())
            drag = QDrag(self.device_list)
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.CopyAction)

        self.device_list.startDrag = _start_drag

        # 图片素材库：导入的图片随工程保存，可拖入图纸放置
        self.asset_list = QListWidget()
        self.asset_list.setIconSize(QSize(40, 40))
        self.asset_list.setSpacing(2)
        self.asset_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.asset_list.setDragEnabled(True)
        self.asset_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.asset_list.customContextMenuRequested.connect(self._asset_menu)
        self.asset_list.itemDoubleClicked.connect(self._on_asset_double_clicked)

        def _start_asset_drag(_supported):
            item = self.asset_list.currentItem()
            if item is None:
                return
            aid = item.data(Qt.ItemDataRole.UserRole)
            if aid is None:
                return
            mime = QMimeData()
            mime.setData(SchematicView._IMAGE_MIME, str(aid).encode())
            drag = QDrag(self.asset_list)
            drag.setMimeData(mime)
            ic = item.icon()
            if not ic.isNull():
                drag.setPixmap(ic.pixmap(40, 40))
            drag.exec(Qt.DropAction.CopyAction)

        self.asset_list.startDrag = _start_asset_drag
        asset_bar = QHBoxLayout()
        asset_bar.setContentsMargins(4, 4, 4, 2)
        b_asset_add = QPushButton("导入图形…")
        b_asset_add.setToolTip("从本地选择图片，加入图片素材库（随工程保存）")
        b_asset_add.clicked.connect(self._import_image_asset)
        b_asset_del = QPushButton("删除")
        b_asset_del.setToolTip("删除图片素材库中选中的图片")
        b_asset_del.clicked.connect(self._delete_selected_asset)
        asset_bar.addWidget(b_asset_add)
        asset_bar.addWidget(b_asset_del)
        asset_bar.addStretch(1)
        asset_page = QWidget()
        av = QVBoxLayout(asset_page)
        av.setContentsMargins(0, 0, 0, 0)
        av.addLayout(asset_bar)
        av.addWidget(self.asset_list, 1)
        asset_hint = QLabel("拖动素材到图纸即可放置，右下角手柄可调大小")
        asset_hint.setWordWrap(True)
        asset_hint.setContentsMargins(6, 2, 6, 4)
        asset_hint.setStyleSheet("color:#78909c;")
        av.addWidget(asset_hint)
        self.asset_page = asset_page      # 导入图片后需要切到该页签

        self.wire_nav = WireNavTree()
        self.wire_nav.wire_activated.connect(self._find_wire_by_designation)

        self.left_tabs = QTabWidget()
        self.left_tabs.addTab(self.page_tree, "图纸导航")
        self.left_tabs.addTab(self.wire_nav, "线束导航")
        self.left_tabs.addTab(asset_page, "图片素材库")
        self.left_tabs.currentChanged.connect(self._on_left_tab_changed)
        # 标签页已显示“图纸导航”标题，隐藏树自带的表头，避免标题重复
        self.page_tree.setHeaderHidden(True)

        self.left_split = QSplitter(Qt.Orientation.Vertical)
        left_top = QWidget()
        lv = QVBoxLayout(left_top)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(self.left_tabs)
        left_top.setMinimumWidth(210)
        left_bottom = QWidget()
        lb = QVBoxLayout(left_bottom)
        lb.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        head.addWidget(QLabel("元件列表（柜子 → 柜内/柜外 → 文件夹）"))
        head.addStretch(1)
        lb.addLayout(head)
        lb.addWidget(self.device_list)
        left_bottom.setMinimumWidth(210)
        self.left_split.addWidget(left_top)
        self.left_split.addWidget(left_bottom)
        self.left_split.setStretchFactor(0, 1)
        self.left_split.setStretchFactor(1, 1)

        main_split = QSplitter(Qt.Orientation.Horizontal)
        main_split.addWidget(self.left_split)
        # 中央区域：初始页面（新建/打开图纸）↔ 图纸画布 切换
        self.center_stack = QStackedWidget()
        self.center_stack.addWidget(self._build_welcome())   # index 0：初始页面
        self.center_stack.addWidget(self.view)               # index 1：图纸画布
        # index 2：项目封面（图纸导航顶部的「封面」节点）
        self.cover_page = CoverPage()
        self.center_stack.addWidget(self.cover_page)
        main_split.addWidget(self.center_stack)
        main_split.setStretchFactor(0, 0)
        main_split.setStretchFactor(1, 1)
        main_split.setSizes([320, 900])
        self.left_split.setSizes([240, 420])
        self.main_split = main_split
        self.setCentralWidget(main_split)
        # 布局尺寸实时保存：拖动分隔条 / 调整列宽后写入 QSettings，下次启动恢复
        self._device_cols = None
        self._device_header = None
        self._grid_rows = []
        self._layout_saved = False
        self._restore_ui_layout()
        self.main_split.splitterMoved.connect(self._save_ui_layout)
        self.left_split.splitterMoved.connect(self._save_ui_layout)
        self.device_list.header().sectionResized.connect(self._save_device_cols)
        # 查找模式独立窗口（懒创建）
        self._find_win = None
        # 线束图独立窗口（懒创建）
        self._harness_win = None
        # 查找命中的导线按页面保存：{page_id: {wire_uid, ...}}，切页时按页重放绿色点画线
        self._find_highlight = {}

        # 右侧：设备库停靠面板（按类型分类 + 预览）
        self.dock_lib = QDockWidget("设备库", self)
        self.dock_lib.setObjectName("dock_lib")
        self.lib_panel = LibraryPanel(self.db)
        self.dock_lib.setWidget(self.lib_panel)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_lib)

        # 启动进入欢迎页：只显示主页面，隐藏左右侧边面板（打开图纸进画布时再恢复）
        self.left_split.setVisible(False)
        self.dock_lib.setVisible(False)

        self._build_menus()
        self._build_toolbar()
        self._build_wire_toolbar()
        self._restore_toolbar_state()
        # 工具栏浮动/停靠时立即记录位置；同一行内拖动在关闭软件时统一保存
        for tb in (self.main_toolbar, self.wire_toolbar):
            tb.topLevelChanged.connect(self._save_toolbar_state)
            tb.order_changed.connect(self._save_toolbar_order)
        # 条目级顺序：在位置恢复之后应用，避免被 saveState 覆盖
        self._apply_saved_toolbar_orders()
        self._connect()
        self._load_canvas_settings()
        self._apply_theme(self._dark, persist=False)
        self._apply_shortcuts()
        # 启动时按已保存字号应用一次（不重复持久化）
        self._apply_font_size(self._font_size, persist=False)
        self._sync_divider_button()
        self.resize(1440, 880)
        if demo:
            # 截图自测：始终使用内存库，不触碰用户最近文件
            self._after_db_change(demo=True)
        else:
            # 启动进入起始页：新建工程文件，或双击打开历史工程文件
            self._after_db_change()

    # ---------- 初始页面 ----------
    def _build_welcome(self):
        """起始页：渐变背景 + 品牌介绍卡片 + 最近工程列表。"""
        page = _WelcomeBackground(self)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(40, 32, 40, 32)
        outer.addStretch(1)

        card = QFrame()
        card.setObjectName("welcomeCard")
        card.setMinimumWidth(620)
        card.setMaximumWidth(860)
        self._welcome_card = card
        cl = QVBoxLayout(card)
        cl.setContentsMargins(36, 30, 36, 26)
        cl.setSpacing(14)

        badge = QLabel()
        badge.setObjectName("welcomeLogo")
        badge.setFixedSize(54, 54)
        badge.setPixmap(logo_pixmap(54))
        badge.setScaledContents(True)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("OrangeCircuit")
        title.setObjectName("welcomeTitle")
        sub = QLabel("电气原理图设计 · 线束与跨接管理")
        sub.setObjectName("welcomeSub")
        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(title)
        tcol.addWidget(sub)
        head.addLayout(tcol, 1)
        cl.addLayout(head)

        accent = QFrame()
        accent.setObjectName("welcomeAccent")
        accent.setFixedHeight(2)
        cl.addWidget(accent)

        hint = QLabel("最近工程")
        hint.setObjectName("welcomeHint")
        cl.addWidget(hint)

        self.welcome_list = QListWidget()
        self.welcome_list.setObjectName("welcomeList")
        self.welcome_list.setAlternatingRowColors(False)
        self.welcome_list.setSpacing(4)
        self.welcome_list.setMinimumHeight(230)
        self.welcome_list.itemDoubleClicked.connect(
            lambda it: self._welcome_open(it.data(Qt.ItemDataRole.UserRole)))
        self.welcome_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.welcome_list.customContextMenuRequested.connect(self._welcome_menu)
        # Delete 键移除所选历史记录（只删记录，不删文件）
        act_rm = QAction("从历史记录移除", self.welcome_list)
        act_rm.setShortcut(QKeySequence("Delete"))
        act_rm.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        act_rm.triggered.connect(self._remove_selected_recent)
        self.welcome_list.addAction(act_rm)
        cl.addWidget(self.welcome_list, 1)

        row = QHBoxLayout()
        row.setSpacing(10)
        b_new = QPushButton("+  新建工程")
        b_new.setObjectName("welcomePrimary")
        b_new.setMinimumHeight(40)
        b_new.setMinimumWidth(150)
        b_new.clicked.connect(self.action_new)
        # 打开列表中选中的工程（先选择，再打开）
        b_open_sel = QPushButton("打开工程")
        b_open_sel.setObjectName("welcomeSecondary")
        b_open_sel.setMinimumHeight(40)
        b_open_sel.setMinimumWidth(110)
        b_open_sel.setToolTip("打开上方列表中选中的工程（也可双击列表项）")
        b_open_sel.clicked.connect(self._welcome_open_selected)
        # 浏览其它工程文件
        b_open = QPushButton("打开其他工程…")
        b_open.setObjectName("welcomeSecondary")
        b_open.setMinimumHeight(40)
        b_open.setMinimumWidth(140)
        b_open.clicked.connect(self.action_open)
        self.b_remove_recent = QPushButton("移除所选")
        self.b_remove_recent.setObjectName("welcomeLink")
        self.b_remove_recent.setToolTip("只从历史列表移除，不会删除工程文件；文件请在资源管理器中手动删除")
        self.b_remove_recent.clicked.connect(self._remove_selected_recent)
        self.b_clear_recent = QPushButton("清空历史")
        self.b_clear_recent.setObjectName("welcomeLink")
        self.b_clear_recent.setToolTip("只清空历史列表，不会删除任何工程文件")
        self.b_clear_recent.clicked.connect(self._clear_recent)
        row.addWidget(b_new)
        row.addWidget(b_open_sel)
        row.addWidget(b_open)
        row.addStretch(1)
        row.addWidget(self.b_remove_recent)
        row.addWidget(self.b_clear_recent)
        cl.addLayout(row)

        foot = QLabel("支持多页图纸、跨页跨接、图框自定义与 PDF 导出")
        foot.setObjectName("welcomeFoot")
        foot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(foot)

        outer.addWidget(card, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(2)
        self._style_welcome()
        return page

    def _style_welcome(self):
        """起始页配色：随程序底色（白色/黑色）切换。"""
        if not hasattr(self, "_welcome_card"):
            return
        dark = getattr(self, "_dark", False)
        if dark:
            tcol, scol, hintc, footc = "#f2f4f8", "#a9b3c1", "#9aa4b2", "#7f8894"
            primary = ("QFrame#welcomeCard QPushButton#welcomePrimary"
                       "{background:#ffe3cf;color:#b24610;"
                       "border:none;border-radius:8px;font-size:14px;font-weight:600;}"
                       "QFrame#welcomeCard QPushButton#welcomePrimary:hover"
                       "{background:#ffd5b5;}"
                       "QFrame#welcomeCard QPushButton#welcomePrimary:pressed"
                       "{background:#ffc9a0;}")
            secondary = ("QFrame#welcomeCard QPushButton#welcomeSecondary"
                         "{background:transparent;color:#e8e8e8;"
                         "border:1px solid rgba(255,255,255,0.25);border-radius:8px;"
                         "font-size:14px;}"
                         "QFrame#welcomeCard QPushButton#welcomeSecondary:hover"
                         "{border-color:#e0611c;color:#ffb27a;}")
            item = ("QListWidget#welcomeList{background:transparent;border:none;"
                    "outline:none;}"
                    "QListWidget#welcomeList::item{background:transparent;border:none;"
                    "padding:8px 6px;}"
                    "QListWidget#welcomeList::item:hover{"
                    "background:rgba(255,255,255,0.06);color:#ffb27a;"
                    "border-radius:8px;}"
                    "QListWidget#welcomeList::item:selected{"
                    "background:rgba(224,97,28,0.28);color:#ffb27a;"
                    "border-radius:8px;}")
        else:
            tcol, scol, hintc, footc = "#1b2430", "#5b6675", "#78828f", "#98a1ad"
            primary = ("QFrame#welcomeCard QPushButton#welcomePrimary"
                       "{background:#ffe3cf;color:#b24610;"
                       "border:none;border-radius:8px;font-size:14px;font-weight:600;}"
                       "QFrame#welcomeCard QPushButton#welcomePrimary:hover"
                       "{background:#ffd5b5;}"
                       "QFrame#welcomeCard QPushButton#welcomePrimary:pressed"
                       "{background:#ffc9a0;}")
            secondary = ("QFrame#welcomeCard QPushButton#welcomeSecondary"
                         "{background:transparent;color:#1b2430;"
                         "border:1px solid rgba(20,40,70,0.22);border-radius:8px;"
                         "font-size:14px;}"
                         "QFrame#welcomeCard QPushButton#welcomeSecondary:hover"
                         "{border-color:#e0611c;color:#c24f12;}")
            item = ("QListWidget#welcomeList{background:transparent;border:none;outline:none;}"
                    "QListWidget#welcomeList::item{background:transparent;border:none;"
                    "padding:8px 6px;}"
                    "QListWidget#welcomeList::item:hover{"
                    "background:rgba(224,97,28,0.10);color:#c24f12;"
                    "border-radius:8px;}"
                    "QListWidget#welcomeList::item:selected{"
                    "background:#ffe3cf;color:#b24610;"
                    "border-radius:8px;}")
        # 文字下方不加底色：卡片与列表都透明，直接显示起始页背景（含自定义背景图）
        self._welcome_card.setStyleSheet(
            "QFrame#welcomeCard{background:transparent;border:none;}"
            # 卡片内所有子控件透明底色：文字/最近工程行不再盖住自定义背景图
            "QFrame#welcomeCard QLabel, QFrame#welcomeCard QWidget,"
            "QFrame#welcomeCard QListWidget{background:transparent;}"
            f"QLabel#welcomeLogo{{background:transparent;border:none;}}"
            f"QLabel#welcomeTitle{{color:{tcol};font-size:26px;font-weight:700;}}"
            f"QLabel#welcomeSub{{color:{scol};font-size:13px;}}"
            f"QLabel#welcomeHint{{color:{hintc};font-size:12px;font-weight:600;}}"
            f"QLabel#welcomeFoot{{color:{footc};font-size:11px;}}"
            f"QFrame#welcomeAccent{{border:none;background:qlineargradient("
            f"x1:0,y1:0,x2:1,y2:0,stop:0 #e0611c,"
            f"stop:0.55 rgba(224,97,28,0.28),stop:1 rgba(224,97,28,0.02));}}"
            f"QPushButton#welcomeLink{{background:transparent;border:none;"
            f"color:{scol};font-size:12px;}}"
            + primary + secondary + item)
        self.welcome_list.viewport().update()

    def _show_welcome(self):
        self._welcome_reload()
        self.center_stack.setCurrentIndex(0)
        # 欢迎页只显示主页面，隐藏左右侧边面板
        self.left_split.setVisible(False)
        self.dock_lib.setVisible(False)

    def _welcome_reload(self):
        """起始页列出历史工程文件（双击直接打开并进入编辑器）。"""
        self.welcome_list.clear()
        files = [p for p in self._recent_files() if os.path.exists(p)]
        for p in files:
            it = QListWidgetItem()
            it.setToolTip(p)
            it.setData(Qt.ItemDataRole.UserRole, p)
            it.setSizeHint(QSize(0, 48))
            self.welcome_list.addItem(it)
            self.welcome_list.setItemWidget(it, self._recent_item_widget(p))
        if not files:
            hint = QListWidgetItem("还没有历史工程，点击下方“新建工程”开始")
            hint.setFlags(hint.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.welcome_list.addItem(hint)

    def _recent_item_widget(self, path):
        """最近工程条目：文件名 + 路径两行，带文件图标。"""
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(2, 2, 2, 2)
        h.setSpacing(10)
        icon = QLabel()
        icon.setFixedSize(26, 26)
        icon.setPixmap(self.style().standardIcon(
            QStyle.StandardPixmap.SP_FileIcon).pixmap(22, 22))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        name = QLabel(os.path.basename(path))
        name.setStyleSheet("font-size:13px;font-weight:600;background:transparent;")
        sub = QLabel(path)
        sub.setStyleSheet("font-size:11px;color:#8a94a3;background:transparent;")
        col.addWidget(name)
        col.addWidget(sub)
        h.addLayout(col, 1)
        row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        return row

    def _welcome_open(self, path):
        """双击历史工程文件：打开该工程并进入编辑器。"""
        if not path:
            return
        if not os.path.exists(path):
            QMessageBox.warning(self, "文件不存在",
                                i18n.trf("找不到工程文件：\n{path}", path=path))
            QSettings().setValue(
                "recent_files", [p for p in self._recent_files() if p != path])
            self._rebuild_recent_menu()
            self._welcome_reload()
            return
        if not self._confirm_discard():
            return
        try:
            db = Database(path)
        except Exception as e:
            QMessageBox.critical(self, "打开失败", str(e))
            return
        self.db = db
        QSettings().setValue("last_file", path)
        self._add_recent(path)
        self._after_db_change()
        self._enter_project()

    def _welcome_open_selected(self):
        """起始页「打开工程」：打开列表中当前选中的历史工程。"""
        item = self.welcome_list.currentItem()
        path = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not path:
            self.statusBar().showMessage(i18n.tr("请先在历史列表中选择一个工程（也可直接双击打开）"), 4000)
            return
        self._welcome_open(path)

    def _welcome_menu(self, pos):
        """起始页历史记录右键：移除所选 / 清空历史（均不删除文件）。"""
        item = self.welcome_list.itemAt(pos)
        menu = QMenu(self)
        if item is not None and item.data(Qt.ItemDataRole.UserRole):
            menu.addAction("从历史记录移除", self._remove_selected_recent)
        menu.addAction("清空历史记录（不删除文件）", self._clear_recent)
        menu.exec(self.welcome_list.viewport().mapToGlobal(pos))

    def _remove_selected_recent(self):
        """移除当前选中的历史记录条目；磁盘上的工程文件保持不动。"""
        item = self.welcome_list.currentItem()
        path = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not path:
            return
        QSettings().setValue(
            "recent_files", [p for p in self._recent_files() if p != path])
        self._rebuild_recent_menu()
        self._welcome_reload()

    def _enter_project(self):
        """进入当前工程编辑器：有图纸则打开第一页，无图纸则停留空画布。

        每次打开 / 新建工程先显示项目封面（图纸导航顶部的「封面」节点）。
        """
        pid = self.page_tree.first_page_id()
        if pid is not None:
            self._switch_page(pid)
            self._show_cover()
            return
        self.current_page_id = None
        self.scene.page_id = None
        self.scene.set_page_name("")
        self.scene.load_elements([], self._resolve_part)
        self.center_stack.setCurrentIndex(1)
        self.left_split.setVisible(True)
        self.dock_lib.setVisible(True)
        self._update_title()
        self._show_cover()
        self.statusBar().showMessage(
            "工程已打开：在左侧“图纸导航”中右键柜子即可新建页面", 8000)

    # ---------- 项目封面 ----------
    def _refresh_cover(self):
        """汇总当前项目信息供封面显示：项目名/图号/人员/日期/图纸与零部件数量。"""
        cover = getattr(self, "cover_page", None)
        if cover is None:
            return
        cfg = {}
        try:
            if self.db is not None:
                cfg = self.db.get_frame_settings() or {}
        except Exception:
            cfg = {}
        pages = []
        parts = []
        try:
            if self.db is not None:
                pages = self.db.list_all_pages()
                parts = self.db.list_project_parts()
        except Exception:
            pages, parts = [], []
        path = getattr(self.db, "path", None) if self.db is not None else None
        info = {
            "project": cfg.get("project") or i18n.tr("未命名项目"),
            # 绘制时间 / 绘制人员 / 审核人员：沿用图框设置中的日期、设计、审核
            "drawing_no": cfg.get("drawing_no") or "—",
            "designer": cfg.get("designer") or "—",
            "checker": cfg.get("checker") or "—",
            "date": cfg.get("date") or time.strftime("%Y-%m-%d"),
            "pages": len(pages),
            "parts": len(parts),
            "frame": cfg.get("size") or "—",
            "file": os.path.basename(path) if path else i18n.tr("（尚未保存为文件）"),
        }
        cover.set_info(info)

    def _show_cover(self):
        """显示项目封面（不改变当前页，返回画布时仍停在原页）。"""
        if self.db is None:
            return
        self._save_current_page()
        self._refresh_cover()
        self.center_stack.setCurrentIndex(2)
        self.left_split.setVisible(True)
        self.dock_lib.setVisible(True)
        self.page_tree.select_cover()
        self.statusBar().showMessage(
            i18n.tr("项目封面：双击「封面」或右键「编辑封面信息…」可修改项目信息"), 6000)

    # ---------- 零部件排列 ----------
    def _align_parts(self, kind):
        if not self.scene.align_selected(kind):
            QMessageBox.information(self, "排列", "请先按住 Ctrl 多选至少两个零部件。")

    def _sync_align_buttons(self):
        n = len(self.scene.selected_devices_in_order())
        for b in self._align_btn_objs:
            b.setEnabled(n >= 2)

    # ---------- UI 构建 ----------
    def _build_menus(self):
        self._menu_actions = []
        mb = self.menuBar()
        m_file = mb.addMenu("文件")
        self._add(m_file, "新建工程…", self.action_new, QKeySequence.StandardKey.New)
        self._add(m_file, "打开工程…", self.action_open, QKeySequence.StandardKey.Open)
        self._add(m_file, "保存", self.action_save, QKeySequence.StandardKey.Save)
        self._add(m_file, "另存为…", self.action_save_as, QKeySequence.StandardKey.SaveAs)
        m_file.addSeparator()
        # 正式版图纸：发布 = 把当前图纸存为正式版，查阅 = 只读查看
        self.act_archive_page = self._add(
            m_file, "发布图纸为正式版…", self.action_archive_page)
        self.m_archive = m_file.addMenu("查阅正式版图纸")
        self.m_archive.aboutToShow.connect(self._rebuild_archive_menu)
        self.act_archive_overwrite = self._add(
            m_file, "将正式版图纸覆盖当前图纸…", self.action_archive_overwrite)
        self.act_archive_close = self._add(
            m_file, "关闭查阅（返回当前图纸）", self.action_close_archive)
        self.act_archive_overwrite.setEnabled(False)
        self.act_archive_close.setEnabled(False)
        self.m_recent = m_file.addMenu("最近打开")
        m_file.addSeparator()
        self._add(m_file, "关闭当前工程（返回起始页）", self.action_close_project)
        m_file.addSeparator()
        self._add(m_file, "导出 PDF…", self.action_export_pdf)
        self._add(m_file, "导出 DXF…", self.action_export_dxf)
        m_file.addSeparator()
        self._add(m_file, "退出", self.close)
        self._rebuild_recent_menu()

        m_edit = mb.addMenu("编辑")
        self.act_undo = self._add(m_edit, "撤销", self._undo, QKeySequence.StandardKey.Undo)
        self.act_redo = self._add(m_edit, "重做", self._redo, QKeySequence.StandardKey.Redo)
        m_edit.addSeparator()
        self._add(m_edit, "复制导线", self._copy_selected_wires, QKeySequence("Ctrl+C"))
        self._add(m_edit, "粘贴导线", self._paste_wires, QKeySequence("Ctrl+V"))

        m_view = mb.addMenu("视图")
        self.act_zoom_in = self._add(m_view, "放大", lambda: self.view.scale(1.2, 1.2))
        self.act_zoom_out = self._add(m_view, "缩小",
                                      lambda: self.view.scale(1 / 1.2, 1 / 1.2))
        self.act_fit = self._add(m_view, "适应窗口", self.action_fit)

        m_sheet = mb.addMenu("图纸")
        self._add(m_sheet, "图框设置…", self.action_frame_settings)
        self._add(m_sheet, "柜子管理…", self.action_cabinets)
        self._add(m_sheet, "添加分界线…", self.action_add_divider)

        m_lib = mb.addMenu("设备库")
        self._add(m_lib, "打开设备库管理…", self.action_library)
        self._add(m_lib, "新建零部件…", self.action_new_part)
        self._add(m_lib, "导出设备库…", self.action_export_library)
        self._add(m_lib, "导入设备库…", self.action_import_library)
        self._add(m_lib, "插入示例设备", self.action_seed)
        m_lib.addSeparator()
        self._add(m_lib, "共享设备库（在线）…", self.action_shared_library)
        self._add(m_lib, "打开共享网页", self.action_open_share)

        # “设置”不再展开下拉菜单，点击直接打开设置窗口
        self.act_settings = QAction("设置", self)
        self.act_settings.triggered.connect(self.action_settings)
        mb.addAction(self.act_settings)

        m_help = mb.addMenu("帮助")
        self._add(m_help, "关于", self.action_about)

    def _build_toolbar(self):
        tb = _ReorderToolBar("主工具栏", self)
        # objectName 是保存/恢复工具栏位置的前提（saveState 按名字记录）
        tb.setObjectName("main_toolbar")
        # 禁止拖动工具栏与图标：避免误触进入移动模式后其它操作无法进行
        tb.setMovable(False)
        tb.setAllowedAreas(Qt.ToolBarArea.AllToolBarAreas)
        self.main_toolbar = tb
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
        # 查找模式隔离时，除三个模式按钮外全部禁用
        self._toolbar_lock_widgets = []
        self._toolbar_actions = []
        self._icon_buttons = []     # [(按钮, 图标种类)]，切换底色时统一重绘
        mirror_btn_keys = {}        # 镜像按钮 → 排序 key

        # 画线 / 跨接 / 查找：三个按钮同高、图标同尺寸、四角圆角一致。
        # 再次点击同一个按钮即退出该模式（浅红色表示选中）。
        self.btn_line = self._make_mode_btn(32)
        self.btn_line.clicked.connect(lambda: self._enter_mode("line"))
        tb.addWidget(self.btn_line)

        # 正交模式开关：开启后画线的每条线段只能是水平或竖直
        self.btn_ortho = self._make_mode_btn(32)
        self.btn_ortho.setToolTip("正交模式：开启后画线只能水平/竖直")
        self.btn_ortho.setIcon(self._mode_icon("ortho", self._icon_color()))
        self.btn_ortho.toggled.connect(self._on_ortho_toggled)
        tb.addWidget(self.btn_ortho)
        self._toolbar_lock_widgets.append(self.btn_ortho)
        self._icon_buttons.append((self.btn_ortho, "ortho"))
        # 初始按下态与画布状态保持一致
        self.btn_ortho.setChecked(bool(getattr(self.scene, "ortho_mode", False)))

        self._cross_mode = "crossref"      # 底部小三角选择的具体模式，主图标点击直接进入
        self.btn_cross = _CrossModeButton()
        self.btn_cross.clicked.connect(lambda: self._enter_cross_mode(self._cross_mode))
        cross_menu = QMenu(self)
        cross_menu.addAction("跨接点（点击导线输入名称）",
                             lambda: self._enter_cross_mode("crossref", from_menu=True))
        cross_menu.addAction("跨接块（点击空白放置虚线方块）",
                             lambda: self._enter_cross_mode("crossblock", from_menu=True))
        self.btn_cross.cross_menu = cross_menu
        tb.addWidget(self.btn_cross)

        # 线号标注：主按钮进入手动标注；右侧小三角选择 手动 / 自动标注
        self._annot_mode = "manual"
        self.btn_annot = _MenuModeButton()
        self.btn_annot.setToolTip(
            "线号标注：点击进入手动标注；点右侧小三角选择手动 / 自动标注")
        self.btn_annot.clicked.connect(lambda: self._enter_annot_mode("manual"))
        annot_menu = QMenu(self)
        annot_menu.addAction("手动标注（点击导线输入线号 / 线径 / 颜色）",
                             lambda: self._enter_annot_mode("manual", from_menu=True))
        annot_menu.addAction("自动标注（按线束批量编号）",
                             lambda: self._enter_annot_mode("auto", from_menu=True))
        self.btn_annot.menu = annot_menu
        tb.addWidget(self.btn_annot)

        # 端子排：点击进入端子排放置（再点退出）
        self.btn_terminal = QToolButton()
        self.btn_terminal.setCheckable(True)
        self.btn_terminal.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_terminal.setIconSize(QSize(20, 20))
        self.btn_terminal.setFixedSize(32, 28)
        self.btn_terminal.setToolTip("端子排：点击进入端子排放置")
        self.btn_terminal.clicked.connect(lambda: self._enter_terminal_tool("place"))
        tb.addWidget(self.btn_terminal)

        # 电控柜端子放置：与端子排放置一致，只是按顺序放置电控柜插件的点位
        self.btn_cabinet_term = QToolButton()
        self.btn_cabinet_term.setCheckable(True)
        self.btn_cabinet_term.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_cabinet_term.setIconSize(QSize(20, 20))
        self.btn_cabinet_term.setFixedSize(32, 28)
        self.btn_cabinet_term.setToolTip("电控柜端子放置：点击进入电控柜插件点位顺序放置")
        self.btn_cabinet_term.clicked.connect(
            lambda: self._enter_terminal_tool("place", kind="cabinet"))
        tb.addWidget(self.btn_cabinet_term)

        # 线束图：打开独立窗口，拖动柜外零部件 / 柜子插头生成线束图卡片
        self.btn_harness = QToolButton()
        self.btn_harness.setIcon(self._tool_icon("harness"))
        self.btn_harness.setIconSize(QSize(20, 20))
        self.btn_harness.setFixedSize(28, 28)
        self.btn_harness.setAutoRaise(True)
        self.btn_harness.setToolTip("线束图：打开线束图窗口（拖动插头生成线束表）")
        self.btn_harness.clicked.connect(self._open_harness_window)
        self._toolbar_lock_widgets.append(self.btn_harness)
        self._icon_buttons.append((self.btn_harness, "harness"))

        # 电柜面板开孔 / 电柜端子布置：占位模式，待后续更新
        self.btn_cabinet_open = QToolButton()
        self.btn_cabinet_open.setIcon(self._mode_icon("cabinet_open", self._icon_color()))
        self.btn_cabinet_open.setIconSize(QSize(20, 20))
        self.btn_cabinet_open.setFixedSize(32, 28)
        self.btn_cabinet_open.setAutoRaise(True)
        self.btn_cabinet_open.setToolTip("电柜面板开孔模式（功能待后续更新）")
        self.btn_cabinet_open.clicked.connect(
            lambda: self.statusBar().showMessage(i18n.tr("电柜面板开孔模式：功能待后续更新"), 5000))
        self._toolbar_lock_widgets.append(self.btn_cabinet_open)
        self._icon_buttons.append((self.btn_cabinet_open, "cabinet_open"))

        self.btn_cabinet_arrange = QToolButton()
        self.btn_cabinet_arrange.setIcon(
            self._mode_icon("cabinet_arrange", self._icon_color()))
        self.btn_cabinet_arrange.setIconSize(QSize(20, 20))
        self.btn_cabinet_arrange.setFixedSize(32, 28)
        self.btn_cabinet_arrange.setAutoRaise(True)
        self.btn_cabinet_arrange.setToolTip("电柜端子布置模式（功能待后续更新）")
        self.btn_cabinet_arrange.clicked.connect(
            lambda: self.statusBar().showMessage(i18n.tr("电柜端子布置模式：功能待后续更新"), 5000))
        self._toolbar_lock_widgets.append(self.btn_cabinet_arrange)
        self._icon_buttons.append((self.btn_cabinet_arrange, "cabinet_arrange"))

        self.btn_find = self._make_mode_btn(32)
        self.btn_find.clicked.connect(lambda: self._enter_mode("find"))
        tb.addWidget(self.btn_find)

        # 文字：在图纸空白处点击添加备注，双击备注可再次编辑
        self.btn_text = self._make_mode_btn(32)
        self.btn_text.clicked.connect(lambda: self._enter_mode("text"))
        tb.addWidget(self.btn_text)

        # 矩形 / 椭圆：按住拖动绘制，线色/线型/线宽与填充色取自上方导线属性工具栏
        self.btn_rect = self._make_mode_btn(32)
        self.btn_rect.clicked.connect(lambda: self._enter_mode("rect"))
        tb.addWidget(self.btn_rect)
        self.btn_ellipse = self._make_mode_btn(32)
        self.btn_ellipse.clicked.connect(lambda: self._enter_mode("ellipse"))
        tb.addWidget(self.btn_ellipse)

        # 导入图形：把本地图片加入「图片素材库」（随工程保存，可拖入图纸放置）
        self.btn_import_img = QToolButton()
        self.btn_import_img.setIcon(self._tool_icon("image"))
        self.btn_import_img.setIconSize(QSize(20, 20))
        self.btn_import_img.setFixedSize(28, 28)
        self.btn_import_img.setAutoRaise(True)
        self.btn_import_img.setToolTip("导入图形：把图片加入图片素材库（可拖入图纸放置）")
        self.btn_import_img.clicked.connect(self._import_image_asset)
        tb.addWidget(self.btn_import_img)
        self._toolbar_lock_widgets.append(self.btn_import_img)
        self._icon_buttons.append((self.btn_import_img, "image"))

        tb.addSeparator()
        # 撤销 / 重做：顶部操作栏图标，最多可回退 50 步
        self.btn_undo = QToolButton()
        self.btn_undo.setIcon(self._tool_icon("undo"))
        self.btn_undo.setIconSize(QSize(20, 20))
        self.btn_undo.setFixedSize(28, 28)
        self.btn_undo.setAutoRaise(True)
        self.btn_undo.setToolTip("撤销（Ctrl+Z）")
        self.btn_undo.clicked.connect(self._undo)
        self.btn_redo = QToolButton()
        self.btn_redo.setIcon(self._tool_icon("redo"))
        self.btn_redo.setIconSize(QSize(20, 20))
        self.btn_redo.setFixedSize(28, 28)
        self.btn_redo.setAutoRaise(True)
        self.btn_redo.setToolTip("重做（Ctrl+Y）")
        self.btn_redo.clicked.connect(self._redo)
        for b in (self.btn_undo, self.btn_redo):
            tb.addWidget(b)
            self._toolbar_lock_widgets.append(b)
            self._icon_buttons.append((b, "undo" if b is self.btn_undo else "redo"))
        tb.addSeparator()
        # 右旋90°：把选中的零部件顺时针旋转 90 度（旋转随工程保存）
        self.act_rotate = QAction("右旋 90°", self)
        self.act_rotate.triggered.connect(self._rotate_selected_parts)
        self.addAction(self.act_rotate)
        self._toolbar_actions.append(self.act_rotate)
        # 打断当前线束：与画线模式 Enter 完全一致（结束当前导线，仍留在画线模式）
        self.act_break_wire = QAction("打断当前线束", self)
        self.act_break_wire.triggered.connect(self.scene.break_current_wire)
        self.addAction(self.act_break_wire)
        b_rot = QToolButton()
        b_rot.setIcon(self._rotate_icon())
        b_rot.setIconSize(QSize(20, 20))
        b_rot.setFixedSize(28, 28)
        b_rot.setAutoRaise(True)
        b_rot.setToolTip("右旋 90°：旋转所选零部件；选中交叉圆弧时切换圆弧方向")
        b_rot.clicked.connect(self.act_rotate.trigger)
        tb.addWidget(b_rot)
        self._toolbar_lock_widgets.append(b_rot)
        self._icon_buttons.append((b_rot, "rotate"))
        # 水平镜像 / 垂直镜像：把选中的零部件左右 / 上下翻转（随工程保存）
        self.act_mirror_h = QAction("水平镜像", self)
        self.act_mirror_h.triggered.connect(lambda: self._mirror_selected_parts(True))
        self.addAction(self.act_mirror_h)
        self._toolbar_actions.append(self.act_mirror_h)
        self.act_mirror_v = QAction("垂直镜像", self)
        self.act_mirror_v.triggered.connect(lambda: self._mirror_selected_parts(False))
        self.addAction(self.act_mirror_v)
        self._toolbar_actions.append(self.act_mirror_v)
        for act, kind, tip in (
                (self.act_mirror_h, "mirror_h", "水平镜像：左右翻转所选零部件"),
                (self.act_mirror_v, "mirror_v", "垂直镜像：上下翻转所选零部件")):
            b = QToolButton()
            b.setIcon(self._mirror_icon(kind))
            b.setIconSize(QSize(20, 20))
            b.setFixedSize(28, 28)
            b.setAutoRaise(True)
            b.setToolTip(tip)
            b.clicked.connect(act.trigger)
            tb.addWidget(b)
            self._toolbar_lock_widgets.append(b)
            self._icon_buttons.append((b, kind))
            mirror_btn_keys[b] = kind

        tb.addSeparator()
        # 删除 / 缩放 / 适应窗口：全部用图标，说明文字放在悬停提示里
        self.act_delete = QAction("删除所选", self)
        self.act_delete.triggered.connect(self.scene.remove_selected)
        self.addAction(self.act_delete)
        self._toolbar_actions.append(self.act_delete)
        self._action_buttons = []
        action_btn_keys = {}
        for kind, label, act in (
                ("delete", "删除所选", self.act_delete),
                ("zoom_in", "放大", self.act_zoom_in),
                ("zoom_out", "缩小", self.act_zoom_out),
                ("fit", "适应窗口", self.act_fit)):
            b = QToolButton()
            b.setIcon(self._tool_icon(kind))
            b.setIconSize(QSize(20, 20))
            b.setFixedSize(28, 28)
            b.setAutoRaise(True)
            b.clicked.connect(act.trigger)
            tb.addWidget(b)
            self._toolbar_lock_widgets.append(b)
            self._action_buttons.append((b, label))
            self._icon_buttons.append((b, kind))
            action_btn_keys[b] = kind
        # 零部件排列：顶部四个小方块图标按钮（多选零部件后可用，以最后选中为基准）
        tb.addSeparator()
        self._align_btn_objs = []
        align_btn_keys = {}
        for kind, tip in (("h", "水平对齐：所有零部件的 Y 对齐到最后选中者"),
                          ("v", "垂直对齐：所有零部件的 X 对齐到最后选中者"),
                          ("hdist", "水平均分：按 X 排序，两端固定、中间等距"),
                          ("vdist", "垂直均分：按 Y 排序，两端固定、中间等距")):
            b = QToolButton()
            b.setIcon(self._align_icon(kind))
            b.setIconSize(QSize(20, 20))
            b.setFixedSize(26, 26)
            b.setAutoRaise(True)
            b.setToolTip(tip)
            b.setEnabled(False)
            b.clicked.connect(lambda _=False, k=kind: self._align_parts(k))
            tb.addWidget(b)
            self._align_btn_objs.append(b)
            self._toolbar_lock_widgets.append(b)
            self._icon_buttons.append((b, kind))
            align_btn_keys[b] = f"align_{kind}"

        # 柜内外分界线：放到顶部操作栏（仅“有柜子模式”可用）
        tb.addSeparator()
        self.btn_divider = QToolButton()
        self.btn_divider.setIcon(self._divider_icon())
        self.btn_divider.setIconSize(QSize(20, 20))
        self.btn_divider.setFixedSize(28, 28)
        self.btn_divider.setAutoRaise(True)
        self.btn_divider.setToolTip("添加柜内/柜外分界线")
        self.btn_divider.clicked.connect(self.action_add_divider)
        tb.addWidget(self.btn_divider)
        self._toolbar_lock_widgets.append(self.btn_divider)
        self._icon_buttons.append((self.btn_divider, "divider"))

        # 线束图 / 电柜面板开孔 / 电柜端子布置：固定放在操作栏最右侧
        tb.addWidget(self.btn_harness)
        tb.addWidget(self.btn_cabinet_open)
        tb.addWidget(self.btn_cabinet_arrange)

        # 线号标注 / 端子排按钮同样登记图标，随底色切换重绘
        self._icon_buttons.append((self.btn_annot, "annotate"))
        self._icon_buttons.append((self.btn_terminal, "terminal"))
        self._icon_buttons.append((self.btn_cabinet_term, "cabinet_term"))

        # 登记条目排序 key（拖动排序 / 重启恢复顺序）
        key_map = {
            self.btn_line: "line", self.btn_ortho: "ortho",
            self.btn_cross: "cross", self.btn_annot: "annotate",
            self.btn_terminal: "terminal",
            self.btn_cabinet_term: "cabinet_term",
            self.btn_find: "find",
            self.btn_text: "text", self.btn_rect: "rect", self.btn_ellipse: "ellipse",
            self.btn_harness: "harness",
            self.btn_cabinet_open: "cabinet_open",
            self.btn_cabinet_arrange: "cabinet_arrange",
            self.btn_import_img: "import_img", self.btn_undo: "undo",
            self.btn_redo: "redo", b_rot: "rotate", self.btn_divider: "divider",
        }
        key_map.update(mirror_btn_keys)
        key_map.update(action_btn_keys)
        key_map.update(align_btn_keys)
        for w, k in key_map.items():
            tb.set_widget_key(w, k)
        self._style_icon_buttons()
        self._style_mode_btns(False, False)
        self._sync_undo_buttons()

    @staticmethod
    def _make_mode_btn(width):
        """模式按钮统一样式：先占位，图标由 _style_mode_btns 按当前状态刷新。"""
        b = QToolButton()
        b.setCheckable(True)
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        b.setIconSize(QSize(20, 20))
        b.setFixedSize(width, 28)
        return b

    def _mode_icon(self, kind, color="#37474f"):
        """绘图指令小图标（22×22，矢量绘制）：画线 / 跨接 / 查找。"""
        pm = QPixmap(22, 22)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(color)

        def _pen(w=1.7):
            pen = QPen(col, w)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            return pen

        if kind == "line":
            # 正交折线 + 起点圆点
            p.setPen(_pen(1.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline([QPointF(3, 18), QPointF(3, 10), QPointF(12, 10),
                            QPointF(12, 5), QPointF(19, 5)])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(3, 18), 2.2, 2.2)
        elif kind == "text":
            # 文字备注：字母 A（表示添加说明文字）
            p.setPen(_pen(1.8))
            p.drawLine(QPointF(4, 18), QPointF(11, 4))
            p.drawLine(QPointF(11, 4), QPointF(18, 18))
            p.drawLine(QPointF(7, 12), QPointF(15, 12))
        elif kind == "rect":
            # 矩形工具：空心方框
            p.setPen(_pen(1.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(3.5, 5.5, 15.0, 11.0))
        elif kind == "ellipse":
            # 椭圆工具：空心椭圆
            p.setPen(_pen(1.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(2.5, 5.5, 17.0, 11.0))
        elif kind == "cross":
            # 一体图标：左侧 Ø（与图纸跨接点一致），右侧向下小三角（间距拉宽，点它展开菜单）
            p.setPen(_pen(1.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = 5.0
            cx, cy = 7.6, 11.0
            p.drawEllipse(QPointF(cx, cy), r, r)
            d = (r + 1.8) * 0.7071
            p.drawLine(QPointF(cx - d, cy + d), QPointF(cx + d, cy - d))
            # 右侧向下小三角（点它弹出“跨接点 / 跨接块”菜单）
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            tri = QPainterPath()
            tri.moveTo(16.0, 9.4)
            tri.lineTo(21.0, 9.4)
            tri.lineTo(18.5, 13.6)
            tri.closeSubpath()
            p.drawPath(tri)
        elif kind == "annotate":
            # 线号标注：一条竖直短线 + 中段 45° 短斜线 + 右侧向下小三角
            # （三角与跨接图标一致，点它弹出“手动 / 自动标注”菜单）
            p.setPen(_pen(1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(9.5, 3.0), QPointF(9.5, 19.0))
            p.drawLine(QPointF(6.0, 15.5), QPointF(13.0, 8.5))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            tri = QPainterPath()
            tri.moveTo(16.0, 9.4)
            tri.lineTo(21.0, 9.4)
            tri.lineTo(18.5, 13.6)
            tri.closeSubpath()
            p.drawPath(tri)
        elif kind == "terminal":
            # 端子排：左右对称的居中外框 + 两条等距竖分隔线 + 顶部中央红色放置点
            # （端子按钮已无子菜单，右侧不再画小三角）
            p.setPen(_pen(1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(5.0, 7.0, 12.0, 8.0))
            p.drawLine(QPointF(9.0, 7.0), QPointF(9.0, 15.0))
            p.drawLine(QPointF(13.0, 7.0), QPointF(13.0, 15.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#d32f2f"))
            p.drawEllipse(QPointF(11.0, 5.0), 2.2, 2.2)
        elif kind == "cabinet_term":
            # 电控柜端子放置：一个方块 + 顶部中央红色放置点
            p.setPen(_pen(1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(4.5, 7.0, 13.0, 9.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#d32f2f"))
            p.drawEllipse(QPointF(11.0, 4.6), 2.2, 2.2)
        elif kind == "cabinet_open":
            # 电柜面板开孔：面板轮廓 + 内部虚线开孔框 + 中心十字
            p.setPen(_pen(1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(3.5, 3.5, 15.0, 15.0))
            dash = _pen(1.3)
            dash.setStyle(Qt.PenStyle.DashLine)
            p.setPen(dash)
            p.drawRect(QRectF(7.0, 7.0, 8.0, 8.0))
            p.setPen(_pen(1.4))
            p.drawLine(QPointF(9.5, 11.0), QPointF(12.5, 11.0))
            p.drawLine(QPointF(11.0, 9.5), QPointF(11.0, 12.5))
        elif kind == "cabinet_arrange":
            # 电柜端子布置：柜体轮廓 + 内部两排端子块
            p.setPen(_pen(1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(3.0, 4.0, 16.0, 14.0))
            for y in (8.0, 12.5):
                for x in (5.5, 9.5, 13.5):
                    p.drawRect(QRectF(x, y, 3.0, 2.5))
        elif kind == "ortho":
            # 正交模式：一条横线 + 一条竖线组成的“十”
            p.setPen(_pen(2.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(4.5, 11.0), QPointF(17.5, 11.0))
            p.drawLine(QPointF(11.0, 4.5), QPointF(11.0, 17.5))
        else:
            # 放大镜 + 手柄
            p.setPen(_pen(1.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(9.5, 9.5), 5.4, 5.4)
            p.drawLine(QPointF(13.5, 13.5), QPointF(19.5, 19.5))
        p.end()
        return QIcon(pm)

    def _icon_color(self):
        """非模式图标颜色：深色皮肤用亮色，避免在深底上看不清。"""
        return "#e0e0e0" if getattr(self, "_dark", False) else "#37474f"

    def _on_ortho_toggled(self, on):
        """正交模式开关：同步画布状态，按钮按下时用浅红底 + 红色图标。"""
        self.scene.set_ortho_mode(bool(on))
        self._paint_mode_btn(self.btn_ortho, bool(on))
        self.btn_ortho.setIcon(self._mode_icon(
            "ortho", "#b71c1c" if on else self._icon_color()))

    def _refresh_tool_icons(self):
        """程序底色变化后重绘删除/缩放/适应/旋转/排列等图标。"""
        for b, kind in getattr(self, "_icon_buttons", []):
            if kind == "rotate":
                b.setIcon(self._rotate_icon())
            elif kind in ("mirror_h", "mirror_v"):
                b.setIcon(self._mirror_icon(kind))
            elif kind in ("h", "v", "hdist", "vdist"):
                b.setIcon(self._align_icon(kind))
            elif kind == "divider":
                b.setIcon(self._divider_icon())
            elif kind == "annotate":
                active = bool(getattr(self, "btn_annot", None) is not None
                              and self.btn_annot.isChecked())
                dark = getattr(self, "_dark", False)
                b.setIcon(self._mode_icon(
                    "annotate", "#b71c1c" if active else ("#e0e0e0" if dark else "#212121")))
            elif kind == "terminal":
                active = bool(getattr(self, "btn_terminal", None) is not None
                              and self.btn_terminal.isChecked())
                dark = getattr(self, "_dark", False)
                b.setIcon(self._mode_icon(
                    "terminal", "#b71c1c" if active else ("#e0e0e0" if dark else "#212121")))
            elif kind in ("cabinet_term", "cabinet_open", "cabinet_arrange"):
                dark = getattr(self, "_dark", False)
                active = bool(kind == "cabinet_term"
                              and getattr(self, "btn_cabinet_term", None) is not None
                              and self.btn_cabinet_term.isChecked())
                b.setIcon(self._mode_icon(
                    kind, "#b71c1c" if active else ("#e0e0e0" if dark else "#212121")))
            elif kind == "ortho":
                active = bool(getattr(self, "btn_ortho", None) is not None
                              and self.btn_ortho.isChecked())
                dark = getattr(self, "_dark", False)
                b.setIcon(self._mode_icon(
                    "ortho", "#b71c1c" if active else ("#e0e0e0" if dark else "#212121")))
            else:
                b.setIcon(self._tool_icon(kind))

    def _tool_icon(self, kind):
        """工具栏小图标（20×20）：删除 / 放大 / 缩小 / 适应窗口。"""
        pm = QPixmap(20, 20)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(self._icon_color())
        pen = QPen(col, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if kind == "delete":
            # 垃圾桶：盖 + 提手 + 桶身 + 两条竖线
            p.drawLine(QPointF(3.5, 6), QPointF(16.5, 6))
            p.drawPolyline([QPointF(8, 6), QPointF(8, 3.6), QPointF(12, 3.6), QPointF(12, 6)])
            p.drawPolyline([QPointF(5, 6), QPointF(6, 17), QPointF(14, 17), QPointF(15, 6)])
            p.drawLine(QPointF(8.4, 9), QPointF(8.4, 14.5))
            p.drawLine(QPointF(11.6, 9), QPointF(11.6, 14.5))
        elif kind in ("zoom_in", "zoom_out"):
            # 放大镜：圆 + 手柄 + 中间的 + / −
            p.drawEllipse(QPointF(8.5, 8.5), 5.2, 5.2)
            p.drawLine(QPointF(12.4, 12.4), QPointF(17.2, 17.2))
            p.drawLine(QPointF(5.9, 8.5), QPointF(11.1, 8.5))
            if kind == "zoom_in":
                p.drawLine(QPointF(8.5, 5.9), QPointF(8.5, 11.1))
        elif kind in ("undo", "redo"):
            # 撤销 / 重做：折线箭头（横杆 + 竖尾钩），与圆形旋转图标明显区分
            if kind == "undo":
                p.drawPolyline([QPointF(17, 16), QPointF(17, 9), QPointF(7.5, 9)])
                tri = QPainterPath()
                tri.moveTo(3.4, 9)
                tri.lineTo(8.4, 5.4)
                tri.lineTo(8.4, 12.6)
            else:
                p.drawPolyline([QPointF(3, 16), QPointF(3, 9), QPointF(12.5, 9)])
                tri = QPainterPath()
                tri.moveTo(16.6, 9)
                tri.lineTo(11.6, 5.4)
                tri.lineTo(11.6, 12.6)
            tri.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawPath(tri)
        elif kind == "image":
            # 图片：外框 + 山峰 + 太阳
            p.drawRect(QRectF(3, 4.5, 14, 11))
            p.drawPolyline([QPointF(4.5, 13.8), QPointF(8.2, 9.0), QPointF(11.2, 12.2),
                            QPointF(13.2, 10.2), QPointF(15.6, 13.8)])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(13.4, 7.4), 1.4, 1.4)
        elif kind == "harness":
            # 线束图：插头方块 + 两侧引出的线束
            p.drawRect(QRectF(6.5, 7.0, 7.0, 6.0))
            for dy in (8.5, 10.0, 11.5):
                p.drawLine(QPointF(1.8, dy), QPointF(6.5, dy))
                p.drawLine(QPointF(13.5, dy), QPointF(18.2, dy))
        else:
            p.drawRect(QRectF(4, 4, 12, 12))
            for x, y, dx, dy in ((4, 4, -1, -1), (16, 4, 1, -1),
                                 (4, 16, -1, 1), (16, 16, 1, 1)):
                p.drawLine(QPointF(x, y), QPointF(x + dx * 3.2, y + dy * 3.2))
        p.end()
        return QIcon(pm)

    def _rotate_icon(self):
        """右旋 90° 图标（20×20）：顺时针圆弧箭头。"""
        pm = QPixmap(20, 20)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(self._icon_color())
        pen = QPen(col, 1.9)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        # 缺口留在右上，箭头指向顺时针方向
        p.drawArc(QRectF(3.5, 3.5, 13, 13), 60 * 16, 270 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        tri = QPainterPath()
        tri.moveTo(13.0, 1.2)
        tri.lineTo(18.8, 4.6)
        tri.lineTo(12.4, 8.2)
        tri.closeSubpath()
        p.drawPath(tri)
        p.end()
        return QIcon(pm)

    def _rotate_selected_parts(self):
        """右旋 90°：选中的零部件绕自身中心顺时针旋转 90 度并随工程保存。

        旋转后刷新连线（引脚位置随旋转变化），rotation 写入 element 持久化。
        文字备注同样支持旋转（rotation 写入文字元素）。
        交叉圆弧只有两个方向（画在横线侧 / 竖线侧）→ 旋转指令对圆弧只是切换方向。
        """
        before = self.scene.page_state()
        toggled = self._toggle_selected_crossing_arcs()
        if toggled:
            self.scene.mark_dirty()
            self.scene.update()
            self.scene.push_page_undo(before, "旋转圆弧")
            return
        items = [it for it in self.scene.selectedItems()
                 if isinstance(it, (DeviceItem, TextNoteItem))]
        if not items:
            return
        for it in items:
            if isinstance(it, TextNoteItem):
                it.set_style(rotation=(it.rotation() + 90.0) % 360.0)
                self.scene.mark_dirty()
                continue
            it.setRotation(it.rotation() + 90.0)
            it.element["rotation"] = round(it.rotation() % 360.0, 1)
            if it.scene_ref is not None:
                it.scene_ref.mark_dirty()
                it.scene_ref._device_moved(it.element.get("uid"))
        self.scene.update()
        self.scene.push_page_undo(before, "旋转图元")

    def _toggle_selected_crossing_arcs(self):
        """旋转指令作用于圆弧：切换选中交叉点（或选中导线上交叉点）的圆弧方向。

        返回切换的个数；为 0 时旋转指令继续走零部件/文字旋转。
        """
        scene = self.scene
        toggled = 0
        # 1) 明确选中的交叉点
        for it in list(scene.items()):
            if not isinstance(it, WireItem):
                continue
            key = getattr(it, "_sel_crossing", None)
            if key and it.toggle_crossing_dir(key):
                toggled += 1
        if toggled:
            return toggled
        # 2) 选中的导线：切换其上所有交叉圆弧的方向
        for w in [it for it in scene.selectedItems() if isinstance(it, WireItem)]:
            if w._crossings_dirty:
                w._compute_crossings()
            for key in [c["key"] for c in list(w._crossings) if not c.get("same_net")]:
                if w.toggle_crossing_dir(key):
                    toggled += 1
        return toggled

    def _mirror_selected_parts(self, horizontal):
        """水平/垂直镜像：翻转选中零部件本体（含引脚位置），随工程保存。"""
        items = [it for it in self.scene.selectedItems() if isinstance(it, DeviceItem)]
        if not items:
            return
        before = self.scene.page_state()
        for it in items:
            it.apply_mirror(horizontal)
            if it.scene_ref is not None:
                it.scene_ref.mark_dirty()
                it.scene_ref._device_moved(it.element.get("uid"))
        self.scene.update()
        self.scene.push_page_undo(before, "镜像图元")

    def _mirror_icon(self, kind):
        """镜像图标（20×20）：虚线对称轴 + 两侧不对称图形，箭头指向翻转结果。"""
        pm = QPixmap(20, 20)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(self._icon_color())
        pen = QPen(col, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        mirror_h = (kind == "mirror_h")
        if mirror_h:
            p.drawLine(QPointF(10, 1.5), QPointF(10, 18.5))
            p.drawPolygon([QPointF(2.5, 4.5), QPointF(8, 8), QPointF(2.5, 11.5)])
            p.drawPolygon([QPointF(17.5, 4.5), QPointF(12, 8), QPointF(17.5, 11.5)])
        else:
            p.drawLine(QPointF(1.5, 10), QPointF(18.5, 10))
            p.drawPolygon([QPointF(4.5, 2.5), QPointF(8, 8), QPointF(11.5, 2.5)])
            p.drawPolygon([QPointF(4.5, 17.5), QPointF(8, 12), QPointF(11.5, 17.5)])
        p.end()
        return QIcon(pm)

    def _align_icon(self, kind):
        """排列按钮小图标（20×20，抗锯齿）。

        对齐类：一条参考线穿过三个空心圆，表达“对齐到同一条线”；
        均分类：三个等距空心圆（可加极短刻度），表达“等距分布”。
        """
        pm = QPixmap(20, 20)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(self._icon_color())
        circle_pen = QPen(col, 1.4)
        r = 2.4

        def _circles(xs, ys):
            p.setPen(circle_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            for x, y in zip(xs, ys):
                p.drawEllipse(QPointF(x, y), r, r)

        if kind == "h":
            # 水平对齐（统一 Y）：水平参考线穿过三个空心圆
            p.setPen(QPen(col, 1.0))
            p.drawLine(QPointF(1, 10), QPointF(19, 10))
            _circles((3, 10, 17), (10, 10, 10))
        elif kind == "v":
            # 垂直对齐（统一 X）：竖直参考线穿过三个空心圆
            p.setPen(QPen(col, 1.0))
            p.drawLine(QPointF(10, 1), QPointF(10, 19))
            _circles((10, 10, 10), (3, 10, 17))
        elif kind == "hdist":
            # 水平均分：三个横向等距空心圆 + 圆间极短刻度
            _circles((3, 10, 17), (10, 10, 10))
            p.setPen(QPen(col, 1.0))
            for x in (6.5, 13.5):
                p.drawLine(QPointF(x, 8.8), QPointF(x, 11.2))
        else:
            # 垂直均分：三个纵向等距空心圆 + 圆间极短刻度
            _circles((10, 10, 10), (3, 10, 17))
            p.setPen(QPen(col, 1.0))
            for y in (6.5, 13.5):
                p.drawLine(QPointF(8.8, y), QPointF(11.2, y))
        p.end()
        return QIcon(pm)

    def _divider_icon(self):
        """柜内外分界线图标（20×20）：中间一条横线，线上方 IN、线下方 OUT。"""
        pm = QPixmap(20, 20)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(self._icon_color())
        p.setPen(QPen(col, 1.6))
        p.drawLine(QPointF(2.5, 10), QPointF(17.5, 10))
        f = QFont()
        f.setPixelSize(7)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(0, 0, 20, 9), Qt.AlignmentFlag.AlignCenter, "IN")
        p.drawText(QRectF(0, 11, 20, 9), Qt.AlignmentFlag.AlignCenter, "OUT")
        p.end()
        return QIcon(pm)

    def _enter_cross_mode(self, mode, from_menu=False):
        """跨接按钮：进入跨接点 / 跨接块模式；再次点击主按钮退出跨接状态。"""
        self._cross_mode = mode
        self.scene.set_pending_device(None, None)
        if not from_menu and self.scene.mode in ("crossref", "crossblock"):
            # 主按钮再点一下 = 退出跨接模式
            self.scene.set_mode("select")
            self.view.setFocus()
            return
        self.scene.set_mode(mode)
        self.view.setFocus()

    def _enter_annot_mode(self, mode, from_menu=False):
        """线号标注按钮：手动进入画布标注模式；自动先选范围再批量编号。"""
        self._annot_mode = "auto" if mode == "auto" else "manual"
        self.scene.set_pending_device(None, None)
        if self._annot_mode == "manual":
            if not from_menu and self.scene.mode == "annotate":
                # 主按钮再点一下 = 退出手动标注模式
                self.scene.set_mode("select")
                self.view.setFocus()
                return
            self.scene.set_mode("annotate")
            self.view.setFocus()
            self.statusBar().showMessage(
                "手动线号标注：点击导线，为整束导线设置线号 / 线径 / 颜色；Esc 退出", 10000)
            return
        # 自动标注：不进入画布模式，先选择范围
        if self.scene.mode == "annotate":
            self.scene.set_mode("select")
        dlg = AutoAnnotateDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._auto_annotate_wires(dlg.scope(), dlg.prefix())
        self._on_scene_mode_changed(self.scene.mode)

    def _terminal_parts(self, category="terminal"):
        """工程内可用的端子排 / 电控柜零部件：[{"id","name","count"}]。"""
        out = []
        for p in self.db.list_project_parts():
            try:
                _part, dev = self._resolve_part(p["id"])
            except Exception:
                continue
            if not dev or dev.get("category") != category:
                continue
            conns = dev.get("connectors") or []
            if not conns:
                continue
            if category != "terminal":
                # 电控柜：按插头/引脚总数展示
                count = sum(len(c.get("pins") or []) for c in conns)
                out.append({"id": p["id"], "name": p.get("name") or "", "count": count})
                continue
            indices = set()
            for c in conns:
                idx = Database.terminal_connector_index(c.get("id"))
                if idx is not None:
                    indices.add(idx)
            try:
                count = len(indices) or int(p.get("quantity") or len(conns))
            except (TypeError, ValueError):
                count = len(conns)
            out.append({"id": p["id"], "name": p.get("name") or "", "count": count})
        return out

    def _selected_tree_part_id(self):
        """元件列表当前节点对应的零部件 id（插头节点返回其 part_id）。"""
        item = self.device_list.currentItem()
        while item is not None:
            data = item.data(0, Qt.ItemDataRole.UserRole) or {}
            if data.get("type") == "part":
                return data.get("id")
            if data.get("type") == "connector":
                return data.get("part_id")
            item = item.parent()
        return None

    def _terminal_default_part(self, parts):
        """默认选中的端子排：优先当前树节点，否则第一项。"""
        sel = self._selected_tree_part_id()
        ids = [p["id"] for p in parts]
        return sel if sel in ids else (ids[0] if ids else None)

    PLACE_TOOL_INFO = {
        "terminal": {"title": "端子排放置", "label": "端子排", "unit": "个端子",
                     "empty": "请先在元件列表中新建端子排。"},
        "cabinet": {"title": "电控柜端子放置", "label": "插头", "unit": "个点位",
                    "empty": "请先在元件列表中新建带插头的电控柜。"},
        "pin": {"title": "点位放置", "label": "点位", "unit": "个点位", "empty": ""},
    }

    def _cabinet_plug_parts(self):
        """工程内电控柜的插头选项（选择插头而不是柜子）。

        每个选项的 id 为 (part_id, connector_id)，放置队列只排该插头的引脚。
        """
        out = []
        for p in self.db.list_project_parts():
            try:
                _part, dev = self._resolve_part(p["id"])
            except Exception:
                continue
            if not dev or dev.get("category") != "cabinet":
                continue
            for conn in dev.get("connectors") or []:
                pins = conn.get("pins") or []
                if not pins:
                    continue
                plug_title = str(conn.get("plug_no") or conn.get("id"))
                out.append({
                    "id": (p["id"], conn.get("id")),
                    "name": i18n.trf("{cab} · 插头 {plug}",
                                     cab=p.get('name') or i18n.tr("柜子"),
                                     plug=plug_title),
                    "count": len(pins),
                    "connector_id": conn.get("id"),
                })
        return out

    def _enter_terminal_tool(self, mode="place", from_menu=False, kind="terminal"):
        """端子排 / 电控柜按钮：进入按顺序放置点位模式。"""
        if mode != "place":
            return
        info = self.PLACE_TOOL_INFO.get(kind, self.PLACE_TOOL_INFO["terminal"])
        self.scene.set_pending_device(None, None)
        if not from_menu and self.scene.mode == "terminal_place":
            cur_kind = (self._terminal_place_state or {}).get("kind", "terminal")
            if cur_kind == kind:
                # 主按钮再点一下 = 退出该放置模式
                self._leave_terminal_place()
                self.view.setFocus()
                return
        parts = self._cabinet_plug_parts() if kind == "cabinet" \
            else self._terminal_parts(kind)
        if not parts:
            QMessageBox.information(self, info["title"], info["empty"])
            return
        hint = None
        if kind == "cabinet":
            hint = ("按插头 / 引脚顺序依次放置未使用的点位；\n"
                    "每次点击图纸放置一个点位，Esc 退出放置模式。")
        dlg = TerminalPlaceDialog(parts, self._terminal_default_part(parts), self,
                                  title=info["title"], label=info["label"],
                                  unit=info["unit"], hint=hint)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        part_id = dlg.part_id()
        # 电控柜端子：选择的是插头，选项 id = (part_id, connector_id)
        conn_id = None
        if isinstance(part_id, tuple):
            part_id, conn_id = part_id
        part, device = self._resolve_part(part_id)
        if part is None or device is None:
            return
        import json as _json
        # 已放置点位：当前页用画布，其他页解析页面元素
        placed = set()
        for pid0, cid0, pin0 in self._placed_keys_on_current():
            if pid0 == part_id and pin0 is not None \
                    and (conn_id is None or cid0 == conn_id):
                placed.add((cid0, pin0))
        for page in self.db.list_pages():
            if page["id"] == self.current_page_id:
                continue
            for el in page.get("elements") or []:
                if el.get("part_id") != part_id:
                    continue
                cid = el.get("connector_id")
                if conn_id is not None and cid != conn_id:
                    continue
                if kind == "terminal" and Database.terminal_connector_index(cid) is None:
                    continue
                pin = None
                shown = el.get("pins_shown")
                try:
                    arr = _json.loads(shown) if isinstance(shown, str) else shown
                except (ValueError, TypeError, _json.JSONDecodeError):
                    arr = None
                if isinstance(arr, list) and len(arr) == 1:
                    pin = arr[0]
                if pin is not None:
                    placed.add((cid, pin))
        candidates = []
        for ci, conn in enumerate(device.get("connectors") or []):
            if conn_id is not None and conn.get("id") != conn_id:
                continue
            idx = Database.terminal_connector_index(conn.get("id"))
            for pi, pin in enumerate(conn.get("pins") or []):
                if (conn.get("id"), pin.get("id")) in placed:
                    continue
                num = pin.get("number") or pin.get("name") or pin.get("id")
                candidates.append({
                    "connector_id": conn.get("id"),
                    "pin_id": pin.get("id"),
                    "label": f"{conn.get('model') or conn.get('id')}{num}",
                    "_key": (idx if idx is not None else ci, ci, pi),
                })
        # 端子序号从小到大；同序号按 connector 原始顺序（层），同层按引脚原始顺序
        candidates.sort(key=lambda q: q["_key"])
        for q in candidates:
            q.pop("_key", None)
        if not candidates:
            QMessageBox.information(self, info["title"], "该零部件已全部放置。")
            return
        self._terminal_place_state = {
            "kind": kind, "part_id": part_id, "part": part, "device": device,
            "queue": candidates, "index": 0,
        }
        self.scene.set_mode("terminal_place")
        self.scene.set_terminal_hint(
            i18n.trf("下一个：{hint}", hint=self._terminal_next_hint()))
        self.statusBar().showMessage(i18n.trf(
            "{title}：已选 “{name}”，剩余 {remaining} 个点位；点击图纸放置，Esc 退出",
            title=i18n.tr(info['title']), name=part.get('name') or '',
            remaining=len(candidates)), 0)
        self.view.setFocus()

    def _leave_terminal_place(self):
        """退出端子排 / 电控柜 / 点位放置模式。"""
        self.scene.set_mode("select")
        self.scene.set_terminal_hint("")
        self._terminal_place_state = None
        self._clear_pin_arm()

    def _clear_pin_arm(self):
        """取消元件列表点位的紫色选中框。"""
        chip = getattr(self, "_pin_arm_chip", None)
        self._pin_arm_chip = None
        if chip is not None:
            try:
                chip.set_armed(False)
            except (RuntimeError, AttributeError):
                pass

    def _arm_pin_chip(self, payload, chip):
        """元件列表点位单击：紫色边框；随后在图纸点一下即放置该点位。"""
        if self._archive_view is not None:
            return
        part_id, cid, pid = self._parse_part_payload(payload)
        if part_id is None or pid is None:
            return
        if (part_id, cid, pid) in self._placed_keys_on_current():
            self._locate_part(part_id, cid, pid)
            return
        part, device = self._resolve_part(part_id)
        if part is None or device is None:
            return
        conn = next((c for c in (device.get("connectors") or [])
                     if c.get("id") == cid), None)
        pin = next((p for p in (conn or {}).get("pins") or []
                    if p.get("id") == pid), None) if conn else None
        num = (pin or {}).get("number") or (pin or {}).get("id") or pid
        label = f"{(conn or {}).get('model') or cid}{num}"
        self._clear_pin_arm()
        self._pin_arm_chip = chip
        try:
            chip.set_armed(True)
        except AttributeError:
            pass
        self.scene.set_pending_device(None, None)
        self._terminal_place_state = {
            "kind": "pin", "part_id": part_id, "part": part, "device": device,
            "queue": [{"connector_id": cid, "pin_id": pid, "label": label}],
            "index": 0,
        }
        self.scene.set_mode("terminal_place")
        self.scene.set_terminal_hint(i18n.trf("下一个：{hint}", hint=label))
        self.statusBar().showMessage(
            i18n.trf("已选点位 “{label}”：点击图纸放置；Esc 取消", label=label), 0)
        self.view.setFocus()

    def _terminal_next_hint(self):
        """返回端子放置队列中下一个未放置点位的提示文字。"""
        state = self._terminal_place_state
        if not state:
            return ""
        part_id = state["part_id"]
        placed = {(cid, pin) for (pid0, cid, pin) in self._placed_keys_on_current()
                  if pid0 == part_id}
        queue = state["queue"]
        i = state["index"]
        while i < len(queue) and (queue[i]["connector_id"], queue[i]["pin_id"]) in placed:
            i += 1
        if i >= len(queue):
            return i18n.tr("已全部放置")
        return str(queue[i]["label"])

    def _terminal_place_next(self, pos):
        """端子排放置模式点击图纸：放置队列中的下一个点位。"""
        state = self._terminal_place_state
        if not state:
            return
        kind = state.get("kind", "terminal")
        info = self.PLACE_TOOL_INFO.get(kind, self.PLACE_TOOL_INFO["terminal"])
        part_id = state["part_id"]
        queue = state["queue"]

        def _placed_now():
            return {(cid, pin) for (pid0, cid, pin) in self._placed_keys_on_current()
                    if pid0 == part_id}

        placed = _placed_now()
        while (state["index"] < len(queue)
               and (queue[state["index"]]["connector_id"],
                    queue[state["index"]]["pin_id"]) in placed):
            state["index"] += 1
        if state["index"] >= len(queue):
            if kind != "pin":
                QMessageBox.information(self, info["title"], "该零部件的全部点位已放置完成。")
            self._leave_terminal_place()
            return
        entry = queue[state["index"]]
        part = dict(state["part"])
        part["connector_id"] = entry["connector_id"]
        # 去重被拒绝（返回 None）也继续下一个候选，避免卡住
        self.scene.place_device(part, state["device"], pos,
                                pins_subset=[entry["pin_id"]])
        state["index"] += 1
        placed = _placed_now()
        remaining = sum(1 for q in queue[state["index"]:]
                        if (q["connector_id"], q["pin_id"]) not in placed)
        if remaining <= 0:
            if kind != "pin":
                QMessageBox.information(self, info["title"], "该零部件的全部点位已放置完成。")
            self._leave_terminal_place()
            return
        self.scene.set_terminal_hint(
            i18n.trf("下一个：{hint}", hint=self._terminal_next_hint()))
        self.statusBar().showMessage(i18n.trf(
            "{title}：已选 “{name}”，剩余 {remaining} 个点位；点击图纸放置，Esc 退出",
            title=i18n.tr(info['title']), name=state['part'].get('name') or '',
            remaining=remaining), 0)

    def _paint_mode_btn(self, btn, active):
        """模式按钮配色：选中为浅红色底 + 红色图标；未选中跟随程序底色。"""
        dark = getattr(self, "_dark", False)
        if active:
            bg, border, sep, hover = "#ffcdd2", "#e57373", "#ef9a9a", "#ffd9dc"
        elif dark:
            bg, border, sep, hover = "#3c3f41", "#555555", "#555555", "#4a4d4f"
        else:
            bg, border, sep, hover = "#eef1f5", "#dbe4f0", "#dbe4f0", "#e2ecf8"
        btn.setStyleSheet(
            f"QToolButton{{padding:0;border:1px solid {border};border-radius:6px;"
            f"background:{bg};}}"
            f"QToolButton:hover{{border-color:{'#888888' if dark else '#dbe4f0'};"
            f"background:{hover};}}"
            "QToolButton::menu-indicator{image:none;subcontrol-position:right center;right:1px;}"
            f"QToolButton::menu-button{{border:none;border-left:1px solid {sep};"
            f"background:{bg};width:12px;border-top-right-radius:5px;"
            "border-bottom-right-radius:5px;}")

    def _paint_icon_btn(self, btn, dark=None):
        """顶部操作栏普通图标按钮底色：与模式按钮一致（浅色主题也带底色）。"""
        dark = getattr(self, "_dark", False) if dark is None else dark
        if dark:
            bg, border, hover = "#3c3f41", "#555555", "#4a4d4f"
        else:
            bg, border, hover = "#eef1f5", "#dbe4f0", "#e2ecf8"
        btn.setStyleSheet(
            f"QToolButton{{padding:0;border:1px solid {border};border-radius:6px;"
            f"background:{bg};}}"
            f"QToolButton:hover{{background:{hover};}}"
            "QToolButton::menu-indicator{image:none;}")

    def _style_icon_buttons(self):
        """给已登记的普通图标按钮统一上底色（模式按钮由 _style_mode_btns 处理）。"""
        for b, _kind in getattr(self, "_icon_buttons", []):
            if isinstance(b, QToolButton):
                self._paint_icon_btn(b)

    def _style_mode_btns(self, line_active, cross_active, find_active=False,
                         text_active=False, rect_active=False, ellipse_active=False,
                         annotate_active=False, terminal_active=False,
                         cabinet_term_active=False):
        self._paint_mode_btn(self.btn_line, line_active)
        self._paint_mode_btn(self.btn_cross, cross_active)
        self._paint_mode_btn(self.btn_annot, annotate_active)
        self._paint_mode_btn(self.btn_terminal, terminal_active)
        self._paint_mode_btn(self.btn_cabinet_term, cabinet_term_active)
        self._paint_mode_btn(self.btn_find, find_active)
        self._paint_mode_btn(self.btn_text, text_active)
        self._paint_mode_btn(self.btn_rect, rect_active)
        self._paint_mode_btn(self.btn_ellipse, ellipse_active)
        dark = getattr(self, "_dark", False)
        # 选中用浅红底 + 深红图标；未选中各自用主题色（深色皮肤下换亮色）
        line_col = "#b71c1c" if line_active else ("#81c784" if dark else "#2e7d32")
        cross_col = "#b71c1c" if cross_active else ("#e0e0e0" if dark else "#212121")
        find_col = "#b71c1c" if find_active else ("#64b5f6" if dark else "#1565c0")
        text_col = "#b71c1c" if text_active else ("#e0e0e0" if dark else "#37474f")
        annot_col = "#b71c1c" if annotate_active else ("#e0e0e0" if dark else "#212121")
        terminal_col = "#b71c1c" if terminal_active else ("#e0e0e0" if dark else "#212121")
        cabinet_col = "#b71c1c" if cabinet_term_active else ("#e0e0e0" if dark else "#212121")
        # 矩形与椭圆各自独立着色，避免只选了其中一个时两个图标都变红
        idle_shape = "#e0e0e0" if dark else "#37474f"
        self.btn_line.setIcon(self._mode_icon("line", line_col))
        self.btn_cross.setIcon(self._mode_icon("cross", cross_col))
        self.btn_annot.setIcon(self._mode_icon("annotate", annot_col))
        self.btn_terminal.setIcon(self._mode_icon("terminal", terminal_col))
        self.btn_cabinet_term.setIcon(self._mode_icon("cabinet_term", cabinet_col))
        self.btn_find.setIcon(self._mode_icon("find", find_col))
        self.btn_text.setIcon(self._mode_icon("text", text_col))
        self.btn_rect.setIcon(self._mode_icon("rect", "#b71c1c" if rect_active else idle_shape))
        self.btn_ellipse.setIcon(
            self._mode_icon("ellipse", "#b71c1c" if ellipse_active else idle_shape))
        self.btn_line.setChecked(line_active)
        self.btn_cross.setChecked(cross_active)
        self.btn_annot.setChecked(annotate_active)
        self.btn_terminal.setChecked(terminal_active)
        self.btn_cabinet_term.setChecked(cabinet_term_active)
        self.btn_find.setChecked(find_active)
        self.btn_text.setChecked(text_active)
        self.btn_rect.setChecked(rect_active)
        self.btn_ellipse.setChecked(ellipse_active)
        # 正交开关不属于画布模式，按下态与画布的 ortho_mode 保持一致
        if hasattr(self, "btn_ortho"):
            ortho_on = bool(getattr(self.scene, "ortho_mode", False))
            self.btn_ortho.setChecked(ortho_on)
            self._paint_mode_btn(self.btn_ortho, ortho_on)
            self.btn_ortho.setIcon(self._mode_icon(
                "ortho", "#b71c1c" if ortho_on else self._icon_color()))

    def _build_wire_toolbar(self):
        """导线属性工具栏：颜色 / 线宽 / 线型，设置新建导线默认值，也作用于已选中的导线。"""
        tb = _ReorderToolBar("导线属性", self)
        tb.setObjectName("wire_toolbar")
        # 禁止拖动位置（图标条目也不可通过 eventFilter 拖动）
        tb.setMovable(False)
        tb.setAllowedAreas(Qt.ToolBarArea.AllToolBarAreas)
        self.wire_toolbar = tb
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

        self.btn_wire_color = QPushButton()
        self.btn_wire_color.setFixedSize(18, 18)
        self.btn_wire_color.setToolTip("导线颜色")
        self.btn_wire_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_wire_color.clicked.connect(self._pick_wire_color)
        tb.addWidget(self.btn_wire_color)

        self.cb_wire_width = QComboBox()
        for w in WIRE_LINE_WIDTHS:
            self.cb_wire_width.addItem(f"{w} px", w)
        self.cb_wire_width.setFixedWidth(72)
        self.cb_wire_width.setToolTip("线宽（仅作用于新绘制的导线）")
        self.cb_wire_width.currentIndexChanged.connect(self._apply_wire_props)
        tb.addWidget(self.cb_wire_width)

        self.cb_wire_type = _LineTypeCombo()
        for key, label in WIRE_LINE_TYPES:
            self.cb_wire_type.addItem(label, key)
        self.cb_wire_type.setFixedWidth(122)
        self.cb_wire_type.setToolTip(
            "线型：选中导线 / 矩形 / 椭圆时修改它们的线型；未选中时作为新绘制对象的默认线型")
        self.cb_wire_type.currentIndexChanged.connect(self._apply_wire_props)
        tb.addWidget(self.cb_wire_type)

        # 导线属性三项也支持条目级拖动排序
        tb.set_widget_key(self.btn_wire_color, "wire_color")
        tb.set_widget_key(self.cb_wire_width, "wire_width")
        tb.set_widget_key(self.cb_wire_type, "wire_type")

        # 填充颜色不放在顶部操作栏：矩形 / 椭圆选中后双击或右键图形设置填充
        self._sync_wire_toolbar_from_defaults()

    def _sync_wire_toolbar_from_defaults(self):
        """用 scene.default_wire 同步工具栏显示。"""
        dw = self.scene.default_wire
        self.btn_wire_color.setStyleSheet(
            "background-color: %s; border: 1px solid #888; border-radius: 3px;"
            % _display_color(dw.get("color", "#212121")))
        # 色块只显示颜色，不写颜色编号
        self.btn_wire_color.setText("")
        self.btn_wire_color.setToolTip(
            i18n.trf("导线颜色（{color}）", color=dw.get('color', '#212121')))
        idx = self.cb_wire_width.findData(dw.get("line_width", 1.6))
        if idx >= 0:
            self.cb_wire_width.blockSignals(True)
            self.cb_wire_width.setCurrentIndex(idx)
            self.cb_wire_width.blockSignals(False)
        idx = self.cb_wire_type.findData(dw.get("line_type", "solid"))
        if idx >= 0:
            self.cb_wire_type.blockSignals(True)
            self.cb_wire_type.setCurrentIndex(idx)
            self.cb_wire_type.blockSignals(False)

    def _selected_line_items(self):
        """当前选中的导线 / 矩形 / 椭圆（线型可作用对象）。"""
        out = []
        for it in self.scene.selectedItems():
            if isinstance(it, (WireItem, ShapeItem)):
                out.append(it)
        return out

    def _sync_line_type_from_selection(self):
        """选中导线/图形时线型下拉自动显示其线型；取消选中恢复之前的默认线型。"""
        items = self._selected_line_items()
        if items:
            key = None
            for it in items:
                if isinstance(it, WireItem):
                    key = it.wire.get("line_type")
                else:
                    key = it.element.get("line_type")
                if key:
                    break
            idx = self.cb_wire_type.findData(key or "solid")
            if idx >= 0:
                self.cb_wire_type.blockSignals(True)
                self.cb_wire_type.setCurrentIndex(idx)
                self.cb_wire_type.blockSignals(False)
        else:
            self._sync_wire_toolbar_from_defaults()

    def _picker_fill(self):
        """矩形 / 椭圆填充设置：图形化网格调色板 + 自定义色 + 透明度。"""
        items = [it for it in self.scene.selectedItems() if isinstance(it, ShapeItem)]
        if not items:
            return
        cur = str(items[0].element.get("fill_color") or "#ffffff")
        c = pick_color_grid(self, cur, "填充颜色")
        if not c:
            return
        before = self.scene.page_state()
        for it in items:
            it.set_fill_color(c)
        self.scene.mark_dirty()
        self.scene.push_page_undo(before, "填充设置")
        self._save_current_page()

    def _clear_fill(self):
        items = [it for it in self.scene.selectedItems() if isinstance(it, ShapeItem)]
        if not items:
            return
        before = self.scene.page_state()
        for it in items:
            it.set_fill_color("")
        self.scene.mark_dirty()
        self.scene.push_page_undo(before, "取消填充")
        self._save_current_page()

    def _on_shape_edit(self, item):
        """双击图形：把它设为唯一选中项后打开填充设置。"""
        if item is None:
            return
        self.scene.clearSelection()
        item.setSelected(True)
        self._picker_fill()

    def _on_shape_context(self, item, screen_pos):
        """右键图形：填充设置 / 取消填充 / 删除。"""
        if item is None:
            return
        if not item.isSelected():
            self.scene.clearSelection()
            item.setSelected(True)
        menu = QMenu(self)
        menu.addAction("填充设置…", self._picker_fill)
        menu.addAction("取消填充", self._clear_fill)
        menu.addSeparator()
        menu.addAction("删除图形", self.scene.remove_selected)
        menu.exec(screen_pos)

    def _pick_wire_color(self):
        """画线颜色：图形化网格调色板（黑白+红橙黄绿青蓝紫粉）+ 自定义色。"""
        c = pick_color_grid(self, self.scene.default_wire.get("color", "#212121"),
                            "导线颜色")
        if c:
            self._set_wire_color(c)

    def _set_wire_color(self, hexv):
        self.scene.default_wire["color"] = hexv
        self._sync_wire_toolbar_from_defaults()

    def _apply_wire_props(self):
        """线型：选中导线 / 矩形 / 椭圆时直接改为所选线型；未选中时写入默认值。

        这样两套流程都成立：
        1) 先选线 → 下拉自动显示该线线型 → 改成其它线型立即作用于该线，
           退出选择后下拉恢复为选择前的默认线型；
        2) 先选线型 → 之后新画的导线 / 图形都用该线型。
        """
        t = self.cb_wire_type.currentData()
        sel = self._selected_line_items()
        if sel:
            if t is not None:
                for it in sel:
                    it.set_line_type(t)
                self.scene.mark_dirty()
                self.scene.update()
                self._save_current_page()
            return
        w = self.cb_wire_width.currentData()
        if w is not None:
            self.scene.default_wire["line_width"] = float(w)
        if t is not None:
            self.scene.default_wire["line_type"] = t

    def _add(self, menu, text, slot, shortcut=None):
        a = QAction(text, self)
        if shortcut is not None:
            a.setShortcut(shortcut)
        a.triggered.connect(slot)
        menu.addAction(a)
        self._menu_actions.append(a)
        return a

    def _connect(self):
        self.page_tree.page_selected.connect(self._switch_page)
        self.page_tree.cabinet_requested.connect(self.action_cabinets)
        self.page_tree.cross_ref_jump.connect(self._jump_to_cross_ref)
        self.page_tree.cross_block_jump.connect(self._jump_to_cross_block)
        # 图纸导航顶部「封面」：选中即显示项目封面，双击/右键编辑项目信息
        self.page_tree.cover_selected.connect(self._show_cover)
        self.page_tree.cover_edit_requested.connect(self.action_frame_settings)
        self.scene.mode_changed.connect(self._on_scene_mode_changed)
        self.scene.wire_found.connect(self._on_wire_found)
        # 元件结构变化（放置/删除/撤销）→ 立即刷新元件列表，点位图标实时变红/变绿
        self.scene.elements_changed.connect(self.refresh_device_list)
        # 元件/导线变化（含删除线束）→ 线束导航同步重建，避免删除后导航仍残留旧线束
        self.scene.elements_changed.connect(self._mark_wire_nav_dirty)
        # 双击柜内/柜外分界线 → 打开编辑对话框调整位置
        self.scene.divider_double_clicked.connect(
            lambda d: self._edit_divider(d.get("id")) if d.get("id") else None)
        self.scene.page_changed.connect(lambda: self._refresh_timer.start())
        self.scene.cross_block_edit.connect(self._edit_cross_block)
        self.scene.cross_point_edit.connect(self._edit_cross_point)
        self.scene.text_note_edit.connect(self._edit_text_note)
        self.device_list.itemDoubleClicked.connect(self._on_device_double_click)
        self.device_list.customContextMenuRequested.connect(self._device_list_menu)
        # 元件列表选中节点后按 Delete 直接删除（零部件 / 文件夹）
        self.act_del_tree = QAction("删除所选（零部件 / 文件夹）", self.device_list)
        self.act_del_tree.setShortcut(QKeySequence("Delete"))
        self.act_del_tree.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.act_del_tree.triggered.connect(self._delete_device_tree_selection)
        self.device_list.addAction(self.act_del_tree)
        self.lib_panel.edit_requested.connect(self._edit_device_in_library)
        self.lib_panel.library_changed.connect(self._on_library_changed)
        self.view.context_requested.connect(self._canvas_menu)
        self.view.rename_part_requested.connect(self._rename_part_item)
        self.view.dropped_part.connect(self._on_dropped_part)
        self.view.dropped_image.connect(self._on_dropped_image)
        self.scene.wire_double_clicked.connect(self._edit_wire_props)
        self.scene.cross_ref_clicked.connect(self._on_cross_ref_clicked)
        self.scene.wire_annotate_requested.connect(self._annotate_wire_bundle)
        self.scene.terminal_point_requested.connect(self._terminal_place_next)
        self.scene.net_ensure = self._ensure_net
        self.scene.net_cross_refs_callback = lambda net_id: (
            self.db.list_net_cross_refs(net_id, getattr(self.scene, "page_id", None))
            if net_id is not None and self.db else [])
        self.scene.undo_callback = self._push_undo
        # 删除/修改跨接点后重算跨接网络（保持连线分组实时正确）
        self.scene.cross_nets_changed = self._resolve_cross_nets
        self.scene.selectionChanged.connect(self._sync_align_buttons)
        # 选中导线 / 图形时线型下拉跟随其线型，取消选中恢复默认线型
        self.scene.selectionChanged.connect(self._sync_line_type_from_selection)
        self.scene.shape_edit.connect(self._on_shape_edit)
        self.scene.shape_context.connect(self._on_shape_context)
        self.scene.image_context.connect(self._on_image_context)
        # 查找模式下主窗口被隔离时，Esc 仍可退出模式（不必先切回其它模式）
        self.act_exit_mode = QAction("退出当前模式", self)
        self.act_exit_mode.setShortcut(QKeySequence("Esc"))
        self.act_exit_mode.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.act_exit_mode.triggered.connect(self._exit_current_mode)
        self.addAction(self.act_exit_mode)

    # ---------- Undo / Redo ----------
    def _sync_undo_buttons(self):
        """按撤销栈状态启用/禁用顶部图标与菜单项。"""
        ro = self._archive_view is not None
        if hasattr(self, "btn_undo"):
            self.btn_undo.setEnabled(bool(self._undo_stack) and not ro)
        if hasattr(self, "btn_redo"):
            self.btn_redo.setEnabled(bool(self._redo_stack) and not ro)
        if getattr(self, "act_undo", None) is not None:
            self.act_undo.setEnabled(bool(self._undo_stack) and not ro)
        if getattr(self, "act_redo", None) is not None:
            self.act_redo.setEnabled(bool(self._redo_stack) and not ro)

    def _push_undo(self, rec):
        self._undo_stack.append(rec)
        self._redo_stack.clear()
        if len(self._undo_stack) > self._max_undo:
            self._undo_stack = self._undo_stack[-self._max_undo:]
        self._sync_undo_buttons()

    def _undo(self):
        if not self._undo_stack or self._archive_view is not None:
            return
        rec = self._undo_stack.pop()
        self._redo_stack.append(rec)
        self._apply_undo(rec, reverse=False)
        self._mark_wire_nav_dirty()
        self._sync_undo_buttons()
        self.statusBar().showMessage(
            i18n.trf("已撤销：{label}", label=self._op_label(rec)), 3000)

    def _redo(self):
        if not self._redo_stack or self._archive_view is not None:
            return
        rec = self._redo_stack.pop()
        self._undo_stack.append(rec)
        self._apply_undo(rec, reverse=True)
        self._mark_wire_nav_dirty()
        self._sync_undo_buttons()
        self.statusBar().showMessage(
            i18n.trf("已重做：{label}", label=self._op_label(rec)), 3000)

    @staticmethod
    def _op_label(rec):
        op = rec.get("op", "")
        if op == "page_snapshot":
            return i18n.tr(str(rec.get("label") or "绘图操作"))
        return i18n.tr({
            "remove_device": "删除元件",
            "add_device": "放置元件",
            "remove_wire": "删除导线",
            "add_wire": "添加导线",
            "wire_annotate": "线号标注",
            "archive_overwrite": "正式版覆盖当前图纸",
        }.get(op, op))

    def _apply_undo(self, rec, reverse):
        op = rec.get("op")
        if op == "archive_overwrite":
            # 正式版覆盖当前图纸：撤销 = 恢复覆盖前内容，重做 = 再次覆盖
            data = rec["before"] if not reverse else rec["after"]
            page_id = rec["page_id"]
            self.db.set_page_elements(page_id, data.get("elements", []))
            self.db.set_page_wires(page_id, data.get("wires", []))
            if self.current_page_id == page_id:
                self.scene.load_elements(data.get("elements", []), self._resolve_part,
                                         data.get("wires", []))
                self.refresh_device_list()
                self._reload_dividers()
            else:
                self._switch_page(page_id)
            return
        if op == "page_snapshot":
            # 整页快照：撤销 = 恢复 before，重做 = 恢复 after
            # （覆盖删除/移动/旋转/镜像/属性编辑等全部画图指令）
            data = rec["after"] if reverse else rec["before"]
            pid = data.get("page_id")
            if pid is None or pid == self.current_page_id:
                self.scene.load_elements(data.get("elements", []), self._resolve_part,
                                         data.get("wires", []))
                self.refresh_device_list()
                self._reload_dividers()
                self._save_current_page()
            else:
                self.db.set_page_elements(pid, data.get("elements", []))
                self.db.set_page_wires(pid, data.get("wires", []))
                self._switch_page(pid)
            return
        if op == "wire_annotate":
            pages = rec.get("pages")
            if pages:
                for p in pages:
                    data = p["after"] if reverse else p["before"]
                    pid = p.get("page_id")
                    if pid == self.current_page_id:
                        self.scene.restore_wires(data)
                        self.refresh_device_list()
                    else:
                        self.db.set_page_wires(pid, data)
            elif rec.get("before") is not None:
                data = rec["after"] if reverse else rec["before"]
                if rec.get("page_id") == self.current_page_id or rec.get("page_id") is None:
                    self.scene.restore_wires(data)
                    self.refresh_device_list()
                else:
                    self.db.set_page_wires(rec.get("page_id"), data)
            self._save_current_page()
            return
        if op == "add_device":
            if not reverse:
                self._remove_device_by_uid(rec["uid"])
            else:
                self.scene.addItem_back_from_dict(rec["element"], self._resolve_part)
        elif op == "remove_device":
            if not reverse:
                self.scene.addItem_back_from_dict(rec["element"], self._resolve_part)
                for wd in rec.get("wires", []) or []:
                    self.scene.addWire_from_dict(wd)
            else:
                self._remove_device_by_uid(rec["uid"])
        elif op == "add_wire":
            if rec.get("before") is not None:
                # 快照恢复：连同 normalize_junctions 对既有导线的拆分/合并一起回滚
                self.scene.restore_wires(rec["before"] if not reverse else rec["after"])
            elif not reverse:
                self._remove_wire_by_uid(rec["uid"])
            else:
                self.scene.addWire_from_dict(rec["wire_dict"])
        elif op == "remove_wire":
            if not reverse:
                self.scene.addWire_from_dict(rec["wire_dict"])
                # 挂在该导线上的辅助接线一并恢复（否则点位“已连接”状态丢失）
                for wd in rec.get("aux_wires", []) or []:
                    self.scene.addWire_from_dict(wd)
            else:
                self._remove_wire_by_uid(rec["uid"])
        self._save_current_page()

    def _remove_device_by_uid(self, uid):
        from .canvas import DeviceItem, WireItem
        import json as _json
        uids = {uid}
        is_point = False
        for it in list(self.scene.items()):
            if isinstance(it, DeviceItem) and it.element.get("uid") in uids:
                # 单引脚“点位”：pins_shown 解析后只有一个引脚
                shown = it.element.get("pins_shown")
                try:
                    arr = _json.loads(shown) if isinstance(shown, str) else shown
                except (ValueError, TypeError, _json.JSONDecodeError):
                    arr = None
                is_point = isinstance(arr, list) and len(arr) == 1
                # 同时删除与其相连的 WireItem；点位只删自身 aux_base 辅助接线，
                # 保留它接入的正常导线（与 remove_device 一致）
                for w in list(self.scene.items()):
                    if isinstance(w, WireItem):
                        a_el = (w.wire.get("a") or {}).get("el")
                        b_el = (w.wire.get("b") or {}).get("el")
                        if a_el not in uids and b_el not in uids:
                            continue
                        if is_point and not w.wire.get("aux_base"):
                            continue
                        self.scene.removeItem(w)
                self.scene.removeItem(it)
        if is_point:
            # 删除点位后清理残留并口，避免“幽灵”连接点
            try:
                self.scene.normalize_junctions()
            except Exception:
                pass
        self.scene.invalidate_wire_crossings()
        self.scene._pin_conn_cache = None
        self.scene.mark_dirty()
        self.scene.update()
        # 撤销/重做删除后立即刷新元件列表的点位红/绿状态
        self.scene.elements_changed.emit()

    def _remove_wire_by_uid(self, uid):
        from .canvas import WireItem
        for it in list(self.scene.items()):
            if isinstance(it, WireItem) and it.wire.get("uid") == uid:
                self.scene.removeItem(it)
                break
        # 重做删除时同样清理挂在该导线上的辅助接线（否则点位仍显示已连接）
        self.scene.prune_aux_wires({uid})
        self.scene.invalidate_wire_crossings()
        self.scene.update()      # 点位“已连接”颜色同步刷新
        self.scene.mark_dirty()

    # ---------- 工程生命周期 ----------
    def _after_db_change(self, demo=False):
        # 打开/新建工程时关闭查找窗口（它绑定的是旧数据库）
        if self._find_win is not None:
            self._find_win.close()
        if self._harness_win is not None:
            self._harness_win.close()
        self.device_cache.clear()
        self.part_cache.clear()
        self._terminal_place_state = None
        self.page_tree.set_db(self.db)
        self.lib_panel.set_db(self.db)
        self.refresh_asset_list()
        # 画布持有工程库引用（图片素材等按当前工程库读取），换工程时必须同步
        self.scene.db = self.db
        self.scene.reload_frame(self.db.get_frame_settings())
        self.current_page_id = None
        self.scene.page_id = None
        self.scene.load_elements([], self._resolve_part)
        self._reload_dividers()
        if demo:
            # 演示模式：保持原行为，自动打开第一页
            pid = self.page_tree.first_page_id()
            if pid:
                self._switch_page(pid)
            self.action_fit()
        else:
            # 初始页面：不直接打开图纸，由用户新建图纸或打开历史图纸
            self._show_welcome()
        self._sync_divider_button()
        self._update_title()
        self._mark_wire_nav_dirty()

    def _update_title(self):
        if self.db.path:
            name = os.path.basename(self.db.path) + " — "
        else:
            name = i18n.tr("未命名工程* — ")
        self.setWindowTitle(f"{name}{i18n.tr('OrangeCircuit 电气原理图')}")

    # ---------- 数据访问 ----------
    def _get_device(self, device_id):
        if device_id not in self.device_cache:
            self.device_cache[device_id] = self.db.get_device_full(device_id)
        return self.device_cache[device_id]

    def _resolve_part(self, part_id):
        """part_id -> (part, device_full)，带缓存；柜子零部件会附带 cabinet_symbol。"""
        if part_id not in self.part_cache:
            self.part_cache[part_id] = self.db.get_part_context(part_id)
        part, dev = self.part_cache[part_id]
        if part and part.get("kind") == "cabinet" and part.get("link_cabinet_id"):
            cab = self.db.get_cabinet(part["link_cabinet_id"])
            if cab and cab.get("symbol"):
                part["cabinet_symbol"] = cab["symbol"]
        return part, dev

    def _get_part(self, part_id):
        return self._resolve_part(part_id)[0]

    # ---------- 页面切换与保存 ----------
    def _switch_page(self, page_id):
        if self._archive_view is not None:
            # 从读档视图切页：退出只读，且读档内容绝不写回实时图纸
            self._exit_archive_view(reload_page=False)
            self.current_page_id = None
        if self.current_page_id is not None:
            self._save_current_page()
            # 切页前合并跨接点/跨接块网络（含刚画完的线）
            self._resolve_cross_nets()
        self.current_page_id = page_id
        self.scene.page_id = page_id
        page = self.db.get_page(page_id)
        self.scene.set_page_name(page["name"] if page else "")
        self.scene.set_archive_banner(None)   # 普通图纸：清除正式版顶部说明
        self.scene.load_elements(page["elements"] if page else [], self._resolve_part,
                                 page["wires"] if page else [])
        # 查找模式：切到哪一页就重放该页命中的绿色点画线（含该线束在该页的全部相连导线）
        if self._find_highlight:
            self.scene.set_find_highlight(self._find_highlight.get(page_id, set()))
        self._reload_dividers()
        self.refresh_device_list()
        self._refresh_cross_ref_tree()
        self.page_tree.current_page_id = page_id
        if self._find_win is not None:
            self._find_win.sync_page(page_id)
        self.center_stack.setCurrentIndex(1)
        # 进入画布：恢复左右侧边面板（欢迎页时隐藏）
        self.left_split.setVisible(True)
        self.dock_lib.setVisible(True)

    def _save_current_page(self):
        if self.current_page_id is None or self._archive_view is not None:
            return
        self.db.set_page_elements(self.current_page_id, self.scene.serialize())
        self.db.set_page_wires(self.current_page_id, self.scene.serialize_wires())
        self._mark_wire_nav_dirty()

    # ---------- 线束导航 ----------
    def _on_left_tab_changed(self, index):
        """切到“线束导航”页签时按最新线号重建。"""
        if self.left_tabs.widget(index) is getattr(self, "wire_nav", None):
            self._refresh_wire_nav()

    def _wire_number_index(self):
        """汇总全部页面已标注线号：{线号: {"count": 导线根数, "pages": [页面名, ...]}}。

        当前页可能尚未落盘，用画布实时导线覆盖；这里不能触发保存，避免递归。
        """
        index = {}
        if self.db is None:
            return index
        cur_wires = None
        if self.current_page_id is not None:
            cur_wires = self.scene.serialize_wires()
        for p in self.db.list_pages():
            rows = cur_wires if p.get("id") == self.current_page_id else (p.get("wires") or [])
            page_name = str(p.get("name") or "").strip()
            for w in rows or []:
                if not isinstance(w, dict) or w.get("aux_base"):
                    continue
                des = str(w.get("wire_designation") or "").strip()
                if not des:
                    continue
                info = index.setdefault(des, {"uids": set(), "raw": 0, "pages": []})
                uid = w.get("uid")
                if uid:
                    info["uids"].add(uid)
                else:
                    info["raw"] += 1
                if page_name and page_name not in info["pages"]:
                    info["pages"].append(page_name)
        return {des: {"count": len(info["uids"]) + info["raw"],
                      "pages": info["pages"]}
                for des, info in index.items()}

    def _refresh_wire_nav(self):
        if not hasattr(self, "wire_nav"):
            return
        self.wire_nav.rebuild(self._wire_number_index())
        self._wire_nav_dirty = False

    def _mark_wire_nav_dirty(self):
        """线号可能变化：标记待重建；页签正在显示则立即刷新。"""
        self._wire_nav_dirty = True
        if (getattr(self, "wire_nav", None) is not None
                and getattr(self, "left_tabs", None) is not None
                and self.left_tabs.currentWidget() is self.wire_nav):
            self._refresh_wire_nav()

    def _wire_prefixes(self):
        """全部已标注线号里出现过的前缀（有序去重），供标注对话框下拉。"""
        prefixes = set()
        for des in self._wire_number_index():
            m = re.match(r"^(.+?)(\d+)$", str(des))
            if m and m.group(1).strip():
                prefixes.add(m.group(1).strip())
        return sorted(prefixes) or ["W"]

    def _next_designation_number(self, prefix):
        """全部页面中同前缀编号最大值 +1（忽略空号与辅助接线），作为默认序号。"""
        prefix = str(prefix or "W").strip() or "W"
        num_re = re.compile(re.escape(prefix) + r"(\d+)$")
        cur_wires = None
        if self.current_page_id is not None:
            cur_wires = self.scene.serialize_wires()
        max_num = 0
        for p in self.db.list_pages():
            rows = cur_wires if p.get("id") == self.current_page_id else (p.get("wires") or [])
            for w in rows or []:
                if not isinstance(w, dict) or w.get("aux_base"):
                    continue
                m = num_re.match(str(w.get("wire_designation") or "").strip())
                if m:
                    max_num = max(max_num, int(m.group(1)))
        return max_num + 1

    def _designation_conflicts(self, des, exclude_uids=None):
        """返回占用了该线号的页面名列表（exclude_uids 内的导线不计，如本线束自己）。"""
        des = str(des or "").strip()
        if not des:
            return []
        exclude = set(exclude_uids or ())
        cur_wires = None
        if self.current_page_id is not None:
            cur_wires = self.scene.serialize_wires()
        pages = []
        for p in self.db.list_pages():
            rows = cur_wires if p.get("id") == self.current_page_id else (p.get("wires") or [])
            hit = any(isinstance(w, dict)
                      and w.get("uid") not in exclude
                      and str(w.get("wire_designation") or "").strip() == des
                      for w in (rows or []))
            if hit:
                page_name = str(p.get("name") or "").strip()
                if page_name and page_name not in pages:
                    pages.append(page_name)
        return pages

    # ---------- 存档 / 读档 ----------
    def _rebuild_archive_menu(self):
        """查阅正式版图纸子菜单：列出全部正式版记录（新→旧）。"""
        self.m_archive.clear()
        rows = self.db.list_page_archives() if self.db else []
        if not rows:
            a = self.m_archive.addAction("（暂无正式版图纸）")
            a.setEnabled(False)
            return
        for r in rows:
            a = self.m_archive.addAction(
                r.get("name") or i18n.trf("正式版 #{id}", id=r['id']))
            a.triggered.connect(
                lambda _=False, aid=r["id"]: self._open_archive_view(aid))

    def action_archive_page(self):
        """把当前图纸发布为正式版（只读快照，后续可查阅/覆盖）。"""
        if self.db is None or self.current_page_id is None:
            QMessageBox.information(self, "发布图纸为正式版", "请先打开一张图纸。")
            return
        if self._archive_view is not None:
            QMessageBox.information(self, "发布图纸为正式版",
                                    "查阅正式版图纸时不能发布，请先关闭查阅。")
            return
        page_name = self.scene.page_name or i18n.tr("当前图纸")
        r = QMessageBox.question(
            self, "发布图纸为正式版",
            i18n.trf("确定把 “{page}” 发布为正式版图纸吗？\n\n"
                     "发布后将生成只读快照，正式版图纸无法修改。", page=page_name))
        if r != QMessageBox.StandardButton.Yes:
            return
        self._save_current_page()
        aid = self.db.create_page_archive(self.current_page_id)
        if aid is None:
            QMessageBox.warning(self, "发布图纸为正式版", "发布失败。")
            return
        self.statusBar().showMessage(
            "当前图纸已发布为正式版。打开“文件 → 查阅正式版图纸”即可只读查看。", 8000)

    def _open_archive_view(self, archive_id):
        """查阅正式版图纸：只读查看（不能拖动/放置/连线/删除/修改）。"""
        arc = self.db.get_page_archive(archive_id)
        if arc is None:
            QMessageBox.warning(self, "查阅正式版图纸", "正式版图纸不存在或已被删除。")
            return
        if self._archive_view is None:
            self._save_current_page()
        self._archive_view = {"archive": arc, "page_id": arc["page_id"]}
        self.scene.set_mode("select")
        # 先置只读标志，load_elements 载入后会同步禁用新图元的拖动/选择
        self.scene.set_read_only(True)
        self.scene.page_id = arc["page_id"]
        self.scene.set_page_name(arc.get("name") or "")
        self.scene.set_archive_banner(arc.get("name") or "")
        self.scene.load_elements(arc.get("elements") or [], self._resolve_part,
                                 arc.get("wires") or [])
        self._refresh_archive_dividers(arc["page_id"])
        self.refresh_device_list()
        self._set_editing_enabled(False)
        self.act_archive_overwrite.setEnabled(True)
        self.act_archive_close.setEnabled(True)
        self._sync_undo_buttons()
        self.center_stack.setCurrentIndex(1)
        self.left_split.setVisible(True)
        self.dock_lib.setVisible(True)
        self.statusBar().showMessage(
            "查阅正式版图纸：只读不可修改。"
            "如需修改，请用“文件 → 将正式版图纸覆盖当前图纸”。", 0)

    def _refresh_archive_dividers(self, page_id):
        """读档视图的分界线：按存档所属图纸显示（不写数据库）。"""
        if page_id is None:
            self.scene.set_dividers([])
            return
        self.scene.set_dividers(self.db.list_page_dividers(page_id))

    def action_close_archive(self):
        """关闭查阅，返回当前图纸（当前图纸内容不受影响）。"""
        if self._archive_view is None:
            return
        page_id = self._archive_view.get("page_id")
        self._archive_view = None
        self.scene.set_read_only(False)
        self.scene.set_archive_banner(None)
        self._set_editing_enabled(True)
        self.act_archive_overwrite.setEnabled(False)
        self.act_archive_close.setEnabled(False)
        self._sync_undo_buttons()
        if page_id is not None:
            self.current_page_id = None    # 跳过保存，避免把存档内容写回
            self._switch_page(page_id)
        self.statusBar().showMessage(i18n.tr("已关闭查阅，返回当前图纸。"), 4000)

    def _exit_archive_view(self, reload_page=True):
        """内部退出查阅（不弹提示）；reload_page=True 时回到原图纸。"""
        if self._archive_view is None:
            return
        page_id = self._archive_view.get("page_id")
        self._archive_view = None
        self.scene.set_read_only(False)
        self.scene.set_archive_banner(None)
        self._set_editing_enabled(True)
        self.act_archive_overwrite.setEnabled(False)
        self.act_archive_close.setEnabled(False)
        self._sync_undo_buttons()
        if reload_page and page_id is not None:
            self.current_page_id = None
            self._switch_page(page_id)

    def _set_editing_enabled(self, on):
        """查阅正式版图纸期间禁用所有编辑入口；退出后恢复。"""
        for b in (getattr(self, "btn_line", None), getattr(self, "btn_cross", None),
                  getattr(self, "btn_find", None)):
            if b is None:
                continue
            b.setEnabled(on)
            if not on and b.isCheckable():
                b.setChecked(False)
        for b in getattr(self, "_toolbar_lock_widgets", []):
            b.setEnabled(on)
        for a in getattr(self, "_toolbar_actions", []):
            a.setEnabled(on)
        if hasattr(self, "device_list"):
            self.device_list.setDragEnabled(on)
        if hasattr(self, "view"):
            self.view.setAcceptDrops(on)
        self._sync_align_buttons()
        if not on:
            for b in getattr(self, "_align_btn_objs", []):
                b.setEnabled(False)
        self._sync_undo_buttons()

    def action_archive_overwrite(self):
        """把当前正式版图纸覆盖到当前图纸（会丢失最新内容，可撤销）。"""
        if self._archive_view is None:
            return
        arc = self._archive_view["archive"]
        page_id = arc["page_id"]
        page = self.db.get_page(page_id)
        if page is None:
            QMessageBox.warning(self, "覆盖", "找不到对应的当前图纸。")
            return
        ret = QMessageBox.warning(
            self, "将正式版图纸覆盖当前图纸",
            "确定要用该正式版图纸覆盖当前图纸吗？\n\n"
            "此操作会导致现有最新图纸内容全部消失。\n"
            "覆盖后仍可通过“撤销”（Ctrl+Z）恢复被覆盖的内容。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if ret != QMessageBox.StandardButton.Yes:
            return
        before = {"elements": page.get("elements") or [],
                  "wires": page.get("wires") or []}
        after = {"elements": arc.get("elements") or [],
                 "wires": arc.get("wires") or []}
        self.db.set_page_elements(page_id, after["elements"])
        self.db.set_page_wires(page_id, after["wires"])
        self._push_undo({"op": "archive_overwrite", "page_id": page_id,
                         "before": before, "after": after})
        # 覆盖后关闭查阅，显示被覆盖后的当前图纸
        self.current_page_id = None
        self._exit_archive_view(reload_page=False)
        self._switch_page(page_id)
        self.statusBar().showMessage(
            "已用正式版图纸覆盖当前图纸；如需恢复，请点击撤销（Ctrl+Z）。", 10000)

    # ---------- 分界线（柜内 / 柜外） ----------
    def _reload_dividers(self):
        if self.current_page_id is None:
            self.scene.set_dividers([])
            return
        self.scene.set_dividers(self.db.list_page_dividers(self.current_page_id))

    def _ensure_net(self):
        """连线时自动分配内部网络编号（"电位"不暴露给用户，仅用于并线分组）。"""
        return self.db.create_net("", self.current_page_id)

    def _on_cross_ref_clicked(self, wire_item, pos):
        """跨接模式下点击导线任意点：选择/输入连接名，在点击处生成跨接点标记。"""
        cur = wire_item.wire.get("cross_ref", "") or ""
        dlg = CrossRefDialog(cur, self._known_cross_names(), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = dlg.result_name()
        wire_item.wire["cross_ref"] = name or None
        if name:
            # 标记落在点击处：吸附到导线路径再对齐网格
            anchor = wire_item.nearest_on_path(pos)
            from .canvas import GRID
            wire_item.wire["cross_ref_pos"] = [
                round(anchor.x() / GRID) * GRID, round(anchor.y() / GRID) * GRID]
        wire_item.refresh()
        self.scene.mark_dirty()
        self._resolve_cross_nets()
        # 保持在跨接模式，可连续标注多个连接点；Esc 退出

    def _edit_cross_point(self, marker):
        """双击跨接点标记：修改名称（留空即删除该跨接点）。"""
        from .canvas import CrossRefPointItem
        if not isinstance(marker, CrossRefPointItem):
            return
        dlg = CrossRefDialog(marker.name, self._known_cross_names(), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = dlg.result_name()
        w = marker.wire
        if name:
            w["cross_ref"] = name
        else:
            w["cross_ref"] = None
            w.pop("cross_ref_pos", None)
        marker.wire_item.refresh()
        self.scene.mark_dirty()
        self._resolve_cross_nets()
        self._refresh_cross_ref_tree()

    def _known_cross_names(self):
        """已有跨接名称清单：跨接点名 + 跨接块点位规范名（跨接块名称.点名）。"""
        names = set()
        for page in self.db.list_pages():
            for w in page.get("wires", []):
                cr = w.get("cross_ref")
                if cr:
                    names.add(str(cr))
            for el in page.get("elements", []):
                if not (isinstance(el, dict) and el.get("type") == "cross_block"):
                    continue
                blk = el.get("name") or "跨接块"
                refs = el.get("pin_refs") if isinstance(el.get("pin_refs"), dict) else {}
                for i in range(int(el.get("points", 2) or 2)):
                    key = f"P{i + 1}"
                    label = refs.get(key) or key
                    names.add(f"{blk}.{label}")
                    if refs.get(key):
                        names.add(str(refs[key]))
        return sorted(names, key=lambda s: s.lower())

    def _resolve_cross_nets(self):
        """同名跨接点导线 + 跨接块点位 → 合并到同一 net_id。

        跨接块点位统一以“跨接块名称.点名”为规范名（点名 = 自定义名称或 P序号），
        导线跨接名与之相同即连通；点位自定义名称同时保留旧的按名称连通行为。
        """
        from .canvas import WireItem
        pages = self.db.list_pages()
        changed = []           # [(page_id, wire_uid, final_net)]
        groups = {}            # 跨接名称 -> [(page_id, wire_uid, net_id)]
        # ---- 跨接点：同名 cross_ref 的导线统一 net_id ----
        for page in pages:
            for w in page.get("wires", []):
                cr = w.get("cross_ref")
                if not cr:
                    continue
                groups.setdefault(str(cr), []).append(
                    (page["id"], w["uid"], w.get("net_id")))
        # ---- 跨接块：点位规范名（块名.点名）分组 ----
        blocks = {}   # uid -> (page_id, name, pin_refs)
        for page in pages:
            for el in page.get("elements", []):
                if isinstance(el, dict) and el.get("type") == "cross_block" and el.get("uid"):
                    refs = el.get("pin_refs")
                    blocks[el["uid"]] = (page["id"], el.get("name") or "跨接块",
                                         refs if isinstance(refs, dict) else {})
        for page in pages:
            for w in page.get("wires", []):
                for ref in (w.get("a"), w.get("b")):
                    if not isinstance(ref, dict):
                        continue
                    info = blocks.get(ref.get("el"))
                    if info is None:
                        continue
                    pin = ref.get("pin")
                    custom = (info[2] or {}).get(pin)
                    label = custom or pin
                    canonical = f"{info[1]}.{label}"
                    entry = (page["id"], w["uid"], w.get("net_id"))
                    groups.setdefault(canonical, []).append(entry)
                    if custom:
                        # 兼容旧行为：自定义名称本身也作为跨接名全局连通
                        groups.setdefault(str(custom), []).append(entry)

        def _merge(entries):
            if len(entries) < 2:
                return
            final_net = next((nid for _, _, nid in entries if nid is not None), None)
            if final_net is None:
                final_net = self.db.create_net("", entries[0][0])
            for pid, uid, _ in entries:
                self.db.set_wire_net(pid, uid, final_net)
                changed.append((pid, uid, final_net))

        for entries in groups.values():
            _merge(entries)
        # 同步更新当前页内存中的 wire 并刷新显示（避免 _save_current_page 覆盖）
        cur_page_wires = {it.wire.get("uid"): it
                          for it in self.scene.items() if isinstance(it, WireItem)}
        for pid, uid, net in changed:
            if pid == self.current_page_id and uid in cur_page_wires:
                cur_page_wires[uid].wire["net_id"] = net
                cur_page_wires[uid].refresh()
        self._refresh_cross_ref_tree()

    def _refresh_cross_ref_tree(self):
        """把所有页面的跨接点与跨接块汇总到图纸导航树（同名分组、注明所在页面）。"""
        entries = []
        for page in self.db.list_pages():
            for w in page.get("wires", []):
                cr = w.get("cross_ref")
                if cr:
                    entries.append({"name": cr, "page_id": page["id"],
                                    "page_name": page["name"], "wire_uid": w.get("uid")})
        self.page_tree.set_cross_refs(entries)
        blocks = []
        for page in self.db.list_pages():
            for el in page.get("elements", []):
                if isinstance(el, dict) and el.get("type") == "cross_block" and el.get("uid"):
                    refs = el.get("pin_refs") if isinstance(el.get("pin_refs"), dict) else {}
                    n = int(el.get("points", 2) or 2)
                    summary = " · ".join(
                        (refs.get(f"P{i + 1}") or f"P{i + 1}") for i in range(n))
                    blocks.append({"name": el.get("name") or "跨接块",
                                   "page_id": page["id"], "page_name": page["name"],
                                   "uid": el["uid"], "points": n, "summary": summary})
        self.page_tree.set_cross_blocks(blocks)

    def _jump_to_cross_block(self, page_id, name):
        """双击导航树中的跨接块：切换到对应页面并定位/选中该方块。"""
        from .canvas import CrossBlockItem
        if page_id != self.current_page_id:
            self._switch_page(page_id)
        if self.scene.mode == "place":
            self.scene.set_pending_device(None, None)   # 仅退出放置；画线/跨接模式保持
        self.page_tree.select_cross_block(page_id, name)
        target = None
        for it in self.scene.items():
            if isinstance(it, CrossBlockItem) and it.block_name == name:
                target = it
                break
        if target is not None:
            self.scene.clearSelection()
            target.setSelected(True)
            self.view.centerOn(target)

    def _edit_cross_block(self, block_item):
        """双击/新建跨接块：设置名称、点位数、尺寸、点距与每点跨接名称。"""
        if not isinstance(block_item, CrossBlockItem):
            return
        el = block_item.element
        dlg = CrossBlockDialog(block_item.block_name,
                               int(el.get("points", 2) or 2),
                               float(el.get("w", 100.0)), float(el.get("h", 60.0)),
                               float(el.get("spacing", 40.0)),
                               block_item.pin_refs(),
                               el.get("bg_color") or "",
                               self._known_cross_names(),
                               el.get("label_offsets"), self,
                               show_name=block_item.show_name(),
                               spec_text=(el.get("spec_text") if "spec_text" in el
                                          else None),
                               pin_radius=block_item.pin_radius,
                               pin_color=el.get("pin_color") or "",
                               pin_connected=el.get("pin_color_connected") or "",
                               hidden_labels=list(block_item.hidden_labels()))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        (name, points, w, h, spacing, pin_refs, bg, label_offsets,
         text_opts) = dlg.result_values()
        el["name"] = name
        el["points"] = points
        el["w"] = w
        el["h"] = h
        el["spacing"] = spacing
        el["pin_refs"] = pin_refs or None
        el["bg_color"] = bg or None
        el["label_offsets"] = label_offsets or None
        # 文字内容（可编辑/可删除）、点位大小与连接前后颜色
        el["show_name"] = bool(text_opts.get("show_name", True))
        el["spec_text"] = text_opts.get("spec_text") or ""
        el["pin_radius"] = float(text_opts.get("pin_radius") or 3.5)
        el["pin_color"] = text_opts.get("pin_color") or None
        el["pin_color_connected"] = text_opts.get("pin_color_connected") or None
        el["hide_point_labels"] = text_opts.get("hide_point_labels") or None
        block_item.prepareGeometryChange()
        block_item.update()
        self.scene.mark_dirty()
        self._resolve_cross_nets()
        named = i18n.tr("，").join(f"{k}={v}" for k, v in (pin_refs or {}).items())
        if named:
            tip = i18n.trf("（自定义连通：{named}）", named=named)
        else:
            tip = i18n.trf("（不同图纸同名跨接块的 P1..P{points} 自动连通）",
                           points=points)
        self.statusBar().showMessage(
            i18n.trf("跨接块 “{name}” 已保存 {tip}", name=name, tip=tip), 6000)

    def _edit_text_note(self, item):
        """新建/双击文字备注：编辑内容与字体/字号/颜色/旋转；内容留空则删除该备注。"""
        if not isinstance(item, TextNoteItem):
            return
        before = self.scene.page_state()
        dlg = TextNoteDialog(
            item.element.get("text", ""),
            item.element.get("font", ""),
            float(item.element.get("size") or TextNoteItem.DEFAULT_SIZE),
            item.element.get("color") or "#212121",
            float(item.element.get("rotation") or 0.0),
            self)
        # 新建备注时弹出：取消则删除这条尚未编辑的备注
        if not dlg.exec():
            if getattr(item, "_is_new", False):
                self.scene.removeItem(item)
                self.scene.mark_dirty()
                self.scene.push_page_undo(before, "新建文字")
            return
        text, font, color, size, rotation = dlg.result_values()
        item._is_new = False
        if not text:
            self.scene.removeItem(item)
        else:
            item.set_text(text)
            item.set_style(font=font, color=color, size=size, rotation=rotation)
        self.scene.mark_dirty()
        self.scene.push_page_undo(before, "编辑文字")

    def _jump_to_cross_ref(self, page_id, name, wire_uid):
        """双击导航树中的跨接点：切换到对应页面并定位/选中该导线。
        不改变当前缩放比例，也不打断画线 / 跨接模式。"""
        from .canvas import WireItem
        if page_id != self.current_page_id:
            self._switch_page(page_id)
        if self.scene.mode == "place":
            self.scene.set_pending_device(None, None)   # 仅退出放置；画线/跨接模式保持
        # 导航树已重建，重新选中对应节点并保持展开（不缩回）
        self.page_tree.select_cross_ref(page_id, name, wire_uid)
        target = None
        for it in self.scene.items():
            if isinstance(it, WireItem) and it.wire.get("uid") == wire_uid:
                target = it
                break
        if target is None:
            for it in self.scene.items():
                if isinstance(it, WireItem) and it.wire.get("cross_ref") == name:
                    target = it
                    break
        if target is not None:
            self.scene.clearSelection()
            target.setSelected(True)
            self.view.centerOn(target)

    def _wire_component(self, seed_uid, seed_page_id=None):
        """返回与种子导线连通的全部导线（跨页、含跨接块点位），并查集实现。

        连通判定（只认当前几何与显式声明，不再用历史 net_id）：
          1) 同一跨接名称 cross_ref；
          2) 跨接块点位规范名 “块名.点名” 相同（点位自定义名也单独连通）；
          3) 同一页面内几何相连：端点重合、端点落在另一根线路径上（≤3px），
             或两线共线重叠；单纯十字交叉不算连通（两根线相互独立）。
        """
        from .canvas import _dist_to_polyline, _polyline_overlaps
        rows = [w for w in self.db.list_all_wires() if w.get("wire_uid")]
        if not rows:
            return []
        parent = list(range(len(rows)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(i, j):
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri

        def union_groups(groups):
            for idxs in groups.values():
                idxs = list(idxs)
                for j in idxs[1:]:
                    union(idxs[0], j)

        # ---- 1) 跨接名称 ----
        cr_groups = {}
        for i, w in enumerate(rows):
            cr = w.get("cross_ref")
            if cr:
                cr_groups.setdefault(str(cr), set()).add(i)
        union_groups(cr_groups)
        # ---- 2) 跨接块规范名 ----
        blocks = {}
        for page in self.db.list_pages():
            for el in page.get("elements", []):
                if (isinstance(el, dict) and el.get("type") == "cross_block"
                        and el.get("uid")):
                    refs = el.get("pin_refs")
                    blocks[str(el["uid"])] = (el.get("name") or "跨接块",
                                              refs if isinstance(refs, dict) else {})
        canon_groups = {}
        for i, w in enumerate(rows):
            for k in ("a", "b"):
                el_uid = w.get(f"{k}_el")
                if not el_uid:
                    continue
                pin = w.get(f"{k}_pin")
                info = blocks.get(str(el_uid))
                if info is None:
                    continue
                custom = info[1].get(pin)
                label = custom or pin
                canon_groups.setdefault(f"{info[0]}.{label}", set()).add(i)
                if custom:
                    canon_groups.setdefault(str(custom), set()).add(i)
        union_groups(canon_groups)
        # ---- 3) 同页几何连通（端点重合 / 端点落在路径上 / 任意相交） ----
        by_page = {}
        for i, w in enumerate(rows):
            pts = w.get("points") or []
            if len(pts) < 2:
                continue
            try:
                poly = [QPointF(float(p[0]), float(p[1])) for p in pts]
            except (TypeError, ValueError, IndexError):
                continue
            by_page.setdefault(w.get("page_id"), []).append((i, poly))
        for items in by_page.values():
            for x in range(len(items)):
                i, pi = items[x]
                for y in range(x + 1, len(items)):
                    j, pj = items[y]
                    if find(i) == find(j):
                        continue
                    if (_dist_to_polyline(pj, pi[0]) <= 3.0
                            or _dist_to_polyline(pj, pi[-1]) <= 3.0
                            or _dist_to_polyline(pi, pj[0]) <= 3.0
                            or _dist_to_polyline(pi, pj[-1]) <= 3.0
                            # 共线重叠 → 同一根线；十字交叉不算
                            or bool(_polyline_overlaps(pi, pj))):
                        union(i, j)
        seed_idx = None
        for i, w in enumerate(rows):
            if w.get("wire_uid") == seed_uid and w.get("page_id") == seed_page_id:
                seed_idx = i
                break
        if seed_idx is None:
            for i, w in enumerate(rows):
                if w.get("wire_uid") == seed_uid:
                    seed_idx = i
                    break
        if seed_idx is None:
            return []
        root = find(seed_idx)
        return [rows[i] for i in range(len(rows)) if find(i) == root]

    def _find_wire_by_designation(self, des):
        """线束导航双击线号：定位到该线号所在导线，并复用查找窗口的绿色高亮。"""
        des = str(des or "").strip()
        if not des:
            return
        self._save_current_page()      # 当前页可能刚画完尚未落盘
        if des not in self._wire_number_index():
            QMessageBox.information(self, "线束导航",
                                    i18n.trf("未找到线号 {des}", des=des))
            return
        # 再扫一遍页面数据：该线号在每页对应的导线 uid
        hits = {}
        cur_wires = None
        if self.current_page_id is not None:
            cur_wires = self.scene.serialize_wires()
        for p in self.db.list_pages():
            pid = p.get("id")
            rows = cur_wires if pid == self.current_page_id else (p.get("wires") or [])
            for w in rows or []:
                if not isinstance(w, dict) or w.get("aux_base"):
                    continue
                if str(w.get("wire_designation") or "").strip() != des:
                    continue
                uid = w.get("uid")
                if uid:
                    hits.setdefault(pid, set()).add(uid)
        page_ids = {pid for pid in hits if pid is not None}
        if not page_ids:
            QMessageBox.information(self, "线束导航",
                                    i18n.trf("未找到线号 {des}", des=des))
            return
        self._find_highlight = {pid: set(uids) for pid, uids in hits.items()}
        self.page_tree.set_find_pages(page_ids)
        target_pid = (self.current_page_id if self.current_page_id in page_ids
                      else sorted(page_ids)[0])
        if target_pid != self.current_page_id:
            self._switch_page(target_pid)      # 切页时重放该页绿色高亮
        else:
            self.scene.set_find_highlight(self._find_highlight.get(target_pid, set()))
        self._open_find_window()
        self._apply_find_lock("window")
        if self._find_win is not None:
            self._find_win.set_find(des, page_ids)
            item = None
            for it in self.scene.items():
                if (isinstance(it, WireItem)
                        and str(it.wire.get("wire_designation") or "").strip() == des):
                    item = it
                    break
            if item is not None:
                self._find_win.view.centerOn(item)
        self.statusBar().showMessage(
            i18n.trf("线束导航：定位线号 {des}（命中 {n} 个页面）",
                     des=des, n=len(page_ids)), 5000)

    def _on_wire_found(self, wire_item):
        """查找模式点击导线：按电气/几何连通性（含跨页跨接、跨接块点位）汇总整束导线。"""
        uid = wire_item.wire.get("uid")
        self._save_current_page()      # 当前页可能刚画完尚未落盘
        entries = self._wire_component(uid, self.current_page_id)
        if not entries:
            entries.append({"page_id": self.current_page_id,
                            "page_name": self.scene.page_name,
                            "wire_uid": uid, "label": "当前位置"})
        title = (wire_item.wire.get("wire_designation")
                 or wire_item.wire.get("cross_ref") or "导线")
        # 命中页面节点与当前页面上全部相连导线一起变绿
        page_ids = {e["page_id"] for e in entries if e.get("page_id") is not None}
        page_ids.add(self.current_page_id)
        uids_current = {e.get("wire_uid") for e in entries
                        if e.get("page_id") == self.current_page_id
                        and e.get("wire_uid")}
        uids_current.add(uid)
        # 当前页以画布实时几何再补一遍（引脚到引脚的导线没有保存折点，避免漏识别）
        try:
            for w in wire_item._connected_wires():
                wid = w.wire.get("uid")
                if wid:
                    uids_current.add(wid)
        except Exception:
            pass
        # 命中导线按页面保存：该线束连到的每一页都记下对应导线，切页时重放绿色点画线
        self._find_highlight = {}
        for e in entries:
            pid, wid = e.get("page_id"), e.get("wire_uid")
            if pid is None or not wid:
                continue
            self._find_highlight.setdefault(pid, set()).add(wid)
        self._find_highlight.setdefault(self.current_page_id, set()).update(uids_current)
        self.page_tree.set_find_pages(page_ids)
        self.scene.set_find_highlight(uids_current)
        # 点到导线后才弹出独立查找窗口（只保留导航 + 图纸，命中处绿色）
        self._open_find_window()
        self._apply_find_lock("window")     # 查找窗口打开后，主窗口整体禁止操作
        if self._find_win is not None:
            self._find_win.set_find(title, page_ids)
            self._find_win.view.centerOn(wire_item)
        self.statusBar().showMessage(i18n.trf(
            "查找 “{title}”：命中 {pages} 个页面、{wires} 段相连导线"
            "（导航与导线绿色显示）",
            title=title, pages=len(page_ids), wires=len(entries)), 6000)

    def refresh_device_list(self):
        """重建元件列表；异常时也保证恢复重绘（避免列表“冻住”后看不到任何更新）。"""
        # 点位红/绿状态一律按当前场景实时重建：先让“已连接”缓存失效，避免读到旧状态
        try:
            self.scene._pin_conn_cache = None
        except Exception:
            pass
        try:
            self._fill_device_list()
        finally:
            self.device_list.setUpdatesEnabled(True)

    def _fill_device_list(self):
        """元件列表：柜子为顶层节点，每个柜子下分柜内/柜外零部件两组；
        无柜子项目则只有一个顶层节点、零部件平铺；每个零部件下方自动列出其设备的
        插头子节点，拖动插头即可单独放置到图纸。"""
        self.device_list.setUpdatesEnabled(False)
        expanded_state = self._capture_tree_expanded()
        self.device_list.clear()
        self._grid_rows = []
        self._pin_arm_chip = None   # 点位方块随列表重建，旧控件指针作废
        parts = self.db.list_project_parts()
        placed = self._placed_keys_on_current()   # 当前页已放置的 (part_id, connector_id, pin_id|None)
        if self._project_mode() == "none":
            # 无柜子项目：零部件直接平铺在“无柜子项目”节点下，不区分柜内/柜外
            self._fill_device_list_none(parts, placed, expanded_state)
            return
        none_id = self.db.get_none_cabinet_id()
        # 有柜子模式：只遍历普通柜子，排除“无柜子项目”记录
        cabinets = [c for c in self.db.list_cabinets() if c["id"] != none_id]
        if not cabinets:
            # 尚无柜子：提示用户右键新建柜子或无柜子项目
            tip = QTreeWidgetItem([i18n.tr("（暂无柜子：在此右键 → 新建柜子 / 新建无柜子项目…）"),
                                   "", "", "", ""])
            tip.setData(0, Qt.ItemDataRole.UserRole, {"type": "empty"})
            tip.setFlags(tip.flags() & ~Qt.ItemFlag.ItemIsSelectable & ~Qt.ItemFlag.ItemIsDragEnabled)
            tip.setForeground(0, QColor("#9e9e9e"))
            self.device_list.addTopLevelItem(tip)
            # 空工程也要应用保存的列宽：否则重启后列宽看起来“回到默认”
            self._apply_device_cols()
            self.device_list.setUpdatesEnabled(True)
            return
        for cab in cabinets:
            citem = QTreeWidgetItem([cab["name"], cab["name"], cab.get("code") or "",
                                     "", i18n.tr("柜子")])
            citem.setData(0, Qt.ItemDataRole.UserRole, {"type": "cabinet", "id": cab["id"]})
            f = citem.font(0)
            f.setBold(True)
            citem.setFont(0, f)
            self.device_list.addTopLevelItem(citem)
            # 柜本体设备的插头（重载/多针插头）：作为柜子节点的子节点，可直接拖入图纸
            body = next((p for p in parts
                         if p.get("kind") == "cabinet" and p.get("cabinet_id") == cab["id"]
                         and p.get("link_cabinet_id") == cab["id"]), None)
            if body and body.get("device_id"):
                self._add_connector_children(citem, body, placed)
            for key, title in (("cabinet", "柜内零部件"), ("field", "柜外零部件")):
                # 柜本体零部件不进入柜内/柜外列表，通过柜子右键“放置柜本体”使用
                group = [p for p in parts
                         if p.get("cabinet_id") == cab["id"] and p.get("mounting") == key
                         and not (p.get("kind") == "cabinet"
                                  and p.get("link_cabinet_id") == cab["id"])]
                gitem = self._new_group_item(
                    i18n.tr(title),
                    {"type": "mount", "cabinet_id": cab["id"], "mounting": key})
                citem.addChild(gitem)
                # 有零部件文件夹时按文件夹归类展示，未归类的排在最后
                folders = self.db.list_part_folders(cab["id"], key)
                if folders:
                    by_folder = {f["id"]: [] for f in folders}
                    unclassified = []
                    for p in group:
                        fid = p.get("part_folder_id")
                        (by_folder[fid] if fid in by_folder else unclassified).append(p)
                    for f in folders:
                        fitem = self._new_group_item(
                            f["name"],
                            {"type": "folder", "id": f["id"], "cabinet_id": cab["id"],
                             "mounting": key})
                        gitem.addChild(fitem)
                        for p in by_folder[f["id"]]:
                            self._add_part_node(fitem, p, cab["id"], placed)
                    if unclassified:
                        uitem = self._new_group_item(
                            i18n.tr("未分类"),
                            {"type": "mount", "cabinet_id": cab["id"], "mounting": key})
                        gitem.addChild(uitem)
                        for p in unclassified:
                            self._add_part_node(uitem, p, cab["id"], placed)
                else:
                    for p in group:
                        self._add_part_node(gitem, p, cab["id"], placed)
            citem.setExpanded(True)
        self._restore_tree_expanded(expanded_state)
        # 列宽：沿用用户拖动后的保存值（无论列表是否有内容都会应用）
        self._apply_device_cols()
        # 点位网格行撑满列表宽度并贴左侧
        self.device_list.set_grid_rows(self._grid_rows)
        self._fit_parts_default_width()
        self.device_list.setUpdatesEnabled(True)

    def _fill_device_list_none(self, parts, placed, expanded_state):
        """无柜子项目：一个顶层柜子节点，零部件直接平铺其下，不区分柜内/柜外。"""
        none_id = self.db.get_none_cabinet_id()
        parent_item = None
        if none_id is not None:
            cab = self.db.get_cabinet(none_id) or {}
            none_title = i18n.tr("无柜子项目")
            citem = QTreeWidgetItem([cab.get("name") or none_title,
                                     cab.get("name") or "", "", "", none_title])
            citem.setData(0, Qt.ItemDataRole.UserRole,
                          {"type": "cabinet", "id": none_id})
            f = citem.font(0)
            f.setBold(True)
            citem.setFont(0, f)
            self.device_list.addTopLevelItem(citem)
            citem.setExpanded(True)
            parent_item = citem
        # 无柜子项目记录缺失（异常数据）时回退为顶层平铺，保证列表可用
        root = parent_item if parent_item is not None \
            else self.device_list.invisibleRootItem()
        shown = 0
        for p in parts:
            if p.get("kind") == "cabinet":
                continue        # 柜本体记录不作为零部件平铺显示
            shown += 1
            self._add_part_node(root, p, none_id, placed)
        if shown == 0:
            tip = QTreeWidgetItem(
                [i18n.tr("（暂无零部件：右键 → 新建零部件…）"), "", "", "", ""])
            tip.setData(0, Qt.ItemDataRole.UserRole, {"type": "empty"})
            tip.setFlags(tip.flags() & ~Qt.ItemFlag.ItemIsSelectable
                         & ~Qt.ItemFlag.ItemIsDragEnabled)
            tip.setForeground(0, QColor("#9e9e9e"))
            if parent_item is not None:
                parent_item.addChild(tip)
            else:
                self.device_list.addTopLevelItem(tip)
        self._restore_tree_expanded(expanded_state)
        self._apply_device_cols()
        self.device_list.set_grid_rows(self._grid_rows)
        self._fit_parts_default_width()
        self.device_list.setUpdatesEnabled(True)

    def _fit_parts_default_width(self):
        """默认布局下自适应元件列表宽度：保证最宽的点位网格（4 个点位一行）完整可见。"""
        if self._layout_saved:
            return      # 用户已保存过宽度 → 尊重用户设置
        need = 210
        for it in self._grid_rows:
            wid = self.device_list.itemWidget(it, 0)
            if wid is not None:
                need = max(need, wid.sizeHint().width() + 40)
        sizes = self.main_split.sizes()
        if len(sizes) >= 2 and sizes[0] < need:
            total = max(sum(sizes), need + 300)
            self.main_split.setSizes([need, max(300, total - need)])

    # ---------- 布局尺寸持久化 ----------
    def _restore_ui_layout(self):
        """恢复上次保存的分隔条尺寸与元件列表列宽。"""
        s = QSettings()
        st = s.value("ui/main_split", type=QByteArray)
        if isinstance(st, QByteArray) and not st.isEmpty():
            self.main_split.restoreState(st)
        st = s.value("ui/left_split", type=QByteArray)
        if isinstance(st, QByteArray) and not st.isEmpty():
            self.left_split.restoreState(st)
        # 显式像素尺寸兜底：避免个别环境下 saveState 失效导致宽度回到默认
        main_px = self._parse_cols(s.value("ui/main_split_sizes"))
        if main_px and len(main_px) >= 2 and all(x > 0 for x in main_px[:2]):
            self.main_split.setSizes(main_px)
        left_px = self._parse_cols(s.value("ui/left_split_sizes"))
        if left_px and all(x > 0 for x in left_px):
            self.left_split.setSizes(left_px)
        # 是否已有用户保存过的布局：有则以用户值为准，不再自动调整默认宽度
        main_state = s.value("ui/main_split", type=QByteArray)
        self._layout_saved = bool(
            main_px or (isinstance(main_state, QByteArray) and not main_state.isEmpty()))
        self._device_cols = self._parse_cols(s.value("ui/device_cols"))
        self._device_header = s.value("ui/device_header", type=QByteArray)

    @staticmethod
    def _parse_cols(raw):
        """列宽配置解析：注册表返回 list，ini 返回 "a, b, c" 字符串。"""
        if raw is None:
            return None
        if isinstance(raw, str):
            raw = raw.split(",")
        cols = []
        for c in raw:
            try:
                cols.append(int(str(c).strip()))
            except ValueError:
                cols.append(0)
        return cols or None

    @staticmethod
    def _int_setting(key, default, lo=None, hi=None):
        """读取整型设置并钳制到 [lo, hi]，异常时回退默认值。"""
        try:
            val = int(QSettings().value(key, default))
        except (TypeError, ValueError):
            val = int(default)
        if lo is not None:
            val = max(lo, val)
        if hi is not None:
            val = min(hi, val)
        return val

    def _set_parts_view_settings(self, icon_margin, tree_indent, persist=True):
        """应用元件列表显示设置：点位图标左侧距离 + 层级缩进。"""
        margin = max(0, min(60, int(icon_margin)))
        indent = max(0, min(60, int(tree_indent)))
        self._parts_icon_margin = margin
        self._parts_indent = indent
        self.device_list.left_margin = margin
        self.device_list.setIndentation(indent)
        self.device_list._fit_grid_rows()
        if persist:
            s = QSettings()
            s.setValue("ui/parts_icon_margin", margin)
            s.setValue("ui/parts_indent", indent)

    def _apply_font_size(self, size, persist=True):
        """应用全局字体大小（8-24 pt）：更新应用默认字体并同步未自定义字体的控件。"""
        size = max(8, min(24, int(size)))
        self._font_size = size
        app = QApplication.instance()
        if app is not None:
            try:
                base = QFont(app.font())
                base.setPointSize(size)
                app.setFont(base)
            except RuntimeError:
                base = None
            if base is not None:
                # 仅调整仍继承默认字体的控件；设置了自有字体的控件保持不变
                for w in app.allWidgets():
                    try:
                        if w.testAttribute(Qt.WidgetAttribute.WA_SetFont):
                            continue
                        f = QFont(w.font())
                        if f.pointSize() != size:
                            f.setPointSize(size)
                            w.setFont(f)
                    except (RuntimeError, TypeError):
                        continue
        if persist:
            QSettings().setValue("ui/font_size", size)
        # 字号变化后按新字号重建列表（初始化阶段属性可能尚未就绪）
        try:
            self.refresh_device_list()
        except Exception:
            pass
        try:
            self.page_tree.reload()
        except Exception:
            pass

    def _save_ui_layout(self, *_):
        """拖动分隔条后实时保存（左面板 / 图纸导航 / 画布 的相对尺寸）。"""
        s = QSettings()
        s.setValue("ui/main_split", self.main_split.saveState())
        s.setValue("ui/left_split", self.left_split.saveState())
        # 同时保存显式像素尺寸：saveState 在个别环境可能失效，像素值作为兜底
        s.setValue("ui/main_split_sizes", self.main_split.sizes())
        s.setValue("ui/left_split_sizes", self.left_split.sizes())

    def _save_toolbar_state(self, *_):
        """保存工具栏摆放位置（拖动到哪一行 / 上下边缘 / 浮动窗口）。"""
        QSettings().setValue("ui/toolbar_state", self.saveState())

    def _save_toolbar_order(self, *_):
        """保存顶部操作栏的条目顺序（每个分类都可单独拖动换位）。"""
        s = QSettings()
        s.setValue("ui/toolbar_order_main", self.main_toolbar.order_keys())
        s.setValue("ui/toolbar_order_wire", self.wire_toolbar.order_keys())

    def _apply_saved_toolbar_orders(self):
        """按保存的 key 顺序重排两个工具栏；没有保存值时保持默认顺序。"""
        for tb, key in ((self.main_toolbar, "ui/toolbar_order_main"),
                        (self.wire_toolbar, "ui/toolbar_order_wire")):
            keys = QSettings().value(key, [])
            if isinstance(keys, str):
                keys = [keys]
            if keys:
                keys = [str(k) for k in keys]
                # 新增的“正交模式”按钮：旧保存顺序里没有时插到“画线”后面
                if tb is self.main_toolbar and "ortho" not in keys and "line" in keys:
                    keys.insert(keys.index("line") + 1, "ortho")
                tb.apply_order(keys)
            if tb is self.main_toolbar:
                # 线束图 / 电柜面板开孔 / 电柜端子布置：始终固定在操作栏最右侧
                tb.move_keys_to_end(("harness", "cabinet_open", "cabinet_arrange"))

    def _restore_toolbar_state(self):
        """启动时恢复工具栏摆放：只恢复位置，不恢复显隐（避免工具栏意外消失）。"""
        st = QSettings().value("ui/toolbar_state", type=QByteArray)
        if isinstance(st, QByteArray) and not st.isEmpty():
            self.restoreState(st)
        # 工具栏永远可见；恢复后若被旧状态隐藏则重新显示
        for tb in (getattr(self, "main_toolbar", None), getattr(self, "wire_toolbar", None)):
            if tb is not None and not tb.isVisible() and not tb.isFloating():
                tb.setVisible(True)

    def _reset_window_layout(self):
        """恢复窗口初始布局：工具栏回顶部、左右面板回到默认宽度。"""
        s = QSettings()
        for key in ("ui/main_split", "ui/main_split_sizes",
                    "ui/left_split", "ui/left_split_sizes",
                    "ui/toolbar_state", "ui/device_cols", "ui/device_header",
                    "ui/toolbar_order_main", "ui/toolbar_order_wire"):
            s.remove(key)
        # 工具栏：重新加入顶部区域即可回到默认位置（浮动窗口也会被重新停靠）
        for tb, area in ((getattr(self, "main_toolbar", None), Qt.ToolBarArea.TopToolBarArea),
                         (getattr(self, "wire_toolbar", None), Qt.ToolBarArea.TopToolBarArea)):
            if tb is None:
                continue
            self.addToolBar(area, tb)
            tb.setVisible(True)
            tb.reset_order()        # 条目顺序也回到构建时的默认顺序
        # 右侧设备库停靠面板回右侧
        if getattr(self, "dock_lib", None) is not None:
            self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_lib)
        # 左右分隔条恢复默认比例
        self.main_split.setSizes([320, 900])
        self.left_split.setSizes([240, 420])
        self._layout_saved = False
        # 元件列表列宽回自动计算
        self._device_cols = None
        self._device_header = None
        self.refresh_device_list()
        # 欢迎页隐藏侧边面板，编辑页再显示
        if self.center_stack.currentIndex() == 0:
            self.left_split.setVisible(False)
            self.dock_lib.setVisible(False)
        self.statusBar().showMessage(i18n.tr("窗口布局已恢复初始位置"), 4000)

    def _save_device_cols(self, *_):
        """元件列表列宽变化后实时保存（像素宽度 + 表头状态双份）。"""
        cols = [self.device_list.columnWidth(c)
                for c in range(self.device_list.columnCount())]
        self._device_cols = cols
        s = QSettings()
        s.setValue("ui/device_cols", cols)
        # 表头状态同时保存：可保留列宽/列顺序，像素值作为兜底
        try:
            self._device_header = self.device_list.header().saveState()
            s.setValue("ui/device_header", self._device_header)
        except Exception:
            pass

    def _apply_device_cols(self):
        """应用保存的列宽（表头状态优先，像素宽度兜底；无保存值时自动适应内容）。"""
        n = self.device_list.columnCount()
        cols = self._device_cols
        if cols and len(cols) != n:
            cols = None            # 列数变化（旧保存值错位）→ 忽略旧值
        st = getattr(self, "_device_header", None)
        if not cols and isinstance(st, QByteArray) and not st.isEmpty():
            if self.device_list.header().restoreState(st):
                cols = [self.device_list.columnWidth(c) for c in range(n)]
        if cols:
            for c in range(n):
                if c < len(cols) and int(cols[c]) > 0:
                    self.device_list.setColumnWidth(c, int(cols[c]))
            return
        for c in range(n):
            self.device_list.resizeColumnToContents(c)
            if self.device_list.columnWidth(c) > 200:
                self.device_list.setColumnWidth(c, 200)
        self._save_device_cols()

    @staticmethod
    def _tree_node_key(data):
        """元件列表节点的稳定标识（用于重建后恢复展开/收起状态）。"""
        if not isinstance(data, dict):
            return None
        t = data.get("type")
        if t == "cabinet":
            return f"cab:{data.get('id')}"
        if t == "mount":
            return f"mount:{data.get('cabinet_id')}:{data.get('mounting')}"
        if t == "folder":
            return f"folder:{data.get('id')}"
        if t == "part":
            return f"part:{data.get('id')}"
        if t == "connector":
            return f"conn:{data.get('part_id')}:{data.get('connector_id')}"
        return None

    def _capture_tree_expanded(self):
        """记录当前展开状态：{节点键: 是否展开}。"""
        state = {}

        def walk(item):
            key = self._tree_node_key(item.data(0, Qt.ItemDataRole.UserRole))
            if key is not None:
                state[key] = item.isExpanded()
            for i in range(item.childCount()):
                walk(item.child(i))

        for i in range(self.device_list.topLevelItemCount()):
            walk(self.device_list.topLevelItem(i))
        return state

    def _restore_tree_expanded(self, state):
        """重建后恢复展开状态；新增节点按默认规则（分组节点默认收起）。"""
        default_open = ("cabinet", "mount", "folder", "part", "connector")

        def walk(item):
            data = item.data(0, Qt.ItemDataRole.UserRole)
            key = self._tree_node_key(data)
            if item.childCount():
                if key is not None and key in state:
                    item.setExpanded(state[key])
                else:
                    item.setExpanded((data or {}).get("type") in default_open)
            for i in range(item.childCount()):
                walk(item.child(i))

        for i in range(self.device_list.topLevelItemCount()):
            walk(self.device_list.topLevelItem(i))

    def _add_part_node(self, parent_item, p, cabinet_id, placed):
        """在（分组/文件夹）节点下添加一个零部件节点，并生成其插头/引脚子节点。"""
        is_link = p.get("kind") == "cabinet"
        model = (p.get("link_cabinet_name") or "") if is_link \
            else (p.get("part_number") or "")
        remark = p.get("remark") or (i18n.tr("引用的柜子") if is_link else "")
        # 第二列 = 设备库中的设备名称（不是项目零部件名称）
        dev_id = self._part_device_id(p)
        full_dev = {}
        if dev_id:
            try:
                _p2, full_dev = self._resolve_part(p["id"])
                full_dev = full_dev or {}
            except Exception:
                full_dev = {}
        device_name = str(full_dev.get("name") or "")
        # 第三列仅显示零部件型号；第四列（插头型号）留给下面的插头节点
        item = QTreeWidgetItem([p["name"], device_name, model, "", remark])
        item.setData(0, Qt.ItemDataRole.UserRole,
                     {"type": "part", "id": p["id"], "cabinet_id": cabinet_id})
        # 零部件本身不可拖动（只允许拖动其插头 / 端子点位）
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
        # 未添加到图纸 → 红色；插头或端子点位全部放置后才 → 绿色
        part_placed = False
        if dev_id:
            category = full_dev.get("category")
            conns = full_dev.get("connectors", [])
            if category in PIN_LEVEL_CATEGORIES:
                # 引脚级类别：所有引脚点位都放置后视为已添加
                keys = []
                for c in conns:
                    keys.extend((c["id"], pp["id"]) for pp in c.get("pins", []))
                if keys and all((p["id"], cid0, pid0) in placed
                                for cid0, pid0 in keys):
                    part_placed = True
            else:
                conn_ids = [c["id"] for c in conns]
                if conn_ids:
                    if all((p["id"], cid, None) in placed for cid in conn_ids):
                        part_placed = True
                elif (p["id"], None, None) in placed:
                    # 无插头的普通零部件：按整件放置的记录判断
                    part_placed = True
        color = QColor("#2e7d32") if part_placed else QColor("#c62828")
        for c in range(self.device_list.columnCount()):
            item.setForeground(c, color)
        parent_item.addChild(item)
        # 零部件下自动生成插头子节点（来自其关联设备），拖动即放置
        self._add_connector_children(item, p, placed)
        return item

    def _part_device_id(self, part):
        """零部件的设备 id；柜子引用使用被引用柜子的柜本体设备（实时跟随设备库更新）。"""
        did = part.get("device_id")
        if not did and part.get("kind") == "cabinet" and part.get("link_cabinet_id"):
            did = self.db.get_cabinet_body_device_id(part["link_cabinet_id"])
        return did

    def _add_connector_children(self, parent_item, part, placed=None):
        """在零部件节点下生成插头/点位。

        普通设备：插头子节点（可单独拖放）。
        控制器 / 柜子：每个插头一个可展开/收起的列表分组，分组内是该插头的点位网格。
        端子排：不再拆引脚，一个端子序号就是一个点位，全部点位放在同一个网格里。

        注意：插头与引脚一律按设备库中的录入顺序输出，不做任何自动排序
        （端子序号 / 插头型号 / 引脚序号允许包含空格，也原样显示）。
        """
        did = self._part_device_id(part)
        if not did:
            return
        try:
            _part, full = self._resolve_part(part["id"])
        except Exception:
            return
        if not full:
            return
        pin_level = full.get("category") in PIN_LEVEL_CATEGORIES
        is_terminal = full.get("category") == "terminal"
        placed = placed or set()
        RED = QColor("#c62828")
        GREEN = QColor("#2e7d32")
        conns = list(full.get("connectors", []))

        if is_terminal:
            # 端子排：端子序号 + 引脚名 组成点位标号（1A 1B 2A 2B）
            points = []
            for conn in conns:
                label = conn.get("model") or str(conn["id"])
                pins = list(conn.get("pins", []))
                for p in pins:
                    num = p.get("number") or p.get("id")
                    points.append({
                        "text": f"{label}{num}",
                        "payload": f"pin:{part['id']}:{conn['id']}:{p['id']}",
                        "placed": (part["id"], conn["id"], p["id"]) in placed,
                        "tooltip": i18n.trf(
                            "端子 {label}{num}{name}\n拖到图纸放置该端子引脚",
                            label=label, num=num,
                            name=(i18n.trf("（{name}）", name=p['name'])
                                  if p.get('name') else '')),
                    })
            if points:
                grid = PinPointGrid(points, self._activate_pin_payload,
                                    clicked=self._arm_pin_chip)
                gitem = QTreeWidgetItem([""])
                gitem.setFirstColumnSpanned(True)
                gitem.setFlags(Qt.ItemFlag.NoItemFlags)
                parent_item.addChild(gitem)
                self.device_list.setItemWidget(gitem, 0, grid)
                gitem.setSizeHint(0, grid.sizeHint())
                self._grid_rows.append(gitem)
            return

        for conn in conns:
            pins = list(conn.get("pins", []))
            # 名称 = “插头” + 插头序号；第二列只显示零部件型号（此处留空），
            # 第三列显示该插头的零件端 / 线束端型号
            plug_no = str(conn.get("plug_no") or conn["id"])
            mdl = str(conn.get("model") or "")
            mdl_wire = str(conn.get("model_wire") or "")
            # 插头名称只用序号，不再加“插头”二字（型号仅用于 tooltip / 型号列）
            plug_title = plug_no
            plug_models = " / ".join(x for x in (mdl, mdl_wire) if x)
            if not pin_level:
                ci = QTreeWidgetItem([plug_title, "", "", plug_models,
                                      i18n.tr("拖到图纸单独放置")])
                ci.setToolTip(0, i18n.trf(
                    "插头 {plug}（{n} 个点位）{models}\n"
                    "拖到图纸中仅放置该插头的符号与点位",
                    plug=plug_no, n=len(pins),
                    models=('　' + plug_models) if plug_models else ''))
                ci.setData(0, Qt.ItemDataRole.UserRole,
                           {"type": "connector", "part_id": part["id"],
                            "connector_id": conn["id"]})
                color = GREEN if (part["id"], conn["id"], None) in placed else RED
                for c in range(self.device_list.columnCount()):
                    ci.setForeground(c, color)
                parent_item.addChild(ci)
                continue

            points = []
            for p in pins:
                num = p.get("number") or p.get("id")
                pkey = (part["id"], conn["id"], p["id"])
                points.append({
                    "text": str(num),
                    "payload": f"pin:{part['id']}:{conn['id']}:{p['id']}",
                    "placed": pkey in placed,
                    "tooltip": i18n.trf(
                        "插头 {plug} · 引脚 {pin} {name}\n拖到图纸中单独放置该点位",
                        plug=plug_no, pin=num, name=p.get('name') or ''),
                })
            if not points:
                continue
            gi = QTreeWidgetItem([plug_title, "", "", plug_models,
                                  i18n.tr("拖动下方点位")])
            gi.setData(0, Qt.ItemDataRole.UserRole,
                       {"type": "connector", "part_id": part["id"],
                        "connector_id": conn["id"], "group_only": True})
            gi.setToolTip(0, i18n.trf(
                "插头 {plug}（{n} 个点位）\n"
                "点击三角展开/收起点位；图形化编辑器里可统一修改本插头引脚图形",
                plug=plug_no, n=len(points)))
            color = GREEN if all(pt["placed"] for pt in points) else RED
            for c in range(self.device_list.columnCount()):
                gi.setForeground(c, color)
            f = gi.font(0)
            f.setBold(True)
            gi.setFont(0, f)
            parent_item.addChild(gi)

            grid = PinPointGrid(points, self._activate_pin_payload,
                                clicked=self._arm_pin_chip)
            gitem = QTreeWidgetItem([""])
            gitem.setFirstColumnSpanned(True)
            gitem.setFlags(Qt.ItemFlag.NoItemFlags)
            # 挂在插头节点下：插头行自带三角箭头，可展开/收起本插头的点位
            gi.addChild(gitem)
            self.device_list.setItemWidget(gitem, 0, grid)
            gitem.setSizeHint(0, grid.sizeHint())
            self._grid_rows.append(gitem)

    def _activate_pin_payload(self, payload):
        """图形化点位双击：已放置则定位，否则进入放置模式。"""
        if self._archive_view is not None:
            return
        part_id, cid, pid = self._parse_part_payload(payload)
        if part_id is None:
            return
        if cid is not None and pid is None:
            if (part_id, cid, None) in self._placed_keys_on_current():
                self._locate_part(part_id, cid)
            else:
                self._place_part(part_id, connector_id=cid)
            return
        if pid is not None:
            if (part_id, cid, pid) in self._placed_keys_on_current():
                self._locate_part(part_id, cid, pid)
            else:
                self._place_part(part_id, connector_id=cid, pin_id=pid)

    def _new_group_item(self, title, data):
        item = QTreeWidgetItem([title, "", "", "", ""])
        item.setData(0, Qt.ItemDataRole.UserRole, data)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        f = item.font(0)
        f.setBold(True)
        item.setFont(0, f)
        return item

    def _on_device_double_click(self, item, col=0):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        if data.get("type") == "connector":
            if data.get("group_only"):
                return  # 引脚级类别：插头节点仅作分组，展开后拖引脚
            # 双击插头子节点：若已放置则定位，否则进入放置模式
            part_id = data["part_id"]
            cid = data["connector_id"]
            if (part_id, cid, None) in self._placed_keys_on_current():
                self._locate_part(part_id, cid)
            else:
                self._place_part(part_id, connector_id=cid)
            return
        if data.get("type") == "pin":
            # 双击引脚子节点（控制器/柜子/端子排）：已放置则定位，否则单独放置该引脚
            part_id = data["part_id"]
            cid = data["connector_id"]
            pinid = data["pin_id"]
            if (part_id, cid, pinid) in self._placed_keys_on_current():
                self._locate_part(part_id, cid, pinid)
            else:
                self._place_part(part_id, connector_id=cid, pin_id=pinid)
            return
        if data.get("type") == "part":
            part_id = data["id"]
            # 已放置 → 定位；未放置 → 进入放置模式（也可直接拖动到画布）
            if (part_id, None, None) in self._placed_keys_on_current():
                self._locate_part(part_id)
            else:
                self._place_part(part_id)

    # ---------- 柜子（顶层组织；本身也是零部件） ----------
    def _new_cabinet(self):
        if self.db.get_none_cabinet_id() is not None:
            QMessageBox.information(self, "新建柜子", "无柜子项目下不能再新建柜子")
            return
        # 元件列表中的“导入柜子”只填名称/备注/属性并选择柜体设备（不填柜号、不做图形化符号）
        dlg = CabinetDialog(self.db, parent=self, compact=True)
        dlg.library_changed.connect(self._on_library_changed)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        cab_id = self.db.create_cabinet(**dlg.result_fields())
        self.page_tree.reload()
        self.refresh_device_list()
        pid = self.page_tree.first_page_id()
        if pid:
            self._switch_page(pid)
        cab = self.db.get_cabinet(cab_id)
        self.statusBar().showMessage(i18n.trf(
            "已新建柜子 “{name}”，图纸文件夹与“零部件说明”已自动创建",
            name=cab['name']), 6000)

    def _new_none_cabinet(self):
        """新建无柜子项目：真实柜子记录，零部件平铺其下，与普通柜子互斥。"""
        if self.db.has_regular_cabinet():
            QMessageBox.information(self, "新建无柜子项目",
                                    "已有柜子时不能创建无柜子项目")
            return
        cid = self.db.create_none_cabinet()
        if cid is None:
            QMessageBox.information(self, "新建无柜子项目",
                                    "已有柜子时不能创建无柜子项目")
            return
        self._sync_divider_button()
        self.page_tree.reload()
        self.refresh_device_list()
        cab = self.db.get_cabinet(cid) or {}
        self.statusBar().showMessage(i18n.trf(
            "已新建无柜子项目 “{name}”（零部件平铺，不区分柜内/柜外）",
            name=cab.get('name') or i18n.tr("无柜子项目")), 6000)

    def _edit_cabinet(self, cabinet_id):
        cab = self.db.get_cabinet(cabinet_id)
        if cab is None:
            return
        dlg = CabinetDialog(self.db, cab, self)
        dlg.library_changed.connect(self._on_library_changed)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.db.update_cabinet(cabinet_id, **dlg.result_fields())
        self.part_cache.clear()
        self.page_tree.reload()
        self.refresh_device_list()
        if self.current_page_id is not None:
            self._switch_page(self.current_page_id)

    def _delete_cabinet(self, cabinet_id):
        cab = self.db.get_cabinet(cabinet_id)
        if cab is None:
            return
        r = QMessageBox.question(
            self, "删除柜子",
            i18n.trf("确定删除柜子 “{name}”？\n\n"
                     "其柜内/柜外零部件、柜本体引用、分界线、图纸文件夹（含全部页面内容）"
                     "以及正式版记录都会被删除，且无法恢复。", name=cab['name']))
        if r != QMessageBox.StandardButton.Yes:
            return
        if self.current_page_id is not None:
            try:
                self._save_current_page()
            except Exception:
                pass
        try:
            self.db.delete_cabinet(cabinet_id)
        except Exception as exc:
            QMessageBox.warning(self, "删除柜子", i18n.trf(
                "删除柜子失败：{err}\n\n请先关闭查阅中的正式版图纸后重试。", err=exc))
            return
        self.part_cache.clear()
        self._find_highlight = {}
        self.scene.clearSelection()
        self.scene.set_find_highlight(set())
        # 柜子及其页面已删除：跨接点/跨接块汇总必须重新统计，否则导航会残留旧条目
        self.page_tree._last_cross_sel = None
        self.page_tree._last_block_sel = None
        self.page_tree.reload()
        self._refresh_cross_ref_tree()
        self.refresh_device_list()
        # 删除无柜子项目后模式回到 cabinet，分界线按钮随之恢复可用
        self._sync_divider_button()
        if self.current_page_id is not None and self.db.get_page(self.current_page_id):
            self._switch_page(self.current_page_id)
        else:
            pid = self.page_tree.first_page_id()
            if pid:
                self._switch_page(pid)
            else:
                self.current_page_id = None
                self.scene.load_elements([], self._resolve_part, [])
                self._reload_dividers()

    # ---------- 项目零部件 CRUD ----------
    def _first_regular_cabinet_id(self):
        """第一个普通柜子的 id（排除无柜子项目）；没有任何柜子时返回 None。"""
        none_id = self.db.get_none_cabinet_id()
        for c in self.db.list_cabinets():
            if c["id"] != none_id:
                return c["id"]
        return None

    def _new_part(self, cabinet_id=None, mounting="cabinet", suggest_category=None,
                  default_folder_id=None):
        none_id = self.db.get_none_cabinet_id()
        no_cabinet = none_id is not None
        if no_cabinet:
            # 无柜子项目：零部件一律归属于无柜子项目，且不区分柜内/柜外
            cabinet_id, mounting = none_id, "cabinet"
        elif cabinet_id is None:
            cabinet_id = self._first_regular_cabinet_id()
        if cabinet_id is None:
            QMessageBox.information(self, "新建零部件", "请先新建柜子或无柜子项目")
            return
        # 根据柜内已有零部件推断 suggest_category（排除柜本体）
        if suggest_category is None:
            parts = [p for p in self.db.list_project_parts(cabinet_id=cabinet_id, mounting=mounting)
                     if not (p.get("kind") == "cabinet"
                             and p.get("link_cabinet_id") == cabinet_id)]
            cats = [p.get("category") for p in parts if p.get("category")]
            suggest_category = cats[0] if cats else None
        dlg = PartDialog(self.db, default_cabinet_id=cabinet_id,
                         default_mounting=mounting, suggest_category=suggest_category,
                         default_folder_id=default_folder_id, parent=self,
                         no_cabinet=no_cabinet)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        fields = dlg.result_fields()
        names = self._create_parts(fields, dlg.result_quantity())
        if not names:
            return
        if len(names) == 1:
            self.statusBar().showMessage(
                i18n.trf("已新建零部件 “{name}”", name=names[0]), 4000)
        else:
            self.statusBar().showMessage(i18n.trf(
                "已新建 {n} 个零部件：{first} ~ {last}",
                n=len(names), first=names[0], last=names[-1]), 5000)

    def _create_parts(self, fields, quantity=1):
        """按数量批量新建零部件：名称填 KA、数量 10 → 自动生成 KA1~KA10。

        若基础名后已有同类序号（如已存在 KA1~KA3），从最大序号之后继续编号，避免重名。
        零部件必须归属真实柜子记录（普通柜子或无柜子项目），绝不创建无归属零部件。
        """
        none_id = self.db.get_none_cabinet_id()
        if none_id is not None:
            fields["cabinet_id"] = none_id
            fields["mounting"] = "cabinet"
        elif fields.get("cabinet_id") is None:
            cabinet_id = self._first_regular_cabinet_id()
            if cabinet_id is None:
                QMessageBox.information(self, "新建零部件",
                                        "请先新建柜子或无柜子项目")
                return []
            fields["cabinet_id"] = cabinet_id
        base = str(fields.get("name") or "").strip()
        qty = max(1, int(quantity or 1))
        if qty == 1:
            names = [base]
        else:
            pat = re.compile(r"^" + re.escape(base) + r"(\d+)$")
            start = 0
            for p in self.db.list_project_parts():
                m = pat.match(str(p.get("name") or ""))
                if m:
                    start = max(start, int(m.group(1)))
            names = [f"{base}{start + i}" for i in range(1, qty + 1)]
        for name in names:
            f = dict(fields)
            f["name"] = name
            part_id = self.db.create_project_part(**f)
            self.part_cache.pop(part_id, None)
        self.refresh_device_list()
        return names

    def _new_terminal_part(self, cabinet_id=None, mounting="cabinet",
                           default_folder_id=None):
        """项目内新建端子排：输入数量 → 自动生成 1..N 序号（插入方式同插头点位）。

        端子排必须归属真实柜子记录（普通柜子或无柜子项目）。
        """
        none_id = self.db.get_none_cabinet_id()
        if none_id is not None:
            # 无柜子项目：端子排归属无柜子项目，不区分柜内/柜外
            cabinet_id, mounting = none_id, "cabinet"
        elif cabinet_id is None:
            cabinet_id = self._first_regular_cabinet_id()
        if cabinet_id is None:
            QMessageBox.information(self, "新建端子排", "请先新建柜子或无柜子项目")
            return
        dlg = TerminalPartDialog(self.db, default_cabinet_id=cabinet_id,
                                 default_mounting=mounting,
                                 default_folder_id=default_folder_id, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        fields = dlg.result_fields()
        if none_id is not None:
            fields["cabinet_id"] = none_id
            fields["mounting"] = "cabinet"
        elif fields.get("cabinet_id") is None:
            fields["cabinet_id"] = cabinet_id
        try:
            part_id = self.db.create_terminal_block(**fields)
        except ValueError as exc:
            QMessageBox.warning(self, "新建端子排失败", str(exc))
            return
        self.part_cache.pop(part_id, None)
        self.refresh_device_list()
        self.statusBar().showMessage(i18n.trf(
            "已新建端子排（端子 1..{count}，点位逐个拖入图纸）",
            count=fields['count']), 5000)

    def _change_terminal_count(self, part_id):
        """修改已放置端子排的端子数量（用于后续扩展）；已放图纸的端子不能被移除。"""
        import json as _json
        part = self.db.get_project_part(part_id)
        if part is None or part.get("quantity") is None:
            return
        old = max(1, int(part["quantity"]))
        new, ok = QInputDialog.getInt(
            self, "修改端子数量", "端子数量（1..500）：", old, 1, 500)
        if not ok or new == old:
            return
        if new < old:
            used = set()
            for row in self.db.conn.execute("SELECT elements FROM pages"):
                try:
                    elements = _json.loads(row["elements"] or "[]")
                except (_json.JSONDecodeError, TypeError):
                    continue
                for e in elements:
                    if e.get("part_id") != part_id:
                        continue
                    idx = self.db.terminal_connector_index(e.get("connector_id"))
                    if idx is not None and idx > new:
                        used.add(idx)
            if used:
                QMessageBox.warning(
                    self, "无法减少端子数量",
                    i18n.trf("端子序号 {nums} 已放置到图纸中，请先删除这些点位后再减少数量。",
                             nums=i18n.tr("、").join(str(i) for i in sorted(used))))
                return
        self.db.update_project_part(part_id, quantity=new)
        self.part_cache.pop(part_id, None)
        self.refresh_device_list()
        self.statusBar().showMessage(
            i18n.trf("端子数量已改为 {n}", n=new), 4000)

    def _new_part_folder(self, cabinet_id, mounting):
        name, ok = QInputDialog.getText(self, "新建零部件文件夹", "文件夹名称：")
        if not ok or not name.strip():
            return
        self.db.create_part_folder(name.strip(), cabinet_id=cabinet_id, mounting=mounting)
        self.refresh_device_list()

    def _move_part_to_folder(self, part_id, folder_id):
        """把零部件移动到指定零部件文件夹（folder_id=None → 移出到“未分类”）。

        同时按文件夹归属同步 cabinet_id / mounting，保证柜内/柜外分类与文件夹一致。
        """
        part = self.db.get_project_part(part_id)
        if part is None:
            return
        fields = {"part_folder_id": folder_id}
        if folder_id is not None:
            rows = [f for f in self.db.list_part_folders() if f["id"] == folder_id]
            if not rows:
                return
            f = rows[0]
            fields["cabinet_id"] = f.get("cabinet_id")
            fields["mounting"] = f.get("mounting") or "cabinet"
        self.db.update_project_part(part_id, **fields)
        self.part_cache.pop(part_id, None)
        self.refresh_device_list()
        self.statusBar().showMessage(
            "零部件已移动到文件夹" if folder_id is not None
            else "零部件已移出文件夹（未分类）", 4000)

    def _rename_part_folder(self, folder_id):
        rows = [f for f in self.db.list_part_folders() if f["id"] == folder_id]
        if not rows:
            return
        name, ok = QInputDialog.getText(self, "重命名文件夹", "文件夹名称：",
                                        text=rows[0]["name"])
        if not ok or not name.strip():
            return
        self.db.rename_folder(folder_id, name.strip())
        self.refresh_device_list()

    def _delete_part_folder(self, folder_id):
        r = QMessageBox.question(
            self, "删除文件夹",
            "确定删除该文件夹？文件夹内的零部件会移到“未分类”，不会被删除。")
        if r != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.delete_part_folder(folder_id)
        except Exception as exc:
            QMessageBox.critical(self, "删除文件夹失败", str(exc))
            return
        self.refresh_device_list()

    def _edit_part(self, part_id):
        part = self._get_part(part_id)
        if part is None:
            return
        dlg = PartDialog(self.db, part=part, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        fields = dlg.result_fields()
        self.db.update_project_part(part_id, **fields)
        self.part_cache.clear()
        if self.current_page_id is not None:
            self._switch_page(self.current_page_id)
        else:
            self.refresh_device_list()

    def _delete_part(self, part_id):
        part = self._get_part(part_id)
        if part is None:
            QMessageBox.information(self, "删除零部件", "该零部件已不存在，列表将刷新。")
            self.refresh_device_list()
            return
        if (part.get("kind") == "cabinet"
                and part.get("link_cabinet_id") == part.get("cabinet_id")):
            QMessageBox.information(
                self, "柜本体", "柜本体随柜子自动创建，不能单独删除；请到“柜子管理”中删除整个柜子。")
            return
        r = QMessageBox.question(
            self, "删除零部件",
            i18n.trf("确定删除零部件 “{name}”？图纸上引用它的实例会一并删除。",
                     name=part['name']))
        if r != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.delete_project_part(part_id)
        except Exception as exc:
            QMessageBox.critical(self, "删除失败", str(exc))
            return
        self.part_cache.pop(part_id, None)
        # 先刷新列表（保证用户马上看到结果），再清理当前图纸上的实例
        self.refresh_device_list()
        if self.current_page_id is not None:
            try:
                self.scene.remove_part_instances(part_id)
                self._switch_page(self.current_page_id)
            except Exception as exc:
                QMessageBox.warning(self, "刷新图纸失败", str(exc))

    def _placed_keys_on_current(self):
        """返回当前图纸上已放置的 {(part_id, connector_id|None, pin_id|None)} 集合。

        pin_id 非 None 表示该实例只渲染单个引脚（控制器/柜子/端子排的引脚级放置）。
        """
        from .canvas import DeviceItem
        import json as _json
        keys = set()
        for it in self.scene.items():
            if isinstance(it, DeviceItem):
                pin_id = None
                shown = it.element.get("pins_shown")
                if shown:
                    try:
                        arr = _json.loads(shown) if isinstance(shown, str) else shown
                        if isinstance(arr, list) and len(arr) == 1:
                            pin_id = arr[0]
                    except (ValueError, TypeError, _json.JSONDecodeError):
                        pin_id = None
                keys.add((it.element.get("part_id"), it.element.get("connector_id"), pin_id))
        return keys

    def _locate_part(self, part_id, connector_id=None, pin_id=None):
        """在图纸中定位零部件（或其某个插头/引脚实例）：选中并滚动到可视区域。
        若当前页没有，遍历所有页面找到后切换过去再定位。"""
        from .canvas import DeviceItem

        def _pin_of(shown):
            try:
                arr = _json.loads(shown) if isinstance(shown, str) else shown
            except (ValueError, TypeError, _json.JSONDecodeError):
                arr = None
            return arr[0] if isinstance(arr, list) and len(arr) == 1 else None

        def _match(el):
            if el.get("part_id") != part_id or el.get("connector_id") != connector_id:
                return False
            return _pin_of(el.get("pins_shown")) == pin_id

        def _find_on_scene():
            for it in self.scene.items():
                if isinstance(it, DeviceItem) and _match(it.element):
                    return it
            return None

        it = _find_on_scene()
        if it is None:
            # 到其他页面查找
            for page in self.db.list_pages():
                pid = page["id"]
                if pid == self.current_page_id:
                    continue
                els = page.get("elements") or []
                if any(_match(e) for e in els):
                    self._switch_page(pid)
                    it = _find_on_scene()
                    break
        if it is None:
            name = self._get_part(part_id).get("name") if self._get_part(part_id) else str(part_id)
            QMessageBox.information(
                self, "定位",
                i18n.trf("零部件 “{name}” 尚未放置到任何图纸。", name=name))
            return
        self.scene.clearSelection()
        it.setSelected(True)
        view = self.view
        try:
            view.ensureVisible(it, 80, 80)
        except Exception:
            pass
        view.centerOn(it)

    def _place_part(self, part_id, connector_id=None, pin_id=None):
        if self._archive_view is not None:
            return
        part, dev = self._resolve_part(part_id)
        if part is None:
            return
        noun = i18n.tr("端子序号" if (dev or {}).get("category") == "terminal"
                       else "插头")
        label = ""
        pins_subset = None
        if pin_id is not None:
            # 引脚级放置（控制器/柜子/端子排）：每个引脚独立实例
            part = dict(part)
            part["connector_id"] = connector_id
            pins_subset = [pin_id]
            conn = next((c for c in (dev or {}).get("connectors", [])
                         if c.get("id") == connector_id), None)
            pin = next((p for p in (conn or {}).get("pins", [])
                        if p.get("id") == pin_id), None) if conn else None
            label = i18n.trf(
                "{noun} “{model}” 引脚 {pin}", noun=noun,
                model=(conn or {}).get('model') or connector_id,
                pin=(pin or {}).get('number') or pin_id)
        elif connector_id:
            # 插头/端子序号单独放置：复制 part 并注入 connector_id，只渲染该组点位
            part = dict(part)
            part["connector_id"] = connector_id
            conn = next((c for c in (dev or {}).get("connectors", [])
                         if c.get("id") == connector_id), None)
            label = i18n.trf("{noun} “{model}”", noun=noun,
                             model=conn.get('model') if conn else '')
        # 进入 "place" 模式后，Esc 或在画布点击一次都能退出 / 放置
        self.scene.set_pending_device(part, dev, pins_subset=pins_subset)
        what = label or f"“{part['name']}”"
        self.statusBar().showMessage(i18n.trf(
            "放置 {what}：在画布点击放置；右键 / Esc 取消", what=what), 10000)

    # ---------- 图片素材库 ----------
    IMAGE_FILTER = ("图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg);;"
                    "所有文件 (*.*)")

    def refresh_asset_list(self):
        """刷新图片素材库列表（缩略图 + 名称）。"""
        if not hasattr(self, "asset_list"):
            return
        self.asset_list.clear()
        if self.db is None:
            return
        for row in self.db.list_image_assets(with_data=True):
            img = QImage.fromData(row.get("data") or b"")
            if img.isNull():
                continue
            pm = QPixmap.fromImage(img).scaled(
                40, 40, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            it = QListWidgetItem(QIcon(pm),
                                 row.get("name") or i18n.trf("图片{id}", id=row['id']))
            it.setData(Qt.ItemDataRole.UserRole, row["id"])
            it.setToolTip(i18n.trf("{name}（拖动到图纸放置）",
                                   name=row.get('name') or ''))
            self.asset_list.addItem(it)

    def _load_image_for_asset(self, path):
        """读取图片文件为 QImage；SVG 等矢量格式渲染为位图。失败返回空图。"""
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError:
            return QImage()
        img = QImage.fromData(raw)
        if not img.isNull():
            return img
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

    def _import_image_asset(self):
        """导入图片到素材库（统一转 PNG 保存，随工程文件一起存放）。"""
        if self.db is None:
            return
        if self.current_page_id is None and self._archive_view is not None:
            return
        paths, _sel = QFileDialog.getOpenFileNames(self, "导入图形", "", self.IMAGE_FILTER)
        if not paths:
            return
        added = 0
        for path in paths:
            img = self._load_image_for_asset(path)
            if img.isNull():
                QMessageBox.warning(self, "导入图形", i18n.trf(
                    "无法读取图片：{file}", file=os.path.basename(path)))
                continue
            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(QBuffer.OpenModeFlag.WriteOnly)
            img.save(buf, "PNG")
            buf.close()
            name = os.path.splitext(os.path.basename(path))[0] or "图片"
            self.db.add_image_asset(name, bytes(ba.data()))
            added += 1
        if added:
            self.refresh_asset_list()
            self.left_tabs.setCurrentWidget(self.asset_page)   # 切到图片素材库，方便立即拖入
            self.statusBar().showMessage(
                i18n.trf("已导入 {n} 张图片到素材库", n=added), 4000)

    def _delete_selected_asset(self):
        item = self.asset_list.currentItem() if hasattr(self, "asset_list") else None
        if item is None or self.db is None:
            self.statusBar().showMessage(i18n.tr("请先在图片素材库中选择一张图片"), 3000)
            return
        aid = item.data(Qt.ItemDataRole.UserRole)
        r = QMessageBox.question(
            self, "删除图片素材",
            i18n.trf("确定删除素材 “{name}” 吗？\n\n"
                     "图纸中已放置的该图片也会一并删除。", name=item.text()))
        if r != QMessageBox.StandardButton.Yes:
            return
        self.db.delete_image_asset_cascade(aid)
        # 当前页已放置的图片同步移除（其他页已由数据库级联清理）
        for it in list(self.scene.items()):
            if isinstance(it, ImageItem) and it.element.get("asset_id") == aid:
                self.scene.removeItem(it)
        if self.current_page_id is not None:
            self._save_current_page()
        self.refresh_asset_list()

    def _on_asset_double_clicked(self, item):
        if item is None or self.db is None:
            return
        self._open_asset_editor(item.data(Qt.ItemDataRole.UserRole))

    def _open_asset_editor(self, asset_id):
        """打开图片素材配置页（旋转/翻转/亮度/对比度）。"""
        if self.db is None or asset_id is None:
            return
        dlg = ImageAssetDialog(self.db, asset_id, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.refresh_asset_list()
        self._refresh_scene_asset_pixmaps(asset_id)

    def _refresh_scene_asset_pixmaps(self, asset_id):
        """素材内容更新后刷新当前页同一素材的图片，并落盘。"""
        pm = self.scene._pixmap_for_asset(asset_id)
        changed = False
        for it in list(self.scene.items()):
            if isinstance(it, ImageItem) and it.element.get("asset_id") == asset_id:
                it.reload_pixmap(pm)
                changed = True
        if changed and self.current_page_id is not None:
            self._save_current_page()

    def _on_image_context(self, item, screen_pos):
        """图纸右键图片：恢复默认尺寸 / 编辑图片 / 删除。"""
        menu = QMenu(self)
        act_reset = menu.addAction("恢复默认尺寸")
        act_edit = menu.addAction("编辑图片…")
        act_del = menu.addAction("删除")
        chosen = menu.exec(screen_pos)
        if chosen is act_reset:
            item.reset_default_size()
            if self.current_page_id is not None:
                self._save_current_page()
        elif chosen is act_edit:
            self._open_asset_editor(item.element.get("asset_id"))
        elif chosen is act_del:
            self.scene.removeItem(item)
            if self.current_page_id is not None:
                self._save_current_page()

    def _asset_menu(self, pos):
        """图片素材库右键菜单：导入 / 编辑 / 重命名 / 删除。"""
        item = self.asset_list.itemAt(pos) if hasattr(self, "asset_list") else None
        menu = QMenu(self)
        act_add = menu.addAction("导入图形…")
        act_edit = menu.addAction("编辑图片…") if item is not None else None
        act_rename = menu.addAction("重命名…") if item is not None else None
        act_del = menu.addAction("删除") if item is not None else None
        chosen = menu.exec(self.asset_list.viewport().mapToGlobal(pos))
        if chosen is act_add:
            self._import_image_asset()
        elif act_edit is not None and chosen is act_edit:
            self._open_asset_editor(item.data(Qt.ItemDataRole.UserRole))
        elif act_rename is not None and chosen is act_rename and self.db is not None:
            aid = item.data(Qt.ItemDataRole.UserRole)
            name, ok = QInputDialog.getText(self, "重命名图片素材", "名称：",
                                           text=item.text())
            if ok and name.strip():
                self.db.rename_image_asset(aid, name.strip())
                self.refresh_asset_list()
        elif act_del is not None and chosen is act_del:
            self.asset_list.setCurrentItem(item)
            self._delete_selected_asset()

    def _on_dropped_image(self, payload, scene_pos):
        """从图片素材库拖入图纸：在场景位置生成可缩放图片。"""
        if self.current_page_id is None or self._archive_view is not None:
            return
        try:
            asset_id = int(payload)
        except (TypeError, ValueError):
            return
        before = self.scene.page_state()
        item = self.scene.create_image_item(asset_id, scene_pos)
        if item is None:
            self.statusBar().showMessage(i18n.tr("图片素材不存在或已损坏"), 4000)
            return
        self.scene.push_page_undo(before, "放置图片")
        self._save_current_page()
        self.statusBar().showMessage(i18n.tr("已放置图片素材（右下角手柄调大小）"), 4000)

    def _on_dropped_part(self, payload, scene_pos):
        """从元件列表拖入画布：在场景位置直接放置。
        payload: "part:{id}" 整个零部件；"conn:{part_id}:{connector_id}" 仅某个插头；
        "pin:{part_id}:{connector_id}:{pin_id}" 单个引脚（控制器/柜子/端子排）。
        若引脚较多（≥ 8）且为整个零部件，弹对话框让用户选本页显示的引脚。"""
        if self.current_page_id is None or self._archive_view is not None:
            return
        if str(payload).startswith("part:"):
            # 零部件本身不允许拖入图纸：只能拖插头或端子点位
            self.statusBar().showMessage(
                "零部件本身不能拖入图纸，请拖动它的插头或端子点位", 4000)
            return
        part_id, connector_id, pin_id = self._parse_part_payload(payload)
        if part_id is None:
            return
        part, dev = self._resolve_part(part_id)
        if part is None:
            return
        if pin_id is not None:
            # 引脚级拖放：每个引脚独立实例，各自渲染/连线
            part = dict(part)
            part["connector_id"] = connector_id
            self.scene.place_device(part, dev, scene_pos, pins_subset=[pin_id])
            self._save_current_page()
            conn = next((c for c in (dev or {}).get("connectors", [])
                         if c.get("id") == connector_id), None)
            pin = next((p for p in (conn or {}).get("pins", [])
                        if p.get("id") == pin_id), None) if conn else None
            self.statusBar().showMessage(i18n.trf(
                "已放置引脚 {pin}",
                pin=(pin or {}).get('number') or pin_id), 4000)
            return
        if connector_id:
            part = dict(part)
            part["connector_id"] = connector_id
            self.scene.place_device(part, dev, scene_pos)
            self._save_current_page()
            conn = next((c for c in (dev or {}).get("connectors", [])
                         if c.get("id") == connector_id), None)
            self.statusBar().showMessage(i18n.trf(
                "已放置插头 “{plug}”",
                plug=(conn or {}).get('model') or connector_id), 4000)
            return
        pins_subset = None
        from .canvas import DeviceItem
        pin_cnt = len([pid for pid, _ in
                       DeviceItem(part, dev, {"uid": "x", "x": 0, "y": 0, "tag": "X"},
                                  scene_ref=self.scene).pin_subset_options()])
        if pin_cnt >= 8:
            dlg = PinSubsetDialog(part, dev, self.scene, self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            pins_subset = dlg.result_pins()
        self.scene.place_device(part, dev, scene_pos, pins_subset)
        self._save_current_page()
        self.statusBar().showMessage(i18n.trf(
            "已放置 “{name}”（{mounting}）",
            name=part['name'], mounting=part.get('mounting')), 4000)

    @staticmethod
    def _parse_part_payload(payload):
        """解析元件列表拖拽 payload → (part_id, connector_id|None, pin_id|None)。"""
        try:
            if isinstance(payload, int):
                return payload, None, None
            text = str(payload)
            if text.startswith("pin:"):
                _, pid, cid, pinid = text.split(":", 3)
                return int(pid), int(cid), int(pinid)
            if text.startswith("conn:"):
                _, pid, cid = text.split(":", 2)
                return int(pid), int(cid), None
            if text.startswith("part:"):
                return int(text.split(":", 1)[1]), None, None
            return int(text), None, None   # 兼容旧的纯数字格式
        except (ValueError, TypeError):
            return None, None, None

    def _device_list_menu(self, pos):
        """元件列表右键：弹出对应节点的操作菜单。"""
        if self._archive_view is not None:
            return
        item = self.device_list.itemAt(pos)
        menu = self._build_device_list_menu(item)
        menu.exec(self.device_list.viewport().mapToGlobal(pos))

    def _build_device_list_menu(self, item):
        """按节点类型构建右键菜单（柜子/柜内柜外分组/文件夹/零部件/插头/引脚）。"""
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        kind = data.get("type") if data else None
        none_id = self.db.get_none_cabinet_id()
        menu = QMenu(self)
        if kind == "cabinet":
            cab_id = data["id"]
            if none_id is not None and cab_id == none_id:
                # 无柜子项目不区分柜内/柜外，也不允许再新建柜子
                menu.addAction("新建零部件…", lambda: self._new_part(cab_id, "cabinet"))
                menu.addAction("新建端子排…",
                               lambda: self._new_terminal_part(cab_id, "cabinet"))
                menu.addSeparator()
                menu.addAction("删除无柜子项目", lambda: self._delete_cabinet(cab_id))
            else:
                menu.addAction("新建柜内零部件…", lambda: self._new_part(cab_id, "cabinet"))
                menu.addAction("新建柜外零部件…", lambda: self._new_part(cab_id, "field"))
                menu.addAction("新建端子排（柜内）…",
                               lambda: self._new_terminal_part(cab_id, "cabinet"))
                menu.addAction("新建柜内零部件文件夹…",
                               lambda: self._new_part_folder(cab_id, "cabinet"))
                menu.addSeparator()
                menu.addAction("柜子属性 / 插件 / 定义…", lambda: self._edit_cabinet(cab_id))
                menu.addSeparator()
                menu.addAction("删除柜子", lambda: self._delete_cabinet(cab_id))
                if none_id is None:
                    menu.addSeparator()
                    menu.addAction("新建柜子…", self._new_cabinet)
        elif kind == "folder":
            cab_id = data["cabinet_id"]
            mounting = data.get("mounting") or "cabinet"
            menu.addAction(i18n.trf("新建{mount}零部件…",
                                    mount=i18n.tr(MOUNT_NAMES.get(mounting, ''))),
                           lambda: self._new_part(cab_id, mounting,
                                                  default_folder_id=data["id"]))
            menu.addAction("新建端子排…",
                           lambda: self._new_terminal_part(cab_id, mounting, data["id"]))
            menu.addSeparator()
            menu.addAction("重命名文件夹…", lambda: self._rename_part_folder(data["id"]))
            menu.addAction("删除文件夹", lambda: self._delete_part_folder(data["id"]))
            if none_id is None:
                menu.addSeparator()
                menu.addAction("新建柜子…", self._new_cabinet)
        elif kind == "mount":
            mounting = data.get("mounting", "cabinet")
            cab_id = data.get("cabinet_id")
            mount = i18n.tr(MOUNT_NAMES.get(mounting, ''))
            menu.addAction(i18n.trf("新建{mount}零部件…", mount=mount),
                           lambda: self._new_part(cab_id, mounting))
            menu.addAction(i18n.trf("新建{mount}端子排…", mount=mount),
                           lambda: self._new_terminal_part(cab_id, mounting))
            if cab_id is not None:
                menu.addAction(i18n.trf("新建{mount}文件夹…", mount=mount),
                               lambda: self._new_part_folder(cab_id, mounting))
            if none_id is None:
                menu.addSeparator()
                menu.addAction("新建柜子…", self._new_cabinet)
        elif kind == "part":
            menu.addAction("定位到图纸", lambda: self._locate_part(data["id"]))
            menu.addAction("放置到图纸", lambda: self._place_part(data["id"]))
            menu.addAction("编辑零部件…", lambda: self._edit_part(data["id"]))
            part_row = self.db.get_project_part(data["id"])
            # 移动到：选择本柜子的零部件文件夹（柜内/柜外按文件夹归属自动调整）
            move_menu = menu.addMenu("移动到")
            folders = self.db.list_part_folders(
                part_row.get("cabinet_id") if part_row else None)
            cur_fid = part_row.get("part_folder_id") if part_row else None
            if folders:
                for f in folders:
                    mount = i18n.tr(MOUNT_NAMES.get(f.get("mounting") or "cabinet", ""))
                    label = f["name"] + (i18n.trf("（{mount}）", mount=mount)
                                        if mount else "")
                    act = move_menu.addAction(
                        label, lambda _fid=f["id"]: self._move_part_to_folder(data["id"], _fid))
                    act.setCheckable(True)
                    act.setChecked(f["id"] == cur_fid)
                if cur_fid is not None:
                    move_menu.addSeparator()
                    move_menu.addAction(
                        "移出文件夹（未分类）",
                        lambda: self._move_part_to_folder(data["id"], None))
            else:
                act = move_menu.addAction("（暂无零部件文件夹）")
                act.setEnabled(False)
            if part_row is not None and part_row.get("quantity") is not None:
                menu.addAction("修改端子数量…",
                               lambda: self._change_terminal_count(data["id"]))
            menu.addSeparator()
            menu.addAction("删除零部件", lambda: self._delete_part(data["id"]))
            if none_id is None:
                menu.addSeparator()
                menu.addAction("新建柜子…", self._new_cabinet)
        elif kind == "connector":
            pid = data["part_id"]
            cid = data["connector_id"]
            if not data.get("group_only"):
                menu.addAction("定位到图纸", lambda: self._locate_part(pid, cid))
                menu.addAction("放置插头到图纸", lambda: self._place_part(pid, connector_id=cid))
                menu.addSeparator()
            if none_id is None:
                menu.addAction("新建柜子…", self._new_cabinet)
        elif kind == "pin":
            # 引脚节点（控制器/柜子/端子排）：单独放置该引脚
            pid = data["part_id"]
            cid = data["connector_id"]
            pinid = data["pin_id"]
            menu.addAction("定位到图纸", lambda: self._locate_part(pid, cid, pinid))
            menu.addAction("放置引脚到图纸",
                           lambda: self._place_part(pid, connector_id=cid, pin_id=pinid))
            if none_id is None:
                menu.addSeparator()
                menu.addAction("新建柜子…", self._new_cabinet)
        else:
            # 空白/提示节点：按当前项目状态提供新建入口
            if none_id is not None:
                # 无柜子项目不区分柜内/柜外，也不出现“新建柜子…”
                menu.addAction("新建零部件…", lambda: self._new_part(none_id, "cabinet"))
                menu.addAction("新建端子排…",
                               lambda: self._new_terminal_part(none_id, "cabinet"))
            elif self.db.has_regular_cabinet():
                menu.addAction("新建柜内零部件…", lambda: self._new_part(None, "cabinet"))
                menu.addAction("新建柜外零部件…", lambda: self._new_part(None, "field"))
                menu.addAction("新建端子排（柜内）…",
                               lambda: self._new_terminal_part(None, "cabinet"))
                menu.addSeparator()
                menu.addAction("新建柜子…", self._new_cabinet)
                act = menu.addAction("新建无柜子项目…", self._new_none_cabinet)
                act.setEnabled(False)
                act.setToolTip("已有柜子时不能创建无柜子项目")
            else:
                menu.addAction("新建柜子…", self._new_cabinet)
                menu.addAction("新建无柜子项目…", self._new_none_cabinet)
        return menu

    def _delete_device_tree_selection(self):
        """元件列表内按 Delete：删除选中的零部件或文件夹（与右键菜单等效）。"""
        if self._archive_view is not None:
            return
        it = self.device_list.currentItem()
        if it is None:
            return
        d = it.data(0, Qt.ItemDataRole.UserRole)
        if not d:
            return
        if d.get("type") == "part":
            self._delete_part(d["id"])
        elif d.get("type") == "folder" and d.get("id") is not None:
            self._delete_part_folder(d["id"])

    def _recent_files(self):
        files = QSettings().value("recent_files", [])
        if isinstance(files, str):
            return [files] if files else []
        return list(files) if files else []

    def _add_recent(self, path):
        files = [p for p in self._recent_files() if p != path]
        files.insert(0, path)
        QSettings().setValue("recent_files", files[:8])
        self._rebuild_recent_menu()

    def _rebuild_recent_menu(self):
        self.m_recent.clear()
        files = self._recent_files()
        self.m_recent.setEnabled(bool(files))
        for p in files:
            self.m_recent.addAction(p, lambda pp=p: self._open_recent(pp))
        if files:
            self.m_recent.addSeparator()
            self.m_recent.addAction("清除列表", self._clear_recent)

    def _clear_recent(self):
        QSettings().setValue("recent_files", [])
        self._rebuild_recent_menu()
        if hasattr(self, "welcome_list"):
            self._welcome_reload()

    def _open_recent(self, path):
        if not os.path.exists(path):
            QMessageBox.warning(self, "文件不存在",
                                i18n.trf("找不到文件：\n{path}", path=path))
            QSettings().setValue("recent_files",
                                 [p for p in self._recent_files() if p != path])
            self._rebuild_recent_menu()
            return
        if not self._confirm_discard():
            return
        try:
            self.db = Database(path)
        except Exception as e:
            QMessageBox.critical(self, "打开失败", str(e))
            return
        QSettings().setValue("last_file", path)
        self._add_recent(path)
        self._after_db_change()
        self._enter_project()

    # ---------- 动作 ----------
    def action_new(self):
        """新建工程：先选择存储位置，工程从创建起就落在该文件上。"""
        if not self._confirm_discard():
            return
        path, _ = QFileDialog.getSaveFileName(self, "新建工程（选择存储位置）", "", FILE_FILTER)
        if not path:
            return
        if not path.lower().endswith(".ocdb"):
            path += ".ocdb"
        try:
            self.db = Database(path)
        except Exception as e:
            QMessageBox.critical(self, "新建失败", str(e))
            return
        QSettings().setValue("last_file", path)
        self._add_recent(path)
        self._after_db_change()
        self._enter_project()

    def action_open(self):
        if not self._confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "打开工程", "", FILE_FILTER)
        if not path:
            return
        try:
            self.db = Database(path)
        except Exception as e:
            QMessageBox.critical(self, "打开失败", str(e))
            return
        QSettings().setValue("last_file", path)
        self._add_recent(path)
        self._after_db_change()
        self._enter_project()

    def action_close_project(self):
        """关闭当前工程，返回起始页（新建 / 打开历史工程文件）。"""
        if not self._confirm_discard():
            return
        self.current_page_id = None
        self.scene.page_id = None
        self.db = Database()          # 空的内存工程
        QSettings().setValue("last_file", "")
        self._after_db_change()

    def action_save_as(self):
        path, _ = QFileDialog.getSaveFileName(self, "另存工程", "", FILE_FILTER)
        if not path:
            return False
        if not path.lower().endswith(".ocdb"):
            path += ".ocdb"
        self._save_current_page()
        try:
            self.db.save_as(path)
        except Exception as e:
            QMessageBox.critical(self, "保存失败", str(e))
            return False
        QSettings().setValue("last_file", path)
        self._add_recent(path)
        self._update_title()
        self.statusBar().showMessage(i18n.trf("已保存到 {path}", path=path), 4000)
        return True

    def action_save(self):
        if self.db.path is None:
            self.action_save_as()
        else:
            self.statusBar().showMessage(i18n.tr("工程为实时保存模式，无需手动保存"), 3000)

    def action_new_part(self):
        """新建零部件（设备库）：填写信息并点击“添加至设备库”后才入库，
        与右键设备库新增设备完全一致。"""
        dlg = NewDeviceDialog(self.db, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.created_device_id is None:
            return
        self._on_library_changed()
        scope = i18n.tr("通用" if self.db.device_scope(dlg.created_device_id) == "global"
                        else "项目")
        self.statusBar().showMessage(
            i18n.trf("已添加零部件到{scope}设备库", scope=scope), 4000)
        self._edit_device_in_library(dlg.created_device_id)

    def _edit_device_in_library(self, device_id):
        """设备库面板双击：直接打开设备库配置并定位该设备。"""
        dlg = DeviceLibraryDialog(self.db, self)
        dlg.library_changed.connect(self._on_library_changed)
        dlg.save_requested.connect(self.action_save_as)
        dlg.open_device(device_id)
        dlg.show()

    def _rename_part_item(self, item):
        """画布右键：重命名项目零部件（所有同零部件实例同步显示）。"""
        part_id = item.element.get("part_id")
        part = self._get_part(part_id)
        if part is None:
            return
        name, ok = QInputDialog.getText(self, "重命名零部件", "名称:", text=part["name"])
        if not (ok and name.strip()):
            return
        self.db.update_project_part(part_id, name=name.strip())
        self.part_cache.clear()
        if self.current_page_id is not None:
            self._switch_page(self.current_page_id)
        else:
            self.refresh_device_list()

    def action_cabinets(self):
        dlg = CabinetManagerDialog(self.db, self)
        dlg.library_changed.connect(self._on_library_changed)
        dlg.exec()
        self._sync_divider_button()
        self.part_cache.clear()
        self.page_tree.reload()
        self.refresh_device_list()
        if self.current_page_id is not None and self.db.get_page(self.current_page_id):
            self._switch_page(self.current_page_id)
        else:
            pid = self.page_tree.first_page_id()
            if pid:
                self._switch_page(pid)
            else:
                self.current_page_id = None
                self.scene.load_elements([], self._resolve_part, [])
                self._reload_dividers()

    def _project_mode(self):
        """当前工程模式：'cabinet' 有柜子 / 'none' 无柜子（存 QSettings，不写工程文件）。"""
        return load_project_mode(self.db)

    def _sync_divider_button(self):
        """柜内外分界线按钮：仅「有柜子模式」可用。"""
        btn = getattr(self, "btn_divider", None)
        if btn is None:
            return
        ok = self._project_mode() == "cabinet"
        btn.setEnabled(ok)
        btn.setToolTip("添加柜内/柜外分界线" if ok
                       else "无柜子模式不区分柜内/柜外，无需添加分界线")

    def action_add_divider(self):
        self._add_divider(50.0)

    def _add_divider(self, y_pct):
        if self._project_mode() == "none":
            QMessageBox.information(
                self, "添加分界线",
                "当前为无柜子模式，不区分柜内/柜外，无需添加分界线。")
            return
        if self.current_page_id is None:
            QMessageBox.information(self, "添加分界线", "请先选择一张图纸。")
            return
        if not self.db.list_cabinets():
            QMessageBox.information(self, "添加分界线",
                                    "柜内/柜外分界线用于区分所属柜子，"
                                    "请先新建柜子后再添加分界线。")
            return
        dlg = DividerDialog(self.db, default_pct=y_pct, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.db.add_page_divider(self.current_page_id, **dlg.result_fields())
        self._reload_dividers()

    def _edit_divider(self, divider_id):
        for d in self.db.list_page_dividers(self.current_page_id):
            if d["id"] != divider_id:
                continue
            dlg = DividerDialog(self.db, divider=d, parent=self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            self.db.update_page_divider(divider_id, **dlg.result_fields())
            self._reload_dividers()
            return

    def _delete_divider(self, divider_id):
        self.db.delete_page_divider(divider_id)
        self._reload_dividers()

    def _canvas_menu(self, scene_pos):
        """主操作页面右键只用于“移动”：不弹菜单，按住右键拖动即可平移图纸。"""
        return

    def _edit_wire_props(self, wire_item):
        """双击导线修改属性：线号变化时整束同步线号与颜色名称（各线保留自己的线径）。"""
        old_des = str(wire_item.wire.get("wire_designation") or "").strip()
        dlg = WirePropertiesDialog(wire_item.wire, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_des = dlg.designation_text()
        if new_des and new_des != old_des:
            # 线号不允许重复：排除本线束自身的导线
            uids = {w.wire.get("uid") for w in (wire_item._connected_wires() or [])
                    if w.wire.get("uid")}
            if wire_item.wire.get("uid"):
                uids.add(wire_item.wire.get("uid"))
            pages = self._designation_conflicts(new_des, uids)
            if pages:
                QMessageBox.warning(
                    self, "线号重复",
                    i18n.trf("线号 {des} 已被占用（页面：{pages}），请更换线号。",
                             des=new_des, pages=', '.join(pages)))
                return
        dlg.apply_to(wire_item.wire)
        new_des = str(wire_item.wire.get("wire_designation") or "").strip()
        touched = [wire_item]
        if new_des != old_des:
            bundle = [w for w in (wire_item._connected_wires() or [wire_item])
                      if not w.wire.get("aux_base")]
            if wire_item not in bundle:
                bundle.append(wire_item)
            color = str(wire_item.wire.get("annot_color") or "").strip()
            for w in bundle:
                w.wire["wire_designation"] = new_des
                if color:
                    w.wire["annot_color"] = color
            touched = bundle
        for w in touched:
            w.refresh()
        self.scene.invalidate_wire_crossings()
        self.scene.mark_dirty()
        self._mark_wire_nav_dirty()

    def _annotate_wire_bundle(self, wire_item, scene_pos=None):
        """手动线号标注：首次设置线号；已有线号时直接在点击处生成线标。

        - 线标位置 = 鼠标点击点在导线上的投影（沿导线方向吸附 10px 网格）；
        - 已记录线号后，用线标工具再点只会新增线标，不再弹框改线号；
        - 双击导线 / 线标（scene_pos=None）才进入线号修改对话框。
        """
        if wire_item is None or self._archive_view is not None:
            return
        import copy as _copy
        from .canvas import GRID
        bundle = [w for w in (wire_item._connected_wires() or [wire_item])
                  if not w.wire.get("aux_base")]
        if not bundle:
            return
        existing = ""
        for w in bundle:
            des = str(w.wire.get("wire_designation") or "").strip()
            if des:
                existing = des
                break

        def _click_mark():
            """把点击点投影到导线并沿导线方向网格化。"""
            p = None
            if scene_pos is not None:
                p = wire_item.nearest_on_path(QPointF(scene_pos))
            if p is None:
                p = wire_item._annotation_mid()
            if p is None:
                return None
            orient = wire_item.segment_orientation_at(p)
            if orient == "h":
                p = QPointF(round(p.x() / GRID) * GRID, p.y())
            elif orient == "v":
                p = QPointF(p.x(), round(p.y() / GRID) * GRID)
            else:
                p = QPointF(round(p.x() / GRID) * GRID, round(p.y() / GRID) * GRID)
            return [round(p.x(), 1), round(p.y(), 1)]

        before = _copy.deepcopy(self.scene.serialize_wires())
        template = dict(wire_item.wire)
        if existing:
            template["wire_designation"] = existing
        if existing and scene_pos is not None:
            # 已记录线号：不再弹框，直接在该处生成线标
            mark = _click_mark()
            if mark is None:
                return
            lst = wire_item.wire.get("annot_marks")
            if not isinstance(lst, list):
                # 旧数据（无显式位置）→ 丢弃自动中点线标，改为点击处
                lst = []
                wire_item.wire["annot_marks"] = lst
            dup = False
            for m in lst:
                try:
                    if abs(float(m[0]) - mark[0]) < 0.5 and abs(float(m[1]) - mark[1]) < 0.5:
                        dup = True
                        break
                except (TypeError, ValueError, IndexError):
                    continue
            if not dup:
                lst.append(mark)
            wire_item.refresh()
            msg = "已在该处生成线标"
        else:
            m = re.match(r"^(.+?)(\d+)$", existing) if existing else None
            prefix_hint = m.group(1) if m else "W"
            dlg = WirePropertiesDialog(
                template, self, annotate=True,
                lock_designation=bool(existing),
                known_prefixes=self._wire_prefixes(),
                default_number=self._next_designation_number(prefix_hint))
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            if dlg.delete_requested:
                # 只清除被点击这一处的线标，整束其他标注保留
                wire_item.wire["wire_designation"] = ""
                wire_item.wire.pop("annot_color", None)
                wire_item.wire.pop("annot_width", None)
                wire_item.wire.pop("annot_marks", None)
                wire_item.refresh()
                msg = "已删除该处线标"
            else:
                des = dlg.designation_text()
                uids = {w.wire.get("uid") for w in bundle if w.wire.get("uid")}
                pages = self._designation_conflicts(des, uids) if des else []
                if pages:
                    # 线号不允许重复：不写回、不保存、不记撤销，用户可重新标注
                    QMessageBox.warning(
                        self, "线号重复",
                        i18n.trf("线号 {des} 已被占用（页面：{pages}），请更换线号。",
                                 des=des, pages=', '.join(pages)))
                    return
                dlg.apply_to(template)
                des = str(template.get("wire_designation") or "")
                color = template.get("annot_color", "白色")
                width = template.get("annot_width", 0.75)
                # 被点击导线写入线号/颜色/线径
                wire_item.wire["wire_designation"] = des
                wire_item.wire["annot_color"] = color
                wire_item.wire["annot_width"] = width
                if not existing:
                    # 首次标注：整束共用线号与颜色，各线已有线径则保留
                    for w in bundle:
                        w.wire["wire_designation"] = des
                        w.wire["annot_color"] = color
                        if w is wire_item:
                            w.wire["annot_width"] = width
                        elif w.wire.get("annot_width") is None:
                            w.wire["annot_width"] = width
                if scene_pos is not None or not existing:
                    # 手动标注：线标只出现在鼠标点击处；同束其它线不再自动画中点线标
                    mark = _click_mark()
                    wire_item.wire["annot_marks"] = [mark] if mark else []
                    if not existing:
                        for w in bundle:
                            if w is not wire_item:
                                w.wire["annot_marks"] = []
                for w in bundle:
                    w.refresh()
                msg = i18n.tr("已标注该处线标") if existing else \
                    i18n.trf("已标注线束（{n} 根导线）", n=len(bundle))
        after = _copy.deepcopy(self.scene.serialize_wires())
        self.scene.invalidate_wire_crossings()
        self.scene.mark_dirty()
        self._save_current_page()
        if self.current_page_id is not None:
            self._push_undo({
                "op": "wire_annotate",
                "page_id": self.current_page_id,
                "before": before,
                "after": after,
            })
        self._mark_wire_nav_dirty()
        self.statusBar().showMessage(msg, 3000)

    def _page_cabinet_id(self, page, folders=None):
        """页面所属柜子 id：兼容 page 自带 cabinet_id，或沿文件夹层级查找。"""
        if not isinstance(page, dict):
            return None
        cid = page.get("cabinet_id")
        if cid:
            return cid
        if folders is None:
            folders = {f["id"]: f for f in self.db.list_folders()}
        fid = page.get("folder_id")
        seen = set()
        while fid is not None and fid not in seen:
            seen.add(fid)
            folder = folders.get(fid)
            if not folder:
                break
            if folder.get("cabinet_id"):
                return folder["cabinet_id"]
            fid = folder.get("parent_id")
        return None

    def _auto_annotate_wires(self, scope, prefix="W"):
        """自动线号标注：按线束批量编号（跳过已有线号），一次操作可整体撤销。"""
        if self.current_page_id is None or self._archive_view is not None:
            return
        prefix = str(prefix or "W").strip() or "W"
        import copy as _copy
        entries = []
        if scope == "cabinet":
            cur_page = self.db.get_page(self.current_page_id) or {}
            folders = {f["id"]: f for f in self.db.list_folders()}
            cab_id = self._page_cabinet_id(cur_page, folders)
            for p in self.db.list_pages():
                if p["id"] == self.current_page_id:
                    entries.append({"page_id": p["id"],
                                    "wires": self.scene.serialize_wires(),
                                    "current": True})
                elif cab_id is not None and self._page_cabinet_id(p, folders) != cab_id:
                    continue
                else:
                    entries.append({"page_id": p["id"], "wires": p.get("wires") or [],
                                    "current": False})
        else:
            entries.append({"page_id": self.current_page_id,
                            "wires": self.scene.serialize_wires(), "current": True})
        before_by_page = {e["page_id"]: _copy.deepcopy(e["wires"]) for e in entries}
        num_re = re.compile(re.escape(prefix) + r"(\d+)$")
        # 已有该前缀线号的线束：按现有编号升序，重排为从 1 开始的连续编号
        # （可识别“已标注但导线被删除”留下的空号，并把同号重复拆成不同编号）
        numbered = []
        for e in entries:
            for bundle in wire_bundles(e["wires"]):
                des = ""
                for w in bundle:
                    s = str(w.get("wire_designation") or "").strip()
                    if s:
                        des = s
                        break
                m = num_re.match(des) if des else None
                if m:
                    numbered.append((int(m.group(1)), des, bundle))
        numbered.sort(key=lambda x: (x[0], x[1]))
        renamed = 0
        for i, (_num, _old, bundle) in enumerate(numbered, start=1):
            new_des = f"{prefix}{i}"
            if any(str(w.get("wire_designation") or "").strip() != new_des
                   for w in bundle):
                renamed += 1
            for w in bundle:
                w["wire_designation"] = new_des
        num = len(numbered) + 1
        annotated = 0
        for e in entries:
            for bundle in wire_bundles(e["wires"]):
                if any(str(w.get("wire_designation") or "").strip() for w in bundle):
                    continue
                for w in bundle:
                    w["wire_designation"] = f"{prefix}{num}"
                    w.setdefault("annot_color", "白色")
                    w.setdefault("annot_width", 0.75)
                num += 1
                annotated += 1
        if not annotated and not renamed:
            self.statusBar().showMessage(i18n.tr("没有需要标注的线束（均已有线号或无导线）"), 3000)
            return
        after_by_page = {e["page_id"]: _copy.deepcopy(e["wires"]) for e in entries}
        for e in entries:
            if not e["current"]:
                self.db.set_page_wires(e["page_id"], e["wires"])
        for it in self.scene.items():
            if isinstance(it, WireItem):
                it.refresh()
        self.scene.invalidate_wire_crossings()
        self.scene.mark_dirty()
        self._save_current_page()
        self._push_undo({
            "op": "wire_annotate",
            "pages": [{"page_id": e["page_id"],
                       "before": before_by_page[e["page_id"]],
                       "after": after_by_page[e["page_id"]]} for e in entries],
            "before": before_by_page.get(self.current_page_id),
            "after": after_by_page.get(self.current_page_id),
        })
        self._mark_wire_nav_dirty()
        self.statusBar().showMessage(i18n.trf(
            "自动线号标注完成：已标注 {annotated} 个线束，"
            "重排 {renamed} 个已有线号（前缀 {prefix}）",
            annotated=annotated, renamed=renamed, prefix=prefix), 5000)

    def _edit_wires_props(self, wires):
        """批量修改导线属性：以第一根为初始值，确定后套用到所有选中导线。"""
        if not wires:
            return
        old_des = str(wires[0].wire.get("wire_designation") or "").strip()
        dlg = WirePropertiesDialog(wires[0].wire, self)
        if not dlg.exec():
            return
        new_des = dlg.designation_text()
        if new_des and new_des != old_des:
            # 线号不允许重复：排除所选导线自身
            uids = {w.wire.get("uid") for w in wires if w.wire.get("uid")}
            pages = self._designation_conflicts(new_des, uids)
            if pages:
                QMessageBox.warning(
                    self, "线号重复",
                    i18n.trf("线号 {des} 已被占用（页面：{pages}），请更换线号。",
                             des=new_des, pages=', '.join(pages)))
                return
        for w in wires:
            dlg.apply_to(w.wire)
            w.refresh()
        self.scene.invalidate_wire_crossings()
        self.scene.mark_dirty()
        self._mark_wire_nav_dirty()

    def _edit_default_wire_props(self):
        """设置“未来新导线”的默认属性（写回 scene.default_wire）。"""
        dlg = WirePropertiesDialog(dict(self.scene.default_wire), self)
        dlg.setWindowTitle("新导线默认属性")
        if not dlg.exec():
            return
        dlg.apply_to(self.scene.default_wire)
        self.scene.default_wire.pop("uid", None)
        self._sync_wire_toolbar_from_defaults()
        self.statusBar().showMessage(i18n.tr("已更新新导线的默认属性"), 3000)

    def _set_wires_locked(self, wires, locked):
        for w in wires:
            if locked:
                w.wire["locked"] = True
            else:
                w.wire.pop("locked", None)
            w.refresh()
        self.scene.mark_dirty()
        self.statusBar().showMessage(
            "导线已固定位置（不可移动）" if locked else "导线已解除位置固定", 3000)

    def _delete_wires(self, wires):
        for w in list(wires):
            self.scene.remove_wire(w.wire.get("uid", ""))

    def _selected_wires(self):
        from .canvas import WireItem
        return [it for it in self.scene.selectedItems() if isinstance(it, WireItem)]

    def _copy_selected_wires(self):
        """复制选中导线的几何与样式（用绝对几何，粘贴时变成自由折线）。"""
        wires = self._selected_wires()
        if not wires:
            return
        keep = ("color", "line_width", "line_type", "arc_dir", "wire_designation")
        self._wire_clipboard = [
            {"points": [[p.x(), p.y()] for p in w._points],
             "props": {k: w.wire.get(k) for k in keep if w.wire.get(k) is not None}}
            for w in wires]
        self.statusBar().showMessage(
            i18n.trf("已复制 {n} 根导线", n=len(wires)), 3000)

    def _paste_wires(self):
        """粘贴导线：整体偏移两个网格，作为独立自由折线放到当前图纸。"""
        if self._archive_view is not None:
            return
        if not self._wire_clipboard:
            self.statusBar().showMessage(i18n.tr("剪贴板中没有导线"), 3000)
            return
        from .canvas import GRID
        off = GRID * 2
        self.scene.clearSelection()
        made = []
        for entry in self._wire_clipboard:
            pts = entry.get("points") or []
            if len(pts) < 2:
                continue
            new_pts = [QPointF(p[0] + off, p[1] + off) for p in pts]
            item = self.scene.add_wire(None, None, new_pts, mode="line")
            if item is None:
                continue
            for k, v in (entry.get("props") or {}).items():
                item.wire[k] = v
            item.refresh()
            item.setSelected(True)
            made.append(item)
        if made:
            self.scene.mark_dirty()
        self.statusBar().showMessage(
            i18n.trf("已粘贴 {n} 根导线", n=len(made)), 3000)

    def _enter_mode(self, mode):
        """统一入口：切换绘图指令；再次点击同一模式按钮即退出该模式。

        查找模式先进入“待选线”状态，点中导线后才弹出查找窗口。
        """
        self.scene.set_pending_device(None, None)
        # 再点一次同一个模式按钮 = 退出该模式（画线 / 查找）
        if mode != "select" and self.scene.mode == mode:
            if mode == "find":
                self.page_tree.clear_find_results()
                self._clear_find_highlight()
            self.scene.set_mode("select")
            self.view.setFocus()
            return
        if mode == "find":
            # 重新进入查找：清掉上一次的绿色标记，且只允许单根线
            self.page_tree.clear_find_results()
            self._clear_find_highlight()
            self.scene.clearSelection()
        self.scene.set_mode(mode)
        self.view.setFocus()
        hints = {
            "select": "选择模式：单击选中元件，拖动平移画布（右键按住）；Esc 可随时回到此模式",
            "line": ("画线模式（F8）：单击起点 → 单击加折点；点引脚 / 线束端点 / 已有线"
                     "自动相连；双击 / 右键 / Enter 结束，Backspace 撤销上一点，Esc 退出"),
            "find": "查找模式：点击一根导线，随后弹出查找窗口；命中的页面与导线显示为绿色",
            "text": "文字模式：点击图纸空白处添加备注；双击已有备注可修改内容（留空删除）",
            "rect": "矩形工具：按住左键拖出矩形；线色/线型取上方导线属性工具栏，填充色取填充按钮",
            "ellipse": "椭圆工具：按住左键拖出椭圆；线色/线型取上方导线属性工具栏，填充色取填充按钮",
        }
        self.statusBar().showMessage(hints.get(mode, ""), 10000)

    def _exit_current_mode(self):
        """Esc 或查找隔离时的统一退出：回到选择模式并解除查找隔离。"""
        if self.scene.mode == "find":
            self.page_tree.clear_find_results()
            self._clear_find_highlight()
        if self.scene.mode in ("line", "place", "crossref", "crossblock", "find", "text",
                               "rect", "ellipse", "annotate", "terminal_place"):
            self.scene.set_mode("select")

    def keyPressEvent(self, event):
        """Esc 统一退出当前模式：即使焦点在工具栏按钮上也生效，避免模式未退出。"""
        if event.key() == Qt.Key.Key_Escape and self.scene.mode != "select":
            self._exit_current_mode()
            self.view.setFocus()
            event.accept()
            return
        super().keyPressEvent(event)

    def _clear_find_highlight(self):
        """清除查找绿色标记（含按页保存的记录）。"""
        self._find_highlight = {}
        self.scene.set_find_highlight([])

    def _open_harness_window(self):
        """打开线束图独立窗口（先保存当前页，保证线号数据最新）。"""
        if self.db is None:
            return
        if self.current_page_id is not None:
            self._save_current_page()
        if self._harness_win is None:
            # 线束图是独立图纸：只从数据库读取连接器/引脚/线号，
            # 不把原理图画面作为底图嵌入（否则线束图里会出现原理图内容）。
            win = HarnessWindow(self.db, self)
            win.destroyed.connect(self._on_harness_window_closed)
            self._harness_win = win
        else:
            self._harness_win.refresh()
        self._harness_win.show()
        self._harness_win.raise_()
        self._harness_win.activateWindow()

    def _on_harness_window_closed(self):
        self._harness_win = None

    def _open_find_window(self):
        """打开查找独立窗口（只保留图纸导航 + 图纸，尺寸小于主窗口）。"""
        if self._find_win is None:
            win = FindWindow(self.db, self.scene, self)
            win.page_tree.page_selected.connect(self._on_find_page_selected)
            win.closed.connect(self._on_find_window_closed)
            self._find_win = win
        self._find_win.sync_page(self.current_page_id)
        self._find_win.show()
        self._find_win.raise_()
        self._find_win.activateWindow()

    def _on_find_page_selected(self, page_id):
        """在查找窗口中切页：画布共用同一场景，主窗口导航同步选中。"""
        if page_id is None or page_id == self.current_page_id:
            return
        self._switch_page(page_id)
        self.page_tree.reload(page_id)

    def _on_find_window_closed(self):
        """查找窗口关闭：清除绿色标记、解除主窗口隔离并自动退出查找模式。"""
        self._find_win = None
        self.page_tree.clear_find_results()
        self._clear_find_highlight()
        self._apply_find_lock(None)
        if self.scene.mode == "find":
            self.scene.set_mode("select")

    def _apply_find_lock(self, stage):
        """查找模式隔离主窗口。

        stage=None 解除；"armed"=查找待选线（只保留画布可点线）；
        "window"=查找窗口已打开（主画布也不可操作）。
        """
        if getattr(self, "_find_lock_stage", None) == stage:
            return
        self._find_lock_stage = stage
        on = stage is not None
        for w in ([self.menuBar(), self.page_tree, self.device_list,
                   self.dock_lib, self.wire_toolbar]
                  + getattr(self, "_toolbar_lock_widgets", [])
                  + ([self.wire_nav] if getattr(self, "wire_nav", None) is not None else [])):
            w.setEnabled(not on)
        for a in (getattr(self, "_menu_actions", []) + getattr(self, "_toolbar_actions", [])
                  + [getattr(self, "act_settings", None)]):
            if a is not None:
                a.setEnabled(not on)
        # 只有“待选线”阶段需要主画布可点，窗口打开后主画布也锁住
        self.view.setEnabled(stage != "window")
        if stage is None:
            self._sync_align_buttons()

    def _on_scene_mode_changed(self, mode):
        """场景模式切换 → 同步模式按钮（浅红高亮）与查找隔离状态。"""
        kind = ((self._terminal_place_state or {}).get("kind")
                if mode == "terminal_place" else None)
        self._style_mode_btns(mode == "line", mode in ("crossref", "crossblock"),
                              mode == "find", mode == "text",
                              mode == "rect", mode == "ellipse", mode == "annotate",
                              mode == "terminal_place" and kind == "terminal",
                              mode == "terminal_place" and kind == "cabinet")
        # 离开端子排放置模式后清空放置队列，避免切页/退出后残留
        if mode != "terminal_place":
            self._terminal_place_state = None
            self._clear_pin_arm()
        # 退出查找模式时关闭查找窗口（先置空，避免 closeEvent 回调递归）
        if mode != "find":
            if self._find_win is not None:
                win = self._find_win
                self._find_win = None
                win.close()
                self.page_tree.clear_find_results()
                self._clear_find_highlight()
            self._apply_find_lock(None)
        else:
            # 仅“已选中导线并打开查找窗口”后才锁主窗口；
            # 刚进入查找模式不锁，便于先切换页面、再选其它页面的导线
            self._apply_find_lock("window" if self._find_win is not None else None)
        hints = {
            "crossref": "跨接模式：点击导线任意点输入跨接名称，不同页面同名自动连通；Esc 退出",
            "crossblock": "跨接块模式：点击空白放置虚线方块，双击方块编辑名称与点位数；Esc 退出",
            "annotate": "线号标注：点击导线为其线束设置线号 / 线径 / 颜色；代表线自动显示标签；Esc 退出",
            "terminal_place": (
                "点位放置：点击图纸放置选中点位；Esc 取消" if kind == "pin"
                else ("电控柜端子放置：点击图纸放置下一个点位；Esc 退出" if kind == "cabinet"
                      else "端子排放置：点击图纸放置下一个端子点位；Esc 退出")),
            "find": "查找模式：点击一根导线，随后弹出查找窗口；命中的页面与导线显示为绿色",
            "text": "文字模式：点击图纸空白处添加备注；双击已有备注可修改内容（留空删除）",
            "rect": "矩形工具：按住左键拖出矩形；线色/线型取上方导线属性工具栏，填充色取填充按钮",
            "ellipse": "椭圆工具：按住左键拖出椭圆；线色/线型取上方导线属性工具栏，填充色取填充按钮",
        }
        if mode in hints:
            self.statusBar().showMessage(hints[mode], 10000)

    def action_library(self):
        dlg = DeviceLibraryDialog(self.db, self)
        dlg.library_changed.connect(self._on_library_changed)
        dlg.save_requested.connect(self.action_save_as)
        dlg.show()

    def action_shared_library(self):
        """在客户端内直接登录服务器，浏览 / 上传 / 下载共享设备库。"""
        dlg = SharedLibraryDialog(self.db, self)
        dlg.library_changed.connect(self._on_library_changed)
        dlg.show()

    def action_open_share(self):
        """用默认浏览器打开共享设备库网页；地址取「设置 → 共享设备库」。"""
        url = saved_share_url()
        if not url:
            self.action_settings()
            url = saved_share_url()
            if not url:
                return
        QDesktopServices.openUrl(QUrl(url))
        self.statusBar().showMessage(i18n.tr("已打开共享网页：%s") % url, 5000)

    def action_export_library(self):
        """设备库导出：把通用库 + 当前项目库打包成 .oclib 供分享/上传网页。"""
        base = (os.path.dirname(self.db.path) if self.db.path
                else os.path.dirname(os.path.abspath(__file__)))
        default = os.path.join(base, time.strftime("设备库_%Y%m%d.oclib"))
        path, _flt = QFileDialog.getSaveFileName(
            self, i18n.tr("导出设备库"), default,
            i18n.tr("设备库文件 (*.oclib);;所有文件 (*)"))
        if not path:
            return
        if not path.lower().endswith(".oclib"):
            path += ".oclib"
        try:
            n = self.db.export_library(path)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出设备库"),
                                i18n.trf("导出失败：{err}", err=exc))
            return
        QMessageBox.information(
            self, i18n.tr("导出设备库"),
            i18n.trf("已导出 {n} 个设备到：\n{path}\n\n"
                     "该文件可直接分享，或上传到设备库共享网页供他人下载导入。",
                     n=n, path=path))
        self.statusBar().showMessage(
            i18n.trf("已导出设备库（{n} 个设备）：{path}", n=n, path=path), 6000)

    def action_import_library(self):
        """设备库导入：读取 .oclib 并按选择处理同名设备。"""
        path, _flt = QFileDialog.getOpenFileName(
            self, i18n.tr("导入设备库"), "",
            i18n.tr("设备库文件 (*.oclib);;所有文件 (*)"))
        if not path:
            return
        box = QMessageBox(self)
        box.setWindowTitle(i18n.tr("导入设备库"))
        box.setText(i18n.tr("遇到同名设备时如何处理？"))
        box.setInformativeText(i18n.tr(
            "覆盖：删除现有同名设备后导入；跳过：保留现有设备；"
            "自动改名：新导入的设备追加序号。"))
        btn_over = box.addButton(i18n.tr("覆盖"), QMessageBox.ButtonRole.AcceptRole)
        btn_skip = box.addButton(i18n.tr("跳过"), QMessageBox.ButtonRole.ActionRole)
        btn_rename = box.addButton(i18n.tr("自动改名"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_over:
            policy = "overwrite"
        elif clicked is btn_skip:
            policy = "skip"
        elif clicked is btn_rename:
            policy = "rename"
        else:
            return
        try:
            stats = self.db.import_library(path, conflict=policy)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导入设备库"),
                                i18n.trf("导入失败：{err}", err=exc))
            return
        self._on_library_changed()
        QMessageBox.information(
            self, i18n.tr("导入设备库"),
            i18n.trf("导入完成：新增 {added} 个，覆盖 {replaced} 个，"
                     "跳过 {skipped} 个，失败 {failed} 个。",
                     added=stats["added"], replaced=stats["replaced"],
                     skipped=stats["skipped"], failed=stats["failed"]))
        self.statusBar().showMessage(
            i18n.trf("已从 {path} 导入设备库", path=path), 6000)

    def action_seed(self):
        self.db.seed_sample_devices()
        self.device_cache.clear()
        self.lib_panel.refresh()
        self.statusBar().showMessage(i18n.tr("已插入示例设备，可在右侧设备库中双击查看或新建项目零部件"), 5000)

    def action_fit(self):
        self.view.fitInView(self.scene.frame_rect.adjusted(-40, -40, 40, 40),
                            Qt.AspectRatioMode.KeepAspectRatio)

    def action_frame_settings(self):
        dlg = FrameSettingsDialog(self.db, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            # 保留未在本对话框暴露的配置（柜内/柜外分界线等）
            cfg = dict(self.db.get_frame_settings())
            cfg.update(dlg.result_cfg())
            self.db.save_frame_settings(cfg)
            self.scene.reload_frame(cfg)
            self._refresh_cover()
            self.statusBar().showMessage(i18n.tr("图框设置已更新"), 3000)

    # ---------- PDF 零部件清单 ----------
    LIST_W, LIST_H = 1240, 1754          # A4 纵向 150 dpi

    def _component_list_meta(self, rows):
        """清单页抬头：项目名称、图号、条目数与导出时间。"""
        try:
            cfg = self.db.get_frame_settings()
        except Exception:
            cfg = {}
        return {"line": "%s · 图号 %s · 共 %d 项 · %s" % (
            cfg.get("project") or i18n.tr("未命名项目"),
            cfg.get("drawing_no") or "—", len(rows),
            time.strftime("%Y-%m-%d %H:%M"))}

    def _component_list_images(self, rows, meta):
        """把零部件清单渲染成图片页：[(QImage, [(行区域 QRectF, row)], ...)]。

        行区域在图片像素坐标中，用于随后生成 PDF 内部跳转链接。
        """
        W, H = self.LIST_W, self.LIST_H
        margin = 56
        row_h = 34
        head_y = 132
        xs = [margin, margin + 56, margin + 544, margin + 824, W - margin]
        per_page = max(10, int((H - head_y - row_h - 110) // row_h))
        chunks = [rows[i:i + per_page] for i in range(0, len(rows), per_page)] or [[]]
        total = len(chunks)

        def fnt(px, bold=False):
            f = QFont(self.font())
            f.setPixelSize(px)
            f.setBold(bold)
            return f

        out = []
        for pno, chunk in enumerate(chunks):
            img = QImage(W, H, QImage.Format.Format_RGB32)
            img.fill(QColor("#ffffff"))
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            ink, sub, line = QColor("#1f2937"), QColor("#5b6675"), QColor("#b6bec8")
            # 标题与说明
            p.setFont(fnt(34, True))
            p.setPen(QPen(ink))
            p.drawText(QRectF(margin, 44, W - 2 * margin, 46),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       i18n.tr("零部件清单"))
            p.setFont(fnt(16))
            p.setPen(QPen(sub))
            p.drawText(QRectF(margin, 92, W - 2 * margin, 26),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       meta.get("line", ""))
            # 表头
            p.fillRect(QRectF(margin, head_y, W - 2 * margin, row_h), QColor("#eef1f4"))
            p.setFont(fnt(17, True))
            p.setPen(QPen(ink))
            for i, txt in enumerate(("序号", "零部件名称", "型号", "图纸页")):
                p.drawText(QRectF(xs[i] + 8, head_y, xs[i + 1] - xs[i] - 12, row_h),
                           int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                           txt)
            p.setPen(QPen(line, 1))
            p.drawLine(QPointF(margin, head_y + row_h),
                       QPointF(W - margin, head_y + row_h))
            # 数据行
            row_rects = []
            p.setFont(fnt(17))
            for idx, row in enumerate(chunk):
                y = head_y + row_h + idx * row_h
                if idx % 2:
                    p.fillRect(QRectF(margin, y, W - 2 * margin, row_h), QColor("#fbfcfd"))
                p.setPen(QPen(line, 1))
                p.drawLine(QPointF(margin, y + row_h), QPointF(W - margin, y + row_h))
                fm = QFontMetrics(p.font())
                cells = (str(idx + 1 + pno * per_page),
                         str(row.get("name") or ""),
                         str(row.get("model") or "—"),
                         i18n.trf("第{page}页 · {name}",
                                  page=row.get("page_index", 0) + 1,
                                  name=row.get("page_name") or i18n.tr("图纸")))
                p.setPen(QPen(ink))
                for i, txt in enumerate(cells):
                    w = xs[i + 1] - xs[i] - 12
                    p.drawText(QRectF(xs[i] + 8, y, w, row_h),
                               int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                               fm.elidedText(txt, Qt.TextElideMode.ElideRight, int(w)))
                row_rects.append((QRectF(margin, y, W - 2 * margin, row_h), row))
            # 页脚
            p.setFont(fnt(15))
            p.setPen(QPen(sub))
            p.drawText(QRectF(margin, H - 76, W - 2 * margin, 26),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       i18n.tr("点击任意零部件可跳转到图纸中的对应位置"))
            p.drawText(QRectF(margin, H - 76, W - 2 * margin, 26),
                       int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                       "%d / %d" % (pno + 1, total))
            p.end()
            out.append((img, row_rects))
        return out

    def _append_component_list_pdf(self, path, rows, meta):
        """在导出的 PDF 末尾追加零部件清单页，并为每行加“跳转到图纸位置”的内部链接。"""
        mupdf = _pymupdf()
        if mupdf is None:
            return False
        pages = self._component_list_images(rows, meta)
        doc = mupdf.open(path)
        tmp = path + ".part"
        try:
            for img, row_rects in pages:
                page = doc.new_page(pno=doc.page_count, width=595.276, height=841.89)
                buf = QBuffer()
                buf.open(QBuffer.OpenModeFlag.WriteOnly)
                img.save(buf, "PNG")
                png = bytes(buf.data())
                buf.close()
                page.insert_image(page.rect, stream=png)
                sx = page.rect.width / float(max(1, img.width()))
                sy = page.rect.height / float(max(1, img.height()))
                for rect, row in row_rects:
                    target = mupdf.Rect(rect.left() * sx, rect.top() * sy,
                                        rect.right() * sx, rect.bottom() * sy)
                    page.insert_link({
                        "kind": mupdf.LINK_GOTO,
                        "from": target,
                        "page": int(row.get("page_index", 0)),
                        "to": mupdf.Point(float(row.get("x_mm", 0)) * 72.0 / 25.4,
                                          float(row.get("y_mm", 0)) * 72.0 / 25.4),
                    })
            doc.save(tmp, garbage=3, deflate=True)
        finally:
            doc.close()
        os.replace(tmp, path)
        return True

    def action_export_pdf(self):
        """按图幅矢量导出 PDF：可选导出页面；强制亮色渲染，保证文字与图形正确。"""
        if self._archive_view is not None:
            QMessageBox.information(self, "导出 PDF",
                                    "查阅正式版图纸时不能导出，请先关闭查阅。")
            return
        pages = self.db.list_all_pages()
        if not pages or self.current_page_id is None:
            QMessageBox.information(self, "导出 PDF", "当前工程没有可导出的页面。")
            return
        dlg = PdfExportDialog(pages, self.current_page_id, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        targets = dlg.selected_page_ids()
        if not targets:
            QMessageBox.information(self, "导出 PDF", "请至少勾选一个页面。")
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出 PDF", "", PDF_FILTER)
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        self._save_current_page()
        cfg = self.db.get_frame_settings()
        w_px, h_px = frame_size_px(cfg)
        keep = self.current_page_id
        keep_highlight = {pid: set(v) for pid, v in self._find_highlight.items()}
        from . import canvas as _canvas
        old_dark = _canvas.DARK_CANVAS
        writer = QPdfWriter(path)
        # 页面尺寸严格等于图框：1mm = 4px
        writer.setPageSize(QPageSize(QSizeF(w_px / 4.0, h_px / 4.0),
                                     QPageSize.Unit.Millimeter))
        writer.setPageMargins(QMarginsF(0, 0, 0, 0))
        writer.setResolution(300)
        painter = QPainter(writer)
        ok = False
        self.statusBar().showMessage(i18n.tr("正在导出 PDF…"), 0)
        # 输出用高分辨率栅格：图形与字体按同一比例缩放，避免矢量导出时文字大小错乱
        max_pixels = 24_000_000
        scale = min(2.0, max(1.0, math.sqrt(max_pixels / max(1.0, w_px * h_px))))
        img_w, img_h = int(w_px * scale), int(h_px * scale)
        # 图纸页尺寸（mm）：用于把场景坐标换算成 PDF 中的跳转位置
        page_mm_w, page_mm_h = w_px / 4.0, h_px / 4.0
        page_names = {p.get("id"): (p.get("name") or "") for p in pages}
        mupdf = _pymupdf()
        comp_rows = []          # [{name, model, page_index, page_name, x_mm, y_mm}]
        try:
            # PDF 固定按白纸黑线渲染：深色主题下图纸会反色（白线落在白纸上）
            _canvas.DARK_CANVAS = False
            self.scene.pdf_export_mode = True      # 不画背景网格
            self.scene.clearSelection()
            self.scene.set_find_highlight(set())
            self._find_highlight = {}              # 切页时不再重放查找高亮（避免绿线进 PDF）
            target = QRectF(0, 0, writer.width(), writer.height())
            for i, pid in enumerate(targets):
                if pid != self.current_page_id:
                    self._switch_page(pid)
                if i > 0:
                    writer.newPage()
                painter.fillRect(target, QColor("#ffffff"))
                # 严格按图框范围渲染成图片，再整幅绘制到页面（页面尺寸=图框尺寸）
                image = QImage(img_w, img_h, QImage.Format.Format_RGB32)
                image.fill(QColor("#ffffff"))
                ip = QPainter(image)
                ip.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                ip.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
                ip.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                self.scene.render(ip, QRectF(0, 0, img_w, img_h),
                                  self.scene.frame_rect,
                                  Qt.AspectRatioMode.IgnoreAspectRatio)
                ip.end()
                painter.drawImage(target, image)
                # 收集本页零部件：PDF 末尾的零部件清单与点击跳转都用这份数据
                frame = self.scene.frame_rect
                for it in self.scene.items():
                    if not isinstance(it, DeviceItem):
                        continue
                    name = it.display_name
                    if not name:
                        continue
                    br = it.sceneBoundingRect()
                    comp_rows.append({
                        "name": name,
                        "model": str(it.device.get("part_number", "") or ""),
                        "page_index": i,
                        "page_name": page_names.get(pid, ""),
                        "x_mm": (br.center().x() - frame.left())
                                 / max(1.0, frame.width()) * page_mm_w,
                        "y_mm": (br.center().y() - frame.top())
                                 / max(1.0, frame.height()) * page_mm_h,
                    })
            comp_rows.sort(key=lambda r: (r["page_index"], r["name"]))
            if comp_rows and mupdf is None:
                # 未安装 PyMuPDF：清单直接画进 PDF（可见但不可点击跳转）
                meta = self._component_list_meta(comp_rows)
                for img, _rects in self._component_list_images(comp_rows, meta):
                    writer.newPage()
                    pr = QRectF(0, 0, writer.width(), writer.height())
                    painter.fillRect(pr, QColor("#ffffff"))
                    w2 = int(pr.width())
                    h2 = int(w2 * img.height() / max(1, img.width()))
                    painter.drawImage(QRectF((pr.width() - w2) / 2.0, 0, w2, h2), img)
            ok = True
        except Exception as exc:
            QMessageBox.warning(self, "导出 PDF",
                                i18n.trf("导出失败：{err}", err=exc))
        finally:
            painter.end()
            _canvas.DARK_CANVAS = old_dark
            self.scene.pdf_export_mode = False
            self._find_highlight = keep_highlight
            if self.current_page_id != keep:
                self._switch_page(keep)
                self.page_tree.reload(keep)
            self._find_highlight = keep_highlight
            self.scene.set_find_highlight(
                self._find_highlight.get(self.current_page_id, set()))
            self.scene.update()
        if ok and comp_rows and mupdf is not None:
            # 清单页与内部跳转链接：在 PDF 末尾追加（点击零部件跳到对应图纸位置）
            try:
                self._append_component_list_pdf(
                    path, comp_rows, self._component_list_meta(comp_rows))
            except Exception as exc:
                QMessageBox.warning(self, "零部件清单",
                                    i18n.trf("零部件清单追加失败：{err}", err=exc))
        if ok:
            self.statusBar().showMessage(
                i18n.trf("已导出 PDF：{path}", path=path), 5000)

    def action_export_dxf(self):
        """把全部图纸按图框并排导出为 DXF（仅直线与文字基础图元）。"""
        pages = self.db.list_all_pages() if self.db else []
        if not pages or self.current_page_id is None:
            QMessageBox.information(self, "导出 DXF", "当前工程没有可导出的页面。")
            return
        if self._archive_view is not None:
            QMessageBox.information(self, "导出 DXF",
                                    "查阅正式版图纸时不能导出，请先关闭查阅。")
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出 DXF", "", DXF_FILTER)
        if not path:
            return
        if not path.lower().endswith(".dxf"):
            path += ".dxf"
        self._save_current_page()
        keep = self.current_page_id
        frame = QRectF(self.scene.frame_rect)
        gap = 100.0
        step = frame.width() + gap
        entities = []
        try:
            for idx, page in enumerate(pages):
                pid = page["id"]
                if pid != self.current_page_id:
                    self._switch_page(pid)
                # 每页沿 X 并排：图框左边界对齐到 idx*step
                dx = idx * step - frame.left()
                self._collect_dxf_entities(entities, dx, frame)
        finally:
            if self.current_page_id != keep:
                self._switch_page(keep)
                self.page_tree.reload(keep)
        body = ["0", "SECTION", "2", "HEADER",
                "9", "$ACADVER", "1", "AC1009",
                "9", "$DWGCODEPAGE", "3", "ANSI_936",
                "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES"]
        body.extend(entities)
        body.extend(["0", "ENDSEC", "0", "EOF"])
        try:
            with open(path, "w", encoding="gbk", errors="replace") as f:
                f.write("\n".join(body))
        except OSError as e:
            QMessageBox.warning(self, "导出 DXF",
                                i18n.trf("写入失败：{err}", err=e))
            return
        self.statusBar().showMessage(i18n.trf(
            "已导出 DXF（{n} 张图纸并排）：{path}",
            n=len(pages), path=path), 6000)

    def _collect_dxf_entities(self, out, dx, frame):
        """收集当前页图元为 DXF 实体字符串：图框/导线/设备外框/跨接块/文字。"""
        def line(x1, y1, x2, y2):
            out.append("\n".join([
                "0", "LINE", "8", "0",
                "10", f"{x1 + dx:.3f}", "20", f"{-y1:.3f}", "30", "0.0",
                "11", f"{x2 + dx:.3f}", "21", f"{-y2:.3f}", "31", "0.0"]))

        def rect(r):
            line(r.left(), r.top(), r.right(), r.top())
            line(r.right(), r.top(), r.right(), r.bottom())
            line(r.right(), r.bottom(), r.left(), r.bottom())
            line(r.left(), r.bottom(), r.left(), r.top())

        def text(r, value):
            lines = [ln.strip() for ln in str(value or "").splitlines()]
            lines = [ln for ln in lines if ln]
            if not lines:
                return
            # 多行文字：每行一个 TEXT 实体，自上而下排列
            lh = max(1.0, r.height()) / len(lines)
            for i, s in enumerate(lines):
                out.append("\n".join([
                    "0", "TEXT", "8", "0",
                    "10", f"{r.left() + dx:.3f}",
                    "20", f"{-(r.bottom() - (len(lines) - 1 - i) * lh):.3f}",
                    "30", "0.0",
                    "40", f"{max(1.0, lh):.3f}", "1", s]))

        rect(frame)
        for it in self.scene.items():
            if isinstance(it, WireItem):
                pts = list(it._points)
                for p, q in zip(pts, pts[1:]):
                    line(p.x(), p.y(), q.x(), q.y())
            elif isinstance(it, DeviceItem):
                rect(it.sceneBoundingRect())
            elif isinstance(it, CrossBlockItem):
                rect(it.mapRectToScene(it.boundingRect()))
            elif isinstance(it, TextNoteItem):
                text(it.sceneBoundingRect(), it.element.get("text", ""))

    def action_about(self):
        box = QMessageBox(self)
        box.setWindowTitle("关于 OrangeCircuit")
        box.setWindowIcon(logo_icon())
        box.setIconPixmap(logo_pixmap(64))
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(
            "<b>OrangeCircuit 电气原理图设计软件</b><br><br>"
            "设备库 / 柜子 / 项目零部件（柜内·柜外）/ 柜内柜外分界线 /<br>"
            "连续折线并线 / 跨页跨接 / PDF 导出<br><br>"
            "制作人：老橘")
        box.exec()

    def action_settings(self):
        """设置窗口：程序底色、图纸显示、快捷键，确定后立即生效并持久化。"""
        dlg = SettingsDialog(
            "dark" if self._dark else "light", self.shortcuts,
            find_dim_pct=round((1.0 - self.scene.find_dim_opacity) * 100),
            pin_color=self.scene.pin_color_default,
            pin_connected=self.scene.pin_color_connected,
            icon_margin=self._parts_icon_margin,
            tree_indent=self._parts_indent,
            welcome_bg=self._welcome_bg,
            font_size=self._font_size,
            language=i18n.lang(),
            share_url=saved_share_url(),
            share_auto_login=bool(QSettings().value("devlib/auto_login", False, type=bool)),
            parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        # 共享设备库：地址写入旧配置键 devlib/share_url，老配置自动沿用
        QSettings().setValue("devlib/share_url", dlg.result_share_url())
        QSettings().setValue("devlib/auto_login", dlg.result_share_auto_login())
        self.shortcuts = dlg.result_shortcuts()
        self._save_shortcuts()
        self._apply_shortcuts()
        self._set_canvas_settings(dlg.result_find_dim(), dlg.result_pin_color(),
                                  dlg.result_pin_connected())
        self._set_parts_view_settings(dlg.result_icon_margin(), dlg.result_tree_indent())
        self._set_welcome_bg(dlg.result_welcome_bg())
        self._apply_font_size(dlg.result_font_size())
        save_wire_color_texts(dlg.result_wire_colors())
        for key, value in dlg.result_harness().items():
            harness_config.set_num(key, value)
        for key, value in dlg.result_harness_texts().items():
            harness_config.set_text(key, value)
        if dlg.result_reset_layout():
            self._reset_window_layout()
        self._apply_theme(dlg.result_theme() == "dark")
        # 界面语言：切换后立即生效（菜单、按钮、面板、对话框统一重译）
        new_lang = dlg.result_language()
        if new_lang == i18n.lang():
            i18n.retranslate_all()
        else:
            i18n.set_lang(new_lang)
            QSettings().setValue("ui/language", new_lang)
            i18n.retranslate_all()
            try:
                self.refresh_device_list()
                self.page_tree.reload()
                self._refresh_cross_ref_tree()
                self._refresh_wire_nav()
                self.lib_panel.refresh()
            except (RuntimeError, AttributeError):
                pass
            # 已打开的线束图窗口也要立即刷新
            for w in QApplication.topLevelWidgets():
                if isinstance(w, HarnessWindow) and w.isVisible():
                    i18n.apply_tree(w)
        # 工具栏提示里拼有快捷键与动态文案，语言切换后重新生成
        self._apply_shortcuts()
        self._update_title()
        self.statusBar().showMessage(i18n.tr("设置已保存"), 3000)
        # 线束图设置即时生效：刷新所有已打开的线束图窗口
        for w in QApplication.topLevelWidgets():
            if isinstance(w, HarnessWindow) and w.isVisible():
                try:
                    w.apply_harness_settings()
                except (RuntimeError, AttributeError):
                    pass
        return True

    def open_harness_settings(self):
        """线束图窗口的“设置…”按钮 → 直接打开设置对话框并应用。"""
        return self.action_settings()

    def _set_welcome_bg(self, path):
        """应用起始页背景图（空 = 默认渐变），持久化并立即重绘。"""
        self._welcome_bg = str(path or "")
        QSettings().setValue("ui/welcome_bg", self._welcome_bg)
        page = self.center_stack.widget(0)
        if page is not None:
            page.update()

    def _load_canvas_settings(self):
        """启动时读取图纸显示设置（查找减淡 / 端子点颜色）并注入画布。"""
        s = QSettings()
        try:
            dim_pct = int(s.value("ui/find_dim_pct", 70))
        except (TypeError, ValueError):
            dim_pct = 70
        self._set_canvas_settings(dim_pct,
                                  str(s.value("ui/pin_color", "#d32f2f")),
                                  str(s.value("ui/pin_color_connected", "#2e7d32")),
                                  persist=False)

    def _set_canvas_settings(self, find_dim_pct, pin_color, pin_connected, persist=True):
        """应用图纸显示设置：查找时未命中线束透明度 + 端子点默认/已连接颜色。"""
        pct = max(0, min(100, int(find_dim_pct)))
        self.scene.find_dim_opacity = (100 - pct) / 100.0
        self.scene.pin_color_default = pin_color or "#d32f2f"
        self.scene.pin_color_connected = pin_connected or "#2e7d32"
        if persist:
            s = QSettings()
            s.setValue("ui/find_dim_pct", pct)
            s.setValue("ui/pin_color", self.scene.pin_color_default)
            s.setValue("ui/pin_color_connected", self.scene.pin_color_connected)
        # 立即重放当前查找高亮（透明度按新设置）并重绘点位颜色
        if self._find_highlight:
            self.scene.set_find_highlight(
                self._find_highlight.get(self.current_page_id, set()))
        self.scene.update()

    @staticmethod
    def _load_shortcuts():
        out = dict(DEFAULT_SHORTCUTS)
        s = QSettings()
        for key, default in DEFAULT_SHORTCUTS.items():
            val = s.value(f"shortcuts/{key}", default)
            out[key] = str(val) if val else default
        return out

    def _save_shortcuts(self):
        s = QSettings()
        for key, val in self.shortcuts.items():
            s.setValue(f"shortcuts/{key}", val)

    def _apply_shortcuts(self):
        """把所有可配置快捷键应用到对应的按钮 / QAction（选择模式固定为 Esc）。"""
        ks = {k: QKeySequence(self.shortcuts.get(k, DEFAULT_SHORTCUTS.get(k, "")))
              for k in DEFAULT_SHORTCUTS}
        self.btn_line.setShortcut(ks["line"])
        self.btn_cross.setShortcut(ks["cross"])
        self.btn_find.setShortcut(ks["find"])
        self.act_break_wire.setShortcut(ks["break_wire"])
        self.act_delete.setShortcut(ks["delete"])
        self.act_rotate.setShortcut(ks["rotate"])
        self.act_zoom_in.setShortcut(ks["zoom_in"])
        self.act_zoom_out.setShortcut(ks["zoom_out"])
        self.act_fit.setShortcut(ks["fit"])
        # 悬停提示同步显示当前快捷键
        tips = {
            "line": ("画线", self.btn_line,
                     "正交折线：单击起点/折点，点到引脚或已有线自动相连；"
                     "双击 / 右键 / Enter 结束，Backspace 撤销上一点；再点一下退出"),
            "cross": ("跨接", self.btn_cross,
                      "点图标切换跨接点模式，点底部小三角选择跨接点 / 跨接块；再点一下退出"),
            "find": ("查找", self.btn_find, "先进入查找模式，再点一根导线弹出查找窗口；再点一下退出"),
            "break_wire": ("打断当前线束", None,
                           "与画线模式按 Enter 相同：结束当前导线，仍留在画线模式"),
            "delete": ("删除所选", None, ""),
            "rotate": ("右旋 90°", None,
                       "把选中的零部件顺时针旋转 90 度；选中交叉圆弧时只切换圆弧方向"),
            "zoom_in": ("放大", None, ""),
            "zoom_out": ("缩小", None, ""),
            "fit": ("适应窗口", None, ""),
        }
        for key, (label, widget, extra) in tips.items():
            shortcut = self.shortcuts.get(key, "")
            label = i18n.tr(label)
            if shortcut:
                text = i18n.trf("{label}（{shortcut}）", label=label, shortcut=shortcut)
            else:
                text = label
            if extra:
                text += i18n.trf("：{extra}", extra=i18n.tr(extra))
            if widget is not None:
                widget.setToolTip(text)
        for b, label in getattr(self, "_action_buttons", []):
            key = {"删除所选": "delete", "放大": "zoom_in",
                   "缩小": "zoom_out", "适应窗口": "fit"}.get(label)
            if key:
                b.setToolTip(i18n.trf("{label}（{shortcut}）", label=i18n.tr(label),
                                      shortcut=self.shortcuts.get(key, "")))
        # 旋转按钮的提示
        for b, kind in getattr(self, "_icon_buttons", []):
            if kind == "rotate":
                b.setToolTip(i18n.trf("右旋 90°（{shortcut}）",
                                      shortcut=self.shortcuts.get("rotate", "")))

    def _apply_theme(self, dark, persist=True):
        """切换整个程序的底色：白色（默认）或黑色；图纸同步黑纸白线。"""
        self._dark = bool(dark)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(DARK_QSS if dark else LIGHT_QSS)
        if persist:
            QSettings().setValue("ui/theme", "dark" if dark else "light")
        # 图纸底色跟随程序底色：黑底时线条/文字自动反相为浅色
        from . import canvas as canvas_mod
        canvas_mod.DARK_CANVAS = bool(dark)
        # 重绘工具栏图标与模式按钮（选中浅红 / 未选中跟随底色）
        if hasattr(self, "_icon_buttons"):
            self._refresh_tool_icons()
            self._style_icon_buttons()
        if hasattr(self, "btn_line"):
            mode = self.scene.mode
            kind = ((self._terminal_place_state or {}).get("kind")
                    if mode == "terminal_place" else None)
            self._style_mode_btns(mode == "line", mode in ("crossref", "crossblock"),
                                  mode == "find", mode == "text",
                                  mode == "rect", mode == "ellipse", mode == "annotate",
                                  mode == "terminal_place" and kind == "terminal",
                                  mode == "terminal_place" and kind == "cabinet")
        # 图纸 / 图框 / 线束 / 点位颜色全部按新底色重绘；设备库与元件列表同步刷新图标
        self.scene.update()
        self.view.viewport().update()
        if hasattr(self, "_sync_wire_toolbar_from_defaults"):
            self._sync_wire_toolbar_from_defaults()
        if hasattr(self, "lib_panel"):
            self.lib_panel.refresh()
        if hasattr(self, "device_list"):
            self.refresh_device_list()
        # 起始页配色跟随底色，并重绘渐变背景
        if hasattr(self, "_welcome_card"):
            self._style_welcome()
            w0 = self.center_stack.widget(0)
            if w0 is not None:
                w0.update()

    def _on_library_changed(self):
        # 设备库（符号/图标/引脚）变更后立即全局生效：清两级缓存、刷新元件列表并重载当前页
        self.device_cache.clear()
        self.part_cache.clear()
        self.lib_panel.refresh()
        self._sync_divider_button()
        if self.current_page_id is not None:
            self._switch_page(self.current_page_id)
        else:
            self.refresh_device_list()

    def _confirm_discard(self):
        if self.db.path is None:
            # 只看工程自身内容：通用设备库是全局共享的，不算未保存工程
            has = (bool(self.db.list_devices("", scope="project"))
                   or bool(self.db.list_folders()))
            if not has:
                return True
            r = QMessageBox.question(
                self, "未保存的工程",
                "当前工程尚未保存到文件，是否另存？",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel)
            if r == QMessageBox.StandardButton.Save:
                return self.action_save_as()
            if r == QMessageBox.StandardButton.Cancel:
                return False
        return True

    def closeEvent(self, event):
        if not self._confirm_discard():
            event.ignore()
            return
        # 退出前保存面板宽度与列宽，避免重启后恢复默认
        self._save_ui_layout()
        self._save_toolbar_state()
        self._save_toolbar_order()
        self._save_device_cols()
        event.accept()

    # ---------- 自测 ----------
    def demo_seed(self):
        """截图自测：柜子 → 柜内/柜外零部件 → 分界线 → 连续折线并线。"""
        self.db.seed_sample_devices()
        self.device_cache.clear()
        self.part_cache.clear()
        self.lib_panel.refresh()
        cab_devs = [d for d in self.db.list_devices("") if d.get("category") == "cabinet"]
        cab_dev_id = cab_devs[0]["id"] if cab_devs else None
        cabs = self.db.list_cabinets()
        if cabs:
            cab_a = cabs[0]
        else:
            aid = self.db.create_cabinet("A 柜", "主控制柜", device_id=cab_dev_id)
            cab_a = self.db.get_cabinet(aid)
        cab_b = self.db.create_cabinet(
            "B 柜", "+AP2", "现场操作箱", "防护等级=IP54\n插件=风机插件\n定义=现场操作箱",
            device_id=cab_dev_id)
        self.page_tree.reload()
        if self.current_page_id is None:
            pid = self.page_tree.first_page_id()
            if pid:
                self._switch_page(pid)
        if self.current_page_id is not None:
            # 一张图纸可有多条分界线，分别归属不同柜子，柜内可在上或在下
            self.db.add_page_divider(self.current_page_id, cab_a["id"], "上进", 42.0, "top")
            self.db.add_page_divider(self.current_page_id, cab_b, "下出", 84.0, "bottom")
            self._reload_dividers()

        devices = {d["category"]: d for d in self.db.list_devices("")}
        default_dev = self.db.list_devices("")[0]

        def place(name, category, mounting, x, y):
            dev = self._get_device((devices.get(category) or default_dev)["id"])
            part_id = self.db.create_project_part(
                name, cab_a["id"], mounting, device_id=dev["id"])
            return self.scene.place_device(self._get_part(part_id), dev, QPointF(x, y))

        b0 = place("进线断路器", "breaker", "cabinet", -560, -300)
        b1 = place("主控制器", "controller", "cabinet", -280, -300)
        b2 = place("中间继电器", "relay", "cabinet", 0, -300)
        b3 = place("启动按钮", "switch", "cabinet", 280, -300)
        s0 = place("回油压力传感器", "sensor", "field", -420, 180)
        # 柜子本身作为零部件：B 柜成为 A 柜的柜外操作箱
        link_id = self.db.create_project_part(
            "B 柜", cab_a["id"], "field", kind="cabinet", link_cabinet_id=cab_b,
            remark="作为 A 柜的柜外操作箱")
        self.scene.place_device(self._get_part(link_id), None, QPointF(220, 180))

        def connect(i1, i2, idx_a=-1, idx_b=0, pts=None):
            pa, pb = i1.pin_points()[idx_a], i2.pin_points()[idx_b]
            self.scene.add_wire({"item": i1, "key": pa[0], "pos": pa[1], "dir": pa[2]},
                                {"item": i2, "key": pb[0], "pos": pb[1], "dir": pb[2]},
                                pts)

        # 连续折线；同一引脚上的后续连线自动沿用内部网络（并线）
        connect(b0, b1)
        connect(b1, b2, pts=[QPointF(-140, -360)])
        connect(b2, b3, pts=[QPointF(140, -400)])
        connect(s0, b1, pts=[QPointF(-420, -60), QPointF(-280, -60)])

        self._save_current_page()
        self.refresh_device_list()
