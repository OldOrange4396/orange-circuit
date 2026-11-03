"""项目零部件、柜子与图纸分界线对话框。"""
import os

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QPushButton, QRadioButton, QSpinBox,
                               QTreeWidget, QVBoxLayout, QWidget)

from . import i18n
from .db import MOUNT_NAMES, CATEGORIES
from .device_dialog import NewDeviceDialog, fill_device_tree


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
    """设备树顶层节点的文本形如 "继电器（3）"，遍历匹配 category_key 后选中其第一个子设备。"""
    category_key = (category_key or "").strip().lower()
    if not category_key:
        return
    # 先在 CATEGORIES 里找到该 key 对应的中文标签
    target_zh = None
    for en, zh in CATEGORIES:
        if en.lower() == category_key or zh.lower() == category_key:
            target_zh = zh
            break
    if target_zh is None:
        return
    for i in range(tree.topLevelItemCount()):
        node = tree.topLevelItem(i)
        if target_zh in node.text(0) and node.childCount() > 0:
            tree.setCurrentItem(node.child(0))
            tree.expandItem(node)
            return


class PartDialog(QDialog):
    """新建/编辑项目零部件：先归属某个柜子的柜内/柜外，再关联设备或引用另一个柜子。

    零部件只关联整个设备；设备的插头由设备库定义并自动生成，
    在元件列表中作为零部件的子节点展示，拖动插头子节点即可单独放置。
    """

    def __init__(self, db, part=None, default_cabinet_id=None, default_mounting="cabinet",
                 preset_device_id=None, suggest_category=None, scope=None, parent=None,
                 default_folder_id=None, no_cabinet=False):
        super().__init__(parent)
        self.db = db
        self.part = part
        self.setWindowTitle(i18n.tr("编辑零部件" if part else "新建零部件"))
        self.resize(680, 720)
        # 无柜子模式（或工程本身没有任何柜子）：不区分柜内/柜外
        self._no_cabinet = bool(no_cabinet or db.get_none_cabinet_id() is not None
                                or not db.list_cabinets())
        # scope: "inner" = 柜内（默认 device，type combo 禁用），"outer" = 柜外（type combo 正常）
        # None 时根据 default_mounting 推断
        self._scope = scope
        if self._scope is None:
            self._scope = "inner" if default_mounting == "cabinet" else "outer"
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
        self.cb_kind = QComboBox()
        self.cb_kind.addItem(i18n.tr("设备零部件（关联设备库型号）"), "device")
        self.cb_kind.addItem(i18n.tr("柜子引用（把另一个柜子当零部件）"), "cabinet")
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
        self.b_new_folder.setToolTip(i18n.tr("在当前柜子/柜内柜外下新建零部件文件夹"))
        self.b_new_folder.clicked.connect(self._new_folder)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.cb_folder, 1)
        folder_row.addWidget(self.b_new_folder)
        folder_w = QWidget()
        folder_w.setLayout(folder_row)
        self._refresh_folders(part.get("part_folder_id") if part else default_folder_id)
        self.cb_link = QComboBox()
        self._fill_link_cabinets(part.get("link_cabinet_id") if part else None)
        self.ed_remark = QPlainTextEdit(part.get("remark", "") if part else "")
        self.ed_remark.setFixedHeight(56)

        form.addRow("名称:", self.ed_name)
        form.addRow(self.lbl_qty, self.sp_qty)
        form.addRow("类型:", self.cb_kind)
        form.addRow("所属柜子:", self.cb_cabinet)
        self.lbl_mount = QLabel("位置:")
        form.addRow(self.lbl_mount, self.cb_mount)
        form.addRow("文件夹:", folder_w)
        form.addRow("引用柜子:", self.cb_link)
        form.addRow("备注:", self.ed_remark)
        # 无柜子模式：不区分柜内/柜外，隐藏位置行
        if self._no_cabinet:
            self.lbl_mount.setVisible(False)
            self.cb_mount.setVisible(False)

        self.lbl_dev = QLabel("关联设备库（双击选择具体型号，设备库本身不分柜内柜外；"
                              "选定后其插头自动生成，可在元件列表中单独拖入图纸）:")
        self.b_new_dev = QPushButton(i18n.tr("新建设备…"))
        self.b_new_dev.setToolTip(i18n.tr("新建设备时可选择添加到通用设备库（跨项目共享）或当前项目设备库"))
        self.b_new_dev.clicked.connect(self._new_device)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        devices = db.list_devices("")
        if part is None:
            # 端子类设备只用于“新建端子排”，不能作为普通零部件关联；
            # 编辑已有零部件时保留完整列表，避免历史端子引用无法打开
            devices = [d for d in devices if d.get("category") != "terminal"]
        sel = part.get("device_id") if part else preset_device_id
        fill_device_tree(self.tree, devices, sel)
        self.lbl_dev_cat = QLabel("")

        # scope == "inner" 时柜内新建不允许柜子引用，默认锁定为 device
        if part is None and self._scope == "inner":
            self.cb_kind.setCurrentIndex(0)
            self.cb_kind.setEnabled(False)
            self.cb_kind.setToolTip(i18n.tr("柜内零部件无需区分类型，柜子类型仅在柜外新建或柜本体使用。"))

        # suggest_category：在设备树里自动选中该类别的第一个设备
        if sel is None and suggest_category:
            _try_select_category_root(self.tree, suggest_category)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)

        dev_head = QHBoxLayout()
        dev_head.addWidget(self.lbl_dev, 1)
        dev_head.addWidget(self.b_new_dev)
        v = QVBoxLayout(self)
        v.addLayout(form)
        v.addLayout(dev_head)
        v.addWidget(self.tree, 1)
        v.addWidget(self.lbl_dev_cat)
        v.addWidget(btns)

        self.cb_kind.currentIndexChanged.connect(self._sync_kind)
        self.cb_cabinet.currentIndexChanged.connect(lambda *_: self._refresh_folders())
        self.cb_mount.currentIndexChanged.connect(lambda *_: self._refresh_folders())
        self.tree.itemSelectionChanged.connect(self._sync_preview)
        if part is not None:
            self.cb_kind.setCurrentIndex(1 if part.get("kind") == "cabinet" else 0)
        self._sync_kind()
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
                self.cb_folder.addItem(f["name"], f["id"])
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

    def _fill_link_cabinets(self, select_id):
        self.cb_link.clear()
        for c in self.db.list_cabinets():
            text = c["name"] + (f"（{c['code']}）" if c.get("code") else "")
            self.cb_link.addItem(text, c["id"])
        idx = self.cb_link.findData(select_id) if select_id is not None else 0
        self.cb_link.setCurrentIndex(max(0, idx))

    def _sync_kind(self):
        is_cabinet = self.cb_kind.currentData() == "cabinet"
        self.lbl_dev.setVisible(not is_cabinet)
        self.tree.setVisible(not is_cabinet)
        self.cb_link.setEnabled(is_cabinet)
        if is_cabinet:
            self.lbl_dev_cat.setText(i18n.tr("类型为柜子引用，无需选择设备型号。"))
        else:
            self._sync_preview()

    def _sync_preview(self):
        did = self.selected_device_id()
        if did is None:
            self.lbl_dev_cat.setText("")
            return
        dev = self.db.get_device_full(did)
        if dev:
            conns = dev.get("connectors") or []
            pins_n = sum(len(c.get("pins", [])) for c in conns)
            self.lbl_dev_cat.setText(
                i18n.trf("已关联设备：{name}  {pn}    插头 {conns} 个 / 点位 {pins} 个（自动生成）",
                         name=dev['name'], pn=dev['part_number'],
                         conns=len(conns), pins=pins_n))

    def _new_device(self):
        """新建设备型号：选择归属库，点击“添加至设备库”后立即刷新设备树。"""
        dlg = NewDeviceDialog(self.db, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.created_device_id is None:
            return
        fill_device_tree(self.tree, self.db.list_devices(""), dlg.created_device_id)
        self._sync_preview()

    def selected_device_id(self):
        item = self.tree.currentItem()
        if item is None:
            return None
        return item.data(0, Qt.ItemDataRole.UserRole)

    def _on_ok(self):
        if not self.ed_name.text().strip():
            QMessageBox.warning(self, i18n.tr("名称不能为空"),
                                i18n.tr("请填写该零部件在本项目中的名称。"))
            return
        # 零部件可以不分配柜子（无柜子项目 / “未分配柜子”分组）
        if self.cb_kind.currentData() == "device" and self.selected_device_id() is None:
            QMessageBox.warning(self, i18n.tr("未关联设备"),
                                i18n.tr("请选择设备库中的具体型号。"))
            return
        if self.cb_kind.currentData() == "cabinet" and self.cb_link.currentData() is None:
            QMessageBox.warning(self, i18n.tr("未引用柜子"),
                                i18n.tr("请选择要作为零部件引用的柜子。"))
            return
        self.accept()

    def result_quantity(self):
        """批量新建数量（编辑已有零部件时固定为 1）。"""
        if self.part is not None:
            return 1
        return max(1, int(self.sp_qty.value()))

    def result_fields(self):
        """返回写入 project_parts 的字段。"""
        kind = self.cb_kind.currentData()
        return {
            "name": self.ed_name.text().strip(),
            "kind": kind,
            "cabinet_id": (self.db.get_none_cabinet_id() if self._no_cabinet
                           else self.cb_cabinet.currentData()),
            "mounting": "cabinet" if self._no_cabinet else self.cb_mount.currentData(),
            "device_id": self.selected_device_id() if kind == "device" else None,
            "link_cabinet_id": self.cb_link.currentData() if kind == "cabinet" else None,
            "remark": self.ed_remark.toPlainText(),
            "connector_id": None,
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
        self.resize(540, 420)
        form = QFormLayout(self)
        self.cb_device = QComboBox()
        self._fill_devices()
        self.lbl_layers = QLabel("")
        self.lbl_layers.setWordWrap(True)
        self.lbl_layers.setStyleSheet("color:#757575;")
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("留空则自动使用型号名称")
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
        self.b_new_folder.clicked.connect(self._new_folder)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.cb_folder, 1)
        folder_row.addWidget(self.b_new_folder)
        folder_w = QWidget()
        folder_w.setLayout(folder_row)

        form.addRow("端子排名称:", self.ed_name)
        form.addRow("端子型号（设备库）:", self.cb_device)
        form.addRow(self.lbl_layers)
        form.addRow("端子数量:", self.sp_count)
        form.addRow("所属柜子:", self.cb_cabinet)
        self.lbl_mount = QLabel("位置:")
        form.addRow(self.lbl_mount, self.cb_mount)
        form.addRow("文件夹:", folder_w)
        # 无柜子项目不需要区分柜内/柜外：隐藏位置行
        if self._no_cabinet:
            self.lbl_mount.setVisible(False)
            self.cb_mount.setVisible(False)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

        self.cb_device.currentIndexChanged.connect(self._sync_layers)
        self.cb_cabinet.currentIndexChanged.connect(lambda *_: self._refresh_folders())
        self.cb_mount.currentIndexChanged.connect(lambda *_: self._refresh_folders())
        self._sync_layers()
        self._refresh_folders()

    def _fill_devices(self):
        self.cb_device.clear()
        for d in self.db.list_devices(""):
            if d.get("category") != "terminal":
                continue
            full = self.db.get_device_full(d["id"]) or {}
            conns = full.get("connectors") or []
            # 1 片端子 = 1 个端子序号，引脚数由端子序号内的引脚决定
            pins = sum(len(c.get("pins") or []) for c in conns)
            text = f"{d['name']}"
            if d.get("part_number"):
                text += f"  {d['part_number']}"
            text += (i18n.trf("（{n} 个引脚）", n=pins) if conns
                     else i18n.tr("（未定义点位）"))
            self.cb_device.addItem(text, d["id"])

    def _conn_count(self):
        did = self.cb_device.currentData()
        if did is None:
            return 0
        full = self.db.get_device_full(did) or {}
        return len(full.get("connectors") or [])

    def _sync_layers(self):
        did = self.cb_device.currentData()
        full = (self.db.get_device_full(did) or {}) if did is not None else {}
        pins = sum(len(c.get("pins") or []) for c in (full.get("connectors") or []))
        if not full:
            self.lbl_layers.setText(i18n.tr("该型号还没有插头与引脚，请先在设备库中定义。"))
        elif self._conn_count() != 1:
            self.lbl_layers.setText(
                i18n.trf("该型号含 {n} 个端子序号（多层端子）：每片端子会复制全部端子序号。",
                         n=self._conn_count()))
        else:
            self.lbl_layers.setText(
                i18n.trf("1 片端子 = 1 个端子序号，含 {pins} 个引脚。", pins=pins)
                + i18n.tr("新建后按端子数量生成 1..N 号端子，每个端子含全部引脚。"))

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
                self.cb_folder.addItem(f["name"], f["id"])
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
        if self.cb_device.currentData() is None:
            QMessageBox.warning(self, i18n.tr("未选择型号"),
                                i18n.tr("请先在设备库中新建端子排型号（端子分类）。"))
            return
        if (not self._no_cabinet and self.db.list_cabinets()
                and self.cb_cabinet.currentData() is None):
            QMessageBox.warning(self, i18n.tr("未指定柜子"), i18n.tr("请选择所属柜子。"))
            return
        self.accept()

    def result_fields(self):
        return {
            "base_device_id": self.cb_device.currentData(),
            "count": self.sp_count.value(),
            "name": self.ed_name.text().strip(),
            "cabinet_id": (self.db.get_none_cabinet_id() if self._no_cabinet
                           else self.cb_cabinet.currentData()),
            "mounting": "cabinet" if self._no_cabinet else self.cb_mount.currentData(),
            "part_folder_id": self.cb_folder.currentData(),
        }


class CabinetDialog(QDialog):
    """柜子属性：名称/编号/备注/属性，以及图形化柜体符号。

    compact=True 用于元件列表中的“导入柜子”：只保留名称、备注、属性与柜体设备，
    不显示柜号与图形化柜体符号（图形直接用柜体设备在设备库里定义的符号）。
    """

    library_changed = Signal()

    def __init__(self, db, cabinet=None, parent=None, compact=False):
        super().__init__(parent)
        self.db = db
        self.cabinet = cabinet
        self.compact = bool(compact) and cabinet is None
        self._symbol = cabinet.get("symbol") if cabinet else ""
        self.setWindowTitle(i18n.tr("编辑柜子" if cabinet else "新建柜子"))
        self.setMinimumWidth(480)
        form = QFormLayout(self)
        self.ed_name = QLineEdit(cabinet["name"] if cabinet else "B 柜")
        self.ed_code = QLineEdit(cabinet.get("code", "") if cabinet else "")
        self.ed_code.setPlaceholderText("如：+AP1")
        self.ed_remark = QLineEdit(cabinet.get("remark", "") if cabinet else "")
        self.ed_attrs = QPlainTextEdit(cabinet.get("attrs", "") if cabinet else "")
        self.ed_attrs.setPlaceholderText("每行一条，如：\n防护等级=IP54\n尺寸=2000×800×600\n插件=风机插件\n定义=现场操作箱")
        self.ed_attrs.setFixedHeight(110)
        form.addRow("柜子名称:", self.ed_name)
        if not self.compact:
            form.addRow("柜号:", self.ed_code)
        form.addRow("备注:", self.ed_remark)
        form.addRow("属性 / 插件 / 定义:", self.ed_attrs)
        # 柜体设备选型：柜子必须关联设备库中的柜体设备，重载/多针插头在该设备上定义
        dev_row = QHBoxLayout()
        self.cb_device = QComboBox()
        dev_row.addWidget(self.cb_device, 1)
        b_lib = QPushButton("设备库…")
        b_lib.clicked.connect(self._open_library)
        dev_row.addWidget(b_lib)
        dev_w = QWidget()
        dev_w.setLayout(dev_row)
        form.addRow("柜体设备（设备库）:", dev_w)
        self._fill_devices()
        # “当前符号状态”不显示（符号与点位不需要显示当前状态）
        self.lbl_sym = QLabel()
        self.lbl_sym.setVisible(False)
        if not self.compact:
            form.addRow("柜体符号:", self._sym_widget())
        form.addRow(QLabel("柜子的重载/多针插头在柜体设备上定义（设备库 → 柜子分类），"
                           "与零部件的插头点位机制相同。"))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        form.addRow(btns)
        self._refresh_sym_label()

    def _fill_devices(self):
        """列出设备库中 category='cabinet' 的柜体设备，显示插头数；编辑时回显当前关联。"""
        self.cb_device.clear()
        cur_id = None
        if self.cabinet is not None:
            row = self.db.conn.execute(
                "SELECT device_id FROM project_parts WHERE kind='cabinet' "
                "AND cabinet_id=? AND link_cabinet_id=? LIMIT 1",
                (self.cabinet["id"], self.cabinet["id"])).fetchone()
            cur_id = row["device_id"] if row else None
        for dev in self.db.list_devices(""):
            if dev.get("category") != "cabinet":
                continue
            full = self.db.get_device_full(dev["id"])
            n_conn = len(full.get("connectors", [])) if full else 0
            self.cb_device.addItem(
                i18n.trf("{name}（{n} 个插头）", name=dev['name'], n=n_conn), dev["id"])
        idx = self.cb_device.findData(cur_id) if cur_id else -1
        self.cb_device.setCurrentIndex(idx if idx >= 0 else 0)

    def _open_library(self):
        """打开设备库管理，方便现场新建柜体设备（含重载/多针插头）。"""
        from .device_dialog import DeviceLibraryDialog
        dlg = DeviceLibraryDialog(self.db, self)
        # 柜体设备的插头/点位改动需实时同步到主窗口元件列表
        dlg.library_changed.connect(self.library_changed.emit)
        dlg.exec()
        keep = self.cb_device.currentData()
        self._fill_devices()
        idx = self.cb_device.findData(keep) if keep else -1
        if idx >= 0:
            self.cb_device.setCurrentIndex(idx)

    def _sym_widget(self):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        self.b_sym = QPushButton("图形化柜体符号…")
        self.b_sym.clicked.connect(self._edit_symbol)
        h.addWidget(self.b_sym)
        h.addStretch(1)
        return w

    def _refresh_sym_label(self):
        from .symbol_editor import decode_symbol
        if not hasattr(self, "lbl_sym"):
            return
        sym = decode_symbol(self._symbol)
        if sym and "shapes" in sym:
            self.lbl_sym.setText(
                i18n.trf("当前：{shapes} 形状 · {pins} 引脚 · {w}×{h}px",
                         shapes=len(sym.get('shapes', [])),
                         pins=len(sym.get('pins', [])),
                         w=f"{float(sym.get('w', 0)):.0f}",
                         h=f"{float(sym.get('h', 0)):.0f}"))
        else:
            self.lbl_sym.setText(i18n.tr("当前：默认柜体矩形（未图形化）"))

    def _edit_symbol(self):
        from .symbol_editor import SymbolEditorDialog, decode_symbol
        cur = decode_symbol(self._symbol)
        if not cur:
            cur = {"w": 260, "h": 150,
                   "shapes": [{"type": "rect", "x": -130, "y": -75, "w": 260, "h": 150,
                               "stroke": "#212121", "fill": "#f5f5f5"}], "pins": []}
        dlg = SymbolEditorDialog(cur, float(cur.get("w", 260)), float(cur.get("h", 150)), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._symbol = dlg.result_json()
        self._refresh_sym_label()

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
        self.accept()

    def result_fields(self):
        return {
            "name": self.ed_name.text().strip(),
            "code": "" if self.compact else self.ed_code.text().strip(),
            "remark": self.ed_remark.text().strip(),
            "attrs": self.ed_attrs.toPlainText().strip(),
            "symbol": "" if self.compact else self._symbol,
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
        self.lbl_hint.setStyleSheet("color:#8a94a3;")
        v.addWidget(self.lbl_hint)
        v.addWidget(QLabel("柜子（创建后自动生成图纸文件夹与\"零部件说明\"文件夹）:"))
        self.listw = QListWidget()
        self.listw.itemDoubleClicked.connect(lambda *_: self._edit())
        v.addWidget(self.listw, 1)
        btns = QHBoxLayout()
        self.b_new = QPushButton("新建柜子")
        self.b_edit = QPushButton("属性 / 插件 / 定义…")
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
            text = c["name"]
            if c.get("code"):
                text += f"    {c['code']}"
            item = QListWidgetItem(text)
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
    """图纸右键添加/编辑柜内柜外分界线：可选柜子、位置，以及柜内在上还是在下。"""

    def __init__(self, db, default_pct=50.0, default_cabinet_id=None, divider=None,
                 parent=None):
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
        self.rb_bottom.setChecked(True)
        sh.addWidget(self.rb_top)
        sh.addWidget(self.rb_bottom)

        form.addRow("归属柜子:", self.cb_cabinet)
        form.addRow("标注:", self.ed_label)
        form.addRow("位置（距图框顶部）:", self.sp_pct)
        form.addRow(side_box)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

        if divider:
            self.ed_label.setText(divider.get("label") or "")
            if divider.get("inside_side") == "top":
                self.rb_top.setChecked(True)
            else:
                self.rb_bottom.setChecked(True)

    def result_fields(self):
        return {"cabinet_id": self.cb_cabinet.currentData(),
                "label": self.ed_label.text().strip(),
                "y_pct": self.sp_pct.value(),
                "inside_side": "top" if self.rb_top.isChecked() else "bottom"}
