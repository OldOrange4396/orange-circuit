"""项目零部件、柜子与图纸分界线对话框。"""
import os

from PySide6.QtCore import QEvent, QSize, QSettings, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QBitmap, QColor, QIcon, QPainter, QPixmap, QRegion
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QPushButton, QRadioButton, QScrollArea, QSizePolicy, QSpinBox, QSplitter,
                               QTabBar, QTreeWidget, QVBoxLayout, QWidget)

from . import category_icons, i18n, theme
from .branch_tree import BranchTree, iter_tree_items
from .canvas import DEFAULT_DIVIDER_COLOR, color_to_str, pick_color_alpha
from .db import (MOUNT_NAMES, CATEGORIES, connector_remark_key, decode_point_remarks, point_remark_key,
                 resolve_variant, supports_connector_remarks, supports_point_remarks, terminal_pin_label,
                 terminal_sequence, uses_pin_level_symbols)
from .device_preview import render_device_image
from .device_dialog import (NewDeviceDialog, fill_device_tree, last_device_scope,
                            remember_device_scope)
from .layout_state import remember_splitter
from .pin_grid import PinPointGrid


class _ScopeTabs(QTabBar):
    """设备库归属选择：直接点标签页，不使用下拉框。"""

    def __init__(self, scope="project", parent=None):
        super().__init__(parent)
        self.setExpanding(False)
        self.setUsesScrollButtons(False)
        self.addTab(i18n.tr("通用设备库"))
        self.addTab(i18n.tr("项目设备库"))
        self.set_scope(scope)

    def scope(self):
        return "global" if self.currentIndex() == 0 else "project"

    def set_scope(self, scope):
        self.setCurrentIndex(0 if str(scope or "") == "global" else 1)


def project_mode_key(db):
    """项目模式（有柜子/无柜子）在 QSettings 中的键：按工程绝对路径区分。"""
    path = str(getattr(db, "path", "") or "")
    if not path:
        return "project_mode/demo"
    try:
        path = os.path.abspath(path)
    except Exception:
        pass
    return "project_mode/" + path.replace("\\", "/")


def load_project_mode(db):
    """读取项目模式：'cabinet'（有柜子，默认）或 'none'（无柜子）。

    模式保存在工程数据库；旧版本 QSettings 值仅在工程内没有任何模式键时
    做一次性迁移，迁移后不再读取 QSettings。
    """
    if db.get_setting(db.PROJECT_MODE_KEY) is None:
        old = str(QSettings().value(project_mode_key(db), "cabinet") or "cabinet")
        if old == "none":
            db.create_none_cabinet()
    return db.get_project_mode()


def save_project_mode(db, mode):
    """保存项目模式到工程数据库（'none' 时自动创建无柜子项目记录）。"""
    if str(mode) == "none":
        # 已有普通柜子时 create_none_cabinet 返回 None，模式保持 cabinet
        if db.create_none_cabinet() is None:
            db.set_project_mode("cabinet")
    else:
        db.set_project_mode("cabinet")


def _try_select_category_root(tree, category_key):
    """设备树顶层节点的文本形如 "继电器（3）"，遍历匹配 category_key 后选中其第一个子设备。

    两级类型下顶层节点下先挂子类型分组，再挂设备；这里递归下探到第一个设备叶子。
    """
    category_key = (category_key or "").strip().lower()
    if not category_key:
        return
    target = next((key for key, label in CATEGORIES
                   if category_key in (key.lower(), label.lower())), category_key)

    def first_device(node):
        if isinstance(node.data(0, Qt.ItemDataRole.UserRole), int):
            return node
        for j in range(node.childCount()):
            got = first_device(node.child(j))
            if got is not None:
                return got
        return None

    for i in range(tree.topLevelItemCount()):
        node = tree.topLevelItem(i)
        data = node.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, dict) and data.get("category") == target and node.childCount():
            leaf = first_device(node)
            if leaf is not None:
                tree.setCurrentItem(leaf)
            tree.expandItem(node)
            return


class _RemarkPointGrid(PinPointGrid):
    def __init__(self, points, clicked):
        super().__init__(points, clicked=clicked)
        if self.chips:
            width = max(max(chip.width(), chip.fontMetrics().horizontalAdvance(chip.text()) + 8)
                        for chip in self.chips)
            for chip in self.chips:
                chip.setFixedWidth(width)
            self.setMinimumWidth(self.minimum_grid_width())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setMinimumHeight(self.fit_width(event.size().width()))


class _PartTextColor(QWidget):
    def __init__(self, color="", *, default_label="默认（沿用零部件）",
                 default_color="", title="文字颜色"):
        super().__init__()
        self._color = QColor(color or "")
        self._default_color = default_color
        self._title = title
        self.mode = QComboBox()
        self.mode.addItem(i18n.tr(default_label))
        self.mode.addItem(i18n.tr("自定义颜色"))
        self.mode.setCurrentIndex(1 if self._color.isValid() else 0)
        self.choose = QPushButton(i18n.tr("选择颜色…"))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.mode, 1)
        layout.addWidget(self.choose)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.choose.clicked.connect(self._choose_color)
        self._sync_button()

    def _mode_changed(self, index):
        if index == 1 and not self._color.isValid():
            self._choose_color()
        else:
            self._sync_button()

    def _choose_color(self):
        chosen = pick_color_alpha(self, color_to_str(self._color) or self._default_color,
                                  self._title)
        if chosen.isValid():
            self._color = chosen
        elif not self._color.isValid():
            self.mode.setCurrentIndex(0)
        self._sync_button()

    def _sync_button(self):
        custom = self.mode.currentIndex() == 1 and self._color.isValid()
        self.choose.setEnabled(custom)
        icon = QIcon()
        if custom:
            swatch = QPixmap(16, 16)
            swatch.fill(self._color)
            icon = QIcon(swatch)
        self.choose.setIcon(icon)

    def value(self):
        return color_to_str(self._color) if self.mode.currentIndex() == 1 else ""


class _PointRemarkEditor(QFrame):
    def __init__(self, part=None, *, compact=False, reserve_connector=False):
        super().__init__()
        self.setObjectName("pointRemarkPanel")
        self.setStyleSheet(
            "QFrame#pointRemarkPanel{border:1px solid palette(mid);border-radius:4px;}")
        part = part or {}
        self._drafts = {part.get("device_id"): decode_point_remarks(part.get("pin_remarks"))}
        self._device_id = None
        self._choices = []
        self._selection = {}
        self._key = None
        self._connector_keys = set()
        self._compact = compact
        self._reserve_connector = reserve_connector
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        if compact:
            self.tabs.addTab("1")
            self.tabs.setFixedHeight(self.tabs.sizeHint().height())
            self.tabs.removeTab(0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFixedHeight(30 if compact else 92)
        self.text = QPlainTextEdit()
        self.text.setFixedHeight(44 if compact else 64)
        grid = QGridLayout(self)
        grid.setContentsMargins(10, 8, 10, 8)
        grid.setColumnStretch(1, 1)
        if compact:
            grid.setAlignment(Qt.AlignmentFlag.AlignTop)
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        label_align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        grid.addWidget(self.tabs, 0, 1)
        self.points_label = QLabel(i18n.tr("点位:"))
        grid.addWidget(self.points_label, 1, 0, label_align)
        grid.addWidget(self.scroll, 1, 1)
        self.remark_label = QLabel(i18n.tr("点位备注:"))
        self.remark_label.setBuddy(self.text)
        grid.addWidget(self.remark_label, 2, 0, label_align)
        grid.addWidget(self.text, 2, 1)
        self.connector_label = QLabel(i18n.tr("插头备注:"))
        self.connector_text = QPlainTextEdit()
        self.connector_text.setFixedHeight(28 if compact else 56)
        self.connector_label.setBuddy(self.connector_text)
        grid.addWidget(self.connector_label, 3, 0, label_align)
        grid.addWidget(self.connector_text, 3, 1)
        self.connector_text.textChanged.connect(self._save_connector_remark)
        self.tabs.currentChanged.connect(self._show_points)
        self.text.textChanged.connect(self._save_remark)

    def set_device(self, device_id, device):
        previous = self.tabs.tabData(self.tabs.currentIndex()) if device_id == self._device_id else None
        self._device_id = device_id
        self._choices = []
        device = device or {}
        supported = supports_point_remarks(device)
        connector_supported = supports_connector_remarks(device)
        self._connector_keys = set()
        current = 0
        with QSignalBlocker(self.tabs):
            while self.tabs.count():
                self.tabs.removeTab(self.tabs.count() - 1)
            if supported or connector_supported:
                for index, conn in enumerate(device.get("connectors") or (), 1):
                    term = device.get("category") == "terminal"
                    group = (terminal_sequence(conn, index) if term else
                             conn.get("plug_no") or conn.get("model") or str(index))
                    tab = self.tabs.addTab(str(group))
                    self.tabs.setTabData(tab, conn["id"])
                    if connector_supported:
                        self._connector_keys.add(connector_remark_key(conn["id"]))
                    if conn["id"] == previous:
                        current = tab
                    points = []
                    for ordinal, pin in enumerate((conn.get("pins") or ()) if supported else (), 1):
                        label = (terminal_pin_label(group, pin) if term else
                                 str(pin.get("number") or ordinal))
                        points.append({"text": label,
                                       "payload": point_remark_key(conn["id"], pin["id"]),
                                       "tooltip": pin.get("description") or label})
                    self._choices.append(points)
            self.tabs.setCurrentIndex(current)
        self.setVisible(self._compact or bool(self._choices))
        for widget in (self.points_label, self.scroll, self.remark_label, self.text):
            widget.setVisible(self._compact or supported)
        show_connector = self._reserve_connector if self._compact else connector_supported
        self.connector_label.setVisible(show_connector)
        self.connector_text.setVisible(show_connector)
        self.connector_text.setEnabled(bool(self._connector_keys))
        self._show_points(self.tabs.currentIndex())

    def _show_points(self, index):
        points = self._choices[index] if 0 <= index < len(self._choices) else []
        grid = _RemarkPointGrid(points, self._pick_point)
        self.scroll.setWidget(grid)
        remembered = self._selection.get((self._device_id, self.tabs.tabData(index)))
        chip_index = next((i for i, point in enumerate(points) if point["payload"] == remembered), 0)
        self._pick_point(points[chip_index]["payload"] if points else None,
                         grid.chips[chip_index] if points else None)
        key = connector_remark_key(self.tabs.tabData(index))
        with QSignalBlocker(self.connector_text):
            self.connector_text.setPlainText(self._drafts.get(self._device_id, {}).get(key, ""))

    def _save_connector_remark(self):
        key = connector_remark_key(self.tabs.tabData(self.tabs.currentIndex()))
        if key in self._connector_keys:
            self._drafts.setdefault(self._device_id, {})[key] = self.connector_text.toPlainText()

    def _pick_point(self, key, chip):
        self._key = key
        for other in self.scroll.widget().chips:
            other.set_armed(other is chip)
        connector = self.tabs.tabData(self.tabs.currentIndex())
        self._selection[(self._device_id, connector)] = key
        self.text.setEnabled(key is not None)
        with QSignalBlocker(self.text):
            self.text.setPlainText(self._drafts.get(self._device_id, {}).get(key, ""))

    def _save_remark(self):
        if self._key is not None:
            self._drafts.setdefault(self._device_id, {})[self._key] = self.text.toPlainText()

    def values(self):
        active_keys = self._connector_keys | {point["payload"] for points in self._choices for point in points}
        return {key: text for key, text in self._drafts.get(self._device_id, {}).items()
                if key in active_keys and text.strip()}


def _symbol_targets(device):
    """Local selection preview follows placement order, without the upload thumbnail limit."""
    if not device:
        return
    connectors = device.get("connectors") or []
    if uses_pin_level_symbols(device):
        for conn in connectors:
            pins = conn.get("pins")
            if pins:
                pin = pins[0]
                label = str(pin.get("number") or pin.get("name") or "1")
                yield i18n.tr("首个点位") + " · " + label, conn["id"], [pin["id"]]
                return
    elif resolve_variant(device.get("category"), device.get("symbol_variant")) == "split":
        for index, conn in enumerate(connectors, 1):
            label = str(conn.get("plug_no") or conn.get("model") or index)
            yield i18n.tr("插头") + " · " + label, conn["id"], None
    else:
        yield i18n.tr("单体符号"), connectors[0]["id"] if len(connectors) == 1 else None, None


class _SymbolTile(QWidget):
    def __init__(self, device, target):
        super().__init__()
        self.device = device
        self.label, self.connector, self.pins = target
        self.setToolTip(self.label)
        self.setMinimumWidth(138)
        self._image = None

    def paintEvent(self, event):
        # Render only visible connectors and reuse the image while resizing.
        if self.device and self._image is None:
            from . import canvas
            dark = canvas.DARK_CANVAS
            try:
                canvas.DARK_CANVAS = False
                image = render_device_image(self.device, 960, 600, self.connector, self.pins,
                                            part_name="")
                if image and not image.isNull():
                    mask = image.createMaskFromColor(0xffffffff, Qt.MaskMode.MaskInColor)
                    bounds = QRegion(QBitmap.fromImage(mask)).boundingRect()
                    if not bounds.isEmpty():
                        self._image = image.copy(bounds.adjusted(-8, -8, 8, 8) & image.rect())
            except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                # A malformed library symbol must not prevent selecting another part.
                self._image = None
            finally:
                canvas.DARK_CANVAS = dark
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.white)
        painter.setPen(QColor("#435367"))
        center = Qt.AlignmentFlag.AlignCenter
        if not self._image or self._image.isNull():
            painter.drawText(self.rect(), center, self.label if not self.device else i18n.tr("暂无符号"))
            return
        caption = self.rect()
        caption.setHeight(self.fontMetrics().height() + 6)
        painter.drawText(caption, center, self.fontMetrics().elidedText(
            self.label, Qt.TextElideMode.ElideRight, self.width() - 8))
        area = self.rect().adjusted(4, caption.height(), -4, -4)
        size = self._image.size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = self.rect()
        target.setSize(size)
        target.moveCenter(area.center())
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(target, self._image)


class _PartSymbolPreview(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setAccessibleName(i18n.tr("符号预览"))
        self.setWidgetResizable(True)
        self.setMinimumHeight(110)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def set_device(self, device):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(1)
        for target in _symbol_targets(device):
            layout.addWidget(_SymbolTile(device, target), 1)
        if not layout.count():
            label = i18n.tr("暂无点位或插头") if device else i18n.tr("选择零部件查看符号")
            layout.addWidget(_SymbolTile(None, (label, None, None)))
        self.setWidget(row)
        self.horizontalScrollBar().setValue(0)


class PartDialog(QDialog):
    """新建/编辑项目零部件：先归属某个柜子的柜内/柜外，再关联设备或引用另一个柜子。

    零部件只关联整个设备；设备的插头由设备库定义并自动生成，
    在元件列表中作为零部件的子节点展示，拖动插头子节点即可单独放置。
    """

    edit_device_requested = Signal(int)

    def __init__(self, db, part=None, default_cabinet_id=None, default_mounting="cabinet",
                 preset_device_id=None, suggest_category=None, parent=None,
                 default_folder_id=None, no_cabinet=False):
        super().__init__(parent)
        self.db = db
        self.part = part
        self.setWindowTitle(i18n.tr("编辑元件" if part else "新建元件"))
        self.resize(930, 590)
        # 无柜子模式（或工程本身没有任何柜子）：不区分柜内/柜外
        self._no_cabinet = bool(no_cabinet or db.get_none_cabinet_id() is not None
                                or not db.list_cabinets())
        self._suggest_category = suggest_category
        self._default_folder_id = default_folder_id

        form = QFormLayout()
        self.ed_name = QLineEdit(part["name"] if part else "")
        self.ed_name.setPlaceholderText("项目中的应用名称，如：主控制器、回油压力传感器")
        # 批量新建：名称填基础名，数量 N → 自动生成 基础名1 … 基础名N
        self.sp_qty = QSpinBox()
        self.sp_qty.setRange(1, 99)
        self.sp_qty.setValue(1)
        self.sp_qty.setSuffix(i18n.tr(" 个"))
        self.sp_qty.setToolTip("批量新建：名称填基础名（如 KA），数量填 10 → 自动生成 KA1~KA10")
        self.lbl_qty = QLabel("数量:")
        if part is None:
            self.ed_name.setPlaceholderText("基础名称，如 KA；数量填 10 → 自动生成 KA1~KA10")
        else:
            self.sp_qty.setVisible(False)
            self.lbl_qty.setVisible(False)
        self.cb_cabinet = QComboBox()
        self._fill_cabinets(part.get("cabinet_id") if part else default_cabinet_id)
        self.cb_mount = QComboBox()
        for key, label in MOUNT_NAMES.items():
            self.cb_mount.addItem(i18n.trf("{mount}零部件", mount=i18n.tr(label)), key)
        idx = self.cb_mount.findData(part.get("mounting") if part else default_mounting)
        self.cb_mount.setCurrentIndex(max(0, idx))
        # 文件夹：把同一类型的物料归类（按柜子 + 柜内/柜外区分）
        self.cb_folder = QComboBox()
        self.b_new_folder = QPushButton(i18n.tr("新建…"))
        self.b_new_folder.setToolTip(i18n.tr("在当前位置新建元件文件夹"))
        self.b_new_folder.setIcon(theme.folder_icon(16))
        self.b_new_folder.setIconSize(QSize(16, 16))
        row_h = self.cb_folder.sizeHint().height()
        self.cb_folder.setFixedHeight(row_h)
        self.b_new_folder.setFixedHeight(row_h)
        self.b_new_folder.clicked.connect(self._new_folder)
        folder_row = QHBoxLayout()
        folder_row.setContentsMargins(0, 0, 0, 0)
        folder_row.setSpacing(6)
        folder_row.addWidget(self.cb_folder, 1, Qt.AlignmentFlag.AlignVCenter)
        folder_row.addWidget(self.b_new_folder, 0, Qt.AlignmentFlag.AlignVCenter)
        folder_w = QWidget()
        folder_w.setLayout(folder_row)
        self.lbl_folder = QLabel("文件夹:")
        self.lbl_folder.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._refresh_folders(part.get("part_folder_id") if part else default_folder_id)
        self.ed_remark = QPlainTextEdit(part.get("remark", "") if part else "")
        self.ed_remark.setFixedHeight(56)

        form.addRow("名称:", self.ed_name)
        form.addRow(self.lbl_qty, self.sp_qty)
        form.addRow("所属柜子:", self.cb_cabinet)
        self.lbl_mount = QLabel("位置:")
        form.addRow(self.lbl_mount, self.cb_mount)
        form.addRow(self.lbl_folder, folder_w)
        form.addRow(i18n.tr("元件备注:"), self.ed_remark)
        self.text_color = _PartTextColor(part.get("text_color") if part else "")
        form.addRow(i18n.tr("文字颜色:"), self.text_color)
        self.point_remarks = _PointRemarkEditor(part)
        form.addRow(self.point_remarks)
        # 无柜子模式：不区分柜内/柜外，隐藏位置行
        if self._no_cabinet:
            self.lbl_mount.setVisible(False)
            self.cb_mount.setVisible(False)

        self.b_new_dev = QPushButton(i18n.tr("新建设备…"))
        self.b_new_dev.setToolTip(i18n.tr("新建设备时可选择添加到通用设备库（跨项目共享）或当前项目设备库"))
        self.b_new_dev.clicked.connect(self._new_device)
        self.b_edit_dev = QPushButton(i18n.tr("修改零部件…"))
        self.b_edit_dev.setVisible(part is not None)
        self.b_edit_dev.clicked.connect(self._edit_selected_device)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        # 来源库：通过标签页选择通用 / 项目设备库。
        sel = self.db.device_definition_edit_target(part.get("device_id")) if part else preset_device_id
        self._initial_device = sel
        self._source_reselected = False
        init_scope = self.db.device_scope(sel) if sel else last_device_scope("project")
        self.scope_tabs = _ScopeTabs(init_scope)
        self.device_search = QLineEdit()
        self.device_search.setPlaceholderText(i18n.tr("搜索零部件名称或物料号"))
        self.device_search.setClearButtonEnabled(True)
        self.device_search.textChanged.connect(self._search_devices)
        self._reload_devices(sel)
        self.lbl_dev_cat = QLabel("")

        # suggest_category：在设备树里自动选中该类别的第一个设备
        if sel is None and suggest_category:
            _try_select_category_root(self.tree, suggest_category)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)

        dev_row = QHBoxLayout()
        dev_row.setContentsMargins(0, 0, 0, 0)
        dev_row.setSpacing(8)
        dev_row.addWidget(self.scope_tabs, 1)
        dev_row.addWidget(self.b_edit_dev)
        dev_row.addWidget(self.b_new_dev)

        info = QGroupBox(i18n.tr("元件信息"))
        info_layout = QVBoxLayout(info)
        info_layout.addLayout(form)
        info_layout.addStretch(1)

        source = QGroupBox(i18n.tr("元件来源库"))
        source_layout = QVBoxLayout(source)
        source_layout.addLayout(dev_row)
        source_layout.addWidget(self.device_search)
        self.symbol_preview = _PartSymbolPreview()
        preview_box = QGroupBox(i18n.tr("符号预览"))
        QVBoxLayout(preview_box).addWidget(self.symbol_preview)
        browser = QSplitter(Qt.Orientation.Vertical)
        browser.setChildrenCollapsible(False)
        browser.addWidget(self.tree)
        browser.addWidget(preview_box)
        browser.setSizes([310, 200])
        remember_splitter(browser, "ui/part_symbol_split")
        source_layout.addWidget(browser, 1)
        source_layout.addWidget(self.lbl_dev_cat)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(info)
        split.addWidget(source)
        split.setStretchFactor(1, 1)
        split.setSizes([350, 550])
        remember_splitter(split, "ui/part_dialog_split")

        v = QVBoxLayout(self)
        v.addWidget(split, 1)
        v.addWidget(btns)

        self.cb_cabinet.currentIndexChanged.connect(lambda *_: self._refresh_folders())
        self.cb_mount.currentIndexChanged.connect(lambda *_: self._refresh_folders())
        self.scope_tabs.currentChanged.connect(self._on_scope_changed)
        self.tree.itemSelectionChanged.connect(self._sync_preview)
        self.tree.itemClicked.connect(self._confirm_source_selection)
        self.tree.itemActivated.connect(self._confirm_source_selection)
        self._sync_preview()

    def _fill_cabinets(self, select_id):
        self.cb_cabinet.clear()
        cabinets = self.db.list_cabinets()
        for c in cabinets:
            self.cb_cabinet.addItem(c["name"], c["id"])
        if not cabinets or select_id is None:
            # 项目可以没有柜子（或零部件不归属任何柜子）：允许“未分配柜子”
            self.cb_cabinet.addItem(i18n.tr("（未分配柜子）"), None)
        if select_id is None:
            self.cb_cabinet.setCurrentIndex(self.cb_cabinet.count() - 1)
            return
        idx = self.cb_cabinet.findData(select_id)
        self.cb_cabinet.setCurrentIndex(max(0, idx))

    def _refresh_folders(self, select_id=None):
        """按当前柜子 + 柜内/柜外列出零部件文件夹（首项为“未分类”）。"""
        if not hasattr(self, "cb_folder"):
            return
        if select_id is None:
            select_id = self.cb_folder.currentData() if self.cb_folder.count() else \
                self._default_folder_id
        cab_id = self.cb_cabinet.currentData()
        mounting = self.cb_mount.currentData()
        self.cb_folder.blockSignals(True)
        self.cb_folder.clear()
        self.cb_folder.addItem(i18n.tr("（未分类）"), None)
        if cab_id is not None:
            for f in self.db.list_part_folders(cab_id, mounting):
                self.cb_folder.addItem(f["path"], f["id"])
        idx = self.cb_folder.findData(select_id) if select_id is not None else 0
        self.cb_folder.setCurrentIndex(max(0, idx))
        self.cb_folder.blockSignals(False)

    def _new_folder(self):
        cab_id = self.cb_cabinet.currentData()
        if cab_id is None:
            QMessageBox.warning(self, i18n.tr("未指定柜子"), i18n.tr("请先选择所属柜子。"))
            return
        name, ok = QInputDialog.getText(self, i18n.tr("新建文件夹"), i18n.tr("文件夹名称："))
        if not ok or not name.strip():
            return
        fid = self.db.create_part_folder(name.strip(), cabinet_id=cab_id,
                                         mounting=self.cb_mount.currentData())
        self._refresh_folders(fid)

    def _search_devices(self, text):
        self._reload_devices()
        self._sync_preview()

    def _reload_devices(self, select_id=None):
        """按“来源库”重新填充设备树（项目库/通用库分开列出）。"""
        if not hasattr(self, "scope_tabs"):
            return
        scope = self.scope_tabs.scope()
        query = self.device_search.text().strip()
        devices = self.db.list_devices(query, scope=scope)
        if self.part is None:
            # 端子类设备只用于“新建端子排”，不能作为普通零部件关联；
            # 编辑已有零部件时保留完整列表，避免历史端子引用无法打开
            devices = [d for d in devices if d.get("category") != "terminal"]
        if select_id is None and self.tree.currentItem() is not None:
            cur = self.tree.currentItem().data(0, Qt.ItemDataRole.UserRole)
            if any(d.get("id") == cur for d in devices):
                select_id = cur
        if select_id is None and self.part is not None:
            available = {d["id"] for d in devices}
            select_id = next((did for did in (self._initial_device, self.part.get("device_id"))
                              if did in available), None)
        fill_device_tree(self.tree, devices, select_id, scope=scope,
                         expand=bool(query), hide_empty=bool(query))

    def _on_scope_changed(self, *_):
        """切换来源库：记住这次选择（下次新建默认沿用），并重新列出该库型号。"""
        remember_device_scope(self.scope_tabs.scope())
        self._reload_devices()
        self._sync_preview()
        if (self.part is None and self._suggest_category
                and self.selected_device_id() is None):
            _try_select_category_root(self.tree, self._suggest_category)

    def _sync_preview(self):
        did = self.selected_device_id()
        dev = self.db.get_device_full(did) if did is not None else None
        # setText 会重置 modified，手动填写后切换型号则保留用户的名称。
        if self.part is None and dev and (not self.ed_name.isModified()
                                          or not self.ed_name.text().strip()):
            self.ed_name.setText(dev["name"])
        self.symbol_preview.set_device(dev)
        dev = self.db.expand_terminal_block(self.part, dev)
        self.b_edit_dev.setEnabled(bool(dev))
        remark_device_id = self._device_for_save()
        remark_device = dev
        if self.part and remark_device_id != did:
            _, remark_device = self.db.get_part_context(self.part["id"])
        if remark_device and self.part and remark_device_id not in self.point_remarks._drafts:
            _, old = self.db.get_part_context(self.part["id"])
            refs = self.db.device_pin_references(old, remark_device)
            remarks = self.point_remarks._drafts.get(self.part.get("device_id"), {})
            mapped = self.db._remap_snapshot_refs({"pin_remarks": remarks}, refs)
            self.point_remarks._drafts[remark_device_id] = mapped["pin_remarks"]
        self.point_remarks.set_device(remark_device_id, remark_device)
        if not dev:
            self.lbl_dev_cat.setText("")
            return
        conns = dev.get("connectors") or []
        pins_n = sum(len(c.get("pins", [])) for c in conns)
        self.lbl_dev_cat.setText(
            i18n.trf("已关联设备：{name}  {pn}    插头 {conns} 个 / 点位 {pins} 个（自动生成）",
                     name=dev['name'], pn=dev['part_number'],
                     conns=len(conns), pins=pins_n))

    def _device_for_save(self):
        selected = self.selected_device_id()
        if self.part and selected == self._initial_device and not self._source_reselected:
            return self.part.get("device_id")
        return selected

    def _confirm_source_selection(self, item, _column):
        if item.data(0, Qt.ItemDataRole.UserRole) == self._initial_device and not self._source_reselected:
            self._source_reselected = True
            self._sync_preview()

    def _edit_selected_device(self):
        device_id = self.selected_device_id()
        if device_id is None:
            return
        self.edit_device_requested.emit(device_id)
        self._reload_devices(device_id)
        self._sync_preview()

    def _new_device(self):
        """新建设备型号：选择归属库，点击“添加至设备库”后立即刷新设备树。"""
        dlg = NewDeviceDialog(self.db, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.created_device_id is None:
            return
        # 新建设备可能落在通用库或项目库：切到对应来源库并选中新设备
        cid = dlg.created_device_id
        scope = self.db.device_scope(cid) or "project"
        self.scope_tabs.set_scope(scope)
        self._reload_devices(cid)
        self._sync_preview()

    def selected_device_id(self):
        item = self.tree.currentItem()
        if item is None:
            return None
        did = item.data(0, Qt.ItemDataRole.UserRole)
        return did if isinstance(did, int) else None

    def _on_ok(self):
        if not self.ed_name.text().strip():
            QMessageBox.warning(self, i18n.tr("名称不能为空"),
                                i18n.tr("请填写该零部件在本项目中的名称。"))
            return
        # 零部件可以不分配柜子（无柜子项目 / “未分配柜子”分组）
        if self.selected_device_id() is None:
            QMessageBox.warning(self, i18n.tr("未关联设备"),
                                i18n.tr("请选择设备库中的具体型号。"))
            return
        # 元件重名拦截：与工程内已有标识重复时直接拒绝保存（批量新建自动编号除外）
        name = self.ed_name.text().strip()
        if self.result_quantity() == 1:
            exclude_id = self.part.get("id") if self.part else None
            if self.db.project_part_name_exists(name, exclude_id=exclude_id) is not None:
                QMessageBox.warning(
                    self, i18n.tr("元件重名"),
                    i18n.trf("工程中已存在元件标识“{name}”，请更换名称。", name=name))
                return
        if self.part and self._device_for_save() != self.part.get("device_id"):
            notice = QMessageBox(QMessageBox.Icon.Information, i18n.tr("更换零部件"),
                                 i18n.tr("更换元件对应的零部件后，原有点位连接将断开，请重新连接。"),
                                 parent=self)
            notice.addButton(i18n.tr("确认"), QMessageBox.ButtonRole.AcceptRole)
            notice.exec()
        remember_device_scope(self.scope_tabs.scope())
        self.accept()

    def result_quantity(self):
        """批量新建数量（编辑已有零部件时固定为 1）。"""
        if self.part is not None:
            return 1
        return max(1, int(self.sp_qty.value()))

    def result_fields(self):
        """返回写入 project_parts 的字段。

        「类型」与「引用柜子」两行已从对话框移除：数据库字段保留，
        这里统一写入默认值（普通设备零部件、无柜子引用）。
        """
        device_id = self._device_for_save()
        original_connector = (self.part.get("connector_id")
                              if self.part and device_id == self.part.get("device_id") else None)
        return {
            "name": self.ed_name.text().strip(),
            "kind": "device",
            "cabinet_id": (self.db.get_none_cabinet_id() if self._no_cabinet
                           else self.cb_cabinet.currentData()),
            "mounting": "cabinet" if self._no_cabinet else self.cb_mount.currentData(),
            "device_id": device_id,
            "link_cabinet_id": None,
            "remark": self.ed_remark.toPlainText(),
            "pin_remarks": self.point_remarks.values(),
            "text_color": self.text_color.value(),
            "connector_id": original_connector,
            "part_folder_id": self.cb_folder.currentData(),
        }


class TerminalPartDialog(QDialog):
    """项目内新建端子排：选择设备库中的 1 片端子型号 + 端子数量。

    设备库型号只含 1 片端子（1 个端子序号 + 引脚，引脚名决定点位标号，如 A/B → 1A/1B）；
    项目里只记录端子数量并直接引用该型号，不在项目设备库中复制新设备。
    """

    def __init__(self, db, default_cabinet_id=None, default_mounting="cabinet",
                 default_folder_id=None, parent=None):
        super().__init__(parent)
        self.db = db
        self._default_folder_id = default_folder_id
        self.setWindowTitle(i18n.tr("新建端子排"))
        self.resize(740, 725)
        form = QFormLayout(self)
        self.device_tree = BranchTree()
        self.device_tree.setHeaderHidden(True)
        self.device_tree.setMinimumHeight(125)
        self.device_tree.viewport().installEventFilter(self)
        reserve_connector = self._fill_devices()
        self.ed_name = QLineEdit()
        self.sp_count = QSpinBox()
        self.sp_count.setRange(1, 500)
        self.sp_count.setValue(10)
        self.sp_count.setSuffix(i18n.tr(" 个端子"))
        self.cb_cabinet = QComboBox()
        cabinets = db.list_cabinets()
        # 无柜子项目（或工程本身没有任何柜子）：不区分柜内/柜外
        self._no_cabinet = bool(db.get_none_cabinet_id() is not None or not cabinets)
        for c in cabinets:
            self.cb_cabinet.addItem(c["name"], c["id"])
        if not cabinets:
            # 项目可以没有柜子：端子排允许“未分配柜子”直接使用
            self.cb_cabinet.addItem(i18n.tr("（未分配柜子）"), None)
            self.cb_cabinet.setCurrentIndex(0)
        else:
            idx = self.cb_cabinet.findData(default_cabinet_id) if default_cabinet_id else 0
            self.cb_cabinet.setCurrentIndex(max(0, idx))
        self.cb_mount = QComboBox()
        for key, label in MOUNT_NAMES.items():
            self.cb_mount.addItem(i18n.trf("{mount}零部件", mount=i18n.tr(label)), key)
        midx = self.cb_mount.findData(default_mounting)
        self.cb_mount.setCurrentIndex(max(0, midx))
        self.cb_folder = QComboBox()
        self.b_new_folder = QPushButton(i18n.tr("新建…"))
        self.b_new_folder.setIcon(theme.folder_icon(16))
        self.b_new_folder.setIconSize(QSize(16, 16))
        row_h = self.cb_folder.sizeHint().height()
        self.cb_folder.setFixedHeight(row_h)
        self.b_new_folder.setFixedHeight(row_h)
        self.b_new_folder.clicked.connect(self._new_folder)
        folder_row = QHBoxLayout()
        folder_row.setContentsMargins(0, 0, 0, 0)
        folder_row.setSpacing(6)
        folder_row.addWidget(self.cb_folder, 1, Qt.AlignmentFlag.AlignVCenter)
        folder_row.addWidget(self.b_new_folder, 0, Qt.AlignmentFlag.AlignVCenter)
        folder_w = QWidget()
        folder_w.setLayout(folder_row)

        form.addRow("端子排名称:", self.ed_name)
        self.symbol_preview = _PartSymbolPreview()
        self.symbol_preview.setMinimumWidth(155)
        models = QHBoxLayout()
        models.addWidget(self.device_tree, 2)
        models.addWidget(self.symbol_preview, 1)
        form.addRow("端子型号（设备库）:", models)
        form.addRow("端子数量:", self.sp_count)
        form.addRow("所属柜子:", self.cb_cabinet)
        self.lbl_mount = QLabel("位置:")
        self.lbl_mount.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_folder = QLabel("文件夹:")
        self.lbl_folder.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.addRow(self.lbl_mount, self.cb_mount)
        form.addRow(self.lbl_folder, folder_w)
        self.ed_remark = QPlainTextEdit()
        self.ed_remark.setFixedHeight(56)
        form.addRow(i18n.tr("元件备注:"), self.ed_remark)
        self.text_color = _PartTextColor()
        form.addRow(i18n.tr("文字颜色:"), self.text_color)
        self.point_remarks = _PointRemarkEditor(compact=True, reserve_connector=reserve_connector)
        form.addRow(self.point_remarks)
        # 无柜子项目不需要区分柜内/柜外：隐藏位置行
        if self._no_cabinet:
            self.lbl_mount.setVisible(False)
            self.cb_mount.setVisible(False)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

        self.device_tree.itemSelectionChanged.connect(self._sync_layers)
        self.sp_count.valueChanged.connect(self._sync_layers)
        self.cb_cabinet.currentIndexChanged.connect(lambda *_: self._refresh_folders())
        self.cb_mount.currentIndexChanged.connect(lambda *_: self._refresh_folders())
        self._sync_layers()
        self._refresh_folders()

    def _fill_devices(self):
        devices = [d for d in self.db.list_devices("") if d.get("category") == "terminal"]
        # 用设备库同一套分类树，保留多层子类型与无子类型的型号。
        fill_device_tree(self.device_tree, devices, devices[0]["id"] if devices else None,
                         category="terminal")
        reserve_connector = False
        for item in iter_tree_items(self.device_tree):
            device_id = item.data(0, Qt.ItemDataRole.UserRole)
            if not isinstance(device_id, int):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                continue
            full = self.db.get_device_full(device_id) or {}
            reserve_connector = reserve_connector or supports_connector_remarks(full)
            conns = full.get("connectors") or []
            # 1 片端子 = 1 个端子序号，引脚数由端子序号内的引脚决定
            pins = sum(len(c.get("pins") or []) for c in conns)
            suffix = (i18n.trf("（{n} 个引脚）", n=pins) if conns
                      else i18n.tr("（未定义点位）"))
            item.setText(0, item.text(0) + suffix)
        return reserve_connector

    def _selected_device_id(self):
        item = next(iter(self.device_tree.selectedItems()), None)
        data = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        return data if isinstance(data, int) else None

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.MouseButtonPress
                and watched is self.device_tree.viewport()
                and event.button() == Qt.MouseButton.LeftButton):
            item = self.device_tree.itemAt(event.position().toPoint())
            if item is None or not (item.flags() & Qt.ItemFlag.ItemIsSelectable):
                self.device_tree.clearSelection()
        return super().eventFilter(watched, event)

    def _sync_layers(self):
        did = self._selected_device_id()
        full = (self.db.get_device_full(did) or {}) if did is not None else {}
        if getattr(self, "_preview_id", -1) != did:
            self.symbol_preview.set_device(full)
            self._preview_id = did
        connectors = full.get("connectors") or []
        self.point_remarks.set_device(
            did, self.db.expand_terminal_block({"quantity": self.sp_count.value()}, full))
        if full and not any(c.get("pins") for c in connectors):
            hint = i18n.tr("该型号还没有插头与引脚，请先在设备库中定义。")
        elif len(connectors) > 1:
            hint = i18n.trf("该型号含 {n} 个端子序号（多层端子）：每片端子会复制全部端子序号。",
                            n=len(connectors))
        else:
            hint = ""
        self.point_remarks.setToolTip(hint)

    def _refresh_folders(self, select_id=None):
        if select_id is None:
            select_id = self.cb_folder.currentData() if self.cb_folder.count() else \
                self._default_folder_id
        cab_id = self.cb_cabinet.currentData()
        self.cb_folder.blockSignals(True)
        self.cb_folder.clear()
        self.cb_folder.addItem(i18n.tr("（未分类）"), None)
        if cab_id is not None:
            for f in self.db.list_part_folders(cab_id, self.cb_mount.currentData()):
                self.cb_folder.addItem(f["path"], f["id"])
        idx = self.cb_folder.findData(select_id) if select_id is not None else 0
        self.cb_folder.setCurrentIndex(max(0, idx))
        self.cb_folder.blockSignals(False)

    def _new_folder(self):
        cab_id = self.cb_cabinet.currentData()
        if cab_id is None:
            QMessageBox.warning(self, i18n.tr("未指定柜子"), i18n.tr("请先选择所属柜子。"))
            return
        name, ok = QInputDialog.getText(self, i18n.tr("新建文件夹"), i18n.tr("文件夹名称："))
        if not ok or not name.strip():
            return
        fid = self.db.create_part_folder(name.strip(), cabinet_id=cab_id,
                                         mounting=self.cb_mount.currentData())
        self._refresh_folders(fid)

    def _on_ok(self):
        if self._selected_device_id() is None:
            QMessageBox.warning(self, i18n.tr("未选择型号"),
                                i18n.tr("请先在设备库中新建端子排型号（端子分类）。"))
            return
        if not self.ed_name.text().strip():
            QMessageBox.warning(self, i18n.tr("名称不能为空"), i18n.tr("请填写端子排名称。"))
            self.ed_name.setFocus()
            return
        if (not self._no_cabinet and self.db.list_cabinets()
                and self.cb_cabinet.currentData() is None):
            QMessageBox.warning(self, i18n.tr("未指定柜子"), i18n.tr("请选择所属柜子。"))
            return
        self.accept()

    def result_fields(self):
        return {
            "base_device_id": self._selected_device_id(),
            "remark": self.ed_remark.toPlainText(),
            "pin_remarks": self.point_remarks.values(),
            "text_color": self.text_color.value(),
            "count": self.sp_count.value(),
            "name": self.ed_name.text().strip(),
            "cabinet_id": (self.db.get_none_cabinet_id() if self._no_cabinet
                           else self.cb_cabinet.currentData()),
            "mounting": "cabinet" if self._no_cabinet else self.cb_mount.currentData(),
            "part_folder_id": self.cb_folder.currentData(),
        }


class CabinetDialog(QDialog):
    """编辑项目柜子的名称、柜体设备和备注。"""

    library_changed = Signal()

    def __init__(self, db, cabinet=None, parent=None):
        super().__init__(parent)
        self.db = db
        self.cabinet = cabinet
        self._body = db.get_cabinet_body_part(cabinet["id"]) if cabinet else None
        self.setWindowTitle(i18n.tr("编辑柜子" if cabinet else "新建柜子"))
        self.setMinimumWidth(480)
        form = QFormLayout(self)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.ed_name = QLineEdit(cabinet["name"] if cabinet else "B 柜")
        self.ed_remark = QPlainTextEdit(cabinet.get("remark", "") if cabinet else "")
        self.ed_remark.setFixedHeight(56)
        form.addRow(i18n.tr("柜子名称:"), self.ed_name)
        form.addRow(i18n.tr("元件备注:"), self.ed_remark)
        self.text_color = _PartTextColor((self._body or {}).get("text_color"))
        form.addRow(i18n.tr("文字颜色:"), self.text_color)

        self.cb_scope = QComboBox()
        self.cb_scope.addItem(i18n.tr("通用设备库"), "global")
        self.cb_scope.addItem(i18n.tr("项目设备库"), "project")
        cur_dev = (self._body or {}).get("device_id")
        init_scope = self.db.device_scope(cur_dev) if cur_dev else last_device_scope("project")
        self.cb_scope.setCurrentIndex(max(0, self.cb_scope.findData(init_scope)))
        form.addRow(i18n.tr("来源库:"), self.cb_scope)

        dev_w = QWidget()
        dev_row = QHBoxLayout(dev_w)
        dev_row.setContentsMargins(0, 0, 0, 0)
        self.cb_device = QComboBox()
        self.cb_device.setIconSize(QSize(16, 16))
        dev_row.addWidget(self.cb_device, 1, Qt.AlignmentFlag.AlignVCenter)
        b_lib = QPushButton(i18n.tr("设备库…"))
        b_lib.clicked.connect(self._open_library)
        dev_row.addWidget(b_lib, 0, Qt.AlignmentFlag.AlignVCenter)
        form.addRow(i18n.tr("柜体设备（设备库）:"), dev_w)
        label = form.labelForField(dev_w)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.point_remarks = _PointRemarkEditor(self._body)
        form.addRow(self.point_remarks)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        form.addRow(btns)
        self._fill_devices()
        self.cb_scope.activated.connect(self._on_scope_changed)
        self.cb_device.currentIndexChanged.connect(self._sync_cabinet_points)

    def _on_scope_changed(self, *_):
        """切换来源库：记住选择，并只列出该库里的柜体设备。"""
        keep = self.cb_device.currentData()
        remember_device_scope(self.cb_scope.currentData() or "project")
        self._fill_devices(keep)

    def _fill_devices(self, preferred=None):
        """列出所选设备库中 category='cabinet' 的柜体设备，显示插头数。

        编辑时优先回显当前关联；切换来源库时优先保留原选择（若该库中存在）。
        """
        cur_id = (self._body or {}).get("device_id")
        scope = str(self.cb_scope.currentData() or "project")
        icon = category_icons.category_icon("cabinet")
        with QSignalBlocker(self.cb_device):
            self.cb_device.clear()
            for dev in self.db.list_devices("", scope=scope):
                if dev.get("category") != "cabinet":
                    continue
                full = self.db.get_device_full(dev["id"])
                n_conn = len(full.get("connectors", [])) if full else 0
                self.cb_device.addItem(
                    icon, i18n.trf("{name}（{n} 个插头）", name=dev["name"], n=n_conn), dev["id"])
            target = preferred if preferred is not None else cur_id
            index = self.cb_device.findData(target) if target is not None else -1
            self.cb_device.setCurrentIndex(max(0, index))
        self._sync_cabinet_points()

    def _sync_cabinet_points(self, *_):
        did = self.cb_device.currentData()
        device = self.db.get_device_full(did) if did is not None else None
        self.point_remarks.set_device(did, device)

    def _open_library(self):
        """打开设备库管理，方便现场新建柜体设备（含重载/多针插头）。

        设备库内部的新建入口（NewDeviceDialog）自带「保存到通用/项目设备库」选择，
        与柜子对话框共用同一记忆键；关闭后按当前设备所属库刷新柜体设备列表。
        """
        from .device_dialog import DeviceLibraryDialog
        dlg = DeviceLibraryDialog(self.db, self)
        # 柜体设备的插头/点位改动需实时同步到主窗口元件列表
        dlg.library_changed.connect(self.library_changed.emit)
        dlg.exec()
        keep = self.cb_device.currentData()
        if keep is not None:
            scope = self.db.device_scope(keep)
            idx = self.cb_scope.findData(scope)
            if idx >= 0 and idx != self.cb_scope.currentIndex():
                self.cb_scope.blockSignals(True)
                self.cb_scope.setCurrentIndex(idx)
                self.cb_scope.blockSignals(False)
        self._fill_devices(keep)

    def _on_ok(self):
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, i18n.tr("名称不能为空"), i18n.tr("请填写柜子名称。"))
            return
        # 柜子名称不可重复（编辑时排除自身）
        cur_id = self.cabinet["id"] if self.cabinet else None
        if self.db.cabinet_name_exists(name, exclude_id=cur_id):
            QMessageBox.warning(self, i18n.tr("名称重复"),
                                i18n.trf("已存在名为 “{name}” 的柜子，请换一个名称。",
                                         name=name))
            return
        if self.cb_device.currentData() is None:
            QMessageBox.warning(
                self, i18n.tr("未关联柜体设备"),
                i18n.tr("柜子必须从零件库中调用柜体设备（柜子分类）。\n"
                        "请点击右侧“设备库…”按钮，先在设备库中新建柜子类型设备并定义其插头。"))
            return
        remember_device_scope(self.cb_scope.currentData() or "project")
        self.accept()

    def result_fields(self):
        return {
            "name": self.ed_name.text().strip(),
            "remark": self.ed_remark.toPlainText(),
            "pin_remarks": self.point_remarks.values(),
            "text_color": self.text_color.value(),
            "device_id": self.cb_device.currentData(),
        }


class CabinetManagerDialog(QDialog):
    """柜子管理：项目可有多个柜子，柜子本身可作为柜外零部件被其他柜子引用。"""

    library_changed = Signal()

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle(i18n.tr("柜子管理"))
        self.resize(520, 420)
        v = QVBoxLayout(self)
        # 项目模式：有柜子（柜内/柜外 + 分界线）或无柜子（零部件平铺，不区分柜内/柜外）
        self.box_mode = QGroupBox("项目模式")
        mrow = QHBoxLayout(self.box_mode)
        self.rb_cabinet = QRadioButton("有柜子模式（柜内 / 柜外 + 分界线）")
        self.rb_none = QRadioButton("无柜子模式（不区分柜内 / 柜外）")
        (self.rb_none if load_project_mode(db) == "none" else self.rb_cabinet
         ).setChecked(True)
        mrow.addWidget(self.rb_cabinet)
        mrow.addWidget(self.rb_none)
        v.addWidget(self.box_mode)
        self.lbl_hint = QLabel("")
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.setStyleSheet("color:palette(mid);")
        v.addWidget(self.lbl_hint)
        v.addWidget(QLabel("柜子（创建后自动生成图纸文件夹与\"零部件说明\"文件夹）:"))
        self.listw = QListWidget()
        self.listw.itemDoubleClicked.connect(lambda *_: self._edit())
        v.addWidget(self.listw, 1)
        btns = QHBoxLayout()
        self.b_new = QPushButton("新建柜子")
        self.b_edit = QPushButton(i18n.tr("柜子属性…"))
        self.b_del = QPushButton("删除")
        btns.addWidget(self.b_new)
        btns.addWidget(self.b_edit)
        btns.addWidget(self.b_del)
        btns.addStretch(1)
        self.b_close = QPushButton("关闭")
        btns.addWidget(self.b_close)
        v.addLayout(btns)

        self.b_new.clicked.connect(self._new)
        self.b_edit.clicked.connect(self._edit)
        self.b_del.clicked.connect(self._delete)
        self.b_close.clicked.connect(self.accept)
        self.rb_cabinet.toggled.connect(
            lambda checked: checked and self._on_mode_changed())
        self.rb_none.toggled.connect(
            lambda checked: checked and self._on_mode_changed())
        self._sync_mode_ui()
        self.refresh()

    def _on_mode_changed(self):
        """切换项目模式：写入工程数据库并通知主窗口按新模式刷新。"""
        want = "none" if self.rb_none.isChecked() else "cabinet"
        save_project_mode(self.db, want)
        actual = load_project_mode(self.db)
        if actual != want:
            # 互斥导致切换未生效：把单选框恢复到实际模式（避免递归触发）
            target = self.rb_cabinet if actual == "cabinet" else self.rb_none
            target.blockSignals(True)
            target.setChecked(True)
            target.blockSignals(False)
        self._sync_mode_ui()
        self.refresh()
        self.library_changed.emit()

    def _sync_mode_ui(self):
        none = not self.rb_cabinet.isChecked()
        for w in (self.listw, self.b_new, self.b_edit, self.b_del):
            w.setEnabled(not none)
        has_regular = self.db.has_regular_cabinet()
        has_none = self.db.get_none_cabinet_id() is not None
        self.rb_none.setEnabled(not has_regular)
        self.rb_none.setToolTip(i18n.tr("已有柜子时不能创建无柜子项目") if has_regular else "")
        self.rb_cabinet.setEnabled(not has_none)
        self.rb_cabinet.setToolTip(i18n.tr("请先删除无柜子项目") if has_none else "")
        self.lbl_hint.setText(
            i18n.tr("无柜子模式：零部件平铺显示，不区分柜内/柜外，无需分界线。"
                    "（柜子数据保留，切回有柜子模式即可恢复）") if none else
            i18n.tr("有柜子模式：柜子下区分柜内/柜外，可按图纸添加柜内外分界线。"))


    def refresh(self):
        current = self._current_id()
        self.listw.clear()
        for c in self.db.list_cabinets():
            item = QListWidgetItem(c["name"])
            item.setData(Qt.ItemDataRole.UserRole, c["id"])
            self.listw.addItem(item)
            if c["id"] == current:
                self.listw.setCurrentItem(item)

    def _current_id(self):
        item = self.listw.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _new(self):
        dlg = CabinetDialog(self.db, parent=self)
        dlg.library_changed.connect(self.library_changed.emit)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.create_cabinet(**dlg.result_fields())
            self.refresh()
            self.library_changed.emit()

    def _edit(self):
        cid = self._current_id()
        if cid is None:
            return
        cab = self.db.get_cabinet(cid)
        if cab is None:
            return
        dlg = CabinetDialog(self.db, cab, self)
        dlg.library_changed.connect(self.library_changed.emit)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.update_cabinet(cid, **dlg.result_fields())
            self.refresh()
            self.library_changed.emit()

    def _delete(self):
        cid = self._current_id()
        if cid is None:
            return
        cab = self.db.get_cabinet(cid)
        if cab is None:
            return
        if cid == self.db.get_none_cabinet_id():
            r = QMessageBox.question(
                self, i18n.tr("删除无柜子项目"),
                i18n.trf("确定删除无柜子项目 “{name}”？\n\n"
                         "其中的全部零部件都会被删除，项目模式将回到有柜子模式。",
                         name=cab['name']))
        else:
            r = QMessageBox.question(
                self, i18n.tr("删除柜子"),
                i18n.trf("确定删除柜子 “{name}”？\n\n"
                         "其柜内/柜外零部件、柜本体引用、分界线以及同名图纸文件夹都会被删除。",
                         name=cab['name']))
        if r == QMessageBox.StandardButton.Yes:
            self.db.delete_cabinet(cid)
            self.refresh()
            self._sync_mode_ui()
            self.library_changed.emit()


class DividerDialog(QDialog):
    """添加或编辑柜内外分界线。"""

    DELETE = 2

    def __init__(self, db, default_pct=65.0, default_cabinet_id=None, divider=None,
                 parent=None, *, default_color=DEFAULT_DIVIDER_COLOR):
        super().__init__(parent)
        self.db = db
        self.divider = divider
        self.setWindowTitle(
            i18n.tr("编辑柜内/柜外分界线" if divider else "添加柜内/柜外分界线"))
        self.setMinimumWidth(380)
        if divider:
            default_pct = divider.get("y_pct", default_pct)
            default_cabinet_id = divider.get("cabinet_id")
        form = QFormLayout(self)
        self.cb_cabinet = QComboBox()
        for c in db.list_cabinets():
            self.cb_cabinet.addItem(c["name"], c["id"])
        if default_cabinet_id is not None:
            idx = self.cb_cabinet.findData(default_cabinet_id)
            self.cb_cabinet.setCurrentIndex(max(0, idx))
        self.ed_label = QLineEdit()
        self.ed_label.setPlaceholderText("如：上进 / 下出")
        self.sp_pct = QDoubleSpinBox()
        self.sp_pct.setRange(2.0, 98.0)
        self.sp_pct.setDecimals(1)
        self.sp_pct.setSingleStep(1.0)
        self.sp_pct.setSuffix(" %")
        self.sp_pct.setValue(float(default_pct))

        side_box = QGroupBox("柜内方向")
        sh = QHBoxLayout(side_box)
        self.rb_top = QRadioButton("分界线以上为柜内")
        self.rb_bottom = QRadioButton("分界线以下为柜内")
        self.rb_top.setChecked(True)
        sh.addWidget(self.rb_top)
        sh.addWidget(self.rb_bottom)

        form.addRow("归属柜子:", self.cb_cabinet)
        form.addRow("标注:", self.ed_label)
        form.addRow("位置（距图框顶部）:", self.sp_pct)
        self.line_color = _PartTextColor((divider or {}).get("color"),
                                         default_label="沿用设置中的颜色",
                                         default_color=default_color,
                                         title="柜内外分界线颜色")
        form.addRow(i18n.tr("柜内外分界线颜色"), self.line_color)
        form.addRow(side_box)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        if divider:
            delete = btns.addButton(i18n.tr("删除该分界线"),
                                    QDialogButtonBox.ButtonRole.DestructiveRole)
            delete.clicked.connect(self._confirm_delete)
        form.addRow(btns)

        if divider:
            self.ed_label.setText(divider.get("label") or "")
            if divider.get("inside_side") == "top":
                self.rb_top.setChecked(True)
            else:
                self.rb_bottom.setChecked(True)

    def _confirm_delete(self):
        if QMessageBox.question(
            self, i18n.tr("删除该分界线"), i18n.tr("确定删除当前分界线？"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.done(self.DELETE)

    def result_fields(self):
        return {"cabinet_id": self.cb_cabinet.currentData(),
                "label": self.ed_label.text().strip(),
                "y_pct": self.sp_pct.value(),
                "color": self.line_color.value(),
                "inside_side": "top" if self.rb_top.isChecked() else "bottom"}
