"""Read-only views of one device from the shared library."""
import base64
import binascii

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QListWidget,
    QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import i18n
from .db import SYMBOL_VARIANT_NAMES, resolve_variant
from .device_dialog import (
    DeviceLibraryDialog, LAYOUT_ATT_PREFIX, LAYOUT_GEOM_PREFIX, STP_MESH_PREFIX,
    _AttachmentPreview, _ZoomPanImage, _Layout3DView, _load_image_data,
)
from .device_preview import _prepare_device, render_device_image
from .step_io import loads_mesh


def _blob(value):
    try:
        return base64.b64decode(value or "", validate=True)
    except (ValueError, TypeError, binascii.Error):
        return b""


def _label(value):
    label = QLabel(str(value if value is not None else ""))
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setWordWrap(True)
    return label


class SharedDeviceDetailDialog(QDialog):
    def __init__(self, device, category, parent=None):
        super().__init__(parent)
        self.device = _prepare_device(device)
        self.connectors = self.device["connectors"]
        self.attachments = [a for a in self.device.get("attachments") or []
                            if isinstance(a, dict)]
        self.setWindowTitle(i18n.tr("共享设备详情") + " · " + str(device.get("name") or ""))
        self.resize(960, 660)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        for name, builder in (
            ("基本信息", lambda: self._basic(category)),
            ("插头与引脚", self._pins),
            ("符号与点位", self._symbols),
            ("柜内布局图", self._layout),
            ("附件", self._attachments),
        ):
            self.tabs.addTab(builder(), i18n.tr(name))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _basic(self, category):
        page = QWidget()
        form = QFormLayout(page)
        variant = resolve_variant(self.device.get("category"), self.device.get("symbol_variant"))
        variant_name = SYMBOL_VARIANT_NAMES[variant].split("（", 1)[0]
        for name, value in (
            ("元件类型", category),
            ("名称", self.device.get("name")),
            ("物料型号", self.device.get("part_number")),
            ("符号变体", i18n.tr(variant_name)),
            ("备注", self.device.get("remark")),
        ):
            form.addRow(i18n.tr(name), _label(value))
        return page

    def _connector_choice(self):
        choice = QComboBox()
        for index, conn in enumerate(self.connectors, 1):
            choice.addItem(str(conn.get("plug_no") or index))
        return choice

    def _pins(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        connector = self._connector_choice()
        form = QFormLayout()
        form.addRow(i18n.tr("插头序号"), connector)
        model, wire = _label(""), _label("")
        form.addRow(i18n.tr("插头型号"), model)
        form.addRow(i18n.tr("线端插头型号"), wire)
        outer.addLayout(form)
        panels = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(panels, 1)
        table = QTableWidget(0, 5)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setHorizontalHeaderLabels([i18n.tr(t) for t in
                                      ("引脚序号", "名称", "引脚类型", "引脚定义", "备注")])
        table.horizontalHeader().setStretchLastSection(True)
        panels.addWidget(table)
        preview = _ZoomPanImage()
        panels.addWidget(preview)
        panels.setSizes([540, 360])

        def update(index):
            conn = self.connectors[index] if index >= 0 else {}
            model.setText(str(conn.get("model") or ""))
            wire.setText(str(conn.get("model_wire") or ""))
            pins = conn.get("pins") or []
            table.setRowCount(len(pins))
            for row, pin in enumerate(pins):
                for col, key in enumerate(("number", "name", "definition", "description", "remark")):
                    table.setItem(row, col, QTableWidgetItem(str(pin.get(key) or "")))
            pm = _load_image_data(_blob(conn.get("image_b64")))
            if pm.isNull():
                preview.set_text(i18n.tr("未导入插头图示"))
            else:
                preview.set_pixmap(pm)
                preview.fit_to_view()

        connector.currentIndexChanged.connect(update)
        update(connector.currentIndex())
        return page

    def _symbols(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        form = QFormLayout()
        connector, pin = self._connector_choice(), QComboBox()
        connector.insertItem(0, i18n.tr("综合预览"))
        connector.setCurrentIndex(0)
        form.addRow(i18n.tr("插头序号"), connector)
        form.addRow(i18n.tr("引脚序号"), pin)
        outer.addLayout(form)
        preview = _ZoomPanImage()
        outer.addWidget(preview, 1)

        def draw():
            index = connector.currentIndex() - 1
            cid = self.connectors[index]["id"] if index >= 0 else None
            pid = pin.currentData()
            image = render_device_image(self.device, 760, 460, cid,
                                        [pid] if pid is not None else None)
            if image is None or image.isNull():
                preview.set_text(i18n.tr("暂无符号预览"))
            else:
                preview.set_pixmap(QPixmap.fromImage(image))
                preview.fit_to_view()

        def update(index):
            pin.blockSignals(True)
            pin.clear()
            pin.addItem(i18n.tr("全部"))
            if index > 0:
                for item in self.connectors[index - 1]["pins"]:
                    pin.addItem(str(item.get("number") or ""), item["id"])
            pin.blockSignals(False)
            draw()

        connector.currentIndexChanged.connect(update)
        pin.currentIndexChanged.connect(draw)
        self._update_symbol = update
        return page

    def _layout(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        form = QFormLayout()
        for title, key, unit in (("宽", "layout_w", "mm"), ("高", "layout_h", "mm"),
                                 ("深度", "layout_d", "mm"), ("旋转角度", "layout_rot", "°")):
            form.addRow(i18n.tr(title), _label(f"{self.device.get(key) or 0} {unit}"))
        outer.addLayout(form)
        panels = QSplitter(Qt.Orientation.Horizontal)
        self.layout_image = _ZoomPanImage()
        self.layout_3d = _Layout3DView()
        panels.addWidget(self.layout_image)
        panels.addWidget(self.layout_3d)
        outer.addWidget(panels, 1)
        self.layout_image.set_text(i18n.tr("未导入布局图"))
        self.layout_3d.set_placeholder(i18n.tr("未导入布局图"))
        self._layout_loaded = False
        self.tabs.currentChanged.connect(self._load_tab)
        return page

    def _load_tab(self, index):
        if index == 2:
            if not getattr(self, "_symbol_loaded", False):
                self._symbol_loaded = True
                self._update_symbol(0)
            return
        if index != 3 or self._layout_loaded:
            return
        self._layout_loaded = True
        mesh = None
        layout_image = None
        for attachment in self.attachments:
            name = str(attachment.get("filename") or "")
            if name.startswith(LAYOUT_ATT_PREFIX):
                pm = _load_image_data(_blob(attachment.get("data_b64")))
                if not pm.isNull():
                    layout_image = pm.toImage()
                    self.layout_image.set_pixmap(pm)
                    self.layout_image.fit_to_view()
            elif name.startswith(STP_MESH_PREFIX):
                try:
                    mesh = loads_mesh(_blob(attachment.get("data_b64")))
                except (TypeError, ValueError):
                    pass
        width, height, depth, rotation = (float(self.device.get(key) or 0) for key in
                                           ("layout_w", "layout_h", "layout_d", "layout_rot"))
        if width > 0 and height > 0 and (mesh or depth > 0):
            from .cabinet_3d import _image_outline
            outline = (_image_outline(layout_image, width, height)
                       if not mesh and layout_image is not None else None)
            scene, interactive = DeviceLibraryDialog._build_layout_preview(
                mesh, width, height, depth, rotation, outline)
            if interactive is not None:
                _Layout3DView._interactive_scenes[scene] = interactive
            self.layout_3d.set_scene(scene)

    def _attachments(self):
        panels = QSplitter(Qt.Orientation.Horizontal)
        files = QListWidget()
        preview = _AttachmentPreview(read_only=True)
        attachments = [a for a in self.attachments if not str(a.get("filename") or "").startswith(
            (LAYOUT_ATT_PREFIX, LAYOUT_GEOM_PREFIX, STP_MESH_PREFIX))]
        files.addItems([str(a.get("filename") or "") for a in attachments])
        panels.addWidget(files)
        panels.addWidget(preview)
        panels.setSizes([210, 660])

        def show(row):
            if row < 0:
                preview.show_file()
                return
            attachment = attachments[row]
            preview.show_file(str(attachment.get("filename") or ""),
                              _blob(attachment.get("data_b64")))

        files.currentRowChanged.connect(show)
        preview.show_file()
        return panels
