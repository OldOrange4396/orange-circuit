"""Pick EPLAN parts and review the data that will be added to the selected folder."""
import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox,
                               QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from .db import CATEGORY_NAMES, Database
from .device_preview import render_device_image
from .eplan_import import prepare_part, read_parts, save_part
from .import_progress import ImportProgress, run_import


def _step_layout(parent, filename, data, *, title="导入 EPLAN 设备"):
    from .step_face_dialog import StepFaceDialog, prepare_face_preview
    from .step_io import parse_step_bytes, pack_model
    from .layout_projection import mesh_layout_image
    from .gallery import _encode_png

    def load():
        faces = parse_step_bytes(data, exterior_only=True)
        return faces, prepare_face_preview(faces)

    faces, preview = run_import(parent, title, "正在解析三维模型…", load)
    dlg = StepFaceDialog(faces, parent, file_name=filename, prepared=preview)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    build = dlg.geometry_builder()

    def convert():
        size, mesh = build()
        png = _encode_png(mesh_layout_image(mesh, *size[:2]))
        if not png:
            raise ValueError("无法生成安装面投影")
        try:
            from .cabinet_native_step import capture_step_solid
            solid = capture_step_solid(data)
            if solid:
                mesh["cad_solid"] = solid
        except (ImportError, OSError, RuntimeError, ValueError):
            pass
        packed, original = pack_model(mesh, data)
        return size, [("__cabinet_layout____stp__" + filename, png),
                      ("__stp_mesh__mesh.json", packed),
                      (Database.GALLERY_LAYOUT_PREFIX + filename, original)]
    return run_import(parent, title, "正在生成三维模型和布局投影…", convert)


def _layout(parent, part):
    if part.step:
        return _step_layout(parent, *part.step)
    w, h, _ = part.size
    if all(part.size):
        from .device_dialog import DeviceLibraryDialog, LAYOUT_GEOM_PREFIX
        polys = [[(0, 0), (w, 0), (w, h), (0, h)]]
        png = DeviceLibraryDialog._layout_png_bytes(polys, w, h)
        geom = json.dumps({"polys": polys, "dims": []}).encode("utf-8")
        return part.size, [("__cabinet_layout____manual__EPLAN.png", png),
                           (LAYOUT_GEOM_PREFIX + "geom.json", geom)]
    return part.size, []


class PartPicker(QDialog):
    def __init__(self, parent, parts, category, destination):
        super().__init__(parent)
        self.parts = parts
        self.category = category
        self.prepared = {}
        self.setWindowTitle("导入 EPLAN 设备")
        self.resize(890, 680)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("导入到  " + destination))
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索型号、部件编号、名称或制造商")
        row.addWidget(self.search, 1)
        for label, value in (("勾选筛选结果", True), ("清空勾选", False)):
            button = QPushButton(label)
            button.clicked.connect(lambda _, yes=value: self.check_rows(yes))
            row.addWidget(button)
        layout.addLayout(row)
        self.table = table = QTableWidget(len(parts), 5)
        table.setHorizontalHeaderLabels(["型号", "部件编号", "说明", "符号文件", "三维来源"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        table.setColumnWidth(0, 165)
        table.setColumnWidth(1, 160)
        table.setColumnWidth(3, 125)
        table.setColumnWidth(4, 120)
        for i, part in enumerate(parts):
            for j, text in enumerate((part.name, part.code, part.description, "", "")):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if j == 0:
                    item.setCheckState(Qt.CheckState.Checked if len(parts) == 1 else Qt.CheckState.Unchecked)
                table.setItem(i, j, item)
            self.refresh_sources(i)
        layout.addWidget(table, 1)
        self.image = QLabel()
        self.image.setFixedHeight(185)
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setStyleSheet("background:white;color:#37474f")
        layout.addWidget(self.image)
        self.info = QLabel()
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        actions = QHBoxLayout()
        for label, key in (("指定符号文件…", "macro"), ("指定 STEP 模型…", "step")):
            button = QPushButton(label)
            button.clicked.connect(lambda _, k=key: self.attach(k))
            actions.addWidget(button)
        self.count = QLabel()
        actions.addWidget(self.count, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("导入勾选项")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        actions.addWidget(buttons)
        layout.addLayout(actions)
        table.currentCellChanged.connect(lambda *_: self.show_preview())
        table.itemChanged.connect(self.update_count)
        self.search.textChanged.connect(self.filter)
        table.setCurrentCell(0, 0)
        self.update_count()

    def refresh_sources(self, index):
        part = self.parts[index]
        self.table.item(index, 3).setText(part.macro[0] if part.macro else "按点位生成")
        self.table.item(index, 4).setText(part.step[0] if part.step else
                                          ("按尺寸生成方块" if all(part.size) else "不生成三维"))

    def attach(self, key):
        i = self.table.currentRow()
        if i < 0 or self.table.isRowHidden(i):
            return
        filters = "STEP (*.stp *.step)" if key == "step" else "符号 (*.ema *.ems *.dxf)"
        path, _ = QFileDialog.getOpenFileName(self, "为当前型号指定文件", "", filters)
        if path:
            try:
                setattr(self.parts[i], key, (Path(path).name, Path(path).read_bytes()))
            except OSError as exc:
                QMessageBox.warning(self, "读取失败", str(exc))
                return
            self.prepared.pop(i, None)
            self.refresh_sources(i)
            self.table.item(i, 0).setCheckState(Qt.CheckState.Checked)
            self.show_preview()

    def selected(self):
        return [i for i in range(len(self.parts))
                if self.table.item(i, 0).checkState() == Qt.CheckState.Checked]

    def update_count(self):
        count = len(self.selected())
        self.ok.setEnabled(bool(count))
        self.count.setText(f"已选 {count} / {len(self.parts)}，同名跳过")

    def filter(self, text):
        first = None
        for i, p in enumerate(self.parts):
            match = text.strip().casefold() in " ".join((p.name, p.code, p.description, p.maker)).casefold()
            self.table.setRowHidden(i, not match)
            if first is None and match:
                first = i
        self.table.setCurrentCell(first if first is not None else -1, 0)

    def check_rows(self, yes):
        self.table.blockSignals(True)
        for i in range(len(self.parts)):
            if not yes or not self.table.isRowHidden(i):
                self.table.item(i, 0).setCheckState(Qt.CheckState.Checked if yes else Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self.update_count()

    def prepare(self, i):
        if i not in self.prepared:
            self.prepared[i] = prepare_part(self.parts[i], self.category)
        return self.prepared[i]

    def show_preview(self):
        self.image.clear()
        self.info.clear()
        i = self.table.currentRow()
        if i < 0:
            return
        part = self.parts[i]
        try:
            data = self.prepare(i)
            conns = [dict(id=c["id"], plug_no=c["number"], symbol=c["symbol"],
                          pins=[dict(id=k, number=v) for k, v in c["pins"]]) for c in data["connectors"]]
            device = dict(category=self.category, name=part.name, symbol_variant=data["variant"],
                          symbol=data["symbol"], connectors=conns)
            cid = subset = None
            if data["variant"] in ("terminal", "multipage") and conns:
                cid = conns[0]["id"]
                subset = [conns[0]["pins"][0]["id"]]
            image = render_device_image(device, 780, 180, cid, subset, part_name="")
            if image:
                self.image.setPixmap(QPixmap.fromImage(image))
            pins = sum(len(c["pins"]) for c in conns)
            dims = " × ".join(f"{x:g}" if x else "—" for x in part.size)
            self.info.setText(f"{data['kind']}  ·  {len(conns)} 个插头 / {pins} 个引脚  ·  宽 × 高 × 深  {dims} mm"
                              + ("  ·  原始符号文件随附件保存" if part.macro else "")
                              + ("  ·  未提供连接点，请导入后补充" if not pins else ""))
        except Exception as exc:
            self.info.setText("无法预览：" + str(exc))


def import_eplan(parent, scope, category, subcategory):
    from .project_filenames import project_import_location
    path, _ = QFileDialog.getOpenFileName(parent, "导入 EPLAN 设备", project_import_location(parent.db),
                                          "EPLAN 部件 (*.edz *.xml *.zip)")
    if not path:
        return
    try:
        parts = run_import(parent, "导入 EPLAN 设备", "正在读取部件、功能模板与宏…",
                           lambda: read_parts(path, category))
    except Exception as exc:
        QMessageBox.warning(parent, "导入 EPLAN 设备", str(exc))
        return
    destination = " / ".join(filter(None, ("通用设备库" if scope == "global" else "项目设备库",
                                           CATEGORY_NAMES.get(category, category), subcategory)))
    picker = PartPicker(parent, parts, category, destination)
    if picker.exec() != QDialog.DialogCode.Accepted:
        return
    added, skipped, generated = [], [], []
    selected = picker.selected()
    with ImportProgress(parent, "导入 EPLAN 设备") as progress:
        progress.show()
        for index, i in enumerate(selected):
            part = parts[i]
            progress.report_gui_stage(index * 100 // len(selected),
                                      f"正在导入 {part.name}（{index+1}/{len(selected)}）")
            try:
                if parent.db._device_by_name(part.name):
                    skipped.append(part.name + "：已存在")
                    continue
                prepared = picker.prepare(i)
                if part.step:
                    progress.hide()
                model = _layout(parent, part)
                if not model:
                    skipped.append(part.name + "：取消选面")
                    continue
                added.append(save_part(parent.db, scope, category, subcategory, part, prepared, model))
                if prepared["kind"] == "按点位生成":
                    generated.append(part.name)
            except Exception as exc:
                skipped.append(f"{part.name}：{exc}")
            finally:
                progress.show()
        progress.report_gui_stage(100, "导入完成")
    msg = QMessageBox(parent)
    msg.setWindowTitle("导入 EPLAN 设备")
    msg.setText(f"已导入 {len(added)} 个设备，跳过 {len(skipped)} 个。")
    if generated:
        msg.setInformativeText(f"其中 {len(generated)} 个使用自动生成的符号，请核对引脚和图形。")
    if skipped or generated:
        msg.setDetailedText("\n".join(skipped + [name + "：按点位生成" for name in generated]))
    msg.exec()
    return added[0] if added else None
