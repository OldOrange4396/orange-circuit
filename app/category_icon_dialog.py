"""Select and import local device category icons."""
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QToolButton, QVBoxLayout,
)

from . import category_icons, dxf_symbol, i18n, theme
from .color_dialog import choose_color
from .gallery_ui import pick_gallery_files
from .import_progress import run_import


class DxfIconDialog(QDialog):
    def __init__(self, name, data, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr("添加 DXF 图标"))
        self.data = data
        self.path = dxf_symbol.decode_path(data["commands"])
        self.fills = [dxf_symbol.decode_path(commands) for commands in data["fills"]]
        self.color = QColor("#3979ae")
        form = QFormLayout(self)
        self.name = QLineEdit(name)
        form.addRow(i18n.tr("图标名称"), self.name)
        self.width = QDoubleSpinBox()
        self.width.setRange(0.25, 3.0)
        self.width.setSingleStep(0.1)
        self.width.setValue(1.0)
        form.addRow(i18n.tr("图标线宽"), self.width)
        self.color_button = QPushButton()
        self.color_button.clicked.connect(self._choose_color)
        form.addRow(i18n.tr("颜色"), self.color_button)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(140, 140)
        form.addRow(i18n.tr("预览"), self.preview)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form.addRow(self.buttons)
        self.name.textChanged.connect(self._update_accept)
        self.width.valueChanged.connect(self._update_preview)
        self._update_accept()
        self._update_preview()

    def _update_accept(self):
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.name.text().strip()))

    def _choose_color(self):
        color = choose_color(self.color, self)
        if color.isValid():
            self.color = color
            self._update_preview()

    def _render(self):
        pixmap = QPixmap(128, 128)
        pixmap.fill(Qt.GlobalColor.transparent)
        scale = 12.0 / max(self.data["source_w"], self.data["source_h"])
        width = self.data["source_w"] * scale
        height = self.data["source_h"] * scale
        data = dict(self.data, w=width, h=height, x=(16 - width) / 2,
                    y=(16 - height) / 2, line_width=self.width.value())
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(8, 8)
        dxf_symbol.paint_dxf(painter, data, self.color, self.path, self.fills)
        painter.end()
        return pixmap

    def _update_preview(self):
        self.color_button.setText(self.color.name().upper())
        self.preview.setPixmap(self._render())

    def record(self):
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        self._render().save(buffer, "PNG")
        buffer.close()
        return {"name": self.name.text().strip(), "png": bytes(data.toBase64()).decode("ascii")}


class CategoryIconDialog(QDialog):
    GRID_SIZE = 10
    PAGE_SIZE = GRID_SIZE * GRID_SIZE

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr("设备类型图标"))
        self.categories = dict(db.list_categories())
        self.choices = category_icons.symbol_choices()
        self.icons = dict(category_icons.preferences())
        self.custom = dict(category_icons.custom_icons())
        self.new_icons = {}
        self.page = 0
        layout = QVBoxLayout(self)
        note = QLabel(i18n.tr("图标保存在本机，适用于所有界面语言。"))
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.category = QComboBox()
        for key, source in self.categories.items():
            category_icons.add_combo_item(self.category, key, source)
        form.addRow(i18n.tr("设备库类型"), self.category)
        layout.addLayout(form)

        imports = QHBoxLayout()
        local = QPushButton(i18n.tr("添加 DXF 图标…"))
        gallery = QPushButton(i18n.tr("从图库添加图标…"))
        gallery.setIcon(theme.gallery_icon())
        local.clicked.connect(self._pick_local)
        gallery.clicked.connect(self._pick_gallery)
        imports.addWidget(local)
        imports.addWidget(gallery)
        imports.addStretch()
        layout.addLayout(imports)

        grid = QGridLayout()
        grid.setSpacing(3)
        colors = theme.palette(theme.current())
        self.tiles = QButtonGroup(self)
        for index in range(self.PAGE_SIZE):
            button = QToolButton()
            button.setFixedSize(35, 35)
            button.setIconSize(QSize(25, 25))
            button.setCheckable(True)
            button.setStyleSheet(
                f"QToolButton {{border:1px solid {colors['border']}; border-radius:4px; padding:0;}}"
                f"QToolButton:hover {{background:{colors['hover']};}}"
                f"QToolButton:checked {{background:{colors['checked_bg']};"
                f"border-color:{colors['checked_border']};}}")
            self.tiles.addButton(button, index)
            grid.addWidget(button, index // self.GRID_SIZE, index % self.GRID_SIZE)
        layout.addLayout(grid)
        self.tiles.idClicked.connect(self._choose)

        pages = QHBoxLayout()
        self.previous = QPushButton(i18n.tr("上一页"))
        self.next = QPushButton(i18n.tr("下一页"))
        self.page_number = QLabel()
        self.page_number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.previous.clicked.connect(lambda: self._change_page(-1))
        self.next.clicked.connect(lambda: self._change_page(1))
        pages.addWidget(self.previous)
        pages.addWidget(self.page_number, 1)
        pages.addWidget(self.next)
        layout.addLayout(pages)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.category.currentIndexChanged.connect(self._show_selected_page)
        self._show_selected_page()

    def _items(self):
        return [("", i18n.tr("使用默认图标")), *self.choices,
                *((key, record["name"]) for key, record in self.custom.items())]

    def _icon(self, symbol, size):
        if symbol in self.custom:
            return category_icons.imported_icon(self.custom[symbol])
        if symbol:
            return category_icons.symbol_icon(symbol, size)
        key = self.category.currentData()
        return category_icons.category_icon(key, self.categories.get(key),
                                            use_override=False, size=size)

    def _show_selected_page(self):
        selected = self.icons.get(self.category.currentData(), "")
        index = next((i for i, (key, _) in enumerate(self._items()) if key == selected), 0)
        self.page = index // self.PAGE_SIZE
        self._show_page()

    def _change_page(self, delta):
        self.page += delta
        self._show_page()

    def _show_page(self):
        items = self._items()
        count = (len(items) + self.PAGE_SIZE - 1) // self.PAGE_SIZE
        self.page = min(max(self.page, 0), count - 1)
        start = self.page * self.PAGE_SIZE
        selected = self.icons.get(self.category.currentData(), "")
        self.tiles.setExclusive(False)
        for index in range(self.PAGE_SIZE):
            button = self.tiles.button(index)
            if start + index < len(items):
                key, name = items[start + index]
                label = name if key in self.custom or not key else i18n.tr(name)
                button.setIcon(self._icon(key, 25))
                button.setToolTip(label)
                button.setAccessibleName(label)
                button.setChecked(key == selected)
                button.setEnabled(self.category.currentIndex() >= 0)
            else:
                button.setIcon(QIcon())
                button.setToolTip("")
                button.setAccessibleName("")
                button.setChecked(False)
                button.setEnabled(False)
        self.tiles.setExclusive(True)
        self.page_number.setText(f"{self.page + 1} / {count}")
        self.previous.setEnabled(self.page > 0)
        self.next.setEnabled(self.page + 1 < count)

    def _choose(self, index):
        key = self.category.currentData()
        if key is None:
            return
        symbol, _ = self._items()[self.page * self.PAGE_SIZE + index]
        if symbol:
            self.icons[key] = symbol
        else:
            self.icons.pop(key, None)
        self.category.setItemIcon(self.category.currentIndex(), self._icon(symbol, 16))

    def _pick_local(self):
        path, _ = QFileDialog.getOpenFileName(self, i18n.tr("添加 DXF 图标"), "", "DXF (*.dxf)")
        if path:
            self._import_dxf(path)

    def _pick_gallery(self):
        paths = pick_gallery_files(self, multi=False, types=("dxf",), filter_types=True,
                                   title=i18n.tr("从图库添加图标"))
        if paths:
            self._import_dxf(paths[0])

    def _import_dxf(self, path):
        title = i18n.tr("添加 DXF 图标")
        if Path(path).suffix.lower() != ".dxf":
            QMessageBox.warning(self, title, i18n.tr("请选择 DXF 文件。"))
            return
        try:
            data = run_import(self, "添加 DXF 图标", "正在读取 DXF…",
                              lambda: dxf_symbol.read_dxf(path))
        except Exception as exc:
            QMessageBox.warning(self, title, i18n.tr("无法读取 DXF 文件。") + "\n" + str(exc))
            return
        dialog = DxfIconDialog(Path(path).stem, data, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        key = f"dxf_{uuid4().hex}"
        self.new_icons[key] = self.custom[key] = dialog.record()
        self.page = (len(self._items()) - 1) // self.PAGE_SIZE
        if self.category.currentIndex() >= 0:
            self._choose((len(self._items()) - 1) % self.PAGE_SIZE)
        self._show_page()
